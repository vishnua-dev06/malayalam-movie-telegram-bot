# Malayalam Movie Telegram Bot

A Telegram bot for browsing and delivering a Malayalam movie catalogue. It uses
PostgreSQL for catalogue and bot data, Telegram channels for stored media, and
aiogram for Telegram updates.

## What it can do

- Browse movies by category and release year using the menu buttons.
- Deliver movie files stored in a Telegram channel.
- Manage movie uploads and catalogue entries with admin tools.
- Require channel membership and resume a user's previous action after joining.
- Send broadcasts and configure captions and an optional log channel.
- Run a private controller bot and one active public clone bot with a shared
  PostgreSQL catalogue.

## You will need

- Python 3.12 for a local run, or Docker for container deployment.
- A PostgreSQL database.
- A Telegram bot token from [@BotFather](https://t.me/BotFather).
- A Telegram channel where the bot can access the catalogue media.

## Run locally

Open PowerShell or a terminal in the project folder.

1. Create and activate a virtual environment:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   On macOS or Linux, use `python3.12 -m venv .venv` and
   `source .venv/bin/activate`.

2. Install the project packages:

   ```sh
   python -m pip install -r requirements.txt
   ```

3. Create a local `.env` file in the project folder. Set these values for your
   own test bot and database:

   ```dotenv
   BOT_TOKEN=replace_with_your_test_bot_token
   OWNER_TELEGRAM_ID=replace_with_your_telegram_user_id
   STORAGE_CHANNEL_ID=replace_with_your_channel_id
   DATABASE_URL=your_postgresql_connection_string
   TOKEN_ENCRYPTION_KEY=replace_with_a_generated_fernet_key
   ENVIRONMENT=development
   LOG_LEVEL=INFO
   TIMEZONE=Asia/Kolkata
   ```

   Generate an encryption key with:

   ```sh
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Replace every placeholder before running. Use the connection string from
   your PostgreSQL provider and URL-encode special characters in its password.
   Keep `.env` private; do not commit it or paste its contents into chat.

4. Apply database migrations and start the bot:

   ```sh
   alembic upgrade head
   python bot.py
   ```

   The Docker image runs the migration command before starting the bot.

## Deploy with a controller and clone

The controller is for private admin commands. The active clone serves public
users. Both use the same PostgreSQL database, and only one clone is active at a
time.

### Koyeb

Use one Koyeb Web service built from the repository's Dockerfile. Configure the
main controller token and the required environment variables in Koyeb's
Variables/Secrets settings. For the controller-plus-clone setup, set:

```text
BOT_ROLE=controller
CLONE_SUPERVISOR_ENABLED=true
ENVIRONMENT=production
```

Keep the service at **one instance**. The clone supervisor runs inside this
service; do not also run a separate clone-supervisor service. Each Telegram bot
token must have only one running poller. See
[`CLONE_DEPLOYMENT.md`](CLONE_DEPLOYMENT.md) before activating a clone.

### Railway

The Railway setup uses separate controller and clone-supervisor services. Use
the included service configuration files and follow
[`RAILWAY_DEPLOYMENT.md`](RAILWAY_DEPLOYMENT.md). Keep each service at one
replica.

### Broadcast to clone users

Start a broadcast from the private controller with
`/broadcast your announcement`. To copy a Telegram message, reply to it with
`/broadcast`; use `/broadcast 500` as the reply to skip the first 500 eligible
users. Confirm the preview. The active clone sends the broadcast to users who
have started that clone, and the controller updates the same message with live
progress. `/broadcast_status` shows the latest progress from the controller;
admins can also use `/status` on the clone to see its eligible user count and
broadcast status.

For replied-to media, the controller stages a copy in `STORAGE_CHANNEL_ID` and
the clone copies it to recipients. Keep this channel private and add both bots
as administrators with permission to post/copy messages. The staged message is
removed after the campaign finishes when Telegram allows it. Apply the latest
database migration (`alembic upgrade head`, currently revision 018) before
using this feature.

### Production setup reminders

- Set `DATABASE_URL`, `BOT_TOKEN`, `OWNER_TELEGRAM_ID`, `STORAGE_CHANNEL_ID`,
  and `TOKEN_ENCRYPTION_KEY` in the hosting provider's secret settings.
- Keep the same `TOKEN_ENCRYPTION_KEY` when updating a deployment; it is needed
  to read clone tokens already stored in the database.
- Back up an existing database before applying migrations. Deployments should
  run `alembic upgrade head` before the bot starts.
- Add the bot or clone as an administrator in the storage and required
  subscription channels.

## Response timing

- `/ping` measures the bot server's round trip to Telegram. It is not the
  user's own connection ping or the total time for a catalogue request.
- Set `BOT_TIMING_ENABLED=true` temporarily to log handler, database, and
  Telegram timings for updates.
- With timing enabled, SQL statements taking 100 ms or more also produce a
  `SLOW_SQL` log. It shows the query shape without bound parameter values.

## Troubleshooting

### `TelegramConflictError: terminated by other getUpdates request`

More than one process is polling the same bot token. Check for multiple
instances, old services, or a separate clone supervisor. Use one poller per
token and one Koyeb instance for the embedded-supervisor setup.

### Database connection or migration errors

Check that `DATABASE_URL` points to the intended PostgreSQL database and that
the hosting service can reach it. Back up production data before changing
migrations or moving databases.

### Clone starts but does not reply

Confirm that the clone is activated, the clone supervisor is running, and the
clone token is not being polled by another service. Follow the checks in
[`CLONE_DEPLOYMENT.md`](CLONE_DEPLOYMENT.md).

## Project folders

- `app/` — bot handlers, database models, and services.
- `migrations/` — Alembic database migrations.
- `tests/` — regression and feature tests.
- `bot.py` — controller, single-bot, and clone process entry point.
- `clone_supervisor.py` — optional separate supervisor entry point, used by
  the Railway layout.
