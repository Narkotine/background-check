# Background Check (BGC)

A local Windows dashboard to **start, watch, and stop** the services running on your machine: local AI stacks, WSL, Docker, Windows services, and anything that listens on a port.

One tile per service in a sidebar, a detail pane on the right, a notification-area icon, and a built-in MCP server so an AI agent can do the same things you can.

> Previously **HermesServ** (renamed on 16 Nov 2026). On first launch, data in `%LOCALAPPDATA%\HermesServ` is **copied** into `%LOCALAPPDATA%\BackgroundCheck`; the old folder is left untouched. Plugins that `import hermesserv` still work.

Screenshots will be added later.

## What it can do

**See what is actually running.** Status is evidence, not a guess: a listening port, an API that answers, a process PID. A service you started outside the app is adopted and shown. The app refuses to stop something it did not start.

**Start and stop from one place.** Each tile has the actions that make sense for that service. Multi-item tiles (Docker containers, WSL distributions, Windows services, related servers) get per-item buttons. Closing from the tray takes a couple of seconds, not a long hang.

**Watch CPU, RAM, and VRAM.** Every 4 seconds BGC measures the process tree of each service. You see the values in the overview, 5-minute charts on the detail page, and `metrics` over MCP. Related servers are counted on their own, never twice. VRAM comes from Windows “GPU Process Memory” counters (any WDDM 2.x GPU: AMD, NVIDIA, Intel). If Windows does not provide them, you see “—”, not a blank.

**Keep the overview readable.** Ports are named (`dashboard`, `gateway`, `STT bridge`, `API`…). Related servers that a tile needs but does not own (for example OpenWhispr’s whisper server behind the STT bridge) appear as sub-rows under that tile, with status, port, uptime, and their own CPU / RAM / VRAM. You can declare more from the tile settings: `name = target ; …` (a port, `host:port`, a URL, or an executable such as `ollama.exe`). On a narrow window the overview switches to a compact layout: name, status and uptime on the first line, **CPU · RAM · VRAM on their own line**, never truncated and never hidden behind a button.

**Control OpenWhispr from the STT tile.** BGC can launch and close the whole OpenWhispr app (not a headless whisper server). The path is detected, or you set it. The app is reported ready when its whisper server answers on port 8178. Close is a clean shutdown, including when OpenWhispr is reduced to the notification area; only OpenWhispr’s own processes, recognised by path, are force-stopped if it does not exit in time. Each link between the STT bridge and OpenWhispr is a switch. By default OpenWhispr stays an app you use on its own:

| Switch | Default |
|---|---|
| Start OpenWhispr when starting the bridge (waits for its server, 90 s max, clear error otherwise) | on |
| Stop the bridge when OpenWhispr closes (button, by hand, or crash) | on |
| Close OpenWhispr when stopping the bridge | off |
| Start the bridge when OpenWhispr is ready (started by BGC or opened by hand) | off |
| Start OpenWhispr when BGC opens | off |
| Close OpenWhispr when BGC quits (**even if it was already open**) | off |

Quitting BGC always stops the bridge. Only the last switch then closes OpenWhispr. An MCP agent can run the same actions (`item_action` with `item_id` `dep:upstream`).

**Add almost any local service.**

- **Already listening:** the add screen lists what is already listening on the PC, grouped by program and matched to known presets. On first launch the app offers them itself. “Test now” checks port, address, folder, and executable **without starting anything**.
- **Presets:** LM Studio, llama.cpp, Ollama, SillyTavern, Open WebUI, and others.
- **Watched service:** a target (`127.0.0.1:5451`, `5451`, `host:port`, or a full URL) and, if you want, a start and/or stop command. With no command, the tile only watches.
- **Docker / Podman:** one item per container (start, stop, restart, logs, open the published port), filterable by name or image. If Docker or Podman is missing or the engine is stopped, the tile says so plainly.
- **WSL:** leave the distribution empty to start and stop each distro (a distro you started outside the app is stopped only if you allow it). Or pin one distribution.
- **Windows service:** one name (for example `Spooler`) or several, comma-separated. Start and stop; the UAC prompt appears only if Windows refuses without administrator rights.
- **Hermes:** dashboard, gateway, and related processes, with a button to copy the MCP config for Hermes.
- **Custom command:** any command line (a dev server, a script, an app, a `.bat`, a shortcut). BGC starts it, watches the real process, and only stops the process tree it started. A twin you started outside the app is shown but never killed.
- **Your own plugin:** a folder under the user plugins directory, for a reusable service type.

**Stay out of the way.** `--tray` starts hidden in the notification area. `--minimized` starts reduced in the taskbar, without stealing focus. Optional “start with Windows”. Optional `Ctrl+Alt+H` to show the window from anywhere. Closing the window can hide to the tray instead of quitting. A balloon warns you when a service falls.

**Fit your machine.** Dark, light, or “same as Windows” (follows the Windows app theme while BGC is open). UI in French, English, Spanish, Brazilian Portuguese, and Chinese. `Ctrl+K` to find a tile.

**Let an AI agent drive it.** A local MCP server on `http://127.0.0.1:8781/mcp` can list and inspect tiles, read logs and machine info (OS, GPU, listening ports, WSL distros, installed tools), create or update tiles, and run item actions, including related servers such as OpenWhispr. Every request needs the bearer token shown in Settings. Browser origins, any `Host` other than `127.0.0.1`/`localhost`, and non-JSON requests are refused.

## Run

| How | Command |
|---|---|
| Executable (nothing to install) | `dist\BackgroundCheck.exe` |
| From source | `BackgroundCheck.bat` (`pyw`, otherwise `pythonw` on `PATH`) or `py background_check.py` |
| Hidden in the notification area | `BackgroundCheck.exe --tray` |
| Minimized in the taskbar | `BackgroundCheck.exe --minimized` |
| Tests | `py -m pip install -r requirements-dev.txt` then `py -m pytest` |
| Screenshot of the window (not the whole screen) | `BackgroundCheck.exe --shot out.png` |
| Real start / check / stop cycle | `BackgroundCheck.exe --selftest [id]` (Hermes by default). **Refuses** if the tile or an item is already running |

Requires Python 3.11+ when running from source. Runtime dependencies are `psutil` and `Pillow` (`requirements.txt`). Windows only.

## Settings and data

- Config: `%LOCALAPPDATA%\BackgroundCheck\config.json`, readable and editable by hand, and also from the UI. An unreadable file is never overwritten: it is renamed `config.json.corrupt-<date>` and the app offers the latest `.bak`.
- Log: `%LOCALAPPDATA%\BackgroundCheck\logs\bgc.log` (rotating, five 1 MB files). Settings has “Open logs”.
- One instance per config file. Starting again brings the open window to the front.
- `BGC_CONFIG=<path>` (the older `HERMESSERV_CONFIG` is still read) runs a separate instance on another file, so tests never touch your real config.
- User plugins: `%LOCALAPPDATA%\BackgroundCheck\plugins\<name>\` (`plugin.json` + module). A plugin runs code: only install ones you have checked.
- “Start with Windows” lives in Settings.

## Connect an AI agent (MCP)

Settings → “MCP server”. Every request must send the token shown there:

`Authorization: Bearer <token>`

For Hermes, **“Copy Hermes config”** copies the block to paste under `mcp_servers:` in `%LOCALAPPDATA%\hermes\config.yaml`:

```yaml
mcp_servers:
  bgc:
    url: http://127.0.0.1:8781/mcp
    headers:
      Authorization: Bearer <token>
```

Then `/reload-mcp` (or restart the gateway). **“New token”** invalidates the old one immediately, so update the client. A block still named `hermesserv:` keeps working: only the URL and the token matter.

Read-only tools: `list_servers`, `get_server`, `list_server_types`, `get_machine_info`, `list_presets`, `list_items`, `get_server_log`, `get_app_log`. Actions: `start_server`, `stop_server`, `item_action`. Config changes (`create_server`, `update_server`, `delete_server`) save the config before writing it.

## Repository layout

| Path | Role |
|---|---|
| `background_check.py` | Entry point: window, sidebar, poller, tray icon, MCP bridge |
| `bgc/` | Package: config, UI, drawn widgets, plugins, MCP server |
| `bgc/plugins/` | Service types: Hermes, WSL, STT bridge / OpenWhispr, Docker, Windows service, generic watched service, command |
| `bgc/locales/` | One JSON file per language (`fr`, `en`, `es`, `pt-BR`, `zh`) |
| `captures/` | A small set of overview screenshots. More will be added later |
| `dist/` | Built executable (PyInstaller, `BackgroundCheck.spec`; icon from `tools/make_icon.py`) |
| `NOTES.md` | Log of verified findings and decisions, newest first (French) |
| `ROADMAP.md` | Vision and checked-off steps (French) |
| `PLUS_TARD.md` | Nearby ideas not built yet (French) |
| `legacy/` | Original single-file version, kept as reference, imported by nothing |
| `tests/` | Automated tests (`py -m pytest`), no UI, on temporary files |
| `LICENSE` | MIT |

## Notes for changing the code

- The UI thread only paints. Each tile polls on its own thread, with caches.
- No label is hard-coded in a plugin or in the log. Everything goes through translation keys in `bgc/locales/`.
- Drawn widgets live in `bgc/widgets.py`. Colours go through `T` in `bgc/theme.py` (dark and light palettes). A test fails on a raw hex colour in a view.
- Tk-free core shared by the UI, the tray, and MCP: `bgc/core/` (`runtime.py`, `poller.py`, `actions.py`).
- Tk-free presentation (testable): `presentation.py`, `discovery.py`. One view file per screen in `bgc/ui/views/`.
- Metrics: `bgc/core/metrics.py` (4 s sampler thread) and `bgc/gpu.py` (VRAM via PDH). PIDs come from the snapshot; a new service type is measured with no extra work.
- Related servers: `bgc/core/deps.py`. Plugin `Controller.dependencies()` plus the tile `deps` field. Their process tree is removed from the tile’s, so usage is not counted twice.
- `--shot` photographs **the window**, not the screen.

## Licence

MIT. See [`LICENSE`](LICENSE). © 2026 Narkotine.
