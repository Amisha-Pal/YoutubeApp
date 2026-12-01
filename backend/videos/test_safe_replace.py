import os
import shutil
import tempfile
import unittest
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.conf import settings
from django.core.files.storage import default_storage
from django.test import SimpleTestCase, TestCase, override_settings

from .models import Video
from .tasks import process_uploaded_video
from .test_storage import make_sample_video
from .views import delete_video_files

User = get_user_model()


@unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg not installed")
class QualityReplacementTests(TestCase):
    def setUp(self):
        self.media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        settings_override = override_settings(MEDIA_ROOT=self.media_root)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.owner = User.objects.create_user("o", "o@example.com", "Str0ngPass!word")
        self.video = Video(owner=self.owner, title="Clip", status=Video.Status.PROCESSING)
        self.video.video_file.save("clip.mp4", ContentFile(make_sample_video(480)), save=False)
        self.video.save()
        process_uploaded_video(self.video.id)
        self.video.refresh_from_db()
        self.first = dict(self.video.video_qualities)

    def path(self, name):
        return os.path.join(self.media_root, name)

    def test_failed_upload_keeps_previous_renditions(self):
        real_save = FileSystemStorage.save
        calls = []

        def flaky_save(storage, name, *args, **kwargs):
            if "/qualities/" in name:
                calls.append(name)
                if len(calls) == 2:
                    raise OSError("upload failed")
            return real_save(storage, name, *args, **kwargs)

        with mock.patch.object(FileSystemStorage, "save", flaky_save):
            result = process_uploaded_video(self.video.id)

        self.assertIn("failed", result)
        self.video.refresh_from_db()
        self.assertEqual(self.video.video_qualities, self.first)
        self.assertEqual(self.video.status, Video.Status.PUBLISHED)
        for name in self.first.values():
            self.assertTrue(os.path.isfile(self.path(name)), name)
        quality_dir = os.path.dirname(self.path(self.first["360p"]))
        self.assertEqual(sorted(os.listdir(quality_dir)), sorted(os.path.basename(n) for n in self.first.values()))

    def test_successful_reprocess_replaces_then_removes_old(self):
        process_uploaded_video(self.video.id)
        self.video.refresh_from_db()
        self.assertEqual(set(self.video.video_qualities), set(self.first))
        for label, name in self.video.video_qualities.items():
            self.assertNotEqual(name, self.first[label])
            self.assertTrue(os.path.isfile(self.path(name)))
            self.assertFalse(os.path.exists(self.path(self.first[label])))

    def test_delete_keeps_files_used_by_another_video(self):
        shared_360p = self.first["360p"]
        other = Video.objects.create(
            owner=self.owner,
            title="Copy",
            status=Video.Status.PUBLISHED,
            video_file=self.video.video_file.name,
            thumbnail=self.video.thumbnail.name,
            video_qualities={"360p": shared_360p},
        )
        delete_video_files(self.video)
        self.video.delete()

        # Shared with the other row: kept, including the file in the deleted video's qualities folder.
        self.assertTrue(os.path.isfile(self.path(other.video_file.name)))
        self.assertTrue(os.path.isfile(self.path(other.thumbnail.name)))
        self.assertTrue(os.path.isfile(self.path(shared_360p)))
        # Not shared: removed.
        self.assertFalse(os.path.exists(self.path(self.first["480p"])))

        shared_original = other.video_file.name
        delete_video_files(other)
        self.assertFalse(os.path.exists(self.path(shared_360p)))
        self.assertFalse(os.path.exists(self.path(shared_original)))
        self.assertEqual(os.listdir(os.path.dirname(self.path(shared_360p))), [])

    def test_missing_original_does_not_unpublish(self):
        os.remove(self.path(self.video.video_file.name))
        result = process_uploaded_video(self.video.id)
        self.assertIn("does not exist", result)
        self.video.refresh_from_db()
        self.assertEqual(self.video.status, Video.Status.PUBLISHED)

    def test_new_upload_failure_is_marked_failed(self):
        video = Video(owner=self.owner, title="New", status=Video.Status.PROCESSING)
        video.video_file.save("bad.mp4", ContentFile(b"not a video"), save=False)
        video.save()
        process_uploaded_video(video.id)
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.FAILED)


class TestIsolationTests(SimpleTestCase):
    def test_tests_use_local_storage_and_fake_credentials(self):
        self.assertTrue(settings.TESTING)
        self.assertFalse(settings.USE_S3_STORAGE)
        self.assertIsInstance(default_storage, FileSystemStorage)
        self.assertIn("youtubeapp-test-media-", str(settings.MEDIA_ROOT))
        self.assertEqual(os.environ["AWS_ACCESS_KEY_ID"], "testing")
        self.assertEqual(os.environ["AWS_SECRET_ACCESS_KEY"], "testing")
