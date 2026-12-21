import shutil
import tempfile
from datetime import date, datetime, time, timedelta
from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from apps.asleb.models import (
    AbsensiAsleb,
    AbsensiMasukAsleb,
    Asleb,
    HasilPraktikumMahasiswa,
    HonorAsleb,
    IzinAbsensiManualAsleb,
    ModulPraktikum,
    PesertaPraktikum,
    PengaturanAbsensiAsleb,
)
from apps.asleb.views import sync_honor_from_absensi
from apps.barang_tertinggal.models import BarangTertinggal
from apps.mobile_api.models import MobileSession, MobilePushDevice
from apps.mobile_api.services import validate_schedule_time
from apps.inventaris.models import Barang, FotoInventarisBarang, InventarisBarang, Lokasi
from apps.core.models import PercakapanBantuan, PesanBantuan
from apps.jadwal.models import JadwalPraktikum
from apps.pendaftaran_asleb.models import AslabAssignment, AslabSlot, MataKuliahAsleb, PeriodeAsleb, RiwayatAsleb
from apps.pengguna.models import Pengguna, PesanPribadi
from apps.peminjaman.models import PeminjamanAlat
from apps.ruangan.models import RuanganLab


def valid_photo(name='selfie.jpg'):
    buffer = BytesIO()
    Image.new('RGB', (80, 80), '#0f766e').save(buffer, format='JPEG')
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/jpeg')


class MobileAbsensiApiTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media_root = tempfile.mkdtemp(prefix='mobile-absensi-test-')
        cls.media_override = override_settings(MEDIA_ROOT=cls.media_root)
        cls.media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls.media_override.disable()
        shutil.rmtree(cls.media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.client = APIClient()
        self.user = Pengguna.objects.create(
            nama_pengguna='Aslab Mobile', nim_nik='0640020001', email='aslab@std.trisakti.ac.id',
            password='Password123!', no_hp='081200000001', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki',
            role='asisten_lab', is_verified=True, foto=valid_photo('profil-aslab.jpg'),
        )
        self.laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Mobile', nim_nik='1000000099', email='laboran.mobile@trisakti.ac.id',
            password='Password123!', no_hp='081200000099', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki',
            role='laboran', is_verified=True,
        )
        self.mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Mobile', nim_nik='0640020002',
            email='mahasiswa.mobile@std.trisakti.ac.id', password='Password123!',
            no_hp='081200000002', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='mahasiswa',
            is_verified=True,
        )
        self.period = PeriodeAsleb.objects.create(
            tahun=2030, semester=1, mulai=date(2030, 1, 1), selesai=date(2030, 6, 30),
            pendaftaran_mulai=date(2030, 1, 1), pendaftaran_selesai=date(2030, 1, 30),
        )
        self.matkul = MataKuliahAsleb.objects.create(
            kode='MOBILE-01', nama='Pemrograman Mobile', dosen='Dosen Mobile', kelas='TIF-01',
        )
        self.asleb = Asleb.objects.create(
            nama=self.user.nama_pengguna, nim=self.user.nim_nik, no_hp=self.user.no_hp,
            email=self.user.email, program_studi=self.user.prodi, semester=5,
            matkul=str(self.matkul), tanggal_bergabung=date.today(), status='aktif',
            periode_aktif=self.period,
        )
        RiwayatAsleb.objects.create(
            nim=self.user.nim_nik, nama=self.user.nama_pengguna, email=self.user.email,
            periode=self.period, matkul=self.matkul, metode_rekening='bni',
            source_pendaftaran_id=90001,
        )
        self.room = RuanganLab.objects.create(kode='LAB-MOBILE', nama='Lab Mobile', kapasitas=30)
        self.schedule = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul), kelas=self.matkul.kelas, ruangan=self.room,
            pengampu=self.matkul.dosen, hari='senin', waktu_mulai=time(8, 0),
            waktu_selesai=time(10, 0), status=JadwalPraktikum.STATUS_DITERIMA,
        )
        self.module = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=8,
            judul='Pengenalan Flutter',
            file=SimpleUploadedFile(
                'modul-mobile-8.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'
            ),
            diunggah_oleh=self.laboran,
        )
        self.second_module = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=9,
            judul='State Management',
            file=SimpleUploadedFile(
                'modul-mobile-9.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'
            ),
            diunggah_oleh=self.laboran,
        )
        PengaturanAbsensiAsleb.objects.update_or_create(pk=1, defaults={'dibuka': True})

    def authenticate(self):
        response = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.user.nim_nik,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['tokens']['access']}")

    def authenticate_laboran(self):
        response = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.laboran.nim_nik,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['user']['role'], 'laboran')
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['tokens']['access']}")

    def check_in_payload(self, **overrides):
        payload = {
            'jadwal_id': self.schedule.pk,
            'modul_praktikum_id': self.module.pk,
            'foto_absensi': valid_photo(),
        }
        payload.update(overrides)
        return payload

    @patch('apps.mobile_api.serializers.MP4')
    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_absensi_mobile_menerima_video_mov(self, _mock_time, mock_mp4):
        mock_mp4.return_value.info.length = 10
        self.authenticate()
        response = self.client.post(
            reverse('mobile_api:check_in'),
            self.check_in_payload(
                video_absensi=SimpleUploadedFile(
                    'bukti.mov', b'video-mov', content_type='video/quicktime'
                )
            ),
            format='multipart',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(AbsensiMasukAsleb.objects.get().video_absensi.name.endswith('.mov'))

    @override_settings(MOBILE_APK_VERSION='1.0.5', MOBILE_APK_MIN_BUILD=6)
    def test_konfigurasi_versi_aplikasi_dapat_diakses_tanpa_login(self):
        response = self.client.get(reverse('mobile_api:app_version'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['latest_version'], '1.0.5')
        self.assertEqual(response.data['minimum_build'], 6)
        self.assertIn(reverse('dashboard:android_app_download'), response.data['download_url'])

    def test_laboran_dapat_input_barang_hilang_dari_mobile(self):
        self.authenticate_laboran()
        response = self.client.post(
            reverse('mobile_api:laboran_lost_item_create'),
            {
                'nama_barang': 'Kalkulator Casio',
                'jenis_barang': 'Elektronik',
                'jumlah_barang': 1,
                'lokasi_ditemukan': 'Lab Pemrograman',
                'tanggal_ditemukan': '2026-09-24',
                'foto': valid_photo('kalkulator.jpg'),
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        barang = BarangTertinggal.objects.get(nama_barang='Kalkulator Casio')
        self.assertEqual(barang.status, 'tertinggal')
        self.assertEqual(response.data['kode'], barang.kode_barang_tertinggal)

    def test_aslab_tidak_dapat_input_barang_hilang_dari_mobile(self):
        self.authenticate()
        response = self.client.post(
            reverse('mobile_api:laboran_lost_item_create'),
            {
                'nama_barang': 'Dompet', 'jenis_barang': 'Pribadi',
                'jumlah_barang': 1, 'lokasi_ditemukan': 'Lab',
                'tanggal_ditemukan': '2026-09-24',
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 403)

    def test_login_menerima_asisten_lab_aktif_laboran_dan_mahasiswa(self):
        response = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.user.email,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access', response.data['tokens'])

        laboran_response = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.laboran.email,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(laboran_response.status_code, 200)

        mahasiswa_response = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.mahasiswa.email,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(mahasiswa_response.status_code, 200)
        self.assertEqual(mahasiswa_response.data['user']['role'], 'mahasiswa')

    def test_mahasiswa_hanya_melihat_peminjaman_miliknya(self):
        own_barang = Barang.objects.create(nama='Barang Mahasiswa', kode_barang='BM-001')
        other_barang = Barang.objects.create(nama='Barang Lain', kode_barang='BM-002')
        PeminjamanAlat.objects.create(
            barang=own_barang, nama_peminjam=self.mahasiswa.nama_pengguna,
            nim=self.mahasiswa.nim_nik, tanggal_pinjam=date(2030, 1, 1),
            tanggal_kembali=date(2030, 1, 2),
        )
        PeminjamanAlat.objects.create(
            barang=other_barang, nama_peminjam='Mahasiswa Lain',
            nim='0640020099', tanggal_pinjam=date(2030, 1, 1),
            tanggal_kembali=date(2030, 1, 2),
        )
        login = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.mahasiswa.nim_nik,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(login.status_code, 200)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {login.data['tokens']['access']}"
        )

        profile = self.client.get(reverse('mobile_api:profile'))
        loans = self.client.get(reverse('mobile_api:mahasiswa_loans'))
        asleb_dashboard = self.client.get(reverse('mobile_api:dashboard'))
        laboran_loans = self.client.get(reverse('mobile_api:laboran_loans'))

        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.data['user']['role'], 'mahasiswa')
        self.assertIsNone(profile.data['asleb'])
        self.assertEqual(loans.status_code, 200)
        self.assertEqual(len(loans.data['results']), 1)
        self.assertEqual(loans.data['results'][0]['barang'], 'Barang Mahasiswa')
        self.assertEqual(asleb_dashboard.status_code, 403)
        self.assertEqual(laboran_loans.status_code, 403)

    def test_endpoint_mobile_dipisahkan_berdasarkan_role(self):
        self.authenticate_laboran()
        asleb_endpoint = self.client.get(reverse('mobile_api:schedule_list'))
        self.assertEqual(asleb_endpoint.status_code, 403)

        self.client.credentials()
        self.authenticate()
        laboran_endpoint = self.client.get(reverse('mobile_api:laboran_dashboard'))
        self.assertEqual(laboran_endpoint.status_code, 403)

    @patch('apps.mobile_api.views.bot_answer', return_value='Halo dari LabHub.')
    def test_laboran_dapat_mengakses_endpoint_mobile_bersama(self, bot_answer):
        self.authenticate_laboran()

        profile = self.client.get(reverse('mobile_api:profile'))
        chatbot = self.client.post(
            reverse('mobile_api:chatbot'),
            {'message': 'Halo'},
            format='json',
        )
        logout = self.client.post(reverse('mobile_api:logout'))

        self.assertEqual(profile.status_code, 200, profile.data)
        self.assertEqual(profile.data['user']['role'], 'laboran')
        self.assertIsNone(profile.data['asleb'])
        self.assertEqual(chatbot.status_code, 200, chatbot.data)
        self.assertEqual(chatbot.data['answer'], 'Halo dari LabHub.')
        bot_answer.assert_called_once_with('Halo', self.laboran)
        self.assertEqual(logout.status_code, 204)
        self.assertIsNotNone(MobileSession.objects.get().revoked_at)

    def test_asisten_lab_dapat_meneruskan_chat_ke_admin(self):
        self.authenticate()

        response = self.client.post(
            reverse('mobile_api:chat_admin'),
            {'message': 'Mohon bantu cek absensi saya.'},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'admin')
        conversation = PercakapanBantuan.objects.get(pengguna=self.user)
        self.assertTrue(
            PesanBantuan.objects.filter(
                percakapan=conversation,
                pengirim='pengguna',
                isi='Mohon bantu cek absensi saya.',
            ).exists()
        )

        self.client.credentials()
        self.authenticate_laboran()
        denied = self.client.get(reverse('mobile_api:chat_admin'))
        self.assertEqual(denied.status_code, 403)

    def test_logout_mencabut_access_dan_refresh_token(self):
        login = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.user.email,
            'password': 'Password123!',
        }, format='json')
        access = login.data['tokens']['access']
        refresh = login.data['tokens']['refresh']
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')

        logout = self.client.post(reverse('mobile_api:logout'))

        self.assertEqual(logout.status_code, 204)
        self.assertIsNotNone(MobileSession.objects.get().revoked_at)
        invalid_session = self.client.get(reverse('mobile_api:profile'))
        self.assertEqual(invalid_session.status_code, 401)
        self.assertEqual(invalid_session['WWW-Authenticate'], 'Bearer')
        self.client.credentials()
        refresh_response = self.client.post(
            reverse('mobile_api:refresh'), {'refresh': refresh}, format='json'
        )
        self.assertEqual(refresh_response.status_code, 403)

    def test_refresh_token_hanya_dapat_dipakai_sekali(self):
        login = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.user.email,
            'password': 'Password123!',
        }, format='json')
        refresh = login.data['tokens']['refresh']

        first = self.client.post(
            reverse('mobile_api:refresh'), {'refresh': refresh}, format='json'
        )
        second = self.client.post(
            reverse('mobile_api:refresh'), {'refresh': refresh}, format='json'
        )

        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(second.status_code, 403)

    @override_settings(LOGIN_MAX_ATTEMPTS=2, LOGIN_LOCKOUT_SECONDS=60)
    def test_login_dibatasi_setelah_password_salah_berulang(self):
        payload = {'identifier': self.user.email, 'password': 'salah'}

        self.assertEqual(
            self.client.post(reverse('mobile_api:login'), payload, format='json').status_code,
            401,
        )
        self.assertEqual(
            self.client.post(reverse('mobile_api:login'), payload, format='json').status_code,
            401,
        )
        locked = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.user.email,
            'password': 'Password123!',
        }, format='json')

        self.assertEqual(locked.status_code, 429)
        self.assertEqual(locked.data['code'], 'login_locked')

    def test_jadwal_periode_lama_tidak_muncul_di_aplikasi(self):
        old_period = PeriodeAsleb.objects.create(
            tahun=2029, semester=2, mulai=date(2029, 7, 1), selesai=date(2029, 12, 31),
            pendaftaran_mulai=date(2029, 7, 1), pendaftaran_selesai=date(2029, 7, 30),
        )
        old_course = MataKuliahAsleb.objects.create(
            kode='OLD-01', nama='Mata Kuliah Lama', dosen='Dosen Lama', kelas='TIF-99',
        )
        RiwayatAsleb.objects.create(
            nim=self.user.nim_nik, nama=self.user.nama_pengguna, email=self.user.email,
            periode=old_period, matkul=old_course, metode_rekening='bni',
            source_pendaftaran_id=90002,
        )
        old_schedule = JadwalPraktikum.objects.create(
            mata_kuliah=str(old_course), kelas=old_course.kelas, ruangan=self.room,
            pengampu=old_course.dosen, hari='senin', waktu_mulai=time(10, 0),
            waktu_selesai=time(12, 0), status=JadwalPraktikum.STATUS_DITERIMA,
        )
        self.authenticate()

        response = self.client.get(reverse('mobile_api:schedule_list'))

        ids = {item['id'] for item in response.data['results']}
        self.assertIn(self.schedule.pk, ids)
        self.assertNotIn(old_schedule.pk, ids)

    def test_jadwal_dua_penugasan_aktif_muncul_untuk_absensi(self):
        web_course = MataKuliahAsleb.objects.create(
            kode='WEB-MOBILE', nama='Pemrograman Web', dosen='Dosen Web Lama', kelas='TIF-02',
            aktif=False,
        )
        for course in (self.matkul, web_course):
            slot = AslabSlot.objects.create(periode=self.period, matkul=course, nomor=1)
            AslabAssignment.objects.create(
                slot=slot, asleb=self.asleb, mulai_pada=self.period.mulai,
                status=AslabAssignment.STATUS_ACTIVE,
            )
        web_schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Pemrograman Web - Dosen Web Baru - TIF-02',
            kelas=web_course.kelas, ruangan=self.room,
            pengampu='Dosen Web Baru', hari='senin', waktu_mulai=time(10, 0),
            waktu_selesai=time(12, 0), status=JadwalPraktikum.STATUS_DITERIMA,
        )
        web_module = ModulPraktikum.objects.create(
            matkul=web_course,
            nomor=1,
            judul='Dasar Web',
            file=SimpleUploadedFile(
                'modul-web.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'
            ),
            diunggah_oleh=self.laboran,
        )
        self.authenticate()

        response = self.client.get(reverse('mobile_api:schedule_list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual({item['id'] for item in response.data['results']}, {self.schedule.pk, web_schedule.pk})

        with patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen')):
            check_in = self.client.post(
                reverse('mobile_api:check_in'),
                self.check_in_payload(
                    jadwal_id=web_schedule.pk,
                    modul_praktikum_id=web_module.pk,
                ),
                format='multipart',
            )
        self.assertEqual(check_in.status_code, 201, check_in.data)
        self.assertTrue(AbsensiMasukAsleb.objects.filter(asleb=self.asleb, jadwal=web_schedule).exists())

    def test_dashboard_laboran_membedakan_total_barang_dan_total_unit(self):
        InventarisBarang.objects.create(nama='Router Mobile', jumlah=3)
        InventarisBarang.objects.create(nama='Kamera Mobile', jumlah=2)
        self.authenticate_laboran()

        response = self.client.get(reverse('mobile_api:laboran_dashboard'))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['summary']['total_barang'], 2)
        self.assertEqual(response.data['summary']['total_unit'], 5)

    def test_laboran_dapat_membuat_inventaris_dengan_beberapa_foto(self):
        location = Lokasi.objects.create(
            nama_lokasi='Lemari Mobile',
            petunjuk_penyimpanan='Rak kedua, sisi kiri',
            foto=valid_photo('lokasi.jpg'),
        )
        self.authenticate_laboran()
        response = self.client.post(
            reverse('mobile_api:laboran_inventory'),
            {
                'nama': 'Kamera Praktikum',
                'kategori': 'audio_visual',
                'jumlah': 2,
                'lokasi_id': location.pk,
                'keterangan': 'Perangkat dokumentasi praktikum.',
                'foto': valid_photo('cover.jpg'),
                'foto_galeri': [valid_photo('samping.jpg'), valid_photo('belakang.jpg')],
            },
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        inventory = InventarisBarang.objects.get(nama='Kamera Praktikum')
        self.assertEqual(inventory.detail_barang.count(), 2)
        self.assertEqual(response.data['kategori'], 'audio_visual')
        self.assertEqual(response.data['lokasi'][0]['petunjuk'], 'Rak kedua, sisi kiri')
        location_response = self.client.get(response.data['lokasi'][0]['foto_url'])
        self.assertEqual(location_response.status_code, 200)
        self.assertIn('no-store', location_response['Cache-Control'])
        self.assertEqual(FotoInventarisBarang.objects.filter(inventaris=inventory).count(), 2)
        self.assertEqual(len(response.data['foto_urls']), 3)
        media_response = self.client.get(response.data['foto_url'])
        self.assertEqual(media_response.status_code, 200)
        listing = self.client.get(reverse('mobile_api:laboran_inventory'))
        listed_item = next(item for item in listing.data['results'] if item['id'] == inventory.pk)
        self.assertEqual(listed_item['foto_urls'], response.data['foto_urls'])

    def test_inventaris_mobile_tanpa_foto_sampul_ditolak(self):
        location = Lokasi.objects.create(nama_lokasi='Rak Foto Wajib')
        self.authenticate_laboran()
        response = self.client.post(
            reverse('mobile_api:laboran_inventory'),
            {'nama': 'Barang Tanpa Foto', 'jumlah': 1, 'lokasi_id': location.pk},
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(InventarisBarang.objects.filter(nama='Barang Tanpa Foto').exists())

    def test_upload_gambar_palsu_ditolak_backend(self):
        location = Lokasi.objects.create(nama_lokasi='Lemari Aman')
        self.authenticate_laboran()
        fake_image = SimpleUploadedFile(
            'bukan-gambar.jpg',
            b'<script>alert("xss")</script>',
            content_type='image/jpeg',
        )

        response = self.client.post(
            reverse('mobile_api:laboran_inventory'),
            {
                'nama': 'Barang Tidak Valid',
                'jumlah': 1,
                'lokasi_id': location.pk,
                'foto_galeri': [fake_image],
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(InventarisBarang.objects.filter(nama='Barang Tidak Valid').exists())

    def test_laboran_dapat_melihat_detail_dan_menghapus_inventaris_tanpa_riwayat(self):
        location = Lokasi.objects.create(nama_lokasi='Rak Detail Mobile')
        inventory = InventarisBarang.objects.create(nama='Sensor Mobile', jumlah=1)
        Barang.objects.create(
            inventaris=inventory,
            nama=inventory.nama,
            jumlah=1,
            lokasi=location,
        )
        self.authenticate_laboran()

        detail_url = reverse('mobile_api:laboran_inventory_detail', args=[inventory.pk])
        detail = self.client.get(detail_url)
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data['nama'], 'Sensor Mobile')
        self.assertEqual(detail.data['lokasi'][0]['nama'], 'Rak Detail Mobile')

        deleted = self.client.delete(detail_url)
        self.assertEqual(deleted.status_code, 204, deleted.data)
        self.assertFalse(InventarisBarang.objects.filter(pk=inventory.pk).exists())

    def test_laboran_dapat_mengubah_data_dan_menambah_stok_inventaris(self):
        old_location = Lokasi.objects.create(nama_lokasi='Rak Lama Mobile')
        new_location = Lokasi.objects.create(nama_lokasi='Rak Baru Mobile')
        inventory = InventarisBarang.objects.create(
            nama='Sensor Lama',
            jumlah=1,
            keterangan='Keterangan lama',
        )
        Barang.objects.create(
            inventaris=inventory,
            nama=inventory.nama,
            jumlah=1,
            lokasi=old_location,
        )
        self.authenticate_laboran()

        response = self.client.patch(
            reverse('mobile_api:laboran_inventory_detail', args=[inventory.pk]),
            {
                'nama': 'Sensor Baru',
                'jumlah': 3,
                'lokasi_id': new_location.pk,
                'keterangan': 'Keterangan baru',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        inventory.refresh_from_db()
        self.assertEqual(inventory.nama, 'Sensor Baru')
        self.assertEqual(inventory.jumlah, 3)
        self.assertEqual(inventory.keterangan, 'Keterangan baru')
        self.assertEqual(inventory.detail_barang.count(), 3)
        self.assertFalse(
            inventory.detail_barang.exclude(
                nama='Sensor Baru',
                jumlah=3,
                lokasi=new_location,
            ).exists()
        )

    def test_stok_tidak_dapat_dikurangi_jika_unit_memiliki_riwayat(self):
        location = Lokasi.objects.create(nama_lokasi='Rak Aman Mobile')
        inventory = InventarisBarang.objects.create(nama='Router Aman', jumlah=3)
        protected_units = [
            Barang.objects.create(
                inventaris=inventory,
                nama=inventory.nama,
                jumlah=3,
                lokasi=location,
            )
            for _ in range(2)
        ]
        Barang.objects.create(
            inventaris=inventory,
            nama=inventory.nama,
            jumlah=3,
            lokasi=location,
        )
        for index, unit in enumerate(protected_units):
            PeminjamanAlat.objects.create(
                barang=unit,
                nama_peminjam=f'Mahasiswa Lama {index}',
                nim=f'064002008{index}',
                no_hp='0812',
                tanggal_pinjam=date.today(),
                tanggal_kembali=date.today(),
                status='dikembalikan',
            )
        self.authenticate_laboran()

        response = self.client.patch(
            reverse('mobile_api:laboran_inventory_detail', args=[inventory.pk]),
            {
                'nama': inventory.nama,
                'jumlah': 1,
                'lokasi_id': location.pk,
                'keterangan': '',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(
            response.data['code'],
            'inventory_units_have_loan_history',
        )
        self.assertEqual(inventory.detail_barang.count(), 3)

    def test_laboran_tidak_dapat_menghapus_inventaris_dengan_riwayat_peminjaman(self):
        location = Lokasi.objects.create(nama_lokasi='Rak Riwayat Mobile')
        inventory = InventarisBarang.objects.create(nama='Router Riwayat', jumlah=1)
        item = Barang.objects.create(
            inventaris=inventory,
            nama=inventory.nama,
            jumlah=1,
            lokasi=location,
        )
        PeminjamanAlat.objects.create(
            barang=item,
            nama_peminjam='Mahasiswa Lama',
            nim='0640020088',
            no_hp='0812',
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='dikembalikan',
        )
        self.authenticate_laboran()

        response = self.client.delete(
            reverse('mobile_api:laboran_inventory_detail', args=[inventory.pk])
        )

        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data['code'], 'inventory_has_loan_history')
        self.assertTrue(InventarisBarang.objects.filter(pk=inventory.pk).exists())

    @patch('apps.mobile_api.views.send_peminjaman_status_notification')
    @patch('apps.mobile_api.views.send_peminjaman_status_update')
    def test_laboran_dapat_memproses_peminjaman_dengan_transisi_aman(self, realtime, email):
        location = Lokasi.objects.create(nama_lokasi='Rak Peminjaman')
        inventory = InventarisBarang.objects.create(nama='Router', jumlah=1)
        item = Barang.objects.create(
            inventaris=inventory, nama=inventory.nama, jumlah=1, lokasi=location,
        )
        loan = PeminjamanAlat.objects.create(
            barang=item, nama_peminjam='Mahasiswa', nim='0640020099', no_hp='0812',
            tanggal_pinjam=date.today(), tanggal_kembali=date.today(), status='diajukan',
        )
        self.authenticate_laboran()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('mobile_api:laboran_loan_status', args=[loan.pk]),
                {'status': 'dipinjam'},
                format='json',
            )
        self.assertEqual(response.status_code, 200, response.data)
        loan.refresh_from_db()
        self.assertEqual(loan.status, 'dipinjam')
        email.assert_called_once()
        realtime.assert_called_once()

        invalid = self.client.post(
            reverse('mobile_api:laboran_loan_status', args=[loan.pk]),
            {'status': 'digantikan'},
            format='json',
        )
        self.assertEqual(invalid.status_code, 400)

        missing_penalty = self.client.post(
            reverse('mobile_api:laboran_loan_status', args=[loan.pk]),
            {'status': 'rusak'}, format='json',
        )
        self.assertEqual(missing_penalty.status_code, 400)
        loan.refresh_from_db()
        self.assertEqual(loan.status, 'dipinjam')

        with patch('apps.mobile_api.views.send_peminjaman_status_notification'):
            incident = self.client.post(
                reverse('mobile_api:laboran_loan_status', args=[loan.pk]),
                {'status': 'rusak', 'potongan_skor': 17}, format='json',
            )
        self.assertEqual(incident.status_code, 200, incident.data)
        loan.refresh_from_db()
        self.assertEqual(loan.potongan_skor, 17)
        self.assertEqual(loan.potongan_skor_oleh, self.laboran)

    def test_daftar_jadwal_hanya_milik_asleb_login(self):
        other_room = RuanganLab.objects.create(kode='LAB-OTHER', nama='Lab Other', kapasitas=20)
        JadwalPraktikum.objects.create(
            mata_kuliah='Matkul Orang Lain', kelas='X', ruangan=other_room, pengampu='Dosen',
            hari='selasa', waktu_mulai=time(8), waktu_selesai=time(9),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        self.authenticate()
        response = self.client.get(reverse('mobile_api:schedule_list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['results']), 1)
        self.assertEqual(response.data['results'][0]['id'], self.schedule.pk)

    def test_chat_mobile_menyimpan_pesan_dan_menandai_dibaca(self):
        self.authenticate()
        users = self.client.get(reverse('mobile_api:peer_chat_users'))
        self.assertEqual(users.status_code, 200)
        self.assertTrue(any(item['id'] == self.mahasiswa.pk for item in users.data['results']))

        sent = self.client.post(
            reverse('mobile_api:peer_chat_thread', args=[self.mahasiswa.pk]),
            {'message': 'Halo mahasiswa'}, format='json',
        )
        self.assertEqual(sent.status_code, 201, sent.data)
        thread = self.client.get(reverse('mobile_api:peer_chat_thread', args=[self.mahasiswa.pk]))
        self.assertEqual(thread.status_code, 200)
        self.assertEqual(thread.data['messages'][0]['text'], 'Halo mahasiswa')

        own = self.client.post(
            reverse('mobile_api:peer_chat_thread', args=[self.user.pk]),
            {'message': 'Tidak boleh'}, format='json',
        )
        self.assertEqual(own.status_code, 404)

    def test_mahasiswa_dapat_menampilkan_qr_absensi_di_apk(self):
        PesertaPraktikum.objects.create(
            matkul=self.matkul, pengguna=self.mahasiswa,
            nim=self.mahasiswa.nim_nik, nama=self.mahasiswa.nama_pengguna,
        )
        login = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.mahasiswa.nim_nik, 'password': 'Password123!',
        }, format='json')
        self.assertEqual(login.status_code, 200, login.data)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['tokens']['access']}")

        response = self.client.get(reverse('mobile_api:mahasiswa_qr'))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['token'])
        self.assertEqual(response.data['expires_in'], 60)

    def test_asleb_memindai_qr_mahasiswa_di_apk_sekali_per_modul(self):
        self.mahasiswa.foto = valid_photo('mahasiswa-qr.jpg')
        self.mahasiswa.save(update_fields=['foto'])
        PesertaPraktikum.objects.create(
            matkul=self.matkul, pengguna=self.mahasiswa,
            nim=self.mahasiswa.nim_nik, nama=self.mahasiswa.nama_pengguna,
        )
        student_login = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.mahasiswa.nim_nik, 'password': 'Password123!',
        }, format='json')
        self.assertEqual(student_login.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {student_login.data['tokens']['access']}")
        token = self.client.get(reverse('mobile_api:mahasiswa_qr')).data['token']
        self.authenticate()
        preview_url = reverse('mobile_api:aslab_qr_scan', args=[self.matkul.pk, self.module.pk, 'preview'])
        confirm_url = reverse('mobile_api:aslab_qr_scan', args=[self.matkul.pk, self.module.pk, 'confirm'])

        preview = self.client.post(preview_url, {'token': token}, format='json')
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data['nim'], self.mahasiswa.nim_nik)
        self.assertTrue(preview.data['foto'].startswith('http'))
        confirmed = self.client.post(confirm_url, {'token': token}, format='json')
        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        self.assertTrue(HasilPraktikumMahasiswa.objects.filter(
            peserta__nim=self.mahasiswa.nim_nik, modul=self.module,
            sumber_absensi='qr', status_absensi='hadir',
        ).exists())
        duplicate = self.client.post(confirm_url, {'token': token}, format='json')
        self.assertEqual(duplicate.status_code, 409)

    def test_chat_mobile_tidak_menampilkan_atau_menerima_admin(self):
        admin = Pengguna.objects.create(
            nama_pengguna='Admin Mobile', nim_nik='ADM-MOBILE',
            email='admin.mobile@trisakti.ac.id', password='Password123!',
            no_hp='081200000003', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='admin', is_verified=True,
        )
        self.authenticate()

        users = self.client.get(reverse('mobile_api:peer_chat_users'))
        self.assertEqual(users.status_code, 200)
        self.assertNotIn(admin.pk, [item['id'] for item in users.data['results']])
        response = self.client.post(
            reverse('mobile_api:peer_chat_thread', args=[admin.pk]),
            {'message': 'Halo'}, format='json',
        )
        self.assertEqual(response.status_code, 404)

    def test_status_chat_menghitung_pengirim_dan_pesan_terbaru(self):
        first = PesanPribadi.objects.create(
            pengirim=self.mahasiswa, penerima=self.user, isi='Pesan pertama',
        )
        latest = PesanPribadi.objects.create(
            pengirim=self.mahasiswa, penerima=self.user, isi='Pesan kedua',
        )
        self.authenticate()

        response = self.client.get(reverse('mobile_api:peer_chat_status'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['unread_count'], 1)
        self.assertEqual(response.data['latest_message_id'], latest.pk)
        self.assertEqual(response.data['latest_sender'], self.mahasiswa.nama_pengguna)
        self.assertLess(first.pk, latest.pk)

    def test_media_lokasi_dibatasi_dan_file_teks_tidak_ditampilkan_inline(self):
        lokasi = Lokasi.objects.create(
            nama_lokasi='Rak', foto=SimpleUploadedFile('info.txt', b'test'),
        )
        url = reverse('mobile_api:media', kwargs={'path': lokasi.foto.name})
        self.authenticate()
        self.assertEqual(self.client.get(url).status_code, 403)
        self.authenticate_laboran()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
        self.assertIn('sandbox', response['Content-Security-Policy'])

    def test_perangkat_push_mengikuti_rotasi_sesi_hingga_logout(self):
        login = self.client.post(reverse('mobile_api:login'), {
            'identifier': self.user.email, 'password': 'Password123!',
        }, format='json')
        tokens = login.data['tokens']
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        registered = self.client.post(reverse('mobile_api:push_device'), {
            'token': 'device-' + 'a' * 40, 'sound': 'soft',
        }, format='json')
        self.assertEqual(registered.status_code, 200)
        device = MobilePushDevice.objects.get()
        previous_session = device.session
        rotated = self.client.post(reverse('mobile_api:refresh'), {
            'refresh': tokens['refresh'],
        }, format='json')
        self.assertEqual(rotated.status_code, 200)
        device.refresh_from_db()
        previous_session.refresh_from_db()
        self.assertIsNotNone(previous_session.revoked_at)
        self.assertIsNone(device.session.revoked_at)
        self.assertEqual(device.session.pengguna, self.user)
        self.assertEqual(device.sound, 'soft')
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {rotated.data['tokens']['access']}")
        self.assertEqual(self.client.post(reverse('mobile_api:logout')).status_code, 204)
        self.assertFalse(MobilePushDevice.objects.exists())

    def test_push_device_perlu_login_dan_dihapus_saat_logout(self):
        url = reverse('mobile_api:push_device')
        token = 'fcm-' + 'x' * 64
        anonymous = self.client.post(url, {'token': token}, format='json')
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(anonymous['WWW-Authenticate'], 'Bearer')
        self.assertFalse(MobilePushDevice.objects.filter(token=token).exists())
        self.authenticate()
        self.assertEqual(self.client.post(url, {'token': 'bad'}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url, {'token': token, 'sound': []}, format='json').status_code, 400)
        response = self.client.post(url, {'token': token, 'sound': 'chime'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        device = MobilePushDevice.objects.get(token=token)
        self.assertEqual(device.sound, 'chime')
        self.assertEqual(device.session.pengguna, self.user)
        self.assertEqual(self.client.post(reverse('mobile_api:logout')).status_code, 204)
        self.assertFalse(MobilePushDevice.objects.filter(token=token).exists())

    @override_settings(FIREBASE_SERVICE_ACCOUNT_PATH='')
    def test_pesan_tetap_tersimpan_tanpa_kredensial_push(self):
        self.authenticate()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('mobile_api:peer_chat_thread', args=[self.mahasiswa.pk]),
                {'message': 'Halo dari APK'}, format='json',
            )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(PesanPribadi.objects.filter(isi='Halo dari APK').exists())

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_absensi_masuk_tanpa_lokasi_menyimpan_foto(self, _mock_time):
        self.authenticate()
        response = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )
        self.assertEqual(response.status_code, 201, response.data)
        attendance = AbsensiMasukAsleb.objects.get()
        self.assertEqual(attendance.asleb, self.asleb)
        self.assertTrue(attendance.foto_absensi)
        self.assertFalse(attendance.video_absensi)
        self.assertIsNone(attendance.latitude)
        self.assertIsNone(attendance.longitude)
        self.assertEqual(attendance.modul_praktikum, self.module)
        self.assertEqual(attendance.periode, self.period)
        self.assertTrue(HonorAsleb.objects.filter(asleb=self.asleb, total_pertemuan=1).exists())

        duplicate = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(AbsensiMasukAsleb.objects.count(), 1)

    def test_wajib_ganti_foto_memblokir_absensi_mobile(self):
        self.user.wajib_ganti_foto = True
        self.user.save(update_fields=['wajib_ganti_foto'])
        self.authenticate()

        response = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'profile_photo_required')
        self.assertFalse(AbsensiMasukAsleb.objects.exists())

    def test_tanpa_foto_profil_memblokir_absensi_mobile(self):
        self.user.foto = None
        self.user.wajib_ganti_foto = False
        self.user.save(update_fields=['foto', 'wajib_ganti_foto'])
        self.authenticate()

        response = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'profile_photo_required')
        self.assertFalse(AbsensiMasukAsleb.objects.exists())

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_riwayat_mobile_menampilkan_modul_yang_diabsen(self, _mock_time):
        self.authenticate()
        check_in = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )
        self.assertEqual(check_in.status_code, 201, check_in.data)

        response = self.client.get(reverse('mobile_api:attendance_history'))

        self.assertEqual(response.status_code, 200, response.data)
        record = response.data['results'][0]
        self.assertEqual(record['modul_praktikum_id'], self.module.pk)
        self.assertEqual(record['modul_nomor'], 8)
        self.assertEqual(record['modul_judul'], 'Pengenalan Flutter')

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_modul_yang_sudah_diabsen_hilang_dari_pilihan_mobile(self, _mock_time):
        self.authenticate()
        before = self.client.get(reverse('mobile_api:schedule_detail', args=[self.schedule.pk]))
        self.assertEqual(
            [item['id'] for item in before.data['available_modules']],
            [self.module.pk, self.second_module.pk],
        )

        check_in = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )
        self.assertEqual(check_in.status_code, 201, check_in.data)

        after = self.client.get(reverse('mobile_api:schedule_detail', args=[self.schedule.pk]))
        self.assertEqual(
            [item['id'] for item in after.data['available_modules']],
            [self.second_module.pk],
        )

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_absensi_mobile_maksimal_dua_modul_di_jadwal_hari_sama(self, _mock_time):
        self.authenticate()
        first = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart',
        )
        self.assertEqual(first.status_code, 201, first.data)
        second = self.client.post(
            reverse('mobile_api:check_in'),
            self.check_in_payload(modul_praktikum_id=self.second_module.pk),
            format='multipart',
        )
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(AbsensiMasukAsleb.objects.filter(asleb=self.asleb, jadwal=self.schedule).count(), 2)
        detail = self.client.get(reverse('mobile_api:schedule_detail', args=[self.schedule.pk]))
        self.assertFalse(detail.data['can_check_in'])
        self.assertEqual(detail.data['modul_diabsen'], 2)
        honor = HonorAsleb.objects.get(asleb=self.asleb, bulan=timezone.localdate().replace(day=1))
        self.assertEqual(honor.total_pertemuan, 1)

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_absensi_web_dan_mobile_jadwal_yang_sama_tidak_menggandakan_honor(self, _mock_time):
        module = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Modul Sinkronisasi',
            file=SimpleUploadedFile(
                'modul-sinkron.pdf',
                b'%PDF-1.4\n%%EOF',
                content_type='application/pdf',
            ),
            diunggah_oleh=self.laboran,
        )
        web_attendance = AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.schedule,
            modul_praktikum=module,
            tanggal_praktikum=timezone.localdate(),
            modul=1,
            file_modul='absensi_asleb/modul/modul-sinkron.pdf',
            bukti_video='absensi_asleb/video/video-sinkron.mp4',
        )
        sync_honor_from_absensi(web_attendance)

        self.authenticate()
        response = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(AbsensiMasukAsleb.objects.count(), 1)
        honor = HonorAsleb.objects.get(
            asleb=self.asleb,
            bulan=timezone.localdate().replace(day=1),
        )
        self.assertEqual(honor.total_pertemuan, 1)

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(False, 'Bukan hari jadwal.', None))
    def test_izin_susulan_web_dapat_dipakai_sekali_melalui_mobile(self, _mock_time):
        submission_month = timezone.localdate().replace(day=1)
        attendance_date = submission_month - timedelta(days=1)
        permission = IzinAbsensiManualAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.schedule,
            tanggal_praktikum=attendance_date,
            berlaku_sampai=timezone.now() + timedelta(hours=2),
            alasan='Aslab terlambat melakukan absensi.',
            dibuka_oleh=self.laboran,
        )
        PengaturanAbsensiAsleb.objects.filter(pk=1).update(dibuka=False)
        self.authenticate()

        detail = self.client.get(reverse('mobile_api:schedule_detail', args=[self.schedule.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.data['can_check_in'])
        self.assertIn('susulan resmi', detail.data['check_in_message'])

        with patch('apps.mobile_api.views.get_missing_attendance_dates', return_value=[attendance_date]):
            response = self.client.post(
                reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
            )

        self.assertEqual(response.status_code, 201, response.data)
        attendance = AbsensiMasukAsleb.objects.get()
        self.assertEqual(attendance.tanggal_absensi, attendance_date)
        target_honor = HonorAsleb.objects.get(
            asleb=self.asleb,
            bulan=attendance_date.replace(day=1),
        )
        self.assertEqual(target_honor.total_pertemuan, 1)
        self.assertFalse(HonorAsleb.objects.filter(
            asleb=self.asleb,
            bulan=submission_month,
        ).exists())
        permission.refresh_from_db()
        self.assertIsNotNone(permission.digunakan_pada)

        duplicate = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(AbsensiMasukAsleb.objects.count(), 1)

    def test_izin_susulan_dengan_tanggal_di_luar_jadwal_ditolak(self):
        attendance_date = timezone.localdate() - timedelta(days=1)
        IzinAbsensiManualAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.schedule,
            tanggal_praktikum=attendance_date,
            berlaku_sampai=timezone.now() + timedelta(hours=2),
            alasan='Tanggal izin tidak cocok dengan jadwal.',
            dibuka_oleh=self.laboran,
        )
        self.authenticate()
        response = self.client.post(
            reverse('mobile_api:check_in'), self.check_in_payload(), format='multipart'
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'invalid_manual_attendance')
        self.assertFalse(AbsensiMasukAsleb.objects.exists())

    def test_riwayat_aplikasi_memuat_absensi_dari_web_dan_mobile(self):
        web_attendance = AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.schedule,
            tanggal_praktikum=timezone.localdate(),
            modul=1,
            materi_praktikum='Materi dari web',
            file_modul='absensi_asleb/modul/riwayat-web.pdf',
            bukti_foto=valid_photo('riwayat-web.png'),
            bukti_video='absensi_asleb/video/riwayat-web.mp4',
        )
        other_schedule = JadwalPraktikum.objects.create(
            mata_kuliah=self.schedule.mata_kuliah,
            kelas='IF-02',
            ruangan=self.room,
            pengampu='Dosen',
            hari=self.schedule.hari,
            waktu_mulai=time(10),
            waktu_selesai=time(12),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        mobile_attendance = AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=other_schedule,
            tanggal_absensi=timezone.localdate(),
            foto_absensi=valid_photo('riwayat-mobile.png'),
        )

        self.authenticate()
        response = self.client.get(reverse('mobile_api:attendance_history'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['results']), 2)
        by_source = {item['source']: item for item in response.data['results']}
        self.assertEqual(by_source['web']['id'], web_attendance.pk)
        self.assertEqual(by_source['web']['mata_kuliah'], self.schedule.mata_kuliah)
        self.assertIn('/api/mobile/v1/media/', by_source['web']['foto_url'])
        self.assertEqual(by_source['aplikasi']['id'], mobile_attendance.pk)

    @patch('apps.mobile_api.views.validate_schedule_time', return_value=(True, '', 'sudah_absen'))
    def test_jadwal_orang_lain_tidak_dapat_diabsen(self, _mock_time):
        other_room = RuanganLab.objects.create(kode='LAB-X', nama='Lab X', kapasitas=20)
        other_schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Milik Asleb Lain', kelas='X', ruangan=other_room, pengampu='Dosen',
            hari='senin', waktu_mulai=time(8), waktu_selesai=time(10),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        self.authenticate()
        response = self.client.post(
            reverse('mobile_api:check_in'),
            self.check_in_payload(jadwal_id=other_schedule.pk),
            format='multipart',
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(AbsensiMasukAsleb.objects.exists())

    def test_absensi_mobile_aktif_hingga_akhir_hari_jadwal(self):
        late_same_day = timezone.make_aware(datetime(2030, 1, 7, 23, 59, 59))
        valid, reason, attendance_status = validate_schedule_time(self.schedule, late_same_day)

        self.assertTrue(valid)
        self.assertEqual(reason, '')
        self.assertEqual(attendance_status, AbsensiMasukAsleb.STATUS_SUDAH_ABSEN)

    def test_absensi_mobile_ditolak_setelah_hari_berganti(self):
        next_day = timezone.make_aware(datetime(2030, 1, 8, 0, 0))
        valid, reason, attendance_status = validate_schedule_time(self.schedule, next_day)

        self.assertFalse(valid)
        self.assertEqual(reason, 'Jadwal praktikum bukan untuk hari ini.')
        self.assertIsNone(attendance_status)
