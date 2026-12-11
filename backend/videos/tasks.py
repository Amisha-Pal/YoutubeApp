import json
import logging
import math
import os
import posixpath
import shutil
import subprocess
import tempfile
import uuid

from celery import shared_task
from django.core.files import File
from django.db.models import Q
from django.utils import timezone

from . import compression
from .compression import CompressionError, compress_video
from .models import (
    Video,
    Notification,
    Subscription,
    NotificationPreference,
)
from .notification_utils import send_notification_to_user
from .storage_utils import (
    delete_quality_files,
    local_media_file,
    names_used_by_other_videos,
    quality_directory,
    remove_staging,
    staged_original,
    staging_directory,
    storage_name_from_reference,
)

logger = logging.getLogger(__name__)


# --------------------------------------------------
# FFMPEG CONFIGURATION
# --------------------------------------------------

# Resolved from FFMPEG_PATH / FFPROBE_PATH, then PATH (see compression.py).
FFPROBE_PATH = compression.FFPROBE_PATH
FFMPEG_PATH = compression.FFMPEG_PATH


def check_ffmpeg():
    """Ensure FFmpeg and FFprobe executables are available."""

    if not os.path.isfile(FFMPEG_PATH) and not shutil.which(FFMPEG_PATH):
        raise FileNotFoundError(f"FFmpeg not found: {FFMPEG_PATH}")

    if not os.path.isfile(FFPROBE_PATH) and not shutil.which(FFPROBE_PATH):
        raise FileNotFoundError(f"FFprobe not found: {FFPROBE_PATH}")


# --------------------------------------------------
# CELERY TEST TASK
# --------------------------------------------------

@shared_task
def test_celery_task():
    print("Celery background task executed successfully!")
    return "Celery is working!"


# --------------------------------------------------
# VIDEO THUMBNAIL
# --------------------------------------------------

def generate_video_thumbnail(video, video_path):
    """Generate a thumbnail from the uploaded video."""

    if video.thumbnail:
        return "Existing thumbnail preserved."

    timestamp = min(5, max(0, video.duration // 2))

    with tempfile.TemporaryDirectory() as work_dir:
        thumbnail_path = os.path.join(
            work_dir,
            f"video_{video.id}.jpg",
        )

        generated = False

        # Try the selected timestamp first, then fall back to the first frame.
        for seek in dict.fromkeys([timestamp, 0]):
            if os.path.exists(thumbnail_path):
                os.remove(thumbnail_path)

            try:
                result = subprocess.run(
                    [
                        FFMPEG_PATH,
                        "-y",
                        "-ss", str(seek),
                        "-i", video_path,
                        "-frames:v", "1",
                        "-vf",
                        "scale=1280:720:force_original_aspect_ratio=decrease,"
                        "pad=1280:720:(ow-iw)/2:(oh-ih)/2",
                        "-q:v", "2",
                        thumbnail_path,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=120,
                )
            except subprocess.TimeoutExpired:
                logger.warning(
                    "Thumbnail generation timed out at seek=%s for video=%s",
                    seek,
                    video.id,
                )
                continue

            if (
                result.returncode == 0
                and os.path.isfile(thumbnail_path)
                and os.path.getsize(thumbnail_path) > 0
            ):
                generated = True
                break

            logger.warning(
                "Thumbnail attempt failed at seek=%s for video=%s: %s",
                seek,
                video.id,
                (result.stderr or "")[-1000:],
            )

        if not generated:
            raise FileNotFoundError(
                "FFmpeg could not generate a thumbnail from this video."
            )

        with open(thumbnail_path, "rb") as thumbnail_file:
            video.thumbnail.save(
                f"video_{video.id}.jpg",
                File(thumbnail_file),
                save=False,
            )

    video.save(update_fields=["thumbnail"])

    return "Thumbnail generated successfully."

# --------------------------------------------------
# VIDEO QUALITY GENERATION
# --------------------------------------------------

def quality_storage_name(video, label):
    return posixpath.join(
        posixpath.dirname(video.video_file.name),
        "qualities",
        str(video.id),
        f"{label}.mp4",
    )


def generate_video_qualities(video, video_path):
    """Generate multiple MP4 resolutions using FFmpeg."""

    probe = subprocess.run(
        [
            FFPROBE_PATH,
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    streams = json.loads(probe.stdout).get("streams", [])

    if not streams:
        raise ValueError("Video stream not found.")

    original_height = int(streams[0]["height"])

    quality_options = [
        ("360p", 360),
        ("480p", 480),
        ("720p", 720),
        ("1080p", 1080),
    ]

    storage = video.video_file.storage

    previous = {
        name
        for name in map(
            storage_name_from_reference,
            (video.video_qualities or {}).values(),
        )
        if name
    }

    generated = {}

    try:
        with tempfile.TemporaryDirectory() as work_dir:
            for label, target_height in quality_options:

                if original_height < target_height:
                    continue

                output_path = os.path.join(
                    work_dir,
                    f"{label}.mp4",
                )

                subprocess.run(
                    [
                        FFMPEG_PATH,
                        "-y",
                        "-i", video_path,
                        "-vf",
                        f"scale=-2:{target_height}:force_divisible_by=2",
                        "-c:v", "libx264",
                        "-preset", "fast",
                        "-crf", "23",
                        "-c:a", "aac",
                        "-b:a", "128k",
                        "-movflags", "+faststart",
                        output_path,
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=3600,
                )

                # Never overwrite an existing storage object.
                with open(output_path, "rb") as quality_file:
                    generated[label] = storage.save(
                        quality_storage_name(video, label),
                        File(quality_file),
                    )

                os.remove(output_path)

        # Store storage names, not temporary URLs.
        if not Video.objects.filter(pk=video.pk).update(
            video_qualities=generated
        ):
            raise Video.DoesNotExist(
                f"Video {video.pk} was deleted during processing."
            )

    except Exception:
        # Remove only files uploaded during this failed run.
        for name in set(generated.values()) - previous:
            _delete_quietly(storage, name)

        raise

    video.video_qualities = generated

    # Remove old renditions only if another video is not using them.
    own_directory = quality_directory(video) + "/"
    keep = names_used_by_other_videos(video)

    for name in previous - set(generated.values()) - keep:
        if name.startswith(own_directory):
            _delete_quietly(storage, name)

    return generated


def _delete_quietly(storage, name):
    try:
        if storage.exists(name):
            storage.delete(name)

    except Exception:
        logger.exception(
            "Failed to delete media file %s",
            name,
        )


# --------------------------------------------------
# VIDEO DIMENSIONS
# --------------------------------------------------

def probe_display_size(video_path):
    """
    Return width and height after applying rotation metadata.
    """

    probe = subprocess.run(
        [
            FFPROBE_PATH,
            "-v", "error",
            "-select_streams", "v:0",
            "-show_streams",
            "-of", "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    streams = json.loads(probe.stdout).get("streams", [])

    if not streams:
        raise ValueError("Video stream not found.")

    stream = streams[0]

    width = int(stream["width"])
    height = int(stream["height"])

    rotation = stream.get("tags", {}).get("rotate")

    for side_data in stream.get("side_data_list", []):
        rotation = side_data.get("rotation", rotation)

    if rotation is not None and abs(int(float(rotation))) % 180 == 90:
        width, height = height, width

    return width, height


# Encoders pad audio by a few milliseconds (AAC priming), so a
# 60.0 s clip can probe as 60.02 s. Ignore that much when rounding up.
DURATION_TOLERANCE = 0.05


def probe_duration(video_path):
    """
    Whole seconds of the longer of the picture and sound tracks, falling
    back to the container. Playback lasts as long as the longer track.
    """

    probe = subprocess.run(
        [
            FFPROBE_PATH,
            "-v", "error",
            "-show_entries", "stream=codec_type,duration:format=duration",
            "-of", "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    data = json.loads(probe.stdout or "{}")

    def seconds(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) and value > 0 else None

    track_lengths = [
        seconds(stream.get("duration"))
        for stream in data.get("streams", [])
        if stream.get("codec_type") in ("video", "audio")
    ]
    track_lengths = [length for length in track_lengths if length]
    duration_seconds = (
        max(track_lengths) if track_lengths
        else seconds(data.get("format", {}).get("duration"))
    )

    if duration_seconds:
        return max(1, math.ceil(duration_seconds - DURATION_TOLERANCE))

    raise ValueError("Invalid video duration.")


# --------------------------------------------------
# MEDIA PROCESSING
# --------------------------------------------------

def _process_media(video, video_path):
    check_ffmpeg()

    video.duration = probe_duration(video_path)

    video.width, video.height = probe_display_size(video_path)

    thumbnail_message = generate_video_thumbnail(
        video,
        video_path,
    )

    quality_results = generate_video_qualities(
        video,
        video_path,
    )

    return video.duration, thumbnail_message, quality_results


# --------------------------------------------------
# CLEANUP ORPHANED OUTPUTS
# --------------------------------------------------

def _delete_orphaned_outputs(video):
    try:
        keep = names_used_by_other_videos(video)

        if video.video_file:
            delete_quality_files(video, keep)

            if video.video_file.name not in keep:
                _delete_quietly(video.video_file.storage, video.video_file.name)

        # Do not delete a thumbnail used by another video.
        if video.thumbnail and video.thumbnail.name not in keep:
            video.thumbnail.delete(save=False)

    except Exception:
        logger.exception(
            "Failed to clean up files for deleted video %s",
            video.pk,
        )


# --------------------------------------------------
# FAILURE HANDLING
# --------------------------------------------------

PROCESSING_FAILED_MESSAGE = "Creating the video qualities failed. Please upload the video again."


def _mark_failed(video, already_published, error=PROCESSING_FAILED_MESSAGE):
    if not already_published:
        video.status = Video.Status.FAILED
        video.processing_error = error[:300]
        Video.objects.filter(pk=video.pk).update(
            status=video.status,
            processing_error=video.processing_error,
        )


# --------------------------------------------------
# PROCESS UPLOADED VIDEO
# --------------------------------------------------

@shared_task
def process_uploaded_video(video_id):
    return _process_video(video_id)


def _process_video(video_id, local_path=None):
    """Thumbnail, metadata and renditions from the stored (compressed) source, then publish."""

    video = None
    already_published = False

    try:
        video = Video.objects.select_related("owner").get(
            id=video_id
        )

        # Never hide an already published video on reprocessing failure.
        already_published = (
            video.status == Video.Status.PUBLISHED
        )

        if not video.video_file:
            _mark_failed(video, already_published, "The uploaded video file is missing.")
            return "Video file not found."

        storage = video.video_file.storage

        if not storage.exists(video.video_file.name):
            _mark_failed(video, already_published, "The uploaded video file is missing.")
            return "Video file does not exist on storage."

        if local_path:
            duration, thumbnail_message, quality_results = (
                _process_media(video, local_path)
            )
        else:
            with local_media_file(video.video_file) as video_path:
                duration, thumbnail_message, quality_results = (
                    _process_media(video, video_path)
                )

        video.duration = duration

        # Publish only after successful processing.
        video.status = Video.Status.PUBLISHED
        video.processing_error = ""

        # Publish only if no other run (e.g. a redelivered task next to one
        # queued by resume_processing) did it first, so subscribers are
        # notified once.
        published = Video.objects.filter(pk=video.pk)
        if not already_published:
            published = published.exclude(status=Video.Status.PUBLISHED)
        updated = published.update(
            duration=video.duration,
            width=video.width,
            height=video.height,
            status=video.status,
            processing_error=video.processing_error,
            updated_at=timezone.now(),
        )

        if not updated:
            if not Video.objects.filter(pk=video.pk).exists():
                raise Video.DoesNotExist(
                    f"Video {video_id} was deleted during processing."
                )
            return f"Video {video_id} was already published by another run."

        # Owner may have changed visibility during processing.
        video.refresh_from_db(
            fields=["visibility", "title"]
        )

        # --------------------------------------------------
        # SEND NOTIFICATIONS TO SUBSCRIBERS
        # --------------------------------------------------

        if (
            not already_published
            and video.visibility == Video.Visibility.PUBLIC
        ):

            subscriber_ids = list(
                Subscription.objects.filter(
                    channel=video.owner
                ).values_list(
                    "subscriber_id",
                    flat=True,
                )
            )

            disabled_subscriber_ids = set(
                NotificationPreference.objects.filter(
                    user_id__in=subscriber_ids,
                    new_video=False,
                ).values_list(
                    "user_id",
                    flat=True,
                )
            )

            enabled_subscriber_ids = [
                subscriber_id
                for subscriber_id in subscriber_ids
                if subscriber_id not in disabled_subscriber_ids
            ]

            notifications = [
                Notification(
                    recipient_id=subscriber_id,
                    sender=video.owner,
                    video=video,
                    notification_type=(
                        Notification.NotificationType.NEW_VIDEO
                    ),
                    message=(
                        f"{video.owner.username} uploaded a new video: "
                        f"{video.title}"
                    ),
                )
                for subscriber_id in enabled_subscriber_ids
            ]

            if notifications:
                Notification.objects.bulk_create(
                    notifications
                )

                for notification in notifications:
                    send_notification_to_user(notification)

        return (
            f"Video {video_id} processed successfully. "
            f"Duration: {video.duration} seconds. "
            f"Qualities generated: "
            f"{', '.join(quality_results.keys()) or 'None'}. "
            f"{thumbnail_message}"
        )

    except Exception as error:

        if (
            video is not None
            and not Video.objects.filter(pk=video.pk).exists()
        ):
            _delete_orphaned_outputs(video)

            return (
                f"Video {video_id} was deleted during processing."
            )

        if isinstance(error, Video.DoesNotExist):
            return f"Video {video_id} does not exist."

        logger.exception(
            "Processing failed for video %s",
            video_id,
        )

        if video is not None:
            _mark_failed(video, already_published)

        return f"Video processing failed: {str(error)}"


# --------------------------------------------------
# COMPRESS UPLOADED ORIGINAL
# --------------------------------------------------

STORAGE_RETRY_LIMIT = 3


def _compressed_name(video, original_path):
    stem = os.path.splitext(os.path.basename(original_path))[0]
    title = "".join(c if c.isalnum() else "_" for c in video.title)[:50].strip("_")
    return video.video_file.field.generate_filename(
        # Unique per run, so a duplicate run never writes to the winner's key.
        video, f"{title or stem}_{video.pk}_{uuid.uuid4().hex[:8]}.mp4"
    )


def _claim_source(video_id, name):
    """Record the compressed source unless another run already did."""
    return Video.objects.filter(
        Q(video_file="") | Q(video_file__isnull=True),
        pk=video_id,
    ).update(video_file=name)


@shared_task(bind=True, max_retries=STORAGE_RETRY_LIMIT)
def compress_uploaded_video(self, video_id):
    """
    Compress the staged original, upload only the compressed MP4, then process it.

    Safe to run twice or after a crash: the source is claimed with a conditional
    update, and a run that finds the source already recorded only processes it.
    """
    try:
        video = Video.objects.get(pk=video_id)
    except Video.DoesNotExist:
        remove_staging(video_id)
        return f"Video {video_id} does not exist."

    if video.video_file:
        # Compression already finished (retry or crash during renditions).
        remove_staging(video_id)
        if video.status == Video.Status.PROCESSING:
            return _process_video(video_id)
        return f"Video {video_id} already processed."

    if video.status != Video.Status.PROCESSING:
        remove_staging(video_id)
        return f"Video {video_id} is {video.status}; nothing to compress."

    original = staged_original(video_id)
    if not original:
        _mark_failed(video, False, "The uploaded file is no longer on the server. Please upload it again.")
        return f"Staged original for video {video_id} not found."

    compressed = os.path.join(staging_directory(video_id), "compressed.mp4")

    try:
        if not os.path.isfile(compressed):
            result = compress_video(original, compressed)
            logger.info(
                "Video %s compressed: %s -> %s bytes",
                video_id, result.original_size, result.compressed_size,
            )
    except CompressionError as error:
        logger.warning("Compression failed for video %s: %s", video_id, error)
        _mark_failed(video, False, str(error))
        remove_staging(video_id)
        return f"Compression failed: {error}"
    except FileNotFoundError:
        # The staging folder was removed underneath us: video deleted, or another run finished.
        if not Video.objects.filter(pk=video_id).exists():
            return f"Video {video_id} was deleted during compression."
        if self.request.retries < self.max_retries:
            raise self.retry(countdown=10)
        _mark_failed(video, False, "The uploaded file is no longer on the server. Please upload it again.")
        remove_staging(video_id)
        return "Staged files disappeared during compression."

    storage = video.video_file.storage

    try:
        with open(compressed, "rb") as handle:
            name = storage.save(_compressed_name(video, original), File(handle))
    except Exception as error:
        logger.exception("Uploading compressed video %s to storage failed", video_id)
        if self.request.retries < self.max_retries:
            raise self.retry(exc=error, countdown=30 * (2 ** self.request.retries))
        _mark_failed(video, False, "The compressed video could not be saved to storage. Please try again.")
        remove_staging(video_id)
        return "Storage upload failed."

    if not _claim_source(video_id, name):
        # Deleted meanwhile, or a duplicate run recorded its own copy first.
        _delete_quietly(storage, name)
        if not Video.objects.filter(pk=video_id).exists():
            remove_staging(video_id)
            return f"Video {video_id} was deleted during compression."
        return f"Video {video_id} was compressed by another run."

    # The original is no longer needed once the compressed copy is recorded.
    try:
        os.remove(original)
    except OSError:
        pass

    try:
        return _process_video(video_id, local_path=compressed)
    finally:
        remove_staging(video_id)
        # Deleted after the claim but before processing reloaded the row.
        if not Video.objects.filter(pk=video_id).exists():
            _delete_quietly(storage, name)

