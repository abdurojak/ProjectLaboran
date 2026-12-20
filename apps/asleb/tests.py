import base64
import shutil
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from unittest import skipUnless
from unittest.mock import patch

from django.core import mail
from django.core import signing
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from reportlab.lib.enums import TA_RIGHT

from apps.pendaftaran_asleb.models import (
    AslabAssignment,
    AslabReplacement,
    AslabSlot,
    MataKuliahAsleb,
    PendaftaranAsleb,
    PeriodeAsleb,
)
from apps.pendaftaran_asleb.services import deactivate_asleb_membership, get_asleb_experience, sync_expired_asleb_periods
from apps.kalender.models import Notifikasi
from apps.pengguna.models import PengalamanPengguna, Pengguna
from apps.pengguna.middleware import PenggunaLoginRequiredMiddleware
from apps.jadwal.models import JadwalPraktikum, PermintaanPerubahanJadwal
from apps.ruangan.models import RuanganLab

from .forms import (
    AbsensiAslebForm,
    ENABLE_CAMERA_LOCATION_CAPTURE,
    TugasLaporanPraktikumForm,
    get_asleb_matkul,
)
from .models import (
    AbsensiAsleb,
    AbsensiMasukAsleb,
    Asleb,
    HasilPraktikumMahasiswa,
    HonorAsleb,
    HonorReassignment,
    IzinAbsensiManualAsleb,
    ModulPraktikum,
    PengaturanAbsensiAsleb,
    PengingatAbsensiAsleb,
    PengumpulanLaporanPraktikum,
    PesertaPraktikum,
    ProgresTugasPraktikum,
    SuratHonorAsleb,
    TugasLaporanPraktikum,
)
from .services import get_asleb_matkul_for_schedule, get_asleb_schedule_queryset
from .qr_attendance import QR_SALT
from .views import (
    get_active_absensi_schedule,
    get_available_absensi_schedules,
    get_praktikum_matkul_queryset,
)
from .surat_honor import (
    LAB_SIGNATURES,
    build_lab_signature,
    build_lampiran_page,
    build_styles,
    classify_laboratorium,
    generate_surat_honor_pdf,
    month_year_label,
)


class AslebViewTests(TestCase):
    def test_input_nilai_tidak_memakai_spinner(self):
        from .forms import HasilPraktikumMahasiswaForm, ReviewLaporanPraktikumForm

        hasil_form = HasilPraktikumMahasiswaForm()
        review_form = ReviewLaporanPraktikumForm()
        for field in ('nilai_realtime', 'nilai_laporan'):
            self.assertEqual(hasil_form.fields[field].widget.input_type, 'text')
            self.assertEqual(hasil_form.fields[field].widget.attrs['inputmode'], 'decimal')
        self.assertEqual(review_form.fields['nilai'].widget.input_type, 'text')
        self.assertEqual(review_form.fields['nilai'].widget.attrs['inputmode'], 'decimal')

    @patch('apps.asleb.views.get_total_honor_attendance_count', return_value=9)
    def test_estimasi_memisahkan_bawaan_dan_batch_tertunda(self, _count):
        from .models import BatchHonor, ItemBatchHonor
        from .paid_honor import honor_estimate
        old = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 10, 1), total_pertemuan=9)
        current = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 11, 1), total_pertemuan=9)
        batch = BatchHonor.objects.create(bulan=current.bulan, laboran=self.pengguna, dana_diterima=49000)
        ItemBatchHonor.objects.create(batch=batch, honor=current, nominal=49000, rincian_jam=[{'source_id': old.pk, 'hours': '7', 'gross': '49000'}])
        estimate = honor_estimate(self.asleb.nim, current.bulan)
        self.assertEqual(estimate['current'] + estimate['carried'], estimate['due'])
        self.assertEqual(estimate['carried'], 63 * current.honor_per_jam)

    def test_catat_transfer_kembali_ke_bulan_dan_penerima_yang_sama(self):
        from .models import BatchHonor, ItemBatchHonor
        honor = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 10, 1), total_pertemuan=1, assigned_laboran=self.pengguna)
        batch = BatchHonor.objects.create(bulan=honor.bulan, laboran=self.pengguna, dana_diterima=49000)
        item = ItemBatchHonor.objects.create(batch=batch, honor=honor, nominal=49000)
        response = self.client.post(reverse('asleb:honor_batch_pay', args=[item.pk]), {})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f"{reverse('asleb:honor_batches')}?bulan=2026-10#transfer-{item.pk}")

    @patch('apps.asleb.views.get_total_honor_attendance_count', return_value=8)
    def test_rekap_menampilkan_transfer_batch_tanpa_form_transfer_ganda(self, _count):
        from .models import BatchHonor, ItemBatchHonor
        honor = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 10, 1), total_pertemuan=8, assigned_laboran=self.pengguna)
        batch = BatchHonor.objects.create(bulan=honor.bulan, laboran=self.pengguna, dana_diterima=196000)
        ItemBatchHonor.objects.create(batch=batch, honor=honor, nominal=196000, tanggal_transfer=date(2026, 10, 15), dibayar_pada=timezone.now(), bukti_transfer='honor_asleb/batch/test.png', rincian_jam=[{'source_id':honor.pk,'hours':'28','gross':'196000'}])
        response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-10'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Transfer batch selesai')
        self.assertContains(response, 'honor_asleb/batch/test.png')
        self.assertNotContains(response, 'data-honor-transfer>')
        paid_response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-10', 'status': 'dibayar'})
        self.assertContains(paid_response, 'Transfer batch selesai')
        honor.refresh_from_db()
        self.assertEqual(honor.status, 'diproses')

    @patch('apps.asleb.views.get_total_honor_attendance_count', return_value=8)
    def test_bawaan_tanpa_batas_jam_dan_tidak_dihitung_ganda(self, _count):
        from .honor_carry import carry_balance, allocate_hours
        from .models import BatchHonor, ItemBatchHonor
        old = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 9, 1), total_pertemuan=3, status='dibayar', tanggal_transfer=date(2026, 10, 1), pic_transfer='Test', bukti_transfer='honor_asleb/test.png')
        current = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 10, 1), total_pertemuan=8)
        balance = carry_balance(current)
        self.assertEqual(balance['carried_hours'], Decimal(35))
        self.assertEqual(balance['scheduled_hours'], Decimal(91))
        self.assertEqual(balance['deferred_hours'], Decimal(0))
        batch = BatchHonor.objects.create(bulan=current.bulan, laboran=self.pengguna, dana_diterima=637000)
        ItemBatchHonor.objects.create(batch=batch, honor=current, nominal=637000, rincian_jam=balance['plan'])
        self.assertEqual(carry_balance(current)['remaining'], 0)
        next_month = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 11, 1), total_pertemuan=8)
        next_balance = carry_balance(next_month)
        self.assertEqual(next_balance['carried_hours'], Decimal(0))
        self.assertEqual(next_balance['scheduled_hours'], Decimal(56))
        self.assertEqual(next_balance['deferred_hours'], Decimal(0))

    @patch('apps.asleb.batch_honor.timezone.localdate', return_value=date(2026, 10, 1))
    @patch('apps.asleb.views.get_total_honor_attendance_count', return_value=8)
    def test_batch_honor_mengunci_nominal_dan_mencegah_alokasi_ganda(self, _count, _today):
        from .models import BatchHonor, ItemBatchHonor
        honor = HonorAsleb.objects.create(asleb=self.asleb, bulan=date(2026, 10, 1), total_pertemuan=8, assigned_laboran=self.pengguna)
        payload = {'bulan': '2026-10', 'dana_diterima': '196000', 'konfirmasi': 'KUNCI BATCH', f'nominal_{honor.pk}': '196000'}
        response = self.client.post(reverse('asleb:honor_batch_create'), payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(BatchHonor.objects.count(), 1)
        self.assertEqual(ItemBatchHonor.objects.get().nominal, Decimal('196000'))
        self.client.post(reverse('asleb:honor_batch_create'), payload)
        self.assertEqual(BatchHonor.objects.count(), 1)
        self.client.post(reverse('asleb:honor_batch_create'), payload)
        self.assertEqual(BatchHonor.objects.count(), 1)
        self.assertEqual(self.client.get(reverse('asleb:honor_batches'), {'bulan': '2026-10'}).status_code, 200)

    def test_admin_batch_read_only(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])
        self.assertEqual(self.client.get(reverse('asleb:honor_batches')).status_code, 200)
        response = self.client.post(reverse('asleb:honor_batch_create'), {})
        self.assertIn(response.status_code, [302, 403])
        from .models import BatchHonor
        self.assertFalse(BatchHonor.objects.exists())

    def test_admin_dapat_melihat_rekap_honor_tanpa_aksi_transfer(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])
        response = self.client.get(reverse('asleb:honor_list'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-honor-transfer>')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_media_root = tempfile.mkdtemp(prefix='asleb-test-media-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._temp_media_root)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        pengguna = Pengguna.objects.create(
            nama_pengguna='Lab Laboran',
            nim_nik='LAB-ASLEB',
            email='laboran-asleb@example.com',
            password='rahasia123',
            no_hp='081234567800',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        self.matkul, _ = MataKuliahAsleb.objects.get_or_create(
            kode='SDA_TIF01_ABDUL',
            defaults={
                'nama': 'Struktur Data dan Algoritma',
                'dosen': 'Abdul Roohman',
                'kelas': 'TIF-01',
            },
        )
        self.test_room, _ = RuanganLab.objects.get_or_create(
            kode='LAB-ASLEB-TEST',
            defaults={'nama': 'Lab Asleb Test', 'kapasitas': 30, 'warna': 'teal', 'aktif': True},
        )
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()
        self.pengguna = pengguna

        self.asleb = Asleb.objects.create(
            nama='Siti Nurhaliza',
            nim='2301001',
            no_hp='081234567890',
            email='siti@example.com',
            program_studi='Rekayasa Perangkat Lunak',
            matkul='Pemrograman Web',
            semester=4,
            tanggal_bergabung=date(2026, 6, 22),
        )

    def test_asleb_list_page_loads(self):
        response = self.client.get(reverse('asleb:asleb_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Data Aslab')
        self.assertContains(response, 'data-asleb-item')
        self.assertContains(response, 'Siti Nurhaliza')
        self.assertContains(response, 'Pemrograman Web')
        active_links = [link['title'] for link in response.context['sidebar_links'] if link['active']]
        self.assertEqual(active_links, ['Asisten Laboratorium'])
        asleb_group = next(link for link in response.context['sidebar_links'] if link['title'] == 'Asisten Laboratorium')
        self.assertEqual([child['title'] for child in asleb_group['children'] if child['active']], ['Data Aslab'])
        self.assertContains(response, 'data-asleb-desktop-list')
        self.assertContains(response, 'data-asleb-responsive-list')
        self.assertContains(response, 'data-asleb-responsive-card')
        self.assertContains(response, 'class="asleb-compact-table"')
        self.assertContains(response, '<th>Kontak &amp; Studi</th>', html=False)
        self.assertContains(response, 'table-layout: fixed')
        self.assertContains(response, '@media (max-width: 1279px), (hover: none) and (pointer: coarse)')

    def test_laboran_can_set_manual_aslab_level_and_honor_uses_it(self):
        response = self.client.post(
            reverse('asleb:asleb_update_level', args=[self.asleb.pk]),
            {'level_mode': 'manual', 'level_manual': 'senior'},
        )

        self.assertRedirects(response, reverse('asleb:asleb_detail', args=[self.asleb.pk]))
        self.asleb.refresh_from_db()
        self.assertEqual(self.asleb.level_mode, 'manual')
        self.assertEqual(self.asleb.level_manual, 'senior')
        self.assertEqual(self.asleb.level_efektif, 'senior')
        self.assertEqual(self.asleb.level_diatur_oleh, self.pengguna)
        self.assertIsNotNone(self.asleb.level_diatur_pada)
        self.assertEqual(get_asleb_experience(self.asleb.nim), ('senior', 2))

        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 7, 1),
            jumlah=Decimal('0'),
            total_pertemuan=1,
        )
        self.assertEqual(honor.level, 'senior')
        self.assertEqual(honor.honor_per_jam, 8000)

    def test_switching_back_to_automatic_ignores_manual_value(self):
        self.asleb.level_mode = 'manual'
        self.asleb.level_manual = 'senior'
        self.asleb.save(update_fields=['level_mode', 'level_manual'])

        response = self.client.post(
            reverse('asleb:asleb_update_level', args=[self.asleb.pk]),
            {'level_mode': 'otomatis', 'level_manual': 'senior'},
        )

        self.assertRedirects(response, reverse('asleb:asleb_detail', args=[self.asleb.pk]))
        self.asleb.refresh_from_db()
        self.assertEqual(self.asleb.level_mode, 'otomatis')
        self.assertEqual(self.asleb.level_manual, '')
        self.assertEqual(self.asleb.level_efektif, self.asleb.level_otomatis)

    def test_perubahan_level_menghitung_ulang_honor_aktif_untuk_web_dan_api(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 9, 1),
            jumlah=Decimal('0'),
            total_pertemuan=3,
            metode_transfer='bank_lain',
            status='diproses',
        )
        self.assertEqual(honor.honor_sebelum_potongan, Decimal('147000'))

        response = self.client.post(
            reverse('asleb:asleb_update_level', args=[self.asleb.pk]),
            {'level_mode': 'manual', 'level_manual': 'senior'},
        )

        self.assertRedirects(response, reverse('asleb:asleb_detail', args=[self.asleb.pk]))
        honor.refresh_from_db()
        self.assertEqual(honor.level, 'senior')
        self.assertEqual(honor.honor_sebelum_potongan, Decimal('168000'))
        self.assertEqual(honor.jumlah, Decimal('165500'))

    def test_non_laboran_cannot_change_manual_aslab_level(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])

        response = self.client.post(
            reverse('asleb:asleb_update_level', args=[self.asleb.pk]),
            {'level_mode': 'manual', 'level_manual': 'senior'},
        )

        self.assertEqual(response.status_code, 302)
        self.asleb.refresh_from_db()
        self.assertEqual(self.asleb.level_mode, 'otomatis')
        self.assertEqual(self.asleb.level_manual, '')

    def test_aslab_with_operational_history_cannot_be_deleted(self):
        period = PeriodeAsleb.objects.create(
            tahun=2027, semester=1, mulai=date(2027, 1, 1), selesai=date(2027, 6, 30),
            pendaftaran_mulai=date(2026, 12, 1), pendaftaran_selesai=date(2026, 12, 31),
        )
        slot = AslabSlot.objects.create(
            periode=period, matkul=self.matkul, nomor=1, status=AslabSlot.STATUS_VACANT,
        )
        AslabAssignment.objects.create(
            slot=slot, asleb=self.asleb, mulai_pada=period.mulai,
            berakhir_pada=date(2027, 2, 1), status=AslabAssignment.STATUS_TERMINATED,
        )

        response = self.client.post(reverse('asleb:asleb_delete', args=[self.asleb.pk]))

        self.assertRedirects(response, reverse('asleb:asleb_detail', args=[self.asleb.pk]))
        self.assertTrue(Asleb.objects.filter(pk=self.asleb.pk).exists())

    def test_unused_mistaken_aslab_record_can_be_deleted(self):
        response = self.client.post(reverse('asleb:asleb_delete', args=[self.asleb.pk]))

        self.assertRedirects(response, reverse('asleb:asleb_list'))
        self.assertFalse(Asleb.objects.filter(pk=self.asleb.pk).exists())

    def test_absensi_list_memakai_layout_responsif(self):
        response = self.client.get(reverse('asleb:absensi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'min-w-0 max-w-full space-y-6 overflow-hidden')
        self.assertContains(response, '-mx-2 max-w-full overflow-x-auto')
        self.assertContains(response, 'min-w-[860px]')

    def test_riwayat_laboran_dapat_difilter_aslab_tanggal_dan_jenis(self):
        jadwal = self.create_active_schedule()
        AbsensiAsleb.objects.create(
            asleb=self.asleb, jadwal=jadwal,
            tanggal_praktikum=date(2026, 7, 1), modul=1,
            materi_praktikum='Materi terpilih',
            file_modul=SimpleUploadedFile('materi.pdf', b'%PDF-1.4'),
        )
        AbsensiMasukAsleb.objects.create(
            asleb=self.asleb, jadwal=jadwal,
            tanggal_absensi=date(2026, 7, 1),
            foto_absensi=self.make_camera_photo('masuk.png'),
        )

        response = self.client.get(reverse('asleb:absensi_list'), {
            'asleb': self.asleb.pk, 'date_from': '2026-07-01',
            'date_to': '2026-07-01', 'source': 'web',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['paginator'].count, 1)
        self.assertEqual(response.context['mobile_page'].paginator.count, 0)
        self.assertContains(response, 'Materi terpilih')
        self.assertNotContains(response, 'Absensi Masuk dari Aplikasi Mobile')

        response = self.client.get(reverse('asleb:absensi_list'), {
            'asleb': self.asleb.pk, 'date_from': '2026-07-02',
        })
        self.assertEqual(response.context['paginator'].count, 0)
        self.assertEqual(response.context['mobile_page'].paginator.count, 0)

    def test_filter_riwayat_memperbarui_hasil_tanpa_reload_halaman(self):
        response = self.client.get(reverse('asleb:absensi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="absensi-filter-results"')
        self.assertContains(response, 'id="absensi-filter-form" method="get" data-no-global-loading="true"')
        self.assertContains(response, "event.preventDefault();")
        self.assertContains(response, 'results.replaceChildren(')
        self.assertContains(response, "history.pushState(null, '', url)")

    def test_modal_preview_modul_dipindahkan_ke_viewport(self):
        absensi_response = self.client.get(reverse('asleb:absensi_list'))
        modul_response = self.client.get(reverse('asleb:modul_create'))

        self.assertEqual(absensi_response.status_code, 200)
        self.assertEqual(modul_response.status_code, 200)
        self.assertContains(absensi_response, 'data-inline-preview-modal data-viewport-modal')
        self.assertContains(modul_response, 'data-modul-preview-modal data-viewport-modal')
        self.assertContains(absensi_response, "document.querySelectorAll('[data-viewport-modal]')")

    def test_asleb_wajib_ganti_foto_tidak_bisa_membuka_form_absensi(self):
        account = Pengguna.objects.create(
            nama_pengguna='Siti Nurhaliza', nim_nik=self.asleb.nim,
            email='siti-photo-review@example.com', password='rahasia123',
            no_hp='081234567891', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='asisten_lab',
            wajib_ganti_foto=True,
        )
        session = self.client.session
        session['pengguna_id'] = account.pk
        session.save()

        response = self.client.get(reverse('asleb:absensi_create'))

        self.assertRedirects(response, reverse('pengguna:detail', args=[account.pk]))

    def test_asleb_tanpa_foto_tetap_diblokir_meski_flag_sudah_mati(self):
        account = Pengguna.objects.create(
            nama_pengguna='Siti Nurhaliza', nim_nik=self.asleb.nim,
            email='siti-no-photo@example.com', password='rahasia123',
            no_hp='081234567891', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='asisten_lab',
            wajib_ganti_foto=False,
        )
        session = self.client.session
        session['pengguna_id'] = account.pk
        session.save()

        response = self.client.get(reverse('asleb:absensi_create'))

        self.assertRedirects(response, reverse('pengguna:detail', args=[account.pk]))

    def test_absensi_form_memakai_layout_responsif(self):
        PengaturanAbsensiAsleb.get_solo().__class__.objects.update_or_create(pk=1, defaults={'dibuka': True})
        aslab_user = Pengguna.objects.create(
            nama_pengguna='Siti Nurhaliza',
            nim_nik=self.asleb.nim,
            email='siti-aslab-login@example.com',
            password='rahasia123',
            no_hp='081234567891',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = aslab_user.pk
        session.save()

        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )

    def make_camera_photo(self, name='bukti.png'):
        image = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
        )
        return SimpleUploadedFile(name, image, content_type='image/png')

    def create_active_assignment(self):
        period = PeriodeAsleb.objects.create(
            tahun=2026, semester=2, mulai=date(2026, 7, 1), selesai=date(2026, 12, 31),
            pendaftaran_mulai=date(2026, 7, 1), pendaftaran_selesai=date(2026, 7, 30),
        )
        slot = AslabSlot.objects.create(periode=period, matkul=self.matkul, nomor=1)
        self.asleb.periode_aktif = period
        self.asleb.save(update_fields=['periode_aktif', 'diperbarui_pada'])
        return AslabAssignment.objects.create(
            slot=slot, asleb=self.asleb, mulai_pada=date(2026, 7, 1),
            status=AslabAssignment.STATUS_ACTIVE,
        )

    def login_asisten_for_matkul(self):
        pengguna = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='asisten-peserta@std.trisakti.ac.id',
            password='rahasia123',
            no_hp=self.asleb.no_hp,
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
            is_verified=True,
            foto='profil/asisten.jpg',
        )
        self.create_active_assignment()
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()
        return pengguna

    def test_form_absensi_menyediakan_upload_bukti_foto_dan_video_manual(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=7,
            judul='Graph',
            file=SimpleUploadedFile('modul-7.pdf', b'isi modul', content_type='application/pdf'),
        )

        form = AbsensiAslebForm(asleb=self.asleb, jadwal=self.create_active_schedule())

        self.assertEqual(form.fields['bukti_foto'].label, 'Upload Bukti Foto')
        self.assertTrue(form.fields['bukti_foto'].required)
        self.assertIn('image/jpeg,image/png', form.fields['bukti_foto'].widget.attrs.get('accept', ''))
        self.assertEqual(form.fields['bukti_video'].label, 'Upload Bukti Video')
        self.assertTrue(form.fields['bukti_video'].required)
        video_accept = form.fields['bukti_video'].widget.attrs.get('accept', '')
        self.assertIn('video/webm,video/mp4', video_accept)
        self.assertIn('video/quicktime', video_accept)
        self.assertIn('.mov', video_accept)

    def test_form_absensi_menerima_video_mov(self):
        video = SimpleUploadedFile('bukti.mov', b'video-mov', content_type='video/quicktime')
        form = AbsensiAslebForm(asleb=self.asleb, jadwal=self.create_active_schedule())
        form.cleaned_data = {'bukti_video': video}

        self.assertEqual(form.clean_bukti_video(), video)

    @patch('apps.asleb.views.ENABLE_CAMERA_LOCATION_CAPTURE', True)
    def test_form_absensi_tetap_menyediakan_pilihan_galeri_saat_mode_kamera_aktif(self):
        self.login_asisten_for_matkul()
        schedule = self.create_active_schedule()
        day_keys = [key for key, _ in JadwalPraktikum.HARI_CHOICES]
        schedule.hari = day_keys[timezone.localdate().weekday()]
        schedule.save(update_fields=['hari'])
        PengaturanAbsensiAsleb.objects.update_or_create(pk=1, defaults={'dibuka': True})

        response = self.client.get(reverse('asleb:absensi_create'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pilih Foto dari Galeri')
        self.assertContains(response, 'Pilih Video dari Galeri')
        self.assertContains(response, 'data-camera-capture')

    def test_absensi_web_kedua_diizinkan_jika_jadwal_sudah_diabsen_melalui_mobile(self):
        self.create_active_assignment()
        jadwal = self.create_active_schedule()
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=10,
            judul='Modul Lintas Platform',
            file=SimpleUploadedFile('modul-10.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            tanggal_absensi=timezone.localdate(),
            foto_absensi=self.make_camera_photo('foto-mobile.png'),
        )

        form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul.pk,
                'pekerjaan': 'Membantu praktikum',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-web.png'),
                'bukti_video': SimpleUploadedFile('video-web.mp4', b'video', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal,
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(AbsensiAsleb.objects.filter(asleb=self.asleb, jadwal=jadwal).exists())

    def test_absensi_web_menerima_modul_kedua_pada_jadwal_dan_tanggal_sama(self):
        self.create_active_assignment()
        jadwal = self.create_active_schedule()
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul, nomor=10, judul='Modul Berikutnya',
            file=SimpleUploadedFile('modul-berikutnya.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        AbsensiAsleb.objects.create(
            asleb=self.asleb, jadwal=jadwal, tanggal_praktikum=timezone.localdate(), modul=9,
        )
        form = AbsensiAslebForm(
            data={'modul_praktikum': modul.pk, 'pekerjaan': 'Membantu praktikum'},
            files={
                'bukti_foto': self.make_camera_photo('foto-modul-berikutnya.png'),
                'bukti_video': SimpleUploadedFile('video-modul-berikutnya.mp4', b'video', content_type='video/mp4'),
            },
            asleb=self.asleb, jadwal=jadwal,
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_absensi_web_post_kedua_dengan_modul_lain_diterima(self):
        self.login_asisten_for_matkul()
        jadwal = self.create_active_schedule()
        PengaturanAbsensiAsleb.objects.update_or_create(pk=1, defaults={'dibuka': True})
        modules = [ModulPraktikum.objects.create(
            matkul=self.matkul, nomor=nomor, judul=f'Modul {nomor}',
            file=SimpleUploadedFile(f'modul-{nomor}.pdf', b'%PDF-1.4', content_type='application/pdf'),
        ) for nomor in (9, 10)]
        with patch('apps.asleb.views.get_available_absensi_schedules', return_value=[jadwal]):
            for index, modul in enumerate(modules):
                response = self.client.post(reverse('asleb:absensi_create'), {
                    'jadwal': str(jadwal.pk),
                    'modul_praktikum': modul.pk,
                    'pekerjaan': 'Membantu praktikum',
                    'bukti_foto': self.make_camera_photo(f'foto-post-{index}.png'),
                    'bukti_video': SimpleUploadedFile(f'video-post-{index}.mp4', b'video', content_type='video/mp4'),
                })
                self.assertEqual(response.status_code, 302)
        self.assertEqual(AbsensiAsleb.objects.filter(asleb=self.asleb, jadwal=jadwal).count(), 2)
        honor = HonorAsleb.objects.get(asleb=self.asleb, bulan=timezone.localdate().replace(day=1))
        self.assertEqual(honor.total_pertemuan, 2)

    def test_honor_web_menghitung_setiap_modul_berbeda_pada_jadwal_yang_sama(self):
        from .views import sync_honor_from_absensi

        jadwal = self.create_active_schedule()
        for nomor in (9, 10, 11):
            absensi = AbsensiAsleb.objects.create(
                asleb=self.asleb, jadwal=jadwal,
                tanggal_praktikum=timezone.localdate(), modul=nomor,
            )
        sync_honor_from_absensi(absensi)
        self.assertEqual(AbsensiAsleb.objects.filter(asleb=self.asleb, jadwal=jadwal).count(), 3)
        honor = HonorAsleb.objects.get(asleb=self.asleb, bulan=timezone.localdate().replace(day=1))
        self.assertEqual(honor.total_pertemuan, 3)
        self.assertEqual(honor.total_jam_terealisasi, 21)

    def test_laboran_dapat_menghapus_absensi_web_dan_honor_dihitung_ulang(self):
        jadwal = self.create_active_schedule()
        attendance = AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            tanggal_praktikum=timezone.localdate(),
            modul=1,
            materi_praktikum='Bukti tidak jelas',
            bukti_foto=self.make_camera_photo('hapus-web.png'),
        )
        from .views import sync_honor_from_absensi
        sync_honor_from_absensi(attendance)

        response = self.client.post(reverse('asleb:absensi_web_delete', args=[attendance.pk]))

        self.assertRedirects(response, reverse('asleb:absensi_list'))
        self.assertFalse(AbsensiAsleb.objects.filter(pk=attendance.pk).exists())
        honor = HonorAsleb.objects.get(asleb=self.asleb, bulan=timezone.localdate().replace(day=1))
        self.assertEqual(honor.total_pertemuan, 0)

    def test_laboran_dapat_menghapus_absensi_mobile_dan_honor_dihitung_ulang(self):
        attendance = AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.create_active_schedule(),
            tanggal_absensi=timezone.localdate(),
            foto_absensi=self.make_camera_photo('hapus-mobile.png'),
        )
        from .views import sync_honor_from_mobile_absensi
        sync_honor_from_mobile_absensi(attendance)

        response = self.client.post(reverse('asleb:absensi_mobile_delete', args=[attendance.pk]))

        self.assertRedirects(response, reverse('asleb:absensi_list'))
        self.assertFalse(AbsensiMasukAsleb.objects.filter(pk=attendance.pk).exists())
        honor = HonorAsleb.objects.get(asleb=self.asleb, bulan=timezone.localdate().replace(day=1))
        self.assertEqual(honor.total_pertemuan, 0)

    def test_tabel_absensi_mobile_menampilkan_nomor_dan_judul_modul(self):
        jadwal = self.create_active_schedule()
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=4,
            judul='Form dan Validasi',
            file=SimpleUploadedFile('modul-4.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            modul_praktikum=modul,
            tanggal_absensi=timezone.localdate(),
            foto_absensi=self.make_camera_photo('modul-mobile.png'),
        )

        response = self.client.get(reverse('asleb:absensi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '>4</td>', html=False)
        self.assertContains(response, 'Form dan Validasi')

    def test_hapus_absensi_ajax_mengembalikan_json_tanpa_redirect(self):
        attendance = AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.create_active_schedule(),
            tanggal_praktikum=timezone.localdate(),
            modul=1,
            materi_praktikum='Bukti tidak jelas',
        )

        response = self.client.post(
            reverse('asleb:absensi_web_delete', args=[attendance.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertFalse(AbsensiAsleb.objects.filter(pk=attendance.pk).exists())

    def test_daftar_absensi_aman_jika_bukti_video_kosong(self):
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=8,
            judul='Hashing',
            file=SimpleUploadedFile('modul-8.pdf', b'isi modul', content_type='application/pdf'),
        )
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.create_active_schedule(),
            modul_praktikum=modul,
            tanggal_praktikum=date(2026, 6, 24),
            modul=8,
            materi_praktikum='Hashing',
            pekerjaan='Absensi lama tanpa video',
            file_modul=SimpleUploadedFile('modul-lama.pdf', b'isi modul', content_type='application/pdf'),
        )

        response = self.client.get(reverse('asleb:absensi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Hashing')
        self.assertContains(response, '<span class="text-slate-400">-</span>', html=True)

    def test_aslab_memiliki_riwayat_absensi_pribadi_sebagai_bukti(self):
        self.login_asisten_for_matkul()
        jadwal = self.create_active_schedule()
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=6,
            judul='Riwayat Bukti',
            file=SimpleUploadedFile('modul-bukti.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        absensi_web = AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            modul_praktikum=modul,
            tanggal_praktikum=date(2026, 7, 1),
            modul=6,
            materi_praktikum='Materi Bukti',
            pekerjaan='Mengajar praktikum',
            file_modul=SimpleUploadedFile('bukti-modul.pdf', b'%PDF-1.4', content_type='application/pdf'),
            bukti_foto=self.make_camera_photo('bukti-web.png'),
        )
        absensi_mobile = AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            tanggal_absensi=date(2026, 7, 1),
            foto_absensi=self.make_camera_photo('bukti-mobile.png'),
        )

        response = self.client.get(reverse('asleb:absensi_history'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Riwayat Absensi Saya')
        self.assertContains(response, f'Bukti #WEB-{absensi_web.pk:06d}')
        self.assertContains(response, f'Bukti #APP-{absensi_mobile.pk:06d}')
        self.assertContains(response, 'Cetak / Simpan PDF')
        self.assertEqual(response.context['total_absensi'], 2)

    def test_laboran_tidak_dapat_membuka_riwayat_absensi_pribadi_aslab(self):
        response = self.client.get(reverse('asleb:absensi_history'))

        self.assertRedirects(response, reverse('dashboard:home'))

    def test_daftar_absensi_modul_memakai_preview_inline(self):
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=9,
            judul='Tree',
            file=SimpleUploadedFile('modul-9.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=self.create_active_schedule(),
            modul_praktikum=modul,
            tanggal_praktikum=date(2026, 6, 24),
            modul=9,
            materi_praktikum='Tree',
            pekerjaan='Praktikum struktur tree',
            file_modul=SimpleUploadedFile('modul-lama.pdf', b'isi modul', content_type='application/pdf'),
        )

        response = self.client.get(reverse('asleb:absensi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-open-inline-modul-preview')
        self.assertContains(response, reverse('asleb:modul_preview', args=[modul.pk]))
        self.assertContains(response, reverse('asleb:modul_viewer', args=[modul.pk]))
        self.assertContains(response, 'core/vendor/pdfjs/pdf.min.mjs')
        self.assertContains(response, 'renderPdfPages(button.dataset.previewUrl)')
        self.assertContains(response, reverse('asleb:modul_download', args=[modul.pk]))
        self.assertNotContains(response, f'href="{reverse("asleb:modul_download", args=[modul.pk])}">Unduh modul</a>')

    def test_katalog_modul_dikelompokkan_per_mata_kuliah_dan_dapat_dicari(self):
        matkul_lain = MataKuliahAsleb.objects.create(
            kode='KATALOG-LAIN', nama='Jaringan Komputer',
            dosen='Dosen Jaringan', kelas='TIF-02',
        )
        ModulPraktikum.objects.create(
            matkul=self.matkul, nomor=1, judul='Struktur Data Dasar',
            file=SimpleUploadedFile('struktur-data.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        ModulPraktikum.objects.create(
            matkul=matkul_lain, nomor=1, judul='Topologi Jaringan',
            file=SimpleUploadedFile('jaringan.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )

        response = self.client.get(reverse('asleb:absensi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '2 modul tersusun dalam 2 mata kuliah/kelas')
        self.assertEqual(
            response.content.decode().count('data-module-group data-search='),
            2,
        )
        self.assertContains(response, 'id="module-catalog-search"')
        self.assertContains(response, 'Struktur Data Dasar')
        self.assertContains(response, 'Topologi Jaringan')
        self.assertContains(response, "group.open = true")

    def test_preview_modul_dikirim_inline_dan_download_tetap_attachment(self):
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=10,
            judul='Graph',
            file=SimpleUploadedFile('modul-10.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )

        preview = self.client.get(reverse('asleb:modul_preview', args=[modul.pk]))
        download = self.client.get(reverse('asleb:modul_download', args=[modul.pk]))

        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview['Content-Type'], 'application/pdf')
        self.assertIn('inline', preview.get('Content-Disposition', ''))
        self.assertIn('attachment', download.get('Content-Disposition', ''))

    def test_mahasiswa_hanya_dapat_membuka_modul_matkul_yang_diikuti(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Peserta Modul',
            nim_nik='0640020771',
            email='peserta-modul@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081200000771',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
            is_verified=True,
        )
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=11,
            judul='Modul Peserta',
            file=SimpleUploadedFile('modul-peserta.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        PesertaPraktikum.objects.create(
            matkul=self.matkul,
            pengguna=mahasiswa,
            nim=mahasiswa.nim_nik,
            nama=mahasiswa.nama_pengguna,
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('asleb:modul_preview', args=[modul.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

        PesertaPraktikum.objects.filter(pengguna=mahasiswa).update(aktif=False)
        denied = self.client.get(reverse('asleb:modul_preview', args=[modul.pk]))
        self.assertRedirects(
            denied,
            reverse('asleb:absensi_list'),
            fetch_redirect_response=False,
        )

    def test_asisten_senior_dapat_membuka_dan_absen_modul_dari_dua_penugasan(self):
        pengguna_aslab = Pengguna.objects.create(
            nama_pengguna='Aslab Senior',
            nim_nik=self.asleb.nim,
            email='aslab-senior@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081200000772',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
            is_verified=True,
        )
        first_assignment = self.create_active_assignment()
        second_matkul = MataKuliahAsleb.objects.create(
            kode='SENIOR_SECOND_COURSE',
            kode_mk='SSC01',
            nama='Keamanan Aplikasi',
            dosen='Dosen Keamanan',
            kelas='TIF-02',
        )
        second_slot = AslabSlot.objects.create(
            periode=first_assignment.slot.periode,
            matkul=second_matkul,
            nomor=1,
        )
        AslabAssignment.objects.create(
            slot=second_slot,
            asleb=self.asleb,
            mulai_pada=first_assignment.mulai_pada,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        first_modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=12,
            judul='Modul Pertama',
            file=SimpleUploadedFile('senior-1.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        second_modul = ModulPraktikum.objects.create(
            matkul=second_matkul,
            nomor=1,
            judul='Modul Kedua',
            file=SimpleUploadedFile('senior-2.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        session = self.client.session
        session['pengguna_id'] = pengguna_aslab.pk
        session.save()

        first_response = self.client.get(reverse('asleb:modul_preview', args=[first_modul.pk]))
        second_response = self.client.get(reverse('asleb:modul_preview', args=[second_modul.pk]))
        second_schedule = JadwalPraktikum.objects.create(
            mata_kuliah=str(second_matkul),
            kelas=second_matkul.kelas,
            ruangan=self.test_room,
            pengampu=second_matkul.dosen,
            hari='senin',
            waktu_mulai='08:00',
            waktu_selesai='10:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        form = AbsensiAslebForm(asleb=self.asleb, jadwal=second_schedule)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertIn(second_modul, form.fields['modul_praktikum'].queryset)
        self.assertNotIn(first_modul, form.fields['modul_praktikum'].queryset)

    def test_absensi_web_aktif_sepanjang_hari_jadwal(self):
        self.create_active_assignment()
        schedule = self.create_active_schedule()
        late_same_day = timezone.make_aware(datetime(2026, 6, 29, 23, 59))
        next_day = timezone.make_aware(datetime(2026, 6, 30, 0, 0))

        self.assertEqual(get_active_absensi_schedule(self.asleb, late_same_day), schedule)
        self.assertIsNone(get_active_absensi_schedule(self.asleb, next_day))

    def test_absensi_tetap_menampilkan_jadwal_dari_penugasan_aktif_saat_master_matkul_nonaktif(self):
        self.matkul.aktif = False
        self.matkul.save(update_fields=['aktif'])
        self.create_active_assignment()
        schedule = self.create_active_schedule()
        schedule_time = timezone.make_aware(datetime(2026, 6, 29, 13, 0))

        self.assertIn(schedule, get_available_absensi_schedules(self.asleb, schedule_time))

    def test_absensi_mencocokkan_matkul_dan_kelas_saat_teks_dosen_jadwal_berbeda(self):
        self.matkul.nama = 'Kecerdasan Buatan'
        self.matkul.dosen = 'Anung B. Ariwibowo, M.Kom'
        self.matkul.kelas = 'SI-02'
        self.matkul.save(update_fields=['nama', 'dosen', 'kelas'])
        self.create_active_assignment()
        schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Kecerdasan Buatan - Anung B. Ariwibowo, S.Kom., M.Kom - SI-02',
            kelas='SI-02',
            ruangan=self.test_room,
            pengampu='Anung B. Ariwibowo, S.Kom., M.Kom',
            hari='senin',
            waktu_mulai='10:00',
            waktu_selesai='12:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        schedule_time = timezone.make_aware(datetime(2026, 6, 29, 10, 0))

        self.assertIn(schedule, get_available_absensi_schedules(self.asleb, schedule_time))
        self.assertEqual(get_asleb_matkul_for_schedule(self.asleb, schedule), self.matkul)

    def test_semua_fitur_jadwal_memakai_dua_penugasan_aktif(self):
        first_assignment = self.create_active_assignment()
        second_matkul = MataKuliahAsleb.objects.create(
            kode='WEB_MONICA_REGRESSION',
            nama='Pemrograman Web',
            dosen='Yunia Ningish, M.Kom',
            kelas='SI-01',
        )
        AslabAssignment.objects.create(
            slot=AslabSlot.objects.create(
                periode=first_assignment.slot.periode,
                matkul=second_matkul,
                nomor=1,
            ),
            asleb=self.asleb,
            mulai_pada=first_assignment.mulai_pada,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        first_schedule = self.create_active_schedule()
        second_schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Pemrograman Web - Yunia Ningish, S.Kom., M.Kom - SI-01',
            kelas='SI-01',
            ruangan=self.test_room,
            pengampu='Yunia Ningish, S.Kom., M.Kom',
            hari='kamis',
            waktu_mulai='13:00',
            waktu_selesai='15:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )

        owned_ids = set(get_asleb_schedule_queryset(
            self.asleb,
            statuses=[JadwalPraktikum.STATUS_DITERIMA],
        ).values_list('pk', flat=True))
        response = self.client.get(
            reverse('asleb:absensi_manual_schedules'),
            {'asleb': self.asleb.pk},
        )

        self.assertEqual(owned_ids, {first_schedule.pk, second_schedule.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {item['id'] for item in response.json()['schedules']},
            {first_schedule.pk, second_schedule.pk},
        )

    def test_form_absensi_menerima_modul_saat_gelar_dosen_jadwal_berbeda(self):
        self.matkul.nama = 'Kecerdasan Buatan'
        self.matkul.dosen = 'Anung B. Ariwibowo, M.Kom'
        self.matkul.kelas = 'SI-02'
        self.matkul.save(update_fields=['nama', 'dosen', 'kelas'])
        self.create_active_assignment()
        module = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=2,
            judul='Kecerdasan Buatan Modul 2',
            file=SimpleUploadedFile('ai-2.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Kecerdasan Buatan - Anung B. Ariwibowo, S.Kom., M.Kom - SI-02',
            kelas='SI-02',
            ruangan=self.test_room,
            pengampu='Anung B. Ariwibowo, S.Kom., M.Kom',
            hari='kamis',
            waktu_mulai='10:00',
            waktu_selesai='12:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        form = AbsensiAslebForm(
            data={
                'modul_praktikum': module.pk,
                'pekerjaan': 'Mengajar praktikum AI',
            },
            files={
                'bukti_foto': self.make_camera_photo('ai-2.png'),
                'bukti_video': SimpleUploadedFile('ai-2.mp4', b'video', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=schedule,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_absensi_dapat_memilih_dua_praktikum_pada_hari_yang_sama(self):
        assignment = self.create_active_assignment()
        other_matkul = MataKuliahAsleb.objects.create(
            kode='WEB_DUAL', nama='Pemrograman Web', dosen='Dosen Web', kelas='TIF-02',
        )
        AslabAssignment.objects.create(
            slot=AslabSlot.objects.create(periode=assignment.slot.periode, matkul=other_matkul, nomor=1),
            asleb=self.asleb, mulai_pada=assignment.mulai_pada,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        today_key = dict(enumerate(key for key, _ in JadwalPraktikum.HARI_CHOICES))[timezone.localdate().weekday()]
        first_schedule = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul), kelas=self.matkul.kelas, ruangan=self.test_room,
            pengampu=self.matkul.dosen, hari=today_key, waktu_mulai='08:00', waktu_selesai='10:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        second_schedule = JadwalPraktikum.objects.create(
            mata_kuliah=str(other_matkul), kelas=other_matkul.kelas, ruangan=self.test_room,
            pengampu=other_matkul.dosen, hari=today_key, waktu_mulai='10:00', waktu_selesai='12:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        other_modul = ModulPraktikum.objects.create(
            matkul=other_matkul, nomor=1, judul='Modul Web',
            file=SimpleUploadedFile('web.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        pengguna = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama, nim_nik=self.asleb.nim,
            email='aslab-dual@std.trisakti.ac.id', password='rahasia123',
            no_hp=self.asleb.no_hp, alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='asisten_lab', is_verified=True,
            foto='profil/siti.jpg',
        )
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()
        PengaturanAbsensiAsleb.objects.update_or_create(pk=1, defaults={'dibuka': True})

        response = self.client.get(reverse('asleb:absensi_create'), {'jadwal': second_schedule.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="jadwal"')
        self.assertEqual(response.context['view'].jadwal, second_schedule)
        self.assertIn(other_modul, response.context['form'].fields['modul_praktikum'].queryset)
        self.assertNotEqual(first_schedule, response.context['view'].jadwal)

        invalid = self.client.get(reverse('asleb:absensi_create'), {'jadwal': 999999})
        self.assertRedirects(invalid, reverse('asleb:absensi_list'), fetch_redirect_response=False)

    def test_asisten_lab_tidak_dapat_menambah_modul(self):
        aslab_user = Pengguna.objects.create(
            nama_pengguna='Siti Nurhaliza',
            nim_nik=self.asleb.nim,
            email='siti-modul@example.com',
            password='rahasia123',
            no_hp='081234567891',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = aslab_user.pk
        session.save()

        response = self.client.get(reverse('asleb:modul_create'))

        self.assertRedirects(response, reverse('dashboard:home'))

    def test_laboran_dapat_menambah_modul_matkul(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Modul',
            nim_nik='1000000099',
            email='laboran-modul@example.com',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.post(reverse('asleb:modul_create'), {
            'matkul': self.matkul.pk,
            'nomor': 1,
            'judul': 'Pengenalan Struktur Data',
            'file': SimpleUploadedFile('modul-sda.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        })

        self.assertRedirects(response, reverse('asleb:absensi_list'))
        self.assertTrue(ModulPraktikum.objects.filter(matkul=self.matkul, nomor=1, diunggah_oleh=laboran).exists())

    def test_dropdown_upload_modul_hanya_menampilkan_matkul_aktif(self):
        matkul_nonaktif = MataKuliahAsleb.objects.create(
            kode='ML-SI01-NONAKTIF',
            nama='Machine Learning',
            dosen='Dosen Nonaktif',
            kelas='SI-01',
            aktif=False,
        )

        response = self.client.get(reverse('asleb:modul_create'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<option value="{self.matkul.pk}">', html=False)
        self.assertNotContains(response, f'<option value="{matkul_nonaktif.pk}">', html=False)
        matkul_ids = set(
            response.context['form'].fields['matkul'].queryset.values_list('pk', flat=True)
        )
        self.assertIn(self.matkul.pk, matkul_ids)
        self.assertNotIn(matkul_nonaktif.pk, matkul_ids)

    def test_laboran_tidak_dapat_mengunggah_file_palsu_bernama_pdf(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran File Aman',
            nim_nik='1000000097',
            email='laboran-file-aman@example.com',
            password='rahasia123',
            role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.post(reverse('asleb:modul_create'), {
            'matkul': self.matkul.pk,
            'nomor': 1,
            'judul': 'File Palsu',
            'file': SimpleUploadedFile(
                'modul-palsu.pdf',
                b'<html><script>alert(1)</script></html>',
                content_type='application/pdf',
            ),
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Isi file bukan PDF yang valid.')
        self.assertFalse(ModulPraktikum.objects.filter(matkul=self.matkul, nomor=1).exists())

    def test_laboran_dapat_membuka_absensi_aslab(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Absensi',
            nim_nik='1000000098',
            email='laboran-absensi@example.com',
            password='rahasia123',
            no_hp='081234567898',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.post(reverse('asleb:absensi_toggle_status'))

        self.assertRedirects(response, reverse('asleb:absensi_list'))
        self.assertTrue(PengaturanAbsensiAsleb.get_solo().dibuka)

    @patch('apps.asleb.views.timezone.localdate', return_value=date(2026, 8, 2))
    def test_laboran_dapat_membuka_absensi_susulan_satu_kali_untuk_aslab(self, _localdate):
        aslab_user = self.login_asisten_for_matkul()
        jadwal = self.create_active_schedule()
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=12,
            judul='Modul Susulan',
            file=SimpleUploadedFile('modul-susulan.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        PengaturanAbsensiAsleb.get_solo().__class__.objects.update_or_create(pk=1, defaults={'dibuka': False})
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        grant_response = self.client.post(reverse('asleb:absensi_manual_grant'), {
            'asleb_id': self.asleb.pk,
            'jadwal_id': jadwal.pk,
            'tanggal_praktikum': '2026-07-06',
            'durasi_jam': '2',
            'alasan': 'Kendala jaringan saat jadwal berlangsung.',
        })

        self.assertRedirects(grant_response, reverse('asleb:absensi_list'))
        permission = IzinAbsensiManualAsleb.objects.get(asleb=self.asleb)
        self.assertIsNone(permission.digunakan_pada)

        session = self.client.session
        session['pengguna_id'] = aslab_user.pk
        session.save()
        form_response = self.client.get(reverse('asleb:absensi_create'))
        self.assertEqual(form_response.status_code, 200)
        self.assertContains(form_response, 'Absensi susulan resmi dari Laboran')
        self.assertContains(form_response, 'data-web-photo-camera')
        self.assertContains(form_response, 'data-web-photo-capture')
        self.assertContains(form_response, 'navigator.mediaDevices.getUserMedia')

        submit_response = self.client.post(reverse('asleb:absensi_create'), {
            'modul_praktikum': modul.pk,
            'pekerjaan': 'Mengajar kelas susulan',
            'bukti_foto': self.make_camera_photo('foto-susulan.png'),
            'bukti_video': SimpleUploadedFile('video-susulan.mp4', b'video-test', content_type='video/mp4'),
        })

        self.assertRedirects(submit_response, reverse('asleb:absensi_list'))
        attendance = AbsensiAsleb.objects.get(izin_manual=permission)
        self.assertEqual(attendance.tanggal_praktikum, date(2026, 7, 6))
        july_honor = HonorAsleb.objects.get(asleb=self.asleb, bulan=date(2026, 7, 1))
        self.assertEqual(july_honor.total_pertemuan, 1)
        self.assertFalse(HonorAsleb.objects.filter(asleb=self.asleb, bulan=date(2026, 8, 1)).exists())
        permission.refresh_from_db()
        self.assertIsNotNone(permission.digunakan_pada)
        self.assertRedirects(
            self.client.get(reverse('asleb:absensi_create')),
            reverse('asleb:absensi_list'),
        )

    def test_pilihan_jadwal_susulan_otomatis_mengikuti_aslab_yang_dipilih(self):
        self.login_asisten_for_matkul()
        jadwal_sendiri = self.create_active_schedule()
        matkul_penugasan_nonaktif = MataKuliahAsleb.objects.create(
            kode='JADWAL-NONAKTIF', nama='Mata Kuliah Penugasan Lama',
            dosen='Dosen Penugasan', kelas='TIF-02', aktif=False,
        )
        active_assignment = AslabAssignment.objects.get(
            asleb=self.asleb,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        AslabAssignment.objects.create(
            slot=AslabSlot.objects.create(
                periode=active_assignment.slot.periode,
                matkul=matkul_penugasan_nonaktif,
                nomor=1,
            ),
            asleb=self.asleb,
            mulai_pada=date(2026, 7, 1),
            status=AslabAssignment.STATUS_ACTIVE,
        )
        jadwal_penugasan_nonaktif = JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul_penugasan_nonaktif),
            kelas=matkul_penugasan_nonaktif.kelas,
            ruangan=self.test_room,
            pengampu=matkul_penugasan_nonaktif.dosen,
            hari='kamis', waktu_mulai='13:00', waktu_selesai='15:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        matkul_lain = MataKuliahAsleb.objects.create(
            kode='JADWAL-LAIN', nama='Mata Kuliah Aslab Lain',
            dosen='Dosen Lain', kelas='TIF-99',
        )
        jadwal_lain = JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul_lain), kelas=matkul_lain.kelas,
            ruangan=self.test_room, pengampu=matkul_lain.dosen,
            hari='selasa', waktu_mulai='13:00', waktu_selesai='15:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()

        page_response = self.client.get(reverse('asleb:absensi_list'))
        response = self.client.get(
            reverse('asleb:absensi_manual_schedules'),
            {'asleb': self.asleb.pk},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        schedule_ids = {item['id'] for item in response.json()['schedules']}
        self.assertEqual(
            schedule_ids,
            {jadwal_sendiri.pk, jadwal_penugasan_nonaktif.pk},
        )
        self.assertNotIn(jadwal_lain.pk, schedule_ids)
        self.assertContains(page_response, 'Pilih Aslab terlebih dahulu')
        self.assertContains(page_response, reverse('asleb:absensi_manual_schedules'))

    def test_pilihan_jadwal_susulan_mencocokkan_matkul_dan_kelas_saat_gelar_dosen_berbeda(self):
        assignment = self.create_active_assignment()
        self.matkul.nama = 'Kecerdasan Buatan'
        self.matkul.dosen = 'Anung B. Ariwibowo, M.Kom'
        self.matkul.kelas = 'SI-02'
        self.matkul.save(update_fields=['nama', 'dosen', 'kelas'])
        assignment.slot.matkul = self.matkul
        assignment.slot.save(update_fields=['matkul'])
        schedule = JadwalPraktikum.objects.create(
            mata_kuliah='Kecerdasan Buatan - Anung B. Ariwibowo, S.Kom., M.Kom - SI-02',
            kelas='SI-02',
            ruangan=self.test_room,
            pengampu='Anung B. Ariwibowo, S.Kom., M.Kom',
            hari='kamis',
            waktu_mulai='10:00',
            waktu_selesai='12:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )

        response = self.client.get(
            reverse('asleb:absensi_manual_schedules'),
            {'asleb': self.asleb.pk},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual({item['id'] for item in response.json()['schedules']}, {schedule.pk})

    def test_asleb_search_filters_data(self):
        response = self.client.get(reverse('asleb:asleb_list'), {'q': '2301001'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Siti Nurhaliza')

    def test_asleb_search_filters_by_matkul(self):
        response = self.client.get(reverse('asleb:asleb_list'), {'q': 'Pemrograman Web'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Siti Nurhaliza')

    def test_asisten_lab_hanya_melihat_matkul_aslab_yang_masih_aktif(self):
        matkul_lama = MataKuliahAsleb.objects.create(
            kode='PM_TEST_LAMA',
            kode_mk='PM001',
            nama='Pemrograman Mobile',
            dosen='Dosen Mobile',
            kelas='SI-01',
            aktif=True,
        )
        matkul_baru = MataKuliahAsleb.objects.create(
            kode='PW_TEST_BARU',
            kode_mk='PW001',
            nama='Pemrograman Web',
            dosen='Dosen Web',
            kelas='SI-01',
            aktif=True,
        )
        pengguna_aslab = Pengguna.objects.create(
            nama_pengguna='Aslab Aktif',
            nim_nik='0640020098',
            email='aslab-aktif@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567801',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
            is_verified=True,
        )
        asleb_aktif = Asleb.objects.create(
            nama='Aslab Aktif',
            nim=pengguna_aslab.nim_nik,
            no_hp=pengguna_aslab.no_hp,
            email=pengguna_aslab.email,
            program_studi=pengguna_aslab.prodi,
            matkul=str(matkul_baru),
            semester=4,
            status='aktif',
            tanggal_bergabung=date(2026, 7, 10),
        )

        matkul_queryset = get_praktikum_matkul_queryset(pengguna_aslab)

        self.assertEqual(list(matkul_queryset), [matkul_baru])
        self.assertEqual(get_asleb_matkul(asleb_aktif), matkul_baru)

    def test_laboran_tidak_bisa_mengeluarkan_asleb_tanpa_alasan(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Terminasi', nim_nik='LAB-TERM',
            email='laboran-term@trisakti.ac.id', password='rahasia123',
            no_hp='081200000099', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='laboran', is_verified=True,
        )
        akun_asleb = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama, nim_nik=self.asleb.nim,
            email='asleb-term@std.trisakti.ac.id', password='rahasia123',
            no_hp=self.asleb.no_hp, alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='asisten_lab', is_verified=True,
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.post(
            reverse('asleb:asleb_end_membership', args=[self.asleb.pk]),
            {'alasan_pengeluaran': ''},
            follow=True,
        )

        akun_asleb.refresh_from_db()
        self.asleb.refresh_from_db()
        self.assertContains(response, 'Alasan pengeluaran Aslab wajib diisi')
        self.assertEqual(akun_asleb.role, 'asisten_lab')
        self.assertEqual(self.asleb.status, 'aktif')
        self.assertFalse(PengalamanPengguna.objects.filter(pengguna=akun_asleb).exists())

    @patch('apps.asleb.views.timezone.localdate', return_value=date(2026, 10, 15))
    def test_laboran_dapat_mengeluarkan_asleb_dengan_alasan_tanpa_masuk_pengalaman(self, _localdate):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Terminasi', nim_nik='LAB-TERM-2',
            email='laboran-term-2@trisakti.ac.id', password='rahasia123',
            no_hp='081200000098', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='laboran', is_verified=True,
        )
        akun_asleb = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama, nim_nik=self.asleb.nim,
            email='asleb-term-2@std.trisakti.ac.id', password='rahasia123',
            no_hp=self.asleb.no_hp, alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='asisten_lab', is_verified=True,
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()
        assignment = self.create_active_assignment()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('asleb:asleb_end_membership', args=[self.asleb.pk]),
                {'alasan_pengeluaran': 'Pelanggaran aturan laboratorium.'},
                follow=True,
            )

        akun_asleb.refresh_from_db()
        self.asleb.refresh_from_db()
        self.assertContains(response, 'notifikasi telah dikirim')
        self.assertEqual(akun_asleb.role, 'mahasiswa')
        self.assertEqual(self.asleb.status, 'nonaktif')
        assignment.refresh_from_db()
        self.assertEqual(assignment.status, AslabAssignment.STATUS_TERMINATED)
        self.assertTrue(AslabReplacement.objects.filter(outgoing_assignment=assignment).exists())
        self.assertFalse(PengalamanPengguna.objects.filter(pengguna=akun_asleb).exists())
        self.assertTrue(Notifikasi.objects.filter(
            pengguna=akun_asleb,
            source_key__startswith='aslab-replacement:',
            source_key__endswith=':assignment-ended',
        ).exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Masa Tugas Aslab Diakhiri', mail.outbox[0].subject)

    @patch('apps.asleb.views.timezone.localdate', return_value=date(2026, 10, 15))
    @patch('apps.asleb.views.end_single_active_assignment_for_replacement')
    def test_end_membership_delegates_to_replacement_service(self, end_assignment, _localdate):
        assignment = self.create_active_assignment()
        end_assignment.return_value = AslabReplacement(
            outgoing_assignment=assignment, slot=assignment.slot,
        )

        response = self.client.post(
            reverse('asleb:asleb_end_membership', args=[self.asleb.pk]),
            {'alasan_pengeluaran': 'Pelanggaran aturan.'},
        )

        self.assertRedirects(response, reverse('asleb:asleb_list'))
        end_assignment.assert_called_once_with(
            asleb_id=self.asleb.pk,
            actor=self.pengguna,
            reason_type='dismissal',
            reason='Pelanggaran aturan.',
            effective_date=date(2026, 10, 15),
        )

    def test_end_membership_legacy_without_assignment_is_safe(self):
        response = self.client.post(
            reverse('asleb:asleb_end_membership', args=[self.asleb.pk]),
            {'alasan_pengeluaran': 'Pelanggaran aturan.'},
            follow=True,
        )

        self.asleb.refresh_from_db()
        self.assertContains(response, 'belum memiliki penugasan aktif')
        self.assertEqual(self.asleb.status, 'aktif')
        self.assertFalse(AslabReplacement.objects.exists())

    def test_end_membership_with_multiple_active_assignments_is_safe(self):
        first_assignment = self.create_active_assignment()
        other_course = MataKuliahAsleb.objects.create(
            kode='AMBIGU_TIF01', kode_mk='AMB01', nama='Assignment Ambigu',
            dosen='Dosen Test', kelas='TIF-02',
        )
        other_slot = AslabSlot.objects.create(
            periode=first_assignment.slot.periode, matkul=other_course, nomor=1,
        )
        second_assignment = AslabAssignment.objects.create(
            slot=other_slot, asleb=self.asleb, mulai_pada=date(2026, 7, 1),
            status=AslabAssignment.STATUS_ACTIVE,
        )

        response = self.client.post(
            reverse('asleb:asleb_end_membership', args=[self.asleb.pk]),
            {'alasan_pengeluaran': 'Pelanggaran aturan.'},
            follow=True,
        )

        first_assignment.refresh_from_db()
        second_assignment.refresh_from_db()
        self.assertContains(response, 'pilih mata kuliah/slot tertentu')
        self.assertEqual(first_assignment.status, AslabAssignment.STATUS_ACTIVE)
        self.assertEqual(second_assignment.status, AslabAssignment.STATUS_ACTIVE)
        self.assertFalse(AslabReplacement.objects.exists())

    @patch('apps.asleb.views.timezone.localdate', return_value=date(2026, 10, 15))
    @patch('apps.asleb.views.end_single_active_assignment_for_replacement')
    def test_end_membership_does_not_send_global_notification_when_access_remains(
        self, end_assignment, _localdate,
    ):
        assignment = self.create_active_assignment()
        end_assignment.return_value = AslabReplacement(
            outgoing_assignment=assignment, slot=assignment.slot,
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('asleb:asleb_end_membership', args=[self.asleb.pk]),
                {'alasan_pengeluaran': 'Mengakhiri satu penugasan.'},
                follow=True,
            )

        self.assertContains(response, 'Satu penugasan Aslab')
        self.assertNotContains(response, 'notifikasi telah dikirim')
        self.assertFalse(Notifikasi.objects.filter(pengguna__nim_nik=self.asleb.nim).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_data_aslab_tidak_menampilkan_tombol_edit_dan_hapus(self):
        response = self.client.get(reverse('asleb:asleb_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('asleb:asleb_detail', args=[self.asleb.pk]))
        self.assertNotContains(response, reverse('asleb:asleb_update', args=[self.asleb.pk]))
        self.assertNotContains(response, reverse('asleb:asleb_delete', args=[self.asleb.pk]))
        self.assertNotContains(response, '<span>Edit</span>', html=False)
        self.assertNotContains(response, '<span>Hapus</span>', html=False)

    def test_detail_aslab_tidak_menampilkan_tombol_edit(self):
        response = self.client.get(reverse('asleb:asleb_detail', args=[self.asleb.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse('asleb:asleb_update', args=[self.asleb.pk]))
        self.assertNotContains(response, '<span>Edit</span>', html=False)

    def test_laboran_dapat_melihat_tanda_tangan_pendaftaran_aslab(self):
        assignment = self.create_active_assignment()
        registration = PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            periode=assignment.slot.periode,
            status='digenerate',
            tanda_tangan=self.make_camera_photo('tanda-tangan.png'),
        )
        PendaftaranAsleb.objects.create(
            nama='Pendaftar Lain', nim='2301002', no_hp='081234567899',
            program_studi=self.asleb.program_studi, semester=4, matkul=self.matkul,
            status='digenerate', tanda_tangan=self.make_camera_photo('tanda-tangan-lain.png'),
        )

        response = self.client.get(reverse('asleb:asleb_detail', args=[self.asleb.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['registration_signature'], registration)
        self.assertContains(response, registration.tanda_tangan.url)
        self.assertContains(response, reverse('pendaftaran_asleb:pendaftaran_detail', args=[registration.pk]))
        self.assertNotContains(response, 'tanda-tangan-lain.png')
        self.assertTrue(registration.tanda_tangan.storage.exists(registration.tanda_tangan.name))
        media_access = PenggunaLoginRequiredMiddleware(lambda request: None)
        self.assertTrue(media_access.can_access_media(self.pengguna, registration.tanda_tangan.url))

    def test_detail_aslab_tanpa_tanda_tangan_menampilkan_status_kosong(self):
        response = self.client.get(reverse('asleb:asleb_detail', args=[self.asleb.pk]))

        self.assertContains(response, 'Berkas pendaftaran belum tersedia.')

    def test_detail_aslab_menampilkan_seluruh_berkas_pendaftaran_miliknya(self):
        registration = PendaftaranAsleb.objects.create(
            nama=self.asleb.nama, nim=self.asleb.nim, no_hp=self.asleb.no_hp,
            program_studi=self.asleb.program_studi, semester=self.asleb.semester,
            matkul=self.matkul, status='digenerate',
            cv=self.make_camera_photo('cv-aslab.png'),
            transkrip=self.make_camera_photo('transkrip-aslab.png'),
            tanda_tangan=self.make_camera_photo('ttd-aslab.png'),
        )
        other = PendaftaranAsleb.objects.create(
            nama='Pendaftar Lain', nim='9999999', no_hp='081234567899',
            program_studi=self.asleb.program_studi, semester=4, matkul=self.matkul,
            cv=self.make_camera_photo('cv-lain.png'),
        )

        response = self.client.get(reverse('asleb:asleb_detail', args=[self.asleb.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, registration.cv.url)
        self.assertContains(response, registration.transkrip.url)
        self.assertContains(response, registration.tanda_tangan.url)
        self.assertNotContains(response, other.cv.url)

    def test_detail_aslab_menampilkan_semua_mata_kuliah_aktif(self):
        first_assignment = self.create_active_assignment()
        other_course = MataKuliahAsleb.objects.create(
            kode='DETAIL_TIF02', kode_mk='DET02', nama='Basis Data Lanjut',
            dosen='Dosen Basis Data', kelas='TIF-02',
        )
        AslabAssignment.objects.create(
            slot=AslabSlot.objects.create(
                periode=first_assignment.slot.periode, matkul=other_course, nomor=1,
            ),
            asleb=self.asleb,
            mulai_pada=date(2026, 7, 1),
            status=AslabAssignment.STATUS_ACTIVE,
        )

        response = self.client.get(reverse('asleb:asleb_detail', args=[self.asleb.pk]))

        self.assertContains(response, self.matkul.nama)
        self.assertContains(response, other_course.nama)
        self.assertContains(response, other_course.kelas)

    def test_input_peserta_otomatis_mencocokkan_nim_dengan_akun(self):
        self.login_asisten_for_matkul()
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Terhubung', nim_nik='0640020099',
            email='0640020099@std.trisakti.ac.id', password='rahasia123',
            no_hp='081200000199', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='mahasiswa', is_verified=True,
        )

        response = self.client.post(reverse('asleb:praktikum_peserta_create'), {
            'metode_input': 'manual',
            'matkul': self.matkul.pk,
            'daftar_mahasiswa': '0640020099, Mahasiswa Terhubung\n0640020088, Belum Punya Akun',
        })

        self.assertEqual(response.status_code, 302)
        linked = PesertaPraktikum.objects.get(matkul=self.matkul, nim='0640020099')
        unlinked = PesertaPraktikum.objects.get(matkul=self.matkul, nim='0640020088')
        self.assertEqual(linked.pengguna, mahasiswa)
        self.assertIsNone(unlinked.pengguna)

    def test_peserta_diinput_sekali_dan_otomatis_tersambung_ke_aslab_lain(self):
        aslab_pertama = self.login_asisten_for_matkul()
        first_assignment = AslabAssignment.objects.get(asleb=self.asleb)
        self.client.post(reverse('asleb:praktikum_peserta_create'), {
            'metode_input': 'manual',
            'matkul': self.matkul.pk,
            'daftar_mahasiswa': '0640020099, Mahasiswa Bersama',
        })

        asleb_kedua = Asleb.objects.create(
            nama='Aslab Kedua', nim='2301002', no_hp='081234567892',
            email='aslab-kedua@example.com', program_studi='Informatika',
            matkul=str(self.matkul), semester=4, tanggal_bergabung=date(2026, 6, 22),
            periode_aktif=first_assignment.slot.periode,
        )
        second_slot = AslabSlot.objects.create(
            periode=first_assignment.slot.periode,
            matkul=self.matkul,
            nomor=2,
        )
        AslabAssignment.objects.create(
            slot=second_slot,
            asleb=asleb_kedua,
            mulai_pada=date(2026, 7, 1),
            status=AslabAssignment.STATUS_ACTIVE,
        )
        aslab_kedua = Pengguna.objects.create(
            nama_pengguna='Aslab Kedua', nim_nik=asleb_kedua.nim,
            email='aslab-kedua@std.trisakti.ac.id', password='rahasia123',
            no_hp=asleb_kedua.no_hp, alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='asisten_lab', is_verified=True,
        )
        session = self.client.session
        session['pengguna_id'] = aslab_kedua.pk
        session.save()

        list_response = self.client.get(reverse('asleb:praktikum_mahasiswa_list'))
        create_response = self.client.post(reverse('asleb:praktikum_peserta_create'), {
            'metode_input': 'manual',
            'matkul': self.matkul.pk,
            'daftar_mahasiswa': '0640020088, Peserta Duplikat',
        }, follow=True)

        self.assertContains(list_response, 'Mahasiswa Bersama')
        self.assertContains(list_response, f'Otomatis tersambung dari {aslab_pertama.nama_pengguna}')
        self.assertNotContains(list_response, reverse('asleb:praktikum_peserta_create'))
        self.assertContains(create_response, 'Daftar peserta sudah dikelola Aslab lain')
        self.assertEqual(PesertaPraktikum.objects.filter(matkul=self.matkul).count(), 1)
        peserta = PesertaPraktikum.objects.get(matkul=self.matkul)
        self.assertEqual(peserta.dibuat_oleh, aslab_pertama)
        self.assertEqual(
            self.client.get(reverse('asleb:praktikum_peserta_update', args=[peserta.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('asleb:praktikum_peserta_delete', args=[peserta.pk])).status_code,
            404,
        )
        self.assertTrue(PesertaPraktikum.objects.filter(pk=peserta.pk).exists())

    def test_import_peserta_praktikum_dari_csv(self):
        self.login_asisten_for_matkul()
        csv_file = SimpleUploadedFile(
            'peserta.csv',
            b'No,Student Name,Student ID\n1,NAUFAL FAHREZI MAULANA,64102500001\n2,RAJA PANGLIMA ISLAM,64102500004\n',
            content_type='text/csv',
        )

        response = self.client.post(
            reverse('asleb:praktikum_peserta_create'),
            {
                'metode_input': 'csv',
                'matkul': self.matkul.pk,
                'file_csv': csv_file,
            },
        )

        self.assertRedirects(response, f'{reverse("asleb:praktikum_mahasiswa_list")}?matkul={self.matkul.pk}')
        self.assertTrue(PesertaPraktikum.objects.filter(matkul=self.matkul, nim='64102500001', nama='NAUFAL FAHREZI MAULANA').exists())
        self.assertTrue(PesertaPraktikum.objects.filter(matkul=self.matkul, nim='64102500004', nama='RAJA PANGLIMA ISLAM').exists())

    def test_daftar_peserta_praktikum_muncul_dalam_modal(self):
        self.login_asisten_for_matkul()
        peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Modal')

        response = self.client.get(reverse('asleb:praktikum_mahasiswa_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-participant-modal-open')
        self.assertContains(response, f'id="participants-{self.matkul.pk}"')
        self.assertContains(response, 'data-participant-search')
        self.assertContains(response, 'data-select-all')
        self.assertContains(response, 'Hapus Terpilih')
        self.assertContains(response, 'document.body.appendChild(modal)')
        self.assertContains(response, 'html[data-theme="dark"] .participant-modal')
        self.assertContains(response, 'participant-table-action')
        self.assertContains(response, reverse('asleb:praktikum_peserta_update', args=[peserta.pk]))

    def test_navigasi_matkul_memfilter_langsung_tanpa_submit_halaman(self):
        response = self.client.get(reverse('asleb:praktikum_mahasiswa_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-matkul-nav-filter-form')
        self.assertContains(response, 'data-matkul-nav-class-filter')
        self.assertContains(response, 'data-matkul-mobile-select')
        self.assertContains(response, 'data-matkul-mobile-empty')
        self.assertContains(response, 'data-matkul-nav-reset')
        self.assertContains(response, 'data-praktikum-main-column')
        self.assertContains(response, 'new ResizeObserver(syncMatkulNavHeight)')
        self.assertContains(response, "matkulFilterForm?.addEventListener('submit'")
        self.assertContains(response, "matkulMobileSelect?.addEventListener('change'")
        self.assertContains(response, 'event.preventDefault()')
        self.assertNotContains(response, 'Terapkan Filter')

    def test_panel_rekap_sesuai_matkul_dan_membatasi_akses_asisten(self):
        self.login_asisten_for_matkul()
        other = MataKuliahAsleb.objects.create(
            kode='UI_OTHER', nama=self.matkul.nama, dosen=self.matkul.dosen, kelas='TIF-99',
        )
        PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Peserta Pertama')
        PesertaPraktikum.objects.create(matkul=other, nim='0640020088', nama='Peserta Lain')
        url = reverse('asleb:praktikum_mahasiswa_list')
        response = self.client.get(url, {'panel': 'rekap', 'matkul': self.matkul.pk})
        self.assertTemplateUsed(response, 'asleb/_praktikum_rekap.html')
        self.assertNotContains(response, 'data-matkul-nav')
        self.assertContains(response, f'data-selected-id="{self.matkul.pk}"')
        self.assertContains(response, f'{reverse("asleb:praktikum_nilai_export")}?matkul={self.matkul.pk}')
        self.assertContains(response, reverse('asleb:review_nilai_dosen', args=[self.matkul.pk]))
        self.assertContains(response, 'Peserta Pertama')
        self.assertNotContains(response, 'Peserta Lain')
        for invalid in [other.pk, 'abc', '']:
            self.assertEqual(self.client.get(url, {'panel': 'rekap', 'matkul': invalid}).status_code, 404)

    def test_asisten_dapat_menghapus_banyak_peserta_praktikum(self):
        self.login_asisten_for_matkul()
        peserta_pertama = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Satu')
        peserta_kedua = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020088', nama='Mahasiswa Dua')

        response = self.client.post(reverse('asleb:praktikum_peserta_bulk_delete'), {
            'matkul_id': self.matkul.pk,
            'peserta_ids': [peserta_pertama.pk, peserta_kedua.pk],
        })

        self.assertRedirects(response, f'{reverse("asleb:praktikum_mahasiswa_list")}?matkul={self.matkul.pk}')
        self.assertFalse(PesertaPraktikum.objects.filter(pk__in=[peserta_pertama.pk, peserta_kedua.pk]).exists())

    def test_asisten_dapat_mengedit_peserta_praktikum(self):
        self.login_asisten_for_matkul()
        peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Lama')

        response = self.client.post(reverse('asleb:praktikum_peserta_update', args=[peserta.pk]), {
            'matkul': self.matkul.pk,
            'nim': '0640020098',
            'nama': 'Mahasiswa Baru',
            'aktif': 'on',
        })

        self.assertRedirects(response, f'{reverse("asleb:praktikum_mahasiswa_list")}?matkul={self.matkul.pk}')
        peserta.refresh_from_db()
        self.assertEqual(peserta.nim, '0640020098')
        self.assertEqual(peserta.nama, 'Mahasiswa Baru')

    def test_laboran_tidak_dapat_mengelola_peserta_praktikum(self):
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul, nim='0640020199', nama='Peserta Dilindungi',
        )
        create_response = self.client.get(reverse('asleb:praktikum_peserta_create'))
        delete_response = self.client.post(
            reverse('asleb:praktikum_peserta_delete', args=[peserta.pk]),
        )
        list_response = self.client.get(reverse('asleb:praktikum_mahasiswa_list'))

        self.assertRedirects(create_response, reverse('asleb:praktikum_mahasiswa_list'))
        self.assertRedirects(delete_response, reverse('asleb:praktikum_mahasiswa_list'))
        self.assertTrue(PesertaPraktikum.objects.filter(pk=peserta.pk).exists())
        self.assertNotContains(list_response, reverse('asleb:praktikum_peserta_create'))
        self.assertFalse(list_response.context['can_manage_peserta'])
        self.assertNotContains(list_response, 'class="participant-modal fixed')

    def test_asisten_tidak_dapat_mengelola_peserta_matkul_lain(self):
        self.login_asisten_for_matkul()
        matkul_lain = MataKuliahAsleb.objects.create(
            kode='PESERTA-LAIN',
            nama='Mata Kuliah Asisten Lain',
            dosen='Dosen Lain',
            kelas='TIF-99',
        )
        peserta_sendiri = PesertaPraktikum.objects.create(
            matkul=self.matkul, nim='0640020101', nama='Peserta Sendiri',
        )
        peserta_lain = PesertaPraktikum.objects.create(
            matkul=matkul_lain, nim='0640020102', nama='Peserta Asisten Lain',
        )

        edit_response = self.client.get(
            reverse('asleb:praktikum_peserta_update', args=[peserta_lain.pk]),
        )
        delete_response = self.client.post(reverse('asleb:praktikum_peserta_bulk_delete'), {
            'matkul_id': self.matkul.pk,
            'peserta_ids': [peserta_sendiri.pk, peserta_lain.pk],
        })

        self.assertEqual(edit_response.status_code, 404)
        self.assertRedirects(
            delete_response,
            f'{reverse("asleb:praktikum_mahasiswa_list")}?matkul={self.matkul.pk}',
        )
        self.assertFalse(PesertaPraktikum.objects.filter(pk=peserta_sendiri.pk).exists())
        self.assertTrue(PesertaPraktikum.objects.filter(pk=peserta_lain.pk).exists())

    def test_export_nilai_praktikum_excel(self):
        peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Nilai')
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan',
            file=SimpleUploadedFile('modul.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        HasilPraktikumMahasiswa.objects.create(
            peserta=peserta,
            modul=modul,
            tanggal_praktikum=date(2026, 7, 1),
            status_absensi='hadir',
            nilai_realtime=80,
            nilai_laporan=90,
            catatan='Baik',
            dicatat_oleh=self.pengguna,
        )
        modul_2 = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=2,
            judul='Array',
            file=SimpleUploadedFile('modul-2.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        HasilPraktikumMahasiswa.objects.create(
            peserta=peserta,
            modul=modul_2,
            tanggal_praktikum=date(2026, 7, 8),
            status_absensi='hadir',
            nilai_realtime=90,
            nilai_laporan=100,
            dicatat_oleh=self.pengguna,
        )

        response = self.client.get(reverse('asleb:praktikum_nilai_export'), {'matkul': self.matkul.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertTrue(response.content.startswith(b'PK'))
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), 1)
            workbook_bytes = archive.read(names[0])
        with zipfile.ZipFile(BytesIO(workbook_bytes)) as workbook:
            sheet = workbook.read('xl/worksheets/sheet1.xml').decode()
        self.assertIn('Modul 1', sheet)
        self.assertIn('Modul 2', sheet)
        self.assertIn('Total Nilai', sheet)
        self.assertIn('Rata-rata Nilai', sheet)
        self.assertIn('85.00', sheet)
        self.assertIn('95.00', sheet)
        self.assertIn('180.00', sheet)
        self.assertIn('90.00', sheet)

    def test_export_nilai_semua_matkul_dipisah_dalam_zip(self):
        matkul_lain = MataKuliahAsleb.objects.create(
            nama='Pemrograman Web',
            kode='IF202',
            kelas='TIF-02',
            dosen='Bu Dosen',
        )
        peserta_1 = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Satu')
        peserta_2 = PesertaPraktikum.objects.create(matkul=matkul_lain, nim='0640020100', nama='Mahasiswa Dua')
        modul_1 = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan',
            file=SimpleUploadedFile('modul-1.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        modul_2 = ModulPraktikum.objects.create(
            matkul=matkul_lain,
            nomor=1,
            judul='HTML',
            file=SimpleUploadedFile('modul-web.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        HasilPraktikumMahasiswa.objects.create(peserta=peserta_1, modul=modul_1, nilai_realtime=80, nilai_laporan=90)
        HasilPraktikumMahasiswa.objects.create(peserta=peserta_2, modul=modul_2, nilai_realtime=70, nilai_laporan=80)

        response = self.client.get(reverse('asleb:praktikum_nilai_export'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            names = archive.namelist()
        self.assertEqual(len(names), len(set(names)))
        self.assertGreaterEqual(len(names), 2)
        self.assertTrue(all(name.endswith('.xlsx') for name in names))

    def test_hapus_semua_peserta_mengosongkan_daftar_dan_menyimpan_riwayat_nilai(self):
        self.login_asisten_for_matkul()
        peserta_dengan_nilai = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Nilai')
        peserta_tanpa_nilai = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020100', nama='Mahasiswa Kosong')
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan',
            file=SimpleUploadedFile('modul.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        HasilPraktikumMahasiswa.objects.create(peserta=peserta_dengan_nilai, modul=modul, nilai_realtime=80, nilai_laporan=90)

        response = self.client.post(reverse('asleb:praktikum_peserta_delete_all', args=[self.matkul.pk]))

        self.assertRedirects(response, f'{reverse("asleb:praktikum_mahasiswa_list")}?matkul={self.matkul.pk}')
        peserta_dengan_nilai.refresh_from_db()
        self.assertFalse(peserta_dengan_nilai.aktif)
        self.assertFalse(PesertaPraktikum.objects.filter(pk=peserta_tanpa_nilai.pk).exists())
        self.assertTrue(HasilPraktikumMahasiswa.objects.filter(peserta=peserta_dengan_nilai).exists())

    def test_hapus_semua_peserta_ajax_memberi_respons_json(self):
        self.login_asisten_for_matkul()
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul, nim='0640020101', nama='Mahasiswa AJAX'
        )

        response = self.client.post(
            reverse('asleb:praktikum_peserta_delete_all', args=[self.matkul.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.assertTrue(response.json()['deleted_all'])
        self.assertFalse(PesertaPraktikum.objects.filter(pk=peserta.pk).exists())

    def test_laboran_tidak_dapat_mengisi_absensi_atau_nilai_melalui_form_asleb(self):
        peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Nilai')
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan',
            file=SimpleUploadedFile('modul.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )

        response = self.client.post(
            reverse('asleb:praktikum_nilai', args=[self.matkul.pk, modul.pk]),
            {
                'tanggal_praktikum': '2026-07-01',
                f'peserta-{peserta.pk}-status_absensi': 'hadir',
                f'peserta-{peserta.pk}-nilai_realtime': '80',
                f'peserta-{peserta.pk}-nilai_laporan': '90',
                f'peserta-{peserta.pk}-catatan': 'Stabil',
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(HasilPraktikumMahasiswa.objects.filter(peserta=peserta, modul=modul).exists())

    def test_peserta_dinonaktifkan_saat_periode_berakhir_dan_nilai_tetap_terhubung(self):
        today = timezone.localdate()
        period = PeriodeAsleb.objects.create(
            tahun=today.year,
            semester=1 if today.month <= 6 else 2,
            mulai=today - timedelta(days=120),
            selesai=today - timedelta(days=1),
            pendaftaran_mulai=today - timedelta(days=150),
            pendaftaran_selesai=today - timedelta(days=130),
        )
        self.asleb.periode_aktif = period
        self.asleb.status = 'aktif'
        self.asleb.matkul = str(self.matkul)
        self.asleb.save(update_fields=['periode_aktif', 'status', 'matkul'])
        Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='asleb-expired@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020099', nama='Mahasiswa Nilai')
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=2,
            judul='Percabangan',
            file=SimpleUploadedFile('modul2.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        hasil = HasilPraktikumMahasiswa.objects.create(
            peserta=peserta,
            modul=modul,
            tanggal_praktikum=date(2026, 7, 2),
            status_absensi='hadir',
            nilai=90,
        )

        sync_expired_asleb_periods(today)

        self.assertTrue(PesertaPraktikum.objects.filter(pk=peserta.pk, aktif=False).exists())
        hasil.refresh_from_db()
        self.assertEqual(hasil.peserta, peserta)
        self.assertEqual(hasil.peserta_nim, '0640020099')
        self.assertEqual(hasil.peserta_nama, 'Mahasiswa Nilai')
        self.assertEqual(hasil.nilai, 90)

    def test_periode_berakhir_memfinalisasi_operasional_tanpa_menghapus_histori(self):
        today = timezone.localdate()
        period = PeriodeAsleb.objects.create(
            tahun=today.year,
            semester=1 if today.month <= 6 else 2,
            mulai=today - timedelta(days=120),
            selesai=today - timedelta(days=1),
            pendaftaran_mulai=today - timedelta(days=150),
            pendaftaran_selesai=today - timedelta(days=130),
        )
        akun_aslab = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='cleanup-aslab@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        self.asleb.periode_aktif = period
        self.asleb.status = 'aktif'
        self.asleb.matkul = str(self.matkul)
        self.asleb.save(update_fields=['periode_aktif', 'status', 'matkul'])
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            periode=period,
            status='digenerate',
        )
        peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='0640020101', nama='Peserta Lama')
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=3,
            judul='Looping',
            file=SimpleUploadedFile('modul3.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        jadwal = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul),
            kelas=self.matkul.kelas,
            ruangan=self.test_room,
            pengampu=self.asleb.nama,
            hari='senin',
            waktu_mulai='08:00',
            waktu_selesai='09:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            modul_praktikum=modul,
            tanggal_praktikum=today - timedelta(days=5),
            modul=3,
            file_modul=SimpleUploadedFile('absensi-modul.pdf', b'%PDF-1.4', content_type='application/pdf'),
            bukti_video=SimpleUploadedFile('video.mp4', b'video', content_type='video/mp4'),
        )
        AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            tanggal_absensi=today - timedelta(days=5),
            foto_absensi=SimpleUploadedFile('foto.jpg', b'foto', content_type='image/jpeg'),
        )
        PengingatAbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            tanggal=today - timedelta(days=5),
            tahap=1,
        )
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Laporan Modul 3',
            matkul=self.matkul,
            modul=modul,
            batas_pengumpulan=timezone.now() + timedelta(days=1),
            dibuat_oleh=akun_aslab,
        )
        PengumpulanLaporanPraktikum.objects.create(
            tugas=tugas,
            peserta=peserta,
            file_laporan=SimpleUploadedFile('laporan.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        change_request = PermintaanPerubahanJadwal.objects.create(
            jadwal=jadwal,
            matkul=self.matkul,
            ruangan=self.test_room,
            hari='selasa',
            waktu_mulai='10:00',
            waktu_selesai='11:00',
            diajukan_oleh=akun_aslab,
        )

        sync_expired_asleb_periods(today)

        akun_aslab.refresh_from_db()
        self.asleb.refresh_from_db()
        self.assertEqual(akun_aslab.role, 'mahasiswa')
        self.assertEqual(self.asleb.status, 'nonaktif')
        self.assertTrue(ModulPraktikum.objects.filter(pk=modul.pk).exists())
        self.assertTrue(PesertaPraktikum.objects.filter(pk=peserta.pk).exists())
        self.assertTrue(AbsensiAsleb.objects.filter(asleb=self.asleb).exists())
        self.assertTrue(AbsensiMasukAsleb.objects.filter(asleb=self.asleb).exists())
        self.assertTrue(PengingatAbsensiAsleb.objects.filter(asleb=self.asleb).exists())
        self.assertTrue(TugasLaporanPraktikum.objects.filter(pk=tugas.pk).exists())
        self.assertTrue(PengumpulanLaporanPraktikum.objects.filter(tugas=tugas).exists())
        self.assertTrue(JadwalPraktikum.objects.filter(pk=jadwal.pk).exists())
        self.assertTrue(PermintaanPerubahanJadwal.objects.filter(jadwal=jadwal).exists())
        tugas.refresh_from_db()
        peserta.refresh_from_db()
        change_request.refresh_from_db()
        self.assertFalse(tugas.aktif)
        self.assertFalse(peserta.aktif)
        self.assertEqual(change_request.status, 'ditolak')
        pengalaman = PengalamanPengguna.objects.get(pengguna=akun_aslab, otomatis=True)
        self.assertIn(str(self.matkul), pengalaman.deskripsi)

    def test_forced_deactivation_preserves_completed_operational_attendance(self):
        jadwal = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul),
            kelas=self.matkul.kelas,
            ruangan=self.test_room,
            pengampu=self.asleb.nama,
            hari='senin',
            waktu_mulai='08:00',
            waktu_selesai='09:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        attendance = AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            tanggal_absensi=timezone.localdate(),
            foto_absensi=SimpleUploadedFile('foto.jpg', b'foto', content_type='image/jpeg'),
        )
        original_asleb_id = attendance.asleb_id
        original_jadwal_id = attendance.jadwal_id
        original_date = attendance.tanggal_absensi
        original_status = attendance.status

        deactivate_asleb_membership(
            self.asleb,
            forced=True,
            reason='Mengundurkan diri',
            acted_by=self.pengguna,
        )

        attendance.refresh_from_db()
        self.assertEqual(attendance.asleb_id, original_asleb_id)
        self.assertEqual(attendance.jadwal_id, original_jadwal_id)
        self.assertEqual(attendance.tanggal_absensi, original_date)
        self.assertEqual(attendance.status, original_status)

    def test_honor_asleb_mengikuti_rumus_excel(self):
        self.create_pendaftaran_history(self.asleb.nim, 3)

        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            level='junior',
            jumlah_praktikum=2,
            total_pertemuan=10,
            pic_transfer='Faiz',
            status='diproses',
        )

        self.assertEqual(honor.total_jam_terealisasi, 140)
        self.assertEqual(honor.total_akhir, 140)
        self.assertEqual(honor.level, 'senior')
        self.assertEqual(honor.honor_per_jam, 8000)
        self.assertEqual(honor.jumlah, 1120000)
        self.assertEqual(honor.metode_transfer, 'bni')
        self.assertEqual(honor.nomor_transfer, '123456789')
        self.assertEqual(honor.nama_pemilik_transfer, 'Riwayat Asleb 3')

    def test_honor_mengalikan_jumlah_modul_pertemuan_dan_tujuh_jam(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            jumlah_praktikum=2,
            total_pertemuan=3,
            status='diproses',
        )

        self.assertEqual(honor.level, 'junior')
        self.assertEqual(honor.total_jam_terealisasi, 42)
        self.assertEqual(honor.total_akhir, 42)
        self.assertEqual(honor.honor_per_jam, 7000)
        self.assertEqual(honor.jumlah, 294000)

    def test_asisten_lab_hanya_melihat_honor_milik_sendiri_tanpa_aksi_pengelola(self):
        asisten_user = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='asisten-honor@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        asleb_lain = Asleb.objects.create(
            nama='Asisten Lab Lain',
            nim='2301999',
            no_hp='081200009999',
            email='asisten-lain@std.trisakti.ac.id',
            program_studi='Informatika',
            semester=5,
            tanggal_bergabung=date(2026, 6, 22),
        )
        honor_sendiri = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 7, 1),
            total_pertemuan=3,
            status='dibayar',
            tanggal_transfer=date(2026, 8, 1),
            bukti_transfer='honor_asleb/test.png',
            pic_transfer='Laboran',
        )
        honor_lain = HonorAsleb.objects.create(
            asleb=asleb_lain,
            bulan=date(2026, 7, 1),
            total_pertemuan=4,
            status='dibayar',
            tanggal_transfer=date(2026, 8, 1),
            bukti_transfer='honor_asleb/test.png',
            pic_transfer='Laboran',
        )
        session = self.client.session
        session['pengguna_id'] = asisten_user.pk
        session.save()

        response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-07'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.asleb.nama)
        self.assertNotContains(response, asleb_lain.nama)
        self.assertContains(response, 'Honor sebelum potongan')
        self.assertContains(response, 'Biaya admin')
        self.assertContains(response, 'Total setelah potongan')
        self.assertNotContains(response, reverse('asleb:honor_update', args=[honor_sendiri.pk]))
        self.assertNotContains(response, reverse('asleb:honor_confirm_transfer', args=[honor_sendiri.pk]))
        self.assertNotContains(response, reverse('asleb:honor_update', args=[honor_lain.pk]))

    def test_asisten_lab_tidak_bisa_mengakses_edit_honor_melalui_url(self):
        asisten_user = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='asisten-honor-url@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567898',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 7, 1),
            total_pertemuan=3,
        )
        session = self.client.session
        session['pengguna_id'] = asisten_user.pk
        session.save()

        response = self.client.get(reverse('asleb:honor_update', args=[honor.pk]))

        self.assertRedirects(response, reverse('dashboard:home'))

    def test_laboran_tidak_bisa_mengubah_atau_menghapus_honor_laboran_lain(self):
        laboran_lain = Pengguna.objects.create(
            nama_pengguna='Laboran Lain',
            nim_nik='LAB-LAIN-01',
            email='laboran-lain@example.com',
            password='rahasia123',
            no_hp='081200000001',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 7, 1),
            total_pertemuan=3,
            status='diproses',
            assigned_laboran=laboran_lain,
        )

        edit_response = self.client.get(reverse('asleb:honor_update', args=[honor.pk]))
        delete_response = self.client.post(reverse('asleb:honor_delete', args=[honor.pk]))

        self.assertEqual(edit_response.status_code, 404)
        self.assertEqual(delete_response.status_code, 404)
        self.assertTrue(HonorAsleb.objects.filter(pk=honor.pk).exists())

    def test_honor_yang_sudah_dibayar_tidak_bisa_diubah_atau_dihapus(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 7, 1),
            total_pertemuan=3,
            status='dibayar',
            assigned_laboran=self.pengguna,
            tanggal_transfer=date(2026, 7, 31),
            pic_transfer=self.pengguna.nama_pengguna,
            bukti_transfer=SimpleUploadedFile(
                'bukti-terkunci.pdf',
                b'%PDF-1.4\n%%EOF',
                content_type='application/pdf',
            ),
        )

        edit_response = self.client.get(reverse('asleb:honor_update', args=[honor.pk]))
        delete_response = self.client.post(reverse('asleb:honor_delete', args=[honor.pk]))

        self.assertEqual(edit_response.status_code, 404)
        self.assertEqual(delete_response.status_code, 404)
        self.assertTrue(HonorAsleb.objects.filter(pk=honor.pk, status='dibayar').exists())
        list_response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-07'})
        self.assertEqual(list_response.status_code, 200)
        self.assertNotContains(list_response, reverse('asleb:honor_update', args=[honor.pk]))
        self.assertContains(list_response, '<details data-honor-details', html=False)
        self.assertContains(list_response, 'Lihat detail honor')
        self.assertContains(list_response, 'Sudah dibayar')

    def test_honor_baru_langsung_diproses_tanpa_pilihan_draft(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 7, 1),
            total_pertemuan=1,
            assigned_laboran=self.pengguna,
        )

        self.assertEqual(honor.status, 'diproses')
        self.assertNotIn('draft', dict(HonorAsleb.STATUS_CHOICES))
        response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-07'})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '<option value="draft">', html=False)

    def test_honor_asleb_dua_periode_masih_junior(self):
        self.create_pendaftaran_history(self.asleb.nim, 2)

        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            level='senior',
            jumlah_praktikum=1,
            total_pertemuan=3,
            pic_transfer='Faiz',
            status='diproses',
        )

        self.assertEqual(honor.level, 'junior')
        self.assertEqual(honor.honor_per_jam, 7000)
        self.assertEqual(honor.jumlah, 147000)

    def test_honor_bank_lain_dipotong_dua_ribu_lima_ratus(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            total_pertemuan=3,
            metode_transfer='bank_lain',
            nomor_transfer='1234567890',
        )

        self.assertEqual(honor.biaya_admin, 2500)
        self.assertEqual(honor.jumlah, 144500)

    def test_honor_ewallet_dipotong_seribu_lima_ratus(self):
        for metode in ('shopeepay', 'gopay', 'ovo'):
            honor = HonorAsleb.objects.create(
                asleb=self.asleb,
                bulan=date(2026, 5, 1),
                total_pertemuan=3,
                metode_transfer=metode,
                nomor_transfer='081234567890',
            )
            self.assertEqual(honor.biaya_admin, 1500)
            self.assertEqual(honor.jumlah, 145500)
            honor.delete()

    def test_honor_bni_dan_dana_tanpa_potongan(self):
        for metode in ('bni', 'dana'):
            honor = HonorAsleb.objects.create(
                asleb=self.asleb,
                bulan=date(2026, 6, 1),
                total_pertemuan=3,
                metode_transfer=metode,
                nomor_transfer='081234567890',
            )
            self.assertEqual(honor.biaya_admin, 0)
            self.assertEqual(honor.jumlah, 147000)
            honor.delete()

    def test_biaya_admin_dapat_diubah_dan_menghitung_ulang_honor_belum_dibayar(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb, bulan=date(2026, 6, 1), total_pertemuan=3,
            metode_transfer='bank_lain', nomor_transfer='BCA 123456789', status='diproses',
        )
        response = self.client.post(reverse('asleb:honor_transfer_fees'), {
            'biaya_bni': 0,
            'biaya_bank_lain': 3000,
            'biaya_dana': 0,
            'biaya_shopeepay': 2000,
            'biaya_gopay': 2000,
            'biaya_ovo': 2000,
        })

        self.assertRedirects(response, reverse('asleb:honor_list'))
        honor.refresh_from_db()
        self.assertEqual(honor.biaya_admin, 3000)
        self.assertEqual(honor.jumlah, 144000)

    def test_honor_list_page_loads(self):
        self.create_pendaftaran_history(self.asleb.nim, 1)

        HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            level='junior',
            jumlah_praktikum=1,
            total_pertemuan=3,
            pic_transfer='Faiz',
            status='diproses',
        )

        response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-04'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rekap Honorarium Aslab')
        self.assertContains(response, 'Tarif per Jam')
        self.assertContains(response, 'Junior')
        self.assertContains(response, 'Senior')
        self.assertContains(response, 'Rp 8.000')
        self.assertContains(response, 'Siti Nurhaliza')
        self.assertContains(response, 'Rp 147.000')
        self.assertContains(response, '123456789')
        self.assertContains(response, 'Detail Perhitungan')
        self.assertContains(response, '3 pertemuan')
        self.assertNotContains(response, '1 modul × 3 pertemuan')
        self.assertContains(response, '1 × 3 × 7 = 21 jam')
        self.assertContains(response, 'Periode ke-1 · Junior')
        self.assertContains(response, 'Honor bersih = Rp 147.000')
        active_links = [link['title'] for link in response.context['sidebar_links'] if link['active']]
        self.assertEqual(active_links, ['Asisten Laboratorium'])
        asleb_group = next(link for link in response.context['sidebar_links'] if link['title'] == 'Asisten Laboratorium')
        self.assertEqual([child['title'] for child in asleb_group['children'] if child['active']], ['Rekap Honorarium'])

    def test_honor_list_tanpa_parameter_hanya_menghitung_bulan_aktif(self):
        current_month = timezone.localdate().replace(day=1)
        previous_month = (current_month - timedelta(days=1)).replace(day=1)
        current_honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=current_month,
            total_pertemuan=1,
            status='diproses',
        )
        HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=previous_month,
            total_pertemuan=2,
            status='diproses',
        )

        response = self.client.get(reverse('asleb:honor_list'))

        self.assertEqual(response.context['total_honor'], current_honor.jumlah_rupiah)
        self.assertEqual(
            response.context['total_honor_kotor'],
            f'Rp {current_honor.total_honor:,.0f}'.replace(',', '.'),
        )
        self.assertEqual(response.context['selected_bulan'], current_month.strftime('%Y-%m'))
        self.assertContains(response, f'Total Honor Seluruh Aslab · {month_year_label(current_month)}')

    def test_generate_surat_menyediakan_pilihan_bulan_dan_default_bulan_sebelumnya(self):
        current_month = timezone.localdate().replace(day=1)
        previous_month = (current_month - timedelta(days=1)).replace(day=1)

        response = self.client.get(reverse('asleb:surat_honor_generate'))
        form = response.context['form']

        self.assertEqual(form.initial['bulan'], previous_month.strftime('%Y-%m'))
        self.assertEqual(form.fields['bulan'].widget.__class__.__name__, 'Select')
        choice_values = [value for value, _label in form.fields['bulan'].widget.choices]
        self.assertIn(previous_month.strftime('%Y-%m'), choice_values)

    def test_download_surat_tidak_mengaktifkan_loading_navigasi(self):
        surat = SuratHonorAsleb.objects.create(
            bulan=date(2026, 9, 1),
            nomor_surat='001/HON/IX/2026',
            tanggal_surat=date(2026, 10, 1),
            perihal='Honor September',
            dibuat_oleh=self.pengguna,
            total_honor=0,
            jumlah_asleb=0,
            file_pdf=SimpleUploadedFile('honor-september.pdf', b'%PDF-1.4\n%%EOF'),
        )

        response = self.client.get(reverse('asleb:surat_honor_list'))

        download_url = reverse('asleb:surat_honor_download', args=[surat.pk])
        self.assertContains(
            response,
            f'href="{download_url}" data-no-global-loading="true" data-no-page-transition="true"',
            html=False,
        )

    def test_asisten_lab_melihat_menu_rekap_honorarium_pribadi(self):
        self.login_asisten_for_matkul()

        response = self.client.get(reverse('asleb:honor_list'))

        self.assertEqual(response.status_code, 200)
        asleb_group = next(
            link for link in response.context['sidebar_links']
            if link['title'] == 'Asisten Laboratorium'
        )
        self.assertIn('Rekap Honorarium', [child['title'] for child in asleb_group['children']])

    def test_ringkasan_honor_global_dan_transfer_per_laboran(self):
        laboran_lain = Pengguna.objects.create(
            nama_pengguna='Laboran Dua', nim_nik='LAB-TF-02',
            email='laboran-tf-02@example.com', password='rahasia123',
            no_hp='081200000002', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='laboran', is_verified=True,
        )
        asleb_lain = Asleb.objects.create(
            nama='Aslab Kedua', nim='2301002', no_hp='081234567891',
            email='aslab-kedua@example.com', program_studi='Informatika',
            matkul='Basis Data', semester=4, tanggal_bergabung=date(2026, 6, 22),
        )
        HonorAsleb.objects.create(
            asleb=self.asleb, bulan=date(2026, 4, 1), total_pertemuan=3,
            assigned_laboran=self.pengguna,
        )
        HonorAsleb.objects.create(
            asleb=asleb_lain, bulan=date(2026, 4, 1), total_pertemuan=3,
            assigned_laboran=laboran_lain,
        )

        response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-04'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context['honor_list']).__len__(), 1)
        self.assertEqual(response.context['total_honor'], 'Rp 294.000')
        summary = {
            item['laboran'].pk: item
            for item in response.context['laboran_transfer_summary']
        }
        self.assertEqual(summary[self.pengguna.pk]['total'], 'Rp 147.000')
        self.assertEqual(summary[laboran_lain.pk]['total'], 'Rp 147.000')
        self.assertEqual(summary[self.pengguna.pk]['count'], 1)
        self.assertEqual(summary[laboran_lain.pk]['count'], 1)

    def test_export_excel_honor_memuat_seluruh_aslab_bukan_hanya_tugas_laboran_login(self):
        laboran_lain = Pengguna.objects.create(
            nama_pengguna='Laboran Ekspor Dua', nim_nik='LAB-EXPORT-02',
            email='laboran-export-02@example.com', password='rahasia123',
            no_hp='081200000102', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='laboran', is_verified=True,
        )
        asleb_lain = Asleb.objects.create(
            nama='Aslab Ekspor Kedua', nim='2301102', no_hp='081234567991',
            email='aslab-export-kedua@example.com', program_studi='Informatika',
            matkul='Basis Data', semester=4, tanggal_bergabung=date(2026, 6, 22),
        )
        HonorAsleb.objects.create(
            asleb=self.asleb, bulan=date(2026, 4, 1), jumlah_praktikum=1,
            total_pertemuan=3, assigned_laboran=self.pengguna,
        )
        HonorAsleb.objects.create(
            asleb=asleb_lain, bulan=date(2026, 4, 1), jumlah_praktikum=2,
            total_pertemuan=4, assigned_laboran=laboran_lain,
        )

        response = self.client.get(reverse('asleb:honor_export_excel'), {'bulan': '2026-04'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        self.assertIn('rekap-honorarium-aslab-2026-04.xlsx', response['Content-Disposition'])
        with zipfile.ZipFile(BytesIO(response.content)) as workbook:
            worksheet = workbook.read('xl/worksheets/sheet1.xml').decode()
        for header in (
            'No', 'Nama', 'NIM', 'Jumlah Praktikum', 'Status Junior/Senior',
            'Total Pertemuan', 'Total Jam Terealisasi', 'Total Jam Dibayar',
            'Honor/Jam', 'Total Honor', 'PIC Transfer',
        ):
            self.assertIn(header, worksheet)
        self.assertIn(self.asleb.nama, worksheet)
        self.assertIn(asleb_lain.nama, worksheet)
        self.assertIn(self.pengguna.nama_pengguna, worksheet)
        self.assertIn(laboran_lain.nama_pengguna, worksheet)

        page_response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-04'})
        self.assertContains(page_response, 'Ekspor Excel')
        self.assertContains(page_response, 'data-no-global-loading="true"')
        self.assertContains(page_response, 'bulan=2026-04')

    def test_konfirmasi_transfer_honor_menyimpan_bukti_dan_status_dibayar(self):
        asisten_user = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='siti.aslab@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
            is_verified=True,
        )
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            jumlah_praktikum=1,
            total_pertemuan=3,
            status='diproses',
            assigned_laboran=self.pengguna,
        )
        bukti = SimpleUploadedFile(
            'bukti-tf.pdf',
            b'%PDF-1.4\n% bukti transfer\n%%EOF',
            content_type='application/pdf',
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('asleb:honor_confirm_transfer', args=[honor.pk]), {
                'tanggal_transfer': '2026-04-30',
                'pic_transfer': 'Lab Admin',
                'bukti_transfer': bukti,
            })

        self.assertRedirects(response, reverse('asleb:honor_list'))
        honor.refresh_from_db()
        self.assertEqual(honor.status, 'dibayar')
        self.assertEqual(honor.pic_transfer, self.pengguna.nama_pengguna)
        self.assertTrue(honor.bukti_transfer)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [asisten_user.email])
        self.assertIn('Sudah Ditransfer', mail.outbox[0].subject)
        self.assertIn('Rp 147.000', mail.outbox[0].body)
        self.assertIn('30 April 2026', mail.outbox[0].body)
        self.assertEqual(len(mail.outbox[0].attachments), 1)
        self.assertEqual(mail.outbox[0].attachments[0][0], 'bukti-tf.pdf')
        self.assertTrue(bytes(mail.outbox[0].attachments[0][1]).startswith(b'%PDF-1.4'))

        archive_response = self.client.get(
            reverse('asleb:honor_proofs_download_all'),
            {'bulan': '2026-04'},
        )
        self.assertEqual(archive_response.status_code, 200)
        self.assertEqual(archive_response['Content-Type'], 'application/vnd.rar')
        self.assertIn('.rar', archive_response['Content-Disposition'])
        self.assertIn('2026-04', archive_response['Content-Disposition'])
        self.assertTrue(archive_response.content.startswith(b'Rar!\x1a\x07\x00'))
        self.assertIn(b'2026-04/siti-nurhaliza-2301001.pdf', archive_response.content)
        self.assertIn(b'%PDF-1.4', archive_response.content)

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('asleb:honor_confirm_transfer', args=[honor.pk]), {
                'tanggal_transfer': '2026-04-30',
                'bukti_transfer': SimpleUploadedFile('ulang.jpg', b'ulang', content_type='image/jpeg'),
            })
        self.assertEqual(len(mail.outbox), 1)

    @patch('apps.asleb.views.generate_surat_honor_pdf', return_value=b'%PDF-1.4\n%%EOF')
    def test_generate_surat_hanya_mencakup_aslab_dengan_jam_terealisasi(self, pdf_mock):
        active_without_honor = Asleb.objects.create(
            nama='Aslab Aktif Kedua',
            nim='HON-ACTIVE-2',
            no_hp='081200000002',
            program_studi='Informatika',
            semester=5,
            tanggal_bergabung=date(2026, 7, 1),
            status='aktif',
        )
        inactive = Asleb.objects.create(
            nama='Aslab Nonaktif',
            nim='HON-INACTIVE',
            no_hp='081200000003',
            program_studi='Informatika',
            semester=7,
            tanggal_bergabung=date(2025, 7, 1),
            status='nonaktif',
        )
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            tanggal_praktikum=date(2026, 10, 1),
            modul=1,
            materi_praktikum='Pertemuan pertama',
        )

        response = self.client.post(reverse('asleb:surat_honor_generate'), {
            'bulan': '2026-10',
            'nomor_surat': '001/HON/X/2026',
            'tanggal_surat': '2026-10-31',
            'perihal': 'Honor Oktober',
        })

        self.assertRedirects(response, reverse('asleb:surat_honor_list'))
        surat = SuratHonorAsleb.objects.get()
        self.assertSetEqual(
            set(surat.honors.values_list('asleb_id', flat=True)),
            {self.asleb.pk},
        )
        self.assertEqual(surat.jumlah_asleb, 1)
        self.assertFalse(HonorAsleb.objects.filter(asleb=inactive, bulan=date(2026, 10, 1)).exists())
        generated_honors = pdf_mock.call_args.kwargs['honors']
        self.assertEqual([honor.asleb.nama for honor in generated_honors], [self.asleb.nama])

    def test_surat_honor_memakai_nama_lab_resmi_2026(self):
        for code, name in {
            'LAB-PRG': 'Laboratorium Pemrograman',
            'LAB-RPL': 'Laboratorium Rekayasa Perangkat Lunak',
            'LAB-SKI': 'Laboratorium Infrastruktur',
            'LAB-SDA': 'Laboratorium Bisnis Digital dan Analitik Data (Digital Business & Data Analytics Laboratory)',
            'LAB-RD': 'Laboratorium Sistem Cerdas',
        }.items():
            with self.subTest(code=code):
                room = RuanganLab.objects.get(kode=code)
                course = MataKuliahAsleb(laboratorium=room)
                self.assertEqual(classify_laboratorium(course), name)

        pdf = generate_surat_honor_pdf([], '001/HON/XI/2026', date(2026, 11, 6), date(2026, 11, 1), 'Honor Aslab')
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_lampiran_surat_menampilkan_total_honor_bersih(self):
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 10, 1),
            jumlah_praktikum=1,
            total_pertemuan=3,
            status='diproses',
        )

        story = build_lampiran_page(build_styles(), 'Laboratorium Pemrograman', [honor], 'Oktober 2026')
        table = story[-3]

        self.assertEqual(table._cellvalues[0][-1].text, 'TOTAL HONOR')
        self.assertEqual(table._cellvalues[1][-1].text, honor.jumlah_rupiah)

    @patch('apps.asleb.surat_honor.SimpleDocTemplate.build')
    @patch('apps.asleb.surat_honor.build_lampiran_page', return_value=[])
    def test_pdf_surat_memisahkan_lampiran_sesuai_lab_dan_semua_matkul_aslab(self, lampiran_mock, _build_mock):
        lab_pemrograman = RuanganLab.objects.get(kode='LAB-PRG')
        lab_rpl = RuanganLab.objects.get(kode='LAB-RPL')
        self.matkul.laboratorium = lab_pemrograman
        self.matkul.save(update_fields=['laboratorium'])
        assignment = self.create_active_assignment()
        pemrograman_web = MataKuliahAsleb.objects.create(
            kode='PW_TEST_SURAT',
            kode_mk='IKG6305',
            nama='Pemrograman Web',
            dosen='Yunia Ningish, M.Kom',
            kelas='SI-01',
            laboratorium=lab_rpl,
        )
        AslabAssignment.objects.create(
            slot=AslabSlot.objects.create(
                periode=assignment.slot.periode,
                matkul=pemrograman_web,
                nomor=1,
            ),
            asleb=self.asleb,
            mulai_pada=assignment.slot.periode.mulai,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 10, 1),
            jumlah_praktikum=1,
            total_pertemuan=2,
            status='diproses',
        )

        generate_surat_honor_pdf(
            honors=[honor],
            nomor_surat='001/HON/X/2026',
            tanggal_surat=date(2026, 10, 31),
            bulan=date(2026, 10, 1),
            perihal='Honor Oktober',
        )

        self.assertEqual(lampiran_mock.call_count, 2)
        calls_by_lab = {call.args[1]: call.args[2] for call in lampiran_mock.call_args_list}
        self.assertSetEqual(set(calls_by_lab), {
            'Laboratorium Pemrograman',
            'Laboratorium Rekayasa Perangkat Lunak',
        })
        programming_row = calls_by_lab['Laboratorium Pemrograman'][0]
        rpl_row = calls_by_lab['Laboratorium Rekayasa Perangkat Lunak'][0]
        self.assertEqual(programming_row.honor, honor)
        self.assertEqual(programming_row.matkul_labels, (self.matkul.nama,))
        self.assertEqual(rpl_row.honor, honor)
        self.assertEqual(rpl_row.matkul_labels, (pemrograman_web.nama,))

    @patch('apps.asleb.views.get_total_honor_attendance_count', return_value=2)
    @patch('apps.asleb.views.generate_surat_honor_pdf', return_value=b'%PDF-1.4\n%%EOF')
    def test_honor_ditahan_visible_tetapi_tidak_dapat_dibayar_atau_masuk_surat(self, _pdf, _attendance):
        assignment = self.create_active_assignment()
        from apps.pendaftaran_asleb.replacement_services import end_assignment_for_replacement
        end_assignment_for_replacement(
            assignment_id=assignment.pk, actor=self.pengguna, reason_type='resignation',
            reason='Mengundurkan diri', effective_date=date(2026, 10, 5),
        )

        held = HonorAsleb.objects.create(
            asleb=self.asleb, bulan=date(2026, 10, 1), total_pertemuan=3,
            status='diproses', assigned_laboran=self.pengguna,
        )
        other = Asleb.objects.create(
            nama='Aslab Tidak Ditahan', nim='HON-FREE', no_hp='0812',
            program_studi='Informatika', semester=5, tanggal_bergabung=date(2026, 7, 1),
        )
        eligible = HonorAsleb.objects.create(
            asleb=other, bulan=date(2026, 10, 1), total_pertemuan=2,
            status='diproses', assigned_laboran=self.pengguna,
        )
        self.assertFalse(HonorReassignment.objects.filter(honor=held).exists())

        response = self.client.get(reverse('asleb:honor_list'), {'bulan': '2026-10'})
        self.assertContains(response, self.asleb.nama)
        self.assertContains(response, 'Ditahan - proses penggantian')
        self.assertNotContains(response, reverse('asleb:honor_confirm_transfer', args=[held.pk]))

        HonorAsleb.objects.filter(pk=held.pk).update(assigned_laboran=None)
        self.client.post(reverse('asleb:honor_auto_assign_transfers'), {'bulan': '2026-10'})
        held.refresh_from_db()
        self.assertIsNone(held.assigned_laboran)
        HonorAsleb.objects.filter(pk=held.pk).update(assigned_laboran=self.pengguna)

        self.client.post(reverse('asleb:honor_confirm_transfer', args=[held.pk]), {
            'tanggal_transfer': '2026-10-31', 'pic_transfer': 'Lab Laboran',
            'bukti_transfer': SimpleUploadedFile('bukti.jpg', b'bukti', content_type='image/jpeg'),
        })
        held.refresh_from_db()
        self.assertEqual(held.status, 'diproses')

        response = self.client.post(reverse('asleb:surat_honor_generate'), {
            'bulan': '2026-10', 'nomor_surat': '001/HON/X/2026',
            'tanggal_surat': '2026-10-31', 'perihal': 'Honor Oktober',
        })
        self.assertRedirects(response, reverse('asleb:surat_honor_list'))
        surat = SuratHonorAsleb.objects.get()
        self.assertEqual(list(surat.honors.all()), [eligible])
        self.assertFalse(HonorReassignment.objects.filter(honor=held).exists())

    def test_ttd_kepala_laboratorium_di_lampiran_rata_kanan(self):
        lab_name = next(iter(LAB_SIGNATURES))
        honor = HonorAsleb.objects.create(
            asleb=self.asleb,
            bulan=date(2026, 4, 1),
            jumlah_praktikum=1,
            total_pertemuan=3,
            status='diproses',
        )

        story = build_lampiran_page(build_styles(), lab_name, [honor], 'April 2026')
        signature_wrapper = story[-1]
        signature = signature_wrapper._cellvalues[0][1]

        self.assertEqual(signature_wrapper._colWidths[0] > signature_wrapper._colWidths[1], True)
        self.assertEqual(signature._cellvalues[0][0].style.alignment, TA_RIGHT)
        self.assertEqual(signature._cellvalues[2][0].style.alignment, TA_RIGHT)
        self.assertEqual(build_lab_signature(build_styles(), lab_name)._cellvalues[0][1]._cellvalues[2][0].text, LAB_SIGNATURES[lab_name])

    def test_absensi_menolak_modul_yang_sudah_dipakai(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan Struktur Data',
            file=SimpleUploadedFile('modul-1.pdf', b'isi modul', content_type='application/pdf'),
        )
        jadwal = self.create_active_schedule()
        first_form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul.pk,
                'pekerjaan': 'Membantu praktikum',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-1.png'),
                'bukti_video': SimpleUploadedFile('video-1.mp4', b'video 1', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal,
        )
        self.assertTrue(first_form.is_valid(), first_form.errors)
        first_absensi = first_form.save(commit=False)
        first_absensi.asleb = self.asleb
        first_absensi.save()

        second_form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul.pk,
                'pekerjaan': 'Membantu praktikum',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-2.png'),
                'bukti_video': SimpleUploadedFile('video-2.mp4', b'video 2', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal,
        )

        self.assertFalse(second_form.is_valid())
        self.assertIn('modul_praktikum', second_form.errors)

    def test_absensi_modul_yang_sama_boleh_dipakai_pada_periode_baru(self):
        old_period = PeriodeAsleb.objects.create(
            tahun=2025,
            semester=2,
            mulai=date(2025, 7, 1),
            selesai=date(2025, 12, 31),
            pendaftaran_mulai=date(2025, 7, 1),
            pendaftaran_selesai=date(2025, 7, 30),
        )
        current_period = PeriodeAsleb.objects.create(
            tahun=2026,
            semester=2,
            mulai=date(2026, 7, 1),
            selesai=date(2026, 12, 31),
            pendaftaran_mulai=date(2026, 7, 1),
            pendaftaran_selesai=date(2026, 7, 30),
        )
        self.asleb.periode_aktif = current_period
        self.asleb.matkul = str(self.matkul)
        self.asleb.save(update_fields=['periode_aktif', 'matkul', 'diperbarui_pada'])
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan Struktur Data',
            file=SimpleUploadedFile('modul-periode.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        jadwal = self.create_active_schedule()
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            periode=old_period,
            jadwal=jadwal,
            modul_praktikum=modul,
            tanggal_praktikum=date(2025, 8, 1),
            modul=1,
            materi_praktikum=modul.judul,
            file_modul=modul.file,
            bukti_foto=self.make_camera_photo('foto-periode-lama.png'),
            bukti_video=SimpleUploadedFile('video-periode-lama.mp4', b'video', content_type='video/mp4'),
        )

        form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul.pk,
                'pekerjaan': 'Membantu praktikum periode baru',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-periode-baru.png'),
                'bukti_video': SimpleUploadedFile('video-periode-baru.mp4', b'video', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal,
        )

        self.assertTrue(form.is_valid(), form.errors)
        attendance = form.save(commit=False)
        attendance.asleb = self.asleb
        attendance.save()
        self.assertEqual(attendance.periode, current_period)

    def test_laporan_praktikum_menampilkan_kartu_kelas_mahasiswa(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Kelas Laporan',
            nim_nik='0640020777',
            email='kelas-laporan@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567877',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        PesertaPraktikum.objects.create(
            matkul=self.matkul,
            pengguna=mahasiswa,
            nim=mahasiswa.nim_nik,
            nama=mahasiswa.nama_pengguna,
        )
        TugasLaporanPraktikum.objects.create(
            judul='Laporan Struktur Data',
            matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('asleb:laporan_tugas_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kelas Praktikum')
        self.assertContains(response, self.matkul.nama)
        self.assertContains(response, reverse('asleb:laporan_kelas_detail', args=[self.matkul.pk]))
        self.assertNotContains(response, 'data-classroom-workspace')
        self.assertEqual(response.context['classroom_cards'][0]['task_count'], 1)

        detail_response = self.client.get(reverse('asleb:laporan_kelas_detail', args=[self.matkul.pk]))
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, 'Kelas aktif')
        self.assertContains(detail_response, 'Laporan Struktur Data')
        self.assertNotContains(detail_response, 'Kelas Praktikum')

    def test_laporan_praktikum_mahasiswa_tidak_bisa_membuka_kelas_lain(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Terbatas',
            nim_nik='0640020888',
            email='kelas-terbatas@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567888',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        PesertaPraktikum.objects.create(
            matkul=self.matkul,
            pengguna=mahasiswa,
            nim=mahasiswa.nim_nik,
            nama=mahasiswa.nama_pengguna,
        )
        matkul_lain = MataKuliahAsleb.objects.create(
            kode='KELAS-LAIN-01',
            nama='Mata Kuliah Tidak Diikuti',
            dosen='Dosen Lain',
            kelas='TIF-09',
        )
        TugasLaporanPraktikum.objects.create(
            judul='Laporan Kelas Lain',
            matkul=matkul_lain,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('asleb:laporan_kelas_detail', args=[matkul_lain.pk]))

        self.assertEqual(response.status_code, 404)

    def test_laporan_praktikum_asisten_hanya_menampilkan_matkul_penugasan_aktif(self):
        pengguna_aslab = Pengguna.objects.create(
            nama_pengguna='Aslab Kelas Aktif',
            nim_nik=self.asleb.nim,
            email='aslab-kelas-aktif@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        self.create_active_assignment()
        TugasLaporanPraktikum.objects.create(
            judul='Laporan Matkul Diampu',
            matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        matkul_lain = MataKuliahAsleb.objects.create(
            kode='ASLAB-KELAS-LAIN',
            nama='Mata Kuliah Aslab Lain',
            dosen='Dosen Lain',
            kelas='TIF-08',
        )
        TugasLaporanPraktikum.objects.create(
            judul='Laporan Bukan Penugasan',
            matkul=matkul_lain,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        session = self.client.session
        session['pengguna_id'] = pengguna_aslab.pk
        session.save()

        response = self.client.get(reverse('asleb:laporan_tugas_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.matkul.nama)
        self.assertNotContains(response, matkul_lain.nama)
        denied = self.client.get(reverse('asleb:laporan_kelas_detail', args=[matkul_lain.pk]))
        self.assertEqual(denied.status_code, 404)

    def test_format_tugas_laporan_menolak_tipe_file_aktif(self):
        form = TugasLaporanPraktikumForm(
            data={
                'judul': 'Laporan Modul 1',
                'matkul': self.matkul.pk,
                'pertemuan': 1,
                'deskripsi': 'Kumpulkan laporan.',
                'format_file': 'pdf,html',
                'ukuran_maksimal_mb': 10,
                'mulai_pengumpulan': '2026-07-01T08:00',
                'batas_pengumpulan': '2026-07-08T08:00',
                'aktif': True,
            },
            pengguna=self.pengguna,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('format_file', form.errors)

    def test_laboran_hanya_bisa_memeriksa_laporan_lab_yang_ditugaskan(self):
        self.matkul.laboratorium = self.test_room
        self.matkul.save(update_fields=['laboratorium'])
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Laporan Lab', matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul, nim='0640020999', nama='Peserta Lab',
        )
        laporan = PengumpulanLaporanPraktikum.objects.create(
            tugas=tugas, peserta=peserta,
            file_laporan=SimpleUploadedFile('laporan.pdf', b'%PDF-1.4\n%%EOF'),
        )
        url = reverse('asleb:laporan_review', args=[laporan.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.test_room.laboran_akun.add(self.pengguna)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'nilai': '85', 'catatan_asisten': 'Baik'}).status_code, 403)
        laporan.refresh_from_db()
        self.assertIsNone(laporan.nilai)
        self.assertIsNone(laporan.diperiksa_oleh)

    def test_laboran_tidak_bisa_mengubah_tugas(self):
        self.matkul.laboratorium = self.test_room
        self.matkul.save(update_fields=['laboratorium'])
        self.test_room.laboran_akun.add(self.pengguna)
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Tugas Terbatas', matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        self.assertEqual(self.client.get(reverse('asleb:laporan_tugas_update', args=[tugas.pk])).status_code, 403)

    def test_progres_tugas_mahasiswa_tersimpan_per_peserta(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Progres', nim_nik='0640020998',
            email='progres@std.trisakti.ac.id', password='rahasia123',
            no_hp='081234567898', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul, pengguna=mahasiswa,
            nim=mahasiswa.nim_nik, nama=mahasiswa.nama_pengguna,
        )
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Tugas Progres', matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()
        response = self.client.post(
            reverse('asleb:laporan_tugas_progress', args=[tugas.pk]),
            {'status': ProgresTugasPraktikum.IN_PROGRESS},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ProgresTugasPraktikum.objects.get(tugas=tugas, peserta=peserta).status,
            ProgresTugasPraktikum.IN_PROGRESS,
        )
        denied = self.client.post(
            reverse('asleb:laporan_tugas_progress', args=[tugas.pk]),
            {'status': ProgresTugasPraktikum.GRADED},
        )
        self.assertEqual(denied.status_code, 403)

    def test_papan_tugas_berpindah_dari_pengumpulan_ke_penilaian(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Papan', nim_nik='0640020997',
            email='papan@std.trisakti.ac.id', password='rahasia123',
            no_hp='081234567897', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul, pengguna=mahasiswa,
            nim=mahasiswa.nim_nik, nama=mahasiswa.nama_pengguna,
        )
        self.matkul.laboratorium = self.test_room
        self.matkul.save(update_fields=['laboratorium'])
        self.test_room.laboran_akun.add(self.pengguna)
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Laporan Papan Praktikum', matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=2),
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()
        board_url = reverse('asleb:laporan_kelas_detail', args=[self.matkul.pk])

        response = self.client.get(board_url)
        self.assertEqual(response.context['board_columns'][0]['items'][0]['tugas'], tugas)
        self.assertEqual(self.client.post(
            reverse('asleb:laporan_tugas_progress', args=[tugas.pk]),
            {'status': ProgresTugasPraktikum.IN_PROGRESS},
        ).status_code, 302)
        response = self.client.get(board_url)
        self.assertEqual(response.context['board_columns'][1]['items'][0]['tugas'], tugas)

        upload_url = reverse('asleb:laporan_submit', args=[tugas.pk])
        response = self.client.post(upload_url, {
            'file_laporan': SimpleUploadedFile('papan.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        })
        self.assertEqual(response.status_code, 302)
        laporan = PengumpulanLaporanPraktikum.objects.get(tugas=tugas, peserta=peserta)
        self.assertEqual(
            ProgresTugasPraktikum.objects.get(tugas=tugas, peserta=peserta).status,
            ProgresTugasPraktikum.IN_REVIEW,
        )
        response = self.client.get(board_url)
        self.assertEqual(response.context['board_columns'][2]['items'][0]['laporan'], laporan)
        self.assertContains(response, 'Perlu diperiksa')
        self.assertEqual(self.client.post(upload_url, {
            'file_laporan': SimpleUploadedFile('ulang.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        }).status_code, 200)
        self.assertEqual(PengumpulanLaporanPraktikum.objects.filter(tugas=tugas, peserta=peserta).count(), 1)

        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()
        response = self.client.get(board_url)
        self.assertEqual(response.context['review_board_columns'][0]['items'][0], laporan)
        self.assertContains(response, reverse('asleb:laporan_review', args=[laporan.pk]))
        self.assertEqual(self.client.post(
            reverse('asleb:laporan_review', args=[laporan.pk]), {'nilai': '85'},
        ).status_code, 403)
        asisten = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama, nim_nik=self.asleb.nim,
            email='asisten-papan@std.trisakti.ac.id', password='rahasia123',
            no_hp=self.asleb.no_hp, alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='perempuan', role='asisten_lab', is_verified=True,
        )
        period = PeriodeAsleb.get_for_date()
        slot = AslabSlot.objects.create(periode=period, matkul=self.matkul, nomor=1)
        self.asleb.periode_aktif = period
        self.asleb.save(update_fields=['periode_aktif', 'diperbarui_pada'])
        AslabAssignment.objects.create(
            slot=slot, asleb=self.asleb, mulai_pada=timezone.localdate(),
            status=AslabAssignment.STATUS_ACTIVE,
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()
        response = self.client.post(
            reverse('asleb:laporan_review', args=[laporan.pk]),
            {'nilai': '85', 'catatan_asisten': 'Baik'},
        )
        self.assertEqual(response.status_code, 302)
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()
        response = self.client.get(board_url)
        self.assertEqual(response.context['review_board_columns'][1]['items'][0].pk, laporan.pk)
        self.assertEqual(response.context['review_stats']['in_review'], 0)
        self.assertEqual(response.context['review_stats']['graded'], 1)

        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()
        response = self.client.get(board_url)
        self.assertEqual(response.context['board_columns'][3]['items'][0]['tugas'], tugas)
        self.assertContains(response, 'Nilai 85')

    def test_absensi_menolak_nomor_modul_yang_sudah_pernah_diabsen_meski_absensi_lama_tanpa_relasi_modul(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        modul_baru = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=2,
            judul='Array Dasar',
            file=SimpleUploadedFile('modul-baru-2.pdf', b'isi modul baru', content_type='application/pdf'),
        )
        jadwal = self.create_active_schedule()
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal,
            modul_praktikum=None,
            tanggal_praktikum=timezone.localdate(),
            modul=2,
            materi_praktikum='Arsip Modul 2',
            pekerjaan='Membantu praktikum',
            file_modul=SimpleUploadedFile('arsip-modul-2.pdf', b'isi modul lama', content_type='application/pdf'),
            bukti_foto=self.make_camera_photo('foto-lama-2.png'),
            bukti_video=SimpleUploadedFile('video-lama-2.mp4', b'video lama', content_type='video/mp4'),
        )

        second_form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul_baru.pk,
                'pekerjaan': 'Membantu praktikum revisi',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-baru-2.png'),
                'bukti_video': SimpleUploadedFile('video-baru-2.mp4', b'video baru', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal,
        )

        self.assertFalse(second_form.is_valid())
        self.assertIn('modul_praktikum', second_form.errors)
        self.assertIn('Modul 2 sudah pernah diabsen', str(second_form.errors['modul_praktikum']))

    def test_absensi_mengizinkan_nomor_modul_sama_pada_matkul_berbeda(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        modul_lama = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Modul Lama',
            file=SimpleUploadedFile('modul-lama.pdf', b'isi modul lama', content_type='application/pdf'),
        )
        jadwal_lama = self.create_active_schedule()
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal_lama,
            modul_praktikum=modul_lama,
            tanggal_praktikum=timezone.localdate(),
            modul=1,
            materi_praktikum='Modul Lama',
            pekerjaan='Membantu praktikum lama',
            file_modul=SimpleUploadedFile('modul-lama-arsip.pdf', b'isi modul lama', content_type='application/pdf'),
            bukti_foto=self.make_camera_photo('foto-lama-matkul.png'),
            bukti_video=SimpleUploadedFile('video-lama-matkul.mp4', b'video lama', content_type='video/mp4'),
        )
        matkul_baru = MataKuliahAsleb.objects.create(
            kode='WEB_TIF01_TEST',
            nama='Pemrograman Web',
            dosen='Dosen Web',
            kelas='TIF-01',
        )
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=matkul_baru,
            status='digenerate',
        )
        modul_baru = ModulPraktikum.objects.create(
            matkul=matkul_baru,
            nomor=1,
            judul='Modul Baru',
            file=SimpleUploadedFile('modul-baru.pdf', b'isi modul baru', content_type='application/pdf'),
        )
        jadwal_baru = JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul_baru),
            kelas=matkul_baru.kelas,
            ruangan=self.test_room,
            pengampu=matkul_baru.dosen,
            hari='senin',
            waktu_mulai='13:00',
            waktu_selesai='15:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )

        form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul_baru.pk,
                'pekerjaan': 'Membantu praktikum baru',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-baru-matkul.png'),
                'bukti_video': SimpleUploadedFile('video-baru-matkul.mp4', b'video baru', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal_baru,
        )

        self.assertTrue(form.is_valid(), form.errors)

    @skipUnless(ENABLE_CAMERA_LOCATION_CAPTURE, 'Validasi radius lokasi sedang dinonaktifkan sementara.')
    def test_absensi_ditolak_jika_di_luar_radius_kampus(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=2,
            judul='Linked List',
            file=SimpleUploadedFile('modul-2.pdf', b'isi modul', content_type='application/pdf'),
        )
        form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul.pk,
                'pekerjaan': 'Membantu praktikum',
                'latitude': '-6.2000000',
                'longitude': '106.8000000',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo(),
                'bukti_video': SimpleUploadedFile('video.mp4', b'video', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=self.create_active_schedule(),
        )

        self.assertFalse(form.is_valid())
        self.assertIn('radius 150 meter', str(form.non_field_errors()))

    def test_absensi_menerima_mime_video_dengan_codec_dari_browser(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=3,
            judul='Tree dan Graph',
            file=SimpleUploadedFile('modul-3.pdf', b'isi modul', content_type='application/pdf'),
        )
        form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul.pk,
                'pekerjaan': 'Membantu praktikum',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-browser.png'),
                'bukti_video': SimpleUploadedFile(
                    'video-browser.webm',
                    b'video browser',
                    content_type='video/webm;codecs=vp9,opus',
                ),
            },
            asleb=self.asleb,
            jadwal=self.create_active_schedule(),
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_absensi_maksimal_dua_modul_meski_jadwal_kelas_diubah(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        modul_pertama = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=4,
            judul='Sorting',
            file=SimpleUploadedFile('modul-4.pdf', b'isi modul 4', content_type='application/pdf'),
        )
        modul_kedua = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=5,
            judul='Searching',
            file=SimpleUploadedFile('modul-5.pdf', b'isi modul 5', content_type='application/pdf'),
        )
        modul_ketiga = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=6,
            judul='Tree',
            file=SimpleUploadedFile('modul-6.pdf', b'isi modul 6', content_type='application/pdf'),
        )
        jadwal_awal = self.create_active_schedule()
        AbsensiAsleb.objects.create(
            asleb=self.asleb,
            jadwal=jadwal_awal,
            modul_praktikum=modul_pertama,
            tanggal_praktikum=timezone.localdate(),
            modul=modul_pertama.nomor,
            materi_praktikum=modul_pertama.judul,
            file_modul=modul_pertama.file,
            bukti_foto=self.make_camera_photo('foto-awal.png'),
            bukti_video=SimpleUploadedFile('video-awal.mp4', b'video awal', content_type='video/mp4'),
            latitude='-6.1680678',
            longitude='106.7916257',
            jarak_lokasi_meter=10,
        )
        jadwal_diubah = JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul),
            kelas=self.matkul.kelas,
            ruangan=jadwal_awal.ruangan,
            pengampu=self.matkul.dosen,
            hari='senin',
            waktu_mulai='13:00',
            waktu_selesai='15:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        second_form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul_kedua.pk,
                'pekerjaan': 'Membantu praktikum sesi kedua',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-kedua.png'),
                'bukti_video': SimpleUploadedFile('video-kedua.mp4', b'video kedua', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal_diubah,
        )

        self.assertTrue(second_form.is_valid(), second_form.errors)
        second_absensi = second_form.save(commit=False)
        second_absensi.asleb = self.asleb
        second_absensi.save()

        third_form = AbsensiAslebForm(
            data={
                'modul_praktikum': modul_ketiga.pk,
                'pekerjaan': 'Membantu praktikum sesi ketiga',
                'latitude': '-6.1680678',
                'longitude': '106.7916257',
                'gps_accuracy': '10',
            },
            files={
                'bukti_foto': self.make_camera_photo('foto-ketiga.png'),
                'bukti_video': SimpleUploadedFile('video-ketiga.mp4', b'video ketiga', content_type='video/mp4'),
            },
            asleb=self.asleb,
            jadwal=jadwal_diubah,
        )

        self.assertFalse(third_form.is_valid())
        self.assertIn('jadwal dan tanggal ini', str(third_form.non_field_errors()))

    def test_pengingat_email_berjarak_empat_jam_dan_berhenti_setelah_absen(self):
        PendaftaranAsleb.objects.create(
            nama=self.asleb.nama,
            nim=self.asleb.nim,
            no_hp=self.asleb.no_hp,
            email=self.asleb.email,
            program_studi=self.asleb.program_studi,
            semester=self.asleb.semester,
            matkul=self.matkul,
            status='digenerate',
        )
        self.create_active_schedule()
        reminder_times = [
            timezone.make_aware(datetime(2026, 6, 29, 9, 31)),
            timezone.make_aware(datetime(2026, 6, 29, 10, 7)),
            timezone.make_aware(datetime(2026, 6, 29, 13, 30)),
            timezone.make_aware(datetime(2026, 6, 29, 13, 32)),
            timezone.make_aware(datetime(2026, 6, 29, 17, 33)),
        ]

        actual_localtime = timezone.localtime
        for current_time in reminder_times:
            with patch(
                'apps.asleb.management.commands.send_absensi_reminders.timezone.localtime',
                side_effect=lambda value=None: current_time if value is None else actual_localtime(value),
            ), patch(
                'django.utils.timezone.now', return_value=current_time,
            ):
                call_command('send_absensi_reminders')

        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(PengingatAbsensiAsleb.objects.count(), 3)
        self.assertIn('Hari Ini', mail.outbox[0].subject)

        AbsensiMasukAsleb.objects.create(
            asleb=self.asleb,
            jadwal=JadwalPraktikum.objects.get(hari='senin', waktu_mulai='09:00'),
            tanggal_absensi=date(2026, 6, 29),
            modul_praktikum=ModulPraktikum.objects.create(
                matkul=self.matkul, nomor=99, judul='Tes pengingat',
                file=SimpleUploadedFile('tes.pdf', b'%PDF-1.4', content_type='application/pdf'),
            ),
        )
        with patch(
            'apps.asleb.management.commands.send_absensi_reminders.timezone.localtime',
            return_value=timezone.make_aware(datetime(2026, 6, 29, 21, 34)),
        ):
            call_command('send_absensi_reminders')
        self.assertEqual(len(mail.outbox), 3)

    def test_asisten_lab_tidak_dapat_menghapus_laporan_yang_sudah_dinilai(self):
        asisten_user = Pengguna.objects.create(
            nama_pengguna=self.asleb.nama,
            nim_nik=self.asleb.nim,
            email='asisten-hapus-laporan@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567891',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        self.asleb.matkul = str(self.matkul)
        self.asleb.status = 'aktif'
        self.asleb.save(update_fields=['matkul', 'status'])
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Laporan',
            nim_nik='0640020999',
            email='mahasiswa-laporan@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567899',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul,
            pengguna=mahasiswa,
            nim=mahasiswa.nim_nik,
            nama=mahasiswa.nama_pengguna,
        )
        modul = ModulPraktikum.objects.create(
            matkul=self.matkul,
            nomor=1,
            judul='Pengenalan',
            file=SimpleUploadedFile('modul-1.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Laporan Modul 1',
            matkul=self.matkul,
            modul=modul,
            batas_pengumpulan=timezone.now() + timedelta(days=1),
            dibuat_oleh=asisten_user,
        )
        laporan = PengumpulanLaporanPraktikum.objects.create(
            tugas=tugas,
            peserta=peserta,
            file_laporan=SimpleUploadedFile('laporan-mahasiswa.pdf', b'%PDF-1.4', content_type='application/pdf'),
            nilai=Decimal('88.00'),
            diperiksa_oleh=asisten_user,
        )
        hasil = HasilPraktikumMahasiswa.objects.create(
            peserta=peserta,
            modul=modul,
            nilai_laporan=Decimal('88.00'),
            dicatat_oleh=asisten_user,
        )
        session = self.client.session
        session['pengguna_id'] = asisten_user.pk
        session.save()

        response = self.client.post(reverse('asleb:laporan_delete', args=[laporan.pk]))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(PengumpulanLaporanPraktikum.objects.filter(pk=laporan.pk).exists())
        hasil.refresh_from_db()
        self.assertEqual(hasil.nilai_laporan, Decimal('88.00'))
        self.assertFalse(Notifikasi.objects.filter(pengguna=mahasiswa, source_key=f'laporan-deleted:{laporan.pk}').exists())

    def test_preview_laporan_pdf_mengirim_header_dan_isi_pdf_utuh(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Preview',
            nim_nik='0640020888',
            email='mahasiswa-preview@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567888',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul,
            pengguna=mahasiswa,
            nim=mahasiswa.nim_nik,
            nama=mahasiswa.nama_pengguna,
        )
        tugas = TugasLaporanPraktikum.objects.create(
            judul='Laporan Preview',
            matkul=self.matkul,
            batas_pengumpulan=timezone.now() + timedelta(days=1),
        )
        pdf_content = b'%PDF-1.4\npreview laporan\n%%EOF'
        laporan = PengumpulanLaporanPraktikum.objects.create(
            tugas=tugas,
            peserta=peserta,
            file_laporan=SimpleUploadedFile(
                'laporan-preview.pdf',
                pdf_content,
                content_type='application/pdf',
            ),
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('asleb:laporan_preview_file', args=[laporan.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(response['Content-Length'], str(len(pdf_content)))
        self.assertIn('inline', response['Content-Disposition'])
        self.assertEqual(response.content, pdf_content)

    def create_active_schedule(self):
        return JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul),
            kelas=self.matkul.kelas,
            ruangan=self.test_room,
            pengampu=self.matkul.dosen,
            hari='senin',
            waktu_mulai='09:00',
            waktu_selesai='11:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )

    def create_pendaftaran_history(self, nim, count):
        for index in range(count):
            PendaftaranAsleb.objects.create(
                nama=f'Riwayat Asleb {index + 1}',
                nim=nim,
                no_hp='081234567890',
                email=f'riwayat{index + 1}@std.trisakti.ac.id',
                program_studi='Rekayasa Perangkat Lunak',
                semester=4,
                matkul=self.matkul,
                metode_rekening='bni',
                rekening='123456789',
                status='digenerate',
            )


class QrAbsensiMahasiswaTests(TestCase):
    def setUp(self):
        today = timezone.localdate()
        self.matkul = MataKuliahAsleb.objects.create(
            kode='QR_TEST', nama='Pemrograman Web', dosen='Dosen QR', kelas='TIF-01',
        )
        self.modul = ModulPraktikum.objects.create(
            matkul=self.matkul, nomor=1, judul='Dasar',
            file=SimpleUploadedFile('modul.pdf', b'%PDF-1.4', content_type='application/pdf'),
        )
        self.mahasiswa = self.make_user('Mahasiswa QR', '0640020201', 'mahasiswa')
        self.asisten = self.make_user('Asisten QR', '0640020202', 'asisten_lab')
        self.peserta = PesertaPraktikum.objects.create(
            matkul=self.matkul, nim=self.mahasiswa.nim_nik, nama=self.mahasiswa.nama_pengguna,
        )
        self.asleb = Asleb.objects.create(
            nama=self.asisten.nama_pengguna, nim=self.asisten.nim_nik,
            no_hp='081200000002', email=self.asisten.email,
            program_studi='Informatika', semester=4, tanggal_bergabung=today,
        )
        period = PeriodeAsleb.get_for_date(today)
        slot = AslabSlot.objects.create(periode=period, matkul=self.matkul, nomor=1)
        AslabAssignment.objects.create(
            slot=slot, asleb=self.asleb, mulai_pada=today,
            status=AslabAssignment.STATUS_ACTIVE,
        )

    def make_user(self, name, nim, role):
        return Pengguna.objects.create(
            nama_pengguna=name, nim_nik=nim, email=f'{nim}@std.trisakti.ac.id',
            password='rahasia123', no_hp='081200000001', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika',
            gender='laki_laki', role=role,
        )

    def login(self, pengguna):
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()

    def token(self, pengguna=None):
        pengguna = pengguna or self.mahasiswa
        return signing.dumps({'user': pengguna.pk, 'nim': pengguna.nim_nik}, salt=QR_SALT)

    def scan_url(self, action):
        return reverse(f'asleb:praktikum_qr_{action}', args=[self.matkul.pk, self.modul.pk])

    def make_schedule_on_another_day(self):
        today_key = dict(enumerate(key for key, _ in JadwalPraktikum.HARI_CHOICES)).get(
            timezone.localdate().weekday(), 'minggu',
        )
        other_day = next(key for key, _ in JadwalPraktikum.HARI_CHOICES if key != today_key)
        room = RuanganLab.objects.create(kode='QR-ROOM', nama='Lab QR', kapasitas=30)
        JadwalPraktikum.objects.create(
            mata_kuliah=str(self.matkul), kelas=self.matkul.kelas,
            ruangan=room, pengampu=self.matkul.dosen, hari=other_day,
            waktu_mulai='08:00', waktu_selesai='10:00',
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        return other_day

    def test_qr_mahasiswa_berubah_dan_tidak_disimpan_di_cache(self):
        self.login(self.mahasiswa)
        page = self.client.get(reverse('asleb:qr_mahasiswa'))
        self.assertContains(page, 'QR Absensi Saya')
        with patch('apps.asleb.qr_attendance.token_urlsafe', side_effect=['nonce-pertama', 'nonce-kedua']):
            first = self.client.get(reverse('asleb:qr_mahasiswa_image'))
            second = self.client.get(reverse('asleb:qr_mahasiswa_image'))
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.content.startswith(b'\x89PNG'))
        self.assertNotEqual(first.content, second.content)
        self.assertIn('no-store', first['Cache-Control'])

    def test_pindai_memerlukan_konfirmasi_dan_menolak_duplikat(self):
        self.login(self.asisten)
        page = self.client.get(reverse('asleb:praktikum_nilai', args=[self.matkul.pk, self.modul.pk]))
        self.assertContains(page, 'data-qr-attendance')
        preview = self.client.post(self.scan_url('preview'), {'token': self.token()})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.json()['nim'], self.mahasiswa.nim_nik)
        self.assertFalse(HasilPraktikumMahasiswa.objects.exists())

        confirmed = self.client.post(self.scan_url('confirm'), {'token': self.token()})
        self.assertEqual(confirmed.status_code, 200)
        hasil = HasilPraktikumMahasiswa.objects.get(peserta=self.peserta, modul=self.modul)
        self.assertEqual(hasil.status_absensi, 'hadir')
        self.assertEqual(hasil.sumber_absensi, 'qr')
        self.assertEqual(hasil.dicatat_oleh, self.asisten)
        self.peserta.refresh_from_db()
        self.assertEqual(self.peserta.pengguna, self.mahasiswa)
        self.assertEqual(self.client.post(self.scan_url('confirm'), {'token': self.token()}).status_code, 409)

    def test_scan_web_di_luar_hari_jadwal_tetap_tercatat_pada_hari_scan(self):
        scheduled_day = self.make_schedule_on_another_day()
        self.login(self.asisten)
        response = self.client.post(self.scan_url('confirm'), {'token': self.token()})
        self.assertEqual(response.status_code, 200)
        result = HasilPraktikumMahasiswa.objects.get(peserta=self.peserta, modul=self.modul)
        self.assertEqual(result.tanggal_praktikum, timezone.localdate())
        self.assertNotEqual(scheduled_day, dict(enumerate(key for key, _ in JadwalPraktikum.HARI_CHOICES)).get(result.tanggal_praktikum.weekday(), 'minggu'))

    def test_scan_api_di_luar_hari_jadwal_tetap_tercatat_pada_hari_scan(self):
        from rest_framework.test import APIClient

        scheduled_day = self.make_schedule_on_another_day()
        mobile = APIClient()
        mobile.force_authenticate(user=self.asisten)
        response = mobile.post(
            reverse('mobile_api:aslab_qr_scan', args=[self.matkul.pk, self.modul.pk, 'confirm']),
            {'token': self.token()},
        )
        self.assertEqual(response.status_code, 200)
        result = HasilPraktikumMahasiswa.objects.get(peserta=self.peserta, modul=self.modul)
        self.assertEqual(result.tanggal_praktikum, timezone.localdate())
        self.assertNotEqual(scheduled_day, dict(enumerate(key for key, _ in JadwalPraktikum.HARI_CHOICES)).get(result.tanggal_praktikum.weekday(), 'minggu'))

    def test_qr_palsu_kedaluwarsa_dan_bukan_peserta_ditolak(self):
        self.login(self.asisten)
        self.assertEqual(self.client.post(self.scan_url('preview'), {'token': 'palsu'}).status_code, 400)
        orang_lain = self.make_user('Orang Lain', '0640020203', 'mahasiswa')
        self.assertEqual(self.client.post(self.scan_url('preview'), {'token': self.token(orang_lain)}).status_code, 403)
        with patch('django.core.signing.time.time', return_value=1):
            expired = self.token()
        self.assertEqual(self.client.post(self.scan_url('preview'), {'token': expired}).status_code, 400)
        self.assertFalse(HasilPraktikumMahasiswa.objects.exists())

    def test_mahasiswa_tidak_dapat_mengonfirmasi_dan_asisten_lain_ditolak(self):
        self.login(self.mahasiswa)
        self.assertRedirects(
            self.client.post(self.scan_url('confirm'), {'token': self.token()}),
            reverse('dashboard:home'),
        )
        asisten_lain = self.make_user('Asisten Lain', '0640020204', 'asisten_lab')
        self.login(asisten_lain)
        self.assertEqual(self.client.post(self.scan_url('preview'), {'token': self.token()}).status_code, 403)
        self.assertFalse(HasilPraktikumMahasiswa.objects.exists())

    def test_mahasiswa_tanpa_kelas_tidak_mendapat_qr(self):
        self.peserta.aktif = False
        self.peserta.save(update_fields=['aktif'])
        self.login(self.mahasiswa)
        self.assertEqual(self.client.get(reverse('asleb:qr_mahasiswa_image')).status_code, 404)

    def test_api_mobile_qr_dan_konfirmasi(self):
        from rest_framework.test import APIClient

        mobile = APIClient()
        mobile.force_authenticate(user=self.mahasiswa)
        first = mobile.get(reverse('mobile_api:mahasiswa_qr'))
        second = mobile.get(reverse('mobile_api:mahasiswa_qr'))
        self.assertEqual(first.status_code, 200)
        self.assertNotEqual(first.data['token'], second.data['token'])
        self.assertIn('no-store', first['Cache-Control'])

        mobile.force_authenticate(user=self.asisten)
        modules = mobile.get(reverse('mobile_api:aslab_qr_modules'))
        self.assertEqual(modules.status_code, 200)
        self.assertEqual(modules.data['results'][0]['modul_id'], self.modul.pk)
        base = [self.matkul.pk, self.modul.pk]
        preview = mobile.post(reverse('mobile_api:aslab_qr_scan', args=[*base, 'preview']), {'token': first.data['token']})
        self.assertEqual(preview.status_code, 200)
        self.assertFalse(HasilPraktikumMahasiswa.objects.exists())
        confirm_url = reverse('mobile_api:aslab_qr_scan', args=[*base, 'confirm'])
        self.assertEqual(mobile.post(confirm_url, {'token': first.data['token']}).status_code, 200)
        self.assertEqual(mobile.post(confirm_url, {'token': first.data['token']}).status_code, 409)
