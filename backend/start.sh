#!/usr/bin/env bash
# Render start command: Daphne and the Celery worker in one container, so the worker
# can read the originals the web process stages on the same (persistent) disk.
# If either process exits, the other is stopped and the script exits non-zero, so
# Render restarts the whole service. SIGTERM (deploy/restart) stops both cleanly.
set -uo pipefail
cd "$(dirname "$0")"

mkdir -p "${UPLOAD_STAGING_ROOT:-upload_staging}"

# Re-queue videos interrupted by the last shutdown (staged originals are on the disk).
python manage.py resume_processing || echo "resume_processing failed; continuing" >&2

celery -A config worker -l info --concurrency "${CELERY_WORKER_CONCURRENCY:-1}" &
worker=$!
daphne -b 0.0.0.0 -p "${PORT:-8000}" config.asgi:application &
web=$!

stop() {
  trap - TERM INT
  kill -TERM "$web" "$worker" 2>/dev/null
  wait "$web" 2>/dev/null
  wait "$worker" 2>/dev/null
}
trap 'echo "Shutting down web and worker" >&2; stop; exit 0' TERM INT

wait -n "$web" "$worker"
status=$?
echo "A process exited with status $status; stopping the other so Render restarts the service." >&2
stop
exit $(( status == 0 ? 1 : status ))
