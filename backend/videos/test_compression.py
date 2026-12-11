"""Compression before permanent storage: FFmpeg wrapper, upload API, Celery task, mocked Tigris."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from . import compression, tasks
from .compression import CompressionError, compress_video
from .models import Video
from .storage_utils import staged_original, staging_directory
from .tasks import compress_uploaded_video
from .test_storage import BUCKET, ENDPOINT, S3_SETTINGS, boto3, mock_aws

User = get_user_model()
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_ffmpeg = unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg is not installed")


def make_clip(path, size="640x360", seconds=2, audio=True, rotate=None, extra=()):
    command = [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration={seconds}"]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"]
    command += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", *extra]
    target = path + ".unrotated.mp4" if rotate is not None else path
    command.append(target)
    subprocess.run(command, check=True, capture_output=True)
    if rotate is not None:
        # Phone-style rotation flag on otherwise landscape pixels.
        subprocess.run(
            [
                FFMPEG, "-y", "-v", "error",
                "-display_rotation:v:0", str(rotate),
                "-i", target,
                "-c", "copy",
                path,
            ],
            check=True,
            capture_output=True,
        )
        os.remove(target)
    return path


def probe(path):
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


def stream(info, kind):
    return next((s for s in info["streams"] if s["codec_type"] == kind), None)


def sha(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def stored_files(root):
    for directory, _, files in os.walk(root):
        for name in files:
            yield os.path.join(directory, name)


@needs_ffmpeg
class CompressVideoTests(TestCase):
    """The FFmpeg wrapper with real FFmpeg."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fixtures = tempfile.mkdtemp()
        f = lambda name: os.path.join(cls.fixtures, name)  # noqa: E731
        cls.landscape = make_clip(f("landscape.mp4"))
        cls.vertical_silent = make_clip(f("vertical.mov"), size="360x640", audio=False)
        cls.rotated = make_clip(f("rotated.mp4"), size="640x360", rotate=90)
        cls.large = make_clip(f("large.mkv"), size="2560x1440", seconds=1)
        cls.large_vertical = make_clip(f("large_vertical.mkv"), size="1440x2560", seconds=1, audio=False)
        cls.invalid = f("invalid.mp4")
        with open(cls.invalid, "wb") as handle:
            handle.write(os.urandom(4096))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.fixtures, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.out_dir = tempfile.mkdtemp()
        self.output = os.path.join(self.out_dir, "compressed.mp4")

    def tearDown(self):
        shutil.rmtree(self.out_dir, ignore_errors=True)

    def assert_no_temp_files(self):
        leftovers = [n for n in os.listdir(self.out_dir) if n.endswith(".part.mp4")]
        self.assertEqual(leftovers, [])

    def test_landscape_with_audio_is_h264_aac_faststart(self):
        result = compress_video(self.landscape, self.output)
        info = probe(self.output)
        video, audio = stream(info, "video"), stream(info, "audio")
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual(video["pix_fmt"], "yuv420p")
        self.assertEqual((video["width"], video["height"]), (640, 360))
        self.assertEqual(audio["codec_name"], "aac")
        self.assertTrue(result.has_audio)
        self.assertAlmostEqual(float(info["format"]["duration"]), 2.0, delta=0.2)
        with open(self.output, "rb") as handle:
            head = handle.read()
        self.assertLess(head.find(b"moov"), head.find(b"mdat"), "moov atom must come first (faststart)")
        self.assert_no_temp_files()

    def test_vertical_without_audio_stays_vertical(self):
        result = compress_video(self.vertical_silent, self.output)
        info = probe(self.output)
        self.assertIsNone(stream(info, "audio"))
        self.assertEqual((stream(info, "video")["width"], stream(info, "video")["height"]), (360, 640))
        self.assertFalse(result.has_audio)

    def test_multi_track_keeps_default_picture_and_soundtrack(self):
        source = os.path.join(self.out_dir, "multi.mkv")
        subprocess.run(
            [FFMPEG, "-y", "-v", "error",
             "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2",
             "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=2",
             "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=22050:duration=2",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
             "-map", "0", "-map", "1", "-map", "2", "-map", "3",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-disposition:v:0", "0", "-disposition:v:1", "default",
             "-disposition:a:0", "0", "-disposition:a:1", "default",
             source],
            check=True, capture_output=True,
        )
        compress_video(source, self.output)
        info = probe(self.output)
        self.assertEqual([s["codec_type"] for s in info["streams"]], ["video", "audio"])
        video, audio = stream(info, "video"), stream(info, "audio")
        self.assertEqual((video["width"], video["height"]), (640, 360))
        self.assertEqual(audio["sample_rate"], "48000")

    def test_first_tracks_used_when_none_is_default(self):
        streams = [
            {"index": 0, "codec_type": "video", "disposition": {"default": 0, "attached_pic": 1}},
            {"index": 1, "codec_type": "audio", "disposition": {"default": 0}},
            {"index": 2, "codec_type": "video", "disposition": {"default": 0}},
            {"index": 3, "codec_type": "video", "disposition": {"default": 0}},
        ]
        self.assertEqual(compression._pick_stream(streams, "video")["index"], 2)
        self.assertEqual(compression._pick_stream(streams, "audio")["index"], 1)
        self.assertIsNone(compression._pick_stream(streams, "subtitle"))

    def test_rotation_is_applied_to_pixels(self):
        compress_video(self.rotated, self.output)
        video = stream(probe(self.output), "video")
        self.assertEqual((video["width"], video["height"]), (360, 640))
        self.assertNotIn("rotate", video.get("tags", {}))
        self.assertEqual(compression.probe_video(self.output)["width"], 360)

    def test_large_videos_capped_without_changing_orientation(self):
        result = compress_video(self.large, self.output)
        self.assertEqual((result.width, result.height), (1920, 1080))
        result = compress_video(self.large_vertical, self.output)
        self.assertEqual((result.width, result.height), (1080, 1920))

    def test_small_video_is_not_upscaled(self):
        result = compress_video(self.landscape, self.output)
        self.assertEqual((result.width, result.height), (640, 360))

    def test_invalid_video_fails_cleanly(self):
        with self.assertRaisesMessage(CompressionError, "not a valid video"):
            compress_video(self.invalid, self.output)
        self.assertFalse(os.path.exists(self.output))
        self.assert_no_temp_files()

    def test_missing_ffmpeg(self):
        with mock.patch.object(compression, "FFMPEG_PATH", "/nonexistent/ffmpeg"):
            with self.assertRaisesMessage(CompressionError, "FFmpeg is not installed"):
                compress_video(self.landscape, self.output)
        self.assertFalse(os.path.exists(self.output))

    def test_ffmpeg_crash_cleans_up(self):
        real_run = subprocess.run

        def crash(command, *args, **kwargs):
            if command[0] == compression.FFMPEG_PATH:
                partial = command[-1]
                with open(partial, "wb") as handle:
                    handle.write(b"partial output")
                raise subprocess.CalledProcessError(1, command, stderr="Segmentation fault")
            return real_run(command, *args, **kwargs)

        with mock.patch.object(compression.subprocess, "run", side_effect=crash):
            with self.assertRaisesMessage(CompressionError, "could not compress"):
                compress_video(self.landscape, self.output)
        self.assertFalse(os.path.exists(self.output))
        self.assert_no_temp_files()

    def test_timeout_cleans_up(self):
        real_run = subprocess.run

        def slow(command, *args, **kwargs):
            if command[0] == compression.FFMPEG_PATH:
                self.assertEqual(kwargs["timeout"], 5)
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return real_run(command, *args, **kwargs)

        with override_settings(COMPRESSION_TIMEOUT=5), \
                mock.patch.object(compression.subprocess, "run", side_effect=slow):
            with self.assertRaisesMessage(CompressionError, "took too long"):
                compress_video(self.landscape, self.output)
        self.assert_no_temp_files()

    def test_insufficient_disk_space(self):
        usage = shutil.disk_usage(self.out_dir)._replace(free=1024)
        with mock.patch.object(compression.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesMessage(CompressionError, "disk space"):
                compress_video(self.landscape, self.output)

    def test_output_larger_than_original_retries_and_never_uses_original(self):
        tiny = make_clip(os.path.join(self.out_dir, "tiny.mp4"), size="320x180", audio=False,
                         extra=("-crf", "51"))
        with override_settings(COMPRESSION_CRF=0, COMPRESSION_RETRY_CRF_STEP=2):
            result = compress_video(tiny, self.output)
        self.assertEqual(result.attempts, 2)
        self.assertNotEqual(sha(self.output), sha(tiny))
        self.assertEqual(result.compressed_size, os.path.getsize(self.output))
        self.assertTrue(result.larger_than_original)
        self.assertEqual(stream(probe(self.output), "video")["codec_name"], "h264")
        self.assert_no_temp_files()

    def test_arguments_are_a_list_not_a_shell_string(self):
        calls = []
        real_run = subprocess.run

        def record(command, *args, **kwargs):
            calls.append((command, kwargs))
            return real_run(command, *args, **kwargs)

        tricky = os.path.join(self.out_dir, "a; rm -rf ~ $(x).mp4")
        shutil.copy(self.landscape, tricky)
        with mock.patch.object(compression.subprocess, "run", side_effect=record):
            compress_video(tricky, self.output)
        for command, kwargs in calls:
            self.assertIsInstance(command, list)
            self.assertNotIn("shell", kwargs)
        self.assertTrue(os.path.isfile(tricky))


@needs_ffmpeg
class UploadApiTests(APITestCase):
    url = reverse("videos:video-list-create")

    def setUp(self):
        self.user = User.objects.create_user("uploader", "uploader@example.com", "Str0ngPass!word")
        fixtures = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fixtures, True)
        with open(make_clip(os.path.join(fixtures, "clip.mp4")), "rb") as handle:
            self.original_bytes = handle.read()

    def upload(self, name="clip.mp4", data=None, **fields):
        payload = {"title": "My clip", "category": "Gaming", "visibility": "public",
                   "video_file": SimpleUploadedFile(name, data or self.original_bytes, content_type="video/mp4")}
        payload.update(fields)
        return self.client.post(self.url, payload, format="multipart")

    def test_unauthenticated_upload_rejected(self):
        self.assertEqual(self.upload().status_code, 401)
        self.assertFalse(Video.objects.exists())

    def test_invalid_extension_rejected(self):
        self.client.force_authenticate(self.user)
        response = self.upload("clip.exe")
        self.assertEqual(response.status_code, 400)
        self.assertIn("video_file", response.data)
        self.assertFalse(Video.objects.exists())

    def test_oversized_upload_rejected(self):
        self.client.force_authenticate(self.user)
        from .serializers import VideoSerializer
        with mock.patch.object(VideoSerializer, "MAX_VIDEO_SIZE", 10):
            response = self.upload()
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Video.objects.exists())

    @mock.patch("videos.tasks.compress_uploaded_video.delay")
    def test_upload_stages_original_and_queues_compression_after_commit(self, delay):
        self.client.force_authenticate(self.user)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.upload()
            delay.assert_not_called()
        for callback in callbacks:
            callback()

        self.assertEqual(response.status_code, 201, response.data)
        video = Video.objects.get(pk=response.data["id"])
        delay.assert_called_once_with(video.id)
        self.assertEqual(response.data["status"], "processing")
        self.assertEqual(response.data["processing_stage"], "compressing")
        self.assertIsNone(response.data["video_file"])
        self.assertFalse(video.video_file)

        staged = staged_original(video.id)
        self.assertTrue(staged.endswith("original.mp4"))
        self.assertEqual(sha(staged), hashlib.sha256(self.original_bytes).hexdigest())
        self.assertFalse(str(staged).startswith(str(settings.MEDIA_ROOT)))
        self.assertFalse(
            any(sha(path) == hashlib.sha256(self.original_bytes).hexdigest()
                for path in stored_files(settings.MEDIA_ROOT)),
            "the original must not be written to media storage",
        )

    @override_settings(FILE_UPLOAD_MAX_MEMORY_SIZE=1024)
    @mock.patch("videos.tasks.compress_uploaded_video.delay")
    def test_large_upload_streamed_to_disk_is_staged(self, delay):
        # Over FILE_UPLOAD_MAX_MEMORY_SIZE Django writes a temp file; staging must move it intact.
        self.client.force_authenticate(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.upload()
        self.assertEqual(response.status_code, 201, response.data)
        staged = staged_original(response.data["id"])
        self.assertEqual(sha(staged), hashlib.sha256(self.original_bytes).hexdigest())
        self.assertEqual(os.listdir(settings.FILE_UPLOAD_TEMP_DIR), [])

    @mock.patch("videos.tasks.compress_uploaded_video.delay", side_effect=ConnectionError("redis down"))
    def test_broker_unavailable_marks_failed_and_cleans_up(self, delay):
        self.client.force_authenticate(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.upload()
        video = Video.objects.get(pk=response.data["id"])
        self.assertEqual(video.status, Video.Status.FAILED)
        self.assertIn("unavailable", video.processing_error)
        self.assertIsNone(staged_original(video.id))

    def test_staging_failure_returns_503_without_a_record(self):
        self.client.force_authenticate(self.user)
        with mock.patch("videos.serializers.stage_upload", side_effect=OSError("disk full")):
            response = self.upload()
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Video.objects.exists())

    @mock.patch("videos.tasks.compress_uploaded_video.delay")
    def test_deleting_a_video_while_compressing_removes_the_staged_original(self, delay):
        self.client.force_authenticate(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            video_id = self.upload().data["id"]
        self.assertIsNotNone(staged_original(video_id))
        self.assertEqual(self.client.delete(reverse("videos:video-detail", args=[video_id])).status_code, 204)
        self.assertFalse(os.path.exists(staging_directory(video_id)))


@needs_ffmpeg
class CompressTaskTests(TestCase):
    """compress_uploaded_video with real FFmpeg and local storage."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fixtures = tempfile.mkdtemp()
        cls.hd = make_clip(os.path.join(cls.fixtures, "hd.mov"), size="1920x1080", seconds=2)
        cls.short = make_clip(os.path.join(cls.fixtures, "short.mp4"), size="360x640", seconds=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.fixtures, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.user = User.objects.create_user("owner", "owner@example.com", "Str0ngPass!word")
        media = tempfile.mkdtemp(prefix="compress-task-media-")
        self.addCleanup(shutil.rmtree, media, True)
        media_override = override_settings(MEDIA_ROOT=media)
        media_override.enable()
        self.addCleanup(media_override.disable)

    def staged_video(self, source=None, title="Clip"):
        source = source or self.hd
        video = Video.objects.create(owner=self.user, title=title, status=Video.Status.PROCESSING)
        os.makedirs(staging_directory(video.id), exist_ok=True)
        extension = os.path.splitext(source)[1]
        shutil.copy(source, os.path.join(staging_directory(video.id), f"original{extension}"))
        return video

    def test_compresses_then_publishes_with_all_renditions(self):
        video = self.staged_video()
        original_hash = sha(self.hd)
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()

        self.assertEqual(video.status, Video.Status.PUBLISHED)
        self.assertEqual(video.processing_error, "")
        self.assertTrue(video.video_file.name.startswith("videos/") and video.video_file.name.endswith(".mp4"))
        self.assertEqual(set(video.video_qualities), {"360p", "480p", "720p", "1080p"})
        self.assertTrue(video.thumbnail)
        self.assertIn(video.duration, (2, 3))
        self.assertEqual((video.width, video.height), (1920, 1080))
        source_path = video.video_file.path
        self.assertNotEqual(sha(source_path), original_hash)
        self.assertEqual(stream(probe(source_path), "video")["codec_name"], "h264")
        self.assertFalse(any(sha(p) == original_hash for p in stored_files(settings.MEDIA_ROOT)))
        self.assertFalse(os.path.exists(staging_directory(video.id)))

    def test_sixty_second_vertical_clip_with_audio_is_a_short(self):
        source = make_clip(os.path.join(self.fixtures, "sixty.mp4"), size="180x320", seconds=60)
        video = self.staged_video(source)
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.PUBLISHED, video.processing_error)
        self.assertEqual(video.duration, 60)
        self.assertTrue(video.is_short)

    def test_short_stays_vertical(self):
        video = self.staged_video(self.short, "Short")
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual((video.width, video.height), (360, 640))
        self.assertTrue(video.is_short)
        self.assertEqual(stream(probe(video.video_file.path), "audio")["codec_name"], "aac")

    def test_invalid_video_fails_without_uploading(self):
        video = Video.objects.create(owner=self.user, title="Bad", status=Video.Status.PROCESSING)
        os.makedirs(staging_directory(video.id))
        with open(os.path.join(staging_directory(video.id), "original.mp4"), "wb") as handle:
            handle.write(b"not a video")
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.FAILED)
        self.assertIn("not a valid video", video.processing_error)
        self.assertFalse(video.video_file)
        self.assertFalse(os.path.exists(staging_directory(video.id)))

    def test_missing_ffmpeg_marks_failed(self):
        video = self.staged_video(self.short)
        with mock.patch.object(compression, "FFMPEG_PATH", "/nonexistent/ffmpeg"):
            compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.FAILED)
        self.assertIn("FFmpeg", video.processing_error)
        self.assertFalse(video.video_file)

    def test_rendition_failure_marks_failed_but_keeps_compressed_source(self):
        video = self.staged_video(self.short)
        with mock.patch.object(tasks, "generate_video_qualities", side_effect=RuntimeError("boom")):
            compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.FAILED)
        self.assertIn("qualities", video.processing_error)
        self.assertTrue(video.video_file)
        self.assertFalse(os.path.exists(staging_directory(video.id)))

    def test_retry_after_crash_during_renditions_does_not_recompress(self):
        video = self.staged_video(self.short)
        with mock.patch.object(tasks, "_process_video", side_effect=SystemExit("worker killed")):
            with self.assertRaises(SystemExit):
                compress_uploaded_video.apply(args=[video.id], throw=True)
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.PROCESSING)
        self.assertTrue(video.video_file)

        with mock.patch.object(tasks, "compress_video") as compress:
            compress_uploaded_video.apply(args=[video.id])
        compress.assert_not_called()
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.PUBLISHED)

    def test_retry_after_crash_during_compression(self):
        video = self.staged_video(self.short)
        stale = os.path.join(staging_directory(video.id), ".deadbeef.part.mp4")
        with open(stale, "wb") as handle:
            handle.write(b"half-written")
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.PUBLISHED)
        self.assertFalse(os.path.exists(staging_directory(video.id)))

    def test_duplicate_runs_keep_one_source(self):
        video = self.staged_video(self.short)
        compress_uploaded_video.apply(args=[video.id])
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.PUBLISHED)
        sources = [p for p in stored_files(os.path.join(settings.MEDIA_ROOT, "videos"))
                   if os.sep + "qualities" + os.sep not in p]
        self.assertEqual(sources, [video.video_file.path])

    def test_concurrent_duplicate_that_loses_the_claim_deletes_its_copy(self):
        video = self.staged_video(self.short)
        real_claim = tasks._claim_source

        def other_run_wins(video_id, name):
            Video.objects.filter(pk=video_id).update(video_file="videos/other_run.mp4")
            return real_claim(video_id, name)

        with mock.patch.object(tasks, "_claim_source", side_effect=other_run_wins):
            result = compress_uploaded_video.apply(args=[video.id]).get()
        self.assertIn("another run", result)
        video.refresh_from_db()
        self.assertEqual(video.video_file.name, "videos/other_run.mp4")
        self.assertEqual(list(stored_files(os.path.join(settings.MEDIA_ROOT, "videos"))), [])

    def test_video_deleted_during_compression(self):
        video = self.staged_video(self.short)
        real_compress = tasks.compress_video

        def delete_meanwhile(source, output):
            result = real_compress(source, output)
            Video.objects.filter(pk=video.id).delete()
            return result

        with mock.patch.object(tasks, "compress_video", side_effect=delete_meanwhile):
            compress_uploaded_video.apply(args=[video.id])
        self.assertFalse(os.path.exists(staging_directory(video.id)))
        self.assertEqual(list(stored_files(os.path.join(settings.MEDIA_ROOT, "videos"))), [])

    def test_video_deleted_after_claim_removes_compressed_copy(self):
        video = self.staged_video(self.short)

        def deleted_first(video_id, local_path=None):
            Video.objects.filter(pk=video_id).delete()
            return f"Video {video_id} does not exist."

        with mock.patch.object(tasks, "_process_video", side_effect=deleted_first):
            compress_uploaded_video.apply(args=[video.id])
        self.assertEqual(list(stored_files(os.path.join(settings.MEDIA_ROOT, "videos"))), [])

    def test_edit_during_processing_keeps_source(self):
        video = self.staged_video(self.short)
        compress_uploaded_video.apply(args=[video.id])
        stale = Video.objects.get(pk=video.id)
        Video.objects.filter(pk=video.id).update(video_file="")
        stale.refresh_from_db()
        Video.objects.filter(pk=video.id).update(video_file="videos/claimed.mp4")
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(self.user)
        with mock.patch("videos.views.VideoDetailView.get_object", return_value=stale):
            response = client.patch(reverse("videos:video-detail", args=[video.id]), {"title": "Edited"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        video.refresh_from_db()
        self.assertEqual(video.title, "Edited")
        self.assertEqual(video.video_file.name, "videos/claimed.mp4")

    def test_edit_during_processing_keeps_worker_thumbnail_and_size(self):
        video = Video.objects.create(owner=self.user, title="Old", status=Video.Status.PROCESSING)
        stale = Video.objects.get(pk=video.id)
        Video.objects.filter(pk=video.id).update(
            thumbnail="thumbnails/video_auto.jpg", width=1080, height=1920, duration=30,
        )
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(self.user)
        with mock.patch("videos.views.VideoDetailView.get_object", return_value=stale):
            response = client.patch(reverse("videos:video-detail", args=[video.id]), {"title": "New title"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        video.refresh_from_db()
        self.assertEqual(video.title, "New title")
        self.assertEqual(video.thumbnail.name, "thumbnails/video_auto.jpg")
        self.assertEqual((video.width, video.height, video.duration), (1080, 1920, 30))

    def test_missing_staged_file_marks_failed(self):
        video = Video.objects.create(owner=self.user, title="Gone", status=Video.Status.PROCESSING)
        compress_uploaded_video.apply(args=[video.id])
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.FAILED)
        self.assertIn("upload it again", video.processing_error)


@unittest.skipIf(mock_aws is None, "moto not installed")
@needs_ffmpeg
@override_settings(**S3_SETTINGS)
class MockedTigrisPipelineTests(APITestCase):
    """Full upload -> compress -> bucket -> renditions, against moto (never the real Tigris)."""

    def setUp(self):
        env = mock.patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing"})
        env.start()
        self.addCleanup(env.stop)
        self.mock = mock_aws()
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.s3 = boto3.client("s3", region_name="us-east-1", endpoint_url=ENDPOINT)
        self.s3.create_bucket(Bucket=BUCKET)
        self.user = User.objects.create_user("cloud", "cloud@example.com", "Str0ngPass!word")
        self.client.force_authenticate(self.user)
        fixtures = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fixtures, True)
        with open(make_clip(os.path.join(fixtures, "clip.mov"), size="854x480"), "rb") as handle:
            self.original = handle.read()

    def objects(self):
        return {
            item["Key"]: self.s3.get_object(Bucket=BUCKET, Key=item["Key"])["Body"].read()
            for item in self.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
        }

    def upload(self):
        with mock.patch("videos.tasks.compress_uploaded_video.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("videos:video-list-create"),
                    {"title": "Cloud clip", "category": "Gaming", "visibility": "public",
                     "video_file": SimpleUploadedFile("clip.mov", self.original, content_type="video/quicktime")},
                    format="multipart",
                )
        self.assertEqual(response.status_code, 201, response.data)
        delay.assert_called_once()
        return response.data["id"]

    def test_only_compressed_bytes_reach_the_bucket(self):
        video_id = self.upload()
        self.assertEqual(self.objects(), {}, "nothing may reach the bucket before compression")

        compress_uploaded_video.apply(args=[video_id])
        video = Video.objects.get(pk=video_id)
        stored = self.objects()

        self.assertEqual(video.status, Video.Status.PUBLISHED)
        self.assertIn(video.video_file.name, stored)
        self.assertTrue(video.video_file.name.endswith(".mp4"))
        self.assertNotIn(self.original, stored.values())
        self.assertLess(len(stored[video.video_file.name]), len(self.original))
        self.assertEqual(stored[video.video_file.name][4:8], b"ftyp")
        self.assertIn(video.video_qualities["360p"], stored)
        self.assertIn(video.video_qualities["480p"], stored)
        self.assertIn(video.thumbnail.name, stored)
        self.assertFalse(os.path.exists(staging_directory(video_id)))

        data = self.client.get(reverse("videos:video-detail", args=[video_id])).data
        self.assertIn("X-Amz-Signature=", data["video_file"])
        self.assertIn("X-Amz-Signature=", data["video_qualities"]["480p"])

    def test_storage_failure_retries_then_succeeds(self):
        video_id = self.upload()
        from storages.backends.s3 import S3Storage
        real_save = S3Storage._save
        calls = {"n": 0}

        def flaky(storage, name, content):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionError("Tigris unavailable")
            return real_save(storage, name, content)

        with mock.patch.object(S3Storage, "_save", flaky):
            compress_uploaded_video.apply(args=[video_id])
        video = Video.objects.get(pk=video_id)
        self.assertEqual(video.status, Video.Status.PUBLISHED)
        self.assertNotIn(self.original, self.objects().values())

    def test_storage_failure_after_retries_marks_failed_without_objects(self):
        video_id = self.upload()
        from storages.backends.s3 import S3Storage
        with mock.patch.object(S3Storage, "_save", side_effect=ConnectionError("Tigris unavailable")):
            compress_uploaded_video.apply(args=[video_id])
        video = Video.objects.get(pk=video_id)
        self.assertEqual(video.status, Video.Status.FAILED)
        self.assertIn("storage", video.processing_error)
        self.assertFalse(video.video_file)
        self.assertEqual(self.objects(), {})
        self.assertFalse(os.path.exists(staging_directory(video_id)))


@needs_ffmpeg
class ThumbnailSeekTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        self.user = get_user_model().objects.create_user("thumbs", "t@example.com", "Str0ngPass!word")

    def test_soundtrack_longer_than_picture_still_gets_a_thumbnail(self):
        path = os.path.join(self.media, "short_picture.mp4")
        subprocess.run(
            [FFMPEG, "-y", "-v", "error",
             "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path],
            check=True, capture_output=True,
        )
        self.assertEqual(tasks.probe_duration(path), 12)
        video = Video.objects.create(owner=self.user, title="Tail", status=Video.Status.PROCESSING, duration=12)
        self.assertEqual(tasks.generate_video_thumbnail(video, path), "Thumbnail generated successfully.")
        video.refresh_from_db()
        self.assertTrue(video.thumbnail.name)
