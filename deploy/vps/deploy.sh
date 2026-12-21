#!/usr/bin/env bash
set -euo pipefail

# Idempotent VPS deployment helper for docker-compose.vps.yml.
# Reads .env without printing secret values.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${REPO_ROOT}"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: docker is not installed or not in PATH." >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: docker compose plugin is not available." >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  echo "ERROR: .env not found in ${REPO_ROOT}. Copy .env.example to .env and fill in secrets." >&2
  exit 1
fi

get_env_val() {
  local key="$1"
  grep -E "^${key}=" .env | tail -n 1 | cut -d= -f2- | tr -d '\r' || true
}

required_keys=(BOT_TOKEN DATABASE_URI DATABASE_NAME)
env_mode="$(get_env_val ENVIRONMENT)"
if [[ "${env_mode,,}" == "production" || -z "${env_mode}" ]]; then
  required_keys+=(STORAGE_CHANNEL_ID TOKEN_ENCRYPTION_KEY)
fi

missing=()
for key in "${required_keys[@]}"; do
  val="$(get_env_val "${key}")"
  if [[ -z "${val}" ]]; then
    missing+=("${key}")
  fi
done

if (( ${#missing[@]} > 0 )); then
  echo "ERROR: Missing required .env values: ${missing[*]}" >&2
  exit 1
fi

mkdir -p data/backups
chown -R 1000:1000 data/backups

compose_args=(-f docker-compose.vps.yml)
db_uri="$(get_env_val DATABASE_URI)"
if [[ "${db_uri}" =~ ^mongodb://mongo(:|/) ]]; then
  echo "Detected local Docker MongoDB URI; enabling --profile local-mongo."
  compose_args+=(--profile local-mongo)
fi

echo "Building image and starting Malayalam Movie Telegram Bot..."
docker compose "${compose_args[@]}" up -d --build --remove-orphans

if [[ " ${compose_args[*]} " == *" local-mongo "* ]]; then
  echo "Waiting for mongo container..."
  for _ in $(seq 1 30); do
    mstatus="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' malayalam-movie-mongo 2>/dev/null || true)"
    if [[ "${mstatus}" == "healthy" ]]; then
      break
    fi
    sleep 2
  done
fi

echo "Waiting for bot container health check..."
status="unknown"
for _ in $(seq 1 45); do
  status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' malayalam-movie-bot 2>/dev/null || true)"
  if [[ "${status}" == "healthy" ]]; then
    break
  fi
  if [[ "${status}" == "unhealthy" || "${status}" == "exited" ]]; then
    echo "ERROR: Bot container status is '${status}'." >&2
    docker compose "${compose_args[@]}" logs --tail 50 bot >&2 || true
    exit 1
  fi
  sleep 2
done

echo "Container status: ${status}"
docker compose "${compose_args[@]}" ps
echo "Recent logs:"
docker compose "${compose_args[@]}" logs --tail 30 bot
