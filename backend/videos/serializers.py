from pathlib import Path
import logging

from rest_framework import serializers
from rest_framework.exceptions import APIException
from .storage_utils import media_reference_url, remove_staging, stage_upload
from .models import (
    Video,
    VideoReaction,
    Comment,
    CommentReaction,
    Notification,
    NotificationPreference,
    Playlist,
    PlaylistVideo,
)
from django.core.files.storage import default_storage

logger = logging.getLogger(__name__)


class UploadStorageUnavailable(APIException):
    status_code = 503
    default_detail = "The server could not store the upload. Please try again later."
    default_code = "upload_storage_unavailable"


class VideoSerializer(serializers.ModelSerializer):

    owner_username = serializers.ReadOnlyField(source="owner.username")

    likes_count = serializers.SerializerMethodField()
    dislikes_count = serializers.SerializerMethodField()
    user_reaction = serializers.SerializerMethodField()
    video_qualities = serializers.SerializerMethodField()
    is_short = serializers.BooleanField(read_only=True)
    processing_stage = serializers.SerializerMethodField()

    video_file = serializers.FileField(
        required=True,
        allow_empty_file=False,
    )

    thumbnail = serializers.ImageField(
        required=False,
        allow_null=True,
    )

    MAX_VIDEO_SIZE = 500 * 1024 * 1024  # 500 MB
    MAX_THUMBNAIL_SIZE = 5 * 1024 * 1024  # 5 MB

    ALLOWED_VIDEO_EXTENSIONS = {
        ".mp4",
        ".mov",
        ".webm",
        ".mkv",
    }

    ALLOWED_THUMBNAIL_EXTENSIONS = {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
    }

    class Meta:
        model = Video

        fields = [
            "id",
            "owner",
            "owner_username",
            "title",
            "description",
            "category",
            "visibility",
            "video_file",
            "video_qualities",
            "thumbnail",
            "status",
            "duration",
            "width",
            "height",
            "is_short",
            "processing_stage",
            "processing_error",
            "views_count",
            "created_at",
            "updated_at",
            "likes_count",
            "dislikes_count",
            "user_reaction",
        ]

        read_only_fields = [
            "id",
            "owner",
            "owner_username",
            "status",
            "duration",
            "width",
            "height",
            "processing_error",
            "views_count",
            "created_at",
            "updated_at",
        ]

    def validate_title(self, value):
        value = value.strip()

        if not value:
            raise serializers.ValidationError(
                "Video title cannot be empty."
            )

        return value

    def validate_video_file(self, value):
        extension = Path(value.name).suffix.lower()

        if extension not in self.ALLOWED_VIDEO_EXTENSIONS:
            raise serializers.ValidationError(
                "Only MP4, MOV, WEBM and MKV videos are allowed."
            )

        if value.size > self.MAX_VIDEO_SIZE:
            raise serializers.ValidationError(
                "Video size cannot exceed 500 MB."
            )

        if value.size == 0:
            raise serializers.ValidationError(
                "Video file cannot be empty."
            )

        return value

    def validate_thumbnail(self, value):
        if value is None:
            return value

        extension = Path(value.name).suffix.lower()

        if extension not in self.ALLOWED_THUMBNAIL_EXTENSIONS:
            raise serializers.ValidationError(
                "Only JPG, JPEG, PNG and WEBP thumbnails are allowed."
            )

        if value.size > self.MAX_THUMBNAIL_SIZE:
            raise serializers.ValidationError(
                "Thumbnail size cannot exceed 5 MB."
            )

        if value.size == 0:
            raise serializers.ValidationError(
                "Thumbnail cannot be empty."
            )

        return value

    def create(self, validated_data):
        # The original stays on local disk; only the worker's compressed copy reaches storage.
        upload = validated_data.pop("video_file")
        video = super().create(validated_data)

        try:
            stage_upload(video.pk, upload, Path(upload.name).suffix.lower())
        except OSError as exc:
            logger.exception("Could not stage upload for video %s", video.pk)
            remove_staging(video.pk)
            if video.thumbnail:
                video.thumbnail.delete(save=False)
            video.delete()
            raise UploadStorageUnavailable() from exc

        return video

    def get_processing_stage(self, obj):
        if obj.status != Video.Status.PROCESSING:
            return None
        return "processing" if obj.video_file else "compressing"

    def get_fields(self):
        fields = super().get_fields()
        # The source video cannot be replaced after upload.
        if self.instance is not None and not isinstance(self.instance, (list, tuple)):
            fields["video_file"].read_only = True
        return fields

    def get_video_qualities(self, obj):
        request = self.context.get("request")
        qualities = {}
        for label, reference in (obj.video_qualities or {}).items():
            url = media_reference_url(reference, obj.video_file.storage)
            if url and request is not None and url.startswith("/"):
                url = request.build_absolute_uri(url)
            qualities[label] = url
        return qualities

    def get_likes_count(self, obj):
        if hasattr(obj, "likes_total"):
            return obj.likes_total
        return obj.reactions.filter(
            reaction=VideoReaction.ReactionType.LIKE
        ).count()

    def get_dislikes_count(self, obj):
        if hasattr(obj, "dislikes_total"):
            return obj.dislikes_total
        return obj.reactions.filter(
            reaction=VideoReaction.ReactionType.DISLIKE
        ).count()

    def get_user_reaction(self, obj):
        request = self.context.get("request")

        if not request or not request.user.is_authenticated:
            return None
        if hasattr(obj, "current_user_reaction"):
            return obj.current_user_reaction
        reaction = obj.reactions.filter(
            user=request.user
        ).first()

        return reaction.reaction if reaction else None

class CommentSerializer(serializers.ModelSerializer):

    username = serializers.ReadOnlyField(source="user.username")

    replies = serializers.SerializerMethodField()

    likes_count = serializers.SerializerMethodField()
    dislikes_count = serializers.SerializerMethodField()
    user_reaction = serializers.SerializerMethodField()

    class Meta:
        model = Comment

        fields = [
            "id",
            "video",
            "user",
            "username",
            "parent",
            "content",
            "created_at",
            "updated_at",
            "likes_count",
            "dislikes_count",
            "user_reaction",
            "replies",
        ]

        read_only_fields = [
            "id",
            "video",
            "user",
            "username",
            "created_at",
            "updated_at",
            "replies",
            "likes_count",
            "dislikes_count",
            "user_reaction",
        ]

    def get_replies(self, obj):
        replies = obj.replies.all()

        return CommentSerializer(
            replies,
            many=True,
            context=self.context,
        ).data

    # Iterate over .all() so prefetched reactions are reused (no N+1 queries).
    def get_likes_count(self, obj):
        return sum(
            1 for r in obj.reactions.all()
            if r.reaction == CommentReaction.ReactionType.LIKE
        )

    def get_dislikes_count(self, obj):
        return sum(
            1 for r in obj.reactions.all()
            if r.reaction == CommentReaction.ReactionType.DISLIKE
        )

    def get_user_reaction(self, obj):
        request = self.context.get("request")

        if not request or not request.user.is_authenticated:
            return None

        for reaction in obj.reactions.all():
            if reaction.user_id == request.user.id:
                return reaction.reaction
        return None

    def validate_content(self, value):
        value = value.strip()

        if not value:
            raise serializers.ValidationError(
                "Comment cannot be empty."
            )

        if len(value) > 2000:
            raise serializers.ValidationError(
                "Comment cannot exceed 2000 characters."
            )

        return value


class NotificationSerializer(serializers.ModelSerializer):

    sender_username = serializers.ReadOnlyField(
        source="sender.username"
    )

    video_title = serializers.ReadOnlyField(
        source="video.title"
    )

    class Meta:
        model = Notification

        fields = [
            "id",
            "recipient",
            "sender",
            "sender_username",
            "video",
            "video_title",
            "notification_type",
            "message",
            "is_read",
            "created_at",
        ]

        read_only_fields = [
            "id",
            "recipient",
            "sender",
            "sender_username",
            "video",
            "video_title",
            "notification_type",
            "message",
            "created_at",
        ]

class NotificationPreferenceSerializer(serializers.ModelSerializer):

    class Meta:
        model = NotificationPreference

        fields = [
            "new_video",
            "new_comment",
            "new_reply",
            "new_subscriber",
            "new_like",
            "sound_enabled",
            "updated_at",
        ]

        read_only_fields = [
            "updated_at",
        ]

from django.contrib.auth import get_user_model
User = get_user_model()

class ChannelProfileSerializer(serializers.ModelSerializer):

    subscribers_count = serializers.SerializerMethodField()
    videos_count = serializers.SerializerMethodField()
    is_subscribed = serializers.SerializerMethodField()
    channel_customization = serializers.SerializerMethodField()

    class Meta:
        model = User

        fields = [
            "id",
            "username",
            "subscribers_count",
            "videos_count",
            "is_subscribed",
            "channel_customization",
        ]

    def get_subscribers_count(self, obj):
        if hasattr(obj, "subscribers_total"):
            return obj.subscribers_total
        return obj.subscribers.count()

    def get_videos_count(self, obj):
        if hasattr(obj, "videos_total"):
            return obj.videos_total
        return Video.objects.filter(
            owner=obj,
            status=Video.Status.PUBLISHED,
            visibility=Video.Visibility.PUBLIC,
        ).count()

    def get_is_subscribed(self, obj):
        request = self.context.get("request")

        if not request or not request.user.is_authenticated:
            return False

        if hasattr(obj, "user_is_subscribed"):
            return obj.user_is_subscribed

        return obj.subscribers.filter(
            subscriber=request.user
        ).exists()

    def get_channel_customization(self, obj):
        try:
            profile = obj.channel_profile
        except Exception:
            return {
                "profile_picture": None,
                "banner": None,
                "description": "",
            }

        request = self.context.get("request")

        profile_picture = None
        banner = None

        if profile.profile_picture:
            profile_picture = profile.profile_picture.url

            if request:
                profile_picture = request.build_absolute_uri(
                    profile_picture
                )

        if profile.banner:
            banner = profile.banner.url

            if request:
                banner = request.build_absolute_uri(banner)

        return {
            "profile_picture": profile_picture,
            "banner": banner,
            "description": profile.description,
        }

class PlaylistVideoSerializer(serializers.ModelSerializer):

    video_title = serializers.CharField(
        source="video.title",
        read_only=True,
    )

    video_thumbnail = serializers.ImageField(
        source="video.thumbnail",
        read_only=True,
    )

    owner_username = serializers.CharField(
        source="video.owner.username",
        read_only=True,
    )

    class Meta:
        model = PlaylistVideo

        fields = [
            "id",
            "video",
            "video_title",
            "video_thumbnail",
            "owner_username",
            "position",
            "added_at",
        ]

        read_only_fields = [
            "id",
            "video_title",
            "video_thumbnail",
            "owner_username",
            "added_at",
        ]

class PlaylistSerializer(serializers.ModelSerializer):

    owner_username = serializers.CharField(
        source="owner.username",
        read_only=True,
    )

    videos_count = serializers.SerializerMethodField()

    videos = PlaylistVideoSerializer(
        source="playlist_items",
        many=True,
        read_only=True,
    )

    class Meta:
        model = Playlist

        fields = [
            "id",
            "owner",
            "owner_username",
            "title",
            "description",
            "visibility",
            "videos_count",
            "videos",
            "created_at",
            "updated_at",
        ]

        read_only_fields = [
            "id",
            "owner",
            "owner_username",
            "videos_count",
            "videos",
            "created_at",
            "updated_at",
        ]

    def get_videos_count(self, obj):
        return len(obj.playlist_items.all())

    def validate_title(self, value):
        value = value.strip()

        if not value:
            raise serializers.ValidationError(
                "Playlist title cannot be empty."
            )

        return value
        