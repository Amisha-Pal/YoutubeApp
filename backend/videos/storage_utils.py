
"""Helpers that let media code work with local disk and S3-compatible (Tigris) storage."""

import os
import posixpath
import shutil
import tempfile
from contextlib import contextmanager
from urllib.parse import unquote, urlparse

from django.conf import settings
from django.core.files.storage import default_storage

COPY_CHUNK_SIZE = 8 * 1024 * 1024


def storage_local_path(storage, name):
    try:
        return storage.path(name)
    except NotImplementedError:
        return None


@contextmanager
def local_media_file(field_file):
    """Yield a filesystem path for a stored file, downloading it to a temp file if remote."""
    storage = field_file.storage
    path = storage_local_path(storage, field_file.name)

    if path:
        yield path
        return

    suffix = os.path.splitext(field_file.name)[1]
    fd, temp_path = tempfile.mkstemp(suffix=suffix)

    try:
        with os.fdopen(fd, "wb") as destination:
            bucket = getattr(storage, "bucket", None)

            if bucket is not None:
                # Stream straight to disk; S3File would buffer the whole upload in memory.
                bucket.download_fileobj(
                    s3_key(storage, field_file.name),
                    destination,
                )
            else:
                with storage.open(field_file.name, "rb") as source:
                    shutil.copyfileobj(
                        source,
                        destination,
                        COPY_CHUNK_SIZE,
                    )

        yield temp_path

    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _storage_hosts():
    hosts = set()

    for value in (
        getattr(settings, "AWS_S3_CUSTOM_DOMAIN", ""),
        urlparse(
            getattr(settings, "AWS_S3_ENDPOINT_URL", "") or ""
        ).netloc,
    ):
        if value:
            hosts.add(value.lower())

    endpoint_host = urlparse(
        getattr(settings, "AWS_S3_ENDPOINT_URL", "") or ""
    ).netloc

    bucket = getattr(settings, "AWS_STORAGE_BUCKET_NAME", "")

    if endpoint_host and bucket:
        hosts.add(f"{bucket}.{endpoint_host}".lower())

    return hosts


def s3_key(storage, name):
    from storages.utils import clean_name

    return storage._normalize_name(clean_name(name))


def quality_directory(video):
    return posixpath.join(
        posixpath.dirname(video.video_file.name),
        "qualities",
        str(video.id),
    )


def names_used_by_other_videos(video):
    """Storage names referenced by any other video row."""
    from .models import Video

    names = set()

    rows = Video.objects.exclude(pk=video.pk).values_list(
        "video_file",
        "thumbnail",
        "video_qualities",
    )

    for video_file, thumbnail, qualities in rows:
        names.update(
            name for name in (video_file, thumbnail) if name
        )

        names.update(
            filter(
                None,
                map(
                    storage_name_from_reference,
                    (qualities or {}).values(),
                ),
            )
        )

    return names


def delete_quality_files(video, keep=None):
    """
    Delete a video's renditions, including unrecorded ones.

    Files referenced by another video are never deleted.
    """
    storage = video.video_file.storage

    if keep is None:
        keep = names_used_by_other_videos(video)

    directory = quality_directory(video)

    try:
        _, files = storage.listdir(directory)
    except FileNotFoundError:
        return

    for filename in files:
        name = posixpath.join(directory, filename)

        if name not in keep:
            storage.delete(name)

    local_path = storage_local_path(storage, directory)

    if local_path:
        try:
            os.rmdir(local_path)
        except OSError:
            pass


def storage_name_from_reference(value):
    """
    Convert a stored media reference into a storage name.

    Supports storage names, /media/ URLs and bucket URLs.
    Returns None for URLs outside our media storage.
    """
    if not value or not isinstance(value, str):
        return None

    media_url = (
        settings.MEDIA_URL
        if settings.MEDIA_URL.startswith("/")
        else f"/{settings.MEDIA_URL}"
    )

    parsed = urlparse(value)

    if parsed.scheme in ("http", "https"):
        path = unquote(parsed.path)
        host = parsed.netloc.lower()

        if path.startswith(media_url) and host not in _storage_hosts():
            return path[len(media_url):]

        if host not in _storage_hosts():
            return None

        name = path.lstrip("/")
        bucket = getattr(settings, "AWS_STORAGE_BUCKET_NAME", "")

        if bucket and not host.startswith(f"{bucket}.") and name.startswith(
            f"{bucket}/"
        ):
            name = name[len(bucket) + 1:]

        location = getattr(settings, "AWS_LOCATION", "").strip("/")

        if location and name.startswith(f"{location}/"):
            name = name[len(location) + 1:]

        return name or None

    path = unquote(value)

    if path.startswith(media_url):
        return path[len(media_url):]

    return path.lstrip("/") or None


def media_reference_url(value, storage=None):
    """Return a fresh (re-signed when needed) URL for a stored media reference."""
    name = storage_name_from_reference(value)

    if name is None:
        return value

    return (storage or default_storage).url(name)


# --------------------------------------------------
# UPLOAD STAGING (originals waiting for compression)
# --------------------------------------------------

def staging_directory(video_id):
    return os.path.join(settings.UPLOAD_STAGING_ROOT, "videos", str(int(video_id)))


def staged_original(video_id):
    """Path of the staged original for a video, or None."""
    directory = staging_directory(video_id)
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return None
    for name in names:
        if name.startswith("original."):
            return os.path.join(directory, name)
    return None


def stage_upload(video_id, uploaded_file, extension):
    """
    Keep an uploaded original on local disk for the worker.

    Large uploads are already a temp file on the same disk, so this is a rename.
    """
    from django.core.files.move import file_move_safe

    directory = staging_directory(video_id)
    os.makedirs(directory, exist_ok=True)
    destination = os.path.join(directory, f"original{extension}")

    temporary_path = getattr(uploaded_file, "temporary_file_path", None)
    if temporary_path:
        # Not closed first: closing a NamedTemporaryFile deletes it. On Windows,
        # file_move_safe falls back to copying the open file.
        file_move_safe(temporary_path(), destination, allow_overwrite=True)
    else:
        with open(destination, "wb") as handle:
            for chunk in uploaded_file.chunks():
                handle.write(chunk)

    return destination


def remove_staging(video_id):
    shutil.rmtree(staging_directory(video_id), ignore_errors=True)
