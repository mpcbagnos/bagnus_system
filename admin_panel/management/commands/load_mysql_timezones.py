from django.core.management.base import BaseCommand, CommandError

from helper.mysql_timezones import ensure_mysql_timezones


class Command(BaseCommand):
    help = (
        'Load MariaDB/MySQL timezone tables so Django USE_TZ queries '
        '(admin date hierarchy, CONVERT_TZ) work on Windows.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--force',
            action='store_true',
            help='Reload timezone tables even if CONVERT_TZ already works.',
        )

    def handle(self, *args, **options):
        status = ensure_mysql_timezones(force=options['force'])
        if status == 'error':
            raise CommandError(
                'Could not load MariaDB timezone tables. '
                'The DB user needs INSERT/TRUNCATE on mysql.time_zone* tables.'
            )
        if status == 'skipped':
            self.stdout.write('Skipped: current database is not MySQL/MariaDB.')
            return
        if status == 'already-loaded':
            self.stdout.write(self.style.SUCCESS('Timezone tables already loaded.'))
            return
        self.stdout.write(self.style.SUCCESS('MariaDB timezone tables loaded.'))
