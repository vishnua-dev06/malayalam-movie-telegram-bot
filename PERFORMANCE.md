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

## FSub: second join request closes the prompt and continues

Cause: the join-request handler confirmed a channel but only committed after
editing the prompt on Telegram. A second request arriving in that window read
the first one as still missing, so neither handler queued the continuation and
the button stayed. The prompt was also sent before its session was saved, so a
fast tap could be dropped silently.

Now (`register_join_request`, `reconcile_session`):

- Confirmation is committed first. Completion is then decided in a second
  transaction that locks the session's sentinel row, so simultaneous requests
  are evaluated one after another and exactly one creates the job.
- No Telegram call runs while a transaction is open. Prompt edit/delete and the
  worker wake-up happen after commit.
- `send_fsub_prompt` saves the whole session in one transaction while the
  prompt is being sent, then stores the message id and re-checks, so a request
  that beat the message id still closes the prompt.
- A join request with no live prompt is saved as CONFIRMED for that channel, so
  the user's next message passes verification (Telegram does not resend the
  event when a request is already pending).
- A new prompt closes the user's older unfinished prompts and deletes their
  buttons. Confirmed counts used by channel rotation are unchanged.
- Sessions are tagged `fb<bot_id>_...`; a bot's continuation worker only claims
  its own jobs. Older untagged jobs can still be claimed by either bot.

## File and broadcast sending

- The fixed 0.25 s pause between files is gone. The Bot API session already
  spaces requests and waits out flood control. Files are still sent in order.
- Outgoing calls use two lanes on one shared rate budget. File sends, media
  copies and broadcast sends are bulk. A menu reply waits behind at most one
  bulk slot, not the whole queue of other users' file sends.
- Broadcasts send to 6 recipients at once instead of one at a time. The session
  pacing still sets the overall rate. Unsent recipients are released on
  shutdown.

No end-to-end timing was measured. A busy bot is still limited by Telegram's
send rate (about 20 requests per second per process here).
