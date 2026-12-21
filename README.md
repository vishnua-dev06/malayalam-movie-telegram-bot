# Malayalam Movie Telegram Bot

A Telegram bot for browsing and delivering a Malayalam movie catalogue stored in
Telegram channels, powered by **aiogram 3**, **MongoDB (Motor)**, and
**Python 3.12**.

> **Branch note:** Use the **`mongodb-migration`** branch for MongoDB
> deployments. `origin/main` is the legacy PostgreSQL branch.

## Table of Contents

- [Features](#features)
- [Architecture](#architecture)
- [Prerequisites](#prerequisites)
- [Quick Start (Local)](#quick-start-local)
- [Environment Variables](#environment-variables)
- [Deployment Guides](#deployment-guides)
  - [Linux VPS (Docker Compose — Recommended)](#linux-vps-docker-compose--recommended)
  - [Linux VPS (systemd)](#linux-vps-systemd)
  - [Koyeb](#koyeb)
  - [Railway](#railway)
- [Bot Commands Reference](#bot-commands-reference)
- [Health Checks & Performance](#health-checks--performance)
- [Project Structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Security Reminders](#security-reminders)

## Features

- **User browsing & delivery** — Personalized `/start` welcome card with quick
  inline buttons, persistent main menu keyboard, browse by category and release
  year, movie requests, download guide, and fast Telegram channel delivery.
- **Admin catalogue management** — Add, edit, and delete movies, upload single
  or batch files, review pending uploads detected from a channel, and auto-attach
  matching files to approved movies.
- **Force Subscribe (FSub)** — Require membership in up to two channels (with
  optional fallback channels and rotation thresholds) and automatically resume
  a user's original action after joining.
- **Broadcasts** — Send text or replied-to media broadcasts to users with live
  progress tracking, pause/resume/cancel, and skip offsets.
- **Controller & public clone mode** — Optionally isolate private admin
  commands in a controller bot while serving public users through one active
  clone bot sharing the same MongoDB database.
- **VPS & container ready** — Non-root Docker image, loopback-only health
  endpoint with MongoDB readiness check, log rotation, graceful `SIGTERM`
  shutdown, and an optional self-hosted MongoDB Compose profile.

## Architecture

```mermaid
flowchart LR
    Users["Telegram Users"] --> Bot["Public Bot / Active Clone"]
    Admins["Bot Admins"] --> Controller["Controller / Single Bot"]
    Controller -- "Supervises (child process)" --> Bot
    Controller --> Mongo["MongoDB (Atlas or Local)"]
    Bot --> Mongo
    Controller --> Storage["Private Storage Channel"]
    Bot --> Storage
```

- **`BOT_ROLE=single`** — One bot handles both user browsing and admin commands
  (still runs the embedded clone supervisor when `CLONE_SUPERVISOR_ENABLED=true`).
- **`BOT_ROLE=controller`** — Main bot handles only private admin commands;
  the activated public clone serves catalogue traffic in a separate child process.
- Only **one** poller may run per Telegram bot token at a time.

## Prerequisites

- **Python 3.12** (local run / `systemd`) **or** **Docker + Docker Compose**
- **MongoDB** — MongoDB Atlas (`mongodb+srv://...`) or self-hosted MongoDB 8
- **Telegram bot token** from [@BotFather](https://t.me/BotFather)
- **Private Telegram storage channel** where the bot (and any clone) is an
  administrator with permission to post/copy messages
- **Your numeric Telegram user ID** for `OWNER_TELEGRAM_ID`

## Quick Start (Local)

1. **Make sure you are on the MongoDB branch:**

   ```bash
   git checkout mongodb-migration
   ```

2. **Create and activate a Python 3.12 virtual environment:**

   ```powershell
   # Windows (PowerShell)
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   ```bash
   # Linux / macOS
   python3.12 -m venv .venv
   source .venv/bin/activate
   ```

3. **Install dependencies:**

   ```bash
   python -m pip install -r requirements.txt
   ```

4. **Create `.env` from `.env.example`:**

   ```bash
   cp .env.example .env
   ```

   Generate a Fernet encryption key for `TOKEN_ENCRYPTION_KEY`:

   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Fill in `BOT_TOKEN`, `OWNER_TELEGRAM_ID`, `STORAGE_CHANNEL_ID`,
   `DATABASE_URI`, `DATABASE_NAME`, and `TOKEN_ENCRYPTION_KEY` in `.env`.
   Set `ENVIRONMENT=development` for local testing if you are using
   `mongodb://localhost:27017`.

5. **Run the bot:**

   ```bash
   python bot.py
   ```

   MongoDB indexes, the owner record, default categories, and default settings
   are created automatically on startup.

## Environment Variables

See [`.env.example`](.env.example) for a copy-ready template.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `BOT_TOKEN` | Yes | — | Main bot token from `@BotFather` (`<bot_id>:<secret>`) |
| `OWNER_TELEGRAM_ID` | Recommended | `None` | Owner's numeric Telegram user ID (alias: `OWNER_ID`) |
| `STORAGE_CHANNEL_ID` | In production | `0` | Private channel ID (`-100...`) storing movie files & staged broadcasts |
| `MOVIE_UPLOAD_CHANNEL_ID` | No | `0` | Channel monitored for automatic upload detection (`0` to disable) |
| `DATABASE_URI` | Yes | `mongodb://localhost:27017` | `mongodb://` or `mongodb+srv://` URI (localhost default rejected in production) |
| `DATABASE_NAME` | Yes | `malayalam_movies` | Target MongoDB database name |
| `ENVIRONMENT` | No | `development` | `development` or `production` |
| `BOT_ROLE` | No | `single` | `single` (combined bot) or `controller` (private admin bot) |
| `CLONE_SUPERVISOR_ENABLED` | No | `true` | Run embedded clone supervisor inside `bot.py` (`false` only when running `clone_supervisor.py` separately) |
| `TOKEN_ENCRYPTION_KEY` | In production | `""` | Fernet key used to encrypt clone bot tokens in MongoDB — **never change after registering clones** |
| `TIMEZONE` | No | `Asia/Kolkata` | Application timezone |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` |
| `BOT_TIMING_ENABLED` | No | `false` | Log per-update handler, MongoDB, and Telegram timing metrics |
| `PORT` | No | `8000` | Port for the embedded HTTP health check server (`0` to disable) |
| `HEALTH_HOST` | No | `0.0.0.0` | Bind address for health server (`127.0.0.1` for host `systemd`) |
| `HEALTH_CHECK_ENABLED` | No | `true` | Enable or disable the embedded HTTP health server |
| `BACKUP_DIRECTORY` | No | `data/backups` | Local backup output directory |
| `BACKUP_RETENTION_DAYS` | No | `14` | Number of days to retain local backups |

## Deployment Guides

### Linux VPS (Docker Compose — Recommended)

Use [`docker-compose.vps.yml`](docker-compose.vps.yml) and the helper script
[`deploy/vps/deploy.sh`](deploy/vps/deploy.sh). This runs a single container as
non-root UID `1000`, preserves `.env`'s `DATABASE_URI` (works with MongoDB
Atlas out of the box), binds health checks to `127.0.0.1` only, enables log
rotation, and forwards `SIGTERM` cleanly via `init: true`.

```bash
cp .env.example .env
chmod 600 .env
# Edit .env with your production values
bash deploy/vps/deploy.sh
```

Want MongoDB hosted inside Docker on the same VPS instead of Atlas? Set
`DATABASE_URI=mongodb://mongo:27017` in `.env` and run `bash deploy/vps/deploy.sh`
(it automatically enables `--profile local-mongo`), or run:

```bash
docker compose -f docker-compose.vps.yml --profile local-mongo up -d --build
```

For full VPS operations, updating, backups, and troubleshooting, see
[`VPS_DEPLOYMENT.md`](VPS_DEPLOYMENT.md).

> **Note:** Do not use the dev [`docker-compose.yml`](docker-compose.yml) with
> MongoDB Atlas — it starts a local Mongo container and overrides
> `DATABASE_URI` to `mongodb://mongo:27017`.

### Linux VPS (systemd)

If you prefer running without Docker (requires Python 3.12+ on the host):

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
sudo cp deploy/vps/malayalam-movie-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now malayalam-movie-bot
sudo journalctl -u malayalam-movie-bot -f
```

### Koyeb

Deploy a single Web service from `Dockerfile` with `BOT_ROLE=controller`,
`CLONE_SUPERVISOR_ENABLED=true`, and `ENVIRONMENT=production` at **1 instance**.
See [`KOYEB_DEPLOYMENT.md`](KOYEB_DEPLOYMENT.md) and
[`CLONE_DEPLOYMENT.md`](CLONE_DEPLOYMENT.md).

### Railway

Deploy separate `controller` and `clone-supervisor` services (1 replica each)
with `CLONE_SUPERVISOR_ENABLED=false` on the controller. See
[`RAILWAY_DEPLOYMENT.md`](RAILWAY_DEPLOYMENT.md).

## Bot Commands Reference

### General & Users

| Command | Available on | Description |
| --- | --- | --- |
| `/start` | `single`, `clone` | Open the welcome card with quick inline buttons and main menu keyboard |
| `/menu` | `single`, `clone` | Return to the main catalogue menu |
| `/ping` | All roles | Show bot-server round-trip latency to Telegram and uptime |
| `/health` | `single`, `clone` | Report live bot and MongoDB connectivity status |
| `/status` | `clone` | Show eligible broadcast user count and current broadcast status (admins) |

### Catalogue Admin

| Command | Available on | Description |
| --- | --- | --- |
| `/admin` | `single`, `controller` | Open the admin panel |
| `/addmovie` | `single`, `controller` | Start the guided workflow to add a movie |
| `/editmovie` | `single`, `controller` | Edit an existing movie entry |
| `/deletemovie` | `single`, `controller` | Delete a movie entry |
| `/cancel` | `single`, `controller` | Cancel the current add/edit/delete or clone registration flow |

### Force Subscribe (FSub)

| Command | Available on | Description |
| --- | --- | --- |
| `/fsub1 <channel_id>` / `/fsub2 <channel_id>` | `single`, `controller` | Configure primary Force Subscribe channel slot 1 or 2 |
| `/2sub1` / `/2sub2` | `single`, `controller` | Configure fallback channel for slot 1 or 2 |
| `/setcount1` / `/setcount2` | `single`, `controller` | Set rotation request threshold for slot 1 or 2 |
| `/unfsub1` / `/unfsub2` | `single`, `controller` | Disable Force Subscribe channel slot 1 or 2 |
| `/fsubstatus` | `single`, `controller` | Show configured Force Subscribe channels, fallbacks, and thresholds |
| `/fsubqueue` | `single`, `controller` | Inspect the FSub continuation queue health |

### Runtime, Captions & Logs

| Command | Available on | Description |
| --- | --- | --- |
| `/logchannel` | `single`, `controller` | Set or update the admin log channel |
| `/setcaption` | `single`, `controller` | Set delivery caption or template (supports `{file_name}` and multiline text, or `off` to disable) |
| `/endcaption` | `single`, `controller` | Set the ending caption appended after media delivery |

### Broadcasts

| Command | Available on | Description |
| --- | --- | --- |
| `/broadcast <text>` | All roles (admin) | Create a text broadcast (or reply to any message with `/broadcast` or `/broadcast <skip>`) |
| `/broadcast_status` | All roles (admin) | Show latest broadcast progress |
| `/broadcast_pause` | All roles (admin) | Pause the active broadcast |
| `/broadcast_resume` | All roles (admin) | Resume a paused broadcast |
| `/broadcast_cancel` | All roles (admin) | Cancel the active broadcast |
| `/setskip` | All roles (admin) | Skip pending recipients on a paused broadcast |

### Clone Management

| Command | Available on | Description |
| --- | --- | --- |
| `/clone` | `single`, `controller` | Register a new public clone bot token (sent in the next private message and deleted immediately) |
| `/clones` | `single`, `controller` | List registered clone bots |
| `/cloneactivate @username` | `single`, `controller` | Switch the active public clone slot |
| `/clonestop` | `single`, `controller` | Stop the active public clone |

See [`CLONE_DEPLOYMENT.md`](CLONE_DEPLOYMENT.md) for the full clone workflow
and channel admin requirements.

## Health Checks & Performance

When `HEALTH_CHECK_ENABLED=true` and `PORT > 0`, the bot serves two lightweight
HTTP endpoints (bound to `127.0.0.1:${PORT}` on VPS Docker Compose):

| Endpoint | Purpose | Responses |
| --- | --- | --- |
| `GET /` or `GET /live` | Fast process liveness probe (no DB query) | `200 OK` |
| `GET /health` or `GET /ready` | MongoDB readiness probe (2 s timeout) | `200 OK` or `503 Service Unavailable` |

Check on the VPS:

```bash
curl -i http://127.0.0.1:8000/health
docker logs --tail 50 malayalam-movie-bot
```

Set `BOT_TIMING_ENABLED=true` temporarily to log `UPDATE_TIMING` breakdowns
for handler, MongoDB, and Telegram API latency.

## Project Structure

```text
.
├── bot.py                          # Main entrypoint (single, controller, and --clone-id)
├── clone_supervisor.py             # Standalone clone supervisor process (Railway / dev Compose)
├── app/
│   ├── core/                       # Settings validation, constants, guards, secret-redacting logging
│   ├── database/                   # Motor client, index creation, models, MongoSession adapter
│   ├── handlers/                   # User menus, movie delivery, admin, FSub, broadcast, clone handlers
│   ├── keyboards/                  # Reply and inline keyboard builders
│   ├── middlewares/                # Force Subscribe middleware
│   ├── services/                   # Business logic, background workers, clone lease, rate-limited session
│   ├── states/                     # FSM states
│   └── utils/                      # Crypto, normalization, and validators
├── deploy/vps/                     # VPS deploy script (deploy.sh) and systemd unit template
├── tests/                          # Unit and regression tests
├── Dockerfile                      # Non-root Python 3.12 image with SIGTERM & HEALTHCHECK
├── docker-compose.vps.yml          # Production VPS Compose (Atlas or --profile local-mongo)
├── docker-compose.yml              # Local dev Compose with bundled MongoDB + separate supervisor
├── VPS_DEPLOYMENT.md               # Detailed VPS guide
├── CLONE_DEPLOYMENT.md             # Controller + clone setup guide
├── KOYEB_DEPLOYMENT.md             # Koyeb deployment notes
└── RAILWAY_DEPLOYMENT.md           # Railway deployment notes
```

## Troubleshooting

### `TelegramConflictError: terminated by other getUpdates request`
More than one process is polling the same `BOT_TOKEN`. Stop any old Koyeb,
Railway, local, or duplicate VPS instance using that token. Keep exactly one
instance running per token.

### Clone stuck restarting or exiting with code `75`
Another process still holds the MongoDB poller lease
(`clone_poller_lease_<bot_id>`) or is polling the clone token. Stop the old
deployment; the new process automatically retries with backoff and takes over
once the lease expires.

### MongoDB connection failures
- Verify `DATABASE_URI` and `DATABASE_NAME` in `.env`.
- On MongoDB Atlas, ensure your VPS IP address is allowed in **Network Access**.
- Remember that `ENVIRONMENT=production` rejects `mongodb://localhost:27017`.

### Backup `PermissionError` in Docker
The container runs as UID `1000` (`botuser`). Run:

```bash
chown -R 1000:1000 data/backups
```

### Tests
Install dev dependencies in your virtual environment and run `pytest`:

```bash
python -m pip install -r requirements-dev.txt
pytest tests/test_vps_and_mongo_fixes.py tests/test_mongodb_persistence.py tests/test_config.py tests/test_start_inline_menu.py
```

## Security Reminders

- Never commit `.env` or paste bot tokens, database URIs, or SSH passwords into
  public chats or repositories.
- Back up and preserve `TOKEN_ENCRYPTION_KEY` across updates — losing it makes
  encrypted clone tokens in MongoDB unreadable.
- Keep `STORAGE_CHANNEL_ID` private and add the bot (and any active clone) as
  administrator.
- On a VPS, keep the health endpoint on loopback (`127.0.0.1`), use SSH keys
  instead of password login, and rotate credentials if ever exposed.
