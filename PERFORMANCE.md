# Response timing and short-lived caches

## What this change does

- The existing aiogram/aiohttp session keeps idle HTTPS sockets for 60 seconds.
  Each bot process calls `getMe` about every 30 seconds and executes `SELECT 1`
  on a pooled database connection about every 45 seconds. These two bounded
  keep-alives are stopped with the bot process.
- SQLAlchemy reuses its connections for up to 30 minutes (`pool_recycle=1800`);
  startup's existing database check opens and returns a connection to the pool.
- FSub channel configuration and catalogue page results live in bounded local
  caches for up to 8 seconds. Writes committed in the same process invalidate
  the matching cache immediately. A write made by the other bot process can
  remain visible as stale data for at most the 8-second TTL.
- The main bot caches active-admin presence only for drawing the menu button.
  Same-process admin changes invalidate it on commit; cross-process changes can
  leave that display hint stale for up to 5 seconds. Authorization checks still
  query the database. No membership, confirmed join-request, or block state is
  cached.
- FSub's confirmed-request lookup overlaps Telegram membership requests. If the
  database quickly confirms a pending request, its still-running membership
  call is cancelled; if Telegram already received it, its result is ignored.
- `/start` sends the menu before saving profile/activity data. A bounded queue
  handles that write; a full queue drops only the nonessential activity update.
  Shutdown drains the queue for up to five seconds, so an abrupt stop or a
  database outage can also leave some queued activity updates unwritten.
  Known users use a direct update instead of a SELECT-then-update upsert. Their
  persisted block flag is still cleared on each `/start`.

## Optional timing logs

Set `BOT_TIMING_ENABLED=true` in the service environment and restart the
process. Each update then logs `handler_ms`, `db_ms`, `telegram_ms`, and total
`update_ms`, with no user or chat identifiers. `handler_ms` is the complete
time spent dispatching that update; the DB and Telegram values are component
durations and can overlap when work runs concurrently. `telegram_ms` includes
this process's Bot API request duration (including rate-limit waits), not the
user's device-to-Telegram network latency. SQL statements taking at least 100 ms
also emit a `SLOW_SQL` record with the query shape; literal values and bound
parameters are not logged. This timing covers SQL execution after a connection
is checked out, not time waiting for a pool connection. Leave the variable
unset or false to keep timing instrumentation off.

## `/ping`

`/ping` works on both the controller and public clone, bypasses FSub, and does
not access PostgreSQL or call `getChatMember`. The reported send time measures
the bot process's round trip for its initial Telegram message; it is not the
user's own connection ping. Repeated requests from one user are suppressed for
3 seconds, with a bounded cooldown map.

These changes target avoidable idle handshakes and repeated reads. No end-to-end
latency benchmark or Telegram runtime test is claimed; Telegram, network path,
Koyeb scheduling, and required membership checks remain outside local handler
control.
