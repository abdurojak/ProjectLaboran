from datetime import datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from apps.asleb.models import Asleb, HonorAsleb
from apps.inventaris.models import Barang
from apps.jadwal.models import JadwalPraktikum
from apps.kalender.models import KegiatanKalender, Notifikasi
from apps.peminjaman.models import PeminjamanAlat, PeminjamanTransaksi
from apps.pendaftaran_asleb.models import (
    AslabAssignment,
    AslabSlot,
    MataKuliahAsleb,
    PendaftaranAsleb,
    PengaturanPendaftaranAsleb,
    PeriodeAsleb,
)
from apps.pendaftaran_asleb.utils import get_public_registration_url
from apps.pengguna.models import Pengguna
from apps.ruangan.models import RuanganLab
from apps.dashboard.views import DashboardView


class DashboardViewTests(TestCase):
    def setUp(self):
        self.pengguna = Pengguna.objects.create(
            nama_pengguna='Lab Admin',
            nim_nik='ADM001',
            email='admin@example.com',
            password='rahasia123',
            no_hp='080000000000',
            alamat='Kampus',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = self.pengguna.pk
        session.save()
        self.barang = Barang.objects.create(nama='Mikroskop', jumlah=5)

    def test_dashboard_page_loads(self):
        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'LabHub')
        self.assertContains(response, f'href="{reverse("dashboard:home")}" class="labhub-topbar-brand flex min-w-0 items-center gap-3')
        self.assertContains(response, 'aria-label="Kembali ke dashboard"')
        self.assertContains(response, 'dashboard-page')
        self.assertContains(response, 'grid max-w-full min-w-0 gap-4 overflow-hidden')
        self.assertContains(response, 'dashboard-stats-grid dashboard-manager-stats grid min-w-0 gap-4 sm:grid-cols-2 xl:grid-cols-4')
        self.assertContains(response, 'Halo, Lab Admin.')
        self.assertContains(response, 'Pemakaian Ruangan')
        self.assertContains(response, 'data-realtime-region="dashboard-manager"')
        self.assertContains(response, 'dashboard-table-card')
        self.assertContains(response, 'dashboard-table-scroll')
        self.assertContains(response, '-webkit-overflow-scrolling: touch;')
        self.assertContains(response, '@media (max-width: 767px)')
        self.assertContains(response, '.dashboard-page .surface-card')
        self.assertContains(response, 'html[data-theme="dark"] .dashboard-page .surface-card')
        self.assertContains(response, '.dashboard-page .dashboard-table-card .dashboard-table-scroll')
        self.assertContains(response, 'background: rgba(15, 23, 42, 0.24) !important;')
        self.assertContains(response, 'background: rgba(255, 255, 255, 0.92) !important;')
        self.assertContains(response, 'background: rgba(15, 23, 42, 0.86) !important;')
        self.assertContains(response, 'background-color: rgba(15, 23, 42, 0.40) !important;')
        self.assertContains(response, 'height: min(40rem, 100%);')
        self.assertNotContains(response, 'backdrop-filter: blur(18px) saturate(1.18);')
        self.assertContains(response, 'border-color: rgba(71, 85, 105, 0.40) !important;')
        self.assertContains(response, 'scrollbar-color: rgba(71, 85, 105, 0.76) rgba(15, 23, 42, 0.58);')

    def test_pemakaian_ruangan_hanya_hidup_saat_jadwal_periode_aktif_berlangsung(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate().replace(day=1))
        room = RuanganLab.objects.create(nama='Lab Indikator', kode='LAB-INDIKATOR')
        schedule = JadwalPraktikum.objects.create(
            periode=period, mata_kuliah='Algoritma', kelas='TIF-01',
            ruangan=room, pengampu='Dosen', hari=DashboardView.WEEKDAY_TO_HARI[period.mulai.weekday()],
            waktu_mulai=time(8, 0), waktu_selesai=time(10, 0),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        session_date = period.mulai
        live_time = timezone.make_aware(datetime.combine(session_date, time(9, 0)))
        ended_time = timezone.make_aware(datetime.combine(session_date, time(10, 0)))
        url = reverse('dashboard:room_usage_status')

        with patch('apps.dashboard.views.timezone.now', return_value=live_time):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertIn('Lab Indikator', response.json()['html'])
        self.assertIn(reverse('jadwal:jadwal_detail', args=[schedule.pk]), response.json()['html'])

        with patch('apps.dashboard.views.timezone.now', return_value=ended_time):
            self.assertEqual(self.client.get(url).json()['count'], 0)

        period.diakhiri_pada = timezone.now()
        period.save(update_fields=['diakhiri_pada'])
        with patch('apps.dashboard.views.timezone.now', return_value=live_time):
            self.assertEqual(self.client.get(url).json()['count'], 0)

    def test_pemakaian_ruangan_menampilkan_booking_kalender(self):
        room = RuanganLab.objects.create(nama='Lab Booking', kode='LAB-BOOKING')
        today = timezone.localdate()
        KegiatanKalender.objects.create(
            judul='Pelatihan', tanggal=today, waktu_mulai=time(8, 0),
            waktu_selesai=time(10, 0), ruangan=room,
        )
        live_time = timezone.make_aware(datetime.combine(today, time(9, 0)))

        with patch('apps.dashboard.views.timezone.now', return_value=live_time):
            response = self.client.get(reverse('dashboard:room_usage_status'))

        self.assertEqual(response.json()['count'], 1)
        self.assertIn('Lab Booking', response.json()['html'])

    def test_pemakaian_ruangan_hanya_untuk_laboran(self):
        self.pengguna.role = 'mahasiswa'
        self.pengguna.save(update_fields=['role'])

        response = self.client.get(reverse('dashboard:room_usage_status'))

        self.assertEqual(response.status_code, 403)

    def test_dashboard_tidak_menampilkan_tautan_detail_android(self):
        for role in ('laboran', 'asisten_lab', 'mahasiswa'):
            with self.subTest(role=role):
                self.pengguna.role = role
                self.pengguna.save(update_fields=['role'])
                response = self.client.get(reverse('dashboard:home'))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'Lihat detail aplikasi')

    def test_dashboard_menampilkan_versi_dan_unduhan_langsung_jika_apk_tersedia(self):
        with TemporaryDirectory() as directory:
            apk_path = Path(directory) / 'LabHub.apk'
            apk_path.write_bytes(b'test-apk')
            with override_settings(MOBILE_APK_PATH=apk_path, MOBILE_APK_VERSION='1.0.16'):
                response = self.client.get(reverse('dashboard:home'))
        self.assertContains(response, 'LabHub Android 1.0.16 tersedia')
        self.assertContains(response, reverse('dashboard:android_app_download'))

    def test_unduhan_android_mengirim_apk_sebagai_lampiran(self):
        with TemporaryDirectory() as directory:
            apk_path = Path(directory) / 'LabHub-test.apk'
            apk_path.write_bytes(b'test-apk')
            with override_settings(MOBILE_APK_PATH=apk_path):
                page = self.client.get(reverse('dashboard:android_app'))
                response = self.client.get(reverse('dashboard:android_app_download'))

                self.assertContains(page, 'Unduh APK versi')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Type'], 'application/vnd.android.package-archive')
                self.assertIn('attachment', response['Content-Disposition'])
                self.assertEqual(b''.join(response.streaming_content), b'test-apk')

    def test_unduhan_android_dapat_diakses_tanpa_login_untuk_update_wajib(self):
        self.client.session.flush()
        with TemporaryDirectory() as directory:
            apk_path = Path(directory) / 'LabHub-test.apk'
            apk_path.write_bytes(b'test-apk-public')
            with override_settings(MOBILE_APK_PATH=apk_path):
                response = self.client.get(reverse('dashboard:android_app_download'))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(b''.join(response.streaming_content), b'test-apk-public')
                self.assertIn('no-store', response['Cache-Control'])

    def test_unduhan_arm64_mengirim_apk_yang_tepat(self):
        self.client.session.flush()
        with TemporaryDirectory() as directory:
            apk_path = Path(directory) / 'LabHub-arm64.apk'
            apk_path.write_bytes(b'test-arm64-apk')
            universal_path = Path(directory) / 'LabHub-universal.apk'
            universal_path.write_bytes(b'test-universal-apk')
            with override_settings(MOBILE_APK_ARM64_PATH=apk_path, MOBILE_APK_PATH=universal_path):
                page = self.client.get(reverse('dashboard:android_app'))
                response = self.client.get(reverse('dashboard:android_app_download_arm64'))
                self.assertContains(page, 'Unduh APK ARM64')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Type'], 'application/vnd.android.package-archive')
                self.assertEqual(b''.join(response.streaming_content), b'test-arm64-apk')

    def test_unduhan_arm64_tidak_tersedia_jika_file_hilang(self):
        with override_settings(MOBILE_APK_ARM64_PATH=Path('missing-labhub-arm64.apk')):
            response = self.client.get(reverse('dashboard:android_app_download_arm64'))
            self.assertEqual(response.status_code, 404)

    def test_unduhan_android_tidak_tersedia_jika_file_hilang(self):
        with override_settings(MOBILE_APK_PATH=Path('missing-labhub.apk')):
            response = self.client.get(reverse('dashboard:android_app_download'))
            self.assertEqual(response.status_code, 404)

    def test_sidebar_laboran_mengelompokkan_menu_barang(self):
        response = self.client.get(reverse('dashboard:home'))

        group = next(link for link in response.context['sidebar_links'] if link['title'] == 'Barang & Peminjaman')
        self.assertEqual(
            [child['title'] for child in group['children']],
            ['Inventaris', 'Barang Tertinggal', 'Peminjaman Alat'],
        )
        settings_link = next(link for link in response.context['sidebar_links'] if link['title'] == 'Pengaturan')
        self.assertNotIn('children', settings_link)
        self.assertNotContains(response, 'Master Akademik')

    def test_sidebar_laboran_meringkas_delapan_tautan_aslab(self):
        response = self.client.get(reverse('dashboard:home'))
        group = next(item for item in response.context['sidebar_links']
                     if item['namespace'] == 'asisten_laboratorium')
        self.assertEqual([row['title'] for row in group['rows']], [
            'Absensi Aslab', 'Praktikum Mahasiswa', 'Kelola Aslab', 'Rekap Honorarium',
        ])
        links = [link for row in group['rows'] for link in row.get('links', [row])]
        self.assertEqual(links, group['children'])
        self.assertEqual(len(links), 8)
        for link in links:
            self.assertContains(response, f'href="{reverse(link["url"])}"')
        self.assertContains(response, '<details name="aslab-sidebar"', count=2)

    def test_sidebar_mengaitkan_halaman_turunan_ke_menu_induk(self):
        paket_response = self.client.get(reverse('inventaris:paket_list'))
        barang_group = next(
            link for link in paket_response.context['sidebar_links']
            if link['title'] == 'Barang & Peminjaman'
        )
        inventaris_link = next(child for child in barang_group['children'] if child['title'] == 'Inventaris')
        self.assertTrue(barang_group['active'])
        self.assertTrue(inventaris_link['active'])

        replacement_response = self.client.get(reverse('pendaftaran_asleb:replacement_list'))
        aslab_group = next(
            link for link in replacement_response.context['sidebar_links']
            if link['title'] == 'Asisten Laboratorium'
        )
        replacement_link = next(child for child in aslab_group['children'] if child['title'] == 'Pergantian Aslab')
        self.assertTrue(aslab_group['active'])
        self.assertTrue(replacement_link['active'])
        self.assertEqual([row['title'] for row in aslab_group['rows'] if row.get('active')], ['Kelola Aslab'])
        self.assertContains(replacement_response, '<details name="aslab-sidebar" open>')

    def test_master_akademik_admin_hanya_muncul_di_halaman_pengaturan(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Master Akademik')
        settings_link = next(link for link in response.context['sidebar_links'] if link['title'] == 'Pengaturan')
        self.assertNotIn('children', settings_link)
        settings_response = self.client.get(reverse('core:settings'))
        self.assertContains(settings_response, 'Master Akademik')

    def test_admin_tidak_melihat_menu_operasional_laboran(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])

        response = self.client.get(reverse('dashboard:home'))

        titles = [link['title'] for link in response.context['sidebar_links']]
        self.assertIn('Dashboard', titles)
        self.assertIn('Kalender', titles)
        self.assertIn('Pengaturan', titles)
        self.assertNotIn('Barang & Peminjaman', titles)
        self.assertNotIn('Asisten Laboratorium', titles)
        self.assertNotIn('Surat Laboran', titles)
        self.assertIn('Ruangan', titles)

    def test_super_admin_melihat_panel_analitik_dashboard(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])
        Asleb.objects.create(
            nama='Aslab Aktif',
            nim='0640000001',
            semester=4,
            no_hp='081200000001',
            email='aslab.aktif@std.trisakti.ac.id',
            program_studi='Informatika',
            matkul='Pemrograman Web - Dosen A - SI-01',
            status='aktif',
            tanggal_bergabung=timezone.localdate(),
        )
        HonorAsleb.objects.create(
            asleb=Asleb.objects.first(),
            bulan=timezone.localdate().replace(day=1),
            jumlah=450000,
            status='diproses',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Analitik Super Admin')
        self.assertContains(response, 'Pergerakan honor 6 bulan terakhir')
        self.assertContains(response, 'Distribusi status pendaftar')
        self.assertContains(response, 'Distribusi status peminjaman')

    def test_laboran_tidak_melihat_panel_analitik_super_admin(self):
        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Analitik Super Admin')
        self.assertNotContains(response, 'Distribusi status pendaftar')

    def test_admin_ditolak_dari_url_operasional_laboran(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])

        for url in [
            reverse('inventaris:barang_list'),
            reverse('barang_tertinggal:list'),
            reverse('surat:list'),
            reverse('asleb:asleb_list'),
            reverse('pendaftaran_asleb:pendaftaran_list'),
        ]:
            self.assertRedirects(self.client.get(url), reverse('dashboard:home'))

    def test_dashboard_shows_pending_peminjaman(self):
        PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Peminjaman Alat Diajukan')
        self.assertContains(response, 'Budi')
        self.assertContains(response, 'Terima')
        self.assertContains(response, 'Tolak')

    def test_dashboard_laboran_tidak_menampilkan_panel_seleksi_pendaftaran_aslab(self):
        matkul = MataKuliahAsleb.objects.create(
            kode='DSH-PDAFTAR',
            kode_mk='DSH001',
            nama='Struktur Data',
            dosen='Dosen Dashboard',
            kelas='TIF-01',
            aktif=True,
        )
        PendaftaranAsleb.objects.create(
            nama='Calon Aslab Dashboard',
            nim='20269999',
            no_hp='081200009999',
            email='calon-dashboard@std.trisakti.ac.id',
            program_studi='Informatika',
            semester=4,
            matkul=matkul,
            metode_rekening='dana',
            rekening='081200009999',
            status='diajukan',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Calon Aslab')
        self.assertNotContains(response, 'Tambah Pendaftaran Aslab')

    def test_dashboard_mengelompokkan_peminjaman_per_kode_transaksi(self):
        barang_kedua = Barang.objects.create(nama='Kamera', jumlah=1)
        transaksi = PeminjamanTransaksi.objects.create(
            nama_peminjam='Budi',
            nim='2201002',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
        )
        PeminjamanAlat.objects.create(
            transaksi=transaksi,
            barang=self.barang,
            kode_pinjam=transaksi.kode_pinjam,
            nama_peminjam='Budi',
            nim='2201002',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )
        PeminjamanAlat.objects.create(
            transaksi=transaksi,
            barang=barang_kedua,
            kode_pinjam=transaksi.kode_pinjam,
            nama_peminjam='Budi',
            nim='2201002',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(len(response.context['peminjaman_diajukan']), 1)
        self.assertContains(response, '2 barang dalam transaksi ini')

    def test_dashboard_transaksi_status_campuran_tidak_menawarkan_aksi_massal(self):
        barang_kedua = Barang.objects.create(nama='Kamera', jumlah=1)
        transaksi = PeminjamanTransaksi.objects.create(
            nama_peminjam='Budi', nim='2201002',
            tanggal_pinjam=timezone.localdate(), tanggal_kembali=timezone.localdate(),
        )
        pending = PeminjamanAlat.objects.create(
            transaksi=transaksi, barang=self.barang, kode_pinjam=transaksi.kode_pinjam,
            nama_peminjam='Budi', nim='2201002',
            tanggal_pinjam=timezone.localdate(), tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )
        PeminjamanAlat.objects.create(
            transaksi=transaksi, barang=barang_kedua, kode_pinjam=transaksi.kode_pinjam,
            nama_peminjam='Budi', nim='2201002',
            tanggal_pinjam=timezone.localdate(), tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(len(response.context['peminjaman_diajukan']), 1)
        self.assertTrue(response.context['peminjaman_diajukan'][0].status_campuran)
        self.assertContains(response, 'Status barang berbeda.')
        self.assertNotContains(response, reverse('dashboard:peminjaman_accept', args=[pending.pk]))
        self.assertNotContains(response, reverse('dashboard:peminjaman_reject', args=[pending.pk]))

    def test_pending_peminjaman_actions_do_not_use_confirmation(self):
        PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        response = self.client.get(reverse('dashboard:home'))
        content = response.content.decode()
        pending_section = content.split('Peminjaman Alat Diajukan', 1)[1].split('Pengajuan Jadwal Praktikum', 1)[0]

        self.assertNotIn('data-confirm-message', pending_section)

    def test_accept_pending_peminjaman_changes_status_to_dipinjam(self):
        Pengguna.objects.create(
            nama_pengguna='Budi',
            nim_nik='2201002',
            email='budi@std.trisakti.ac.id',
            password='rahasia123',
            no_hp='081234567890',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            nim='2201002',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        response = self.client.post(reverse('dashboard:peminjaman_accept', args=[peminjaman.pk]))
        peminjaman.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(peminjaman.status, 'dipinjam')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Peminjaman Alat Disetujui', mail.outbox[0].subject)
        self.assertTrue(Notifikasi.objects.filter(
            source_key=f'peminjaman:{peminjaman.pk}:dipinjam',
            judul='Peminjaman disetujui',
            dibaca_pada__isnull=True,
        ).exists())

    def test_accept_pending_peminjaman_rejects_when_stock_is_no_longer_available(self):
        barang = Barang.objects.create(nama='Proyektor', jumlah=1)
        accepted = PeminjamanAlat.objects.create(
            barang=barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )
        waiting = PeminjamanAlat.objects.create(
            barang=barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        self.client.post(reverse('dashboard:peminjaman_accept', args=[accepted.pk]))
        response = self.client.post(reverse('dashboard:peminjaman_accept', args=[waiting.pk]), follow=True)
        waiting.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(waiting.status, 'diajukan')
        self.assertEqual(barang.stok_tersedia, 0)
        self.assertContains(response, 'Proyektor sedang dipinjam.')

    def test_reject_pending_peminjaman_archives_history(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Budi',
            nim_nik='2201008',
            email='budi@example.com',
            password='rahasia123',
            no_hp='081234567888',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        response = self.client.post(reverse('dashboard:peminjaman_reject', args=[peminjaman.pk]))

        self.assertRedirects(response, reverse('dashboard:home'))
        peminjaman.refresh_from_db()
        self.assertEqual(peminjaman.status, 'ditolak')
        self.assertTrue(Notifikasi.objects.filter(
            pengguna=mahasiswa,
            source_key=f'peminjaman:{peminjaman.pk}:ditolak',
            judul='Peminjaman ditolak',
            dibaca_pada__isnull=True,
        ).exists())

    def test_dashboard_shows_pending_jadwal_praktikum(self):
        ruangan = RuanganLab.objects.create(nama='Lab Dashboard', kode='LAB-DASH', kapasitas=24)
        jadwal = JadwalPraktikum.objects.create(
            mata_kuliah='Praktikum Mobile',
            kelas='TI 5A',
            ruangan=ruangan,
            pengampu='Asleb Satu',
            hari='senin',
            waktu_mulai=time(9, 0),
            waktu_selesai=time(10, 0),
            status=JadwalPraktikum.STATUS_DIAJUKAN,
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Pengajuan Jadwal Praktikum')
        self.assertContains(response, 'Praktikum Mobile')
        self.assertContains(response, reverse('dashboard:jadwal_accept', args=[jadwal.pk]))
        self.assertContains(response, reverse('dashboard:jadwal_reject', args=[jadwal.pk]))

    def test_accept_pending_jadwal_changes_status_to_diterima(self):
        ruangan = RuanganLab.objects.create(nama='Lab Terima', kode='LAB-ACC', kapasitas=24)
        jadwal = JadwalPraktikum.objects.create(
            mata_kuliah='Praktikum AI',
            kelas='TI 6A',
            ruangan=ruangan,
            pengampu='Asleb Dua',
            hari='selasa',
            waktu_mulai=time(10, 0),
            waktu_selesai=time(11, 0),
            status=JadwalPraktikum.STATUS_DIAJUKAN,
        )

        response = self.client.post(reverse('dashboard:jadwal_accept', args=[jadwal.pk]))
        jadwal.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(jadwal.status, JadwalPraktikum.STATUS_DITERIMA)

    def test_accept_pending_jadwal_rejects_when_conflicting_with_accepted_jadwal(self):
        ruangan = RuanganLab.objects.create(nama='Lab Konflik', kode='LAB-CONF', kapasitas=24)
        JadwalPraktikum.objects.create(
            mata_kuliah='Praktikum Diterima',
            kelas='TI 4A',
            ruangan=ruangan,
            pengampu='Dosen Satu',
            hari='rabu',
            waktu_mulai=time(8, 0),
            waktu_selesai=time(10, 0),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        jadwal = JadwalPraktikum.objects.create(
            mata_kuliah='Praktikum Bentrok',
            kelas='TI 4B',
            ruangan=ruangan,
            pengampu='Asleb Dua',
            hari='rabu',
            waktu_mulai=time(9, 0),
            waktu_selesai=time(11, 0),
            status=JadwalPraktikum.STATUS_DIAJUKAN,
        )

        response = self.client.post(reverse('dashboard:jadwal_accept', args=[jadwal.pk]), follow=True)
        jadwal.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(jadwal.status, JadwalPraktikum.STATUS_DIAJUKAN)
        self.assertContains(response, 'Jadwal tidak bisa diterima karena ruangan sudah dipakai')

    def test_reject_pending_jadwal_changes_status_to_ditolak(self):
        ruangan = RuanganLab.objects.create(nama='Lab Tolak', kode='LAB-REJ', kapasitas=24)
        jadwal = JadwalPraktikum.objects.create(
            mata_kuliah='Praktikum Ditolak',
            kelas='TI 7A',
            ruangan=ruangan,
            pengampu='Asleb Tiga',
            hari='jumat',
            waktu_mulai=time(13, 0),
            waktu_selesai=time(14, 0),
            status=JadwalPraktikum.STATUS_DIAJUKAN,
        )

        response = self.client.post(reverse('dashboard:jadwal_reject', args=[jadwal.pk]))
        jadwal.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(jadwal.status, JadwalPraktikum.STATUS_DITOLAK)

    def test_dashboard_laboran_menampilkan_panel_penggantian_barang(self):
        dipinjam = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='hilang',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Barang Perlu Diganti')
        self.assertContains(response, 'Digantikan')
        self.assertContains(response, reverse('dashboard:peminjaman_replaced', args=[PeminjamanAlat.objects.get(nama_peminjam='Budi').pk]))
        self.assertContains(response, reverse('peminjaman:peminjaman_list'))

    def test_dashboard_laboran_menampilkan_panel_barang_dipinjam(self):
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Barang Sedang Dipinjam')
        self.assertContains(response, 'Dikembalikan')
        self.assertContains(response, 'Hilang')
        self.assertContains(response, 'Rusak')
        self.assertContains(response, reverse('dashboard:peminjaman_returned', args=[peminjaman.pk]))
        self.assertContains(response, reverse('dashboard:peminjaman_lost', args=[peminjaman.pk]))
        self.assertContains(response, reverse('dashboard:peminjaman_broken', args=[peminjaman.pk]))

    def test_admin_dashboard_tidak_memuat_aksi_status_peminjaman_laboran(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])
        dipinjam = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )
        rusak = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='rusak',
        )

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Barang Sedang Dipinjam')
        self.assertNotContains(response, 'Barang Perlu Diganti')
        self.assertNotContains(response, reverse('dashboard:peminjaman_returned', args=[dipinjam.pk]))
        self.assertNotContains(response, reverse('dashboard:peminjaman_lost', args=[dipinjam.pk]))
        self.assertNotContains(response, reverse('dashboard:peminjaman_broken', args=[dipinjam.pk]))
        self.assertNotContains(response, reverse('dashboard:peminjaman_replaced', args=[rusak.pk]))

    def test_admin_ditolak_mengubah_status_peminjaman_dari_dashboard(self):
        self.pengguna.role = 'admin'
        self.pengguna.save(update_fields=['role'])
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        response = self.client.post(reverse('dashboard:peminjaman_returned', args=[peminjaman.pk]), follow=True)
        peminjaman.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(peminjaman.status, 'dipinjam')
        self.assertContains(response, 'Anda tidak memiliki akses untuk mengubah status peminjaman.')

    def test_mark_borrowed_as_returned_changes_status_to_dikembalikan(self):
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        response = self.client.post(reverse('dashboard:peminjaman_returned', args=[peminjaman.pk]))
        peminjaman.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(peminjaman.status, 'dikembalikan')
        self.assertFalse(self.barang.sedang_dipinjam)
        self.assertEqual(self.barang.status_pinjam, 'Tersedia')
        self.assertEqual(self.barang.stok_tersedia, self.barang.jumlah)

    def test_mark_borrowed_as_lost_changes_status_to_hilang(self):
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        response = self.client.post(reverse('dashboard:peminjaman_lost', args=[peminjaman.pk]), {'potongan_skor': '25'})
        peminjaman.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(peminjaman.status, 'hilang')
        self.assertEqual(peminjaman.potongan_skor, 25)

    def test_mark_borrowed_as_broken_changes_status_to_rusak(self):
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        response = self.client.post(reverse('dashboard:peminjaman_broken', args=[peminjaman.pk]), {'potongan_skor': '15'})
        peminjaman.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(peminjaman.status, 'rusak')
        self.assertEqual(peminjaman.potongan_skor, 15)
        self.barang.refresh_from_db()
        self.assertEqual(self.barang.kondisi, 'rusak_ringan')
        self.assertEqual(self.barang.status_pinjam, 'Rusak')

    def test_mark_replaced_changes_lost_or_broken_status_to_digantikan(self):
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='rusak',
        )

        response = self.client.post(reverse('dashboard:peminjaman_replaced', args=[peminjaman.pk]))
        peminjaman.refresh_from_db()

        self.assertRedirects(response, reverse('dashboard:home'))
        self.assertEqual(peminjaman.status, 'digantikan')
        self.barang.refresh_from_db()
        self.assertEqual(self.barang.kondisi, 'baik')
        self.assertFalse(self.barang.sedang_dipinjam)
        self.assertEqual(self.barang.status_pinjam, 'Tersedia')
        self.assertEqual(self.barang.stok_tersedia, self.barang.jumlah)

    def test_delete_active_peminjaman_is_blocked_to_preserve_history(self):
        peminjaman = PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )

        self.assertTrue(self.barang.sedang_dipinjam)
        response = self.client.post(reverse('peminjaman:peminjaman_delete', args=[peminjaman.pk]))

        self.assertRedirects(response, reverse('peminjaman:peminjaman_list'))
        self.assertTrue(PeminjamanAlat.objects.filter(pk=peminjaman.pk).exists())
        self.assertTrue(self.barang.sedang_dipinjam)

    def test_dashboard_mahasiswa_menyembunyikan_panel_operasional_admin(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti Aminah',
            nim='2201002',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotIn('Asisten Laboratorium', [link['title'] for link in response.context['sidebar_links']])
        self.assertContains(response, 'Peminjaman Saya')
        self.assertContains(response, 'Mikroskop')
        self.assertContains(response, 'Jadwal Praktikum')
        self.assertContains(response, 'Ruangan')
        self.assertContains(response, reverse('ruangan:ruangan_list'))
        self.assertNotContains(response, 'Peminjaman Alat Diajukan')
        self.assertNotContains(response, 'Barang Yang Dipinjam')
        self.assertNotContains(response, 'Peminjaman Perlu Diganti')
        self.assertNotContains(response, 'Inventaris Terbaru')
        self.assertNotContains(response, 'Akses Cepat')
        self.assertNotContains(response, 'Aktivitas Terbaru')

    def test_dashboard_mahasiswa_menampilkan_kalender_kegiatan_di_atas_peminjaman_saya(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti-kalender@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        KegiatanKalender.objects.create(
            judul='Workshop Keamanan Data',
            tanggal=timezone.localdate(),
            waktu_mulai=timezone.datetime.strptime('08:00', '%H:%M').time(),
            waktu_selesai=timezone.datetime.strptime('10:00', '%H:%M').time(),
            lokasi='Aula Laboratorium',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))
        content = response.content.decode()

        self.assertContains(response, 'Kalender')
        self.assertContains(response, 'Kegiatan Terdekat')
        self.assertContains(response, 'Workshop Keamanan Data')
        self.assertContains(response, 'Aula Laboratorium')
        self.assertContains(response, reverse('kalender:kegiatan_list'))
        self.assertLess(content.index('Kegiatan Terdekat'), content.index('Peminjaman Saya'))

    def test_dashboard_mahasiswa_menampilkan_peringatan_barang_bermasalah_paling_atas(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Reno Pratama',
            nim_nik='2201012',
            email='reno-dashboard@example.com',
            password='rahasia123',
            no_hp='081111111112',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Kamera Rusak', jumlah=1),
            nama_peminjam='Reno Pratama',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='rusak',
        )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Recorder Hilang', jumlah=1),
            nama_peminjam='Reno Pratama',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='hilang',
        )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Tripod Terlambat', jumlah=1),
            nama_peminjam='Reno Pratama',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate() - timezone.timedelta(days=1),
            status='dipinjam',
        )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Laptop Masih Aman', jumlah=1),
            nama_peminjam='Reno Pratama',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))
        content = response.content.decode()

        self.assertContains(response, 'Peringatan Peminjaman')
        self.assertContains(response, 'Kamera Rusak')
        self.assertContains(response, 'Recorder Hilang')
        self.assertContains(response, 'Tripod Terlambat')
        self.assertContains(response, 'Lewat masa pengembalian')
        warning_items = [item['barang'] for item in response.context['peringatan_peminjaman_saya']]
        self.assertNotIn('Laptop Masih Aman', warning_items)
        self.assertLess(content.index('Peringatan Peminjaman'), content.index('Pendaftaran Aslab') if 'Pendaftaran Aslab' in content else content.index('Kegiatan Terdekat'))

    def test_dashboard_mahasiswa_menyembunyikan_peringatan_barang_jika_tidak_ada_masalah(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Nina Putri',
            nim_nik='2201013',
            email='nina-dashboard@example.com',
            password='rahasia123',
            no_hp='081111111113',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Barang Aman', jumlah=1),
            nama_peminjam='Nina Putri',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Peringatan Peminjaman')

    def test_dashboard_asisten_lab_menampilkan_peringatan_barang_paling_atas(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Aldi Asisten',
            nim_nik='2202012',
            email='aldi.asisten@example.com',
            password='rahasia123',
            no_hp='081222222212',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Kamera Aslab', jumlah=1),
            nama_peminjam='Aldi Asisten',
            nim=asisten.nim_nik,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate() - timezone.timedelta(days=2),
            status='dipinjam',
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))
        content = response.content.decode()

        self.assertContains(response, 'Peringatan Peminjaman')
        self.assertContains(response, 'Kamera Aslab')
        self.assertContains(response, 'Honor Bulan Ini')
        self.assertContains(response, date_format(timezone.localdate(), 'F Y'))
        self.assertLess(content.index('Peringatan Peminjaman'), content.index('Honor Bulan Ini'))

    def test_dashboard_mahasiswa_menampilkan_qr_pendaftaran_asleb_saat_dibuka(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Pendaftaran aslab sedang dibuka')
        self.assertContains(response, 'QR pendaftaran aslab')
        self.assertContains(response, get_public_registration_url())

    def test_dashboard_mahasiswa_menyembunyikan_qr_pendaftaran_asleb_saat_ditutup(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Pendaftaran aslab sedang dibuka')
        self.assertNotContains(response, 'QR pendaftaran aslab')

    def test_dashboard_asisten_lab_menampilkan_total_honor_bulan_ini(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Ricardo Dharma Saputra',
            nim_nik='20260001',
            email='ricardo.dharma@trisakti.ac.id',
            password='rahasia123',
            no_hp='',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        data_asleb = Asleb.objects.create(
            nama='Ricardo Dharma Saputra',
            nim='20260001',
            no_hp='',
            email='ricardo.dharma@trisakti.ac.id',
            program_studi='Informatika',
            matkul='Pemrograman Web',
            semester=4,
            tanggal_bergabung=timezone.localdate(),
        )
        matkul, _ = MataKuliahAsleb.objects.get_or_create(
            kode='SDA_TIF01_ABDUL',
            defaults={
                'nama': 'Struktur Data dan Algoritma',
                'dosen': 'Abdul Rois',
                'kelas': 'TIF-01',
            },
        )
        for index in range(3):
            PendaftaranAsleb.objects.create(
                nama='Ricardo Dharma Saputra',
                nim='20260001',
                no_hp='',
                email=f'ricardo{index}@std.trisakti.ac.id',
                program_studi='Informatika',
                semester=4,
                matkul=matkul,
                metode_rekening='bank_lain',
                rekening='BCA 123456789',
                nama_pemilik_rekening='Ricardo Dharma Saputra',
                status='digenerate',
            )
        HonorAsleb.objects.create(
            asleb=data_asleb,
            bulan=timezone.localdate().replace(day=1),
            level='senior',
            jumlah_praktikum=2,
            total_pertemuan=8,
            status='diproses',
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Honor Bulan Ini')
        self.assertContains(response, date_format(timezone.localdate(), 'F Y'))
        self.assertContains(response, 'Yang akan ditransfer')
        self.assertContains(response, 'Tambahan bulan sebelumnya')
        self.assertContains(response, response.context['honor_estimate_rupiah']['due'])
        self.assertNotContains(response, reverse('inventaris:barang_list'))
        self.assertNotContains(response, f'href="{reverse("asleb:asleb_list")}"')
        self.assertNotContains(response, reverse('pendaftaran_asleb:pendaftaran_list'))

    def test_riwayat_honor_asisten_menampilkan_semua_matkul_aktif(self):
        today = timezone.localdate()
        asisten = Pengguna.objects.create(
            nama_pengguna='Asisten Dua Matkul',
            nim_nik='20260009',
            email='dua.matkul@trisakti.ac.id',
            password='rahasia123',
            no_hp='',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        periode = PeriodeAsleb.get_for_date(today)
        data_asleb = Asleb.objects.create(
            nama=asisten.nama_pengguna,
            nim=asisten.nim_nik,
            no_hp='',
            email=asisten.email,
            program_studi=asisten.prodi,
            matkul='Nilai lama satu mata kuliah',
            semester=4,
            tanggal_bergabung=today,
            periode_aktif=periode,
        )
        matkul_pertama = MataKuliahAsleb.objects.create(
            kode='DASH-DUA-01',
            nama='Pemrograman Web',
            dosen='Dosen Pertama',
            kelas='SI-01',
        )
        matkul_kedua = MataKuliahAsleb.objects.create(
            kode='DASH-DUA-02',
            nama='Pemrograman Mobile',
            dosen='Dosen Kedua',
            kelas='SI-02',
        )
        for matkul in (matkul_pertama, matkul_kedua):
            slot = AslabSlot.objects.create(periode=periode, matkul=matkul, nomor=1)
            AslabAssignment.objects.create(
                slot=slot,
                asleb=data_asleb,
                mulai_pada=periode.mulai,
                status=AslabAssignment.STATUS_ACTIVE,
            )
        HonorAsleb.objects.create(
            asleb=data_asleb,
            bulan=today.replace(day=1),
            jumlah_praktikum=2,
            total_pertemuan=4,
            status='dibayar',
            tanggal_transfer=today,
            pic_transfer='Laboran Pembayar',
            bukti_transfer='honor_asleb/bukti_transfer/test-riwayat.pdf',
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(matkul_pertama))
        self.assertContains(response, str(matkul_kedua))
        honor = list(response.context['riwayat_honor_saya'])[0]
        self.assertEqual(
            honor.matkul_labels,
            sorted([str(matkul_pertama), str(matkul_kedua)]),
        )

    def test_dashboard_asisten_lab_honor_dibayar_reset_saldo_bulan_ini(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Siti Asisten',
            nim_nik='20260002',
            email='siti.asisten@trisakti.ac.id',
            password='rahasia123',
            no_hp='',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        data_asleb = Asleb.objects.create(
            nama='Siti Asisten',
            nim='20260002',
            no_hp='',
            email='siti.asisten@trisakti.ac.id',
            program_studi='Informatika',
            matkul='Pemrograman Web',
            semester=4,
            tanggal_bergabung=timezone.localdate(),
        )
        HonorAsleb.objects.create(
            asleb=data_asleb,
            bulan=timezone.localdate().replace(day=1),
            jumlah_praktikum=1,
            total_pertemuan=3,
            status='dibayar',
            tanggal_transfer=timezone.localdate(),
            pic_transfer='Laboran Pembayar',
            bukti_transfer='honor_asleb/bukti_transfer/test-dashboard.pdf',
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Riwayat Honor Saya')
        self.assertContains(response, 'Jadwal Praktikum')
        self.assertContains(response, 'Dibayar')
        self.assertEqual(response.context['riwayat_honor_saya'][0].status, 'dibayar')

    def test_dashboard_asisten_lab_hanya_menampilkan_jadwal_matkul_sendiri(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Dian Asisten',
            nim_nik='20260003',
            email='dian.asisten@trisakti.ac.id',
            password='rahasia123',
            no_hp='',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        matkul_sendiri = MataKuliahAsleb.objects.create(
            kode='PM_DASHBOARD_ASLAB',
            nama='Pemrograman Mobile',
            dosen='Dian Pratiwi, S.T., MTI',
            kelas='SI-01',
        )
        matkul_lain = MataKuliahAsleb.objects.create(
            kode='AI_DASHBOARD_LAIN',
            nama='Kecerdasan Buatan',
            dosen='Anung B. Aribowo, M.Kom',
            kelas='SI-01',
        )
        matkul_nama_sama = MataKuliahAsleb.objects.create(
            kode='PM_DASHBOARD_KELAS_LAIN',
            nama='Pemrograman Mobile',
            dosen='Dosen Kelas Lain',
            kelas='SI-02',
        )
        PendaftaranAsleb.objects.create(
            nama=asisten.nama_pengguna,
            nim=asisten.nim_nik,
            no_hp='',
            email=asisten.email,
            program_studi='Informatika',
            semester=5,
            matkul=matkul_sendiri,
            metode_rekening='bni',
            rekening='1234567890',
            nama_pemilik_rekening=asisten.nama_pengguna,
            status='digenerate',
        )
        Asleb.objects.create(
            nama=asisten.nama_pengguna,
            nim=asisten.nim_nik,
            no_hp='',
            email=asisten.email,
            program_studi='Informatika',
            matkul=str(matkul_sendiri),
            semester=5,
            tanggal_bergabung=timezone.localdate(),
        )
        ruangan = RuanganLab.objects.create(nama='Lab Dashboard Aslab', kode='LAB-ASLAB-DASH', kapasitas=30)
        hari_ini = DashboardView.WEEKDAY_TO_HARI[timezone.localdate().weekday()]
        JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul_sendiri),
            kelas='SI-01',
            ruangan=ruangan,
            pengampu='Dian Pratiwi, S.T., MTI',
            hari=hari_ini,
            waktu_mulai=time(10, 30),
            waktu_selesai=time(12, 0),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul_lain),
            kelas='SI-01',
            ruangan=ruangan,
            pengampu='Anung B. Aribowo, M.Kom',
            hari=hari_ini,
            waktu_mulai=time(14, 0),
            waktu_selesai=time(15, 30),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertContains(response, 'Pemrograman Mobile')
        self.assertNotContains(response, 'Kecerdasan Buatan')
        kelas_diampu = next(
            card for card in response.context['stats_cards']
            if card['label'] == 'Kelas Diampu'
        )
        self.assertEqual(kelas_diampu['value'], 1)

    def test_dashboard_asisten_lab_tidak_menampilkan_pendaftaran_saat_dibuka(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Ricardo Dharma Saputra',
            nim_nik='20260001',
            email='ricardo.dharma@trisakti.ac.id',
            password='rahasia123',
            no_hp='',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka'])
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('dashboard:home'))

        self.assertNotContains(response, 'Pendaftaran aslab sedang dibuka')
        self.assertNotContains(response, 'Buka Form Pendaftaran')
        self.assertNotContains(response, get_public_registration_url())
