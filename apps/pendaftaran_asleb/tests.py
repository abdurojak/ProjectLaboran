import base64
import shutil
import tempfile
from datetime import date, timedelta
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from django.test.utils import override_script_prefix
from django.urls import reverse
from django.utils import timezone
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.asleb.models import (
    AbsensiAsleb, AbsensiMasukAsleb, Asleb, HonorAsleb,
    IzinAbsensiManualAsleb, PengingatAbsensiAsleb, PesertaPraktikum,
    TugasLaporanPraktikum,
)
from apps.jadwal.models import JadwalPraktikum
from apps.pengguna.models import PengalamanPengguna, Pengguna
from apps.ruangan.models import RuanganLab

from .forms import (
    PendaftaranAslebForm,
    PendaftaranAslebPublicForm,
    PublicBerkasPendaftaranForm,
    PublicPilihMatkulForm,
    RekeningPendaftaranForm,
)
from .models import (
    AslabAssignment,
    AslabSlot,
    KoreksiPengalamanAsleb,
    MataKuliahAsleb,
    PendaftaranAsleb,
    PengaturanPendaftaranAsleb,
    PeriodeAsleb,
    RiwayatAsleb,
)
from .services import get_asleb_experience, is_registration_open, sync_expired_asleb_periods
from .utils import analyze_transcript, extract_grade_from_transcript, extract_transcript_text, find_grade_for_course, get_public_registration_url
from .views import WIZARD_SESSION_KEY, notify_pendaftaran_dibuka


class ClassTokenHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.elements.append((tag, set(attributes.get('class', '').split())))

    def has_class(self, tag, class_name):
        return any(element_tag == tag and class_name in classes for element_tag, classes in self.elements)


class PendaftaranAslebViewTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_media_root = tempfile.mkdtemp(prefix='pendaftaran-asleb-test-media-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._temp_media_root)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        PengaturanPendaftaranAsleb.objects.update_or_create(pk=1, defaults={'dibuka': False})
        pengguna = Pengguna.objects.create(
            nama_pengguna='Lab Laboran',
            nim_nik='LAB-PENDAFTARAN',
            email='laboran-pendaftaran@example.com',
            password='rahasia123',
            no_hp='081234567802',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()
        self.laboran = pengguna

        self.laboratorium = RuanganLab.objects.get(kode='LAB-PRG')
        self.laboratorium.laboran_akun.add(self.laboran)

        self.matkul, _ = MataKuliahAsleb.objects.get_or_create(
            kode='SDA_TIF01_ABDUL',
            defaults={
                'nama': 'Struktur Data dan Algoritma',
                'dosen': 'Abdul Rois',
                'kelas': 'TIF-01',
                'laboratorium': self.laboratorium,
            },
        )
        if self.matkul.laboratorium_id != self.laboratorium.pk:
            self.matkul.laboratorium = self.laboratorium
            self.matkul.save(update_fields=['laboratorium'])
        self.pendaftaran = PendaftaranAsleb.objects.create(
            nama='Rizki Pratama',
            nim='2401001',
            no_hp='081234567891',
            email='rizki@example.com',
            program_studi='Rekayasa Perangkat Lunak',
            semester=3,
            matkul=self.matkul,
            alasan='Ingin membantu praktikum.',
        )

    def test_pendaftaran_list_page_loads(self):
        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pendaftaran Aslab')
        self.assertContains(response, 'Akhiri masa tugas sekarang')
        self.assertContains(response, 'Selesai:')
        self.assertContains(response, 'Rizki Pratama')
        self.assertContains(response, 'Status: Ditutup')
        self.assertContains(response, 'Aktifkan Jadwal Pendaftaran')
        self.assertContains(response, get_public_registration_url())
        self.assertContains(response, 'registration-admin-cards')
        self.assertContains(response, 'registration-admin-table')
        self.assertContains(response, 'registration-admin-card-actions')
        self.assertContains(response, 'registration-admin-header')
        self.assertContains(response, 'registration-admin-filter')
        self.assertContains(response, 'registration-admin-control-grid')
        self.assertContains(response, '@media (max-width: 1279px), (hover: none) and (pointer: coarse)')
        self.assertContains(response, '@media (min-width: 641px) and (max-width: 1279px)')
        self.assertContains(response, 'border-top: 1px solid rgba(148, 163, 184, 0.16)')
        self.assertContains(response, 'Terima')

    def test_matkul_dapat_memiliki_tiga_aslab_dan_pendaftar_keempat_ditolak(self):
        self.matkul.maksimal_aslab = 3
        self.matkul.save(update_fields=['maksimal_aslab'])
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        for index in range(2):
            PendaftaranAsleb.objects.create(
                nama=f'Aslab Terisi {index}',
                nim=f'ASLAB-KUOTA-{index}',
                no_hp=f'0812000000{index}',
                email=f'aslab-kuota-{index}@example.com',
                program_studi='Informatika',
                semester=5,
                matkul=self.matkul,
                periode=period,
                status='diterima',
            )

        accepted_response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_accept', args=[self.pendaftaran.pk])
        )
        self.pendaftaran.refresh_from_db()
        self.assertRedirects(accepted_response, reverse('pendaftaran_asleb:pendaftaran_list'))
        self.assertEqual(self.pendaftaran.status, 'diterima')

        fourth = PendaftaranAsleb.objects.create(
            nama='Aslab Keempat',
            nim='ASLAB-KUOTA-4',
            no_hp='081200000044',
            email='aslab-kuota-4@example.com',
            program_studi='Informatika',
            semester=5,
            matkul=self.matkul,
            periode=period,
            status='diajukan',
        )
        rejected_response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_accept', args=[fourth.pk]),
            follow=True,
        )
        fourth.refresh_from_db()
        self.assertEqual(fourth.status, 'diajukan')
        self.assertContains(rejected_response, 'Kuota 3 Aslab')

        selection_form = PublicPilihMatkulForm()
        self.assertNotIn(self.matkul, selection_form.fields['matkul'].queryset)

    def test_generate_membuat_tiga_slot_sesuai_kapasitas_matkul(self):
        self.matkul.maksimal_aslab = 3
        self.matkul.save(update_fields=['maksimal_aslab'])
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        self.pendaftaran.periode = period
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['periode', 'status', 'diperbarui_pada'])
        for index in range(2):
            PendaftaranAsleb.objects.create(
                nama=f'Aslab Generate {index}',
                nim=f'ASLAB-GEN-{index}',
                no_hp=f'0812111111{index}',
                email=f'aslab-gen-{index}@example.com',
                program_studi='Informatika',
                semester=5,
                matkul=self.matkul,
                periode=period,
                status='diterima',
            )

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertRedirects(response, reverse('asleb:asleb_list'))
        self.assertEqual(
            list(AslabSlot.objects.filter(
                periode=period,
                matkul=self.matkul,
            ).order_by('nomor').values_list('nomor', flat=True)),
            [1, 2, 3],
        )
        self.assertEqual(AslabAssignment.objects.filter(
            slot__periode=period,
            slot__matkul=self.matkul,
            status=AslabAssignment.STATUS_ACTIVE,
        ).count(), 3)

    def test_kapasitas_tidak_dapat_dikurangi_di_bawah_pendaftar_diterima(self):
        self.matkul.maksimal_aslab = 3
        self.matkul.save(update_fields=['maksimal_aslab'])
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        for index in range(3):
            PendaftaranAsleb.objects.create(
                nama=f'Aslab Aktif {index}',
                nim=f'ASLAB-AKTIF-{index}',
                no_hp=f'0812222222{index}',
                email=f'aslab-aktif-{index}@example.com',
                program_studi='Informatika',
                semester=5,
                matkul=self.matkul,
                periode=period,
                status='diterima',
            )

        response = self.client.post(
            reverse('pendaftaran_asleb:matkul_update', args=[self.matkul.pk]),
            {
                'kode': self.matkul.kode,
                'kode_mk': self.matkul.kode_mk,
                'nama': self.matkul.nama,
                'sks': self.matkul.sks,
                'dosen': self.matkul.dosen,
                'kelas': self.matkul.kelas,
                'laboratorium': self.laboratorium.pk,
                'maksimal_aslab': 2,
                'aktif': 'on',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kapasitas tidak dapat dikurangi di bawah 3')
        self.matkul.refresh_from_db()
        self.assertEqual(self.matkul.maksimal_aslab, 3)

    def test_laboran_dapat_mengoreksi_jumlah_periode_dan_kuota_pendaftar(self):
        response = self.client.post(
            reverse(
                'pendaftaran_asleb:pendaftaran_experience_update',
                args=[self.pendaftaran.pk],
            ),
            {'jumlah_periode': 2},
        )

        self.assertRedirects(
            response,
            reverse('pendaftaran_asleb:pendaftaran_detail', args=[self.pendaftaran.pk]),
        )
        correction = KoreksiPengalamanAsleb.objects.get(nim=self.pendaftaran.nim)
        self.assertEqual(correction.jumlah_periode, 2)
        self.assertEqual(correction.diatur_oleh, self.laboran)
        self.assertEqual(get_asleb_experience(self.pendaftaran.nim), ('senior', 2))

        detail_response = self.client.get(
            reverse('pendaftaran_asleb:pendaftaran_detail', args=[self.pendaftaran.pk])
        )
        self.assertContains(detail_response, '2 periode')
        self.assertContains(detail_response, 'Senior · batas diterima 1 mata kuliah')
        self.assertContains(detail_response, 'Riwayat sistem menemukan 0 periode')

    def test_laboran_dapat_mereset_koreksi_pengalaman_ke_riwayat_sistem(self):
        KoreksiPengalamanAsleb.objects.create(
            nim=self.pendaftaran.nim,
            jumlah_periode=2,
            diatur_oleh=self.laboran,
        )

        response = self.client.post(
            reverse(
                'pendaftaran_asleb:pendaftaran_experience_update',
                args=[self.pendaftaran.pk],
            ),
            {'action': 'reset'},
        )

        self.assertRedirects(
            response,
            reverse('pendaftaran_asleb:pendaftaran_detail', args=[self.pendaftaran.pk]),
        )
        self.assertFalse(KoreksiPengalamanAsleb.objects.filter(nim=self.pendaftaran.nim).exists())
        self.assertEqual(get_asleb_experience(self.pendaftaran.nim), ('junior', 1))

    def test_mahasiswa_tidak_dapat_mengoreksi_jumlah_periode_aslab(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Uji',
            nim_nik='MHS-KOREKSI',
            email='mahasiswa-koreksi@example.com',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.post(
            reverse(
                'pendaftaran_asleb:pendaftaran_experience_update',
                args=[self.pendaftaran.pk],
            ),
            {'jumlah_periode': 2},
        )

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertFalse(KoreksiPengalamanAsleb.objects.filter(nim=self.pendaftaran.nim).exists())

    @override_settings(
        PUBLIC_ACCESS_BASE_URL='https://lab1.trisakti.ac.id/labhub',
        URL_PREFIX='/labhub',
        FORCE_SCRIPT_NAME='/labhub',
    )
    @override_script_prefix('/labhub/')
    def test_link_pendaftaran_public_tidak_menggandakan_prefix_production(self):
        self.assertEqual(
            get_public_registration_url(),
            'https://lab1.trisakti.ac.id/labhub/pendaftaran-asleb/daftar/',
        )

    def test_pendaftaran_success_hanya_mengarahkan_ke_dashboard(self):
        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_success'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('dashboard:home'))
        self.assertContains(response, 'Kembali ke Dashboard')
        self.assertNotContains(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        self.assertNotContains(response, 'Kembali ke Form')

    def test_toggle_pendaftaran_membuka_dan_menutup_form(self):
        today = timezone.localdate()
        period = PeriodeAsleb.get_for_date(today)
        period.pendaftaran_mulai = today
        period.pendaftaran_selesai = min(today + timedelta(days=10), period.selesai)
        period.save(update_fields=['pendaftaran_mulai', 'pendaftaran_selesai', 'diperbarui_pada'])
        Pengguna.objects.create(
            nama_pengguna='Mahasiswa Pendaftar',
            nim_nik='2401999',
            email='mahasiswa@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_toggle_status'))

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        self.assertTrue(PengaturanPendaftaranAsleb.get_solo().dibuka)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Pendaftaran asisten laboratorium sudah dibuka', mail.outbox[0].body)

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_toggle_status'))

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        self.assertFalse(PengaturanPendaftaranAsleb.get_solo().dibuka)

    def test_jadwal_otomatis_mengaktifkan_status_dan_mempertahankan_tanggal(self):
        today = timezone.localdate()
        period = PeriodeAsleb.get_for_date(today)
        start = today + timedelta(days=2)
        end = today + timedelta(days=10)

        response = self.client.post(
            reverse('pendaftaran_asleb:periode_schedule_update', args=[period.pk]),
            {
                'pendaftaran_mulai': start.isoformat(),
                'pendaftaran_selesai': end.isoformat(),
            },
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        period.refresh_from_db()
        self.assertEqual(period.pendaftaran_mulai, start)
        self.assertEqual(period.pendaftaran_selesai, end)
        self.assertTrue(PengaturanPendaftaranAsleb.get_solo().dibuka)
        self.assertFalse(is_registration_open())

        page = self.client.get(reverse('pendaftaran_asleb:pendaftaran_list'))
        self.assertContains(page, 'Status: Dijadwalkan')
        self.assertContains(page, 'Batalkan Jadwal')
        self.assertNotContains(page, 'Buka Pendaftaran 30 Hari')

    def test_toggle_pada_jadwal_masa_depan_membatalkan_bukan_membuka_sekarang(self):
        today = timezone.localdate()
        period = PeriodeAsleb.get_for_date(today)
        period.pendaftaran_mulai = today + timedelta(days=2)
        period.pendaftaran_selesai = today + timedelta(days=10)
        period.save(update_fields=['pendaftaran_mulai', 'pendaftaran_selesai', 'diperbarui_pada'])
        PengaturanPendaftaranAsleb.objects.filter(pk=1).update(dibuka=True)

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_toggle_status'))

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        period.refresh_from_db()
        self.assertFalse(PengaturanPendaftaranAsleb.get_solo().dibuka)
        self.assertGreaterEqual(period.pendaftaran_selesai, today)
        self.assertFalse(is_registration_open())

    @patch('apps.pendaftaran_asleb.views.send_branded_email', return_value=1)
    def test_email_pembukaan_memuat_batas_matkul_yang_benar(self, send_email):
        Pengguna.objects.create(
            nama_pengguna='Mahasiswa Penerima Email',
            nim_nik='2401888999',
            email='penerima@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
            is_verified=True,
        )

        self.assertEqual(notify_pendaftaran_dibuka(), 1)
        self.assertEqual(
            send_email.call_args.kwargs['note'],
            'Setiap mahasiswa dapat memilih maksimal 3 matkul dalam satu periode.',
        )

    def test_buka_pendaftaran_menolak_periode_yang_sudah_diakhiri(self):
        today = timezone.localdate()
        period = PeriodeAsleb.get_for_date(today)
        period.selesai = today - timedelta(days=1)
        period.pendaftaran_mulai = today
        period.pendaftaran_selesai = today - timedelta(days=1)
        period.diakhiri_pada = timezone.now()
        period.diakhiri_oleh = self.laboran
        period.save(update_fields=[
            'selesai', 'pendaftaran_mulai', 'pendaftaran_selesai',
            'diakhiri_pada', 'diakhiri_oleh', 'diperbarui_pada',
        ])
        PengaturanPendaftaranAsleb.objects.filter(pk=1).update(dibuka=True)

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_toggle_status'))

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        period.refresh_from_db()
        self.assertIsNotNone(period.diakhiri_pada)
        self.assertLess(period.selesai, today)
        self.assertEqual(period.pendaftaran_mulai, today)
        self.assertLess(period.pendaftaran_selesai, today)
        self.assertFalse(is_registration_open())

    def test_public_form_ditutup_jika_pendaftaran_belum_dibuka(self):
        self.client.session.flush()

        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_public'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pendaftaran sedang ditutup')

    def test_public_form_mengarahkan_ke_login_jika_belum_login(self):
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        self.client.session.flush()

        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_public'))

        self.assertRedirects(response, reverse('pengguna:login'))

    def test_qr_pendaftaran_dibuat_lokal_oleh_django(self):
        response = self.client.get(reverse('pendaftaran_asleb:registration_qr'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertGreater(len(response.content), 100)

    def test_public_form_mahasiswa_memakai_sidebar_dan_identitas_akun(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
            is_verified=True,
            foto=SimpleUploadedFile('siti.jpg', b'foto siti', content_type='image/jpeg'),
        )
        PengalamanPengguna.objects.create(
            pengguna=mahasiswa,
            jabatan='Anggota Himpunan',
            organisasi='Universitas Trisakti',
            tanggal_mulai=date(2025, 1, 1),
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_public'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Data akun otomatis digunakan untuk pendaftaran Anda.')
        self.assertContains(response, 'Peminjaman Alat')
        self.assertContains(response, 'Jadwal Praktikum')
        self.assertContains(response, 'Ruangan')
        self.assertNotContains(response, f'href="{reverse("inventaris:barang_list")}"')
        self.assertNotContains(response, f'href="{reverse("pendaftaran_asleb:pendaftaran_list")}"')
        self.assertNotContains(response, 'name="nama" type="text"')
        self.assertNotContains(response, 'name="nim" type="text"')
        self.assertNotContains(response, 'name="no_hp" type="text"')
        self.assertNotContains(response, 'name="email" type="email"')
        self.assertNotContains(response, 'name="program_studi" type="text"')
        self.assertContains(response, 'aslab-registration-page')
        self.assertContains(response, 'aslab-registration-steps')
        self.assertContains(response, 'aslab-registration-actions')
        self.assertContains(response, '@media (max-width: 640px)')
        self.assertContains(response, 'data-transcript-loading data-viewport-modal')
        self.assertContains(response, "document.querySelectorAll('[data-viewport-modal]')")

        transkrip_path = default_storage.save(
            'pendaftaran_asleb/transkrip_tmp/test-transkrip.pdf',
            ContentFile(b'transkrip'),
        )
        session = self.client.session
        session[WIZARD_SESSION_KEY] = {
            'step': 'berkas',
            'owner_pengguna_id': mahasiswa.pk,
            'matkul_id': self.matkul.pk,
            'transkrip_path': transkrip_path,
            'transkrip_name': 'test-transkrip.pdf',
            'nilai_transkrip': 'A',
            'nilai_lolos': True,
            'nim_terverifikasi': True,
        }
        session.save()

        post_response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_public'), {
            'semester': 4,
            'matkul': self.matkul.pk,
            'metode_rekening': 'bni',
            'rekening': '123456789',
            'nama_pemilik_rekening': 'Mahasiswa Pendaftar',
            'alasan': 'Ingin membantu praktikum.',
            'signature_data': make_signature_data(),
            'pernyataan_data': 'on',
            'pernyataan_kesanggupan': 'on',
        })

        self.assertRedirects(post_response, reverse('pendaftaran_asleb:pendaftaran_success'))
        pendaftaran = PendaftaranAsleb.objects.get(nim=mahasiswa.nim_nik)
        self.assertEqual(pendaftaran.nama, mahasiswa.nama_pengguna)
        self.assertEqual(pendaftaran.no_hp, mahasiswa.no_hp)
        self.assertEqual(pendaftaran.email, mahasiswa.email)
        self.assertEqual(pendaftaran.program_studi, mahasiswa.prodi)
        self.assertTrue(pendaftaran.tanda_tangan)
        self.assertTrue(pendaftaran.cv.name.endswith('.pdf'))

    def test_public_form_langsung_mengarahkan_ke_profil_jika_data_belum_lengkap(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Profil Belum Lengkap',
            nim_nik='2201003',
            email='belum-lengkap@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111112',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_public'))

        self.assertRedirects(response, reverse('pengguna:detail', args=[mahasiswa.pk]))
        self.assertFalse(PendaftaranAsleb.objects.filter(nim=mahasiswa.nim_nik).exists())

    def test_pilih_matkul_ditolak_jika_profil_belum_lengkap(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Tanpa CV',
            nim_nik='0642201099',
            email='tanpacv@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111199',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'matkul': self.matkul.pk},
        )

        self.assertRedirects(response, reverse('pengguna:detail', args=[mahasiswa.pk]))

    def test_transkrip_dengan_nim_akun_dapat_lanjut(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201040')
        self.start_transcript_step(mahasiswa)
        transcript = SimpleUploadedFile(
            'transkrip.txt',
            b'NIM: 0642201040\nStruktur Data dan Algoritma 3 A',
            content_type='text/plain',
        )

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'transkrip': transcript},
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        wizard = self.client.session[WIZARD_SESSION_KEY]
        self.assertEqual(wizard['step'], 'berkas')
        self.assertTrue(wizard['nim_terverifikasi'])
        self.assertEqual(wizard['nilai_transkrip'], 'A')

    def test_transkrip_dengan_nim_berbeda_tidak_dapat_lanjut(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201041')
        self.start_transcript_step(mahasiswa)
        transcript = SimpleUploadedFile(
            'transkrip.txt',
            b'NIM: 0642209999\nStruktur Data dan Algoritma 3 A',
            content_type='text/plain',
        )

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'transkrip': transcript},
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        wizard = self.client.session[WIZARD_SESSION_KEY]
        self.assertEqual(wizard['step'], 'transkrip')
        self.assertFalse(wizard['nim_terverifikasi'])
        self.assertFalse(wizard.get('transkrip_path'))

    def test_transkrip_nilai_c_tidak_dapat_lanjut(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201042')
        self.start_transcript_step(mahasiswa)
        transcript = SimpleUploadedFile(
            'transkrip-c.txt',
            b'NIM: 0642201042\nStruktur Data dan Algoritma 3 C',
            content_type='text/plain',
        )

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'transkrip': transcript},
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        wizard = self.client.session[WIZARD_SESSION_KEY]
        self.assertEqual(wizard['step'], 'transkrip')
        self.assertFalse(wizard['nilai_lolos'])

    def test_bisa_kembali_sebelum_upload_transkrip(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201043')
        self.start_transcript_step(mahasiswa)

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'action': 'back'},
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        self.assertEqual(self.client.session[WIZARD_SESSION_KEY]['step'], 'matkul')

    def test_tahap_pendaftaran_direset_saat_akun_mahasiswa_berganti(self):
        mahasiswa_a = self.create_mahasiswa_dengan_cv('0642201045')
        transkrip_path = default_storage.save(
            'pendaftaran_asleb/transkrip_tmp/akun-a.pdf',
            ContentFile(b'transkrip akun A'),
        )
        session = self.client.session
        session[WIZARD_SESSION_KEY] = {
            'step': 'transkrip',
            'owner_pengguna_id': mahasiswa_a.pk,
            'matkul_id': self.matkul.pk,
            'transkrip_path': transkrip_path,
        }
        session.save()

        mahasiswa_b = self.create_mahasiswa_dengan_cv('0642201046')
        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_public'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['step'], 'matkul')
        wizard = self.client.session[WIZARD_SESSION_KEY]
        self.assertEqual(wizard['owner_pengguna_id'], mahasiswa_b.pk)
        self.assertNotIn('matkul_id', wizard)
        self.assertFalse(default_storage.exists(transkrip_path))

    def test_tahap_berkas_bisa_kembali_tanpa_mengisi_form(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201044')
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session[WIZARD_SESSION_KEY] = {
            'step': 'berkas',
            'owner_pengguna_id': mahasiswa.pk,
            'matkul_id': self.matkul.pk,
            'transkrip_path': 'pendaftaran_asleb/transkrip_tmp/contoh.pdf',
            'nilai_transkrip': 'A',
            'nilai_lolos': True,
            'nim_terverifikasi': True,
        }
        session.save()

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'action': 'back'},
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        self.assertEqual(self.client.session[WIZARD_SESSION_KEY]['step'], 'transkrip')

    def test_transkrip_pdf_rusak_tetap_dibaca_dengan_fallback_pdfium(self):
        transcript = SimpleUploadedFile(
            'transkrip.pdf',
            b'not-a-valid-pdf-stream',
            content_type='application/pdf',
        )

        text_page = MagicMock()
        text_page.get_text_range.return_value = (
            'NIM: 0642201040\n'
            'Struktur Data dan Algoritma 3 A\n'
        )
        page = MagicMock()
        page.get_textpage.return_value = text_page
        document = MagicMock()
        document.__iter__.return_value = iter([page])

        with patch('pypdf.PdfReader', side_effect=Exception('broken pdf')):
            with patch.dict('sys.modules', {'pypdfium2': SimpleNamespace(PdfDocument=lambda *_args, **_kwargs: document)}):
                grade, nim_matches = analyze_transcript(
                    transcript,
                    self.matkul,
                    expected_nim='0642201040',
                )

        self.assertEqual(grade, 'A')
        self.assertTrue(nim_matches)

    def create_mahasiswa_dengan_cv(self, nim):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna=f'Mahasiswa {nim}',
            nim_nik=nim,
            email=f'{nim}@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111188',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
            foto=SimpleUploadedFile(f'foto-{nim}.jpg', b'foto', content_type='image/jpeg'),
        )
        PengalamanPengguna.objects.create(
            pengguna=mahasiswa,
            jabatan='Anggota Organisasi',
            organisasi='Universitas Trisakti',
            tanggal_mulai=date(2025, 1, 1),
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()
        return mahasiswa

    def start_transcript_step(self, mahasiswa):
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session[WIZARD_SESSION_KEY] = {
            'step': 'transkrip',
            'owner_pengguna_id': mahasiswa.pk,
            'matkul_id': self.matkul.pk,
        }
        session.save()

    def test_mahasiswa_boleh_memilih_tiga_matkul_tanpa_melihat_level(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('064102500007')
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        courses = [MataKuliahAsleb.objects.create(
            kode=f'PILIH-3-{number}', nama=f'Pilihan {number}',
            dosen='Dosen', kelas='TIF-01',
        ) for number in range(4)]
        for course in courses[:2]:
            PendaftaranAsleb.objects.create(
                nama=mahasiswa.nama_pengguna, nim=mahasiswa.nim_nik,
                no_hp=mahasiswa.no_hp, email=mahasiswa.email,
                program_studi=mahasiswa.prodi, semester=3,
                matkul=course, periode=period,
            )

        third = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'matkul': courses[2].pk},
        )
        self.assertEqual(third.status_code, 302)
        self.assertEqual(self.client.session[WIZARD_SESSION_KEY]['step'], 'transkrip')

        PendaftaranAsleb.objects.create(
            nama=mahasiswa.nama_pengguna, nim=mahasiswa.nim_nik,
            no_hp=mahasiswa.no_hp, email=mahasiswa.email,
            program_studi=mahasiswa.prodi, semester=3,
            matkul=courses[2], periode=period,
        )
        session = self.client.session
        session.pop(WIZARD_SESSION_KEY, None)
        session.save()
        fourth = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_public'),
            {'matkul': courses[3].pk},
        )
        self.assertEqual(fourth.status_code, 302)
        self.assertEqual(fourth.url, reverse('pendaftaran_asleb:pendaftaran_success'))
        self.assertNotEqual(self.client.session[WIZARD_SESSION_KEY].get('matkul_id'), courses[3].pk)

    def test_public_form_semester_hanya_satu_sampai_delapan(self):
        form = PendaftaranAslebPublicForm(data={
            'nama': 'Andi',
            'nim': '2201003',
            'no_hp': '081111111112',
            'email': 'andi@std.trisakti.ac.id',
            'program_studi': 'Informatika',
            'semester': 0,
            'matkul': self.matkul.pk,
            'metode_rekening': 'dana',
            'rekening': '081111111112',
            'signature_data': make_signature_data(),
        })

        self.assertFalse(form.is_valid())
        self.assertIn('semester', form.errors)
        self.assertIn((2, 'Semester 2'), PublicBerkasPendaftaranForm.SEMESTER_CHOICES)

    def test_pendaftaran_form_save_assigns_current_periode(self):
        form = PendaftaranAslebForm(data={
            'nama': 'Andi Saputra',
            'nim': '2201010',
            'no_hp': '081111111120',
            'email': 'andi.saputra@std.trisakti.ac.id',
            'program_studi': 'Informatika',
            'semester': 4,
            'matkul': self.matkul.pk,
            'metode_rekening': 'dana',
            'rekening': '081111111120',
            'nama_pemilik_rekening': 'Andi Saputra',
            'nilai_transkrip': 'A',
            'alasan': 'Ingin membantu kegiatan praktikum.',
            'status': 'diajukan',
        })

        self.assertTrue(form.is_valid(), form.errors)
        pendaftaran = form.save()

        self.assertEqual(pendaftaran.periode, PeriodeAsleb.get_for_date(timezone.localdate()))

    def test_public_form_mendeteksi_nilai_transkrip(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Dian Putri',
            nim_nik='2201004',
            email='dian@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111113',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
            is_verified=True,
        )
        transcript = SimpleUploadedFile(
            'transkrip-nilai-a.txt',
            b'Mata kuliah Struktur Data dan Algoritma\nNilai: A',
            content_type='text/plain',
        )
        form = PendaftaranAslebPublicForm(
            data={
                'semester': 4,
                'matkul': self.matkul.pk,
                'metode_rekening': 'ovo',
                'rekening': '081111111113',
                'signature_data': make_signature_data(),
            },
            files={'transkrip': transcript},
            current_pengguna=mahasiswa,
        )

        self.assertTrue(form.is_valid(), form.errors)
        pendaftaran = form.save()
        self.assertEqual(pendaftaran.nilai_transkrip, 'A')
        self.assertEqual(pendaftaran.skor_nilai, 3)

    def test_public_form_mendeteksi_nilai_berdasarkan_matkul_dipilih(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Bima Pratama',
            nim_nik='2201006',
            email='bima@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081111111116',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )
        transcript = SimpleUploadedFile(
            'transkrip-multi-matkul.txt',
            (
                b'Pemrograman Web 3 A\n'
                b'Struktur Data dan Algoritma 3 C\n'
                b'Jaringan Komputer 3 B\n'
            ),
            content_type='text/plain',
        )
        form = PendaftaranAslebPublicForm(
            data={
                'semester': 4,
                'matkul': self.matkul.pk,
                'metode_rekening': 'ovo',
                'rekening': '081111111116',
                'signature_data': make_signature_data(),
            },
            files={'transkrip': transcript},
            current_pengguna=mahasiswa,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('transkrip', form.errors)

    def test_extract_grade_menormalkan_nilai_plus_minus(self):
        transcript = SimpleUploadedFile(
            'transkrip-plus-minus.txt',
            b'Struktur Data dan Algoritma 3 B+\nMachine Learning 3 C+\n',
            content_type='text/plain',
        )

        detected_grade = extract_grade_from_transcript(transcript, self.matkul)

        self.assertEqual(detected_grade, 'B')

    def test_extract_grade_memakai_kode_mk_transkrip(self):
        matkul = MataKuliahAsleb.objects.create(
            kode='KODE_TRANSKRIP_TEST',
            kode_mk='IKS6404',
            nama='Nama Lokal Tidak Sama',
            sks=4,
            dosen='Dosen Test',
            kelas='TIF-01',
        )
        transcript = SimpleUploadedFile(
            'transkrip-kode-mk.txt',
            (
                b'Pemrograman Berorientasi Objek\n'
                b'Object Oriented Programming\n'
                b'IKS6404 4.00 A 4.00 16.00\n'
            ),
            content_type='text/plain',
        )

        detected_grade = extract_grade_from_transcript(transcript, matkul)

        self.assertEqual(detected_grade, 'A')

    def test_padanan_keamanan_komputasi_hanya_untuk_keamanan_informasi(self):
        matkul = MataKuliahAsleb.objects.create(
            kode='KI_TIF02_ADRIAN_TEST', kode_mk='IKH6323',
            nama='Keamanan Informasi', dosen='Dosen Keamanan', kelas='TIF-02',
        )
        transcript = SimpleUploadedFile(
            'transkrip-keamanan.txt',
            b'NIM: 1234567890\nKeamanan Komputasi\nISC6301 3.00 A 4.00 12.00\n',
            content_type='text/plain',
        )

        grade, nim_matches = analyze_transcript(transcript, matkul, '1234567890')

        self.assertEqual(grade, 'A')
        self.assertTrue(nim_matches)
        transcript.seek(0)
        self.assertIsNone(find_grade_for_course(extract_transcript_text(transcript), self.matkul))

    def test_public_form_wajib_tanda_tangan(self):
        form = PendaftaranAslebPublicForm(data={
            'nama': 'Andi',
            'nim': '2201005',
            'no_hp': '081111111114',
            'email': 'andi@std.trisakti.ac.id',
            'program_studi': 'Informatika',
            'semester': 4,
            'matkul': self.matkul.pk,
            'metode_rekening': 'dana',
            'rekening': '081111111114',
        })

        self.assertFalse(form.is_valid())
        self.assertIn('signature_data', form.errors)

    def test_tahap_berkas_wajib_menyetujui_pernyataan_data(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201045')
        form = PublicBerkasPendaftaranForm(
            data={
                'semester': 4,
                'metode_rekening': 'bni',
                'rekening': '1234567890',
                'signature_data': make_signature_data(),
                'pernyataan_kesanggupan': 'on',
            },
            current_pengguna=mahasiswa,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('pernyataan_data', form.errors)
        self.assertIn(
            'Anda wajib memverifikasi dan menyetujui pernyataan data sebelum mengirim pendaftaran.',
            form.errors['pernyataan_data'],
        )

    def test_tahap_berkas_wajib_menyetujui_pernyataan_kesanggupan(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201047')
        form = PublicBerkasPendaftaranForm(
            data={
                'semester': 4,
                'metode_rekening': 'bni',
                'rekening': '1234567890',
                'signature_data': make_signature_data(),
                'pernyataan_data': 'on',
            },
            current_pengguna=mahasiswa,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('pernyataan_kesanggupan', form.errors)
        self.assertIn(
            'Anda wajib menyetujui pernyataan kesanggupan menjalankan tugas asisten laboratorium.',
            form.errors['pernyataan_kesanggupan'],
        )

    def test_tahap_berkas_checkbox_pernyataan_memakai_style_verifikasi_data(self):
        mahasiswa = self.create_mahasiswa_dengan_cv('0642201046')
        self.start_transcript_step(mahasiswa)
        session = self.client.session
        wizard = session[WIZARD_SESSION_KEY]
        wizard.update({
            'step': 'berkas',
            'transkrip_path': 'pendaftaran_asleb/transkrip_tmp/contoh.pdf',
            'nilai_transkrip': 'A',
            'nilai_lolos': True,
            'nim_terverifikasi': True,
        })
        session[WIZARD_SESSION_KEY] = wizard
        session.save()

        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_public'))
        parser = ClassTokenHTMLParser()
        parser.feed(response.content.decode(response.charset))

        self.assertContains(response, 'registration-check-card')
        self.assertTrue(parser.has_class('label', 'registration-check-label'))
        self.assertTrue(parser.has_class('input', 'registration-check-input'))
        self.assertContains(response, 'Verifikasi dan Pernyataan Data')
        self.assertContains(response, 'Pernyataan Kesanggupan Tugas')
        self.assertContains(response, 'bersedia menjalankan tugas dan kewajiban sebagai Asisten Laboratorium')
        self.assertContains(response, 'Saya menyatakan bahwa seluruh data, dokumen, informasi rekening, dan tanda tangan yang saya kirimkan adalah benar')
        self.assertContains(response, 'accent-color: #0f766e;')
        self.assertContains(response, 'box-shadow: 0 0 0 4px rgba(15, 118, 110, 0.14) !important;')

    def test_rekening_bni_hanya_angka_dan_bank_lain_menerima_nama_bank(self):
        bni_form = RekeningPendaftaranForm(data={
            'metode_rekening': 'bni', 'rekening': 'BNI 12345', 'nama_pemilik_rekening': 'Rizki Pratama',
        }, instance=self.pendaftaran)
        bank_lain_form = RekeningPendaftaranForm(data={
            'metode_rekening': 'bank_lain', 'rekening': 'BCA 12345', 'nama_pemilik_rekening': 'Rizki Pratama',
        }, instance=self.pendaftaran)

        self.assertFalse(bni_form.is_valid())
        self.assertIn('rekening', bni_form.errors)
        self.assertTrue(bank_lain_form.is_valid(), bank_lain_form.errors)

    def test_mahasiswa_dapat_edit_metode_rekening_milik_sendiri(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Rizki Pratama', nim_nik=self.pendaftaran.nim,
            email='rizki@std.trisakti.ac.id', password='rahasia123', no_hp='081234567891',
            alamat='Jakarta', fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='mahasiswa', is_verified=True,
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.post(reverse('pendaftaran_asleb:rekening_update', args=[self.pendaftaran.pk]), {
            'metode_rekening': 'bank_lain',
            'rekening': 'Mandiri 99887766',
            'nama_pemilik_rekening': 'Rizki Pratama',
        })

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_success'))
        self.pendaftaran.refresh_from_db()
        self.assertEqual(self.pendaftaran.metode_rekening, 'bank_lain')
        self.assertEqual(self.pendaftaran.nama_pemilik_rekening, 'Rizki Pratama')

    def test_laboran_wajib_password_benar_untuk_mengakhiri_periode(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate())

        response = self.client.post(reverse('pendaftaran_asleb:periode_end', args=[period.pk]), {
            'password': 'password-salah',
            'konfirmasi': 'on',
        })

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        period.refresh_from_db()
        self.assertIsNone(period.diakhiri_pada)

    def test_laboran_dapat_mengatur_tanggal_masa_tugas_manual(self):
        today = timezone.localdate()
        period = PeriodeAsleb.get_for_date(today)
        start = today - timedelta(days=1)
        end = today + timedelta(days=45)

        response = self.client.post(
            reverse('pendaftaran_asleb:periode_dates_update', args=[period.pk]),
            {'mulai': start.isoformat(), 'selesai': end.isoformat()},
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        period.refresh_from_db()
        self.assertEqual(period.mulai, start)
        self.assertEqual(period.selesai, end)

    def test_laboran_dapat_mengakhiri_periode_dan_mereset_jadwal_praktikum_asleb(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        akun_asleb = Pengguna.objects.create(
            nama_pengguna='Aslab Akhir Periode', nim_nik='0640020999',
            email='0640020999@std.trisakti.ac.id', password='rahasia123', no_hp='081299999999',
            alamat='Jakarta', fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='asisten_lab', is_verified=True,
        )
        asleb = Asleb.objects.create(
            nama=akun_asleb.nama_pengguna, nim=akun_asleb.nim_nik, no_hp=akun_asleb.no_hp,
            email=akun_asleb.email, program_studi=akun_asleb.prodi, semester=5,
            matkul=str(self.matkul), periode_aktif=period, tanggal_bergabung=period.mulai,
        )
        room, _ = RuanganLab.objects.get_or_create(
            kode='LAB-PERIODE-TEST', defaults={'nama': 'Lab Periode Test', 'kapasitas': 30}
        )
        jadwal_diajukan = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul), kelas=self.matkul.kelas, ruangan=room,
            pengampu=self.matkul.dosen, hari='senin', waktu_mulai='09:00',
            waktu_selesai='11:00', status=JadwalPraktikum.STATUS_DIAJUKAN,
        )
        jadwal_diterima = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul), kelas=f'{self.matkul.kelas}-B', ruangan=room,
            pengampu=self.matkul.dosen, hari='selasa', waktu_mulai='13:00',
            waktu_selesai='15:00', status=JadwalPraktikum.STATUS_DITERIMA,
        )

        response = self.client.post(reverse('pendaftaran_asleb:periode_end', args=[period.pk]), {
            'password': 'rahasia123',
            'konfirmasi': 'on',
        })

        self.assertRedirects(response, reverse('pendaftaran_asleb:pendaftaran_list'))
        period.refresh_from_db()
        akun_asleb.refresh_from_db()
        asleb.refresh_from_db()
        self.assertEqual(period.diakhiri_oleh, self.laboran)
        self.assertIsNotNone(period.diakhiri_pada)
        self.assertEqual(akun_asleb.role, 'mahasiswa')
        self.assertEqual(asleb.status, 'nonaktif')
        archive = self.client.get(reverse('asleb:asleb_list'))
        self.assertContains(archive, period.nama)
        self.assertContains(archive, akun_asleb.nama_pengguna)
        self.assertTrue(JadwalPraktikum.objects.filter(pk=jadwal_diajukan.pk).exists())
        self.assertTrue(JadwalPraktikum.objects.filter(pk=jadwal_diterima.pk).exists())

    def test_laboran_mengakhiri_periode_tetap_menampilkan_honor_belum_dibayar(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        akun_asleb = Pengguna.objects.create(
            nama_pengguna='Aslab Honor Periode', nim_nik='0640020888',
            email='0640020888@std.trisakti.ac.id', password='rahasia123', no_hp='081288888888',
            alamat='Jakarta', fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='asisten_lab', is_verified=True,
        )
        asleb = Asleb.objects.create(
            nama=akun_asleb.nama_pengguna, nim=akun_asleb.nim_nik, no_hp=akun_asleb.no_hp,
            email=akun_asleb.email, program_studi=akun_asleb.prodi, semester=5,
            matkul=str(self.matkul), periode_aktif=period, tanggal_bergabung=period.mulai,
        )
        HonorAsleb.objects.create(
            asleb=asleb,
            bulan=timezone.localdate().replace(day=1),
            total_pertemuan=3,
            status='diproses',
            assigned_laboran=self.laboran,
        )

        before_response = self.client.get(reverse('asleb:honor_list'), {
            'bulan': timezone.localdate().replace(day=1).strftime('%Y-%m'),
        })
        self.assertContains(before_response, 'Aslab Honor Periode')

        self.client.post(reverse('pendaftaran_asleb:periode_end', args=[period.pk]), {
            'password': 'rahasia123',
            'konfirmasi': 'on',
        })

        after_response = self.client.get(reverse('asleb:honor_list'), {
            'bulan': timezone.localdate().replace(day=1).strftime('%Y-%m'),
        })
        self.assertContains(after_response, 'Aslab Honor Periode')
        self.assertContains(after_response, 'pembayaran masih menunggu bukti transfer')

    def test_laboran_mengakhiri_periode_mengarsipkan_honor_tanpa_memalsukan_pembayaran(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        akun_asleb = Pengguna.objects.create(
            nama_pengguna='Aslab Arsip Honor', nim_nik='0640020777',
            email='0640020777@std.trisakti.ac.id', password='rahasia123', no_hp='081277777777',
            alamat='Jakarta', fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='asisten_lab', is_verified=True,
        )
        asleb = Asleb.objects.create(
            nama=akun_asleb.nama_pengguna, nim=akun_asleb.nim_nik, no_hp=akun_asleb.no_hp,
            email=akun_asleb.email, program_studi=akun_asleb.prodi, semester=5,
            matkul=str(self.matkul), periode_aktif=period, tanggal_bergabung=period.mulai,
        )
        honor = HonorAsleb.objects.create(
            asleb=asleb,
            bulan=timezone.localdate().replace(day=1),
            total_pertemuan=3,
            status='diproses',
            assigned_laboran=self.laboran,
        )

        self.client.post(reverse('pendaftaran_asleb:periode_end', args=[period.pk]), {
            'password': 'rahasia123',
            'konfirmasi': 'on',
        })

        honor.refresh_from_db()
        self.assertEqual(honor.status, 'diproses')
        self.assertIsNone(honor.tanggal_transfer)
        self.assertEqual(honor.pic_transfer, '')
        self.assertIsNotNone(honor.diarsipkan_pada)
        self.assertIn('pembayaran tetap menunggu konfirmasi dan bukti transfer', honor.keterangan)

    def test_admin_tidak_dapat_mengakhiri_periode_asleb(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        admin = Pengguna.objects.create(
            nama_pengguna='Admin Sistem', nim_nik='ADM-PERIODE',
            email='admin-periode@trisakti.ac.id', password='rahasia123', no_hp='081288888888',
            alamat='Jakarta', fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role='admin', is_verified=True,
        )
        session = self.client.session
        session['pengguna_id'] = admin.pk
        session.save()

        self.client.post(reverse('pendaftaran_asleb:periode_end', args=[period.pk]), {
            'password': 'rahasia123', 'konfirmasi': 'on',
        })

        period.refresh_from_db()
        self.assertIsNone(period.diakhiri_pada)

    def test_pendaftaran_search_filters_data(self):
        response = self.client.get(reverse('pendaftaran_asleb:pendaftaran_list'), {'q': 'SDA'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rizki Pratama')

    def test_matkul_list_page_loads(self):
        response = self.client.get(reverse('pendaftaran_asleb:matkul_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kelola Matkul Aslab')
        self.assertContains(response, 'Struktur Data dan Algoritma')
        self.assertContains(response, 'data-matkul-search')
        self.assertContains(response, 'data-matkul-class')
        self.assertContains(response, 'data-matkul-status')
        self.assertContains(response, 'data-matkul-row')
        self.assertContains(response, "row.classList.toggle('hidden', !matches)")
        self.assertContains(response, 'data-matkul-status-form')

    def test_matkul_status_bisa_diubah_langsung(self):
        url = reverse('pendaftaran_asleb:matkul_status', args=[self.matkul.pk])
        response = self.client.post(url, {'aktif': '0'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'aktif': False})
        self.matkul.refresh_from_db()
        self.assertFalse(self.matkul.aktif)

        response = self.client.post(url, {'aktif': '1'})
        self.assertEqual(response.json(), {'aktif': True})
        self.matkul.refresh_from_db()
        self.assertTrue(self.matkul.aktif)

    def test_matkul_status_menolak_input_tidak_valid_dan_get(self):
        url = reverse('pendaftaran_asleb:matkul_status', args=[self.matkul.pk])
        self.assertEqual(self.client.post(url, {'aktif': 'ya'}).status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.matkul.refresh_from_db()
        self.assertTrue(self.matkul.aktif)

    def test_edit_matkul_menyinkronkan_label_dan_kelas_jadwal_kalender(self):
        room = RuanganLab.objects.create(kode='LAB-MATKUL-SYNC', nama='Lab Sinkronisasi')
        old_label = str(self.matkul)
        schedule = JadwalPraktikum.objects.create(
            mata_kuliah=old_label, kelas=self.matkul.kelas, pengampu=self.matkul.dosen,
            ruangan=room, hari='senin', waktu_mulai='10:00', waktu_selesai='12:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        other_schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Mata Kuliah Lain - Dosen Lain - TIF-02', kelas='TIF-02',
            pengampu='Dosen Lain', ruangan=room, hari='selasa',
            waktu_mulai='10:00', waktu_selesai='12:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )

        response = self.client.post(reverse('pendaftaran_asleb:matkul_update', args=[self.matkul.pk]), {
            'kode': self.matkul.kode, 'kode_mk': self.matkul.kode_mk,
            'nama': self.matkul.nama, 'sks': self.matkul.sks,
            'dosen': self.matkul.dosen, 'kelas': 'TIF-01-BARU',
            'laboratorium': self.laboratorium.pk,
            'maksimal_aslab': self.matkul.maksimal_aslab, 'aktif': 'on',
        })

        self.assertEqual(response.status_code, 302)
        schedule.refresh_from_db()
        other_schedule.refresh_from_db()
        self.matkul.refresh_from_db()
        self.assertEqual(schedule.mata_kuliah, str(self.matkul))
        self.assertEqual(schedule.kelas, 'TIF-01-BARU')
        self.assertEqual(other_schedule.kelas, 'TIF-02')

    def test_matkul_bisa_ditambahkan(self):
        response = self.client.post(reverse('pendaftaran_asleb:matkul_create'), {
            'kode': 'TEST_MATKUL_TIF01',
            'nama': 'Testing Mata Kuliah',
            'dosen': 'Dosen Penguji',
            'kelas': 'TIF-01',
            'laboratorium': self.laboratorium.pk,
            'maksimal_aslab': 2,
            'aktif': 'on',
        })

        self.assertEqual(response.status_code, 302)
        matkul = MataKuliahAsleb.objects.get(kode='TEST_MATKUL_TIF01')
        self.assertEqual(matkul.maksimal_aslab, 2)
        self.assertEqual(matkul.kapasitas_diatur_oleh, self.laboran)

    def test_matkul_bisa_dihapus(self):
        matkul = MataKuliahAsleb.objects.create(
            kode='TEST_DELETE_TIF01',
            nama='Matkul Hapus',
            dosen='Dosen Hapus',
            kelas='TIF-01',
        )

        response = self.client.post(reverse('pendaftaran_asleb:matkul_delete', args=[matkul.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MataKuliahAsleb.objects.filter(pk=matkul.pk).exists())

    def test_matkul_dengan_data_terkait_dihapus_beserta_datanya(self):
        matkul_id = self.matkul.pk
        pendaftaran_id = self.pendaftaran.pk

        response = self.client.post(
            reverse('pendaftaran_asleb:matkul_delete', args=[matkul_id])
        )

        self.assertRedirects(response, reverse('pendaftaran_asleb:matkul_list'))
        self.assertFalse(MataKuliahAsleb.objects.filter(pk=matkul_id).exists())
        self.assertFalse(PendaftaranAsleb.objects.filter(pk=pendaftaran_id).exists())

    def test_terima_pendaftaran_hanya_menandai_diterima(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('pendaftaran_asleb:pendaftaran_accept', args=[self.pendaftaran.pk])
            )

        self.assertEqual(response.status_code, 302)
        self.pendaftaran.refresh_from_db()
        self.assertEqual(self.pendaftaran.status, 'diterima')
        self.assertFalse(Asleb.objects.filter(nim='2401001').exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Pendaftaran Aslab Diterima', mail.outbox[0].subject)

    def test_tolak_pendaftaran_mengirim_email_status(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('pendaftaran_asleb:pendaftaran_reject', args=[self.pendaftaran.pk])
            )

        self.assertEqual(response.status_code, 302)
        self.pendaftaran.refresh_from_db()
        self.assertEqual(self.pendaftaran.status, 'ditolak')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Pendaftaran Aslab Ditolak', mail.outbox[0].subject)

    def test_terima_pendaftaran_tidak_langsung_mengubah_role_mahasiswa(self):
        pengguna = Pengguna.objects.create(
            nama_pengguna='Rizki Pratama',
            nim_nik='2401001',
            email='rizki@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567891',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Rekayasa Perangkat Lunak',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_accept', args=[self.pendaftaran.pk])
        )

        self.assertEqual(response.status_code, 302)
        pengguna.refresh_from_db()
        self.assertEqual(pengguna.role, 'mahasiswa')
        self.assertFalse(Asleb.objects.filter(nim='2401001').exists())

    def test_generate_semua_diterima_masuk_ke_data_asleb(self):
        pengguna = Pengguna.objects.create(
            nama_pengguna='Rizki Pratama',
            nim_nik='2401001',
            email='rizki@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567891',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Rekayasa Perangkat Lunak',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['status'])

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertEqual(response.status_code, 302)
        pengguna.refresh_from_db()
        self.assertFalse(PendaftaranAsleb.objects.filter(pk=self.pendaftaran.pk).exists())
        self.assertEqual(pengguna.role, 'asisten_lab')
        self.assertTrue(Asleb.objects.filter(nim='2401001', nama='Rizki Pratama').exists())
        self.assertTrue(RiwayatAsleb.objects.filter(
            nim='2401001',
            matkul=self.matkul,
            source_pendaftaran_id=self.pendaftaran.pk,
        ).exists())

    def test_generate_membersihkan_diterima_dan_ditolak_tanpa_memindahkan_yang_ditolak(self):
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['status'])
        rejected = PendaftaranAsleb.objects.create(
            nama='Calon Ditolak', nim='2401002', no_hp='081234567892',
            email='ditolak@std.trisakti.ac.id', program_studi='Informatika', semester=4,
            matkul=self.matkul, status='ditolak',
        )

        response = self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(PendaftaranAsleb.objects.filter(pk__in=[self.pendaftaran.pk, rejected.pk]).exists())
        self.assertTrue(Asleb.objects.filter(nim=self.pendaftaran.nim).exists())
        self.assertFalse(Asleb.objects.filter(nim=rejected.nim).exists())
        self.assertFalse(RiwayatAsleb.objects.filter(nim=rejected.nim).exists())

    def test_generate_tidak_membuat_asleb_duplikat(self):
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['status'])
        Asleb.objects.create(
            nama='Nama Lama', nim=self.pendaftaran.nim, no_hp='080000000000',
            email='lama@example.com', program_studi='Informatika', semester=3,
            matkul='Matkul Lama', tanggal_bergabung=timezone.localdate(),
        )

        self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertEqual(Asleb.objects.filter(nim=self.pendaftaran.nim).count(), 1)
        self.assertEqual(Asleb.objects.get(nim=self.pendaftaran.nim).nama, self.pendaftaran.nama)

    def test_generate_dibatalkan_jika_masih_ada_status_diajukan(self):
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['status'])
        pending = PendaftaranAsleb.objects.create(
            nama='Masih Diseleksi', nim='2401003', no_hp='081234567893',
            email='seleksi@std.trisakti.ac.id', program_studi='Informatika', semester=4,
            matkul=self.matkul, status='diajukan',
        )

        self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertEqual(PendaftaranAsleb.objects.filter(pk__in=[self.pendaftaran.pk, pending.pk]).count(), 2)
        self.assertFalse(Asleb.objects.filter(nim=self.pendaftaran.nim).exists())
        self.assertFalse(RiwayatAsleb.objects.filter(nim=self.pendaftaran.nim).exists())

    def test_generate_rollback_jika_pembuatan_data_asleb_gagal(self):
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['status'])

        with patch(
            'apps.pendaftaran_asleb.views.create_or_update_asleb_from_pendaftaran',
            side_effect=RuntimeError('simulasi kegagalan'),
        ):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertTrue(PendaftaranAsleb.objects.filter(pk=self.pendaftaran.pk).exists())
        self.assertFalse(Asleb.objects.filter(nim=self.pendaftaran.nim).exists())
        self.assertFalse(RiwayatAsleb.objects.filter(nim=self.pendaftaran.nim).exists())

    def test_generate_tidak_memproses_pendaftaran_periode_masa_depan(self):
        self.pendaftaran.status = 'ditolak'
        self.pendaftaran.save(update_fields=['status'])
        future_period = PeriodeAsleb.objects.create(
            tahun=2027,
            semester=1,
            mulai=date(2027, 1, 1),
            selesai=date(2027, 6, 30),
            pendaftaran_mulai=date(2027, 1, 1),
            pendaftaran_selesai=date(2027, 1, 30),
        )
        future_registration = PendaftaranAsleb.objects.create(
            nama='Pendaftar Masa Depan', nim='2401999', no_hp='081234567899',
            email='masa-depan@std.trisakti.ac.id', program_studi='Informatika', semester=4,
            matkul=self.matkul, periode=future_period, status='diterima',
        )

        self.client.post(reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'))

        self.assertTrue(PendaftaranAsleb.objects.filter(pk=future_registration.pk).exists())
        self.assertFalse(Asleb.objects.filter(nim=future_registration.nim).exists())

    def test_generate_ditolak_setelah_periode_diakhiri(self):
        current_period = PeriodeAsleb.get_for_date(timezone.localdate())
        current_period.diakhiri_pada = timezone.now()
        current_period.selesai = timezone.localdate() - timedelta(days=1)
        current_period.save(update_fields=['diakhiri_pada', 'selesai'])
        self.pendaftaran.periode = current_period
        self.pendaftaran.status = 'diterima'
        self.pendaftaran.save(update_fields=['periode', 'status'])

        response = self.client.post(
            reverse('pendaftaran_asleb:pendaftaran_generate_all_accepted'),
            follow=True,
        )

        self.assertTrue(PendaftaranAsleb.objects.filter(pk=self.pendaftaran.pk).exists())
        self.assertFalse(Asleb.objects.filter(nim=self.pendaftaran.nim).exists())
        self.assertContains(response, 'periode Asisten Lab sudah berakhir')


def make_signature_data():
    return 'data:image/png;base64,' + base64.b64encode(b'signature-bytes' * 80).decode()


class PeriodeAslebTests(TestCase):
    def setUp(self):
        MataKuliahAsleb.objects.get_or_create(
            kode='PERIODE_TEST',
            defaults={'nama': 'Matkul Periode', 'dosen': 'Dosen Test', 'kelas': 'TIF-01'},
        )

    def test_periode_otomatis_dibagi_dua_dalam_setahun(self):
        first = PeriodeAsleb.get_for_date(date(2026, 3, 10))
        second = PeriodeAsleb.get_for_date(date(2026, 9, 10))

        self.assertEqual(first.nama, 'Januari - Juni 2026')
        self.assertEqual(first.selesai, date(2026, 6, 30))
        self.assertEqual(second.nama, 'Juli - Desember 2026')
        self.assertEqual(second.selesai, date(2026, 12, 31))

    def test_jadwal_periode_selesai_dihapus_tanpa_menghapus_periode_berikutnya(self):
        old_period = PeriodeAsleb.get_for_date(date(2025, 3, 10))
        next_period = PeriodeAsleb.get_for_date(date(2025, 9, 10))
        room = RuanganLab.objects.create(nama='Lab Periode', kode='LAB-PERIODE')
        old_schedule = JadwalPraktikum.objects.create(
            periode=old_period, mata_kuliah='Matkul Lama', kelas='TIF-01',
            ruangan=room, pengampu='Dosen', hari='senin',
            waktu_mulai='08:00', waktu_selesai='10:00', status='diterima',
        )
        next_schedule = JadwalPraktikum.objects.create(
            periode=next_period, mata_kuliah='Matkul Baru', kelas='TIF-01',
            ruangan=room, pengampu='Dosen', hari='selasa',
            waktu_mulai='08:00', waktu_selesai='10:00', status='diterima',
        )
        manager = Pengguna.objects.create(
            nama_pengguna='Laboran Periode', nim_nik='1234509876',
            email='laboran-periode@trisakti.ac.id', role='laboran',
        )
        assistant = Asleb.objects.create(
            nama='Asleb Periode', nim='0642201999', no_hp='081200000099',
            program_studi='Informatika', semester=4, matkul='Matkul Lama',
            tanggal_bergabung=old_period.mulai, periode_aktif=old_period,
        )
        permission = IzinAbsensiManualAsleb.objects.create(
            asleb=assistant, jadwal=old_schedule, tanggal_praktikum=date(2025, 3, 10),
            berlaku_sampai=timezone.now() + timedelta(days=1),
            alasan='Susulan', dibuka_oleh=manager,
        )
        attendance = AbsensiAsleb.objects.create(
            asleb=assistant, periode=old_period, jadwal=old_schedule,
            izin_manual=permission, tanggal_praktikum=date(2025, 3, 10), modul=1,
        )
        clockin = AbsensiMasukAsleb.objects.create(
            asleb=assistant, periode=old_period, jadwal=old_schedule,
            tanggal_absensi=date(2025, 3, 10), foto_absensi='arsip/foto.jpg',
        )
        reminder = PengingatAbsensiAsleb.objects.create(
            asleb=assistant, jadwal=old_schedule, tanggal=date(2025, 3, 10), tahap=1,
        )

        sync_expired_asleb_periods(date(2025, 7, 1))

        self.assertFalse(JadwalPraktikum.objects.filter(pk=old_schedule.pk).exists())
        self.assertTrue(JadwalPraktikum.objects.filter(pk=next_schedule.pk).exists())
        for record in (permission, attendance, clockin, reminder):
            record.refresh_from_db()
            self.assertIsNone(record.jadwal_id)

    def test_role_kembali_mahasiswa_setelah_periode_berakhir_dan_riwayat_tetap_ada(self):
        period = PeriodeAsleb.get_for_date(date(2025, 3, 1))
        matkul = MataKuliahAsleb.objects.first()
        pengguna = Pengguna.objects.create(
            nama_pengguna='Aslab Selesai', nim_nik='0642201777', email='selesai@std.trisakti.ac.id',
            password='rahasia123', no_hp='081200000001', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='asisten_lab',
        )
        registration = PendaftaranAsleb.objects.create(
            nama=pengguna.nama_pengguna, nim=pengguna.nim_nik, no_hp=pengguna.no_hp,
            email=pengguna.email, program_studi=pengguna.prodi, semester=4,
            matkul=matkul, periode=period, status='digenerate',
        )
        Asleb.objects.create(
            nama=pengguna.nama_pengguna, nim=pengguna.nim_nik, no_hp=pengguna.no_hp,
            email=pengguna.email, program_studi=pengguna.prodi, semester=4,
            matkul=str(matkul), tanggal_bergabung=period.mulai, periode_aktif=period,
        )

        sync_expired_asleb_periods(date(2025, 7, 1))

        pengguna.refresh_from_db()
        self.assertEqual(pengguna.role, 'mahasiswa')
        self.assertTrue(PendaftaranAsleb.objects.filter(pk=registration.pk).exists())
        self.assertEqual(PengalamanPengguna.objects.filter(pengguna=pengguna, otomatis=True).count(), 1)

    def test_pengalaman_otomatis_asleb_tidak_duplikat_di_bulan_yang_sama(self):
        period = PeriodeAsleb.get_for_date(date(2025, 3, 1))
        matkul = MataKuliahAsleb.objects.first()
        pengguna = Pengguna.objects.create(
            nama_pengguna='Aslab Pengalaman', nim_nik='0642201887', email='pengalaman@std.trisakti.ac.id',
            password='rahasia123', no_hp='081200000003', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='asisten_lab',
        )
        Asleb.objects.create(
            nama=pengguna.nama_pengguna, nim=pengguna.nim_nik, no_hp=pengguna.no_hp,
            email=pengguna.email, program_studi=pengguna.prodi, semester=4,
            matkul=str(matkul), tanggal_bergabung=period.mulai, periode_aktif=period,
        )

        sync_expired_asleb_periods(date(2025, 7, 1))
        sync_expired_asleb_periods(date(2025, 7, 1))

        pengalaman = PengalamanPengguna.objects.filter(pengguna=pengguna, otomatis=True)
        self.assertEqual(pengalaman.count(), 1)
        self.assertIn(str(matkul), pengalaman.first().deskripsi)

    def test_penugasan_slot_kedaluwarsa_menurunkan_role_tanpa_periode_legacy(self):
        period = PeriodeAsleb.get_for_date(date(2025, 3, 1))
        matkul = MataKuliahAsleb.objects.first()
        pengguna = Pengguna.objects.create(
            nama_pengguna='Aslab Slot Selesai', nim_nik='0642201991',
            email='slot-selesai@std.trisakti.ac.id', password='rahasia123',
            no_hp='081200000091', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='asisten_lab',
        )
        asleb = Asleb.objects.create(
            nama=pengguna.nama_pengguna, nim=pengguna.nim_nik, no_hp=pengguna.no_hp,
            email=pengguna.email, program_studi=pengguna.prodi, semester=4,
            matkul=str(matkul), tanggal_bergabung=period.mulai, periode_aktif=None,
        )
        slot = AslabSlot.objects.create(periode=period, matkul=matkul, nomor=1)
        assignment = AslabAssignment.objects.create(
            slot=slot,
            asleb=asleb,
            mulai_pada=period.mulai,
            status=AslabAssignment.STATUS_ACTIVE,
        )

        inactive_count, demoted_count = sync_expired_asleb_periods(date(2025, 7, 1))

        assignment.refresh_from_db()
        asleb.refresh_from_db()
        pengguna.refresh_from_db()
        self.assertEqual((inactive_count, demoted_count), (1, 1))
        self.assertEqual(assignment.status, AslabAssignment.STATUS_COMPLETED)
        self.assertEqual(asleb.status, 'nonaktif')
        self.assertEqual(pengguna.role, 'mahasiswa')
        self.assertTrue(PengalamanPengguna.objects.filter(
            pengguna=pengguna,
            source_key=f'aslab-assignment-experience:{assignment.pk}',
        ).exists())

    def test_sinkronisasi_periode_lama_tidak_menonaktifkan_data_periode_baru(self):
        old_period = PeriodeAsleb.get_for_date(date(2025, 3, 1))
        new_period = PeriodeAsleb.get_for_date(date(2025, 9, 1))
        matkul = MataKuliahAsleb.objects.first()
        old_asleb = Asleb.objects.create(
            nama='Aslab Lama', nim='0642201992', no_hp='081200000092',
            email='lama@std.trisakti.ac.id', program_studi='Informatika', semester=4,
            matkul=str(matkul), tanggal_bergabung=old_period.mulai,
        )
        new_asleb = Asleb.objects.create(
            nama='Aslab Baru', nim='0642201993', no_hp='081200000093',
            email='baru@std.trisakti.ac.id', program_studi='Informatika', semester=4,
            matkul=str(matkul), tanggal_bergabung=new_period.mulai, periode_aktif=new_period,
        )
        old_slot = AslabSlot.objects.create(periode=old_period, matkul=matkul, nomor=1)
        new_slot = AslabSlot.objects.create(periode=new_period, matkul=matkul, nomor=1)
        AslabAssignment.objects.create(
            slot=old_slot, asleb=old_asleb, mulai_pada=old_period.mulai,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        AslabAssignment.objects.create(
            slot=new_slot, asleb=new_asleb, mulai_pada=new_period.mulai,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=matkul, nim='0642202999', nama='Peserta Periode Baru',
        )
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Laporan Periode Baru', matkul=matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=7),
        )

        sync_expired_asleb_periods(date(2025, 7, 1))

        peserta.refresh_from_db()
        tugas.refresh_from_db()
        self.assertTrue(peserta.aktif)
        self.assertTrue(tugas.aktif)

    def test_batas_matkul_junior_satu_dan_senior_dua(self):
        self.assertEqual(get_asleb_experience('0642201888'), ('junior', 1))
        matkul = MataKuliahAsleb.objects.first()
        for year in [2024, 2025, 2026]:
            period = PeriodeAsleb.get_for_date(date(year, 3, 1))
            PendaftaranAsleb.objects.create(
                nama='Aslab Senior', nim='0642201888', no_hp='081200000002',
                email='senior@std.trisakti.ac.id', program_studi='Informatika', semester=6,
                matkul=matkul, periode=period, status='digenerate',
            )

        self.assertEqual(get_asleb_experience('0642201888'), ('senior', 2))

    def test_level_manual_senior_tetap_berlaku_saat_mendaftar_periode_baru(self):
        Asleb.objects.create(
            nama='Aslab Senior Manual',
            nim='0642201999',
            no_hp='081200000099',
            email='senior-manual@std.trisakti.ac.id',
            program_studi='Informatika',
            semester=6,
            tanggal_bergabung=date(2025, 1, 1),
            status='nonaktif',
            level_mode='manual',
            level_manual='senior',
        )

        self.assertEqual(get_asleb_experience('0642201999'), ('senior', 2))
