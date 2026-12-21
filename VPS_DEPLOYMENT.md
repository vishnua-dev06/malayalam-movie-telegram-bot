# Deploying on a Linux VPS (MongoDB)

Use the `mongodb-migration` branch for MongoDB deployments (`origin/main` is the
legacy PostgreSQL branch).

`docker-compose.vps.yml` runs the bot as a **single container** using the
embedded clone supervisor and reads `DATABASE_URI` / `DATABASE_NAME` directly
from `.env` without overriding them. It binds the health check endpoint to
`127.0.0.1` only, enables log rotation (`10m` x 5 files), runs as non-root UID
`1000`, uses `init: true` for clean `SIGTERM` shutdown and clone child reaping,
and keeps restarts automatic (`unless-stopped`).

## Quick start (Docker Compose — recommended)

1. Ensure `.env` exists in the repository root (start from `.env.example`):

   ```bash
   cp .env.example .env
   chmod 600 .env
   ```

   Required values in production:
   - `BOT_TOKEN`
   - `OWNER_TELEGRAM_ID`
   - `STORAGE_CHANNEL_ID`
   - `DATABASE_URI` (MongoDB Atlas `mongodb+srv://...` or `mongodb://mongo:27017` for local Docker MongoDB)
   - `DATABASE_NAME`
   - `TOKEN_ENCRYPTION_KEY` (generate once with `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and keep it unchanged)
   - `ENVIRONMENT=production`
   - `BOT_ROLE=single` (or `controller` for a private admin controller + public clone)
   - `CLONE_SUPERVISOR_ENABLED=true`

2. Deploy with the helper script:

   ```bash
   bash deploy/vps/deploy.sh
   ```

   Or run Docker Compose directly:

   ```bash
   mkdir -p data/backups && chown -R 1000:1000 data/backups
   docker compose -f docker-compose.vps.yml up -d --build --remove-orphans
   ```

   For an optional self-hosted MongoDB container on the same VPS, set
   `DATABASE_URI=mongodb://mongo:27017` in `.env` and add `--profile local-mongo`
   (the helper script enables this automatically):

   ```bash
   docker compose -f docker-compose.vps.yml --profile local-mongo up -d --build
   ```

## Health checks

The container exposes two HTTP endpoints bound on host loopback
(`127.0.0.1:${PORT:-8000}`):

- `GET /live` (or `/`) — fast process liveness probe (`200 OK`, no DB call).
- `GET /health` (or `/ready`) — checks MongoDB connectivity (`200 OK` or `503 Service Unavailable`).

Check from the VPS:

```bash
curl -i http://127.0.0.1:8000/health
docker logs --tail 50 malayalam-movie-bot
```

Set `PORT=8001` (or any free port) in `.env` if another bot already uses `8000`.
Set `HEALTH_CHECK_ENABLED=false` to disable the embedded HTTP server.

## Updating

```bash
git pull origin mongodb-migration
bash deploy/vps/deploy.sh
```

Always keep the same `TOKEN_ENCRYPTION_KEY` across updates.

## Alternative: systemd (without Docker)

Requires Python 3.12+ on the host:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
sudo cp deploy/vps/malayalam-movie-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now malayalam-movie-bot
sudo journalctl -u malayalam-movie-bot -f
```

## Troubleshooting

- **`TelegramConflictError: terminated by other getUpdates request`** — Another
  host (Koyeb, Railway, or another container/service) is polling the same
  `BOT_TOKEN`. Stop the old poller; run only one instance per token.
- **Database connection failure** — Verify `DATABASE_URI`, Atlas IP access list
  (allow the VPS IP), and `DATABASE_NAME`.
- **Backup `PermissionError`** — Run `chown -R 1000:1000 data/backups` so the
  non-root container user (`botuser`) can write to the mounted backup folder.
