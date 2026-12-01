from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from rest_framework_simplejwt.tokens import AccessToken

from config.asgi import application

User = get_user_model()


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class NotificationSocketAuthTests(TransactionTestCase):
    async def connect(self, token=None):
        path = "/ws/notifications/" + (f"?token={token}" if token else "")
        communicator = WebsocketCommunicator(application, path)
        connected, _ = await communicator.connect()
        await communicator.disconnect()
        return connected

    async def test_valid_token_connects(self):
        user = await sync_to_async(User.objects.create_user)("ws", "ws@example.com", "Str0ngPass!word")
        self.assertTrue(await self.connect(str(AccessToken.for_user(user))))

    async def test_missing_or_bad_token_is_rejected(self):
        self.assertFalse(await self.connect())
        self.assertFalse(await self.connect("not-a-jwt"))

    async def test_inactive_user_is_rejected(self):
        user = await sync_to_async(User.objects.create_user)(
            "gone", "gone@example.com", "Str0ngPass!word", is_active=False
        )
        self.assertFalse(await self.connect(str(AccessToken.for_user(user))))
