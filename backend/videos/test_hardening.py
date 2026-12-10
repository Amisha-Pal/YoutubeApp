"""Visibility leaks, query counts, registration rules, health check and resume_processing."""

from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import Comment, Playlist, PlaylistVideo, Subscription, Video
from .tests import BaseTestCase, User, make_video, results


class CommentVisibilityTests(BaseTestCase):
    def test_comment_on_private_video_hidden_from_others(self):
        comment = Comment.objects.create(video=self.private, user=self.owner, content="secret")
        url = reverse("videos:comment-detail", args=[comment.id])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_authenticate(self.viewer)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_comment_on_public_video_readable(self):
        comment = Comment.objects.create(video=self.public, user=self.owner, content="hi")
        self.assertEqual(self.client.get(reverse("videos:comment-detail", args=[comment.id])).status_code, 200)


class PlaylistVisibilityTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.playlist = Playlist.objects.create(owner=self.viewer, title="Mix", visibility="public")
        self.extra = make_video(self.owner, "Extra")
        for position, video in enumerate([self.public, self.extra]):
            PlaylistVideo.objects.create(playlist=self.playlist, video=video, position=position)

    def test_video_made_private_disappears_from_playlist(self):
        Video.objects.filter(pk=self.extra.pk).update(visibility=Video.Visibility.PRIVATE)
        detail = self.client.get(reverse("videos:playlist-detail", args=[self.playlist.id])).data
        self.assertEqual([item["video"] for item in detail["videos"]], [self.public.id])
        self.assertEqual(detail["videos_count"], 1)
        listed = results(self.client.get(reverse("videos:playlist-list-create")))
        self.assertEqual([item["video"] for item in listed[0]["videos"]], [self.public.id])

    def test_owner_of_the_video_still_sees_it(self):
        Video.objects.filter(pk=self.extra.pk).update(visibility=Video.Visibility.PRIVATE)
        self.client.force_authenticate(self.owner)
        detail = self.client.get(reverse("videos:playlist-detail", args=[self.playlist.id])).data
        self.assertEqual(detail["videos_count"], 2)

    def test_reorder_with_a_hidden_entry_keeps_it_last(self):
        third = make_video(self.owner, "Third")
        PlaylistVideo.objects.create(playlist=self.playlist, video=third, position=2)
        Video.objects.filter(pk=self.extra.pk).update(visibility=Video.Visibility.PRIVATE)
        self.client.force_authenticate(self.viewer)
        response = self.client.post(
            reverse("videos:playlist-reorder", args=[self.playlist.id]),
            {"video_ids": [third.id, self.public.id]},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        order = list(self.playlist.playlist_items.order_by("position").values_list("video_id", flat=True))
        self.assertEqual(order, [third.id, self.public.id, self.extra.id])

    def test_reorder_still_rejects_unknown_ids(self):
        self.client.force_authenticate(self.viewer)
        response = self.client.post(
            reverse("videos:playlist-reorder", args=[self.playlist.id]),
            {"video_ids": [self.public.id]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)


class ChannelQueryCountTests(BaseTestCase):
    def test_channel_search_query_count_does_not_grow_with_results(self):
        self.client.force_authenticate(self.viewer)
        url = reverse("videos:channel-search")
        with CaptureQueriesContext(connection) as few:
            self.client.get(url)
        for index in range(10):
            user = User.objects.create_user(f"chan{index}", f"chan{index}@example.com", "Str0ngPass!word")
            make_video(user, f"V{index}")
            Subscription.objects.create(subscriber=self.viewer, channel=user)
        with CaptureQueriesContext(connection) as many:
            response = self.client.get(url)
        self.assertEqual(len(many), len(few))
        channels = results(response)
        channel = next(c for c in channels if c["username"] == "chan0")
        self.assertEqual((channel["videos_count"], channel["subscribers_count"], channel["is_subscribed"]), (1, 1, True))
        owner = results(self.client.get(url, {"search": "owner"}))[0]
        self.assertEqual(owner["videos_count"], 1)  # only the public published video

    def test_subscribed_channels_annotated(self):
        Subscription.objects.create(subscriber=self.viewer, channel=self.owner)
        self.client.force_authenticate(self.viewer)
        data = self.client.get(reverse("videos:subscribed-channels")).data
        self.assertEqual(data[0]["is_subscribed"], True)
        self.assertEqual(data[0]["subscribers_count"], 1)


class RegistrationPasswordTests(TestCase):
    def register(self, password, username="newuser"):
        return self.client.post(
            reverse("accounts:register"),
            {"username": username, "email": f"{username}@example.com", "password": password},
        )

    def test_common_or_numeric_passwords_rejected(self):
        for password in ("password123", "12345678901", "newuser123"):
            response = self.register(password)
            self.assertEqual(response.status_code, 400, password)
            self.assertIn("password", response.json())
        self.assertFalse(User.objects.filter(username="newuser").exists())

    def test_strong_password_accepted(self):
        self.assertEqual(self.register("Str0ngPass!word").status_code, 201)


class HealthCheckTests(TestCase):
    def test_ok(self):
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_database_down(self):
        with mock.patch("config.health.connection.cursor", side_effect=Exception("down")):
            self.assertEqual(self.client.get("/healthz/").status_code, 503)

    @override_settings(ALLOWED_HOSTS=["api.example.com"], SECURE_SSL_REDIRECT=True)
    def test_unknown_host_and_plain_http_still_ok(self):
        response = self.client.get("/healthz/", HTTP_HOST="10.0.0.5:10000")
        self.assertEqual(response.status_code, 200)


class ResumeProcessingTests(BaseTestCase):
    def test_queues_only_processing_videos(self):
        with mock.patch("videos.management.commands.resume_processing.compress_uploaded_video.delay") as delay:
            out = StringIO()
            call_command("resume_processing", stdout=out)
        delay.assert_called_once_with(self.processing.id)
        self.assertIn(str(self.processing.id), out.getvalue())

    def test_dry_run_queues_nothing(self):
        with mock.patch("videos.management.commands.resume_processing.compress_uploaded_video.delay") as delay:
            call_command("resume_processing", "--dry-run", stdout=StringIO())
        delay.assert_not_called()

    def test_nothing_to_do(self):
        Video.objects.filter(status=Video.Status.PROCESSING).delete()
        out = StringIO()
        call_command("resume_processing", stdout=out)
        self.assertIn("No videos", out.getvalue())


class PublishOnceTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        Subscription.objects.create(subscriber=self.viewer, channel=self.owner)

    def run_processing(self, other_run_publishes=False):
        from .models import Notification
        from .tasks import _process_video

        def fake_media(video, path):
            video.width, video.height = 1920, 1080
            if other_run_publishes:
                Video.objects.filter(pk=video.pk).update(status=Video.Status.PUBLISHED)
            return 30, "Thumbnail generated successfully.", {"360p": "x"}

        with mock.patch("videos.tasks._process_media", side_effect=fake_media), \
                mock.patch("videos.tasks.send_notification_to_user"):
            message = _process_video(self.processing.id, local_path="unused.mp4")
        return message, Notification.objects.filter(video=self.processing).count()

    def test_publishes_and_notifies_once(self):
        message, notified = self.run_processing()
        self.assertIn("processed successfully", message)
        self.assertEqual(notified, 1)
        self.processing.refresh_from_db()
        self.assertEqual((self.processing.status, self.processing.duration, self.processing.width), (Video.Status.PUBLISHED, 30, 1920))

    def test_second_run_does_not_notify_again(self):
        message, notified = self.run_processing(other_run_publishes=True)
        self.assertIn("already published", message)
        self.assertEqual(notified, 0)
