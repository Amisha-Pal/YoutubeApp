"""
FFmpeg compression of an uploaded original, run by the Celery worker
before anything is written to permanent (Tigris) storage.
"""

import json
import logging
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass

from django.conf import settings

logger = logging.getLogger(__name__)

WINDOWS_FFMPEG_DIR = r"D:\FFmpeg-Windows\ffmpeg-9.0.2-essentials_build\bin"


def _find_executable(name):
    configured = os.getenv(f"{name.upper()}_PATH")
    if configured:
        return configured

    found = shutil.which(name)
    if found:
        return found

    # ffprobe next to a configured ffmpeg (FFMPEG_PATH=/opt/ffmpeg/bin/ffmpeg).
    ffmpeg = os.getenv("FFMPEG_PATH")
    if name == "ffprobe" and ffmpeg:
        directory, filename = os.path.split(ffmpeg)
        sibling = os.path.join(directory, filename.replace("ffmpeg", "ffprobe"))
        if os.path.isfile(sibling):
            return sibling

    # Local Windows development fallback; never needed when FFmpeg is on PATH.
    return os.path.join(WINDOWS_FFMPEG_DIR, f"{name}.exe")


FFMPEG_PATH = _find_executable("ffmpeg")
FFPROBE_PATH = _find_executable("ffprobe")


class CompressionError(Exception):
    """Compression failed. The message is safe to show to the uploader."""


@dataclass
class CompressionResult:
    original_size: int
    compressed_size: int
    width: int
    height: int
    has_audio: bool
    crf: int
    attempts: int
    larger_than_original: bool


def _executable_available(path):
    return os.path.isfile(path) or shutil.which(path) is not None


def ensure_ffmpeg():
    if not _executable_available(FFMPEG_PATH) or not _executable_available(FFPROBE_PATH):
        logger.error("FFmpeg/FFprobe not found (FFMPEG_PATH=%s, FFPROBE_PATH=%s)", FFMPEG_PATH, FFPROBE_PATH)
        raise CompressionError("Video processing is unavailable: FFmpeg is not installed on the server.")


def _pick_stream(streams, kind):
    """The track a player would choose: the one marked default, else the first. Cover art is never the picture."""
    candidates = [
        s for s in streams
        if s.get("codec_type") == kind and not s.get("disposition", {}).get("attached_pic")
    ]
    return next((s for s in candidates if s.get("disposition", {}).get("default")), None) or (
        candidates[0] if candidates else None
    )


def probe_video(path):
    """Return the chosen video track's display size and the tracks to keep."""
    try:
        result = subprocess.run(
            [FFPROBE_PATH, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        data = json.loads(result.stdout or "{}")
    except subprocess.TimeoutExpired as exc:
        raise CompressionError("The video could not be read in time.") from exc
    except (subprocess.CalledProcessError, ValueError) as exc:
        raise CompressionError("This file is not a valid video.") from exc

    streams = data.get("streams", [])
    video = _pick_stream(streams, "video")
    audio = _pick_stream(streams, "audio")
    if not video or not video.get("width") or not video.get("height"):
        raise CompressionError("This file does not contain a video stream.")

    width, height = int(video["width"]), int(video["height"])
    rotation = video.get("tags", {}).get("rotate")
    for side_data in video.get("side_data_list", []):
        rotation = side_data.get("rotation", rotation)
    if rotation is not None and abs(int(float(rotation))) % 180 == 90:
        width, height = height, width

    return {
        "width": width,
        "height": height,
        "has_audio": audio is not None,
        "video_index": int(video.get("index", 0)),
        "audio_index": int(audio["index"]) if audio is not None else None,
        "video_codec": video.get("codec_name"),
    }


def _scale_filter(max_side):
    # Cap the longer side at max_side, keep the aspect ratio, never upscale, even dimensions.
    # FFmpeg auto-rotates before filters, so iw/ih are the display size.
    m = int(max_side)
    width = f"trunc(min(iw\\,if(gte(iw\\,ih)\\,{m}\\,{m}*iw/ih))/2)*2"
    height = f"trunc(min(ih\\,if(gte(iw\\,ih)\\,{m}*ih/iw\\,{m}))/2)*2"
    return f"scale={width}:{height}"


def build_command(input_path, output_path, crf, video_index=0, audio_index=None):
    command = [
        FFMPEG_PATH,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i", input_path,
        "-map", f"0:{int(video_index)}",
        "-vf", _scale_filter(settings.COMPRESSION_MAX_DIMENSION),
        "-c:v", "libx264",
        "-preset", settings.COMPRESSION_PRESET,
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-threads", str(settings.FFMPEG_THREADS),
        # Drop GPS and other metadata; rotation is already applied to the pixels.
        "-map_metadata", "-1",
        "-map_chapters", "-1",
        "-sn",
        "-dn",
    ]
    if audio_index is not None:
        command += ["-map", f"0:{int(audio_index)}", "-c:a", "aac", "-b:a", settings.COMPRESSION_AUDIO_BITRATE, "-ac", "2"]
    else:
        command += ["-an"]
    command += ["-movflags", "+faststart", "-f", "mp4", output_path]
    return command


def _encode(input_path, output_path, crf, info):
    try:
        subprocess.run(
            build_command(input_path, output_path, crf, info["video_index"], info["audio_index"]),
            capture_output=True,
            text=True,
            check=True,
            timeout=settings.COMPRESSION_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise CompressionError("Compression took too long and was stopped.") from exc
    except subprocess.CalledProcessError as exc:
        logger.error("FFmpeg compression failed: %s", (exc.stderr or "")[-2000:])
        raise CompressionError("FFmpeg could not compress this video.") from exc
    except OSError as exc:
        raise CompressionError("Video processing is unavailable: FFmpeg could not be started.") from exc

    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        raise CompressionError("FFmpeg did not produce a compressed video.")


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def compress_video(input_path, output_path):
    """
    Compress input_path into a browser-friendly H.264/AAC MP4 at output_path.

    The original is never returned or copied as a fallback: if the encoded file is not
    smaller, one more encode at a higher CRF is tried and the smaller encode is kept.
    """
    ensure_ffmpeg()

    original_size = os.path.getsize(input_path)
    output_dir = os.path.dirname(os.path.abspath(output_path))
    free = shutil.disk_usage(output_dir).free
    if free < original_size * 2 + settings.COMPRESSION_MIN_FREE_BYTES:
        logger.error("Not enough disk space to compress: %s bytes free, source %s bytes", free, original_size)
        raise CompressionError("The server does not have enough temporary disk space to process this video.")

    info = probe_video(input_path)
    crf = settings.COMPRESSION_CRF
    part = os.path.join(output_dir, f".{uuid.uuid4().hex}.part.mp4")
    retry_part = None

    try:
        _encode(input_path, part, crf, info)
        attempts = 1
        size = os.path.getsize(part)

        if size >= original_size:
            retry_crf = min(51, crf + settings.COMPRESSION_RETRY_CRF_STEP)
            logger.warning(
                "Compressed output (%s bytes) is not smaller than the original (%s bytes); retrying at CRF %s",
                size, original_size, retry_crf,
            )
            retry_part = os.path.join(output_dir, f".{uuid.uuid4().hex}.part.mp4")
            _encode(input_path, retry_part, retry_crf, info)
            attempts = 2
            if os.path.getsize(retry_part) < size:
                os.replace(retry_part, part)
                crf, size = retry_crf, os.path.getsize(part)
            else:
                _remove(retry_part)
            retry_part = None
            if size >= original_size:
                logger.warning(
                    "Keeping compressed output larger than the original (%s >= %s bytes); the original is not used.",
                    size, original_size,
                )

        output_info = probe_video(part)
        os.replace(part, output_path)
    finally:
        _remove(part)
        if retry_part:
            _remove(retry_part)

    logger.info(
        "Compressed video: %s -> %s bytes (%.1f%%), %sx%s, CRF %s",
        original_size, size, 100 * size / original_size if original_size else 0,
        output_info["width"], output_info["height"], crf,
    )

    return CompressionResult(
        original_size=original_size,
        compressed_size=size,
        width=output_info["width"],
        height=output_info["height"],
        has_audio=output_info["has_audio"],
        crf=crf,
        attempts=attempts,
        larger_than_original=size >= original_size,
    )
