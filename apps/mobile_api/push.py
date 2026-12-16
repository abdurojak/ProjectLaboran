import logging

from django.conf import settings
from django.utils import timezone

from .models import MobilePushDevice


logger = logging.getLogger(__name__)


def send_chat_push(message):
    """Best-effort delivery; a push failure must never undo a saved chat message."""
    credential_path = settings.FIREBASE_SERVICE_ACCOUNT_PATH
    if not credential_path:
        return

    try:
        import firebase_admin
        from firebase_admin import credentials, messaging

        try:
            app = firebase_admin.get_app()
        except ValueError:
            app = firebase_admin.initialize_app(credentials.Certificate(credential_path))

        devices = MobilePushDevice.objects.filter(
            session__pengguna_id=message.penerima_id,
            session__revoked_at__isnull=True,
            session__expires_at__gt=timezone.now(),
        ).select_related('session')
        for device in devices:
            channel = {
                'default': 'chat_default_v1',
                'chime': 'chat_chime_v1',
                'soft': 'chat_soft_v1',
                'silent': 'chat_silent_v1',
            }.get(device.sound, 'chat_default_v1')
            try:
                messaging.send(messaging.Message(
                    token=device.token,
                    data={'type': 'chat', 'sender_id': str(message.pengirim_id), 'message_id': str(message.pk)},
                    notification=messaging.Notification(
                        title=f'Pesan dari {message.pengirim.nama_pengguna}',
                        body='Buka LabHub untuk membaca pesan.',
                    ),
                    android=messaging.AndroidConfig(
                        priority='high',
                        notification=messaging.AndroidNotification(channel_id=channel, tag=f'chat-{message.pengirim_id}'),
                    ),
                ), app=app)
            except messaging.UnregisteredError:
                device.delete()
            except Exception:
                logger.exception('Gagal mengirim push chat ke perangkat %s', device.pk)
    except Exception:
        logger.exception('Layanan push chat tidak tersedia')
