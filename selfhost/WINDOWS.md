# How BAGNOS self-host works on this Windows server

Published with **Tailscale Funnel** on this machine's hostname. The public address uses HTTPS with no extra port.

Current machine: **`win-qlhqc77q5oc.taildf4074.ts.net`**

| Site | Public address | Local port |
|---|---|---|
| **BAGNOS** | `https://win-qlhqc77q5oc.taildf4074.ts.net` | `8082` Django, `8083` Expo Metro, `8091` Funnel mux |

---

## One-time setup / after changing Tailscale account (Administrator)

```powershell
cd "H:\ILOCOS_NORTE_BAGNOS"
powershell -ExecutionPolicy Bypass -File selfhost\windows\setup-windows.ps1
```

If the script says Funnel is not enabled, open the browser link it prints (or [Machines](https://login.tailscale.com/admin/machines)) and turn **Funnel** on for this PC.

Then: [Disable key expiry](https://login.tailscale.com/admin/machines) for this machine.

---

## Test

```powershell
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8082/health/
tailscale funnel status
```

Phone (mobile data): `https://win-qlhqc77q5oc.taildf4074.ts.net`

Expo Go (any network): `exps://win-qlhqc77q5oc.taildf4074.ts.net`

---

## Mobile app

```js
const LOCAL_IP = 'https://win-qlhqc77q5oc.taildf4074.ts.net';
const PRODUCTION_URL = 'https://win-qlhqc77q5oc.taildf4074.ts.net';
```

Rebuild the APK after changing.

---

## Everyday commands

| Task | Command |
|---|---|
| Public URL | `Get-Content selfhost\logs\public-url.txt` |
| Health | `Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8082/health/` |
| Funnel | `tailscale funnel status` |
| Start (interactive) | `powershell -ExecutionPolicy Bypass -File selfhost\windows\start-server.ps1` - backgrounds, prints health, returns |
| Restart after code changes | See **[REFRESH-SERVER.md](REFRESH-SERVER.md)** - `powershell -ExecutionPolicy Bypass -File selfhost\windows\restart-server.ps1` |
| Stop | `Stop-ScheduledTask BagnosMPC-Server` |
| Backup | `python selfhost\windows\backup.py` |

---

## Troubleshooting

| Problem | What to do |
|---|---|
| Setup waits on Funnel | New tailnets must enable Funnel once in the admin UI |
| Public 400 / old hostname | Restart after account change so `.env` DOMAIN reloads |
| Funnel down | `tailscale funnel --bg --https=443 8091` |
