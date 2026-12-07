# Private controller and public clone bots

## Koyeb single-service setup

For Koyeb, use the existing Web service with `BOT_ROLE=controller`,
`CLONE_SUPERVISOR_ENABLED=true`, and start command `python bot.py`. The main
bot remains the private admin/controller; the activated clone is the public
user-facing bot. Supervision starts inside the existing service, so a separate
Koyeb Worker is not needed. Both bot processes share that instance's CPU and
memory. Keep the service to one instance/replica so it does not launch
duplicate pollers.

Keep the existing database URL and token encryption key configured, and apply
migration 018 before activation. Set `CLONE_SUPERVISOR_ENABLED=false` only if
you are running a separate clone supervisor service. Do not run both the
embedded and separate supervisors against the same database.

Configure secrets in Koyeb Variables/Secrets; this source no longer contains
the old credentials from `info.py`. At minimum configure `BOT_TOKEN`,
`OWNER_TELEGRAM_ID`, `STORAGE_CHANNEL_ID`, `DATABASE_URL`,
`TOKEN_ENCRYPTION_KEY`, and `ENVIRONMENT=production`. Also set
`BOT_ROLE=controller` and `CLONE_SUPERVISOR_ENABLED=true` for this Koyeb layout.

For Railway worker deployment, follow [RAILWAY_DEPLOYMENT.md](RAILWAY_DEPLOYMENT.md).

This feature keeps the private admin controller and public clone in separate
processes. The controller does not handle catalogue traffic. One public clone
can be active at a time; additional registered clones stay on standby. The
catalogue, media records, and Telegram storage channel remain shared in the
existing PostgreSQL database.

## Requirements

- Apply migration 018 before starting the updated services.
- Keep the existing `TOKEN_ENCRYPTION_KEY`; it is used to encrypt clone tokens.
- Add each public clone as an administrator to the media storage channel and
  every configured Force Subscribe channel (including fallback channels). If a
  log channel is configured, add clones there as administrators too.
- Telegram file IDs belong to a bot. The shared storage-channel copy fallback
  is what allows another bot to send the same catalogue files.

## Setup notes

Back up the database first and apply migration 018 before activating a clone.

The controller remains the private admin bot. Do not configure the clone token
in `.env`; it is entered in the private `/clone` flow, encrypted in the
database, and read by the supervisor-launched child process. Clone process
arguments contain only the database row ID, never a token.

## Admin flow

- Send `/clone` to the controller in a private chat, then send the clone's bot
  token as the next message. The controller attempts to delete the token
  message before validating or storing it. It aborts if Telegram does not allow
  that deletion. The token is encrypted before it reaches the database and is
  never echoed or written to logs. Deletion cannot remove copies already shown
  in notifications or on another signed-in device. Do not send the token as a
  `/clone` argument.
- The clone is registered in standby. Use `/clones` to list it.
- Add that clone to the storage and FSub channels with the required admin
  permissions.
- `/cloneactivate @username` switches the public slot. The supervisor stops
  the old clone before starting the newly selected one.
- `/clonestop` stops the active public clone.

Users must press Start on the newly active bot. Existing Telegram file IDs may
not work under another bot identity; the implementation falls back to copying
the stored message from the shared storage channel.

## Broadcasts

Create and confirm campaigns from the private controller with `/broadcast`.
Text commands send text. To send a copied Telegram message, reply to it with
`/broadcast` (or `/broadcast 500` to skip the first 500 eligible recipients).
The active clone worker sends to users who started that clone and stores each
delivery result in the shared database. The controller edits its queued
broadcast message with progress; `/broadcast_status` reports a snapshot, and
admins can use `/status` on the clone for its eligible user count and current
broadcast status.

For replied-to media, the controller copies the source message into the
configured `STORAGE_CHANNEL_ID`, then the clone copies it to users. Keep that
channel private and add both bots as administrators with permission to
copy/post messages. The staged copy is deleted after completion when possible.

## Operational notes

The cutover retires queued FSub continuation and broadcast work from the prior
clone identity and temporarily excludes old users from broadcasts. A user is
eligible again after pressing Start on the new clone. This avoids sending
resumed jobs through the wrong bot identity. Only one clone is active because
the current queue and FSub tables are shared rather than partitioned per bot.

The clone refreshes captions and log-channel settings from the database every
20 seconds. Clone traffic and queue workers run in a separate process, so they
do not share the controller's event loop. No clone is started until one is
explicitly activated.

## Duplicate-poller guard and restart behaviour

Telegram allows one `getUpdates` consumer per bot token. Before polling, the
clone process takes a short lease stored in the existing `settings` table under
`clone_poller_lease_<bot_id>` (no schema change, no token material). It renews
the lease every 15 seconds (TTL 45 seconds). A second process for the same
clone, such as an overlapping deployment or a stray supervisor, waits up to
about a minute for the lease and then exits with code 75 instead of polling. A
clone that loses its lease stops polling. The lease is released on clean
shutdown.

The supervisor restarts a clone that exits while still active with exponential
backoff (5 s up to 5 min, reset after a run of at least 60 s), and logs the exit
code. The clone refuses to start if its stored token belongs to the main bot or
does not match its registered bot id. The clone process uses a small database
pool (3 + 2 overflow) because it shares the instance and database limits.
