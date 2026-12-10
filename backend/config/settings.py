
import os
import sys
import tempfile
from pathlib import Path
from dotenv import load_dotenv

# Project base directory
BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables from backend/.env
load_dotenv(BASE_DIR / ".env")

# Security settings
SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY",
    "django-insecure-temporary-development-key"
)

DEBUG = os.getenv("DJANGO_DEBUG", "True").lower() == "true"

if not DEBUG and (
    SECRET_KEY.startswith("django-insecure")
    or SECRET_KEY == "change-me"
    or len(SECRET_KEY) < 32
):
    raise RuntimeError(
        "DJANGO_SECRET_KEY must be a strong, unique value (32+ chars) "
        "when DJANGO_DEBUG is False."
    )


def env_list(name, default):
    return [
        item.strip()
        for item in os.getenv(name, default).split(",")
        if item.strip()
    ]



def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost")

# Render sets RENDER_EXTERNAL_HOSTNAME (e.g. my-api.onrender.com) on every web service.
RENDER_EXTERNAL_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if RENDER_EXTERNAL_HOSTNAME and RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)

# Application definition
INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework_simplejwt.token_blacklist",

    # Third-party applications
    "rest_framework",
    "corsheaders",
    "storages",

    # YouTube application apps
    "accounts",
    "channel_app",
    "videos",

]

MIDDLEWARE = [
    "config.health.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

if not DEBUG:
    # Serves collected static files (Django admin) from Daphne on Render.
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [
                {
                    "address": os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
                    "socket_timeout": None,
                }
            ],
        },
    },
}

# PostgreSQL database configuration (DATABASE_URL, e.g. from Render, wins over DB_*)
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL:
    import dj_database_url

    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=60,
            conn_health_checks=True,
            ssl_require=env_bool("DB_SSL_REQUIRE", not DEBUG),
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "youtube_db"),
            "USER": os.getenv("DB_USER", "postgres"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
            "CONN_HEALTH_CHECKS": True,
        }
    }

# Django REST Framework
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticatedOrReadOnly",
    ],
    "DEFAULT_PAGINATION_CLASS": "config.pagination.StandardPagination",
    "PAGE_SIZE": 8,
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        *(["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": os.getenv("THROTTLE_ANON", "300/min"),
        "user": os.getenv("THROTTLE_USER", "1000/min"),
        "auth": os.getenv("THROTTLE_AUTH", "20/min"),
        "upload": os.getenv("THROTTLE_UPLOAD", "30/hour"),
    },
}

# JWT: access token 15 minutes, refresh token 7 days
from datetime import timedelta

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
}

# CORS: Vite frontend
CORS_ALLOWED_ORIGINS = env_list(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173",
)
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", ",".join(CORS_ALLOWED_ORIGINS))
if RENDER_EXTERNAL_HOSTNAME:
    render_origin = f"https://{RENDER_EXTERNAL_HOSTNAME}"
    if render_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(render_origin)

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "UserAttributeSimilarityValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "MinimumLengthValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "CommonPasswordValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "NumericPasswordValidator"
        ),
    },
]

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# Static files
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Default primary key
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Celery Configuration
CELERY_BROKER_URL = os.getenv(
    "REDIS_URL",
    "redis://127.0.0.1:6379/0"
)

CELERY_RESULT_BACKEND = os.getenv(
    "REDIS_URL",
    "redis://127.0.0.1:6379/0"
)

CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
# Run tasks inline (no worker needed) - useful for local development and tests.
CELERY_TASK_ALWAYS_EAGER = os.getenv("CELERY_TASK_ALWAYS_EAGER", "False").lower() == "true"
# A task is acknowledged only after it finishes, so a crashed worker's video is redelivered.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
# One task per worker process at a time; each FFmpeg run already uses several cores.
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_WORKER_CONCURRENCY = int(os.getenv("CELERY_WORKER_CONCURRENCY", "2"))
# Must exceed the longest task, or Redis redelivers a running task to another worker.
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "visibility_timeout": int(os.getenv("CELERY_VISIBILITY_TIMEOUT", "21600")),
}

# Video compression (runs in the Celery worker before upload to permanent storage)
COMPRESSION_CRF = int(os.getenv("COMPRESSION_CRF", "23"))
COMPRESSION_PRESET = os.getenv("COMPRESSION_PRESET", "medium")
COMPRESSION_MAX_DIMENSION = int(os.getenv("COMPRESSION_MAX_DIMENSION", "1920"))
COMPRESSION_AUDIO_BITRATE = os.getenv("COMPRESSION_AUDIO_BITRATE", "128k")
COMPRESSION_TIMEOUT = int(os.getenv("COMPRESSION_TIMEOUT", "3600"))
COMPRESSION_RETRY_CRF_STEP = int(os.getenv("COMPRESSION_RETRY_CRF_STEP", "6"))
COMPRESSION_MIN_FREE_BYTES = int(os.getenv("COMPRESSION_MIN_FREE_MB", "200")) * 1024 * 1024
# 0 lets FFmpeg pick; lower it to leave CPU for the web server on a shared machine.
FFMPEG_THREADS = int(os.getenv("FFMPEG_THREADS", "0"))

# Media Files Configuration
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", BASE_DIR / "media"))
# Serve uploaded media from Django (with Range support). In production prefer a CDN/nginx.
SERVE_MEDIA = os.getenv("SERVE_MEDIA", "False").lower() == "true"

# Originals wait here (never in MEDIA_ROOT or the bucket) until the worker has compressed them.
# The Celery worker must be able to read this directory.
UPLOAD_STAGING_ROOT = Path(os.getenv("UPLOAD_STAGING_ROOT", BASE_DIR / "upload_staging"))

# Tigris / S3-compatible object storage for uploads. Enabled when a bucket is configured.
# TIGRIS_ENABLED (the original local switch) is still honoured as an alias for USE_S3_STORAGE.
TIGRIS_ENABLED = env_bool("TIGRIS_ENABLED", False)
AWS_STORAGE_BUCKET_NAME = os.getenv(
    "AWS_STORAGE_BUCKET_NAME", "youtube-media" if TIGRIS_ENABLED else ""
).strip()
USE_S3_STORAGE = env_bool(
    "USE_S3_STORAGE", TIGRIS_ENABLED or bool(AWS_STORAGE_BUCKET_NAME)
)

# Tests must never touch real media: use a throwaway local directory even if .env enables Tigris.
# S3 tests opt in explicitly with override_settings + moto.
# manage.py test, pytest (pytest-django), or DJANGO_TESTING=1 for any other runner.
TESTING = (
    (len(sys.argv) > 1 and sys.argv[1] == "test")
    or "pytest" in sys.modules
    or env_bool("DJANGO_TESTING", False)
)
if TESTING:
    USE_S3_STORAGE = False
    # Fake credentials: even a test that forgets the moto mock cannot authenticate to Tigris.
    for _key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        os.environ[_key] = "testing"
    MEDIA_ROOT = Path(tempfile.mkdtemp(prefix="youtubeapp-test-media-"))
    UPLOAD_STAGING_ROOT = Path(tempfile.mkdtemp(prefix="youtubeapp-test-staging-"))
AWS_S3_ENDPOINT_URL = os.getenv("AWS_S3_ENDPOINT_URL", "https://t3.storage.dev").strip()
AWS_S3_REGION_NAME = os.getenv("AWS_S3_REGION_NAME", "auto").strip()
AWS_S3_CUSTOM_DOMAIN = os.getenv("AWS_S3_CUSTOM_DOMAIN", "").strip()
AWS_LOCATION = os.getenv("AWS_LOCATION", "").strip()
# Private bucket + signed URLs by default; set AWS_QUERYSTRING_AUTH=False for a public bucket.
AWS_QUERYSTRING_AUTH = env_bool("AWS_QUERYSTRING_AUTH", True)
AWS_QUERYSTRING_EXPIRE = int(os.getenv("AWS_QUERYSTRING_EXPIRE", "21600"))

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedStaticFilesStorage"
        ),
    },
}

if USE_S3_STORAGE:
    if not AWS_STORAGE_BUCKET_NAME:
        raise RuntimeError("USE_S3_STORAGE is enabled but AWS_STORAGE_BUCKET_NAME is not set.")
    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": AWS_STORAGE_BUCKET_NAME,
            "endpoint_url": AWS_S3_ENDPOINT_URL or None,
            "region_name": AWS_S3_REGION_NAME or None,
            # django-storages never signs custom-domain URLs, so a private bucket must not use one.
            "custom_domain": (AWS_S3_CUSTOM_DOMAIN or None) if not AWS_QUERYSTRING_AUTH else None,
            "location": AWS_LOCATION,
            "signature_version": "s3v4",
            "addressing_style": os.getenv("AWS_S3_ADDRESSING_STYLE", "virtual"),
            "querystring_auth": AWS_QUERYSTRING_AUTH,
            "querystring_expire": AWS_QUERYSTRING_EXPIRE,
            "default_acl": None,
            "file_overwrite": False,
            "object_parameters": {"CacheControl": "max-age=86400"},
        },
    }
    # Credentials are read by boto3 from AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY.

# Uploads: let large video files stream to disk instead of memory.
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
# Large uploads stream to a temp file beside the staging area, so staging is a rename, not a copy.
FILE_UPLOAD_TEMP_DIR = str(UPLOAD_STAGING_ROOT / "incoming")
os.makedirs(FILE_UPLOAD_TEMP_DIR, exist_ok=True)
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

# Production security
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.getenv("DJANGO_SECURE_SSL_REDIRECT", "True").lower() == "true"
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.getenv("DJANGO_LOG_LEVEL", "INFO")},
    # boto debug logs include signed request headers; keep them quiet.
    "loggers": {
        name: {"level": "WARNING"}
        for name in ("boto3", "botocore", "s3transfer", "urllib3")
    },
}


FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() == "true"
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "no-reply@localhost")


    