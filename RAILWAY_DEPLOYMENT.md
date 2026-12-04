# Deploying on Railway

The Telegram bot uses long polling, so deploy it as a worker service. Do not
configure a public domain or HTTP health check. Keep both Railway services at
one replica: multiple copies of either process would compete for Telegram
updates or start duplicate clone workers.

## Services

Create a Railway project and add a PostgreSQL service. Connect this source
repository as two separate services, both using the repository root:

| Railway service | Config file | Start command | Purpose |
| --- | --- | --- | --- |
| `movie-bot-controller` | `/railway.controller.toml` | `python bot.py` | Admin and catalogue bot; applies migrations before deployment |
| `movie-bot-clone-supervisor` | `/railway.clone-supervisor.toml` | `python clone_supervisor.py` | Starts the currently selected public clone as a child process |

Select each file under that Railway service's **Settings → Config as Code**.
The files share the same Dockerfile and source, but use separate start commands.
Railway currently marks Config as Code as legacy and says existing files work
until 2027-01-01; this is a convenient short-term setup, and the service
commands can also be entered directly in the Railway dashboard.

## Variables

Set these variables on both Python services. Reference the PostgreSQL service's
private `DATABASE_URL`; in Railway this is commonly `postgresql://...`, which
the app converts to the asyncpg URL it needs.

| Variable | Value |
| --- | --- |
| `BOT_TOKEN` | Main controller bot token from BotFather |
| `OWNER_TELEGRAM_ID` | Owner's numeric Telegram user ID |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` (adjust `Postgres` to the service name) |
| `ENVIRONMENT` | `production` |
| `BOT_ROLE` | `controller` |
| `CLONE_SUPERVISOR_ENABLED` | `false` (the separate supervisor service owns clone startup) |
| `TOKEN_ENCRYPTION_KEY` | One Fernet key shared by both services; preserve it for the life of the clone-token records |
| `STORAGE_CHANNEL_ID` | Telegram storage channel ID |
| `MOVIE_UPLOAD_CHANNEL_ID` | Movie upload channel ID, or `0` if unused |
| `TIMEZONE` | `Asia/Kolkata` |
| `LOG_LEVEL` | `INFO` |

Add any other settings the application uses, such as FSub channel values, via
the bot's admin commands after startup. Set secrets in Railway's Variables UI;
do not commit `.env` or paste secrets into GitHub.

## First deployment

1. Back up any database you intend to reuse. A new Railway database starts
   empty; it will not contain the existing catalogue or user records.
2. Deploy `movie-bot-controller` first. Its pre-deploy command runs
   `alembic upgrade head` once before starting the bot.
3. After the controller is running, deploy `movie-bot-clone-supervisor`.
4. In the controller's private chat, send `/clone`, then the separate token
   message for the new public bot. Add that bot as administrator to the storage
   and required FSub channels.
5. Send `/cloneactivate @username` to start it. The supervisor service must be
   running for activation to launch the public clone.

The clone child uses the same container image and shared PostgreSQL database.
Its token stays encrypted in `bot_instances`; the supervisor passes only the
clone row ID to the child process.

## Updating

Push source changes to the connected GitHub repository. Railway rebuilds both
services from the same commit. The controller's pre-deploy migration runs
before its new process starts; the supervisor config intentionally does not run
migrations, avoiding a migration race. Keep the encryption key unchanged when
updating the services.
