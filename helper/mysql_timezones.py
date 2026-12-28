"""Load IANA timezone tables into MariaDB/MySQL.

Windows MariaDB ships with empty ``mysql.time_zone*`` tables. Django's
``USE_TZ`` support then fails on ``CONVERT_TZ`` (admin ``date_hierarchy``,
``__date`` lookups, Trunc/Extract). MariaDB's Windows ``tzinfo-to-sql`` tool
also mis-parses TZif files and writes every zone as offset 0, so this module
builds the tables from the Python ``tzdata`` package instead.
"""

from __future__ import annotations

import logging
import os
import struct
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)

_SKIP_NAMES = {
    'tzdata.zi',
    'leapseconds',
    'leapseconds.awk',
    'iso3166.tab',
    'zone.tab',
    'zone1970.tab',
    'zonenow.tab',
    'SECURITY',
    'LICENSE',
    'Factory',
    '__init__.py',
}

# UTC midnight -> 08:00 Asia/Manila. Wrong/missing tables return NULL or 00:00.
_MANILA_PROBE_SQL = (
    "SELECT CONVERT_TZ('2026-06-15 00:00:00', 'UTC', 'Asia/Manila')"
)
_MANILA_PROBE_OK = '2026-06-15 08:00:00'


def mysql_timezones_ready(cursor) -> bool:
    """Return True when CONVERT_TZ can apply Asia/Manila (+08:00)."""
    cursor.execute(_MANILA_PROBE_SQL)
    row = cursor.fetchone()
    if not row or row[0] is None:
        return False
    value = row[0]
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d %H:%M:%S') == _MANILA_PROBE_OK
    return str(value)[:19] == _MANILA_PROBE_OK


def ensure_mysql_timezones(force: bool = False) -> str:
    """Load timezone tables when MariaDB/MySQL cannot convert Asia/Manila.

    Returns a short status string: skipped, already-loaded, loaded, or error.
    """
    from django.db import connection

    if connection.vendor != 'mysql':
        return 'skipped'

    try:
        with connection.cursor() as cursor:
            if not force and mysql_timezones_ready(cursor):
                return 'already-loaded'
            loaded = _load_timezone_tables(cursor)
        connection.close()
        # MariaDB caches time zone definitions until the server restarts.
        _restart_mariadb()
        if not _probe_with_fresh_connection():
            raise RuntimeError(
                'Timezone tables were written but CONVERT_TZ still cannot '
                'convert UTC to Asia/Manila. Restart the MariaDB service.'
            )
        _clear_django_timezone_cache(connection)
        logger.info('Loaded %s MariaDB timezone names', loaded)
        return 'loaded'
    except Exception:
        logger.exception('Failed to load MariaDB timezone tables')
        return 'error'


def _zoneinfo_roots() -> list[Path]:
    roots: list[Path] = []
    try:
        import tzdata

        roots.append(Path(tzdata.__file__).resolve().parent / 'zoneinfo')
    except Exception:
        pass
    try:
        from zoneinfo import TZPATH

        roots.extend(Path(p) for p in TZPATH)
    except Exception:
        pass
    for candidate in (
        Path('/usr/share/zoneinfo'),
        Path('/usr/share/lib/zoneinfo'),
        Path('/usr/lib/zoneinfo'),
    ):
        roots.append(candidate)
    seen: set[Path] = set()
    existing: list[Path] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        existing.append(resolved)
    return existing


def _iter_tzif_files(root: Path) -> Iterable[tuple[str, Path]]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for name in filenames:
            if name in _SKIP_NAMES or name.endswith(('.py', '.pyc', '.tab')):
                continue
            path = Path(dirpath) / name
            try:
                with path.open('rb') as fh:
                    magic = fh.read(4)
            except OSError:
                continue
            if magic != b'TZif':
                continue
            rel = path.relative_to(root).as_posix()
            yield rel, path


def _parse_tzif(data: bytes) -> tuple[list[int], list[int], list[tuple[int, int, str]]]:
    if data[:4] != b'TZif' or len(data) < 44:
        raise ValueError('not a TZif file')
    version = data[4:5]

    def read_header(offset: int) -> tuple[tuple[int, int, int, int, int, int], int]:
        counts = struct.unpack('>6I', data[offset:offset + 24])
        return counts, offset + 24

    def body_size(counts: tuple[int, int, int, int, int, int], time_size: int) -> int:
        ttisutcnt, ttisstdcnt, leapcnt, timecnt, typecnt, charcnt = counts
        leap_size = 8 if time_size == 4 else 12
        return (
            timecnt * time_size
            + timecnt
            + typecnt * 6
            + charcnt
            + leapcnt * leap_size
            + ttisstdcnt
            + ttisutcnt
        )

    counts, offset = read_header(20)
    time_size = 4
    if version in (b'2', b'3', b'4'):
        offset += body_size(counts, 4)
        if data[offset:offset + 4] != b'TZif':
            raise ValueError('missing TZif v2 header')
        counts, offset = read_header(offset + 20)
        time_size = 8

    ttisutcnt, ttisstdcnt, leapcnt, timecnt, typecnt, charcnt = counts
    if timecnt:
        fmt = '>' + ('q' if time_size == 8 else 'i') * timecnt
        times = list(struct.unpack(fmt, data[offset:offset + timecnt * time_size]))
    else:
        times = []
    offset += timecnt * time_size
    trans_types = list(data[offset:offset + timecnt])
    offset += timecnt

    raw_types = []
    for _ in range(typecnt):
        gmtoff, isdst, abbrind = struct.unpack('>iBB', data[offset:offset + 6])
        raw_types.append((gmtoff, 1 if isdst else 0, abbrind))
        offset += 6
    abbr_block = data[offset:offset + charcnt]

    def abbreviation(index: int) -> str:
        end = abbr_block.find(b'\x00', index)
        if end < 0:
            end = len(abbr_block)
        text = abbr_block[index:end].decode('ascii', 'replace')[:8]
        return text

    types = [(gmtoff, isdst, abbreviation(abbrind)) for gmtoff, isdst, abbrind in raw_types]
    if not types:
        types = [(0, 0, 'UTC')]
    return times, trans_types, types


def _zone_state(zone_name: str, ts: int) -> tuple[int, int, str] | None:
    try:
        from zoneinfo import ZoneInfo

        dt = datetime.fromtimestamp(ts, timezone.utc).astimezone(ZoneInfo(zone_name))
    except Exception:
        return None
    offset = dt.utcoffset()
    if offset is None:
        return None
    dst = dt.dst()
    abbr = (dt.tzname() or '')[:8]
    return int(offset.total_seconds()), 1 if dst and dst.total_seconds() else 0, abbr


def _extend_zone_with_zoneinfo(
    zone_name: str,
    times: list[int],
    trans_types: list[int],
    types: list[tuple[int, int, str]],
    until_year: int = 2038,
) -> tuple[list[int], list[int], list[tuple[int, int, str]]]:
    """Add future DST transitions that TZif stores only as a POSIX footer."""
    end = int(datetime(until_year, 1, 1, tzinfo=timezone.utc).timestamp())
    start = int(times[-1]) if times else 0
    probe_at = start + 1 if times else start
    current = _zone_state(zone_name, probe_at)
    if current is None:
        return times, trans_types, types

    type_index = {item: idx for idx, item in enumerate(types)}

    def ensure_type(state: tuple[int, int, str]) -> int:
        if state not in type_index:
            type_index[state] = len(types)
            types.append(state)
        return type_index[state]

    if not times:
        types[:] = [current]
        return times, trans_types, types

    # If the last explicit transition already matches zoneinfo, still walk
    # forward: POSIX rules often begin after the last stored transition.
    cursor_ts = start
    day = 86400
    while cursor_ts < end:
        nxt = min(cursor_ts + day, end)
        nxt_state = _zone_state(zone_name, nxt)
        if nxt_state is None:
            break
        if nxt_state != current:
            lo, hi = cursor_ts, nxt
            while hi - lo > 1:
                mid = (lo + hi) // 2
                mid_state = _zone_state(zone_name, mid)
                if mid_state == current:
                    lo = mid
                else:
                    hi = mid
            current = _zone_state(zone_name, hi) or nxt_state
            times.append(hi)
            trans_types.append(ensure_type(current))
            cursor_ts = hi
        else:
            cursor_ts = nxt
    return times, trans_types, types


def _probe_with_fresh_connection() -> bool:
    from django.db import connection

    connection.close()
    with connection.cursor() as cursor:
        return mysql_timezones_ready(cursor)


def _restart_mariadb() -> None:
    if os.name != 'nt':
        return
    for service in ('MariaDB', 'MySQL', 'MySQL80', 'MariaDB 13.1'):
        try:
            completed = subprocess.run(
                ['powershell', '-NoProfile', '-Command', f'Restart-Service -Name "{service}" -Force'],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except Exception:
            continue
        if completed.returncode == 0:
            deadline = time.time() + 30
            while time.time() < deadline:
                try:
                    if _probe_with_fresh_connection():
                        return
                except Exception:
                    time.sleep(1)
            return


def _clear_django_timezone_cache(connection) -> None:
    try:
        del connection.mysql_server_data
    except Exception:
        pass
    features = getattr(connection, 'features', None)
    if features is not None and hasattr(features, '__dict__'):
        features.__dict__.pop('has_zoneinfo_database', None)


def _load_timezone_tables(cursor) -> int:
    roots = _zoneinfo_roots()
    if not roots:
        raise RuntimeError('No zoneinfo database found (install the tzdata package).')

    zones: dict[str, tuple[list[int], list[int], list[tuple[int, int, str]]]] = {}
    for root in roots:
        for name, path in _iter_tzif_files(root):
            if name in zones:
                continue
            parsed = _parse_tzif(path.read_bytes())
            zones[name] = _extend_zone_with_zoneinfo(name, *parsed)

    if 'UTC' not in zones:
        zones['UTC'] = ([], [], [(0, 0, 'UTC')])
    if 'Asia/Manila' not in zones:
        zones['Asia/Manila'] = ([], [], [(28800, 0, 'PST')])

    cursor.execute('SET SESSION sql_log_bin=0')
    for table in (
        'mysql.time_zone_transition',
        'mysql.time_zone_transition_type',
        'mysql.time_zone_name',
        'mysql.time_zone',
        'mysql.time_zone_leap_second',
    ):
        cursor.execute(f'TRUNCATE TABLE {table}')

    tz_id = 0
    name_rows = []
    type_rows = []
    trans_rows = []
    tz_rows = []
    for name in sorted(zones):
        tz_id += 1
        times, trans_types, types = zones[name]
        tz_rows.append((tz_id, 'N'))
        name_rows.append((name, tz_id))
        for type_id, (offset, isdst, abbr) in enumerate(types):
            type_rows.append((tz_id, type_id, offset, isdst, abbr))
        for when, type_id in zip(times, trans_types):
            if type_id >= len(types):
                continue
            trans_rows.append((tz_id, int(when), int(type_id)))

    cursor.executemany(
        'INSERT INTO mysql.time_zone (Time_zone_id, Use_leap_seconds) VALUES (%s, %s)',
        tz_rows,
    )
    cursor.executemany(
        'INSERT INTO mysql.time_zone_name (Name, Time_zone_id) VALUES (%s, %s)',
        name_rows,
    )
    cursor.executemany(
        'INSERT INTO mysql.time_zone_transition_type '
        '(Time_zone_id, Transition_type_id, `Offset`, Is_DST, Abbreviation) '
        'VALUES (%s, %s, %s, %s, %s)',
        type_rows,
    )
    if trans_rows:
        cursor.executemany(
            'INSERT INTO mysql.time_zone_transition '
            '(Time_zone_id, Transition_time, Transition_type_id) '
            'VALUES (%s, %s, %s)',
            trans_rows,
        )
    return len(name_rows)
