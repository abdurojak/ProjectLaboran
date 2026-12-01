from datetime import date
from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.pengguna.models import PengalamanPengguna, Pengguna
from apps.pengguna.middleware import PenggunaLoginRequiredMiddleware

from .models import MataKuliahAsleb, PendaftaranAsleb, PeriodeAsleb, SertifikatAsleb, TemplateSertifikatAsleb
from .sertifikat import format_nomor_sertifikat, issue_sertificates_for_period


class SertifikatAslebTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.media.name, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.period = PeriodeAsleb.get_for_date(date(2025, 3, 1))
        self.period.nomor_awal_sertifikat = 40
        self.period.kode_sertifikat = 'PL.06'
        self.period.kode_unit_sertifikat = 'FTI-TIF'
        self.period.save()
        self.matkul = MataKuliahAsleb.objects.create(kode='CERT_TEST', nama='Pemrograman', dosen='Dosen', kelas='TIF-01')
        self.laboran = self._user('999001', 'Laboran', 'laboran')
        image = Image.new('RGB', (120, 50), 'white')
        buffer = BytesIO()
        image.save(buffer, format='PNG')
        self.template = TemplateSertifikatAsleb.objects.create(
            nama='Template Test', nama_penanda_tangan='Kepala Laboratorium',
            disetujui_pada=timezone.now(), dibuat_oleh=self.laboran,
        )
        self.template.tanda_tangan.save('ttd.png', ContentFile(buffer.getvalue()), save=True)

    def _user(self, nim, nama, role='mahasiswa'):
        return Pengguna.objects.create(
            nama_pengguna=nama, nim_nik=nim, email=f'{nim}@std.trisakti.ac.id',
            password='test123456', no_hp='081200000001', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='laki_laki', role=role,
        )

    def _registration(self, user):
        PendaftaranAsleb.objects.create(
            nama=user.nama_pengguna, nim=user.nim_nik, no_hp=user.no_hp,
            email=user.email, program_studi=user.prodi, semester=4,
            matkul=self.matkul, periode=self.period, status='digenerate',
        )
        return PengalamanPengguna.objects.create(
            pengguna=user, jabatan='Asisten Laboratorium', organisasi='Universitas Trisakti - LabHub',
            tanggal_mulai=self.period.mulai, tanggal_selesai=self.period.selesai, otomatis=True,
        )

    def test_number_sequence_archive_experience_and_member_access(self):
        first = self._user('0642201401', 'Aslab Satu')
        second = self._user('0642201402', 'Aslab Dua')
        first_experience = self._registration(first)
        self._registration(second)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(issue_sertificates_for_period(self.period), 2)
        certs = list(SertifikatAsleb.objects.order_by('nomor_urut'))
        self.assertEqual([cert.nomor for cert in certs], [
            '40/PL.06/FTI-TIF/VI/2025', '41/PL.06/FTI-TIF/VI/2025',
        ])
        with certs[0].berkas.open('rb') as pdf:
            self.assertTrue(pdf.read().startswith(b'%PDF'))
        with certs[0].pratinjau.open('rb') as preview:
            self.assertTrue(preview.read().startswith(b'\x89PNG'))
        first_experience.refresh_from_db()
        self.assertEqual(first_experience.sertifikat_asleb_id, certs[0].pk)
        self.assertEqual(first_experience.file_sertifikat.name, certs[0].berkas.name)
        self.assertEqual(issue_sertificates_for_period(self.period), 0)
        self.assertEqual(SertifikatAsleb.objects.count(), 2)

        middleware = PenggunaLoginRequiredMiddleware(lambda request: None)
        self.assertTrue(middleware.can_access_media(
            second, middleware.internal_path(certs[0].berkas.url),
        ))

    def test_number_parts_are_manual_and_month_year_automatic(self):
        self.assertEqual(format_nomor_sertifikat(self.period, 40), '40/PL.06/FTI-TIF/VI/2025')

    def test_backfill_creates_missing_experience(self):
        user = self._user('0642201403', 'Aslab Lama')
        self._registration(user).delete()
        self.assertEqual(issue_sertificates_for_period(self.period), 1)
        experience = PengalamanPengguna.objects.get(pengguna=user)
        self.assertEqual(experience.sertifikat_asleb.nomor, '40/PL.06/FTI-TIF/VI/2025')
        self.assertEqual(issue_sertificates_for_period(self.period), 0)
        self.assertEqual(PengalamanPengguna.objects.filter(pengguna=user).count(), 1)

    def test_template_must_be_previewed_before_approval(self):
        self.template.disetujui_pada = None
        self.template.save(update_fields=['disetujui_pada'])
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        approve = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_approve', args=[self.template.pk]),
        )
        preview = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_preview', args=[self.template.pk]),
        )
        self.assertEqual(self.client.post(approve).status_code, 302)
        self.template.refresh_from_db()
        self.assertIsNone(self.template.disetujui_pada)
        response = self.client.get(preview)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertEqual(self.client.post(approve).status_code, 302)
        self.template.refresh_from_db()
        self.assertIsNotNone(self.template.disetujui_pada)
