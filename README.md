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
celery -A config worker -l info       # video processing (separate shell)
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

**Celery worker (Render background worker)**
- Same build and env as the web service. Start: `celery -A config worker -l info`.
- The worker has its own disk, so Tigris storage is required in production: the worker downloads the upload to a temp file, runs FFmpeg, and uploads the thumbnail and qualities to the bucket. FFmpeg must be installed (e.g. Docker image or a build step).

**Frontend (Vercel)**
- Root `frontend`, build `npm run build`, output `dist`. `vercel.json` rewrites all routes to `index.html` so deep links such as `/watch/5` work after a refresh.
- Env: `VITE_API_BASE_URL=https://<api>.onrender.com/api/` (WebSocket URL defaults to `wss://<api>.onrender.com`).

**Media checks**
- `AWS_S3_CUSTOM_DOMAIN` is only used with a public bucket (`AWS_QUERYSTRING_AUTH=False`); custom-domain URLs are never signed.
- Copy existing `MEDIA_ROOT` files to the bucket before enabling Tigris; `python manage.py audit_media [ids...]` lists, read-only, which originals, thumbnails and qualities each video can reach in storage and in `MEDIA_ROOT`.
