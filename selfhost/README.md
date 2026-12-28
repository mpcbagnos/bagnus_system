# Self-hosting BAGNOS MPC (ILOCOS NORTE)

> Follow **[WINDOWS.md](WINDOWS.md)**.  
> After editing code, restart with **[REFRESH-SERVER.md](REFRESH-SERVER.md)**.

## Public URL (this server unit)

Current Tailscale machine: **`win-qlhqc77q5oc.taildf4074.ts.net`**

| Site | Address |
|---|---|
| **BAGNOS** | `https://win-qlhqc77q5oc.taildf4074.ts.net` (Funnel HTTPS, no extra port) |

```powershell
cd "H:\ILOCOS_NORTE_BAGNOS"
powershell -ExecutionPolicy Bypass -File selfhost\windows\setup-windows.ps1
```

After start:
```powershell
Get-Content selfhost\logs\public-url.txt
tailscale funnel status
```
