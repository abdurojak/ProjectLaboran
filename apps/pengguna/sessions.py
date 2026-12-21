from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.db.models import F
from django.middleware.csrf import rotate_token
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import Pengguna


def start_user_session(request, pengguna):
    request.session.cycle_key()
    rotate_token(request)
    request.session['pengguna_id'] = pengguna.pk
    request.session['session_version'] = pengguna.session_version


def session_group(pengguna):
    return f'account.{pengguna.pk}.{pengguna.session_version}'


def browser_group(session_key):
    # Channel names can be logged; never expose a session cookie in them.
    digest = salted_hmac('labhub.websocket', session_key, algorithm='sha256').hexdigest()
    return f'browser.{digest}'


def end_user_session(request):
    key = request.session.session_key
    request.session.flush()
    if key:
        transaction.on_commit(lambda: _close_sockets(browser_group(key)), robust=True)


@database_sync_to_async
def socket_user(scope):
    session = scope.get('session', {})
    if not session.get('pengguna_id'):
        return None
    return Pengguna.objects.filter(
        pk=session['pengguna_id'],
        session_version=session.get('session_version', 0),
        is_verified=True,
    ).exclude(role='laboran', must_change_password=True).first()


def _close_sockets(group):
    layer = get_channel_layer()
    if layer:
        async_to_sync(layer.group_send)(group, {'type': 'account.revoked'})


def revoke_previous_sessions(pengguna):
    from apps.mobile_api.models import MobilePushDevice, MobileSession

    old_group = session_group(pengguna)
    MobileSession.objects.filter(
        pengguna=pengguna, revoked_at__isnull=True,
    ).update(revoked_at=timezone.now())
    MobilePushDevice.objects.filter(session__pengguna=pengguna).delete()
    transaction.on_commit(lambda: _close_sockets(old_group), robust=True)


def change_password(pengguna, password, **changes):
    encoded = make_password(password)
    with transaction.atomic():
        # A second request using the same reset grant must not overwrite the first.
        updated = Pengguna.objects.filter(
            pk=pengguna.pk, session_version=pengguna.session_version,
        ).update(
            password=encoded, session_version=F('session_version') + 1,
            diperbarui_pada=timezone.now(), **changes,
        )
        if not updated:
            return False
        revoke_previous_sessions(pengguna)
    pengguna.password = encoded
    pengguna.session_version += 1
    for name, value in changes.items():
        setattr(pengguna, name, value)
    return True
