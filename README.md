# YouTube Clone

Full-stack video platform: Django REST + Channels backend, React (Vite) frontend.

## Features
Upload (background processing: duration, thumbnail, 360p/720p), public/unlisted/private videos, playback with quality switching, theater/PiP, autoplay; likes/dislikes, comments with replies and reactions; channels with customization and subscriptions; subscription feed, trending, liked videos, Shorts (≤60s) and category pages; playlists; search with filters; real-time notifications (WebSocket) with preferences; watch history and Watch Later; JWT auth with refresh rotation, logout and password reset.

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
celery -A config worker -l info       # video compression + processing (separate shell; add -P solo on Windows)
python manage.py test                 # backend tests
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
- Build: `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate`
- Start: `daphne -b 0.0.0.0 -p $PORT config.asgi:application` (Daphne is required for the notification WebSocket; gunicorn/WSGI cannot serve `/ws/`).
- Env: `DJANGO_DEBUG=False`, `DJANGO_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `CORS_ALLOWED_ORIGINS=https://<app>.vercel.app`, `FRONTEND_URL=https://<app>.vercel.app`, Tigris `AWS_*` values. Render's own hostname (`RENDER_EXTERNAL_HOSTNAME`) is added to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` automatically; add any custom domain to `DJANGO_ALLOWED_HOSTS`.

**Video pipeline and Celery worker**
- An upload is saved to `UPLOAD_STAGING_ROOT` on local disk (default `backend/upload_staging/`), never to the bucket. The API answers right away with `status=processing`, `processing_stage=compressing`.
- The worker compresses it with FFmpeg (H.264 CRF 23, AAC 128k, fast-start MP4, longest side capped at 1920 px, no upscaling, rotation applied, metadata stripped), uploads **only the compressed MP4** to Tigris as `video_file`, builds the 360p–1080p renditions and thumbnail from that same local file, publishes the video and deletes the staged original. Failures set `status=failed` with a readable `processing_error`.
- **The worker must read the web service's `UPLOAD_STAGING_ROOT`.** A Render background worker has its own disk, so on Render run the worker in the web service: start command `celery -A config worker -l info --concurrency 1 & daphne -b 0.0.0.0 -p $PORT config.asgi:application`, with a persistent disk mounted at `UPLOAD_STAGING_ROOT` if originals should survive a restart. A separate worker only works where both services share a disk (same VM, a Docker volume, NFS).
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
