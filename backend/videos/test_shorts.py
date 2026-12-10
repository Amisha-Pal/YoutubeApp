import json
import shutil
import subprocess
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files import File
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Video
from .tasks import probe_display_size, probe_duration, process_uploaded_video
from .tests import make_video, results

User = get_user_model()
FFMPEG = shutil.which("ffmpeg")


def make_clip(path, width, height, seconds=2):
    subprocess.run(
        [
            FFMPEG, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440",
            "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(path),
        ],
        check=True,
        timeout=120,
    )


class ShortsFilterTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user("creator", "creator@example.com", "Str0ngPass!word")
        self.url = reverse("videos:video-list-create")

    def titles(self, **params):
        return sorted(v["title"] for v in results(self.client.get(self.url, params)))

    def add(self, title, duration, width, height, **extra):
        return make_video(self.owner, title, duration=duration, width=width, height=height, **extra)

    def make_library(self):
        self.add("Long landscape", 600, 1920, 1080)
        self.add("Vertical short", 30, 1080, 1920)
        self.add("Square short", 45, 1080, 1080)
        self.add("Landscape clip", 30, 1920, 1080)
        self.add("Unprobed clip", 30, 0, 0)
        self.add("Long vertical", 90, 1080, 1920)
        self.add("Private short", 20, 720, 1280, visibility=Video.Visibility.PRIVATE)

    def test_shorts_feed_contains_only_shorts(self):
        self.make_library()
        self.assertEqual(self.titles(type="shorts"), ["Square short", "Vertical short"])
        for item in results(self.client.get(self.url, {"type": "shorts"})):
            self.assertTrue(item["is_short"])

    def test_regular_feed_never_contains_shorts(self):
        self.make_library()
        self.assertEqual(
            self.titles(type="videos"),
            ["Landscape clip", "Long landscape", "Long vertical", "Unprobed clip"],
        )
        for item in results(self.client.get(self.url, {"type": "videos"})):
            self.assertFalse(item["is_short"])

    def test_long_video_never_counts_as_short(self):
        self.make_library()
        shorts = self.titles(type="shorts")
        self.assertNotIn("Long landscape", shorts)
        self.assertNotIn("Long vertical", shorts)
        self.assertNotIn("Landscape clip", shorts)

    def test_legacy_duration_short_param_matches_type_shorts(self):
        self.make_library()
        self.assertEqual(self.titles(duration="short"), self.titles(type="shorts"))

    def test_unfiltered_list_still_returns_everything_public(self):
        self.make_library()
        self.assertEqual(len(self.titles()), 6)

    def test_filters_combine_with_category_and_search(self):
        self.add("Music short", 15, 720, 1280, category="Music")
        self.add("Music video", 300, 1280, 720, category="Music")
        self.add("Gaming short", 15, 720, 1280, category="Gaming")
        self.assertEqual(self.titles(type="shorts", category="Music"), ["Music short"])
        self.assertEqual(self.titles(type="videos", category="Music"), ["Music video"])
        self.assertEqual(self.titles(type="shorts", search="gaming"), ["Gaming short"])

    def test_empty_states(self):
        self.assertEqual(self.titles(type="shorts"), [])
        self.assertEqual(self.titles(type="videos"), [])
        self.add("Only short", 30, 1080, 1920)
        self.assertEqual(self.titles(type="videos"), [])
        self.assertEqual(self.titles(type="shorts"), ["Only short"])

    def test_size_is_read_only_through_the_api(self):
        video = self.add("Mine", 600, 1920, 1080)
        self.client.force_authenticate(self.owner)
        response = self.client.patch(
            reverse("videos:video-detail", args=[video.id]),
            {"width": 100, "height": 900, "title": "Mine"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        video.refresh_from_db()
        self.assertEqual((video.width, video.height), (1920, 1080))


class ProbeDisplaySizeTests(unittest.TestCase):
    def fake_probe(self, stream):
        completed = subprocess.CompletedProcess([], 0, stdout=json.dumps({"streams": [stream]}), stderr="")
        return mock.patch("videos.tasks.subprocess.run", return_value=completed)

    def test_rotation_side_data_swaps_dimensions(self):
        with self.fake_probe({"width": 1920, "height": 1080, "side_data_list": [{"rotation": -90}]}):
            self.assertEqual(probe_display_size("x.mp4"), (1080, 1920))

    def test_rotate_tag_swaps_dimensions(self):
        with self.fake_probe({"width": 1920, "height": 1080, "tags": {"rotate": "270"}}):
            self.assertEqual(probe_display_size("x.mp4"), (1080, 1920))

    def test_upside_down_keeps_dimensions(self):
        with self.fake_probe({"width": 1920, "height": 1080, "tags": {"rotate": "180"}}):
            self.assertEqual(probe_display_size("x.mp4"), (1920, 1080))


@unittest.skipIf(FFMPEG is None or shutil.which("ffprobe") is None, "ffmpeg not installed")
class ShortsProcessingTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user("uploader", "uploader@example.com", "Str0ngPass!word")
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def stored_video(self, title, width, height, **extra):
        path = self.work / f"{title}.mp4"
        make_clip(path, width, height)
        video = Video(owner=self.owner, title=title, **extra)
        with open(path, "rb") as handle:
            video.video_file.save(path.name, File(handle))
        return video

    def test_processing_records_size_and_classifies(self):
        vertical = self.stored_video("vertical", 360, 640)
        landscape = self.stored_video("landscape", 640, 360)
        process_uploaded_video(vertical.id)
        process_uploaded_video(landscape.id)
        vertical.refresh_from_db()
        landscape.refresh_from_db()
        self.assertEqual(vertical.status, Video.Status.PUBLISHED)
        self.assertEqual((vertical.width, vertical.height), (360, 640))
        self.assertTrue(vertical.is_short)
        self.assertEqual((landscape.width, landscape.height), (640, 360))
        self.assertFalse(landscape.is_short)
        self.assertTrue(vertical.video_qualities)

    def test_backfill_is_dry_run_by_default_and_only_sets_size(self):
        video = self.stored_video(
            "legacy", 360, 640,
            status=Video.Status.PUBLISHED, visibility=Video.Visibility.PUBLIC, duration=2,
        )
        before = Video.objects.values().get(pk=video.pk)

        out = StringIO()
        call_command("backfill_video_dimensions", stdout=out)
        self.assertIn("360x640", out.getvalue())
        self.assertIn("Short", out.getvalue())
        self.assertEqual(Video.objects.values().get(pk=video.pk), before)

        call_command("backfill_video_dimensions", "--apply", stdout=StringIO())
        after = Video.objects.values().get(pk=video.pk)
        self.assertEqual((after["width"], after["height"]), (360, 640))
        before.update(width=360, height=640)
        self.assertEqual(after, before)

    def test_backfill_skips_missing_originals(self):
        video = make_video(self.owner, "gone", duration=10)
        video.video_file.storage.delete(video.video_file.name)
        out = StringIO()
        call_command("backfill_video_dimensions", "--apply", stdout=out)
        self.assertIn("original file missing", out.getvalue())
        video.refresh_from_db()
        self.assertEqual(video.width, 0)


class ProbeDurationTests(unittest.TestCase):
    def fake_probe(self, data):
        completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(data), stderr="")
        return mock.patch("videos.tasks.subprocess.run", return_value=completed)

    def test_audio_padding_does_not_add_a_second(self):
        with self.fake_probe({"streams": [{"codec_type": "video", "duration": "60.000000"}, {"codec_type": "audio", "duration": "60.023220"}], "format": {"duration": "60.023220"}}):
            self.assertEqual(probe_duration("x.mp4"), 60)

    def test_partial_seconds_round_up(self):
        with self.fake_probe({"streams": [{"codec_type": "video", "duration": "60.400000"}], "format": {"duration": "60.4"}}):
            self.assertEqual(probe_duration("x.mp4"), 61)

    def test_container_duration_when_track_has_none(self):
        with self.fake_probe({"streams": [{"codec_type": "video"}], "format": {"duration": "12.5"}}):
            self.assertEqual(probe_duration("x.mkv"), 13)

    def test_very_short_clip_is_one_second(self):
        with self.fake_probe({"streams": [{"codec_type": "video", "duration": "0.04"}], "format": {}}):
            self.assertEqual(probe_duration("x.mp4"), 1)

    def test_longer_soundtrack_sets_the_length(self):
        streams = [{"codec_type": "video", "duration": "59.0"}, {"codec_type": "audio", "duration": "75.0"}]
        with self.fake_probe({"streams": streams, "format": {"duration": "75.0"}}):
            self.assertEqual(probe_duration("x.mp4"), 75)

    def test_other_tracks_ignored(self):
        streams = [{"codec_type": "video", "duration": "30.0"}, {"codec_type": "subtitle", "duration": "500.0"}]
        with self.fake_probe({"streams": streams, "format": {"duration": "500.0"}}):
            self.assertEqual(probe_duration("x.mkv"), 30)

    def test_missing_duration_is_an_error(self):
        with self.fake_probe({"streams": [{"codec_type": "video", "duration": "N/A"}], "format": {}}):
            with self.assertRaises(ValueError):
                probe_duration("x.mp4")
