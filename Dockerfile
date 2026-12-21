FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

RUN groupadd --system --gid 1000 botuser \
    && useradd --system --uid 1000 --gid 1000 --home-dir /app --shell /usr/sbin/nologin botuser

COPY . .

RUN mkdir -p data/backups && chown -R botuser:botuser /app

USER botuser

STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os, sys, urllib.request; enabled=os.getenv('HEALTH_CHECK_ENABLED','true').strip().lower() not in {'0','false','no','off'}; port=int(os.getenv('PORT','8000')); sys.exit(0) if (not enabled or port<=0) else None; r=urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3); sys.exit(0 if r.status==200 else 1)"

# MongoDB indexes are ensured by the bot during startup.
CMD ["python", "bot.py"]
