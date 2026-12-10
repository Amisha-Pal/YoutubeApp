# YouTube Clone

Full-stack video platform: Django REST + Channels backend, React (Vite) frontend.

## Features
Upload with progress bar (Celery compresses with FFmpeg, then builds 360p–1080p versions and a thumbnail), public/unlisted/private videos, playback with quality switching, theater/PiP, autoplay; likes/dislikes, comments with replies and reactions; channels with customization and subscriptions; subscription feed, trending, liked videos, Shorts (vertical or square, ≤60 s) with a Home shelf and a swipeable Shorts viewer, category pages; playlists; search with filters; real-time notifications (WebSocket) with preferences; watch history and Watch Later; JWT auth with refresh rotation, logout and password reset.

## Requirements
Python 3.12+, Node 20+, PostgreSQL, Redis, FFmpeg.

## Backend
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # edit values
python manage.py migrate
python manage.py runserver            # API + WebSocket (Daphne)
celery -A config worker -l info       # video compression + processing (separate shell)
python manage.py test                 # backend tests (never touch Tigris)
```

**Windows (PowerShell)**
```powershell
cd backend
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env                # edit values; keep the file UTF-8
python manage.py migrate
python manage.py runserver
celery -A config worker -l info -P solo   # second terminal; -P solo is required on Windows
```
Redis: use Memurai or Redis in WSL/Docker on `127.0.0.1:6379`. FFmpeg: install a build (e.g. `winget install Gyan.FFmpeg`) and make sure `ffmpeg` and `ffprobe` are on `PATH`, or set `FFMPEG_PATH` / `FFPROBE_PATH`. Restart the Celery worker after changing `videos/tasks.py` or `videos/compression.py`.

**Checks before a release**
```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
cd ../frontend && npm run lint && npm run build
```

## Frontend
```bash
cd frontend
npm ci
cp .env.example .env.local   # optional; defaults to http://127.0.0.1:8000/api/
npm run dev
npm run lint && npm run build
```

## Production checklist
- `DJANGO_DEBUG=False`, a strong `DJANGO_SECRET_KEY` (startup fails on the default), real `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `FRONTEND_URL`.
- Serve behind HTTPS (HSTS, secure cookies and SSL redirect are on when `DEBUG` is off).
- Configure SMTP (`EMAIL_*`) for password-reset emails.
- Run `python manage.py collectstatic` (WhiteNoise serves it when `DEBUG` is off).
- Media: set `AWS_STORAGE_BUCKET_NAME` and the other `AWS_*` values (see `backend/.env.example`) to store uploads in Tigris. Without a bucket, media stays in `MEDIA_ROOT`; serve it via your web server or `SERVE_MEDIA=True`.
- Build the frontend with `VITE_API_BASE_URL` (and optional `VITE_WS_BASE_URL`) pointing at the API.

## Deploying (Render + Vercel + Tigris)
**Backend web service (Render)**

The worker must read the originals the web process stages on local disk, and separate Render services never share a disk. So the API (Daphne) and the Celery worker run **in one Docker web service** with one persistent disk:

- `backend/Dockerfile` installs FFmpeg and the requirements and runs `collectstatic`. `backend/start.sh` is the start command: it re-queues videos left in `processing` (`python manage.py resume_processing`), then starts the Celery worker and Daphne. If either process dies, it stops the other and exits non-zero, so Render restarts the whole service. On a deploy or restart (SIGTERM) it stops both cleanly.
- `render.yaml` describes the service, Redis (Key Value, `noeviction`) and Postgres. It deploys nothing by itself; use it only if you create a Blueprint from it. To change an existing service by hand instead: Runtime **Docker**, Root Directory `backend`, Pre-Deploy Command `python manage.py migrate --noinput`, Health Check Path `/healthz/`, a **disk** mounted at `/var/data` with `UPLOAD_STAGING_ROOT=/var/data/upload_staging`, and `CELERY_WORKER_CONCURRENCY=1`.
- A persistent disk needs a paid instance. Plan about 1 GB RAM per FFmpeg job plus about 300 MB for Daphne; Standard (2 GB) fits concurrency 1.
- `/healthz/` returns 200 when the process is up and the database answers (503 otherwise). It answers before host checks and the HTTPS redirect, so Render's internal check works.
- Without Docker (native Python runtime) FFmpeg is not installed, so compression fails; use the Docker service.
- Daphne is required for the notification WebSocket; gunicorn/WSGI cannot serve `/ws/`.
- Env: `DJANGO_DEBUG=False`, `DJANGO_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `CORS_ALLOWED_ORIGINS=https://<app>.vercel.app`, `FRONTEND_URL=https://<app>.vercel.app`, Tigris `AWS_*` values. Render's own hostname (`RENDER_EXTERNAL_HOSTNAME`) is added to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` automatically; add any custom domain to `DJANGO_ALLOWED_HOSTS`.

**Video pipeline and Celery worker**
- An upload is saved to `UPLOAD_STAGING_ROOT` on local disk (default `backend/upload_staging/`), never to the bucket. The API answers right away with `status=processing`, `processing_stage=compressing`.
- The worker compresses it with FFmpeg (H.264 CRF 23, AAC 128k, fast-start MP4, longest side capped at 1920 px, no upscaling, rotation applied, metadata stripped), uploads **only the compressed MP4** to Tigris as `video_file`, builds the 360p–1080p renditions and thumbnail from that same local file, publishes the video and deletes the staged original. Failures set `status=failed` with a readable `processing_error`.
- **The worker must read the web service's `UPLOAD_STAGING_ROOT`.** On Render that means `start.sh` in one service (above). A separate worker only works where both share a disk (same VM, a Docker volume, NFS).
- Restarts: Celery acknowledges a task only after it finishes, and every step is safe to repeat, so an interrupted video is picked up again by the redelivered task or by `resume_processing` at startup. Without a persistent disk the staged original is lost on restart and the video is marked failed ("re-upload").
- FFmpeg and FFprobe must be installed (`apt-get install -y ffmpeg` in a Docker image, or a static build). They are found on `PATH`; set `FFMPEG_PATH` / `FFPROBE_PATH` otherwise.
- Disk: keep free space of about 3× the largest upload (original, compressed copy, one rendition) plus `COMPRESSION_MIN_FREE_MB` (200).
- Concurrency: each FFmpeg run already uses all cores, so use 1 task per 2–4 CPUs and about 1 GB RAM per task (`CELERY_WORKER_CONCURRENCY`, default 2). On Windows use `celery -A config worker -l info -P solo`. `FFMPEG_THREADS` limits FFmpeg's threads when the web server shares the CPU.
- Upload limits: `MAX_VIDEO_SIZE` is 500 MB; any proxy in front of Django must allow that body size and a request time long enough to send it. Uploads stream to disk (`FILE_UPLOAD_TEMP_DIR` beside the staging area), not into RAM.
- Tunables (env): `COMPRESSION_CRF`, `COMPRESSION_PRESET`, `COMPRESSION_MAX_DIMENSION`, `COMPRESSION_AUDIO_BITRATE`, `COMPRESSION_TIMEOUT` (seconds, default 3600), `CELERY_VISIBILITY_TIMEOUT` (default 21600; must exceed the longest task).

**Frontend (Vercel)**
- Root `frontend`, build `npm run build`, output `dist`. `vercel.json` rewrites all routes to `index.html` so deep links such as `/watch/5` work after a refresh.
- Env: `VITE_API_BASE_URL=https://<api>.onrender.com/api/` (WebSocket URL defaults to `wss://<api>.onrender.com`).

**Media checks**
- `AWS_S3_CUSTOM_DOMAIN` is only used with a public bucket (`AWS_QUERYSTRING_AUTH=False`); custom-domain URLs are never signed.
- Copy existing `MEDIA_ROOT` files to the bucket before enabling Tigris; `python manage.py audit_media [ids...]` lists, read-only, which originals, thumbnails and qualities each video can reach in storage and in `MEDIA_ROOT`.

**Troubleshooting**

| Symptom | Cause and fix |
|---|---|
| Upload stays "Compressing" | No worker running, or it can't reach Redis. Start `celery -A config worker` (`-P solo` on Windows), check `REDIS_URL`, then run `python manage.py resume_processing`. |
| "The uploaded file is no longer on the server. Please upload it again." | The worker can't see the staged original: separate disks, or a restart without a persistent disk. Run the worker beside the web process on the same disk. |
| "Video processing is unavailable: FFmpeg …" | FFmpeg/FFprobe not found. Install it or set `FFMPEG_PATH` / `FFPROBE_PATH`. |
| `DisallowedHost` / 400 on Render | Add the domain to `DJANGO_ALLOWED_HOSTS`; Render's own hostname is added automatically. |
| CORS error in the browser | Add the exact frontend origin (scheme, host, no trailing slash) to `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS`. |
| WebSocket fails to connect | The API must run under Daphne, and `VITE_WS_BASE_URL` (or the default derived from `VITE_API_BASE_URL`) must use `wss://` in production. |
| Video plays then stops after hours | Signed Tigris links expire (`AWS_QUERYSTRING_EXPIRE`, default 6 h); the player fetches fresh links on error. |
| Existing vertical videos not listed as Shorts | Their size was never measured: `python manage.py backfill_video_dimensions` (dry run), then `--apply`. |
| Pages error after pulling | Run `python manage.py migrate`. |
