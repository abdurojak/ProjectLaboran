from pathlib import PurePosixPath
from urllib.parse import quote

from django.conf import settings
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import resolve, reverse

from .models import Pengguna


class PenggunaLoginRequiredMiddleware:
    UNSAFE_INLINE_MEDIA_EXTENSIONS = {
        '.css', '.htm', '.html', '.js', '.mjs', '.svg', '.xhtml', '.xml',
    }
    ADMIN_ALLOWED_NAMESPACES = {'core', 'dashboard', 'kalender', 'pengguna', 'ruangan'}
    MAHASISWA_ALLOWED_NAMESPACES = {'core', 'dashboard', 'peminjaman', 'jadwal', 'pengguna', 'ruangan'}
    ASLEB_HISTORY_URLS = {
        'praktikum_absensi_arsip',
        'honor_list', 'praktikum_mahasiswa_list', 'praktikum_nilai_arsip_list',
        'praktikum_nilai_arsip_detail', 'praktikum_nilai_arsip_download',
    }
    MAHASISWA_ALLOWED_ASLEB_URLS = {
        'qr_mahasiswa',
        'qr_mahasiswa_image',
        'laporan_tugas_list',
        'laporan_kelas_detail',
        'laporan_tugas_detail',
        'laporan_tugas_attachment',
        'laporan_tugas_progress',
        'laporan_submit',
        'laporan_cancel',
        'laporan_preview',
        'laporan_preview_file',
        'laporan_download',
        'laporan_delete',
        'modul_preview',
        'modul_viewer',
        'modul_preview_page',
        'modul_download',
    }
    MAHASISWA_ALLOWED_REPLACEMENT_URLS = {
        'replacement_offer_accept',
        'replacement_offer_decline',
        'replacement_candidate_data',
    }
    MAHASISWA_ALLOWED_KALENDER_URLS = {
        'kegiatan_list',
        'kegiatan_create',
        'kegiatan_detail',
        'kegiatan_update',
        'kegiatan_delete',
        'notifikasi_list',
        'notifikasi_summary',
    }
    MAHASISWA_ALLOWED_PENGGUNA_PATHS = {'/pengguna/logout/'}
    ASISTEN_LAB_BLOCKED_NAMESPACES = {'inventaris', 'barang_tertinggal', 'pendaftaran_asleb'}
    ASISTEN_LAB_ALLOWED_ASLEB_URLS = {
        'qr_mahasiswa',
        'qr_mahasiswa_image',
        'praktikum_qr_preview',
        'praktikum_qr_confirm',
        'absensi_list',
        'absensi_create',
        'absensi_history',
        'honor_list',
        'praktikum_mahasiswa_list',
        'praktikum_nilai',
        'praktikum_nilai_export',
        'praktikum_nilai_arsip_list',
        'praktikum_nilai_arsip_detail',
        'praktikum_nilai_arsip_download',
        'review_nilai_dosen',
        'submit_nilai_dosen',
        'praktikum_peserta_create',
        'praktikum_peserta_update',
        'praktikum_peserta_delete',
        'praktikum_peserta_bulk_delete',
        'praktikum_peserta_delete_all',
        'laporan_tugas_list',
        'laporan_kelas_detail',
        'laporan_tugas_create',
        'laporan_tugas_detail',
        'laporan_tugas_update',
        'laporan_tugas_delete',
        'laporan_tugas_attachment',
        'laporan_tugas_progress',
        'laporan_submit',
        'laporan_cancel',
        'laporan_review',
        'laporan_delete',
        'laporan_preview',
        'laporan_preview_file',
        'laporan_download',
        'laporan_delete',
        'modul_preview',
        'modul_viewer',
        'modul_preview_page',
        'modul_download',
    }
    ASISTEN_LAB_ALLOWED_KALENDER_URLS = {
        'kegiatan_list',
        'kegiatan_create',
        'kegiatan_detail',
        'kegiatan_update',
        'kegiatan_delete',
        'notifikasi_list',
        'notifikasi_summary',
    }

    EXEMPT_PREFIXES = (
        '/privacy-policy/',
        '/api/',
        '/admin/',
        '/health/',
        '/pendaftaran-asleb/daftar/',
        '/pendaftaran-asleb/berhasil/',
        '/pendaftaran-asleb/qr/',
        '/aplikasi-android/',
        '/static/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def disable_client_cache(response):
        response['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
        response['Pragma'] = 'no-cache'
        response['Expires'] = '0'
        return response

    @staticmethod
    def internal_path(path):
        prefix = settings.URL_PREFIX
        if prefix and (path == prefix or path.startswith(f'{prefix}/')):
            return path[len(prefix):] or '/'
        return path

    @staticmethod
    def public_path(path):
        prefix = settings.URL_PREFIX
        if not prefix or path == prefix or path.startswith(f'{prefix}/'):
            return path
        return f'{prefix}{path if path.startswith("/") else f"/{path}"}'

    def __call__(self, request):
        forgot_password_url = reverse('pengguna:forgot_password')
        health_url = reverse('health')
        login_url = reverse('pengguna:login')
        force_password_url = reverse('pengguna:force_password_change')
        logout_url = reverse('pengguna:logout')
        register_url = reverse('pengguna:register')
        reset_password_url = reverse('pengguna:reset_password')
        verify_reset_password_url = reverse('pengguna:verify_reset_password')
        verify_register_url = reverse('pengguna:verify_register')
        path = request.path_info
        public_path = self.public_path(path)
        internal_urls = {
            self.internal_path(url)
            for url in (
                forgot_password_url,
                health_url,
                login_url,
                reverse('pengguna:google_login'),
                reverse('pengguna:google_callback'),
                register_url,
                reset_password_url,
                verify_reset_password_url,
                verify_register_url,
            )
        }
        media_url = self.internal_path(settings.MEDIA_URL)

        is_exempt = (
            path in internal_urls
            or any(path.startswith(prefix) for prefix in self.EXEMPT_PREFIXES)
        )

        pengguna_id = request.session.get('pengguna_id')

        if pengguna_id:
            try:
                pengguna = Pengguna.objects.get(pk=pengguna_id)
            except Pengguna.DoesNotExist:
                request.session.pop('pengguna_id', None)
                if is_exempt:
                    return self.get_response(request)
                return redirect(f'{login_url}?next={public_path}')

            if not pengguna.is_verified or request.session.get('session_version', 0) != pengguna.session_version:
                request.session.flush()
                return self.disable_client_cache(redirect(login_url))

            from apps.pendaftaran_asleb.services import sync_expired_asleb_periods
            sync_expired_asleb_periods()
            pengguna.refresh_from_db(fields=['role'])

            request.current_pengguna = pengguna
            from apps.asleb.services import link_peserta_praktikum_to_pengguna
            from apps.barang_tertinggal.services import link_barang_tertinggal_to_pengguna
            link_peserta_praktikum_to_pengguna(pengguna)
            link_barang_tertinggal_to_pengguna(pengguna)

            force_password_path = self.internal_path(force_password_url)
            logout_path = self.internal_path(logout_url)
            password_change_required = bool(pengguna.role == 'laboran' and pengguna.must_change_password)
            if not password_change_required:
                request.session.pop('password_change_required', None)
            if password_change_required and path not in {force_password_path, logout_path}:
                return self.disable_client_cache(redirect(force_password_url))

            if path in {
                self.internal_path(login_url),
                self.internal_path(register_url),
            }:
                return self.disable_client_cache(redirect('dashboard:home'))

        if not pengguna_id and not is_exempt:
            return redirect(f'{login_url}?next={public_path}')

        if pengguna_id and path.startswith(media_url):
            if not self.can_access_media(pengguna, path, media_url):
                return HttpResponseForbidden('Anda tidak memiliki akses ke berkas ini.')
            return self.protect_media_response(self.get_response(request), path[len(media_url):])

        if pengguna_id and not is_exempt:
            resolved = resolve(path)
            namespace = resolved.namespace
            if pengguna.role == 'admin' and namespace not in self.ADMIN_ALLOWED_NAMESPACES and not (namespace == 'asleb' and resolved.url_name in {'honor_list', 'honor_batches'}) and not (namespace == 'pendaftaran_asleb' and resolved.url_name in {'certificate_templates', 'certificate_chair_update', 'certificate_head_update'}):
                return redirect('dashboard:home')

            if pengguna.role == 'mahasiswa' and not self.mahasiswa_can_access(namespace, path, resolved, pengguna):
                return redirect('dashboard:home')

            if (
                pengguna.role == 'asisten_lab'
                and namespace in self.ASISTEN_LAB_BLOCKED_NAMESPACES
                and resolved.url_name != 'rekening_update'
            ):
                return redirect('dashboard:home')

            if pengguna.role == 'asisten_lab' and namespace == 'asleb':
                if resolved.url_name not in self.ASISTEN_LAB_ALLOWED_ASLEB_URLS:
                    return redirect('dashboard:home')

            if pengguna.role == 'asisten_lab' and namespace == 'kalender':
                if resolved.url_name not in self.ASISTEN_LAB_ALLOWED_KALENDER_URLS:
                    return redirect('dashboard:home')

            if pengguna.role == 'asisten_lab' and namespace == 'pengguna':
                if not self.asisten_lab_can_access_pengguna(path, resolved, pengguna):
                    return redirect('dashboard:home')

        response = self.get_response(request)
        if path.startswith('/api/') or path in internal_urls - {self.internal_path(health_url)} or (
            pengguna_id and not is_exempt
        ):
            self.disable_client_cache(response)
        return response

    @classmethod
    def protect_media_response(cls, response, media_name):
        cls.disable_client_cache(response)
        response['X-Content-Type-Options'] = 'nosniff'
        filename = PurePosixPath(media_name)
        content_type = response.get('Content-Type', '').split(';', 1)[0].strip().lower()
        if (
            filename.suffix.lower() in cls.UNSAFE_INLINE_MEDIA_EXTENSIONS
            or content_type.startswith('text/')
            or content_type in {'application/javascript', 'application/xhtml+xml', 'application/xml', 'image/svg+xml'}
        ):
            response['Content-Disposition'] = "attachment; filename*=UTF-8''" + quote(filename.name)
            response['Content-Security-Policy'] = "sandbox; default-src 'none'"
        return response

    @classmethod
    def can_access_media(cls, pengguna, path, media_url=None):
        media_url = media_url or cls.internal_path(settings.MEDIA_URL)
        if not path.startswith(media_url):
            return False
        # Django already decoded the URL. Authorize exactly the name served by storage.
        media_name = path[len(media_url):]
        if (
            any(part in {'', '.', '..'} for part in media_name.split('/'))
            or any(char in media_name for char in ('\\', ':', '\x00'))
        ):
            return False

        if media_name.startswith('pengguna/cv/'):
            return pengguna.role in {'admin', 'laboran'} or Pengguna.objects.filter(
                pk=pengguna.pk,
                cv=media_name,
            ).exists()

        if media_name.startswith('pengguna/sertifikat/'):
            from .models import PengalamanPengguna

            return pengguna.role in {'admin', 'laboran'} or PengalamanPengguna.objects.filter(
                pengguna=pengguna,
                file_sertifikat=media_name,
            ).exists()

        if media_name.startswith('sertifikat_asleb/'):
            from apps.pendaftaran_asleb.models import SertifikatAsleb

            if media_name.startswith(('sertifikat_asleb/terbit/', 'sertifikat_asleb/pratinjau/')):
                return SertifikatAsleb.objects.filter(
                    Q(berkas=media_name) | Q(pratinjau=media_name)
                ).exists()
            return pengguna.role == 'laboran'

        if media_name.startswith('pendaftaran_asleb/'):
            from apps.pendaftaran_asleb.models import PendaftaranAsleb

            if pengguna.role == 'laboran':
                return True
            return PendaftaranAsleb.objects.filter(
                nim=pengguna.nim_nik,
            ).filter(
                Q(cv=media_name)
                | Q(transkrip=media_name)
                | Q(tanda_tangan=media_name)
            ).exists()

        if media_name.startswith('honor_asleb/'):
            from apps.asleb.models import HonorAsleb, ItemBatchHonor

            return pengguna.role == 'laboran' or HonorAsleb.objects.filter(
                asleb__nim=pengguna.nim_nik,
                bukti_transfer=media_name,
            ).exists() or ItemBatchHonor.objects.filter(
                honor__asleb__nim=pengguna.nim_nik, bukti_transfer=media_name,
                dibayar_pada__isnull=False,
            ).exists()

        if media_name.startswith('surat_honor_asleb/'):
            return pengguna.role == 'laboran'

        if media_name.startswith('barang_tertinggal/pengambil/'):
            return pengguna.role == 'laboran'

        if media_name.startswith('modul_praktikum/'):
            from apps.asleb.models import Asleb, ModulPraktikum, PesertaPraktikum
            from apps.asleb.services import get_active_asleb_matkul_ids

            modul = ModulPraktikum.objects.filter(file=media_name).only('matkul_id').first()
            if not modul:
                return False
            if pengguna.role == 'laboran':
                return True
            if pengguna.role == 'asisten_lab':
                return any(
                    modul.matkul_id in get_active_asleb_matkul_ids(asleb)
                    for asleb in Asleb.objects.filter(nim=pengguna.nim_nik, status='aktif')
                )
            if pengguna.role == 'mahasiswa':
                return PesertaPraktikum.objects.filter(
                    matkul_id=modul.matkul_id,
                    aktif=True,
                ).filter(
                    Q(pengguna=pengguna) | Q(nim=pengguna.nim_nik)
                ).exists()
            return False

        if media_name.startswith(('absensi_asleb/', 'laporan_praktikum/')):
            from apps.asleb.models import AbsensiAsleb, AbsensiMasukAsleb, PengumpulanLaporanPraktikum

            if media_name.startswith('absensi_asleb/'):
                if pengguna.role == 'laboran':
                    return True
                legacy_absensi = AbsensiAsleb.objects.filter(
                    asleb__nim=pengguna.nim_nik,
                ).filter(
                    Q(file_modul=media_name)
                    | Q(bukti_foto=media_name)
                    | Q(bukti_video=media_name)
                ).exists()
                mobile_absensi = AbsensiMasukAsleb.objects.filter(
                    asleb__nim=pengguna.nim_nik,
                ).filter(
                    Q(foto_absensi=media_name) | Q(video_absensi=media_name)
                ).exists()
                return legacy_absensi or mobile_absensi

            laporan = PengumpulanLaporanPraktikum.objects.filter(file_laporan=media_name).first()
            if not laporan:
                return False
            from apps.asleb.views import can_access_laporan
            return can_access_laporan(pengguna, laporan)

        folder = str(PurePosixPath(media_name).parent)
        if folder == 'lokasi':
            from apps.inventaris.models import Lokasi

            return pengguna.role == 'laboran' and Lokasi.objects.filter(foto=media_name).exists()

        # Only these exact folders contain shared display assets.
        return folder in {
            'pengguna/covers', 'pengguna/backgrounds', 'pengguna', 'barang',
            'barang/galeri', 'barang_tertinggal', 'ruangan_lab',
        }

    def mahasiswa_can_access(self, namespace, path, resolved, pengguna):
        if namespace == 'barang_tertinggal':
            return resolved.url_name in {'berita_list', 'berita_detail'}

        if namespace == 'pendaftaran_asleb':
            return (
                resolved.url_name == 'rekening_update'
                or resolved.url_name in self.MAHASISWA_ALLOWED_REPLACEMENT_URLS
            )

        if namespace == 'kalender':
            return resolved.url_name in self.MAHASISWA_ALLOWED_KALENDER_URLS

        if namespace == 'asleb':
            if resolved.url_name in self.ASLEB_HISTORY_URLS:
                from apps.asleb.services import can_access_asleb_history
                return can_access_asleb_history(pengguna)
            return resolved.url_name in self.MAHASISWA_ALLOWED_ASLEB_URLS

        if namespace != 'pengguna':
            return namespace in self.MAHASISWA_ALLOWED_NAMESPACES

        if path in self.MAHASISWA_ALLOWED_PENGGUNA_PATHS:
            return True

        if resolved.url_name in {'list', 'detail', 'chat_room', 'chat_send', 'chat_unread_summary'}:
            return True

        return resolved.url_name in {
            'update_profile',
            'change_password',
            'experience_create',
            'experience_update',
            'experience_delete',
            'cv_download',
        } and (resolved.kwargs.get('pk') or resolved.kwargs.get('user_pk')) == pengguna.pk

    def asisten_lab_can_access_pengguna(self, path, resolved, pengguna):
        if path in self.MAHASISWA_ALLOWED_PENGGUNA_PATHS:
            return True

        if resolved.url_name in {'list', 'detail', 'chat_room', 'chat_send', 'chat_unread_summary'}:
            return True

        return resolved.url_name in {
            'update_profile',
            'change_password',
            'experience_create',
            'experience_update',
            'experience_delete',
            'cv_download',
        } and (resolved.kwargs.get('pk') or resolved.kwargs.get('user_pk')) == pengguna.pk
