<p align="center">
  <img src="frontend/assets/logo.webp" alt="Xbox 360 Local Store logo" width="220">
</p>

# Xbox 360 Local Store

**[Русский](README.ru.md)** | **[中文](README.zh.md)** | **[Українська](README.uk.md)**

A self-hosted web app for managing games on a modded Xbox 360 (RGH/JTAG)
over your local network. It scans a game library on your server, shows a
nice store-like UI with covers, installs games to the console over FTP
(with automatic ISO → GOD conversion) and syncs covers/metadata with the
Aurora dashboard.

Think of it as your own local Xbox store: the server holds the library,
the console is the client, and everything stays inside your LAN.

<p align="center">
  <img src="screenshots/library.jpg" alt="Library" width="32%">
  <img src="screenshots/console.jpg" alt="On Console" width="32%">
  <img src="screenshots/game.jpg" alt="Game page" width="32%">
</p>

## Features

- **Library browser** — grid or list view, search, genre-based "similar games"
- **Game pages** — cover (front/back/spine preview), background art, logo,
  screenshots with a lightbox carousel, description, localization badges
- **One-click install** — ISO is converted to GOD on the server
  ([iso2god-rs](https://github.com/iliazeus/iso2god-rs), no Wine) and uploaded
  over FTP with a live progress bar; GOD folders are copied as-is
- **Console tab** — browse installed games, delete them, copy a game back
  from the console to the server
- **Aurora artwork sync** — covers/backgrounds/icons/banners/screenshots are
  converted to Aurora `.asset` format and uploaded automatically after install
- **Multi-language UI** — Russian, English, Chinese, Ukrainian;
  [add your own](#interface-translations)
- **Customizable branding** — app title, background image (built-in or your
  own), custom logo
- **First-run wizard** — set up console connection and library path in the UI

## Requirements

- Xbox 360 with **RGH/JTAG** running **Aurora** (or Freestyle Dash) with FTP
  enabled
- Any host with **Docker** on the same LAN (Linux server, NAS, Raspberry Pi…)
- Enough disk space: the library itself + up to ~8 GB of temp space per
  ISO conversion

Tested configuration: Debian/Ubuntu server with Docker 24+, Xbox 360 (RGH)
with Aurora, games installed to `Hdd1:\Content\0000000000000000`, library
folder shared via Nextcloud/SMB so games can also be uploaded through a web
browser.

## Quick start (Docker)

1. Copy `.env.example` to `.env` and edit it:

```env
# Path to your game library on the host (required)
GAMES_LIBRARY=/mnt/storage/games/xbox360

# Xbox 360 console (FTP from Aurora/FSD)
CONSOLE_HOST=192.168.1.50
CONSOLE_FTP_PORT=21
FTP_USER=xbox
FTP_PASSWORD=xbox

# Optional
THEGAMESDB_API_KEY=
TEMP_DIR=./tmp
CONFIG_DIR=./config
```

2. Start it:

```bash
docker compose up -d
```

3. Open `http://<server-ip>:8888` — the first-run wizard will ask for the
   console address and library path. API docs (Swagger UI): `/docs`.

> Add the console games folder (`/Hdd1/Content/0000000000000000` or
> `/Hdd1/Games`) to the scan paths in Aurora/FSD so installed games show up.

### Using the prebuilt image from Docker Hub

The fastest way — no need to clone or build anything. Pull
[lnukem/xbox-360-local-store](https://hub.docker.com/r/lnukem/xbox-360-local-store):

```yaml
services:
  xbox-360-local-store:
    image: lnukem/xbox-360-local-store:latest
    # ...same ports/environment/volumes as docker-compose.yml
```

### Kubernetes

Ready-to-use manifests live in `k8s/` (Kustomize):

```bash
# 1. Edit k8s/pv-games.yaml (NFS server and library path),
#    k8s/deployment.yaml (CONSOLE_HOST) and k8s/ingress.yaml (host).
# 2. Create the secret with real values locally (do not commit it):
kubectl apply -f k8s/secret.yaml
# 3. Deploy:
kubectl apply -k k8s/
```

What's inside: `Deployment` (1 replica, `Recreate`, probes on `/healthz`),
`Service` + `Ingress`, NFS `PersistentVolume` for the game library, a small
PVC for settings, `emptyDir` for conversion temp files. FTP password and
TheGamesDB key go via `Secret`. The app is single-replica by design
(in-memory task registry, per-console FTP limits).

> The Docker socket based Nextcloud re-scan (used when downloading games
> from the console) is unavailable in k8s and silently skipped —
> Nextcloud will index the folder on its own schedule.

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `GAMES_LIBRARY` | `./games` | Host path to the game library (volume) |
| `CONSOLE_HOST` | `192.168.1.50` | Console IP address |
| `CONSOLE_FTP_PORT` | `21` | Console FTP port |
| `FTP_USER` / `FTP_PASSWORD` | `xbox` / `xbox` | FTP credentials (Aurora/FSD) |
| `THEGAMESDB_API_KEY` | — | Free API key from [thegamesdb.net](https://thegamesdb.net/) for cover lookup |
| `TEMP_DIR` | `./tmp` | Host path for conversion temp files |
| `CONFIG_DIR` | `./config` | Host path for settings/logs |

Environment variables take priority over the in-app settings. The FTP
password is never written to logs and is masked in the API.

## Game library structure

Each folder inside `GAMES_LIBRARY` is one game:

```
games/
├── Halo 3/
│   ├── halo3.iso            # ISO — converted to GOD on install
│   ├── game.yml             # optional metadata
│   └── covers/
│       ├── front.jpg        # cover
│       └── screen1.jpg      # screenshots
└── Forza Horizon/
    └── 4D5309C9/            # already GOD format — installed as-is
        └── 00007000/
            └── ...
```

If there is no `game.yml`, the title comes from the folder name and the
cover is fetched from TheGamesDB (when an API key is set) and cached in
`covers/`.

### game.yml format

```yaml
name: "Halo 3"                  # game title
title_id: "4D5307E6"            # TitleID (8 hex chars) — fallback for Aurora
                                # sync when there is no hex subfolder
release_date: "2007-09-25"      # release date
developer: "Bungie"             # developer
publisher: "Microsoft"          # publisher
genre: "First-person shooter"   # genre (drives the "Similar games" block)
age_rating: "16+"               # age rating
description: "..."              # description
players: "1-4"                  # player count
localization:                   # game languages (optional, any codes)
  text: en                      #   text language
  sound: en                     #   voice language
covers_path: "covers"           # folder with cover and screenshots
                                # (default: covers inside the game folder)
```

File names inside `covers/`:
- `front.*` (or `cover.*`, `boxart.*`) — cover, standard size **575×800**
- `bg.*` (or `background.*`, `fanart.*`) — page background art
- `logo.*` (or `clearlogo.*`) — game logo
- `back.*`, `spine.*` — optional box back/spine (used for the Aurora boxart
  and for the 3D box preview on the game page)
- any other images — screenshots (lightbox carousel on the game page)

> The `covers_psd/` folder in this repo contains Photoshop templates
> (`front.psd` 575×800, `back.psd`) — a handy starting point for making
> your own covers.

## Aurora sync

When a game is installed, artwork from `covers/` is automatically converted
to Aurora format (`.asset`: cover 900×600, background 1280×720, icon 64×64,
banner 420×95, up to 20 screenshots) and uploaded to
`Data/GameData/<TitleID>_<dbid>/`. If the game hasn't been scanned by Aurora
yet, the server waits up to 10 minutes — just press "rescan" in Aurora.

Metadata (title, description, developer, date, genre) lives in Aurora's
locked `content.db`, so it is placed in the standard import folder
`Aurora/User/Import/<TitleID>/` — apply it once via
**Start → Settings → Assets → Import** in Aurora (imports all pending games
at once). Genres from `game.yml` are mapped to Aurora's fixed English genre
list.

The console game page has a "Send artwork to Aurora" button — re-sync for
already installed games after changing covers or `game.yml`.

## Settings

All settings are available on the "Settings" tab and stored in
`config/config.json`: console connection, library path, interface language,
branding (title text, background — two built-in images or your own upload,
custom logo).

## Interface translations

The UI ships with Russian, English, Chinese and Ukrainian. Interface strings live in
`frontend/locales/<code>.json`; server messages (task statuses, errors) —
in `backend/locales/<code>.json`. Both are plain `"key": "string"`
dictionaries.

To add a language:

1. Copy `frontend/locales/en.json` to `frontend/locales/<code>.json`
   (e.g. `de.json`) and translate the values. Keep the keys and `{name}`-style
   placeholders untouched. Do the same for `backend/locales/en.json` →
   `backend/locales/<code>.json`.
2. Add the language code to `AVAILABLE_LANGS` at the top of `frontend/app.js`.
3. Add an `<option value="<code>">` to the language selects in
   `frontend/index.html` (settings tab and first-run wizard).
4. Optionally add a date format to `DATE_LOCALES` in `app.js`.

All locale files must have the same set of keys; a missing key falls back
to Russian. Pull requests with new translations are welcome!

## Running without Docker (e.g. on Windows)

```bash
pip install -r backend/requirements-dev.txt
uvicorn backend.main:app --reload --port 8888
```

Set `GAMES_PATH` to any local folder (a Windows path like
`E:\Nextcloud_Xbox360` works too). Note: ISO → GOD conversion requires the
`iso2god` binary, which ships in the Docker image; on a bare host install
[iso2god-rs](https://github.com/iliazeus/iso2god-rs) yourself.

## Development

```bash
pip install -r backend/requirements-dev.txt
uvicorn backend.main:app --reload --port 8888
pytest backend/
```

## Project structure

```
├── backend/
│   ├── main.py                  # FastAPI app
│   ├── models.py                # Pydantic models
│   ├── config.py                # Configuration (config.json + env)
│   ├── services/
│   │   ├── ftp_service.py       # FTP upload/delete/listing
│   │   ├── game_service.py      # Library scanning
│   │   ├── converter_service.py # ISO → GOD conversion (iso2god-rs)
│   │   ├── aurora_sync.py       # Aurora .asset artwork sync
│   │   ├── metadata_service.py  # game.yml and TheGamesDB
│   │   └── task_service.py      # Background tasks and progress
│   ├── routers/
│   │   ├── games.py             # Game and task routes
│   │   └── settings.py          # Settings routes
│   └── tests/
├── frontend/                    # index.html, app.js, styles.css, locales/
├── Dockerfile
└── docker-compose.yml
```

Logs go to `logs/app.log` and the container stdout.
