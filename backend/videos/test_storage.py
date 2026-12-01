import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import Video
from .storage_utils import media_reference_url, storage_name_from_reference
from . import tasks
from .tasks import process_uploaded_video

# Route the Tigris endpoint into moto so tests never reach the real service.
os.environ["MOTO_S3_CUSTOM_ENDPOINTS"] = "https://t3.storage.dev"

try:
    import boto3
    from moto import mock_aws
except ImportError:  # pragma: no cover
    mock_aws = None

User = get_user_model()
BUCKET = "youtube-media"
ENDPOINT = "https://t3.storage.dev"

S3_STORAGES = {
    "default": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": BUCKET,
            "endpoint_url": ENDPOINT,
            "region_name": "us-east-1",
            "signature_version": "s3v4",
            # moto only routes path-style requests for custom endpoints.
            "addressing_style": "path",
            "querystring_auth": True,
            "querystring_expire": 600,
            "default_acl": None,
            "file_overwrite": False,
        },
    },
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

S3_SETTINGS = dict(
    STORAGES=S3_STORAGES,
    AWS_STORAGE_BUCKET_NAME=BUCKET,
    AWS_S3_ENDPOINT_URL=ENDPOINT,
    AWS_LOCATION="",
)


def make_sample_video(height=480, seconds=2):
    path = tempfile.mktemp(suffix=".mp4")
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=size={(height * 16 // 9) // 2 * 2}x{height}:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path,
        ],
        capture_output=True,
        check=True,
    )
    with open(path, "rb") as handle:
        data = handle.read()
    os.remove(path)
    return data


@override_settings(**S3_SETTINGS)
class StorageReferenceTests(SimpleTestCase):
    def test_storage_names_pass_through(self):
        self.assertEqual(
            storage_name_from_reference("videos/qualities/3/360p.mp4"),
            "videos/qualities/3/360p.mp4",
        )

    def test_legacy_media_urls_are_resolved(self):
        for value in (
            "/media/videos/qualities/3/360p.mp4",
            "http://127.0.0.1:8000/media/videos/qualities/3/360p.mp4",
        ):
            self.assertEqual(storage_name_from_reference(value), "videos/qualities/3/360p.mp4")

    def test_bucket_urls_are_resolved(self):
        for value in (
            f"https://{BUCKET}.t3.storage.dev/videos/a%20b.mp4?X-Amz-Signature=old",
            f"https://t3.storage.dev/{BUCKET}/videos/a%20b.mp4",
        ):
            self.assertEqual(storage_name_from_reference(value), "videos/a b.mp4")

    def test_foreign_urls_are_left_alone(self):
        url = "https://cdn.example.com/video.mp4"
        self.assertIsNone(storage_name_from_reference(url))
        self.assertEqual(media_reference_url(url), url)


@unittest.skipIf(mock_aws is None or shutil.which("ffmpeg") is None, "moto/ffmpeg not installed")
@override_settings(**S3_SETTINGS)
class TigrisStorageTests(APITestCase):
    def setUp(self):
        env = mock.patch.dict(
            os.environ,
            {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing"},
        )
        env.start()
        self.addCleanup(env.stop)
        self.mock = mock_aws()
        self.mock.start()
        self.s3 = boto3.client("s3", region_name="us-east-1", endpoint_url=ENDPOINT)
        self.s3.create_bucket(Bucket=BUCKET)
        self.owner = User.objects.create_user("owner", "owner@example.com", "Str0ngPass!word")

    def tearDown(self):
        self.mock.stop()

    def keys(self):
        return sorted(
            item["Key"] for item in self.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
        )

    def make_video(self, height=480):
        video = Video(owner=self.owner, title="Cloud", status=Video.Status.PROCESSING)
        video.video_file.save("clip.mp4", ContentFile(make_sample_video(height)), save=False)
        video.save()
        return video

    def test_processing_stores_thumbnail_and_qualities_in_bucket(self):
        video = self.make_video(480)
        self.assertEqual(default_storage.__class__.__name__, "S3Storage")

        result = process_uploaded_video(video.id)

        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.PUBLISHED, result)
        self.assertEqual(set(video.video_qualities), {"360p", "480p"})
        self.assertEqual(
            video.video_qualities["360p"],
            f"videos/qualities/{video.id}/360p.mp4",
        )
        keys = self.keys()
        self.assertIn(video.video_file.name, keys)
        self.assertIn(video.thumbnail.name, keys)
        self.assertIn(f"videos/qualities/{video.id}/480p.mp4", keys)
        head = self.s3.head_object(Bucket=BUCKET, Key=f"videos/qualities/{video.id}/360p.mp4")
        self.assertEqual(head["ContentType"], "video/mp4")
        self.assertGreater(video.duration, 0)

    def test_api_returns_fresh_signed_urls(self):
        video = self.make_video(360)
        process_uploaded_video(video.id)

        response = self.client.get(reverse("videos:video-detail", args=[video.id]))
        self.assertEqual(response.status_code, 200)
        for url in (
            response.data["video_file"],
            response.data["thumbnail"],
            response.data["video_qualities"]["360p"],
        ):
            parsed = urlparse(url)
            self.assertEqual(parsed.netloc, "t3.storage.dev")
            self.assertTrue(parsed.path.startswith(f"/{BUCKET}/"))
            query = parse_qs(parsed.query)
            self.assertIn("X-Amz-Signature", query)
            self.assertEqual(query["X-Amz-Expires"], ["600"])

    def test_signed_url_supports_range_requests(self):
        video = self.make_video(360)
        result = process_uploaded_video(video.id)
        video.refresh_from_db()
        self.assertIn("360p", video.video_qualities, result)
        response = self.s3.get_object(
            Bucket=BUCKET, Key=video.video_qualities["360p"], Range="bytes=0-99"
        )
        self.assertEqual(response["ResponseMetadata"]["HTTPStatusCode"], 206)
        self.assertEqual(len(response["Body"].read()), 100)

    def test_legacy_quality_urls_are_resigned(self):
        video = self.make_video(360)
        video.status = Video.Status.PUBLISHED
        video.video_qualities = {"360p": "/media/videos/qualities/legacy/360p.mp4"}
        video.save()

        response = self.client.get(reverse("videos:video-detail", args=[video.id]))
        url = response.data["video_qualities"]["360p"]
        self.assertTrue(url.startswith(f"https://t3.storage.dev/{BUCKET}/videos/qualities/legacy/360p.mp4?"))

    def test_deleting_video_removes_bucket_objects(self):
        video = self.make_video(360)
        process_uploaded_video(video.id)
        self.assertTrue(self.keys())

        self.client.force_authenticate(self.owner)
        response = self.client.delete(reverse("videos:video-detail", args=[video.id]))

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.keys(), [])

    def test_download_url_forces_attachment(self):
        video = self.make_video(360)
        video.status = Video.Status.PUBLISHED
        video.save()

        response = self.client.get(reverse("videos:video-download", args=[video.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["direct"])
        query = parse_qs(urlparse(response.data["url"]).query)
        self.assertEqual(
            query["response-content-disposition"],
            ['attachment; filename="Cloud.mp4"'],
        )
        body = self.s3.get_object(Bucket=BUCKET, Key=video.video_file.name)["Body"].read()
        self.assertGreater(len(body), 0)

    def test_download_respects_visibility(self):
        video = self.make_video(360)
        video.status = Video.Status.PUBLISHED
        video.visibility = Video.Visibility.PRIVATE
        video.save()

        response = self.client.get(reverse("videos:video-download", args=[video.id]))
        self.assertEqual(response.status_code, 404)

    def test_download_url_is_signed_for_public_buckets(self):
        video = self.make_video(360)
        video.status = Video.Status.PUBLISHED
        video.save()
        storage = Video._meta.get_field("video_file").storage

        with mock.patch.object(storage, "querystring_auth", False):
            response = self.client.get(reverse("videos:video-download", args=[video.id]))

        query = parse_qs(urlparse(response.data["url"]).query)
        self.assertIn("X-Amz-Signature", query)
        self.assertIn("response-content-disposition", query)

    def test_video_deleted_during_processing_leaves_no_objects(self):
        video = self.make_video(360)
        real_generate = tasks.generate_video_qualities

        def generate_then_delete(target, path):
            result = real_generate(target, path)
            self.client.force_authenticate(self.owner)
            self.client.delete(reverse("videos:video-detail", args=[target.id]))
            return result

        with mock.patch.object(tasks, "generate_video_qualities", generate_then_delete):
            message = process_uploaded_video(video.id)

        self.assertIn("deleted during processing", message)
        self.assertEqual(self.keys(), [])

    def test_uploads_with_same_name_do_not_overwrite(self):
        first = self.make_video(360)
        second = self.make_video(360)
        self.assertNotEqual(first.video_file.name, second.video_file.name)


class LocalStorageProcessingTests(TestCase):
    @unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg not installed")
    def test_local_processing_still_works(self):
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)
        with override_settings(MEDIA_ROOT=media_root):
            owner = User.objects.create_user("local", "local@example.com", "Str0ngPass!word")
            video = Video(owner=owner, title="Local", status=Video.Status.PROCESSING)
            video.video_file.save("clip.mp4", ContentFile(make_sample_video(360)), save=False)
            video.save()

            process_uploaded_video(video.id)
            video.refresh_from_db()

            self.assertEqual(video.status, Video.Status.PUBLISHED)
            self.assertTrue(
                os.path.isfile(os.path.join(media_root, video.video_qualities["360p"]))
            )
            self.assertTrue(os.path.isfile(video.thumbnail.path))
