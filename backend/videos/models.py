from django.conf import settings
from django.db import models

# A Short is at most this long and vertical or square (YouTube's rule).
SHORT_MAX_DURATION = 60


def shorts_filter():
    """Q for Shorts, based on the probed duration and display size; unprobed videos (0x0) are never Shorts."""
    return models.Q(
        duration__gt=0,
        duration__lte=SHORT_MAX_DURATION,
        width__gt=0,
        height__gte=models.F("width"),
    )


class Video(models.Model):

    class Status(models.TextChoices):
        PROCESSING = "processing", "Processing"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"

    class Visibility(models.TextChoices):
        PUBLIC = "public", "Public"
        PRIVATE = "private", "Private"
        UNLISTED = "unlisted", "Unlisted"

    class Category(models.TextChoices):
        EDUCATION = "Education", "Education"
        GAMING = "Gaming", "Gaming"
        MUSIC = "Music", "Music"
        ENTERTAINMENT = "Entertainment", "Entertainment"
        TECHNOLOGY = "Technology", "Technology"
        SPORTS = "Sports", "Sports"
        TRAVEL = "Travel", "Travel"
        NEWS = "News", "News"
        OTHER = "Other", "Other"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="videos",
    )

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)

    category = models.CharField(
        max_length=30,
        choices=Category.choices,
        default=Category.OTHER,
    )

    visibility = models.CharField(
        max_length=10,
        choices=Visibility.choices,
        default=Visibility.PUBLIC,
    )

    video_file = models.FileField(
        upload_to="videos/",
        blank=True,
        null=True,
    )

    video_qualities = models.JSONField(
        default=dict,
        blank=True,
    )

    thumbnail = models.ImageField(
        upload_to="thumbnails/",
        blank=True,
        null=True,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PROCESSING,
    )

    duration = models.PositiveIntegerField(default=0)
    # Display size after rotation, set by FFprobe during processing; 0 means not probed yet.
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    views_count = models.PositiveBigIntegerField(default=0)
    # Why processing failed, shown to the uploader.
    processing_error = models.CharField(max_length=300, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # Public feeds: status + visibility, newest first.
            models.Index(
                fields=["status", "visibility", "-created_at"],
                name="video_feed_idx",
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def is_short(self):
        return (
            0 < self.duration <= SHORT_MAX_DURATION
            and 0 < self.width <= self.height
        )

class VideoReaction(models.Model):

    class ReactionType(models.TextChoices):
        LIKE = "like", "Like"
        DISLIKE = "dislike", "Dislike"

    video = models.ForeignKey(
        Video,
        on_delete=models.CASCADE,
        related_name="reactions",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="video_reactions",
    )

    reaction = models.CharField(
        max_length=10,
        choices=ReactionType.choices,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["video", "user"],
                name="unique_video_user_reaction",
            )
        ]

    def __str__(self):
        return f"{self.user} - {self.video} - {self.reaction}"

class Comment(models.Model):

    video = models.ForeignKey(
        Video,
        on_delete=models.CASCADE,
        related_name="comments",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="video_comments",
    )

    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="replies",
    )

    content = models.TextField(max_length=2000)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} - {self.video}"

class CommentReaction(models.Model):

    class ReactionType(models.TextChoices):
        LIKE = "like", "Like"
        DISLIKE = "dislike", "Dislike"

    comment = models.ForeignKey(
        Comment,
        on_delete=models.CASCADE,
        related_name="reactions",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="comment_reactions",
    )

    reaction = models.CharField(
        max_length=10,
        choices=ReactionType.choices,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["comment", "user"],
                name="unique_comment_user_reaction",
            )
        ]

    def __str__(self):
        return f"{self.user} - {self.comment} - {self.reaction}"


class Subscription(models.Model):

    subscriber = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="subscriptions",
    )

    channel = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="subscribers",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["subscriber", "channel"],
                name="unique_channel_subscription",
            )
        ]

        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.subscriber} subscribed to {self.channel}"

class Notification(models.Model):

    class NotificationType(models.TextChoices):
        NEW_VIDEO = "new_video", "New Video"
        NEW_COMMENT = "new_comment", "New Comment"
        NEW_REPLY = "new_reply", "New Reply"
        NEW_SUBSCRIBER = "new_subscriber", "New Subscriber"
        NEW_LIKE = "new_like", "New Like"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )

    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sent_notifications",
    )

    video = models.ForeignKey(
        Video,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )

    notification_type = models.CharField(
        max_length=20,
        choices=NotificationType.choices,
    )

    message = models.CharField(max_length=255)

    is_read = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["recipient", "-created_at"],
                name="notification_inbox_idx",
            ),
        ]

    def __str__(self):
        return f"{self.recipient} - {self.message}"

class NotificationPreference(models.Model):

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )

    new_video = models.BooleanField(default=True)
    new_comment = models.BooleanField(default=True)
    new_reply = models.BooleanField(default=True)
    new_subscriber = models.BooleanField(default=True)
    new_like = models.BooleanField(default=True)
    sound_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} - Notification Preferences"

class Playlist(models.Model):

    class Visibility(models.TextChoices):
        PUBLIC = "public", "Public"
        PRIVATE = "private", "Private"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="playlists",
    )

    title = models.CharField(max_length=200)

    description = models.TextField(
        blank=True,
        max_length=1000,
    )

    visibility = models.CharField(
        max_length=10,
        choices=Visibility.choices,
        default=Visibility.PUBLIC,
    )

    videos = models.ManyToManyField(
        Video,
        through="PlaylistVideo",
        related_name="playlists",
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} - {self.owner.username}"

class PlaylistVideo(models.Model):

    playlist = models.ForeignKey(
        Playlist,
        on_delete=models.CASCADE,
        related_name="playlist_items",
    )

    video = models.ForeignKey(
        Video,
        on_delete=models.CASCADE,
        related_name="playlist_items",
    )

    position = models.PositiveIntegerField(default=0)

    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "added_at"]

        constraints = [
            models.UniqueConstraint(
                fields=["playlist", "video"],
                name="unique_video_in_playlist",
            )
        ]

    def __str__(self):
        return f"{self.playlist.title} - {self.video.title}"
