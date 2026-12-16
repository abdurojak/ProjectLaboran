from decimal import Decimal

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.pendaftaran_asleb.models import MataKuliahAsleb, PeriodeAsleb
from apps.pengguna.models import Pengguna
from apps.ruangan.models import RuanganLab

from .models import Asleb, HasilPraktikumMahasiswa, ModulPraktikum, PengirimanNilaiDosen, PesertaPraktikum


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
