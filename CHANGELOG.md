# Changelog

All notable changes to Xbox 360 Local Store are documented here.
The format follows [Semantic Versioning](https://semver.org/).

## [1.1.0] - 2026-12-20

### Added

- **Automatic DLC and Title Update installation.** Content shipped next to
  the game is now detected and installed to the correct console location
  (`Content/0000000000000000/<TitleID>/<type>/`). Supported layouts:
  Horizon-style dumps (`content/0000000000000000/...`), bare `00000002` /
  `000B0000` folders, loose `DLC/` / `TU/` folders, and console dumps with
  add-ons nested inside the TitleID folder next to the game (`<TitleID>/00007000`).
  The real TitleID and content type are read from each file's STFS header,
  so broken scene-release folder names (`FFED2000/FFFFFFFF`) are fixed
  automatically. DLC folders are excluded from the main game upload.
- **DLC repair via "Sync assets".** Re-runs detection and installs missing
  DLC/TU, then removes stale copies previously uploaded inside the game
  folder (where the console can't see them) — file by file, cleaning up
  emptied folders.
- **Progress bar for "Sync assets".** Sync now runs as a background task
  with byte-level DLC upload progress instead of a blocking request.
- **Ukrainian UI localization** (ru / en / uk / zh total).
- **Kubernetes manifests** (`k8s/`: NFS PV, probes, service, ingress) and a
  `/healthz` health endpoint.

### Fixed

- TitleID detection no longer mistakes content-type folders (`00007000`,
  `00000002`…) for a TitleID; reads TitleID from the STFS header of GOD
  containers in folder-layout games and from `default.xex` in unpacked
  (XEX) games; `content` folder is recognized in any letter case.
- DLC folders at the root of `Content/0000000000000000` no longer appear as
  duplicate games in the console game list.
- DLC exclusion from game upload is file-level: a game living in the same
  `content/` tree as its DLC is no longer skipped entirely.

## [1.0.0] - 2026-12-01

First public release.

- Game library on a Nextcloud-backed (or any local/SMB) storage: ISO
  (converted via iso2god), GOD and unpacked (XEX) formats.
- One-click install to console over FTP with progress, delete, and
  copy-back to server.
- Aurora integration: cover art, backgrounds, logos and screenshots pushed
  to Aurora GameData; metadata via Aurora Import; per-game rescan support.
- Game pages with boxart preview (back+spine+front), screenshot lightbox,
  similar-games-by-genre, localization flags (text/audio) from `game.yml`.
- Console tab: installed games, disk free space, artwork sync.
- Views (grid/list), search, first-run setup wizard, custom backgrounds
  and branding, ru/en/zh UI.
