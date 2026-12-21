import hashlib
import mimetypes
from datetime import timedelta
from pathlib import PurePosixPath

from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404
from django.urls import reverse
from django.utils._os import safe_join
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.asleb.models import (
    AbsensiAsleb,
    AbsensiMasukAsleb,
    Asleb,
    IzinAbsensiManualAsleb,
    ModulPraktikum,
    HasilPraktikumMahasiswa,
    PesertaPraktikum,
    PengaturanAbsensiAsleb,
)
from apps.asleb.qr_attendance import QR_MAX_AGE_SECONDS, _active_participants, issue_student_token, resolve_scan
from apps.asleb.views import get_praktikum_matkul_queryset
from apps.kalender.realtime import send_data_refresh
import json
from apps.asleb.services import get_active_asleb_period, get_attendance_count_for_slot
from apps.asleb.views import get_missing_attendance_dates, sync_honor_from_mobile_absensi
from apps.asleb.models import HonorAsleb
from apps.barang_tertinggal.notifications import publish_barang_tertinggal_news
from apps.core.views import bot_answer
from apps.core.models import PesanBantuan
from apps.core.realtime import broadcast_help_message, broadcast_help_status
from apps.core.views import get_active_help_conversation
from apps.inventaris.models import (
    ACTIVE_PEMINJAMAN_STATUSES,
    Barang,
    FotoInventarisBarang,
    InventarisBarang,
    Lokasi,
)
from apps.kalender.realtime import send_peminjaman_status_update
from apps.peminjaman.models import PeminjamanAlat
from apps.peminjaman.notifications import send_peminjaman_status_notification
from apps.peminjaman.services import update_peminjaman_status
from apps.pendaftaran_asleb.services import sync_expired_asleb_periods
from apps.pengguna.models import Pengguna
from apps.pengguna.models import PesanPribadi
from apps.pengguna.chat import conversation_messages, create_private_message, mark_conversation_read, touch_presence
from apps.pengguna.middleware import PenggunaLoginRequiredMiddleware

from .authentication import has_mobile_access
from .models import MobilePushDevice
from .jwt_service import (
    create_token_pair,
    decode_token,
    get_active_session,
    revoke_session,
)
from .permissions import IsAsistenLab, IsLaboran, IsMahasiswa, IsMobileUser
from .serializers import (
    AttendanceSerializer,
    CheckInSerializer,
    LaboranInventoryCreateSerializer,
    LaboranLostItemCreateSerializer,
    LoginSerializer,
    ProfileSerializer,
    RefreshSerializer,
    ScheduleSerializer,
    WebAttendanceHistorySerializer,
    absolute_file_url,
    validate_inventory_photo,
)
from .services import (
    WEEKDAY_KEYS,
    get_active_asleb,
    get_asleb_course_labels,
    get_checkin_window,
    get_available_modules,
    get_owned_schedules,
    validate_schedule_time,
)


def api_error(message, code, http_status=status.HTTP_400_BAD_REQUEST, **extra):
    return Response({'detail': message, 'code': code, **extra}, status=http_status)


class PeerChatStatusView(APIView):
    permission_classes = [IsMobileUser]

    def get(self, request):
        touch_presence(request.user)
        unread = PesanPribadi.objects.filter(penerima=request.user, dibaca_pada__isnull=True)
        latest = unread.select_related('pengirim').order_by('-pk').first()
        return Response({
            'unread_count': unread.values('pengirim_id').distinct().count(),
            'latest_message_id': latest.pk if latest else None,
            'latest_sender': latest.pengirim.nama_pengguna if latest else None,
        })


class PeerChatUsersView(APIView):
    permission_classes = [IsMobileUser]

    def get(self, request):
        touch_presence(request.user)
        cutoff = timezone.now() - timedelta(seconds=75)
        unread = dict(PesanPribadi.objects.filter(
            penerima=request.user, dibaca_pada__isnull=True,
        ).values('pengirim_id').annotate(total=Count('pk')).values_list('pengirim_id', 'total'))
        users = Pengguna.objects.filter(
            is_verified=True, role__in=('mahasiswa', 'asisten_lab', 'laboran'),
        ).exclude(pk=request.user.pk).order_by('nama_pengguna')
        users = sorted(users, key=lambda user: (unread.get(user.pk, 0) == 0, user.nama_pengguna.casefold()))
        return Response({'results': [
            {
                'id': user.pk,
                'name': user.nama_pengguna,
                'role': user.get_role_display(),
                'photo_url': absolute_file_url(request, user.foto),
                'online': bool(user.terakhir_aktif_pada and user.terakhir_aktif_pada >= cutoff),
                'unread_count': unread.get(user.pk, 0),
            }
            for user in users
        ]})


class PeerChatThreadView(APIView):
    permission_classes = [IsMobileUser]

    def get_target(self, request, pk):
        return Pengguna.objects.filter(
            pk=pk, is_verified=True, role__in=('mahasiswa', 'asisten_lab', 'laboran'),
        ).exclude(pk=request.user.pk).first()

    def get(self, request, pk):
        target = self.get_target(request, pk)
        if not target:
            return api_error('Pengguna tidak ditemukan.', 'user_not_found', status.HTTP_404_NOT_FOUND)
        touch_presence(request.user)
        mark_conversation_read(request.user, target)
        before_id = request.query_params.get('before')
        if before_id and not before_id.isdigit():
            return api_error('Penanda pesan tidak valid.', 'invalid_cursor')
        recent = list(conversation_messages(request.user, target, int(before_id) if before_id else None))
        items = list(reversed(recent[:100]))
        return Response({'messages': [
            {'id': item.pk, 'text': item.isi, 'mine': item.pengirim_id == request.user.pk,
             'created_at': item.dibuat_pada.isoformat()}
            for item in items
        ], 'has_more': len(recent) > 100})

    def post(self, request, pk):
        target = self.get_target(request, pk)
        if not target:
            return api_error('Pengguna tidak ditemukan.', 'user_not_found', status.HTTP_404_NOT_FOUND)
        message, error, status_code = create_private_message(request.user, target, request.data.get('message'))
        if error:
            return api_error(error, 'chat_message_rejected', status_code)
        return Response({'id': message.pk, 'ok': True}, status=status.HTTP_201_CREATED)


class StudentQrView(APIView):
    permission_classes = [IsMobileUser]

    def get(self, request):
        if request.user.role not in {'mahasiswa', 'asisten_lab'}:
            return api_error('Akses ditolak.', 'forbidden', status.HTTP_403_FORBIDDEN)
        if not _active_participants(request.user).exists():
            return api_error('Belum ada kelas praktikum aktif.', 'no_class', status.HTTP_404_NOT_FOUND)
        response = Response({'token': issue_student_token(request.user), 'expires_in': QR_MAX_AGE_SECONDS, 'refresh_after': 30})
        response['Cache-Control'] = 'no-store'
        return response


class AslabQrModulesView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request):
        courses = get_praktikum_matkul_queryset(request.user)
        modules = ModulPraktikum.objects.filter(matkul__in=courses).select_related('matkul').order_by('matkul__nama', 'nomor')
        return Response({'results': [
            {'matkul_id': module.matkul_id, 'modul_id': module.pk, 'label': f'{module.matkul} / Modul {module.nomor} - {module.judul}'}
            for module in modules
        ]})


class AslabQrScanView(APIView):
    permission_classes = [IsAsistenLab]

    def post(self, request, matkul_pk, modul_pk, action):
        if action not in {'preview', 'confirm'}:
            return api_error('Aksi tidak valid.', 'invalid_action')
        token = request.data.get('token', '')
        with transaction.atomic():
            resolved, error = resolve_scan(request.user, matkul_pk, modul_pk, token, lock=action == 'confirm')
            if error:
                return Response(json.loads(error.content), status=error.status_code)
            asisten, mahasiswa, peserta, modul, matkul = resolved
            result = {'nama': mahasiswa.nama_pengguna, 'nim': mahasiswa.nim_nik, 'matkul': str(matkul), 'modul': f'Modul {modul.nomor} - {modul.judul}'}
            if action == 'preview':
                result['foto'] = absolute_file_url(request, mahasiswa.foto)
                response = Response(result)
                response['Cache-Control'] = 'no-store'
                return response
            if not peserta.pengguna_id:
                peserta.pengguna = mahasiswa
                peserta.save(update_fields=['pengguna', 'diperbarui_pada'])
            hasil = HasilPraktikumMahasiswa(
                peserta=peserta, modul=modul, tanggal_praktikum=timezone.localdate(),
                status_absensi='hadir', sumber_absensi='qr', dicatat_oleh=asisten,
            )
            hasil.full_clean()
            hasil.save()
            transaction.on_commit(lambda: send_data_refresh(
                ('asisten_lab', 'laboran', 'mahasiswa'), 'practicum.attendance.updated',
                [reverse('asleb:praktikum_nilai', args=[matkul.pk, modul.pk]), '/'],
                related_object_id=matkul.pk, title='Absensi mahasiswa diperbarui',
            ))
        return Response({'ok': True, **result})


class AppVersionView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            'latest_version': settings.MOBILE_APK_VERSION,
            'minimum_build': settings.MOBILE_APK_MIN_BUILD,
            'update_required': True,
            'download_url': request.build_absolute_uri(reverse('dashboard:android_app_download')),
            'message': 'Versi terbaru LabHub tersedia. Perbarui aplikasi untuk melanjutkan.',
        })


class MobileMediaView(APIView):
    permission_classes = [IsMobileUser]

    def get(self, request, path):
        media_name = str(PurePosixPath(path)).lstrip('/')
        if not media_name or media_name.startswith('../'):
            raise Http404

        media_path = f'/media/{media_name}'
        access_policy = PenggunaLoginRequiredMiddleware(lambda _: None)
        if not access_policy.can_access_media(
            request.user,
            media_path,
            media_url='/media/',
        ):
            return api_error(
                'Anda tidak memiliki akses ke berkas ini.',
                'media_forbidden',
                status.HTTP_403_FORBIDDEN,
            )

        try:
            file_path = safe_join(settings.MEDIA_ROOT, media_name)
            file_handle = open(file_path, 'rb')
        except (SuspiciousFileOperation, FileNotFoundError, IsADirectoryError):
            raise Http404 from None

        content_type, _ = mimetypes.guess_type(file_path)
        response = FileResponse(
            file_handle,
            content_type=content_type or 'application/octet-stream',
        )
        response['Cache-Control'] = 'private, no-store, no-cache, must-revalidate'
        response['X-Content-Type-Options'] = 'nosniff'
        return response


def mobile_login_attempt_key(request, identifier):
    address = request.META.get('REMOTE_ADDR', '')
    digest = hashlib.sha256(f'{address}:{identifier.lower()}'.encode()).hexdigest()
    return f'mobile-login-attempt:{digest}'


def attendance_context(asleb, schedules, date_value=None):
    date_value = date_value or timezone.localdate()
    attendance = AbsensiMasukAsleb.objects.filter(
        asleb=asleb,
        jadwal__in=schedules,
        tanggal_absensi=date_value,
    )
    attendance_by_schedule = {item.jadwal_id: item for item in attendance}
    web_attendance_schedule_ids = set(
        AbsensiAsleb.objects.filter(
            asleb=asleb,
            jadwal__in=schedules,
            tanggal_praktikum=date_value,
        ).values_list('jadwal_id', flat=True)
    )
    status_by_schedule = {
        schedule_id: AbsensiMasukAsleb.STATUS_SUDAH_ABSEN
        for schedule_id in web_attendance_schedule_ids
        if schedule_id not in attendance_by_schedule
    }
    local_now = timezone.localtime()
    today_key = WEEKDAY_KEYS[date_value.weekday()]
    for schedule in schedules:
        if schedule.pk in attendance_by_schedule:
            continue
        if schedule.hari == today_key:
            _, _, closes_at = get_checkin_window(schedule, date_value)
            if local_now >= closes_at:
                status_by_schedule[schedule.pk] = 'tidak_hadir'
    return {
        'attendance_by_schedule': attendance_by_schedule,
        'status_by_schedule': status_by_schedule,
    }


def get_mobile_manual_attendance_permission(asleb, schedule=None, *, for_update=False):
    queryset = IzinAbsensiManualAsleb.objects.filter(
        asleb=asleb,
        digunakan_pada__isnull=True,
        dibatalkan_pada__isnull=True,
        berlaku_sampai__gt=timezone.now(),
    )
    if schedule is not None:
        queryset = queryset.filter(jadwal=schedule)
    if for_update:
        queryset = queryset.select_for_update()
    return queryset.order_by('-dibuat_pada').first()


class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        identifier = serializer.validated_data['identifier'].strip()
        attempt_key = mobile_login_attempt_key(request, identifier)
        attempts = int(cache.get(attempt_key, 0))
        if attempts >= settings.LOGIN_MAX_ATTEMPTS:
            return api_error(
                'Terlalu banyak percobaan login. Silakan coba kembali beberapa saat lagi.',
                'login_locked',
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
        pengguna = Pengguna.objects.filter(
            Q(nim_nik=identifier) | Q(email__iexact=identifier)
        ).first()
        if not pengguna or not check_password(serializer.validated_data['password'], pengguna.password):
            cache.set(attempt_key, attempts + 1, settings.LOGIN_LOCKOUT_SECONDS)
            return api_error('Identitas atau password salah.', 'invalid_credentials', status.HTTP_401_UNAUTHORIZED)
        if not pengguna.is_verified:
            return api_error('Akun belum diverifikasi.', 'account_unverified', status.HTTP_403_FORBIDDEN)
        if pengguna.role == 'laboran' and pengguna.must_change_password:
            return api_error(
                'Ubah password sementara di web LabHub sebelum masuk ke aplikasi.',
                'password_change_required', status.HTTP_403_FORBIDDEN,
            )
        sync_expired_asleb_periods()
        pengguna.refresh_from_db(fields=['role'])
        if not has_mobile_access(pengguna):
            return api_error(
                'Aplikasi hanya dapat diakses oleh Laboran, Asisten Lab aktif, atau Mahasiswa.',
                'role_not_allowed',
                status.HTTP_403_FORBIDDEN,
            )
        cache.delete(attempt_key)
        return Response({
            'tokens': create_token_pair(pengguna),
            'user': ProfileSerializer(pengguna, context={'request': request}).data,
        })


class RefreshTokenView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @transaction.atomic
    def post(self, request):
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = decode_token(serializer.validated_data['refresh'], 'refresh')
        session = get_active_session(
            payload,
            for_update=True,
            require_refresh_jti=True,
        )
        pengguna = Pengguna.objects.filter(
            pk=payload['sub'], is_verified=True, session_version=payload.get('session_version', 0),
        ).first()
        if not pengguna or not has_mobile_access(pengguna):
            revoke_session(session)
            return api_error('Akses aplikasi mobile sudah tidak aktif.', 'role_not_allowed', status.HTTP_403_FORBIDDEN)
        revoke_session(session)
        return Response({'tokens': create_token_pair(pengguna)})


class LogoutView(APIView):
    permission_classes = [IsMobileUser]

    def post(self, request):
        session = get_active_session(request.auth)
        MobilePushDevice.objects.filter(session=session).delete()
        revoke_session(session)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PushDeviceView(APIView):
    permission_classes = [IsMobileUser]

    def post(self, request):
        token = request.data.get('token')
        sound = request.data.get('sound', 'default')
        if not isinstance(token, str) or not 20 <= len(token) <= 512 or any(char.isspace() for char in token):
            return api_error('Token perangkat tidak valid.', 'invalid_push_token')
        if sound not in {'default', 'chime', 'soft', 'silent'}:
            return api_error('Pilihan suara tidak valid.', 'invalid_push_sound')
        session = get_active_session(request.auth)
        with transaction.atomic():
            MobilePushDevice.objects.filter(token=token).exclude(session=session).delete()
            MobilePushDevice.objects.update_or_create(
                session=session, defaults={'token': token, 'sound': sound},
            )
        return Response({'ok': True})

    def delete(self, request):
        session = get_active_session(request.auth)
        MobilePushDevice.objects.filter(session=session).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProfileView(APIView):
    permission_classes = [IsMobileUser]

    def get(self, request):
        if request.user.role in {'laboran', 'mahasiswa'}:
            return Response({
                'user': ProfileSerializer(request.user, context={'request': request}).data,
                'asleb': None,
            })
        asleb = get_active_asleb(request.user)
        return Response({
            'user': ProfileSerializer(request.user, context={'request': request}).data,
            'asleb': {
                'id': asleb.pk,
                'status': asleb.status,
                'level': asleb.level_efektif,
                'mata_kuliah': get_asleb_course_labels(asleb),
                'periode': asleb.periode_aktif.nama if asleb.periode_aktif else None,
            },
        })


class LaboranLostItemCreateView(APIView):
    permission_classes = [IsLaboran]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        serializer = LaboranLostItemCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        barang = serializer.save(status='tertinggal')
        transaction.on_commit(lambda: publish_barang_tertinggal_news(barang))
        return Response({
            'id': barang.pk,
            'kode': barang.kode_barang_tertinggal,
            'nama_barang': barang.nama_barang,
        }, status=status.HTTP_201_CREATED)


class DashboardView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request):
        asleb = get_active_asleb(request.user)
        today = timezone.localdate()
        schedules = list(get_owned_schedules(asleb))
        today_key = WEEKDAY_KEYS[today.weekday()]
        today_schedules = [item for item in schedules if item.hari == today_key]
        context = attendance_context(asleb, today_schedules, today)
        context['request'] = request
        from apps.asleb.paid_honor import paid_honor_rows
        honor_queryset = paid_honor_rows(asleb.nim)
        current_payments = [h for h in honor_queryset if h.bulan.year == today.year and h.bulan.month == today.month]
        honor_bulan_ini = current_payments[0] if current_payments else None
        current_paid_total = sum(h.jumlah for h in current_payments)
        total_pending = 0
        from apps.asleb.paid_honor import honor_estimate
        estimate = honor_estimate(asleb.nim, today.replace(day=1))
        return Response({
            'profile': ProfileSerializer(request.user, context={'request': request}).data,
            'mata_kuliah': get_asleb_course_labels(asleb),
            'tanggal': today,
            'jadwal_hari_ini': ScheduleSerializer(today_schedules, many=True, context=context).data,
            'honor': {
                'bulan_ini': {
                    'bulan': honor_bulan_ini.bulan if honor_bulan_ini else None,
                    'jumlah': estimate['due'],
                    'tambahan_bulan_sebelumnya': estimate['carried'],
                    'honor_bulan_berjalan': estimate['current'],
                    'sudah_diterima': current_paid_total,
                    'status': 'diproses' if estimate['due'] else ('dibayar' if current_payments else 'belum_ada'),
                    'label': 'Honor yang akan ditransfer',
                    'total_pertemuan': honor_bulan_ini.total_pertemuan if honor_bulan_ini else 0,
                    'biaya_admin': 0,
                    'total_sebelum_potongan': current_paid_total,
                },
                'total_pending': total_pending,
                'riwayat': [
                    {
                        'bulan': honor.bulan,
                        'jumlah': honor.jumlah,
                        'status': honor.status,
                        'total_pertemuan': honor.total_pertemuan,
                    }
                    for honor in honor_queryset[:6]
                ],
            },
            'status_absensi_hari_ini': (
                'tidak_ada_jadwal'
                if not today_schedules
                else 'sudah_absen'
                if all(item.pk in context['attendance_by_schedule'] for item in today_schedules)
                else 'belum_absen'
            ),
        })


class ChatbotView(APIView):
    permission_classes = [IsMobileUser]

    def post(self, request):
        message = str(request.data.get('message') or '').strip()[:1000]
        if not message:
            return api_error('Tulis pertanyaan terlebih dahulu.', 'empty_message')
        return Response({'answer': bot_answer(message, request.user)})


class ScheduleListView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request):
        asleb = get_active_asleb(request.user)
        schedules = list(get_owned_schedules(asleb))
        context = attendance_context(asleb, schedules)
        context['request'] = request
        return Response({'results': ScheduleSerializer(schedules, many=True, context=context).data})


class ScheduleDetailView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request, pk):
        asleb = get_active_asleb(request.user)
        schedule = get_owned_schedules(asleb).filter(pk=pk).first()
        if not schedule:
            return api_error('Jadwal tidak ditemukan atau bukan milik Anda.', 'schedule_not_owned', status.HTTP_404_NOT_FOUND)
        context = attendance_context(asleb, [schedule])
        context['request'] = request
        manual_permission = get_mobile_manual_attendance_permission(asleb, schedule)
        valid, reason, _ = validate_schedule_time(schedule)
        if manual_permission:
            valid = True
            reason = ''
        attendance_date = manual_permission.tanggal_praktikum if manual_permission else timezone.localdate()
        used_slots = get_attendance_count_for_slot(asleb, schedule, attendance_date)
        limit = 1 if manual_permission else 2
        already_checked_in = used_slots >= limit
        available_modules = list(get_available_modules(asleb, schedule))
        return Response({
            'schedule': ScheduleSerializer(schedule, context=context).data,
            'available_modules': [
                {'id': module.pk, 'nomor': module.nomor, 'judul': module.judul}
                for module in available_modules
            ],
            'modul_diabsen': used_slots,
            'maks_modul_per_jadwal': limit,
            'can_check_in': (
                valid
                and not request.user.wajib_ganti_foto
                and bool(request.user.foto)
                and not already_checked_in
                and bool(available_modules)
                and (PengaturanAbsensiAsleb.get_solo().dibuka or manual_permission is not None)
            ),
            'check_in_message': (
                'Ganti foto profil dengan foto wajah asli melalui web LabHub sebelum absen.'
                if request.user.wajib_ganti_foto or not request.user.foto
                else 'Batas modul untuk jadwal ini sudah tercapai.'
                if already_checked_in
                else 'Tidak ada modul yang belum diabsen untuk mata kuliah ini.'
                if not available_modules
                else 'Absensi susulan resmi dari Laboran tersedia.'
                if manual_permission
                else reason or f'Absensi modul tersedia ({used_slots}/{limit} modul).'
            ),
        })


class CheckInView(APIView):
    permission_classes = [IsAsistenLab]
    parser_classes = [MultiPartParser, FormParser]

    @transaction.atomic
    def post(self, request):
        if request.user.wajib_ganti_foto or not request.user.foto:
            return api_error(
                'Ganti foto profil dengan foto wajah asli melalui web LabHub sebelum absen.',
                'profile_photo_required',
            )
        serializer = CheckInSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        asleb = get_active_asleb(request.user)
        asleb = Asleb.objects.select_for_update().get(pk=asleb.pk)
        schedule = get_owned_schedules(asleb).select_for_update().filter(
            pk=serializer.validated_data['jadwal_id']
        ).first()
        if not schedule:
            return api_error('Jadwal bukan milik Asisten Lab yang sedang login.', 'schedule_not_owned', status.HTTP_403_FORBIDDEN)

        period = get_active_asleb_period(asleb)
        module = (
            get_available_modules(asleb, schedule)
            .select_for_update()
            .filter(pk=serializer.validated_data['modul_praktikum_id'])
            .first()
        )
        if not module:
            requested_module = ModulPraktikum.objects.filter(
                pk=serializer.validated_data['modul_praktikum_id']
            ).first()
            if requested_module and AbsensiMasukAsleb.objects.filter(
                asleb=asleb, periode=period, modul_praktikum=requested_module
            ).exists():
                return api_error('Modul ini sudah pernah diabsen dan tidak dapat dipilih lagi.', 'module_already_used')
            return api_error('Modul tidak tersedia atau tidak sesuai dengan mata kuliah jadwal.', 'invalid_module')

        manual_permission = get_mobile_manual_attendance_permission(
            asleb, schedule, for_update=True,
        )
        if not PengaturanAbsensiAsleb.get_solo().dibuka and not manual_permission:
            return api_error('Absensi Asisten Lab sedang ditutup oleh pengelola.', 'attendance_closed')

        attendance_date = (
            manual_permission.tanggal_praktikum
            if manual_permission else timezone.localdate()
        )
        if manual_permission and attendance_date not in get_missing_attendance_dates(asleb, schedule):
            return api_error('Tanggal izin susulan sudah tidak tersedia untuk jadwal ini.', 'invalid_manual_attendance')
        # Simpan tanggal praktikum yang diizinkan sebagai tanggal efektif.
        # Waktu upload tetap tersedia di `waktu_masuk`/`dibuat_pada`, sehingga
        # rekap honor tidak bergeser ke bulan saat absensi susulan dikirim.
        if get_attendance_count_for_slot(asleb, schedule, attendance_date) >= (
            1 if manual_permission else 2
        ):
            return api_error('Batas modul untuk jadwal ini sudah tercapai.', 'attendance_limit_reached')

        valid_time, reason, attendance_status = validate_schedule_time(schedule)
        if manual_permission:
            valid_time = True
            reason = ''
            attendance_status = AbsensiMasukAsleb.STATUS_SUDAH_ABSEN
        if not valid_time:
            return api_error(reason, 'invalid_schedule_time')

        try:
            attendance = AbsensiMasukAsleb.objects.create(
                asleb=asleb,
                jadwal=schedule,
                periode=period,
                modul_praktikum=module,
                tanggal_absensi=attendance_date,
                waktu_masuk=timezone.now(),
                status=attendance_status,
                foto_absensi=serializer.validated_data['foto_absensi'],
                video_absensi=serializer.validated_data.get('video_absensi') or '',
            )
            sync_honor_from_mobile_absensi(attendance)
            if manual_permission:
                manual_permission.digunakan_pada = timezone.now()
                manual_permission.save(update_fields=['digunakan_pada'])
        except IntegrityError:
            return api_error('Anda sudah melakukan absensi masuk untuk jadwal ini.', 'duplicate_attendance')
        return Response(
            AttendanceSerializer(attendance, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class AttendanceHistoryView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request):
        asleb = get_active_asleb(request.user)
        mobile_history = AbsensiMasukAsleb.objects.filter(asleb=asleb).select_related(
            'jadwal', 'jadwal__ruangan', 'jadwal__ruangan_tambahan', 'modul_praktikum'
        )
        web_history = AbsensiAsleb.objects.filter(asleb=asleb).select_related(
            'jadwal', 'jadwal__ruangan', 'jadwal__ruangan_tambahan',
            'modul_praktikum', 'modul_praktikum__matkul',
        )
        results = [
            *AttendanceSerializer(mobile_history, many=True, context={'request': request}).data,
            *WebAttendanceHistorySerializer(web_history, many=True, context={'request': request}).data,
        ]
        results.sort(key=lambda item: str(item.get('waktu_masuk') or ''), reverse=True)
        return Response({
            'results': results,
        })


class LocationConfigView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request):
        return Response({
            'attendance_open': PengaturanAbsensiAsleb.get_solo().dibuka,
            'center_latitude': settings.ABSENSI_CENTER_LATITUDE,
            'center_longitude': settings.ABSENSI_CENTER_LONGITUDE,
            'radius_meters': settings.ABSENSI_RADIUS_METERS,
            'max_gps_accuracy_meters': settings.ABSENSI_MAX_GPS_ACCURACY_METERS,
            'early_checkin_minutes': 0,
            'attendance_window': 'schedule_day',
            'attendance_closes_at': '00:00',
            'max_photo_size_mb': settings.ABSENSI_MAX_PHOTO_SIZE_MB,
            'max_video_size_mb': settings.ABSENSI_MAX_VIDEO_SIZE_MB,
            'max_video_duration_seconds': settings.ABSENSI_MAX_VIDEO_DURATION_SECONDS,
        })


def admin_chat_payload(conversation):
    return {
        'id': conversation.pk,
        'status': conversation.status,
        'status_display': conversation.get_status_display(),
        'messages': [
            {
                'id': message.pk,
                'sender': message.pengirim,
                'sender_display': message.get_pengirim_display(),
                'text': message.isi,
                'created_at': timezone.localtime(message.dibuat_pada).isoformat(),
            }
            for message in conversation.pesan.order_by('dibuat_pada', 'pk')[:100]
        ],
    }


class AslebAdminChatView(APIView):
    permission_classes = [IsAsistenLab]

    def get(self, request):
        conversation = get_active_help_conversation(request.user)
        return Response(admin_chat_payload(conversation))

    @transaction.atomic
    def post(self, request):
        conversation = get_active_help_conversation(request.user)
        content = str(request.data.get('message') or '').strip()[:1000]
        action = str(request.data.get('action') or '').strip()
        if not content and action != 'start':
            return api_error('Tulis pesan untuk admin terlebih dahulu.', 'message_required')

        if conversation.status == 'bot':
            conversation.status = 'admin'
            conversation.save(update_fields=['status', 'diperbarui_pada'])
            broadcast_help_status(conversation)
            notice = PesanBantuan.objects.create(
                percakapan=conversation,
                pengirim='bot',
                isi='Percakapan diteruskan ke admin. Silakan tunggu balasan di halaman ini.',
            )
            broadcast_help_message(notice)

        if content:
            message = PesanBantuan.objects.create(
                percakapan=conversation,
                pengirim='pengguna',
                isi=content,
            )
            conversation.save(update_fields=['diperbarui_pada'])
            broadcast_help_message(message)

        return Response(admin_chat_payload(conversation))


def inventory_payload(request, inventory):
    gallery = [absolute_file_url(request, item.foto) for item in inventory.galeri_foto.all()]
    cover = absolute_file_url(request, inventory.foto)
    photos = ([cover] if cover else []) + gallery
    borrowed = getattr(inventory, 'jumlah_dipinjam_aktif', 0) or 0
    locations = list(
        inventory.detail_barang.exclude(lokasi=None)
        .values('lokasi_id', 'lokasi__kode_lokasi', 'lokasi__nama_lokasi',
                'lokasi__petunjuk_penyimpanan', 'lokasi__foto')
        .distinct()
    )
    return {
        'id': inventory.pk,
        'kode': inventory.kode_inventaris,
        'nama': inventory.nama,
        'kategori': inventory.kategori,
        'kategori_label': inventory.get_kategori_display(),
        'jumlah': inventory.jumlah,
        'dipinjam': borrowed,
        'tersedia': max(inventory.jumlah - borrowed, 0),
        'keterangan': inventory.keterangan,
        'lokasi': [
            {
                'id': item['lokasi_id'],
                'kode': item['lokasi__kode_lokasi'],
                'nama': item['lokasi__nama_lokasi'],
                'petunjuk': item['lokasi__petunjuk_penyimpanan'],
                'foto_url': request.build_absolute_uri(
                    reverse('mobile_api:media', kwargs={'path': item['lokasi__foto']})
                ) if item['lokasi__foto'] else None,
            }
            for item in locations
        ],
        'foto_url': cover or (gallery[0] if gallery else None),
        'foto_urls': list(dict.fromkeys(item for item in photos if item)),
    }


class LaboranDashboardView(APIView):
    permission_classes = [IsLaboran]

    def get(self, request):
        total_barang = InventarisBarang.objects.count()
        total_unit = InventarisBarang.objects.aggregate(total=Sum('jumlah'))['total'] or 0
        borrowed = PeminjamanAlat.objects.filter(status__in=ACTIVE_PEMINJAMAN_STATUSES).count()
        pending = PeminjamanAlat.objects.filter(status='diajukan').count()
        recent = PeminjamanAlat.objects.select_related('barang').order_by('-dibuat_pada')[:5]
        return Response({
            'profile': ProfileSerializer(request.user, context={'request': request}).data,
            'summary': {
                'total_barang': total_barang,
                'total_unit': total_unit,
                'menunggu_persetujuan': pending,
                'sedang_dipinjam': borrowed,
                'lokasi': Lokasi.objects.count(),
            },
            'peminjaman_terbaru': [loan_payload(item) for item in recent],
        })


class LaboranLocationListView(APIView):
    permission_classes = [IsLaboran]

    def get(self, request):
        return Response({'results': [
            {'id': item.pk, 'kode': item.kode_lokasi, 'nama': item.nama_lokasi,
             'petunjuk': item.petunjuk_penyimpanan,
             'foto_url': absolute_file_url(request, item.foto)}
            for item in Lokasi.objects.order_by('nama_lokasi')
        ]})


class LaboranInventoryListCreateView(APIView):
    permission_classes = [IsLaboran]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        query = str(request.query_params.get('q') or '').strip()
        kategori = str(request.query_params.get('kategori') or '').strip()
        queryset = InventarisBarang.objects.annotate(
            jumlah_dipinjam_aktif=Count(
                'detail_barang__peminjaman',
                filter=Q(detail_barang__peminjaman__status__in=ACTIVE_PEMINJAMAN_STATUSES),
            )
        ).prefetch_related('galeri_foto', 'detail_barang__lokasi')
        if query:
            queryset = queryset.filter(Q(nama__icontains=query) | Q(kode_inventaris__icontains=query))
        if kategori in dict(InventarisBarang.KATEGORI_CHOICES):
            queryset = queryset.filter(kategori=kategori)
        return Response({'results': [inventory_payload(request, item) for item in queryset]})

    @transaction.atomic
    def post(self, request):
        if not request.FILES.get('foto'):
            return api_error('Pilih minimal satu foto barang.', 'inventory_photo_required')
        serializer = LaboranInventoryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        gallery_files = request.FILES.getlist('foto_galeri')
        if len(gallery_files) > 8:
            return api_error('Foto tambahan maksimal 8 file.', 'too_many_photos')
        try:
            gallery_files = [validate_inventory_photo(item) for item in gallery_files]
        except ValidationError as exc:
            return Response({'foto_galeri': exc.detail}, status=status.HTTP_400_BAD_REQUEST)

        values = serializer.validated_data
        try:
            inventory = InventarisBarang.objects.create(
                nama=values['nama'],
                kategori=values.get('kategori', 'lainnya'),
                jumlah=values['jumlah'],
                foto=values.get('foto'),
                keterangan=values.get('keterangan', ''),
            )
            for _ in range(inventory.jumlah):
                Barang.objects.create(
                    inventaris=inventory,
                    nama=inventory.nama,
                    jumlah=inventory.jumlah,
                    lokasi=values['lokasi'],
                    kondisi='baik',
                )
            for order, photo in enumerate(gallery_files, start=1):
                FotoInventarisBarang.objects.create(inventaris=inventory, foto=photo, urutan=order)
        except (OSError, SuspiciousFileOperation):
            transaction.set_rollback(True)
            return api_error(
                'Foto inventaris gagal disimpan. Periksa folder media server dan coba upload ulang.',
                'inventory_photo_save_failed',
                http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        inventory.jumlah_dipinjam_aktif = 0
        return Response(inventory_payload(request, inventory), status=status.HTTP_201_CREATED)


class LaboranInventoryDetailView(APIView):
    permission_classes = [IsLaboran]

    def get_object(self, pk):
        return (
            InventarisBarang.objects.annotate(
                jumlah_dipinjam_aktif=Count(
                    'detail_barang__peminjaman',
                    filter=Q(
                        detail_barang__peminjaman__status__in=ACTIVE_PEMINJAMAN_STATUSES
                    ),
                )
            )
            .prefetch_related('galeri_foto', 'detail_barang__lokasi')
            .filter(pk=pk)
            .first()
        )

    def get(self, request, pk):
        inventory = self.get_object(pk)
        if inventory is None:
            return api_error(
                'Barang inventaris tidak ditemukan.',
                'inventory_not_found',
                http_status=status.HTTP_404_NOT_FOUND,
            )
        return Response(inventory_payload(request, inventory))

    @transaction.atomic
    def patch(self, request, pk):
        inventory = (
            InventarisBarang.objects.select_for_update()
            .filter(pk=pk)
            .first()
        )
        if inventory is None:
            return api_error(
                'Barang inventaris tidak ditemukan.',
                'inventory_not_found',
                http_status=status.HTTP_404_NOT_FOUND,
            )

        serializer = LaboranInventoryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        requested_quantity = values['jumlah']
        units = list(
            Barang.objects.select_for_update()
            .filter(inventaris=inventory)
            .order_by('-pk')
        )
        difference = requested_quantity - len(units)

        if difference < 0:
            removable = list(
                Barang.objects.filter(
                    pk__in=[unit.pk for unit in units],
                    peminjaman__isnull=True,
                )
                .order_by('-pk')[: abs(difference)]
            )
            if len(removable) != abs(difference):
                return api_error(
                    'Stok tidak dapat dikurangi karena sebagian unit memiliki '
                    'riwayat peminjaman. Tambahkan stok atau pilih jumlah yang lebih besar.',
                    'inventory_units_have_loan_history',
                    http_status=status.HTTP_409_CONFLICT,
                )
            Barang.objects.filter(pk__in=[unit.pk for unit in removable]).delete()
        elif difference > 0:
            for _ in range(difference):
                Barang.objects.create(
                    inventaris=inventory,
                    nama=values['nama'],
                    jumlah=requested_quantity,
                    lokasi=values['lokasi'],
                    kondisi='baik',
                )

        inventory.nama = values['nama']
        inventory.kategori = values.get('kategori', inventory.kategori)
        inventory.jumlah = requested_quantity
        inventory.keterangan = values.get('keterangan', '')
        inventory.save(
            update_fields=['nama', 'kategori', 'jumlah', 'keterangan', 'diperbarui_pada']
        )
        inventory.detail_barang.update(
            nama=inventory.nama,
            jumlah=requested_quantity,
            lokasi=values['lokasi'],
        )
        inventory = self.get_object(pk)
        return Response(inventory_payload(request, inventory))

    @transaction.atomic
    def delete(self, request, pk):
        inventory = InventarisBarang.objects.select_for_update().filter(pk=pk).first()
        if inventory is None:
            return api_error(
                'Barang inventaris tidak ditemukan.',
                'inventory_not_found',
                http_status=status.HTTP_404_NOT_FOUND,
            )

        loan_count = PeminjamanAlat.objects.filter(barang__inventaris=inventory).count()
        if loan_count:
            return api_error(
                'Barang tidak dapat dihapus karena memiliki riwayat peminjaman. '
                'Data transaksi lama tetap harus disimpan.',
                'inventory_has_loan_history',
                http_status=status.HTTP_409_CONFLICT,
                loan_count=loan_count,
            )

        inventory.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def loan_payload(loan):
    return {
        'id': loan.pk,
        'kode': loan.kode_pinjam,
        'barang': loan.barang.nama,
        'kode_barang': loan.barang.kode_barang,
        'peminjam': loan.nama_peminjam,
        'nim': loan.nim,
        'tanggal_pinjam': loan.tanggal_pinjam,
        'tanggal_kembali': loan.tanggal_kembali,
        'status': loan.status,
        'status_display': loan.get_status_display(),
        'potongan_skor': loan.potongan_skor,
        'catatan': loan.catatan,
    }


class LaboranLoanListView(APIView):
    permission_classes = [IsLaboran]

    def get(self, request):
        requested_status = str(request.query_params.get('status') or '').strip()
        queryset = PeminjamanAlat.objects.select_related('barang').order_by('-dibuat_pada')
        if requested_status:
            queryset = queryset.filter(status=requested_status)
        return Response({'results': [loan_payload(item) for item in queryset[:200]]})


class MahasiswaLoanListView(APIView):
    permission_classes = [IsMahasiswa]

    def get(self, request):
        queryset = PeminjamanAlat.objects.select_related('barang').filter(
            nim=request.user.nim_nik,
        ).order_by('-dibuat_pada')
        return Response({'results': [loan_payload(item) for item in queryset[:100]]})


class LaboranLoanStatusView(APIView):
    permission_classes = [IsLaboran]
    allowed_transitions = {
        'diajukan': {'dipinjam'},
        'dipinjam': {'dikembalikan', 'hilang', 'rusak'},
        'hilang': {'digantikan'},
        'rusak': {'digantikan'},
    }

    @transaction.atomic
    def post(self, request, pk):
        loan = PeminjamanAlat.objects.select_for_update().select_related('barang').filter(pk=pk).first()
        if not loan:
            return api_error('Peminjaman tidak ditemukan.', 'loan_not_found', status.HTTP_404_NOT_FOUND)
        next_status = str(request.data.get('status') or '').strip()
        if next_status not in self.allowed_transitions.get(loan.status, set()):
            return api_error('Perubahan status peminjaman tidak diizinkan.', 'invalid_status_transition')
        points = None
        if next_status in {'hilang', 'rusak'}:
            try:
                points = int(request.data.get('potongan_skor', ''))
            except (TypeError, ValueError):
                points = 0
            if not 1 <= points <= 100:
                return api_error('Isi potongan skor 1 sampai 100 poin.', 'invalid_credit_penalty')
        update_peminjaman_status(loan, next_status, potongan_skor=points, laboran=request.user)
        send_peminjaman_status_notification(loan)
        transaction.on_commit(
            lambda loan_id=loan.pk: send_peminjaman_status_update(
                PeminjamanAlat.objects.select_related('barang').get(pk=loan_id)
            )
        )
        return Response(loan_payload(loan))
