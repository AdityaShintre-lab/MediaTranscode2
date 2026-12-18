# Backend image for Render: Python + FFmpeg + gunicorn. The frontend is hosted on Vercel and is
# deliberately NOT copied in (see .dockerignore).
FROM python:3.12-slim

# FFmpeg also provides ffprobe, which the backend uses to read video details.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt constraints.txt .
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

COPY backend ./backend

# Run as a normal user. app.py creates /app/uploads and /app/converted next to backend/.
RUN useradd --create-home appuser \
    && mkdir -p /app/uploads /app/converted \
    && chown -R appuser /app
USER appuser

ENV PYTHONUNBUFFERED=1

# ONE worker on purpose: job progress lives in this process's memory, so a second worker
# process would not see jobs created by the first. Threads give concurrent requests
# (polling while an upload is in progress) inside that single process.
# Render supplies $PORT; 10000 is only the fallback. Never log query strings containing media tokens.
CMD ["sh", "-c", "exec gunicorn --chdir backend --bind 0.0.0.0:${PORT:-10000} --workers 1 --worker-class gthread --threads 8 --timeout 900 --graceful-timeout 30 --access-logfile - --access-logformat '%(h)s %(m)s %(U)s %(s)s %(b)s %(L)s' app:app"]
