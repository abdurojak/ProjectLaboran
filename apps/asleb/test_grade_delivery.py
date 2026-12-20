from decimal import Decimal
from datetime import timedelta
from io import BytesIO
import zipfile

from django.core import mail
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.pendaftaran_asleb.models import MataKuliahAsleb, PeriodeAsleb
from apps.pendaftaran_asleb.services import sync_expired_asleb_periods
from apps.pengguna.models import Pengguna
from apps.ruangan.models import RuanganLab

from .models import ArsipRekapNilaiPraktikum, Asleb, HasilPraktikumMahasiswa, ModulPraktikum, PengirimanNilaiDosen, PesertaPraktikum


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class PengirimanNilaiDosenTests(TestCase):
    def setUp(self):
        self.laboran = Pengguna.objects.create(
            nama_pengguna='Laboran A', nim_nik='LAB-A', email='laba@example.com',
            password='rahasia123', role='laboran', is_verified=True,
        )
        self.laboran_lain = Pengguna.objects.create(
            nama_pengguna='Laboran B', nim_nik='LAB-B', email='labb@example.com',
            password='rahasia123', role='laboran', is_verified=True,
        )
        self.asisten = Pengguna.objects.create(
            nama_pengguna='Asisten A', nim_nik='06400001', email='asisten@example.com',
            password='rahasia123', role='asisten_lab', is_verified=True,
        )
        self.lab = RuanganLab.objects.create(kode='LAB-NILAI', nama='Lab Nilai', aktif=True)
        self.lab.laboran_akun.add(self.laboran)
        self.matkul = MataKuliahAsleb.objects.create(
            kode='MAT-NILAI', nama='Pemrograman', dosen='Dosen A', email_dosen='dosen@example.com',
            kelas='TIF-01', laboratorium=self.lab,
        )
        self.periode = PeriodeAsleb.get_for_date()
        Asleb.objects.create(
            nama='Asisten A', nim=self.asisten.nim_nik, no_hp='081234567890',
            program_studi='Informatika', matkul=str(self.matkul), semester=5,
            tanggal_bergabung=self.periode.mulai, periode_aktif=self.periode,
        )
        self.modul = ModulPraktikum.objects.create(
            matkul=self.matkul, nomor=1, judul='Pengenalan',
            file=SimpleUploadedFile('modul.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        self.peserta = PesertaPraktikum.objects.create(matkul=self.matkul, nim='06400002', nama='Mahasiswa A')

    def login(self, pengguna):
        session = self.client.session
        session['pengguna_id'] = pengguna.pk
        session.save()

    def test_nilai_periode_selesai_diarsipkan_dan_hanya_laboran_lab_bisa_unduh(self):
        self.periode.selesai = timezone.localdate() - timedelta(days=1)
        self.periode.save(update_fields=['selesai'])
        hasil = HasilPraktikumMahasiswa.objects.create(
            peserta=self.peserta, modul=self.modul,
            tanggal_praktikum=self.periode.mulai + timedelta(days=10),
            nilai_realtime=Decimal('80'), nilai_laporan=Decimal('90'),
        )

        sync_expired_asleb_periods()

        arsip = ArsipRekapNilaiPraktikum.objects.get(matkul=self.matkul, periode=self.periode)
        self.assertEqual(arsip.jumlah_mahasiswa, 1)
        self.assertIn('85.00', arsip.rows[1])
        self.assertFalse(PesertaPraktikum.objects.get(pk=self.peserta.pk).aktif)
        self.assertTrue(HasilPraktikumMahasiswa.objects.filter(pk=hasil.pk).exists())

        self.login(self.laboran)
        page = self.client.get(reverse('asleb:praktikum_mahasiswa_list'))
        self.assertContains(page, 'Arsip Rekap Nilai')
        self.assertContains(page, reverse('asleb:praktikum_nilai_arsip_list'))
        self.assertEqual(page.context['rekap_rows'], [])
        detail_url = reverse('asleb:praktikum_nilai_arsip_detail', args=[arsip.pk])
        self.assertContains(self.client.get(detail_url), '85.00')
        url = reverse('asleb:praktikum_nilai_arsip_download', args=[arsip.pk])
        archived_download = self.client.get(url)
        self.assertEqual(archived_download.status_code, 200)
        with zipfile.ZipFile(BytesIO(archived_download.content)) as workbook:
            self.assertIn('85.00', workbook.read('xl/worksheets/sheet1.xml').decode())
        current_export = self.client.get(reverse('asleb:praktikum_nilai_export'), {'matkul': self.matkul.pk})
        with zipfile.ZipFile(BytesIO(current_export.content)) as archive:
            with zipfile.ZipFile(BytesIO(archive.read(archive.namelist()[0]))) as workbook:
                self.assertNotIn('85.00', workbook.read('xl/worksheets/sheet1.xml').decode())
        self.login(self.laboran_lain)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(detail_url).status_code, 404)

        hasil.nilai_realtime = Decimal('0')
        hasil.save()
        sync_expired_asleb_periods()
        arsip.refresh_from_db()
        self.assertIn('85.00', arsip.rows[1])

    def test_daftar_arsip_ringkas_bisa_dicari_dan_dibagi_halaman(self):
        for index in range(14):
            matkul = MataKuliahAsleb.objects.create(
                kode=f'ARSIP-{index:02d}', nama=f'Mata Kuliah Arsip {index:02d}',
                dosen='Dosen A', kelas=f'TIF-{index:02d}', laboratorium=self.lab,
            )
            ArsipRekapNilaiPraktikum.objects.create(
                matkul=matkul, periode=self.periode, rows=[['NIM', 'Nilai'], ['06400002', '80']],
                jumlah_mahasiswa=1, nilai_terisi=1,
            )
        self.login(self.laboran)
        dashboard = self.client.get(reverse('asleb:praktikum_mahasiswa_list'))
        self.assertEqual(dashboard.context['arsip_rekap_count'], 14)
        self.assertEqual(len(dashboard.context['arsip_rekap_nilai']), 3)

        url = reverse('asleb:praktikum_nilai_arsip_list')
        first_page = self.client.get(url)
        self.assertEqual(len(first_page.context['arsip_page'].object_list), 12)
        second_page = self.client.get(url, {'page': 2})
        self.assertEqual(len(second_page.context['arsip_page'].object_list), 2)
        searched = self.client.get(url, {'q': 'Arsip 07'})
        self.assertEqual(searched.context['arsip_count'], 1)
        self.assertContains(searched, 'Mata Kuliah Arsip 07')
        invalid_period = self.client.get(url, {'periode': '9' * 200})
        self.assertEqual(invalid_period.context['arsip_count'], 14)

        self.login(self.laboran_lain)
        self.assertEqual(self.client.get(url).context['arsip_count'], 0)
        self.login(self.asisten)
        own_archives = self.client.get(url)
        self.assertEqual(own_archives.status_code, 200)
        self.assertEqual(own_archives.context['arsip_count'], 0)
        self.assertNotContains(own_archives, 'Mata Kuliah Arsip 07')
        other_archive = searched.context['arsip_page'].object_list[0]
        for action in ('detail', 'download'):
            other_url = reverse(f'asleb:praktikum_nilai_arsip_{action}', args=[other_archive.pk])
            self.assertEqual(self.client.get(other_url).status_code, 404)

    def test_backfill_arsip_periode_lama_tidak_menggandakan_rekap(self):
        self.periode.selesai = timezone.localdate() - timedelta(days=1)
        self.periode.save(update_fields=['selesai'])
        HasilPraktikumMahasiswa.objects.create(
            peserta=self.peserta, modul=self.modul,
            tanggal_praktikum=self.periode.mulai + timedelta(days=10),
            nilai_realtime=Decimal('70'), nilai_laporan=Decimal('90'),
        )

        call_command('backfill_grade_archives', verbosity=0)
        call_command('backfill_grade_archives', verbosity=0)

        self.assertEqual(ArsipRekapNilaiPraktikum.objects.filter(
            matkul=self.matkul, periode=self.periode,
        ).count(), 1)
        self.assertIn('80.00', ArsipRekapNilaiPraktikum.objects.get(
            matkul=self.matkul, periode=self.periode,
        ).rows[1])

    def submit_complete(self):
        HasilPraktikumMahasiswa.objects.create(
            peserta=self.peserta, modul=self.modul, nilai_realtime=Decimal('80'),
            nilai_laporan=Decimal('90'),
        )
        self.login(self.asisten)
        response = self.client.post(reverse('asleb:submit_nilai_dosen', args=[self.matkul.pk]), follow=True)
        self.assertTrue(PengirimanNilaiDosen.objects.exists(), f'{response.redirect_chain} role={Pengguna.objects.get(pk=self.asisten.pk).role} period={self.periode.selesai}')
        return response

    def test_asisten_tidak_bisa_menyerahkan_nilai_yang_belum_lengkap(self):
        self.login(self.asisten)
        response = self.client.post(reverse('asleb:submit_nilai_dosen', args=[self.matkul.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(PengirimanNilaiDosen.objects.exists())

    def test_rekap_baru_bisa_diserahkan_setelah_semua_modul_dinilai(self):
        modul_kedua = ModulPraktikum.objects.create(
            matkul=self.matkul, nomor=2, judul='Lanjutan',
            file=SimpleUploadedFile('modul-2.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'),
        )
        HasilPraktikumMahasiswa.objects.create(
            peserta=self.peserta, modul=self.modul,
            nilai_realtime=Decimal('80'), nilai_laporan=Decimal('90'),
        )
        self.login(self.asisten)
        url = reverse('asleb:submit_nilai_dosen', args=[self.matkul.pk])
        self.client.post(url)
        self.assertFalse(PengirimanNilaiDosen.objects.exists())
        HasilPraktikumMahasiswa.objects.create(
            peserta=self.peserta, modul=modul_kedua,
            nilai_realtime=Decimal('75'), nilai_laporan=Decimal('85'),
        )
        self.client.post(url)
        self.assertEqual(PengirimanNilaiDosen.objects.count(), 1)

    def test_hanya_laboran_lab_terkait_dapat_mengirim_sekali(self):
        self.submit_complete()
        delivery = PengirimanNilaiDosen.objects.get()
        review_url = reverse('asleb:review_nilai_dosen', args=[self.matkul.pk])
        send_url = reverse('asleb:send_nilai_dosen', args=[self.matkul.pk])

        self.login(self.laboran_lain)
        self.assertEqual(self.client.get(review_url).status_code, 403)
        self.assertEqual(self.client.post(send_url, {'snapshot_digest': 'x'}).status_code, 403)

        self.login(self.laboran)
        review = self.client.get(review_url)
        self.assertEqual(review.status_code, 200)
        self.assertContains(review, 'Mahasiswa A')
        digest = review.context['digest']
        self.client.post(send_url, {'snapshot_digest': digest})
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, PengirimanNilaiDosen.STATUS_TERKIRIM)
        self.assertEqual(delivery.email_tujuan, 'dosen@example.com')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(len(mail.outbox[0].attachments), 1)
        self.client.post(send_url, {'snapshot_digest': digest})
        self.assertEqual(len(mail.outbox), 1)

    def test_rekap_berubah_harus_diperiksa_ulang(self):
        self.submit_complete()
        self.login(self.laboran)
        review_url = reverse('asleb:review_nilai_dosen', args=[self.matkul.pk])
        send_url = reverse('asleb:send_nilai_dosen', args=[self.matkul.pk])
        old_digest = self.client.get(review_url).context['digest']
        self.login(self.asisten)
        HasilPraktikumMahasiswa.objects.filter(peserta=self.peserta).update(nilai_realtime=Decimal('70'), nilai=Decimal('80'))
        self.client.post(reverse('asleb:submit_nilai_dosen', args=[self.matkul.pk]))
        self.login(self.laboran)
        self.client.post(send_url, {'snapshot_digest': old_digest})
        self.assertFalse(mail.outbox)
        self.assertEqual(PengirimanNilaiDosen.objects.get().status, PengirimanNilaiDosen.STATUS_MENUNGGU)

    def test_email_dosen_wajib_diisi_sebelum_dikirim(self):
        self.submit_complete()
        self.matkul.email_dosen = ''
        self.matkul.save(update_fields=['email_dosen'])
        self.login(self.laboran)
        response = self.client.get(reverse('asleb:review_nilai_dosen', args=[self.matkul.pk]))
        self.client.post(reverse('asleb:send_nilai_dosen', args=[self.matkul.pk]), {
            'snapshot_digest': response.context['digest'],
        })
        self.assertFalse(mail.outbox)
        self.assertEqual(PengirimanNilaiDosen.objects.get().status, PengirimanNilaiDosen.STATUS_MENUNGGU)

    def test_asisten_tidak_dapat_mengirim_langsung_ke_dosen(self):
        self.submit_complete()
        response = self.client.post(reverse('asleb:send_nilai_dosen', args=[self.matkul.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(mail.outbox)

    def test_nilai_yang_berubah_setelah_diserahkan_tidak_boleh_dikirim(self):
        self.submit_complete()
        self.login(self.laboran)
        review_url = reverse('asleb:review_nilai_dosen', args=[self.matkul.pk])
        digest = self.client.get(review_url).context['digest']
        HasilPraktikumMahasiswa.objects.filter(peserta=self.peserta).update(
            nilai_realtime=Decimal('60'), nilai=Decimal('75'),
        )
        self.client.post(reverse('asleb:send_nilai_dosen', args=[self.matkul.pk]), {
            'snapshot_digest': digest,
        })
        self.assertFalse(mail.outbox)
        self.assertEqual(PengirimanNilaiDosen.objects.get().status, PengirimanNilaiDosen.STATUS_MENUNGGU)
