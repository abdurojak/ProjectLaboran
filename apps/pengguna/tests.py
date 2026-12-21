from datetime import date, time, timedelta
import shutil
import tempfile
from smtplib import SMTPException
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth.hashers import check_password
from django import forms
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.db import IntegrityError
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import override_script_prefix
from django.urls import reverse
from django.utils import timezone

from apps.asleb.models import Asleb, ModulPraktikum, PesertaPraktikum
from apps.kalender.models import KegiatanKalender
from apps.pendaftaran_asleb.models import MataKuliahAsleb, PendaftaranAsleb
from apps.surat.models import SuratPengadaan
from .middleware import PenggunaLoginRequiredMiddleware
from .models import Fakultas, PengalamanPengguna, Pengguna, PesanPribadi, Prodi
from .utils import BLOCKED_AVATAR_HASHES, matches_blocked_avatar, validate_human_face_photo


@override_settings(GOOGLE_OAUTH_CLIENT_ID='test-client', GOOGLE_OAUTH_CLIENT_SECRET='test-secret')
class GoogleLoginTests(TestCase):
    def setUp(self):
        self.user = Pengguna.objects.create(
            nama_pengguna='Google User', nim_nik='2201999', email='google@example.com',
            password='not-used', no_hp='081234567890', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki',
        )

    def start(self):
        response = self.client.get(reverse('pengguna:google_login'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlparse(response.url).hostname, 'accounts.google.com')
        return parse_qs(urlparse(response.url).query)['state'][0]

    def test_start_sets_state_nonce_and_pkce(self):
        state = self.start()
        pending = self.client.session['google_oauth_pending']
        self.assertEqual(pending['state'], state)
        self.assertTrue(pending['nonce'])
        self.assertTrue(pending['verifier'])

    @override_settings(GOOGLE_OAUTH_CLIENT_ID='', GOOGLE_OAUTH_CLIENT_SECRET='')
    def test_button_hidden_until_configured(self):
        response = self.client.get(reverse('pengguna:login'))
        self.assertNotContains(response, 'Masuk dengan Google')
        self.assertRedirects(self.client.get(reverse('pengguna:google_login')), reverse('pengguna:login'))

    def test_callback_rejects_wrong_state_without_token_request(self):
        self.start()
        with patch('apps.pengguna.google_oauth.urlopen') as token_request:
            response = self.client.get(reverse('pengguna:google_callback'), {'code': 'x', 'state': 'wrong'})
        self.assertRedirects(response, reverse('pengguna:login'))
        token_request.assert_not_called()
        self.assertNotIn('google_oauth_pending', self.client.session)

    def test_callback_links_only_verified_existing_account(self):
        state = self.start()
        pending = self.client.session['google_oauth_pending']
        from io import BytesIO
        token_response = BytesIO(b'{"id_token":"signed-token"}')
        claims = {'nonce': pending['nonce'], 'email': 'GOOGLE@example.com', 'email_verified': True}
        with patch('apps.pengguna.google_oauth.urlopen', return_value=token_response), \
                patch('apps.pengguna.google_oauth.jwt.PyJWKClient') as jwks, \
                patch('apps.pengguna.google_oauth.jwt.decode', return_value=claims):
            jwks.return_value.get_signing_key_from_jwt.return_value.key = 'key'
            response = self.client.get(reverse('pengguna:google_callback'), {'code': 'x', 'state': state})
        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(self.client.session['pengguna_id'], self.user.pk)

    def test_callback_rejects_unknown_email(self):
        state = self.start()
        pending = self.client.session['google_oauth_pending']
        from io import BytesIO
        claims = {'nonce': pending['nonce'], 'email': 'unknown@example.com', 'email_verified': True}
        with patch('apps.pengguna.google_oauth.urlopen', return_value=BytesIO(b'{"id_token":"signed-token"}')), \
                patch('apps.pengguna.google_oauth.jwt.PyJWKClient') as jwks, \
                patch('apps.pengguna.google_oauth.jwt.decode', return_value=claims):
            jwks.return_value.get_signing_key_from_jwt.return_value.key = 'key'
            response = self.client.get(reverse('pengguna:google_callback'), {'code': 'x', 'state': state})
        self.assertRedirects(response, reverse('pengguna:login'))
        self.assertNotIn('pengguna_id', self.client.session)


def registration_photo(name='wajah.gif'):
    content = (
        b'GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00'
        b'\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00'
        b'\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;'
    )
    return SimpleUploadedFile(name, content, content_type='image/gif')


class ProfilePhotoValidationTests(SimpleTestCase):
    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_verification_code_only_appears_in_email(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from .views import send_verification_code

        request = RequestFactory().get('/')
        from django.contrib.sessions.backends.signed_cookies import SessionStore
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        user = Pengguna(pk=1, nama_pengguna='Test', email='test@example.com')
        self.assertTrue(send_verification_code(request, user, 'email', 'register'))
        code = request.session['pengguna_otp']['code']
        displayed = ' '.join(str(message) for message in request._messages)
        self.assertNotIn(code, displayed)
        self.assertNotIn('?kode=', mail.outbox[-1].body)
        self.assertIn(code, mail.outbox[-1].body)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend')
    def test_simulated_delivery_does_not_expose_code(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from .views import send_verification_code

        request = RequestFactory().get('/')
        from django.contrib.sessions.backends.signed_cookies import SessionStore
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        user = Pengguna(pk=1, nama_pengguna='Test', email='test@example.com')
        self.assertFalse(send_verification_code(request, user, 'email', 'register'))
        code = request.session['pengguna_otp']['code']
        self.assertNotIn(code, ' '.join(str(message) for message in request._messages))

    def test_known_avatar_and_near_duplicate_are_blocked(self):
        import cv2

        with patch('apps.pengguna.utils.image_perceptual_hash', return_value=BLOCKED_AVATAR_HASHES[0] ^ 0b10101):
            self.assertTrue(matches_blocked_avatar(None, cv2))

    def test_unrelated_image_is_not_blocked(self):
        import cv2

        with patch('apps.pengguna.utils.image_perceptual_hash', return_value=BLOCKED_AVATAR_HASHES[0] ^ ((1 << 64) - 1)):
            self.assertFalse(matches_blocked_avatar(None, cv2))

    def test_photo_validation_rejects_known_avatar(self):
        import cv2
        import numpy as np

        image = np.full((128, 128, 3), 127, dtype=np.uint8)
        encoded = cv2.imencode('.png', image)[1].tobytes()
        upload = SimpleUploadedFile('avatar.png', encoded, content_type='image/png')
        with patch('apps.pengguna.utils.matches_blocked_avatar', return_value=True):
            with self.assertRaisesMessage(forms.ValidationError, 'Gunakan foto wajah asli'):
                validate_human_face_photo(upload)


class PenggunaModelTests(TestCase):
    def test_kode_pengguna_dibuat_dari_id(self):
        pengguna = Pengguna.objects.create(
            nama_pengguna='Andi Pratama',
            nim_nik='2201001',
            email='andi@example.com',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='admin',
        )

        self.assertEqual(pengguna.kode_pengguna, f'USR-{pengguna.id:06d}')

    def test_nim_nik_tidak_boleh_sama(self):
        Pengguna.objects.create(
            nama_pengguna='Andi Pratama',
            nim_nik='2201001',
            email='andi@example.com',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
                fakultas='Teknologi Industri',
                prodi='Informatika',
                gender='laki_laki',
                role='mahasiswa',
            )

        with self.assertRaises(IntegrityError):
            Pengguna.objects.create(
                nama_pengguna='Siti Aminah',
                nim_nik='2201001',
                email='siti@example.com',
                password='rahasia123',
                no_hp='081111111111',
                alamat='Jakarta',
                fakultas='Ekonomi',
                prodi='Manajemen',
                gender='perempuan',
                role='mahasiswa',
            )


class PenggunaViewTests(TestCase):
    def setUp(self):
        self.pengguna = Pengguna.objects.create(
            nama_pengguna='Andi Pratama',
            nim_nik='2201001',
            email='andi@example.com',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='admin',
        )
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

    def test_list_page_loads(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Maya Mahasiswa',
            nim_nik='2202001',
            email='maya@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        laboran = Pengguna.objects.create(
            nama_pengguna='Lala Laboran',
            nim_nik='3302001',
            email='lala@example.com',
            password='rahasia123',
            no_hp='082222222222',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='laboran',
        )
        asisten = Pengguna.objects.create(
            nama_pengguna='Ali Asisten',
            nim_nik='2202002',
            email='ali@example.com',
            password='rahasia123',
            no_hp='083333333333',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )

        response = self.client.get(reverse('pengguna:list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pengguna')
        self.assertNotContains(response, self.pengguna.kode_pengguna)
        self.assertContains(response, mahasiswa.nama_pengguna)
        self.assertContains(response, laboran.nama_pengguna)
        self.assertContains(response, asisten.nama_pengguna)
        self.assertContains(response, 'data-confirmation-modal')
        self.assertContains(response, 'data-user-search')
        self.assertNotContains(response, 'data-user-role-filter')
        self.assertContains(response, 'data-user-prodi-filter')
        self.assertContains(response, 'data-user-filter-reset')
        self.assertContains(response, 'data-user-list')
        self.assertNotContains(response, 'data-user-group')
        self.assertEqual(response.content.decode().count('data-user-card data-user-id='), 3)
        self.assertContains(response, 'applyUserFilters()')
        self.assertContains(response, '<option value="informatika">Informatika</option>', html=False)

    def test_indeks_pencarian_pengguna_tidak_memuat_email_atau_nomor_hp(self):
        target = Pengguna.objects.create(
            nama_pengguna='Pengguna Filter Aman', nim_nik='2202099',
            email='rahasia-filter@example.com', password='rahasia123',
            no_hp='081299999999', alamat='Alamat Privat',
            fakultas='Teknologi Industri', prodi='Sistem Informasi',
            gender='perempuan', role='mahasiswa',
        )

        response = self.client.get(reverse('pengguna:list'))
        body = response.content.decode()

        self.assertContains(response, target.nama_pengguna)
        self.assertIn(target.nim_nik, body)
        self.assertIn(target.prodi.lower(), body.lower())
        self.assertNotIn(target.email, body)
        self.assertNotIn(target.no_hp, body)

    def test_laboran_melihat_semua_role_operasional_di_jaringan_pengguna(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Lala Laboran',
            nim_nik='3302001',
            email='lala@example.com',
            password='rahasia123',
            no_hp='082222222222',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='laboran',
        )
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Maya Mahasiswa',
            nim_nik='2202001',
            email='maya@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        asisten = Pengguna.objects.create(
            nama_pengguna='Ali Asisten',
            nim_nik='2202002',
            email='ali@example.com',
            password='rahasia123',
            no_hp='083333333333',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.get(reverse('pengguna:list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, mahasiswa.nama_pengguna)
        self.assertContains(response, asisten.nama_pengguna)
        self.assertNotContains(response, f'data-user-id="{laboran.pk}"')
        self.assertContains(response, 'data-user-list')
        self.assertNotContains(response, 'data-user-group')
        self.assertNotContains(response, 'Tambah Pengguna')

    def test_laboran_tidak_bisa_mengelola_pengguna_via_url_langsung(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Lala Laboran',
            nim_nik='3302001',
            email='lala@example.com',
            password='rahasia123',
            no_hp='082222222222',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='laboran',
        )
        target = Pengguna.objects.create(
            nama_pengguna='Maya Mahasiswa',
            nim_nik='2202001',
            email='maya@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        manage_response = self.client.get(reverse('pengguna:manage_list'))
        self.assertNotContains(manage_response, reverse('pengguna:delete', args=[target.pk]))
        self.assertRedirects(self.client.get(reverse('pengguna:create')), reverse('pengguna:list'))
        self.assertRedirects(self.client.get(reverse('pengguna:update', args=[target.pk])), reverse('pengguna:list'))
        self.assertRedirects(self.client.post(reverse('pengguna:delete', args=[target.pk])), reverse('pengguna:list'))
        self.assertTrue(Pengguna.objects.filter(pk=target.pk).exists())

    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_create_pengguna_menyimpan_password_hash_dan_foto(self, mock_validate_face):
        foto = SimpleUploadedFile(
            'andi.gif',
            b'GIF87a\x01\x00\x01\x00\x80\x01\x00\x00\x00\x00ccc,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;',
            content_type='image/gif',
        )
        response = self.client.post(
            reverse('pengguna:create'),
            {
                'foto': foto,
                'nama_pengguna': 'Budi Santoso',
                'nim_nik': '2201002',
                'email': 'budi@example.com',
                'password': 'passwordku123',
                'no_hp': '081222222222',
                'alamat': 'Depok',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Sistem Informasi',
                'gender': 'laki_laki',
                'role': 'asisten_lab',
            },
        )

        pengguna = Pengguna.objects.get(nim_nik='2201002')
        self.assertRedirects(response, reverse('pengguna:list'), fetch_redirect_response=False)
        self.assertNotEqual(pengguna.password, 'passwordku123')
        self.assertTrue(check_password('passwordku123', pengguna.password))
        self.assertTrue(pengguna.foto)
        self.assertEqual(pengguna.role, 'asisten_lab')

    def test_update_pengguna_tanpa_password_tidak_mengubah_password(self):
        target = Pengguna.objects.create(
            nama_pengguna='Andi Laboran', nim_nik='3301001', email='andi.laboran@example.com',
            password='rahasia123', no_hp='081234567890', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki', role='laboran',
        )
        password_lama = target.password
        response = self.client.post(
            reverse('pengguna:update', args=[target.pk]),
            {
                'nama_pengguna': 'Andi Updated',
                'nim_nik': target.nim_nik,
                'email': 'andi.updated@example.com',
                'password': '',
                'no_hp': '081234567890',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
                'role': 'laboran',
                'is_verified': 'on',
            },
        )

        target.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:manage_list'))
        self.assertEqual(target.nama_pengguna, 'Andi Updated')
        self.assertEqual(target.password, password_lama)
        self.assertEqual(target.session_version, 0)
        self.assertEqual(target.role, 'laboran')
        self.assertTrue(target.is_verified)

    def test_admin_password_edit_revokes_previous_sessions(self):
        from apps.mobile_api.jwt_service import create_token_pair

        target = Pengguna.objects.create(
            nama_pengguna='Laboran Uji', nim_nik='3301002', email='uji@example.com',
            password='rahasia123', no_hp='081234567890', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki', role='laboran',
        )
        tokens = create_token_pair(target)
        fields = ('nama_pengguna', 'nim_nik', 'email', 'no_hp', 'alamat', 'fakultas', 'prodi', 'gender', 'role')
        self.client.post(reverse('pengguna:update', args=[target.pk]), {
            **{field: getattr(target, field) for field in fields},
            'password': 'rahasia-baru-2026', 'is_verified': 'on',
        })
        target.refresh_from_db()
        self.assertTrue(target.must_change_password)
        self.assertTrue(check_password('rahasia-baru-2026', target.password))
        self.assertEqual(target.session_version, 1)
        mobile = Client()
        profile = mobile.get(reverse('mobile_api:profile'), HTTP_AUTHORIZATION='Bearer ' + tokens['access'])
        self.assertEqual(profile.status_code, 401)
        login = mobile.post(reverse('mobile_api:login'), {
            'identifier': target.email, 'password': 'rahasia-baru-2026',
        })
        self.assertEqual(login.status_code, 403)

    def test_admin_dapat_mengubah_status_verified_pengguna(self):
        target = Pengguna.objects.create(
            nama_pengguna='User Belum Verif',
            nim_nik='2203001',
            email='belum-verif@example.com',
            password='rahasia123',
            no_hp='081333333333',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
            is_verified=True,
        )

        response = self.client.post(
            reverse('pengguna:update', args=[target.pk]),
            {
                'nama_pengguna': target.nama_pengguna,
                'nim_nik': target.nim_nik,
                'email': target.email,
                'password': '',
                'no_hp': target.no_hp,
                'alamat': target.alamat,
                'fakultas': target.fakultas,
                'prodi': target.prodi,
                'gender': target.gender,
                'role': target.role,
            },
        )

        target.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:manage_list'))
        self.assertFalse(target.is_verified)

    def test_form_pengguna_menampilkan_checkbox_verified(self):
        target = Pengguna.objects.create(
            nama_pengguna='Maya Mahasiswa', nim_nik='2203002', email='maya.verified@example.com',
            password='rahasia123', no_hp='081234567890', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='perempuan', role='mahasiswa',
        )
        response = self.client.get(reverse('pengguna:update', args=[target.pk]))

        self.assertContains(response, 'name="is_verified"')
        self.assertContains(response, 'Akun terverifikasi')
        self.assertContains(response, 'Jika dinonaktifkan, pengguna tidak dapat login sampai akun diverifikasi kembali.')

    def test_detail_pengguna_tidak_menampilkan_tombol_hapus(self):
        response = self.client.get(reverse('pengguna:detail', args=[self.pengguna.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Edit Profil')
        self.assertContains(response, 'Ganti Password')
        self.assertContains(response, 'name="cover_image"')
        self.assertContains(response, 'Upload foto sampul profil')
        self.assertContains(response, 'profile-page')
        self.assertContains(response, 'html[data-theme="dark"] .profile-page .surface-card')
        self.assertContains(response, 'html[data-theme="dark"] [data-profile-modal] > div')
        self.assertContains(response, 'profile-edit-modal')
        self.assertContains(response, 'html[data-theme="dark"] [data-profile-modal] [data-file-upload] > div:not(.sr-only)')
        self.assertContains(response, 'html[data-theme="dark"] [data-file-upload] .file-upload-dropzone')
        self.assertContains(response, 'background: rgba(15, 23, 42, 0.58) !important;')
        self.assertContains(response, 'html[data-theme="dark"] [data-file-upload] .file-upload-button')
        self.assertContains(response, 'color: #99f6e4 !important;')
        self.assertContains(response, 'html[data-theme="dark"] [data-file-upload] .file-upload-title')
        self.assertContains(response, 'html[data-theme="dark"] [data-file-upload] .file-upload-name')
        self.assertContains(response, 'data-crop-enabled="true"')
        self.assertContains(response, 'data-crop-aspect="1"')
        self.assertContains(response, 'data-crop-shape="circle"')
        self.assertContains(response, 'data-crop-aspect="3"')
        self.assertContains(response, 'data-crop-output-width="1800"')
        self.assertContains(response, 'const outputWidth = Math.max')
        self.assertContains(response, 'data-image-crop-modal')
        self.assertContains(response, "modal.className = 'fixed inset-0 z-[130]")
        self.assertContains(response, 'document.body.appendChild(modal);')
        self.assertContains(response, 'function openCropper(component, file, input)')
        self.assertContains(response, 'setFileInputFile(input, croppedFile)')
        self.assertContains(response, 'html[data-theme="dark"] [data-profile-modal] input:focus')
        self.assertContains(response, 'experience-profile-modal')
        self.assertContains(response, 'data-experience-modal-open')
        self.assertContains(response, 'experience-category-panel')
        self.assertContains(response, 'Tambah Profil Profesional')
        self.assertContains(response, 'input[type="date"]::-webkit-calendar-picker-indicator')
        self.assertNotContains(response, 'Konfirmasi Hapus Pengguna')
        self.assertNotContains(response, f'href="{reverse("pengguna:delete", args=[self.pengguna.pk])}"')

    def test_mahasiswa_tidak_melihat_kontak_pribadi_profil_orang_lain(self):
        viewer = Pengguna.objects.create(
            nama_pengguna='Viewer Mahasiswa', nim_nik='2203010',
            email='viewer-private@example.com', password='rahasia123',
            no_hp='081200000010', alamat='Depok',
            fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='mahasiswa',
        )
        target = Pengguna.objects.create(
            nama_pengguna='Target Aslab', nim_nik='2203011',
            email='target-private@example.com', password='rahasia123',
            no_hp='081299999911', alamat='Alamat Rahasia Target',
            fakultas='Teknologi Industri', prodi='Informatika',
            gender='perempuan', role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = viewer.pk
        session.save()

        response = self.client.get(reverse('pengguna:detail', args=[target.pk]))

        self.assertEqual(response.status_code, 200)
        response_body = response.content.decode()
        self.assertNotIn(target.email, response_body)
        self.assertNotIn(target.no_hp, response_body)
        self.assertNotIn(target.alamat, response_body)
        self.assertNotContains(response, 'Edit Profil')
        self.assertNotContains(response, 'Download CV')
        self.assertNotContains(response, 'Informasi Kontak')
        self.assertNotContains(response, 'Skor Kredit')

        directory_response = self.client.get(reverse('pengguna:list'))
        self.assertEqual(directory_response.status_code, 200)
        self.assertContains(directory_response, target.nama_pengguna)
        self.assertContains(directory_response, 'Chat Pengguna')

    def test_laboran_dapat_melihat_kontak_pribadi_profil(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Kontak', nim_nik='3303010',
            email='laboran-private@example.com', password='rahasia123',
            no_hp='081200000020', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='laboran',
        )
        target = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Kontak', nim_nik='2203020',
            email='mahasiswa-private@example.com', password='rahasia123',
            no_hp='081299999920', alamat='Bekasi Timur',
            fakultas='Teknologi Industri', prodi='Informatika',
            gender='perempuan', role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.get(reverse('pengguna:detail', args=[target.pk]))

        self.assertContains(response, target.email)
        self.assertContains(response, target.no_hp)
        self.assertContains(response, target.alamat)
        self.assertContains(response, 'Informasi Kontak')

    def test_detail_asisten_lab_menampilkan_status_junior_senior(self):
        self.pengguna.role = 'asisten_lab'
        self.pengguna.save(update_fields=['role'])
        asleb = Asleb.objects.create(
            nama=self.pengguna.nama_pengguna,
            nim=self.pengguna.nim_nik,
            no_hp=self.pengguna.no_hp,
            email=self.pengguna.email,
            program_studi='Informatika',
            matkul='Pemrograman Web',
            semester=5,
            tanggal_bergabung=timezone.localdate(),
        )

        response = self.client.get(reverse('pengguna:detail', args=[self.pengguna.pk]))

        self.assertContains(response, 'Status Aslab')
        self.assertContains(response, 'Junior')
        self.assertContains(response, '1 periode sebagai aslab.')

        matkul = MataKuliahAsleb.objects.first()
        for index in range(3):
            PendaftaranAsleb.objects.create(
                nama=f'Riwayat {index + 1}',
                nim=asleb.nim,
                no_hp='081234567890',
                email=f'riwayat{index + 1}@std.trisakti.ac.id',
                program_studi='Informatika',
                semester=5,
                matkul=matkul,
                status='digenerate',
            )

        response = self.client.get(reverse('pengguna:detail', args=[self.pengguna.pk]))

        self.assertContains(response, 'Senior')
        self.assertContains(response, '3 periode sebagai aslab.')

    def test_tambah_riwayat_profile_menampilkan_pilihan_kategori_dulu(self):
        response = self.client.get(reverse('pengguna:experience_create', args=[self.pengguna.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Apa yang ingin ditambahkan?')
        self.assertContains(response, 'Pengalaman')
        self.assertContains(response, 'Pendidikan')
        self.assertContains(response, 'Organisasi')
        self.assertContains(response, 'Proyek')
        self.assertContains(response, 'Lisensi &amp; Sertifikat')
        self.assertNotContains(response, 'name="jabatan"')

    def test_form_riwayat_profile_hanya_menampilkan_field_sesuai_kategori(self):
        response = self.client.get(
            f'{reverse("pengguna:experience_create", args=[self.pengguna.pk])}?kategori=proyek'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Nama Proyek')
        self.assertContains(response, 'Teknologi yang Digunakan')
        self.assertContains(response, 'Link Proyek')
        self.assertNotContains(response, 'Nama Sekolah/Kampus')
        self.assertNotContains(response, 'Nomor Kredensial')

    def test_form_pendidikan_profile_tidak_menampilkan_field_jenjang(self):
        response = self.client.get(
            f'{reverse("pengguna:experience_create", args=[self.pengguna.pk])}?kategori=pendidikan'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Nama Sekolah/Kampus')
        self.assertContains(response, 'Jurusan/Program Studi')
        self.assertNotContains(response, 'Jenjang Pendidikan')
        self.assertNotContains(response, 'name="jabatan"', html=False)

    def test_tambah_pendidikan_profile_menyimpan_kategori_dan_membersihkan_tanggal_selesai(self):
        response = self.client.post(
            f'{reverse("pengguna:experience_create", args=[self.pengguna.pk])}?kategori=pendidikan',
            {
                'organisasi': 'Universitas Trisakti',
                'bidang_studi': 'Informatika',
                'tanggal_mulai': '2024-09-01',
                'tanggal_selesai': '2026-01-01',
                'masih_berjalan': 'on',
                'deskripsi': 'Fokus pada rekayasa perangkat lunak.',
            },
        )

        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        riwayat = PengalamanPengguna.objects.get(pengguna=self.pengguna)
        self.assertEqual(riwayat.kategori, 'pendidikan')
        self.assertEqual(riwayat.organisasi, 'Universitas Trisakti')
        self.assertEqual(riwayat.jabatan, 'Informatika')
        self.assertIsNone(riwayat.tanggal_selesai)
        self.assertTrue(riwayat.masih_berjalan)

    def test_tambah_riwayat_profile_mewajibkan_tanggal_selesai_jika_tidak_berjalan(self):
        response = self.client.post(
            f'{reverse("pengguna:experience_create", args=[self.pengguna.pk])}?kategori=pengalaman',
            {
                'jabatan': 'Asisten Praktikum',
                'organisasi': 'LabHub',
                'lokasi': 'Jakarta',
                'tanggal_mulai': '2024-01-01',
                'tanggal_selesai': '',
                'deskripsi': 'Membantu praktikum mahasiswa.',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Tanggal selesai wajib diisi jika kegiatan sudah berakhir.')
        self.assertFalse(PengalamanPengguna.objects.filter(pengguna=self.pengguna).exists())

    def test_tambah_riwayat_profile_menolak_tanggal_selesai_lebih_awal(self):
        response = self.client.post(
            f'{reverse("pengguna:experience_create", args=[self.pengguna.pk])}?kategori=organisasi',
            {
                'organisasi': 'Himpunan Mahasiswa',
                'jabatan': 'Ketua Divisi',
                'lokasi': 'Jakarta',
                'tanggal_mulai': '2025-01-01',
                'tanggal_selesai': '2024-12-31',
                'deskripsi': 'Mengelola program kerja.',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Tanggal selesai tidak boleh lebih awal dari tanggal mulai.')
        self.assertFalse(PengalamanPengguna.objects.filter(pengguna=self.pengguna).exists())

    def test_edit_riwayat_profile_tetap_memakai_kategori_data_asli(self):
        riwayat = PengalamanPengguna.objects.create(
            pengguna=self.pengguna,
            kategori='proyek',
            jabatan='Dashboard Lab',
            organisasi='Fullstack Developer',
            teknologi='Django, Tailwind',
            tautan='https://example.com',
            tanggal_mulai=date(2025, 1, 1),
            tanggal_selesai=date(2025, 2, 1),
            deskripsi='Membangun dashboard laboratorium.',
        )
        url = reverse('pengguna:experience_update', args=[self.pengguna.pk, riwayat.pk])

        response = self.client.get(f'{url}?kategori=pendidikan')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Nama Proyek')
        self.assertNotContains(response, 'Nama Sekolah/Kampus')

        response = self.client.post(
            f'{url}?kategori=pendidikan',
            {
                'jabatan': 'Dashboard Lab v2',
                'organisasi': 'Backend Developer',
                'teknologi': 'Django REST Framework',
                'tautan': 'https://example.com/v2',
                'tanggal_mulai': '2025-03-01',
                'tanggal_selesai': '2025-04-01',
                'deskripsi': 'Merapikan API dashboard.',
            },
        )

        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        riwayat.refresh_from_db()
        self.assertEqual(riwayat.kategori, 'proyek')
        self.assertEqual(riwayat.jabatan, 'Dashboard Lab v2')
        self.assertEqual(riwayat.organisasi, 'Backend Developer')

    def test_hapus_riwayat_profile_milik_sendiri(self):
        riwayat = PengalamanPengguna.objects.create(
            pengguna=self.pengguna,
            kategori='pengalaman',
            jabatan='Asisten Praktikum',
            organisasi='LabHub',
            tanggal_mulai=date(2024, 1, 1),
            tanggal_selesai=date(2024, 6, 1),
        )

        response = self.client.post(
            reverse('pengguna:experience_delete', args=[self.pengguna.pk, riwayat.pk])
        )

        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertFalse(PengalamanPengguna.objects.filter(pk=riwayat.pk).exists())

    def test_download_cv_menghasilkan_pdf_resume(self):
        self.pengguna.ringkasan_profesional = 'Fresh graduate Informatika yang tertarik pada QA dan backend.'
        self.pengguna.keahlian = 'JMeter, JavaScript, SQL'
        self.pengguna.save(update_fields=['ringkasan_profesional', 'keahlian'])
        PengalamanPengguna.objects.create(
            pengguna=self.pengguna,
            kategori='pengalaman',
            jabatan='Information Technology Intern',
            organisasi='Indomaret Group',
            lokasi='Jakarta',
            tanggal_mulai=date(2024, 2, 1),
            tanggal_selesai=date(2024, 6, 1),
            deskripsi='Create testing plan documents.',
        )

        response = self.client.get(reverse('pengguna:cv_download', args=[self.pengguna.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_non_admin_tidak_bisa_edit_riwayat_profile_milik_orang_lain(self):
        pemilik = Pengguna.objects.create(
            nama_pengguna='Maya Mahasiswa',
            nim_nik='2202001',
            email='maya@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        penyerobot = Pengguna.objects.create(
            nama_pengguna='Budi Mahasiswa',
            nim_nik='2202002',
            email='budi@example.com',
            password='rahasia123',
            no_hp='082222222222',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        riwayat = PengalamanPengguna.objects.create(
            pengguna=pemilik,
            kategori='pengalaman',
            jabatan='Asisten Praktikum',
            organisasi='LabHub',
            tanggal_mulai=date(2024, 1, 1),
            tanggal_selesai=date(2024, 6, 1),
        )
        session = self.client.session
        session['pengguna_id'] = penyerobot.pk
        session.save()

        response = self.client.get(
            reverse('pengguna:experience_update', args=[pemilik.pk, riwayat.pk])
        )

        self.assertRedirects(response, reverse('dashboard:home'))
        riwayat.refresh_from_db()
        self.assertEqual(riwayat.jabatan, 'Asisten Praktikum')

    def test_tambah_sertifikasi_profile_menyimpan_file_pendukung(self):
        sertifikat = SimpleUploadedFile(
            'sertifikat.pdf',
            b'%PDF-1.4 sertifikat',
            content_type='application/pdf',
        )

        response = self.client.post(
            f'{reverse("pengguna:experience_create", args=[self.pengguna.pk])}?kategori=sertifikasi',
            {
                'jabatan': 'Database Fundamentals',
                'organisasi': 'Oracle Academy',
                'tanggal_mulai': '2025-01-01',
                'tanggal_selesai': '2026-01-01',
                'nomor_kredensial': 'CERT-001',
                'tautan': 'https://example.com/cert',
                'file_sertifikat': sertifikat,
            },
        )

        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        riwayat = PengalamanPengguna.objects.get(pengguna=self.pengguna, kategori='sertifikasi')
        self.assertEqual(riwayat.jabatan, 'Database Fundamentals')
        self.assertEqual(riwayat.nomor_kredensial, 'CERT-001')
        self.assertTrue(riwayat.file_sertifikat.name.endswith('.pdf'))

    def test_update_profile_mengubah_data_pengguna(self):
        response = self.client.post(
            reverse('pengguna:update_profile', args=[self.pengguna.pk]),
            {
                'nama_pengguna': 'Andi Profil Baru',
                'nim_nik': '2201001',
                'email': 'andi.profil@example.com',
                'gender': 'laki_laki',
                'no_hp': '081234567890',
                'alamat': 'Bekasi',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Sistem Informasi',
                'role': 'laboran',
                'hapus_foto': '0',
            },
        )

        self.pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertEqual(self.pengguna.nama_pengguna, 'Andi Profil Baru')
        self.assertEqual(self.pengguna.email, 'andi.profil@example.com')
        self.assertEqual(self.pengguna.no_hp, '081234567890')
        self.assertEqual(self.pengguna.role, 'laboran')

    def test_asleb_yang_menghapus_foto_kembali_wajib_ganti_foto(self):
        from .forms import PenggunaProfileForm

        self.pengguna.role = 'asisten_lab'
        self.pengguna.foto = 'profil/lama.jpg'
        self.pengguna.wajib_ganti_foto = False
        form = PenggunaProfileForm(
            data={'hapus_foto': '1'}, instance=self.pengguna,
            current_pengguna=self.pengguna,
        )
        form.cleaned_data = {'foto': None}
        form._errors = {}
        updated = form.save(commit=False)

        self.assertFalse(updated.foto)
        self.assertTrue(updated.wajib_ganti_foto)

    def test_update_profile_no_hp_baru_langsung_disimpan_tanpa_otp(self):
        response = self.client.post(
            reverse('pengguna:update_profile', args=[self.pengguna.pk]),
            {
                'nama_pengguna': 'Andi Profil Baru',
                'nim_nik': '2201001',
                'email': 'andi.profil@example.com',
                'gender': 'laki_laki',
                'no_hp': '089999999999',
                'alamat': 'Bekasi',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Sistem Informasi',
                'role': 'laboran',
                'hapus_foto': '0',
            },
        )

        self.pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertEqual(self.pengguna.nama_pengguna, 'Andi Profil Baru')
        self.assertEqual(self.pengguna.email, 'andi.profil@example.com')
        self.assertEqual(self.pengguna.no_hp, '089999999999')
        self.assertNotIn('pengguna_otp', self.client.session)

    def test_update_profile_no_hp_menolak_huruf(self):
        response = self.client.post(
            reverse('pengguna:update_profile', args=[self.pengguna.pk]),
            {
                'nama_pengguna': 'Andi Profil Baru',
                'nim_nik': '2201001',
                'email': 'andi.profil@example.com',
                'gender': 'laki_laki',
                'no_hp': '08ABC',
                'alamat': 'Bekasi',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Sistem Informasi',
                'role': 'laboran',
                'hapus_foto': '0',
            },
        )

        self.pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertEqual(self.pengguna.no_hp, '081234567890')
        self.assertNotIn('pengguna_otp', self.client.session)

    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_update_profile_menolak_foto_tanpa_wajah(self, mock_validate_face):
        self.pengguna.role = 'laboran'
        self.pengguna.save(update_fields=['role'])
        mock_validate_face.side_effect = forms.ValidationError('Foto harus menampilkan wajah manusia yang jelas.')
        foto = SimpleUploadedFile('pemandangan.jpg', b'not a face', content_type='image/jpeg')

        response = self.client.post(
            reverse('pengguna:update_profile', args=[self.pengguna.pk]),
            {
                'foto': foto,
                'nama_pengguna': 'Andi Profil Baru',
                'nim_nik': '2201001',
                'email': 'andi.profil@example.com',
                'gender': 'laki_laki',
                'no_hp': '089999999999',
                'alamat': 'Bekasi',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Sistem Informasi',
                'role': 'laboran',
                'hapus_foto': '0',
            },
        )

        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.pengguna.refresh_from_db()
        self.assertFalse(self.pengguna.foto)

    @patch('apps.pengguna.forms.validate_safe_image_upload')
    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_admin_boleh_mengunggah_foto_profil_tanpa_deteksi_wajah(
        self,
        mock_validate_face,
        mock_validate_image,
    ):
        from .forms import PenggunaProfileForm

        form = PenggunaProfileForm(current_pengguna=self.pengguna)
        marker = object()
        form.cleaned_data = {'foto': marker}

        self.assertIs(form.clean_foto(), marker)
        mock_validate_face.assert_not_called()
        mock_validate_image.assert_called_once_with(marker)

    def test_mahasiswa_tidak_bisa_mengubah_role_lewat_update_profile(self):
        self.pengguna.role = 'mahasiswa'
        self.pengguna.save(update_fields=['role'])
        response = self.client.post(
            reverse('pengguna:update_profile', args=[self.pengguna.pk]),
            {
                'nama_pengguna': 'Andi Mahasiswa',
                'nim_nik': '2201001',
                'email': 'andi.mahasiswa@example.com',
                'gender': 'laki_laki',
                'no_hp': '081234567890',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'role': 'admin',
                'hapus_foto': '0',
            },
        )

        self.pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertEqual(self.pengguna.nama_pengguna, 'Andi Mahasiswa')
        self.assertEqual(self.pengguna.role, 'mahasiswa')

    def test_change_password_mengganti_password_pengguna(self):
        response = self.client.post(
            reverse('pengguna:change_password', args=[self.pengguna.pk]),
            {
                'password': 'passwordbaru123',
                'password_confirmation': 'passwordbaru123',
            },
        )

        self.pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertTrue(check_password('passwordbaru123', self.pengguna.password))

    def test_change_password_menolak_konfirmasi_tidak_sama(self):
        password_lama = self.pengguna.password
        response = self.client.post(
            reverse('pengguna:change_password', args=[self.pengguna.pk]),
            {
                'password': 'passwordbaru123',
                'password_confirmation': 'berbeda123',
            },
        )

        self.pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('pengguna:detail', args=[self.pengguna.pk]))
        self.assertEqual(self.pengguna.password, password_lama)

    def test_laboran_tidak_bisa_mengganti_password_akun_lain(self):
        self.pengguna.role = 'laboran'
        self.pengguna.save(update_fields=['role'])
        target = Pengguna.objects.create(
            nama_pengguna='Target Mahasiswa', nim_nik='2201999999',
            email='target-password@std.trisakti.ac.id', password='rahasia123',
            no_hp='081111111111', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='mahasiswa',
        )
        password_lama = target.password

        response = self.client.post(reverse('pengguna:change_password', args=[target.pk]), {
            'password': 'passwordbaru123',
            'password_confirmation': 'passwordbaru123',
        })

        target.refresh_from_db()
        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(target.password, password_lama)

    def test_laboran_tidak_bisa_mengubah_profil_akun_lain(self):
        self.pengguna.role = 'laboran'
        self.pengguna.save(update_fields=['role'])
        target = Pengguna.objects.create(
            nama_pengguna='Target Profil', nim_nik='2201888888',
            email='target-profile@std.trisakti.ac.id', password='rahasia123',
            no_hp='082222222222', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='mahasiswa',
        )

        response = self.client.post(reverse('pengguna:update_profile', args=[target.pk]), {
            'nama_pengguna': 'Nama Diambil Alih', 'nim_nik': target.nim_nik,
            'email': target.email, 'gender': target.gender, 'no_hp': target.no_hp,
            'alamat': target.alamat, 'fakultas': target.fakultas,
            'prodi': target.prodi, 'role': 'admin',
        })

        target.refresh_from_db()
        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(target.nama_pengguna, 'Target Profil')
        self.assertEqual(target.role, 'mahasiswa')

    def test_delete_pengguna(self):
        target = Pengguna.objects.create(
            nama_pengguna='Target Hapus', nim_nik='2201099',
            email='target-hapus@example.com', password='rahasia123',
            no_hp='081234567899', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        manage_response = self.client.get(reverse('pengguna:manage_list'))
        self.assertContains(manage_response, reverse('pengguna:delete', args=[target.pk]))
        self.assertNotIn('Jaringan', [link['title'] for link in manage_response.context['sidebar_links']])

        response = self.client.post(reverse('pengguna:delete', args=[target.pk]))

        self.assertRedirects(response, reverse('pengguna:manage_list'), fetch_redirect_response=False)
        self.assertFalse(Pengguna.objects.filter(pk=target.pk).exists())

    def test_admin_tidak_dapat_menghapus_akun_admin(self):
        response = self.client.post(reverse('pengguna:delete', args=[self.pengguna.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Pengguna.objects.filter(pk=self.pengguna.pk).exists())

    def test_pengguna_dengan_arsip_terlindungi_tidak_dapat_dihapus(self):
        target = Pengguna.objects.create(
            nama_pengguna='Target Arsip', nim_nik='2201098',
            email='target-arsip@example.com', password='rahasia123',
            no_hp='081234567898', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='laboran',
        )
        SuratPengadaan.objects.create(
            nomor='TEST-001', tanggal=date(2026, 11, 16), isi='Arsip pengadaan', dibuat_oleh=target,
        )
        response = self.client.post(reverse('pengguna:delete', args=[target.pk]), follow=True)

        self.assertRedirects(response, reverse('pengguna:manage_list'))
        self.assertContains(response, 'masih terkait dengan arsip atau transaksi')
        self.assertTrue(Pengguna.objects.filter(pk=target.pk).exists())


class PenggunaAuthTests(TestCase):
    def setUp(self):
        cache.clear()
        self.pengguna = Pengguna.objects.create(
            nama_pengguna='Andi Pratama',
            nim_nik='2201001',
            email='andi@example.com',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )

    def test_login_menggunakan_nim_nik_dan_password(self):
        self.client.get(reverse('pengguna:login'))
        old_csrf = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': '2201001',
                'password': 'rahasia123',
            },
        )

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(self.client.session['pengguna_id'], self.pengguna.pk)
        self.assertNotEqual(self.client.cookies[settings.CSRF_COOKIE_NAME].value, old_csrf)

    def test_password_change_keeps_current_session_and_ends_other_sessions(self):
        from apps.mobile_api.jwt_service import create_token_pair
        from apps.mobile_api.models import MobilePushDevice, MobileSession

        other = Client()
        for client in (self.client, other):
            client.post(reverse('pengguna:login'), {
                'jenis_login': 'mahasiswa', 'nim_nik': self.pengguna.nim_nik, 'password': 'rahasia123',
            })
            self.assertEqual(client.session['pengguna_id'], self.pengguna.pk)
        mobile = Client()
        tokens = create_token_pair(self.pengguna)
        device = MobilePushDevice.objects.create(
            session=MobileSession.objects.get(pengguna=self.pengguna), token='test-session-device',
        )
        auth = {'HTTP_AUTHORIZATION': 'Bearer ' + tokens['access']}
        profile = mobile.get(reverse('mobile_api:profile'), **auth)
        self.assertEqual(profile.status_code, 200)
        self.assertIn('no-store', profile['Cache-Control'])
        old_key = self.client.session.session_key
        self.client.post(reverse('pengguna:change_password', args=[self.pengguna.pk]), {
            'password': 'passwordbaru123', 'password_confirmation': 'passwordbaru123',
        })
        self.assertNotEqual(old_key, self.client.session.session_key)
        self.assertEqual(self.client.get(reverse('dashboard:home')).status_code, 200)
        self.assertRedirects(other.get(reverse('dashboard:home')), reverse('pengguna:login'))
        self.assertNotIn('pengguna_id', other.session)
        self.assertFalse(MobilePushDevice.objects.filter(pk=device.pk).exists())
        self.assertEqual(mobile.get(reverse('mobile_api:profile'), **auth).status_code, 401)
        refresh = mobile.post(reverse('mobile_api:refresh'), {'refresh': tokens['refresh']})
        self.assertIn(refresh.status_code, (401, 403))

    def test_password_change_invalidates_an_earlier_reset_verification(self):
        from .sessions import change_password

        self.client.post(reverse('pengguna:forgot_password'), {'nim_nik': self.pengguna.email})
        code = self.client.session['pengguna_otp']['code']
        self.client.post(reverse('pengguna:verify_reset_password'), {'kode': code})
        self.assertIn('reset_password_verified', self.client.session)
        self.assertTrue(change_password(self.pengguna, 'sandiBaru-2026'))
        self.assertRedirects(self.client.get(reverse('pengguna:reset_password')), reverse('pengguna:forgot_password'))
        self.assertNotIn('reset_password_verified', self.client.session)

    def test_laboran_dengan_password_sementara_langsung_diarahkan_ganti_password(self):
        self.pengguna.role = 'laboran'
        self.pengguna.must_change_password = True
        self.pengguna.save(update_fields=['role', 'must_change_password', 'diperbarui_pada'])

        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'karyawan',
                'nim_nik': self.pengguna.nim_nik,
                'password': 'rahasia123',
            },
        )

        self.assertRedirects(
            response,
            reverse('pengguna:force_password_change'),
            fetch_redirect_response=False,
        )
        self.assertTrue(self.client.session['password_change_required'])

    def test_sesi_laboran_aktif_juga_dialihkan_ke_ganti_password(self):
        self.pengguna.role = 'laboran'
        self.pengguna.must_change_password = True
        self.pengguna.save(update_fields=['role', 'must_change_password', 'diperbarui_pada'])
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertRedirects(
            response,
            reverse('pengguna:force_password_change'),
            fetch_redirect_response=False,
        )

    def test_laboran_wajib_ganti_password_tidak_boleh_memakai_password_lama(self):
        self.pengguna.role = 'laboran'
        self.pengguna.must_change_password = True
        self.pengguna.save(update_fields=['role', 'must_change_password', 'diperbarui_pada'])
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        response = self.client.post(reverse('pengguna:force_password_change'), {
            'password': 'rahasia123',
            'password_confirmation': 'rahasia123',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Password baru tidak boleh sama dengan password lama/default.')
        self.pengguna.refresh_from_db()
        self.assertTrue(self.pengguna.must_change_password)

    def test_laboran_dapat_menyimpan_password_pribadi_dan_melanjutkan(self):
        self.pengguna.role = 'laboran'
        self.pengguna.must_change_password = True
        self.pengguna.save(update_fields=['role', 'must_change_password', 'diperbarui_pada'])
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session['password_change_required'] = True
        session.save()

        response = self.client.post(reverse('pengguna:force_password_change'), {
            'password': 'PasswordPribadi987!',
            'password_confirmation': 'PasswordPribadi987!',
        })

        self.assertRedirects(response, reverse('dashboard:home'), fetch_redirect_response=False)
        self.pengguna.refresh_from_db()
        self.assertFalse(self.pengguna.must_change_password)
        self.assertTrue(check_password('PasswordPribadi987!', self.pengguna.password))
        self.assertNotIn('password_change_required', self.client.session)

    @override_settings(URL_PREFIX='/labhub', FORCE_SCRIPT_NAME='/labhub')
    @override_script_prefix('/labhub/')
    def test_login_dari_proxy_yang_menghapus_prefix_masuk_ke_dashboard_public(self):
        response = self.client.post(
            '/pengguna/login/?next=/labhub/',
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': '2201001',
                'password': 'rahasia123',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/labhub/')
        self.assertEqual(self.client.session['pengguna_id'], self.pengguna.pk)

    def test_login_admin_dari_browser_mobile_berakhir_di_dashboard(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role', 'diperbarui_pada'])

        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'karyawan',
                'nim_nik': self.pengguna.nim_nik,
                'password': 'rahasia123',
            },
            HTTP_USER_AGENT='Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126 Mobile Safari/537.36',
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.resolver_match.namespace, 'dashboard')
        self.assertEqual(self.client.session['pengguna_id'], self.pengguna.pk)
        self.assertNotContains(response, 'Pilih jenis akun, lalu masuk ke dashboard LabHub.')

    def test_halaman_login_dan_redirect_sesi_aktif_tidak_disimpan_cache(self):
        login_response = self.client.get(reverse('pengguna:login'))
        self.assertIn('no-store', login_response['Cache-Control'])

        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()
        redirect_response = self.client.get(reverse('pengguna:login'))

        self.assertEqual(redirect_response.status_code, 302)
        self.assertEqual(redirect_response.url, reverse('dashboard:home'))
        self.assertIn('no-store', redirect_response['Cache-Control'])

    def test_session_aktif_mengalihkan_login_dan_register_ke_dashboard(self):
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        for url in [reverse('pengguna:login'), reverse('pengguna:register')]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(
                    response,
                    reverse('dashboard:home'),
                    fetch_redirect_response=False,
                )

    def test_login_menolak_next_url_domain_luar(self):
        response = self.client.post(
            f"{reverse('pengguna:login')}?next=https://evil.example/phish",
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': '2201001',
                'password': 'rahasia123',
            },
        )

        self.assertRedirects(response, reverse('dashboard:home'), fetch_redirect_response=False)

    def test_login_menolak_password_salah(self):
        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': '2201001',
                'password': 'salah',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NIM/NIK atau password tidak sesuai.')
        self.assertNotIn('pengguna_id', self.client.session)

    @override_settings(LOGIN_MAX_ATTEMPTS=3, LOGIN_LOCKOUT_SECONDS=60)
    def test_login_dikunci_setelah_batas_percobaan_gagal(self):
        payload = {
            'jenis_login': 'mahasiswa',
            'nim_nik': self.pengguna.nim_nik,
            'password': 'password-salah',
        }
        for _ in range(3):
            self.client.post(reverse('pengguna:login'), payload)

        payload['password'] = 'rahasia123'
        response = self.client.post(reverse('pengguna:login'), payload)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Terlalu banyak percobaan login')
        self.assertNotIn('pengguna_id', self.client.session)

    @override_settings(LOGIN_MAX_ATTEMPTS=3, LOGIN_LOCKOUT_SECONDS=60)
    def test_login_berhasil_menghapus_hitungan_percobaan(self):
        login_url = reverse('pengguna:login')
        self.client.post(login_url, {
            'jenis_login': 'mahasiswa',
            'nim_nik': self.pengguna.nim_nik,
            'password': 'password-salah',
        })
        response = self.client.post(login_url, {
            'jenis_login': 'mahasiswa',
            'nim_nik': self.pengguna.nim_nik,
            'password': 'rahasia123',
        })

        self.assertRedirects(response, reverse('dashboard:home'))

    def test_login_nim_belum_terdaftar_tidak_membuat_pengguna_baru(self):
        jumlah_awal = Pengguna.objects.count()

        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': '9999999',
                'password': 'passwordasal',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NIM/NIK atau password tidak sesuai.')
        self.assertEqual(Pengguna.objects.count(), jumlah_awal)
        self.assertFalse(Pengguna.objects.filter(nim_nik='9999999').exists())
        self.assertNotIn('pengguna_id', self.client.session)

    def test_login_nim_berhuruf_ditolak(self):
        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': 'ABC123',
                'password': 'passwordasal',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NIM/NIK hanya boleh berisi angka.')
        self.assertNotIn('pengguna_id', self.client.session)

    def test_login_memulihkan_verifikasi_akun_belum_terverifikasi(self):
        self.pengguna.is_verified = False
        self.pengguna.save(update_fields=['is_verified'])

        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'mahasiswa',
                'nim_nik': '2201001',
                'password': 'rahasia123',
            },
        )

        self.assertRedirects(response, reverse('pengguna:verify_register'))
        self.assertEqual(self.client.session['pengguna_pending_register_id'], self.pengguna.pk)
        self.assertNotIn('pengguna_id', self.client.session)

    def test_login_karyawan_hanya_untuk_admin_dan_laboran(self):
        admin = Pengguna.objects.create(
            nama_pengguna='Admin Lab',
            nim_nik='3301001',
            email='admin@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='admin',
        )

        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'karyawan',
                'nim_nik': admin.nim_nik,
                'password': 'rahasia123',
            },
        )

        self.assertRedirects(response, reverse('dashboard:home'))

    def test_verifikasi_register_menautkan_peserta_praktikum_berdasarkan_nim(self):
        matkul = MataKuliahAsleb.objects.create(
            kode='PW_TIF02',
            nama='Pemrograman Web',
            dosen='Ir. Gatot Budi Santoso, M.Kom',
            kelas='TIF-02',
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=matkul,
            nim='064002000040',
            nama='Ricardo Dharma Saputra',
        )
        pengguna = Pengguna.objects.create(
            nama_pengguna='Ricardo Dharma Saputra',
            nim_nik='064002000040',
            email='ricardo.dharma@student.std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=False,
        )
        session = self.client.session
        session['pengguna_otp'] = {
            'purpose': 'register',
            'pengguna_id': pengguna.pk,
            'method': 'email',
            'code': '123456',
            'expires_at': (timezone.now() + timedelta(minutes=10)).isoformat(),
        }
        session.save()

        response = self.client.post(reverse('pengguna:verify_register'), {'kode': '123456'})

        self.assertRedirects(response, reverse('dashboard:home'))
        peserta.refresh_from_db()
        pengguna.refresh_from_db()
        self.assertTrue(pengguna.is_verified)
        self.assertEqual(peserta.pengguna, pengguna)

    def test_middleware_menautkan_peserta_praktikum_belum_terhubung_saat_akun_aktif(self):
        matkul = MataKuliahAsleb.objects.create(
            kode='AI_TIF01',
            nama='Kecerdasan Buatan',
            dosen='Anung B. Ariwibowo, M.Kom',
            kelas='TIF-01',
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=matkul,
            nim='064002000041',
            nama='Mahasiswa Baru Praktikum',
        )
        pengguna = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Baru Praktikum',
            nim_nik='064002000041',
            email='mahasiswa.baru@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567891',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(response.status_code, 200)
        peserta.refresh_from_db()
        self.assertEqual(peserta.pengguna, pengguna)

    def test_login_mahasiswa_ditolak_di_mode_karyawan(self):
        response = self.client.post(
            reverse('pengguna:login'),
            {
                'jenis_login': 'karyawan',
                'nim_nik': self.pengguna.nim_nik,
                'password': 'rahasia123',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Akun ini bukan akun karyawan')
        self.assertNotIn('pengguna_id', self.client.session)

    def test_register_fakultas_dan_prodi_berupa_dropdown(self):
        response = self.client.get(reverse('pengguna:register'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="nama_pengguna"', html=False)
        self.assertContains(response, 'name="nim_nik"', html=False)
        self.assertContains(response, 'name="no_hp"', html=False)
        self.assertContains(response, 'minlength="10"', html=False)
        self.assertContains(response, "querySelectorAll('#id_nim_nik, #id_no_hp')", html=False)
        self.assertContains(response, '<select name="fakultas"', html=False)
        self.assertContains(response, '<select name="prodi"', html=False)
        self.assertContains(response, 'Teknologi Industri')
        self.assertContains(response, 'Informatika')

    def test_halaman_publik_login_register_tidak_menampilkan_sidebar_dashboard(self):
        expected_labels = {
            reverse('pengguna:login'): 'Login',
            reverse('pengguna:register'): 'Register',
        }
        for url, label in expected_labels.items():
            response = self.client.get(url)

            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'id="dashboard-sidebar"', html=False)
            self.assertContains(response, label)
            rendered = response.content.decode()
            window_tab = rendered.rsplit('<span data-window-tab', 1)[1].split('</span>', 1)[0]
            self.assertIn(label, window_tab)
            self.assertNotIn('Dashboard', window_tab)

    def test_login_dan_register_membaca_tema_terakhir_dari_browser(self):
        for url in [reverse('pengguna:login'), reverse('pengguna:register')]:
            response = self.client.get(url)

            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "localStorage.getItem(storageKeys.theme)", html=False)
            self.assertContains(response, "localStorage.getItem(storageKeys.background)", html=False)
            self.assertContains(response, "labhub-custom-background", html=False)

    def test_register_dropdown_prodi_hanya_informatika_dan_sistem_informasi(self):
        Fakultas.objects.create(nama='Fakultas Baru')
        Prodi.objects.create(nama='Prodi Baru')

        response = self.client.get(reverse('pengguna:register'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Fakultas Baru')
        self.assertContains(response, 'Informatika')
        self.assertContains(response, 'Sistem Informasi')
        self.assertNotContains(response, 'Prodi Baru')

    def test_prodi_pengguna_otomatis_mengikuti_prefix_nim(self):
        informatika = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Informatika', nim_nik='064002300001',
            email='064002300001@std.trisakti.ac.id', password='rahasia123',
            no_hp='0812', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Sistem Informasi', gender='laki_laki', role='mahasiswa',
        )
        sistem_informasi = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Sistem Informasi', nim_nik='065002300001',
            email='065002300001@std.trisakti.ac.id', password='rahasia123',
            no_hp='0813', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='mahasiswa',
        )

        self.assertEqual(informatika.prodi, 'Informatika')
        self.assertEqual(sistem_informasi.prodi, 'Sistem Informasi')

    def test_register_tidak_menampilkan_input_email_dan_menjelaskan_email_dari_nim(self):
        response = self.client.get(reverse('pengguna:register'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="id_email"', html=False)
        self.assertContains(response, 'data-derived-email', html=False)
        self.assertContains(response, '@std.trisakti.ac.id')
        self.assertContains(response, 'Data akun')
        self.assertContains(response, 'Data akademik')
        self.assertContains(response, 'Profil')
        content = response.content.decode()
        account_section = content.split('id="register-account-title"', 1)[1].split('</section>', 1)[0]
        expected_order = [
            'id_nama_pengguna',
            'id_nim_nik',
            'id_no_hp',
            'id_password',
            'id_password_confirmation',
        ]
        positions = [account_section.index(field_id) for field_id in expected_order]
        self.assertEqual(positions, sorted(positions))

    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_register_membuat_pengguna_lalu_verifikasi_otp(self, _mock_validate_face):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Siti Aminah',
                'nim_nik': '0642201002',
                'email': 'siti@std.trisakti.ac.id',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567891',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'perempuan',
                'foto': registration_photo(),
            },
            follow=True,
        )

        pengguna = Pengguna.objects.get(nim_nik='0642201002')
        self.assertRedirects(response, reverse('pengguna:verify_register'))
        self.assertEqual(pengguna.nama_pengguna, 'Siti Aminah')
        self.assertTrue(check_password('passwordku123', pengguna.password))
        self.assertEqual(pengguna.role, 'mahasiswa')
        self.assertEqual(pengguna.no_hp, '081234567891')
        self.assertFalse(pengguna.is_verified)
        self.assertNotIn('pengguna_id', self.client.session)
        kode = self.client.session['pengguna_otp']['code']
        self.assertNotContains(response, f'?kode={kode}')
        self.assertNotContains(response, kode)

        response = self.client.post(reverse('pengguna:verify_register'), {'kode': kode})
        pengguna.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertTrue(pengguna.is_verified)
        self.assertEqual(self.client.session['pengguna_id'], pengguna.pk)

    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_register_membuat_email_dari_nim_dan_mengabaikan_email_kiriman_klien(self, _mock_validate_face):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Email Otomatis',
                'nim_nik': '0642201099',
                'email': 'alamat.palsu@gmail.com',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567899',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'perempuan',
                'foto': registration_photo('email.gif'),
            },
        )

        self.assertRedirects(response, reverse('pengguna:verify_register'))
        self.assertTrue(Pengguna.objects.filter(email='0642201099@std.trisakti.ac.id').exists())
        self.assertFalse(Pengguna.objects.filter(email='alamat.palsu@gmail.com').exists())

    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_register_kode_di_url_tidak_mengaktifkan_akun(self, _mock_validate_face):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Link Verifikasi',
                'nim_nik': '0642201008',
                'email': 'link@std.trisakti.ac.id',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567892',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
                'foto': registration_photo('link.gif'),
            },
        )

        pengguna = Pengguna.objects.get(nim_nik='0642201008')
        kode = self.client.session['pengguna_otp']['code']

        self.assertRedirects(response, reverse('pengguna:verify_register'))
        self.assertFalse(pengguna.is_verified)

        response = self.client.get(reverse('pengguna:verify_register'), {'kode': kode})
        pengguna.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertFalse(pengguna.is_verified)
        self.assertNotIn('pengguna_id', self.client.session)
        self.assertEqual(self.client.session['pengguna_otp']['code'], kode)

        response = self.client.post(reverse('pengguna:verify_register'), {'kode': kode})
        pengguna.refresh_from_db()
        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertTrue(pengguna.is_verified)
        self.assertEqual(self.client.session['pengguna_id'], pengguna.pk)
        self.assertNotIn('pengguna_otp', self.client.session)

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
        EMAIL_HOST_PASSWORD='configured-for-test',
    )
    @patch('apps.pengguna.views.send_branded_email', side_effect=SMTPException('mail unavailable'))
    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_register_gagal_kirim_email_tetap_bisa_meminta_otp_baru(
        self,
        _mock_validate_face,
        _mock_send_email,
    ):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'OTP Tertunda',
                'nim_nik': '0642201088',
                'email': 'otp.tertunda',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567888',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'perempuan',
                'foto': registration_photo('otp-failed.gif'),
            },
            follow=True,
        )

        pengguna = Pengguna.objects.get(nim_nik='0642201088')
        self.assertFalse(pengguna.is_verified)
        self.assertEqual(self.client.session['pengguna_pending_register_id'], pengguna.pk)
        self.assertContains(response, 'Email verifikasi belum dapat dikirim')
        self.assertContains(response, 'Kirim ulang kode')

        with patch('apps.pengguna.views.send_branded_email') as resend:
            response = self.client.post(
                reverse('pengguna:verify_register'),
                {'action': 'resend'},
                follow=True,
            )

        self.assertEqual(resend.call_count, 1)
        self.assertContains(response, 'Kode verifikasi baru berhasil dikirim')
        self.assertEqual(self.client.session['pengguna_otp']['pengguna_id'], pengguna.pk)

    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_register_otp_kedaluwarsa_tidak_mengunci_akun(self, _mock_validate_face):
        self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'OTP Kedaluwarsa',
                'nim_nik': '0642201089',
                'email': 'otp.kedaluwarsa',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567889',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
                'foto': registration_photo('otp-expired.gif'),
            },
        )
        session = self.client.session
        otp = session['pengguna_otp']
        otp['expires_at'] = (timezone.now() - timedelta(minutes=1)).isoformat()
        session['pengguna_otp'] = otp
        session.save()

        response = self.client.get(reverse('pengguna:verify_register'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kode sebelumnya sudah kedaluwarsa')
        self.assertContains(response, 'Kirim ulang kode')
        self.assertTrue(Pengguna.objects.filter(nim_nik='0642201089', is_verified=False).exists())

    @override_settings(OTP_RESEND_MAX_REQUESTS=1, OTP_RESEND_WINDOW_SECONDS=60)
    @patch('apps.pengguna.forms.validate_human_face_photo')
    def test_kirim_ulang_otp_register_dibatasi(self, _mock_validate_face):
        self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'OTP Rate Limit',
                'nim_nik': '0642201090',
                'email': 'otp.ratelimit',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567890',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
                'foto': registration_photo('otp-rate.gif'),
            },
        )

        self.client.post(reverse('pengguna:verify_register'), {'action': 'resend'})
        response = self.client.post(
            reverse('pengguna:verify_register'),
            {'action': 'resend'},
            follow=True,
        )

        self.assertContains(response, 'Batas kirim ulang kode tercapai')

    def test_register_menolak_password_lemah(self):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Password Lemah',
                'nim_nik': '0642201009',
                'email': 'lemah@std.trisakti.ac.id',
                'password': '123',
                'password_confirmation': '123',
                'no_hp': '081234567894',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Pengguna.objects.filter(nim_nik='0642201009').exists())

    def test_register_menolak_email_turunan_nim_yang_sudah_terdaftar(self):
        Pengguna.objects.create(
            nama_pengguna='Pemilik Email',
            nim_nik='2201999',
            email='0642201010@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )

        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Email Sama',
                'nim_nik': '0642201010',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567896',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NIM ini sudah memiliki akun')
        self.assertFalse(Pengguna.objects.filter(nim_nik='0642201010').exists())

    def test_register_menolak_nim_berhuruf(self):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Siti Aminah',
                'nim_nik': '2201ABC',
                'email': 'siti@std.trisakti.ac.id',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567897',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'perempuan',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NIM hanya boleh berisi angka.')

    def test_register_menolak_no_hp_berhuruf(self):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'No HP Huruf',
                'nim_nik': '0642201011',
                'email': 'nohphuruf@std.trisakti.ac.id',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '08ABC',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Pengguna.objects.filter(email='nohphuruf@std.trisakti.ac.id').exists())
        self.assertContains(response, 'No HP hanya boleh berisi angka.')

    def test_register_menolak_nim_kurang_dari_10_digit(self):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'NIM Pendek',
                'nim_nik': '123456789',
                'email': 'nimpendek@std.trisakti.ac.id',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567898',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'perempuan',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NIM harus terdiri dari minimal 10 digit.')

    def test_register_menolak_data_tanpa_foto_wajah(self):
        response = self.client.post(
            reverse('pengguna:register'),
            {
                'nama_pengguna': 'Tanpa Foto',
                'nim_nik': '0642201999',
                'email': 'tanpa.foto',
                'password': 'passwordku123',
                'password_confirmation': 'passwordku123',
                'no_hp': '081234567800',
                'alamat': 'Jakarta',
                'fakultas': 'Teknologi Industri',
                'prodi': 'Informatika',
                'gender': 'laki_laki',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Foto wajah wajib diunggah untuk melakukan registrasi.')
        self.assertFalse(Pengguna.objects.filter(nim_nik='0642201999').exists())
        self.assertFalse(Pengguna.objects.filter(nim_nik='123456789').exists())

    def test_forgot_password_mengganti_password_dengan_otp(self):
        response = self.client.post(
            reverse('pengguna:forgot_password'),
            {'nim_nik': self.pengguna.email},
        )

        self.assertRedirects(response, reverse('pengguna:verify_reset_password'))
        profile = self.client.get(reverse('pengguna:verify_reset_password'))
        self.assertContains(profile, self.pengguna.nama_pengguna)
        self.assertContains(profile, 'Kode verifikasi')
        self.assertNotContains(profile, 'Password baru')
        self.assertRedirects(self.client.get(reverse('pengguna:reset_password')), reverse('pengguna:forgot_password'))
        kode = self.client.session['pengguna_otp']['code']
        response = self.client.post(reverse('pengguna:verify_reset_password'), {'kode': kode})
        self.assertRedirects(response, reverse('pengguna:reset_password'))
        response = self.client.post(reverse('pengguna:reset_password'), {
            'password': 'passwordbaru123',
            'password_confirmation': 'passwordbaru123',
        })
        self.pengguna.refresh_from_db()

        self.assertRedirects(response, reverse('pengguna:login'))
        self.assertTrue(check_password('passwordbaru123', self.pengguna.password))
        self.assertRedirects(self.client.get(reverse('pengguna:reset_password')), reverse('pengguna:forgot_password'))

    def test_forgot_password_tidak_mengirim_kode_untuk_akun_tidak_ditemukan(self):
        response = self.client.post(
            reverse('pengguna:forgot_password'),
            {'nim_nik': '9999999999'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Akun tidak ditemukan')
        self.assertNotIn('pengguna_otp', self.client.session)
        self.assertEqual(len(mail.outbox), 0)
        self.assertRedirects(self.client.get(reverse('pengguna:verify_reset_password')), reverse('pengguna:forgot_password'))

    def test_reset_password_tidak_bisa_dibuka_sebelum_kode_diverifikasi(self):
        self.client.post(reverse('pengguna:forgot_password'), {'nim_nik': self.pengguna.nim_nik})
        response = self.client.post(reverse('pengguna:reset_password'), {
            'password': 'passwordbaru123', 'password_confirmation': 'passwordbaru123',
        })

        self.assertRedirects(response, reverse('pengguna:forgot_password'))
        self.pengguna.refresh_from_db()
        self.assertTrue(check_password('rahasia123', self.pengguna.password))

    def test_verifikasi_reset_menampilkan_foto_dan_menolak_kode_salah(self):
        self.pengguna.foto = 'pengguna/wajah-test.jpg'
        self.pengguna.save(update_fields=['foto'])
        self.client.post(reverse('pengguna:forgot_password'), {'nim_nik': self.pengguna.nim_nik})

        response = self.client.get(reverse('pengguna:verify_reset_password'))
        self.assertContains(response, self.pengguna.nama_pengguna)
        self.assertContains(response, 'wajah-test.jpg')
        wrong_code = '000000' if self.client.session['pengguna_otp']['code'] != '000000' else '111111'
        response = self.client.post(reverse('pengguna:verify_reset_password'), {'kode': wrong_code})
        self.assertContains(response, 'Kode verifikasi tidak sesuai')
        self.assertRedirects(self.client.get(reverse('pengguna:reset_password')), reverse('pengguna:forgot_password'))

    @override_settings(
        PASSWORD_RESET_MAX_REQUESTS=2,
        PASSWORD_RESET_WINDOW_SECONDS=900,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        EMAIL_HOST_PASSWORD='',
    )
    def test_forgot_password_membatasi_pengiriman_email_berulang(self):
        for _ in range(3):
            response = self.client.post(
                reverse('pengguna:forgot_password'),
                {'nim_nik': self.pengguna.nim_nik},
            )
            if _ < 2:
                self.assertRedirects(response, reverse('pengguna:verify_reset_password'))
            else:
                self.assertEqual(response.status_code, 200)

        self.assertEqual(len(mail.outbox), 2)
        self.assertNotIn('pengguna_otp', self.client.session)

    def test_reset_password_menolak_password_lama(self):
        response = self.client.post(
            reverse('pengguna:forgot_password'),
            {'nim_nik': '2201001'},
        )

        self.assertRedirects(response, reverse('pengguna:verify_reset_password'))
        kode = self.client.session['pengguna_otp']['code']
        self.assertRedirects(
            self.client.post(reverse('pengguna:verify_reset_password'), {'kode': kode}),
            reverse('pengguna:reset_password'),
        )
        response = self.client.post(reverse('pengguna:reset_password'), {
            'password': 'rahasia123',
            'password_confirmation': 'rahasia123',
        })
        self.pengguna.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Password baru tidak boleh sama dengan password yang sedang digunakan.')
        self.assertTrue(check_password('rahasia123', self.pengguna.password))

    def test_reset_password_memblokir_setelah_lima_kode_otp_salah(self):
        response = self.client.post(
            reverse('pengguna:forgot_password'),
            {'nim_nik': '2201001'},
        )
        self.assertRedirects(response, reverse('pengguna:verify_reset_password'))
        wrong_code = '000000' if self.client.session['pengguna_otp']['code'] != '000000' else '111111'

        for _ in range(4):
            response = self.client.post(reverse('pengguna:verify_reset_password'), {
                'kode': wrong_code,
            })
            self.assertEqual(response.status_code, 200)

        response = self.client.post(reverse('pengguna:verify_reset_password'), {
            'kode': wrong_code,
        })

        self.assertRedirects(response, reverse('pengguna:forgot_password'))
        self.assertNotIn('pengguna_otp', self.client.session)

    def test_logout_menghapus_session_pengguna(self):
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        response = self.client.post(reverse('pengguna:logout'))

        self.assertRedirects(response, reverse('pengguna:login'))
        self.assertNotIn('pengguna_id', self.client.session)

    def test_halaman_terproteksi_dan_logout_mencegah_cache_browser(self):
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        dashboard_response = self.client.get(reverse('dashboard:home'))
        logout_response = self.client.post(reverse('pengguna:logout'))
        after_logout_response = self.client.get(reverse('dashboard:home'))

        self.assertIn('no-store', dashboard_response['Cache-Control'])
        self.assertIn('no-store', logout_response['Cache-Control'])
        self.assertRedirects(
            after_logout_response,
            f"{reverse('pengguna:login')}?next={reverse('dashboard:home')}",
        )

    def test_menu_membutuhkan_login(self):
        response = self.client.get(reverse('dashboard:home'))

        self.assertRedirects(response, f"{reverse('pengguna:login')}?next={reverse('dashboard:home')}")

    def test_menu_bisa_diakses_setelah_login(self):
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(response.status_code, 200)

    def test_mahasiswa_hanya_bisa_membuka_menu_tertentu(self):
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        allowed_response = self.client.get(reverse('peminjaman:peminjaman_list'))
        kalender_response = self.client.get(reverse('kalender:kegiatan_list'))
        ruangan_response = self.client.get(reverse('ruangan:ruangan_list'))
        blocked_response = self.client.get(reverse('inventaris:barang_list'))

        self.assertEqual(allowed_response.status_code, 200)
        self.assertEqual(kalender_response.status_code, 200)
        self.assertEqual(ruangan_response.status_code, 200)
        self.assertContains(allowed_response, 'Dashboard')
        self.assertContains(allowed_response, 'Kalender')
        self.assertContains(allowed_response, 'Peminjaman Alat')
        self.assertContains(allowed_response, 'Jadwal Praktikum')
        self.assertContains(allowed_response, 'Ruangan')
        self.assertContains(kalender_response, 'Kalender Kegiatan')
        self.assertContains(ruangan_response, 'Daftar Lab')
        self.assertNotContains(allowed_response, f'href="{reverse("inventaris:barang_list")}"')
        self.assertContains(allowed_response, f'href="{reverse("pengguna:list")}"')
        self.assertRedirects(blocked_response, reverse('dashboard:home'))

    def test_mahasiswa_bisa_membuat_kegiatan_pribadi_tapi_tidak_mengelola_kegiatan_lain(self):
        kegiatan = KegiatanKalender.objects.create(
            judul='Workshop IoT',
            tanggal=timezone.localdate(),
            waktu_mulai=time(9, 0),
            waktu_selesai=time(11, 0),
        )
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        create_response = self.client.get(reverse('kalender:kegiatan_create'))
        update_response = self.client.get(reverse('kalender:kegiatan_update', args=[kegiatan.pk]))
        delete_response = self.client.get(reverse('kalender:kegiatan_delete', args=[kegiatan.pk]))

        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(update_response.status_code, 404)
        self.assertRedirects(delete_response, reverse('kalender:kegiatan_list'))

    def test_asisten_lab_tidak_melihat_menu_admin_asleb(self):
        self.pengguna.role = 'asisten_lab'
        self.pengguna.save(update_fields=['role'])
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f'href="{reverse("inventaris:barang_list")}"')
        self.assertNotContains(response, f'href="{reverse("barang_tertinggal:list")}"')
        self.assertNotContains(response, f'href="{reverse("asleb:asleb_list")}"')
        self.assertNotContains(response, f'href="{reverse("pendaftaran_asleb:pendaftaran_list")}"')
        self.assertContains(response, f'href="{reverse("asleb:honor_list")}"')
        self.assertContains(response, f'href="{reverse("pengguna:list")}"')

    def test_asisten_lab_tidak_bisa_membuka_menu_admin_asleb_langsung(self):
        self.pengguna.role = 'asisten_lab'
        self.pengguna.save(update_fields=['role'])
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        blocked_urls = [
            reverse('inventaris:barang_list'),
            reverse('barang_tertinggal:list'),
            reverse('asleb:asleb_list'),
            reverse('pendaftaran_asleb:pendaftaran_list'),
        ]

        for url in blocked_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(response, reverse('dashboard:home'))

        self.assertEqual(self.client.get(reverse('pengguna:list')).status_code, 200)

    def test_asisten_lab_bisa_membuat_kegiatan_pribadi_tapi_tidak_mengelola_kegiatan_lain(self):
        self.pengguna.role = 'asisten_lab'
        self.pengguna.save(update_fields=['role'])
        kegiatan = KegiatanKalender.objects.create(
            judul='Workshop IoT',
            tanggal=timezone.localdate(),
            waktu_mulai=time(9, 0),
            waktu_selesai=time(11, 0),
        )
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        allowed_urls = [
            reverse('kalender:kegiatan_list'),
            reverse('kalender:kegiatan_detail', args=[kegiatan.pk]),
            reverse('kalender:notifikasi_list'),
        ]

        for url in allowed_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)

        create_response = self.client.get(reverse('kalender:kegiatan_create'))
        update_response = self.client.get(reverse('kalender:kegiatan_update', args=[kegiatan.pk]))
        delete_response = self.client.get(reverse('kalender:kegiatan_delete', args=[kegiatan.pk]))

        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(update_response.status_code, 404)
        self.assertRedirects(delete_response, reverse('kalender:kegiatan_list'))

    def test_laboran_bisa_membuka_menu_inventaris(self):
        self.pengguna.role = 'laboran'
        self.pengguna.save()
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        response = self.client.get(reverse('inventaris:barang_list'))

        self.assertEqual(response.status_code, 200)


class PrivateChatTests(TestCase):
    def setUp(self):
        cache.clear()
        self.sender = Pengguna.objects.create(
            nama_pengguna='Pengirim', nim_nik='064000000001', email='pengirim@std.trisakti.ac.id',
            password='Password123!', no_hp='081234567890', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        self.recipient = Pengguna.objects.create(
            nama_pengguna='Penerima', nim_nik='064000000002', email='penerima@std.trisakti.ac.id',
            password='Password123!', no_hp='081234567891', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='perempuan', role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = self.sender.pk
        session.save()

    def test_badge_chat_menghitung_pengirim_unik_dan_mengurutkan_belum_dibaca(self):
        another = Pengguna.objects.create(
            nama_pengguna='Zara', nim_nik='064000000003', email='zara@std.trisakti.ac.id',
            password='Password123!', no_hp='081234567892', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='perempuan', role='mahasiswa',
        )
        already_read = Pengguna.objects.create(
            nama_pengguna='Ari', nim_nik='064000000004', email='ari@std.trisakti.ac.id',
            password='Password123!', no_hp='081234567893', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        PesanPribadi.objects.create(pengirim=self.sender, penerima=self.recipient, isi='Satu')
        PesanPribadi.objects.create(pengirim=self.sender, penerima=self.recipient, isi='Dua')
        PesanPribadi.objects.create(pengirim=another, penerima=self.recipient, isi='Tiga')
        session = self.client.session
        session['pengguna_id'] = self.recipient.pk
        session.save()

        response = self.client.get(reverse('pengguna:list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['chat_unread_senders'], 2)
        self.assertEqual(
            {item.pk for item in response.context['pengguna_list'][:2]},
            {self.sender.pk, another.pk},
        )
        self.assertEqual(response.context['pengguna_list'][-1].pk, already_read.pk)
        self.assertContains(response, 'data-chat-sidebar-count')
        summary = self.client.get(reverse('pengguna:chat_unread_summary'))
        self.assertEqual(summary.json()['sender_count'], 2)
        self.assertEqual(summary.json()['counts'][str(self.sender.pk)], 2)

        self.client.get(reverse('pengguna:chat_room', args=[self.sender.pk]))
        self.assertEqual(self.client.get(reverse('pengguna:chat_unread_summary')).json()['sender_count'], 1)

    def test_ringkasan_pesan_memerlukan_login(self):
        session = self.client.session
        session.flush()
        response = self.client.get(reverse('pengguna:chat_unread_summary'))
        self.assertNotEqual(response.status_code, 200)

    def test_pesan_disimpan_notifikasi_masuk_dan_dibaca(self):
        from apps.kalender.models import Notifikasi

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('pengguna:chat_send', args=[self.recipient.pk]), {
                'message': 'Halo, ada jadwal baru?',
            })
        self.assertEqual(response.status_code, 201)
        message = PesanPribadi.objects.get()
        self.assertEqual(message.isi, 'Halo, ada jadwal baru?')
        self.assertTrue(Notifikasi.objects.filter(pengguna=self.recipient, source_key=f'chat:{message.pk}').exists())
        sent = self.client.get(reverse('pengguna:chat_room', args=[self.recipient.pk]), HTTP_ACCEPT='application/json')
        self.assertFalse(sent.json()['messages'][0]['read'])

        session = self.client.session
        session['pengguna_id'] = self.recipient.pk
        session.save()
        result = self.client.get(reverse('pengguna:chat_room', args=[self.sender.pk]), HTTP_ACCEPT='application/json')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['messages'][0]['text'], message.isi)
        self.assertTrue(result.json()['messages'][0]['read'])
        message.refresh_from_db()
        self.assertIsNotNone(message.dibaca_pada)
        session['pengguna_id'] = self.sender.pk
        session.save()
        read = self.client.get(reverse('pengguna:chat_room', args=[self.recipient.pk]), HTTP_ACCEPT='application/json')
        self.assertTrue(read.json()['messages'][0]['read'])
        self.assertFalse(Notifikasi.objects.filter(pengguna=self.recipient, source_key=f'chat:{message.pk}', dibaca_pada__isnull=True).exists())

    def test_chat_popup_memakai_layout_tanpa_shell(self):
        response = self.client.get(reverse('pengguna:chat_room', args=[self.recipient.pk]) + '?popup=1')
        self.assertContains(response, 'data-chat-embedded')
        self.assertContains(response, 'data-chat-close')
        self.assertNotContains(response, 'data-global-loading data-initial-loading')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        full_page = self.client.get(reverse('pengguna:chat_room', args=[self.recipient.pk]))
        self.assertEqual(full_page['X-Frame-Options'], 'DENY')

    def test_chat_menolak_akun_sendiri_dan_pesan_kosong(self):
        self.assertEqual(self.client.post(reverse('pengguna:chat_send', args=[self.sender.pk]), {'message': 'tes'}).status_code, 400)
        self.assertEqual(self.client.post(reverse('pengguna:chat_send', args=[self.recipient.pk]), {'message': '  '}).status_code, 400)
        self.assertFalse(PesanPribadi.objects.exists())

    def test_chat_tidak_terbuka_tanpa_login(self):
        self.client.logout()
        self.client.session.flush()
        response = self.client.get(reverse('pengguna:chat_room', args=[self.recipient.pk]))
        self.assertEqual(response.status_code, 302)

    def test_chat_menampilkan_hanya_pesan_dua_pengguna(self):
        third = Pengguna.objects.create(
            nama_pengguna='Ketiga', nim_nik='064000000003', email='ketiga@std.trisakti.ac.id',
            password='Password123!', no_hp='081234567892', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        PesanPribadi.objects.create(pengirim=third, penerima=self.recipient, isi='Rahasia ketiga')
        PesanPribadi.objects.create(pengirim=self.recipient, penerima=self.sender, isi='Halo pengirim')

        response = self.client.get(reverse('pengguna:chat_room', args=[self.recipient.pk]))

        self.assertContains(response, 'Halo pengirim')
        self.assertNotContains(response, 'Rahasia ketiga')
        self.assertContains(response, 'data-chat-messages')
        self.assertNotContains(response, f'Pesan {self.recipient.pk} ke {self.sender.pk}')

    def test_direktori_chat_tidak_menampilkan_hubungkan(self):
        response = self.client.get(reverse('pengguna:list'))
        self.assertContains(response, 'Chat Pengguna')
        self.assertNotContains(response, 'Hubungkan')
        self.assertContains(response, 'data-no-page-transition="true"')
        self.assertContains(response, 'data-no-global-loading="true"')

    def test_riwayat_chat_lama_dapat_dimuat_bertahap(self):
        PesanPribadi.objects.bulk_create([
            PesanPribadi(pengirim=self.sender, penerima=self.recipient, isi=f'Pesan {number}')
            for number in range(105)
        ])
        url = reverse('pengguna:chat_room', args=[self.recipient.pk])
        current = self.client.get(url, HTTP_ACCEPT='application/json').json()
        self.assertEqual(len(current['messages']), 100)
        self.assertTrue(current['has_more'])

        older = self.client.get(
            f"{url}?before={current['messages'][0]['id']}", HTTP_ACCEPT='application/json',
        ).json()
        self.assertEqual(len(older['messages']), 5)
        self.assertFalse(older['has_more'])


class SensitiveMediaAccessTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_media_root = tempfile.mkdtemp(prefix='pengguna-media-test-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._temp_media_root)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.owner = Pengguna.objects.create(
            nama_pengguna='Pemilik Transkrip',
            nim_nik='0640020991',
            email='owner-media@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081200000991',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        self.other_user = Pengguna.objects.create(
            nama_pengguna='Pengguna Lain',
            nim_nik='0640020992',
            email='other-media@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081200000992',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='IKL6991',
            nama='Keamanan Berkas',
            dosen='Dosen Penguji',
            kelas='TIF-01',
        )
        self.registration = PendaftaranAsleb.objects.create(
            nama=self.owner.nama_pengguna,
            nim=self.owner.nim_nik,
            no_hp=self.owner.no_hp,
            email=self.owner.email,
            program_studi=self.owner.prodi,
            semester=5,
            matkul=matkul,
            transkrip='pendaftaran_asleb/transkrip/rahasia.pdf',
        )
        self.matkul = matkul
        self.url = f'{settings.MEDIA_URL}{self.registration.transkrip.name}'

    def login(self, pengguna):
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()

    def test_media_sensitif_memerlukan_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('pengguna:login'), response.url)

    def test_mahasiswa_tidak_bisa_membuka_transkrip_pengguna_lain(self):
        self.login(self.other_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_pemilik_lolos_pemeriksaan_otorisasi_media(self):
        self.login(self.owner)

        response = self.client.get(self.url)

        self.assertNotEqual(response.status_code, 403)

    def test_arsip_surat_honor_hanya_bisa_diakses_laboran(self):
        url = f'{settings.MEDIA_URL}surat_honor_asleb/arsip-rahasia.pdf'
        self.login(self.owner)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 403)

        self.owner.role = 'laboran'
        self.owner.save(update_fields=['role'])
        response = self.client.get(url)

        self.assertNotEqual(response.status_code, 403)

    def test_cv_profile_hanya_bisa_diakses_pemilik_atau_role_berwenang(self):
        self.owner.cv = 'pengguna/cv/cv-rahasia.pdf'
        self.owner.save(update_fields=['cv'])
        url = f'{settings.MEDIA_URL}{self.owner.cv.name}'
        self.login(self.other_user)

        denied = self.client.get(url)

        self.assertEqual(denied.status_code, 403)

        self.login(self.owner)
        allowed = self.client.get(url)

        self.assertNotEqual(allowed.status_code, 403)

    def test_sertifikat_hanya_bisa_diakses_pemilik_atau_role_berwenang(self):
        pengalaman = PengalamanPengguna.objects.create(
            pengguna=self.owner,
            kategori='sertifikasi',
            jabatan='Sertifikasi Keamanan',
            organisasi='Lembaga Uji',
            tanggal_mulai=date(2026, 1, 1),
            tanggal_selesai=date(2026, 1, 2),
            file_sertifikat='pengguna/sertifikat/sertifikat-rahasia.pdf',
        )
        url = f'{settings.MEDIA_URL}{pengalaman.file_sertifikat.name}'
        self.login(self.other_user)

        denied = self.client.get(url)

        self.assertEqual(denied.status_code, 403)

        self.login(self.owner)
        allowed = self.client.get(url)

        self.assertNotEqual(allowed.status_code, 403)

    def test_folder_media_tidak_dikenal_ditolak(self):
        self.login(self.owner)

        for folder in ['dokumen_rahasia', 'pengguna/arsip', 'barang/dokumen']:
            with self.subTest(folder=folder):
                response = self.client.get(f'{settings.MEDIA_URL}{folder}/arsip.pdf')
                self.assertEqual(response.status_code, 403)

    def test_foto_lokasi_aktif_hanya_untuk_laboran(self):
        from apps.inventaris.models import Lokasi

        lokasi = Lokasi.objects.create(
            nama_lokasi='Lemari C', foto=SimpleUploadedFile('rak.jpg', b'foto'),
        )
        url = lokasi.foto.url
        self.login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.owner.role = 'laboran'
        self.owner.save(update_fields=['role'])
        self.assertEqual(self.client.get(url).status_code, 200)
        lokasi.foto = None
        lokasi.save(update_fields=['foto'])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_media_html_diunduh_dan_tidak_dijalankan_inline(self):
        middleware = PenggunaLoginRequiredMiddleware(
            lambda request: HttpResponse(
                '<script>alert(1)</script>',
                content_type='text/html',
            )
        )
        request = RequestFactory().get(
            f'{settings.MEDIA_URL}pengguna/sertifikat/sertifikat-aktif.html'
        )
        request.session = {'pengguna_id': self.owner.pk}

        with patch.object(middleware, 'can_access_media', return_value=True):
            response = middleware(request)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
        self.assertEqual(response['Content-Security-Policy'], "sandbox; default-src 'none'")
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')

    def test_media_modul_hanya_bisa_diakses_peserta_matkul_terkait(self):
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Modul Rahasia',
            file=SimpleUploadedFile(
                'modul-rahasia.pdf',
                b'%PDF-1.4\n%%EOF',
                content_type='application/pdf',
            ),
        )
        url = f'{settings.MEDIA_URL}{modul.file.name}'
        self.login(self.other_user)

        denied = self.client.get(url)

        self.assertEqual(denied.status_code, 403)

        PesertaPraktikum.objects.create(
            matkul=self.matkul,
            pengguna=self.other_user,
            nim=self.other_user.nim_nik,
            nama=self.other_user.nama_pengguna,
        )
        allowed = self.client.get(url)

        self.assertNotEqual(allowed.status_code, 403)
