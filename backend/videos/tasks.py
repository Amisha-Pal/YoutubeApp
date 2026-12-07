import json
import logging
import math
import os
import posixpath
import shutil
import subprocess
import tempfile

from celery import shared_task
from django.core.files import File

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
    storage_name_from_reference,
)

logger = logging.getLogger(__name__)


# --------------------------------------------------
# FFMPEG CONFIGURATION
# --------------------------------------------------

FFPROBE_PATH = (
    os.getenv("FFPROBE_PATH")
    or shutil.which("ffprobe")
    or r"D:\FFmpeg-Windows\ffmpeg-9.0.2-essentials_build\bin\ffprobe.exe"
)

FFMPEG_PATH = (
    os.getenv("FFMPEG_PATH")
    or shutil.which("ffmpeg")
    or r"D:\FFmpeg-Windows\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe"
)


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

        subprocess.run(
            [
                FFMPEG_PATH,
                "-y",
                "-ss", str(timestamp),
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
            check=True,
            timeout=120,
        )

        if not os.path.exists(thumbnail_path):
            raise FileNotFoundError(
                "Generated thumbnail was not created."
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


# --------------------------------------------------
# MEDIA PROCESSING
# --------------------------------------------------

def _process_media(video, video_path):
    check_ffmpeg()

    result = subprocess.run(
        [
            FFPROBE_PATH,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    duration_seconds = float(result.stdout.strip())

    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("Invalid video duration.")

    video.duration = math.ceil(duration_seconds)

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

        delete_quality_files(video, keep)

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

def _mark_failed(video, already_published):
    if not already_published:
        video.status = Video.Status.FAILED
        video.save(update_fields=["status"])


# --------------------------------------------------
# PROCESS UPLOADED VIDEO
# --------------------------------------------------

@shared_task
def process_uploaded_video(video_id):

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
            _mark_failed(video, already_published)
            return "Video file not found."

        storage = video.video_file.storage

        if not storage.exists(video.video_file.name):
            _mark_failed(video, already_published)
            return "Video file does not exist on storage."

        with local_media_file(video.video_file) as video_path:
            duration, thumbnail_message, quality_results = (
                _process_media(video, video_path)
            )

        video.duration = duration

        # Publish only after successful processing.
        video.status = Video.Status.PUBLISHED

        if not Video.objects.filter(pk=video.pk).exists():
            raise Video.DoesNotExist(
                f"Video {video_id} was deleted during processing."
            )

        video.save(
            update_fields=[
                "duration",
                "width",
                "height",
                "status",
            ]
        )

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