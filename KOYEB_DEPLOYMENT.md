# Koyeb Deployment Guide

This project includes a `Dockerfile` that works out of the box on **Koyeb**.

## 1. Prerequisites
- A GitHub repository connected to Koyeb (`malayalam-movie-telegram-bot`)
- A PostgreSQL database (e.g. Supabase `DATABASE_URL` with `postgresql+asyncpg://...`)
- Your Telegram `BOT_TOKEN`, `OWNER_TELEGRAM_ID`, `STORAGE_CHANNEL_ID`, and `TOKEN_ENCRYPTION_KEY`

## 2. Deploy Controller Bot on Koyeb
1. In the Koyeb dashboard, click **Create App** → **GitHub**.
2. Select your repository (`malayalam-movie-telegram-bot`) and branch (`main`).
3. Under **Builder**, choose **Dockerfile** (uses `/Dockerfile`).
4. Under **Service type**, choose **Worker** (recommended for Telegram polling bots so no HTTP health-check port is required).
5. Set **Run command** (or Docker CMD override) to:
   ```sh
   sh -c "alembic upgrade head && python bot.py"
   ```
6. Add the environment variables from `.env.example` / your `.env`:
   - `BOT_TOKEN`
   - `OWNER_TELEGRAM_ID`
   - `STORAGE_CHANNEL_ID`
   - `DATABASE_URL`
   - `ENVIRONMENT=production`
   - `LOG_LEVEL=INFO`
   - `TIMEZONE=Asia/Kolkata`
   - `TOKEN_ENCRYPTION_KEY`
   - `BACKUP_DIRECTORY=data/backups`
   - `BACKUP_RETENTION_DAYS=14`
   - `DEFAULT_SEARCH_BOT_URL`
   - `MOVIES_PER_ROW=2`
   - `CATALOGUE_PAGE_SIZE=20`
7. Click **Deploy**.

## 3. (Optional) Deploy Clone Supervisor on Koyeb
If you use clone bots:
1. Add a second **Worker** service in the same Koyeb App pointing to the same repo and `Dockerfile`.
2. Set its **Run command** to:
   ```sh
   python clone_supervisor.py
   ```
3. Copy the same environment variables (`DATABASE_URL`, `TOKEN_ENCRYPTION_KEY`, `ENVIRONMENT=production`, etc.).

## 4. Local Docker Usage
To run locally with Docker Compose:
```sh
docker compose up -d --build
```
