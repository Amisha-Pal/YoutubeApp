import json
import math
import os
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
        raise FileNotFoundError(
            f"FFmpeg not found: {FFMPEG_PATH}"
        )

    if not os.path.isfile(FFPROBE_PATH) and not shutil.which(FFPROBE_PATH):
        raise FileNotFoundError(
            f"FFprobe not found: {FFPROBE_PATH}"
        )


# --------------------------------------------------
# CELERY TEST TASK
# --------------------------------------------------

@shared_task
def test_celery_task():
    print("Celery background task executed successfully!")
    return "Celery is working!"


# --------------------------------------------------
# DOWNLOAD VIDEO FROM STORAGE
# --------------------------------------------------

def download_video_to_temp(video, temp_dir):
    """
    Download video from current storage (local or Tigris)
    into a temporary local file for FFmpeg processing.
    """

    storage = video.video_file.storage

    extension = os.path.splitext(video.video_file.name)[1] or ".mp4"

    local_path = os.path.join(
        temp_dir,
        f"original_video{extension}",
    )

    with storage.open(video.video_file.name, "rb") as source:
        with open(local_path, "wb") as destination:
            shutil.copyfileobj(source, destination)

    if not os.path.exists(local_path):
        raise FileNotFoundError("Video download failed.")

    if os.path.getsize(local_path) == 0:
        raise ValueError("Downloaded video is empty.")

    return local_path


# --------------------------------------------------
# GENERATE VIDEO THUMBNAIL
# --------------------------------------------------

def generate_video_thumbnail(video, video_path, temp_dir):
    """Generate and upload thumbnail to configured storage."""

    if video.thumbnail:
        return "Existing thumbnail preserved."

    check_ffmpeg()

    thumbnail_path = os.path.join(
        temp_dir,
        f"video_{video.id}.jpg",
    )

    timestamp = min(5, max(0, video.duration // 2))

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
# GENERATE VIDEO QUALITIES
# --------------------------------------------------

def generate_video_qualities(video, video_path, temp_dir):
    """Generate multiple MP4 resolutions and upload them to storage."""

    check_ffmpeg()

    storage = video.video_file.storage

    # Detect original video resolution.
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

    video_info = json.loads(probe.stdout)

    streams = video_info.get("streams", [])

    if not streams:
        raise ValueError("Video stream not found.")

    original_width = int(streams[0]["width"])
    original_height = int(streams[0]["height"])

    if original_width <= 0 or original_height <= 0:
        raise ValueError("Invalid video resolution.")

    quality_options = [
        ("360p", 360),
        ("480p", 480),
        ("720p", 720),
        ("1080p", 1080),
    ]

    generated = {}

    for label, target_height in quality_options:

        if original_height < target_height:
            continue

        output_path = os.path.join(
            temp_dir,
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

        if not os.path.exists(output_path):
            raise FileNotFoundError(
                f"{label} quality video was not generated."
            )

        # Store quality videos under videos/qualities/<video_id>/
        object_key = (
            f"videos/qualities/{video.id}/{label}.mp4"
        )

        # Remove old object before retrying an upload.
        if storage.exists(object_key):
            storage.delete(object_key)

        # Upload generated video to current storage.
        with open(output_path, "rb") as quality_file:
            saved_key = storage.save(
                object_key,
                File(quality_file),
            )

        # Store object key, NOT signed URL.
        generated[label] = saved_key

    video.video_qualities = generated

    video.save(update_fields=["video_qualities"])

    return generated


# --------------------------------------------------
# PROCESS UPLOADED VIDEO
# --------------------------------------------------

@shared_task
def process_uploaded_video(video_id):

    video = None

    try:
        video = Video.objects.select_related("owner").get(
            id=video_id
        )

        if not video.video_file:
            video.status = Video.Status.FAILED
            video.save(update_fields=["status"])
            return "Video file not found."

        storage = video.video_file.storage

        if not storage.exists(video.video_file.name):
            video.status = Video.Status.FAILED
            video.save(update_fields=["status"])
            return "Video file does not exist on storage."

        already_published = (
            video.status == Video.Status.PUBLISHED
        )

        check_ffmpeg()

        # Temporary directory is automatically removed
        # after processing completes.
        with tempfile.TemporaryDirectory(
            prefix=f"video_{video.id}_"
        ) as temp_dir:

            # Download original video from storage.
            video_path = download_video_to_temp(
                video,
                temp_dir,
            )

            # Extract actual video duration.
            result = subprocess.run(
                [
                    FFPROBE_PATH,
                    "-v", "error",
                    "-show_entries", "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    video_path,
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )

            duration_seconds = float(result.stdout.strip())

            if (
                not math.isfinite(duration_seconds)
                or duration_seconds <= 0
            ):
                raise ValueError("Invalid video duration.")

            video.duration = math.ceil(duration_seconds)

            # Generate thumbnail if user did not upload one.
            thumbnail_message = generate_video_thumbnail(
                video,
                video_path,
                temp_dir,
            )

            # Generate and upload multiple resolutions.
            quality_results = generate_video_qualities(
                video,
                video_path,
                temp_dir,
            )

        # Temporary files are now cleaned up.

        # Publish only after successful processing.
        video.status = Video.Status.PUBLISHED

        video.save(
            update_fields=["duration", "status"]
        )

        # Owner may have changed visibility while processing ran.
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

    except Video.DoesNotExist:
        return f"Video {video_id} does not exist."

    except Exception as error:

        if video is not None:
            video.status = Video.Status.FAILED
            video.save(update_fields=["status"])

        return f"Video processing failed: {str(error)}"
        