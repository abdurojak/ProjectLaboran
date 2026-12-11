from datetime import date, timedelta
from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.base import ContentFile
from django.core import mail
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
import pypdfium2

from apps.pengguna.models import PengalamanPengguna, Pengguna
from apps.asleb.models import Asleb
from apps.pengguna.middleware import PenggunaLoginRequiredMiddleware
from apps.ruangan.models import RuanganLab

from .models import MataKuliahAsleb, PendaftaranAsleb, PenandaTanganJurusan, PeriodeAsleb, RiwayatAsleb, SertifikatAsleb, TemplateSertifikatAsleb
from .certificate_markup import (
    DEFAULT_CSS, DEFAULT_HTML, academic_period_labels, combine_certificate_code, render_markup,
    render_stylesheet, split_certificate_code, validate_certificate_markup,
)
from .sertifikat import format_nomor_sertifikat, issue_sertificates_for_period, preview_certificate_number, render_sertifikat
from .services import end_asleb_period


class SertifikatAslebTests(TestCase):
    def _current_period_asleb(self):
        period = PeriodeAsleb.get_for_date(timezone.localdate())
        user = self._user('0642201477', 'Aslab Penutup', 'asisten_lab')
        Asleb.objects.create(
            nama=user.nama_pengguna, nim=user.nim_nik, no_hp=user.no_hp,
            email=user.email, program_studi=user.prodi, semester=5,
            matkul=str(self.matkul), periode_aktif=period,
            tanggal_bergabung=period.mulai,
        )
        RiwayatAsleb.objects.create(
            nim=user.nim_nik, nama=user.nama_pengguna, email=user.email,
            periode=period, matkul=self.matkul, source_pendaftaran_id=7777,
        )
        return period, user

    def test_manual_period_end_requires_active_approved_template(self):
        period, user = self._current_period_asleb()
        self.template.aktif = False
        self.template.save(update_fields=['aktif'])
        with self.assertRaisesMessage(ValueError, 'Aktifkan template sertifikat'):
            end_asleb_period(period, self.laboran)
        period.refresh_from_db()
        user.refresh_from_db()
        self.assertIsNone(period.diakhiri_pada)
        self.assertEqual(user.role, 'asisten_lab')
        self.assertFalse(SertifikatAsleb.objects.filter(periode=period).exists())

    def test_manual_period_end_issues_email_experience_and_period_archive(self):
        period, user = self._current_period_asleb()
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        with self.captureOnCommitCallbacks(execute=True):
            ended, demoted = end_asleb_period(period, self.laboran)
        self.assertEqual((ended, demoted), (1, 1))
        period.refresh_from_db()
        user.refresh_from_db()
        certificate = SertifikatAsleb.objects.get(periode=period, nim=user.nim_nik)
        experience = PengalamanPengguna.objects.get(sertifikat_asleb=certificate)
        self.assertIsNotNone(period.diakhiri_pada)
        self.assertEqual(user.role, 'mahasiswa')
        self.assertEqual(experience.file_sertifikat.name, certificate.berkas.name)
        self.assertIn('Terima kasih', mail.outbox[0].body)
        self.assertIn('selamat', mail.outbox[0].body.lower())
        archive = self.client.get(reverse('asleb:asleb_list'))
        self.assertContains(archive, f'Arsip asleb per periode')
        self.assertContains(archive, period.nama)
        self.assertContains(archive, user.nama_pengguna)

    def test_email_retry_limit_and_manual_permission(self):
        from unittest.mock import patch
        from .sertifikat import _email_sertifikat
        user = self._user('0642201498', 'Limit')
        cert = SertifikatAsleb.objects.create(nim=user.nim_nik, nama='Limit', periode=self.period,
            template=self.template, laboratorium=self.lab, nomor_urut=1, nomor='LIMIT-1', mata_kuliah='Test', email_attempts=5)
        cert.berkas.save('limit.pdf', ContentFile(b'%PDF-test'))
        with patch('apps.pendaftaran_asleb.sertifikat.send_branded_email', return_value=1) as send:
            self.assertFalse(_email_sertifikat(cert.pk))
            send.assert_not_called()
        from django.test import RequestFactory
        from .certificate_views import certificate_email_retry
        request = RequestFactory().post('/')
        request.current_pengguna = user
        self.assertEqual(certificate_email_retry(request, cert.pk).status_code, 403)
        self.laboran.role = 'laboran'
        other_lab = RuanganLab.objects.create(kode='OTHER', nama='Other')
        cert.laboratorium = other_lab
        cert.save(update_fields=['laboratorium'])
        request.current_pengguna = self.laboran
        from django.http import Http404
        with self.assertRaises(Http404):
            certificate_email_retry(request, cert.pk)

    def test_failed_email_is_scheduled_and_manual_retry_succeeds(self):
        from unittest.mock import patch
        from .sertifikat import _email_sertifikat
        user = self._user('0642201499', 'Retry')
        cert = SertifikatAsleb.objects.create(nim=user.nim_nik, nama='Retry', periode=self.period,
            template=self.template, laboratorium=self.lab, nomor_urut=1, nomor='RETRY-1', mata_kuliah='Test')
        cert.berkas.save('retry.pdf', ContentFile(b'%PDF-test'))
        with patch('apps.pendaftaran_asleb.sertifikat.send_branded_email', return_value=0) as send:
            self.assertFalse(_email_sertifikat(cert.pk))
            self.assertFalse(_email_sertifikat(cert.pk))
            self.assertEqual(send.call_count, 1)
        cert.refresh_from_db()
        self.assertEqual(cert.email_attempts, 1)
        self.assertIsNotNone(cert.email_next_attempt)
        with patch('apps.pendaftaran_asleb.sertifikat.send_branded_email', return_value=1) as send:
            self.assertTrue(_email_sertifikat(cert.pk, manual=True))
            self.assertTrue(_email_sertifikat(cert.pk, manual=True))
            self.assertEqual(send.call_count, 1)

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
        self.laboran = self._user('999001', 'Laboran', 'laboran')
        self.lab = RuanganLab.objects.create(kode='LAB-TEST', nama='Laboratorium Pemrograman', kepala_lab='Kepala Pemrograman')
        self.lab.laboran_akun.add(self.laboran)
        self.matkul = MataKuliahAsleb.objects.create(kode='CERT_TEST', nama='Pemrograman', dosen='Dosen', kelas='TIF-01', laboratorium=self.lab)
        image = Image.new('RGB', (120, 50), 'white')
        buffer = BytesIO()
        image.save(buffer, format='PNG')
        self.template = TemplateSertifikatAsleb.objects.create(
            nama='Template Test', nama_penanda_tangan_kiri='Ketua Jurusan',
            disetujui_pada=timezone.now(), dibuat_oleh=self.laboran,
        )
        self.template.tanda_tangan_kiri.save('ttd-kiri.png', ContentFile(buffer.getvalue()), save=True)
        self.lab.tanda_tangan_kepala_lab.save('ttd-kanan.png', ContentFile(buffer.getvalue()), save=True)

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

    def test_preview_numbers_follow_issue_order_and_keep_issued_number(self):
        first = self._user('0642201401', 'Aslab Satu')
        second = self._user('0642201402', 'Aslab Dua')
        self._registration(first)
        self._registration(second)
        self.assertEqual(preview_certificate_number(self.period, first.nim_nik, self.lab.pk),
                         '40/PL.06/FTI-TIF/VI/2025')
        self.assertEqual(preview_certificate_number(self.period, second.nim_nik, self.lab.pk),
                         '41/PL.06/FTI-TIF/VI/2025')
        SertifikatAsleb.objects.create(
            nim=first.nim_nik, nama=first.nama_pengguna, periode=self.period,
            laboratorium=self.lab, template=self.template, mata_kuliah=self.matkul.nama,
            nomor_urut=40, nomor='40/PL.06/FTI-TIF/VI/2025', berkas='sertifikat_asleb/terbit/test.pdf',
        )
        self.assertEqual(preview_certificate_number(self.period, first.nim_nik, self.lab.pk),
                         '40/PL.06/FTI-TIF/VI/2025')
        self.assertEqual(preview_certificate_number(self.period, second.nim_nik, self.lab.pk),
                         '41/PL.06/FTI-TIF/VI/2025')

    def test_preview_pdf_uses_selected_aslab_number(self):
        users = [self._user('0642201401', 'Aslab Satu'), self._user('0642201402', 'Aslab Dua')]
        records = []
        for user in users:
            self._registration(user)
            registration = PendaftaranAsleb.objects.get(nim=user.nim_nik, periode=self.period)
            records.append(RiwayatAsleb.objects.create(
                nim=user.nim_nik, nama=user.nama_pengguna, periode=self.period,
                matkul=self.matkul, metode_rekening='bank', source_pendaftaran_id=registration.pk,
            ))
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_preview', args=[self.template.pk]),
        )
        for record, number in zip(records, (40, 41)):
            response = self.client.get(url, {'record': record.pk})
            self.assertEqual(response.status_code, 200)
            document = pypdfium2.PdfDocument(response.content)
            self.assertIn(f'{number}/PL.06/FTI-TIF/VI/2025', document[0].get_textpage().get_text_range())
            document.close()
        response = self.client.get(url, {'all': '1', 'period': self.period.pk})
        self.assertEqual(response.status_code, 200)
        document = pypdfium2.PdfDocument(response.content)
        self.assertEqual(len(document), 2)
        for index, number in enumerate((40, 41)):
            self.assertIn(f'{number}/PL.06/FTI-TIF/VI/2025', document[index].get_textpage().get_text_range())
        document.close()

    def test_batch_preview_includes_other_labs_and_handles_empty_period(self):
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_preview', args=[self.template.pk]),
        )
        self.assertEqual(self.client.get(url, {'all': '1', 'period': self.period.pk}).status_code, 404)
        other_lab = RuanganLab.objects.create(kode='LAB-OTHER', nama='Laboratorium Lain', kepala_lab='Kepala Lain')
        with self.lab.tanda_tangan_kepala_lab.open('rb') as signature:
            other_lab.tanda_tangan_kepala_lab.save('ttd-lain.png', ContentFile(signature.read()), save=True)
        other_course = MataKuliahAsleb.objects.create(
            kode='CERT_OTHER', nama='Matkul Lain', dosen='Dosen', kelas='TIF-01', laboratorium=other_lab,
        )
        outsider = self._user('0642201401', 'Aslab Lab Lain')
        member = self._user('0642201402', 'Aslab Lab Saya')
        for user, course in ((outsider, other_course), (member, self.matkul)):
            PendaftaranAsleb.objects.create(
                nama=user.nama_pengguna, nim=user.nim_nik, no_hp=user.no_hp, email=user.email,
                program_studi=user.prodi, semester=4, matkul=course, periode=self.period,
                status='digenerate',
            )
        response = self.client.get(url, {'all': '1', 'period': self.period.pk})
        self.assertEqual(response.status_code, 200)
        document = pypdfium2.PdfDocument(response.content)
        self.assertEqual(len(document), 2)
        text = ' '.join(page.get_textpage().get_text_range() for page in document)
        self.assertIn('Aslab Lab Saya', text)
        self.assertIn('Aslab Lab Lain', text)
        self.assertIn('40/PL.06/FTI-TIF/VI/2025', text)
        self.assertIn('41/PL.06/FTI-TIF/VI/2025', text)
        document.close()

    def test_preview_forms_do_not_trigger_global_navigation_loader(self):
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pratinjau semua')
        self.assertContains(response, 'data-no-global-loading="true"')

    def test_academic_year_and_semester_follow_six_month_period(self):
        self.assertEqual(academic_period_labels(self.period), ('2024/2025', 'Genap'))
        second_half = PeriodeAsleb.get_for_date(date(2026, 9, 1))
        self.assertEqual(academic_period_labels(second_half), ('2026/2027', 'Gasal'))
        self.template.markup_html = DEFAULT_HTML + '<p>{{tahun_akademik}} - {{semester_akademik}} - {{semester}}</p>'
        self.template.stylesheet_css = DEFAULT_CSS
        pdf = render_sertifikat(
            self.template, nama='Aslab Contoh', nim='0642201401',
            periode=self.period, mata_kuliah=['Pemrograman'], laboratorium=self.lab,
        )
        document = pypdfium2.PdfDocument(pdf)
        self.assertIn('2024/2025 - Genap - Genap', document[0].get_textpage().get_text_range())
        document.close()

    def test_markup_placeholders_are_escaped_and_external_content_rejected(self):
        validate_certificate_markup(DEFAULT_HTML, DEFAULT_CSS)
        combined = combine_certificate_code(DEFAULT_HTML, DEFAULT_CSS)
        self.assertEqual(split_certificate_code(combined), (DEFAULT_HTML, DEFAULT_CSS.strip()))
        full_document = ('<!DOCTYPE html><html><head><meta charset="UTF-8">'
                         '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
                         '<title>Sertifikat</title><style>p { color: black; }</style></head>'
                         '<body>' + DEFAULT_HTML + '</body></html>')
        markup, css = split_certificate_code(full_document)
        self.assertEqual(markup, DEFAULT_HTML)
        validate_certificate_markup(markup, css)
        unsafe_document = full_document.replace('<meta charset="UTF-8">', '<meta http-equiv="refresh" content="0;url=https://example.com">')
        with self.assertRaisesRegex(ValueError, 'meta'):
            validate_certificate_markup(*split_certificate_code(unsafe_document))
        with self.assertRaisesRegex(ValueError, r'Placeholder CSS \{\{nama\}\} tidak didukung'):
            validate_certificate_markup(DEFAULT_HTML, DEFAULT_CSS + '.name { color: {{nama}}; }')
        alternate_period = DEFAULT_HTML.replace('{{periode}}', '{{tahun_akademik}} - {{semester}}')
        validate_certificate_markup(alternate_period, DEFAULT_CSS + '.signature img[src^="{{"] { display: none; }')
        background_html = DEFAULT_HTML + '<img src="{{background_sertifikat}}" width="10" height="10">'
        background_css = DEFAULT_CSS + '.stamp { background-image: url("{{background_sertifikat}}"); }'
        validate_certificate_markup(background_html, background_css)
        self.assertIn('src="data:image/png;base64,abc"', render_markup(background_html, {
            key: 'data:image/png;base64,abc' if key == 'background_sertifikat' else 'Contoh'
            for key in ('judul', 'nomor_sertifikat', 'pengantar', 'nama', 'nim',
                        'keterangan', 'mata_kuliah', 'periode', 'jabatan_kajur',
                        'nama_kajur', 'ttd_kajur', 'laboratorium',
                        'nama_kepala_lab', 'ttd_kepala_lab', 'background_sertifikat')
        }))
        self.assertIn('data:image/png;base64,abc', render_stylesheet(background_css, {
            'background_sertifikat': 'data:image/png;base64,abc',
        }))
        markup = render_markup(DEFAULT_HTML, {
            key: '<script>alert(1)</script>' if key == 'nama' else 'Contoh'
            for key in ('judul', 'nomor_sertifikat', 'pengantar', 'nama', 'nim',
                        'keterangan', 'mata_kuliah', 'periode', 'jabatan_kajur',
                        'nama_kajur', 'ttd_kajur', 'laboratorium',
                        'nama_kepala_lab', 'ttd_kepala_lab')
        })
        self.assertIn('&lt;script&gt;', markup)
        self.assertNotIn('<script>', markup)
        with self.assertRaises(ValueError):
            validate_certificate_markup(DEFAULT_HTML + '<img src="https://example.com/a.png">', DEFAULT_CSS)
        with self.assertRaises(ValueError):
            validate_certificate_markup(DEFAULT_HTML + '<table background="https://example.com/a.png"></table>', DEFAULT_CSS)
        with self.assertRaises(ValueError):
            validate_certificate_markup(DEFAULT_HTML, DEFAULT_CSS + '@import url(https://example.com/x.css);')

    def test_html_css_template_renders_one_page_with_signatures(self):
        self.template.markup_html = DEFAULT_HTML + '<p>{{kepala_lab}}</p>'
        self.template.stylesheet_css = DEFAULT_CSS
        self.template.save(update_fields=['markup_html', 'stylesheet_css'])
        content = render_sertifikat(
            self.template, nama='Aslab Contoh', nim='0642201401',
            periode=self.period, mata_kuliah=['Pemrograman'], laboratorium=self.lab,
        )
        document = pypdfium2.PdfDocument(content)
        self.assertEqual(len(document), 1)
        text = document[0].get_textpage().get_text_range()
        self.assertIn('Aslab Contoh', text)
        self.assertIn('0642201401', text)
        self.assertIn('Kepala Pemrograman', text)
        self.assertEqual(text.count('Kepala Pemrograman'), 2)
        document.close()

    def test_background_alias_is_rendered_in_pdf(self):
        with self.template.tanda_tangan_kiri.open('rb') as image:
            content = image.read()
        self.template.latar.save('latar.png', ContentFile(content), save=False)
        self.template.markup_html = DEFAULT_HTML + '<img src="{{background_sertifikat}}" width="10" height="10">'
        self.template.stylesheet_css = DEFAULT_CSS + '.stamp { background-image: url("{{background_sertifikat}}"); }'
        self.template.save()
        pdf = render_sertifikat(
            self.template, nama='Aslab Contoh', nim='0642201401',
            periode=self.period, mata_kuliah=['Pemrograman'], laboratorium=self.lab,
        )
        document = pypdfium2.PdfDocument(pdf)
        self.assertEqual(len(document), 1)
        self.assertIn('Aslab Contoh', document[0].get_textpage().get_text_range())
        document.close()

    def test_background_placeholder_requires_uploaded_image(self):
        self.template.markup_html = DEFAULT_HTML + '<img src="{{background_sertifikat}}" alt="">'
        self.template.stylesheet_css = DEFAULT_CSS
        with self.assertRaisesRegex(ValueError, 'Gambar latar sertifikat belum diunggah'):
            render_sertifikat(
                self.template, nama='Aslab Contoh', nim='0642201401',
                periode=self.period, mata_kuliah=['Pemrograman'], laboratorium=self.lab,
            )

    def test_modern_design_renders_dynamic_fields_without_background_image(self):
        self.template.gaya = 'modern'
        self.template.warna_utama = '#173579'
        self.template.warna_aksen = '#e8ad16'
        self.template.save(update_fields=['gaya', 'warna_utama', 'warna_aksen'])
        pdf = render_sertifikat(
            self.template, nama='Aslab Contoh', nim='0642201401',
            periode=self.period, mata_kuliah=['Pemrograman'], laboratorium=self.lab,
        )
        document = pypdfium2.PdfDocument(pdf)
        text = document[0].get_textpage().get_text_range()
        self.assertIn('Aslab Contoh', text)
        self.assertIn('0642201401', text)
        self.assertIn('Pemrograman', text)
        document.close()

    def test_backfill_creates_missing_experience(self):
        user = self._user('0642201403', 'Aslab Lama')
        self._registration(user).delete()
        self.assertEqual(issue_sertificates_for_period(self.period), 1)
        experience = PengalamanPengguna.objects.get(pengguna=user)
        self.assertEqual(experience.sertifikat_asleb.nomor, '40/PL.06/FTI-TIF/VI/2025')
        self.assertEqual(issue_sertificates_for_period(self.period), 0)
        self.assertEqual(PengalamanPengguna.objects.filter(pengguna=user).count(), 1)

    def test_shared_template_previews_all_labs_with_their_own_heads(self):
        other_laboran = self._user('999002', 'Laboran Data', 'laboran')
        other_lab = RuanganLab.objects.create(kode='LAB-DATA', nama='Laboratorium Data', kepala_lab='Kepala Data')
        other_lab.laboran_akun.add(other_laboran)
        with self.lab.tanda_tangan_kepala_lab.open('rb') as signature:
            other_lab.tanda_tangan_kepala_lab.save('ttd-data.png', ContentFile(signature.read()), save=True)
        other_course = MataKuliahAsleb.objects.create(
            kode='CERT_DATA', nama='Analitik Data', dosen='Dosen', kelas='TIF-02', laboratorium=other_lab,
        )
        first = self._user('0642201401', 'Aslab Pemrograman')
        second = self._user('0642201402', 'Aslab Data')
        self._registration(first)
        PendaftaranAsleb.objects.create(
            nama=second.nama_pengguna, nim=second.nim_nik, no_hp=second.no_hp,
            email=second.email, program_studi=second.prodi, semester=4,
            matkul=other_course, periode=self.period, status='digenerate',
        )
        self.template.markup_html = DEFAULT_HTML
        self.template.stylesheet_css = DEFAULT_CSS
        self.template.save(update_fields=['markup_html', 'stylesheet_css'])
        session = self.client.session
        session['pengguna_id'] = other_laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(reverse('pendaftaran_asleb:certificate_templates'))
        self.assertContains(self.client.get(page), self.template.nama)
        preview = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_preview', args=[self.template.pk]),
        )
        response = self.client.get(preview, {'all': '1', 'period': self.period.pk})
        self.assertEqual(response.status_code, 200)
        document = pypdfium2.PdfDocument(response.content)
        self.assertEqual(len(document), 2)
        text = ' '.join(page.get_textpage().get_text_range() for page in document)
        self.assertIn('Aslab Pemrograman', text)
        self.assertIn('Aslab Data', text)
        self.assertIn('Kepala Pemrograman', text)
        self.assertIn('Kepala Data', text)
        document.close()
        self.assertEqual(issue_sertificates_for_period(self.period), 2)
        self.assertEqual(set(SertifikatAsleb.objects.values_list('template_id', flat=True)), {self.template.pk})

    def test_preview_marks_missing_head_signature_without_allowing_issue(self):
        user = self._user('0642201401', 'Aslab Satu')
        self._registration(user)
        self.template.markup_html = DEFAULT_HTML
        self.template.stylesheet_css = DEFAULT_CSS
        self.template.save(update_fields=['markup_html', 'stylesheet_css'])
        self.lab.tanda_tangan_kepala_lab.delete(save=True)
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        preview = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_preview', args=[self.template.pk]),
        )
        response = self.client.get(preview, {'all': '1', 'period': self.period.pk})
        self.assertEqual(response.status_code, 200)
        document = pypdfium2.PdfDocument(response.content)
        self.assertIn('Tanda tangan kepala lab belum diisi', document[0].get_textpage().get_text_range())
        document.close()
        with self.assertRaisesMessage(ValueError, 'tanda tangan kepala Laboratorium Pemrograman belum lengkap'):
            issue_sertificates_for_period(self.period)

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

    def test_only_unused_draft_can_be_deleted_and_its_image_is_removed(self):
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_delete', args=[self.template.pk]),
        )
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.template.disetujui_pada = None
        self.template.save(update_fields=['disetujui_pada'])
        image_name = self.template.tanda_tangan_kiri.name
        self.assertTrue(default_storage.exists(image_name))
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(TemplateSertifikatAsleb.objects.filter(pk=self.template.pk).exists())
        self.assertFalse(default_storage.exists(image_name))

    def test_draft_used_by_certificate_cannot_be_deleted(self):
        self.template.disetujui_pada = None
        self.template.save(update_fields=['disetujui_pada'])
        SertifikatAsleb.objects.create(
            nim='0642201401', nama='Aslab Satu', periode=self.period,
            laboratorium=self.lab, template=self.template, mata_kuliah=self.matkul.nama,
            nomor_urut=40, nomor='40/PL.06/FTI-TIF/VI/2025', berkas='sertifikat_asleb/terbit/test.pdf',
        )
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_delete', args=[self.template.pk]),
        )
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertTrue(TemplateSertifikatAsleb.objects.filter(pk=self.template.pk).exists())

    def test_delete_button_is_visible_only_for_drafts(self):
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        delete_path = reverse('pendaftaran_asleb:certificate_template_delete', args=[self.template.pk])
        self.assertNotContains(self.client.get(page), delete_path)
        self.template.disetujui_pada = None
        self.template.save(update_fields=['disetujui_pada'])
        self.assertContains(self.client.get(page), delete_path)

    def test_editing_draft_invalidates_previous_preview(self):
        self.template.disetujui_pada = None
        self.template.ditinjau_pada = timezone.now()
        self.template.save(update_fields=['disetujui_pada', 'ditinjau_pada'])
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_update', args=[self.template.pk]),
        )
        response = self.client.post(url, {
            'nama': 'Template HTML Baru', 'kode_template': combine_certificate_code(DEFAULT_HTML, DEFAULT_CSS),
            'judul': 'SERTIFIKAT',
            'pengantar': 'Universitas Trisakti memberikan penghargaan kepada',
            'keterangan': 'Atas partisipasinya sebagai Asisten Laboratorium',
            'jabatan_penanda_tangan_kiri': 'Ketua Jurusan Teknik Informatika',
            'nama_penanda_tangan_kiri': 'Ketua Jurusan',
        })
        self.assertEqual(response.status_code, 302)
        self.template.refresh_from_db()
        self.assertEqual(self.template.markup_html, DEFAULT_HTML)
        self.assertIsNone(self.template.ditinjau_pada)

    def test_inline_code_editor_updates_only_draft_and_requires_new_preview(self):
        self.template.disetujui_pada = None
        self.template.ditinjau_pada = timezone.now()
        self.template.save(update_fields=['disetujui_pada', 'ditinjau_pada'])
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_code_update', args=[self.template.pk]),
        )
        self.assertContains(self.client.get(page), f'action="{reverse("pendaftaran_asleb:certificate_template_code_update", args=[self.template.pk])}"')
        updated_html = DEFAULT_HTML.replace('class="certificate"', 'class="certificate updated"')
        response = self.client.post(url, {'kode_template': combine_certificate_code(updated_html, DEFAULT_CSS)})
        self.assertEqual(response.status_code, 302)
        self.template.refresh_from_db()
        self.assertEqual(self.template.markup_html, updated_html)
        self.assertIsNone(self.template.ditinjau_pada)
        self.assertEqual(self.template.nama, 'Template Test')

        self.template.disetujui_pada = timezone.now()
        self.template.save(update_fields=['disetujui_pada'])
        self.assertEqual(self.client.post(url, {'kode_template': combine_certificate_code(DEFAULT_HTML, DEFAULT_CSS)}).status_code, 404)
        self.assertNotContains(self.client.get(page), f'action="{reverse("pendaftaran_asleb:certificate_template_code_update", args=[self.template.pk])}"')

    def test_active_template_edit_link_opens_prefilled_revision_without_approval_button(self):
        self.template.ditinjau_pada = timezone.now()
        self.template.save(update_fields=['ditinjau_pada'])
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        response = self.client.get(page)
        self.assertContains(response, f'?copy={self.template.pk}#certificate-editor-section')
        self.assertNotContains(response, f'action="{reverse("pendaftaran_asleb:certificate_template_approve", args=[self.template.pk])}"')
        response = self.client.get(page, {'copy': str(self.template.pk)})
        self.assertContains(response, f'Revisi template: {self.template.nama}')
        self.assertIn('class="certificate"', response.context['form']['kode_template'].value())
        self.assertContains(response, 'Simpan draf template')

    def test_deactivate_active_template_does_not_reactivate_previous_approval(self):
        older = TemplateSertifikatAsleb.objects.create(
            nama='Template lama', dibuat_oleh=self.laboran,
            disetujui_pada=timezone.now() - timedelta(days=2), aktif=False,
            nama_penanda_tangan_kiri='Ketua Jurusan',
            tanda_tangan_kiri=self.template.tanda_tangan_kiri.name,
        )
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        deactivate = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_deactivate', args=[self.template.pk]),
        )
        self.assertContains(self.client.get(page), f'action="{reverse("pendaftaran_asleb:certificate_template_deactivate", args=[self.template.pk])}"')
        self.assertEqual(self.client.get(deactivate).status_code, 405)
        self.assertEqual(self.client.post(deactivate).status_code, 302)
        self.template.refresh_from_db()
        older.refresh_from_db()
        self.assertFalse(self.template.aktif)
        self.assertFalse(older.aktif)
        self.assertIsNotNone(self.template.disetujui_pada)
        self.assertIsNone(self.client.get(page).context['current_template'])
        self.assertEqual(issue_sertificates_for_period(self.period), 0)
        self.assertEqual(self.client.post(deactivate).status_code, 404)

    def test_inactive_approved_template_can_be_reactivated(self):
        older = TemplateSertifikatAsleb.objects.create(
            nama='Template lama', dibuat_oleh=self.laboran,
            disetujui_pada=timezone.now() - timedelta(days=2), aktif=False,
            nama_penanda_tangan_kiri='Ketua Jurusan',
            tanda_tangan_kiri=self.template.tanda_tangan_kiri.name,
        )
        original_approval = older.disetujui_pada
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        activate = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_approve', args=[older.pk]),
        )
        self.assertContains(self.client.get(page), f'action="{reverse("pendaftaran_asleb:certificate_template_approve", args=[older.pk])}"')
        self.assertEqual(self.client.get(activate).status_code, 405)
        self.assertEqual(self.client.post(activate).status_code, 302)
        older.refresh_from_db()
        self.template.refresh_from_db()
        self.assertTrue(older.aktif)
        self.assertFalse(self.template.aktif)
        self.assertEqual(older.disetujui_pada, original_approval)
        self.assertEqual(self.client.get(page).context['current_template'], older)

    def test_invalid_html_keeps_editor_contents(self):
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_create'),
        )
        response = self.client.post(url, {
            'nama': 'Template belum valid',
            'kode_template': combine_certificate_code(DEFAULT_HTML + '<script>alert(1)</script>', DEFAULT_CSS),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Elemen HTML &lt;script&gt; tidak diizinkan.')
        self.assertContains(response, 'alert(1)')

    def test_two_labs_use_their_own_heads_and_separate_certificates(self):
        second_lab = RuanganLab.objects.create(kode='LAB-KEDUA', nama='Laboratorium Jaringan', kepala_lab='Kepala Jaringan')
        with self.lab.tanda_tangan_kepala_lab.open('rb') as signature:
            signature_bytes = signature.read()
        second_lab.tanda_tangan_kepala_lab.save(
            'ttd-jaringan.png', ContentFile(signature_bytes), save=True,
        )
        second_course = MataKuliahAsleb.objects.create(
            kode='CERT_NETWORK', nama='Jaringan Komputer', dosen='Dosen', kelas='TIF-01', laboratorium=second_lab,
        )
        user = self._user('0642201405', 'Aslab Dua Lab')
        self._registration(user)
        PendaftaranAsleb.objects.create(
            nama=user.nama_pengguna, nim=user.nim_nik, no_hp=user.no_hp, email=user.email,
            program_studi=user.prodi, semester=4, matkul=second_course,
            periode=self.period, status='digenerate',
        )
        self.assertEqual(issue_sertificates_for_period(self.period), 2)
        certs = list(SertifikatAsleb.objects.filter(nim=user.nim_nik).select_related('laboratorium').order_by('nomor_urut'))
        self.assertEqual([cert.nomor_urut for cert in certs], [40, 41])
        self.assertEqual({cert.laboratorium_id for cert in certs}, {self.lab.pk, second_lab.pk})
        for cert in certs:
            with cert.berkas.open('rb') as pdf_file:
                document = pypdfium2.PdfDocument(pdf_file.read())
                text = document[0].get_textpage().get_text_range()
                self.assertIn(cert.laboratorium.kepala_lab, text)
                self.assertIn('Ketua Jurusan', text)
                document.close()
        self.assertEqual(issue_sertificates_for_period(self.period), 0)

    def test_laboran_can_replace_assigned_head_signature_only(self):
        other_lab = RuanganLab.objects.create(kode='LAB-LAIN', nama='Laboratorium Lain')
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_templates'),
        )
        self.assertContains(self.client.get(page), 'Kepala laboratorium')
        self.assertContains(self.client.get(page), self.lab.nama)
        page_response = self.client.get(page)
        self.assertContains(page_response, 'name="kode_template"')
        self.assertContains(page_response, '<code>kepala_lab</code>', html=True)
        self.assertNotContains(page_response, 'name="markup_html"')
        self.assertNotContains(page_response, 'name="stylesheet_css"')
        url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_head_update', args=[self.lab.pk]),
        )
        other_url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_head_update', args=[other_lab.pk]),
        )
        with self.lab.tanda_tangan_kepala_lab.open('rb') as signature:
            content = signature.read()
        self.assertEqual(self.client.post(other_url, {
            'kepala_lab': 'Tidak Boleh',
            'tanda_tangan_kepala_lab': SimpleUploadedFile('signature.png', content, content_type='image/png'),
        }).status_code, 404)
        self.assertEqual(self.client.post(url, {'kepala_lab': 'Kepala Tanpa Upload Baru'}).status_code, 302)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.kepala_lab, 'Kepala Tanpa Upload Baru')
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(url, {
                'kepala_lab': 'Kepala Baru',
                'tanda_tangan_kepala_lab': SimpleUploadedFile('signature.png', content, content_type='image/png'),
            }).status_code, 302)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.kepala_lab, 'Kepala Baru')
        self.assertTrue(self.lab.tanda_tangan_kepala_lab.name)

    def test_chair_is_configured_once_for_all_templates(self):
        second_template = TemplateSertifikatAsleb.objects.create(
            nama='Template Kedua', dibuat_oleh=self.laboran,
            nama_penanda_tangan_kiri='Nama Lama',
        )
        for template in (self.template, second_template):
            template.markup_html = DEFAULT_HTML
            template.stylesheet_css = DEFAULT_CSS
            template.save(update_fields=['markup_html', 'stylesheet_css'])
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(reverse('pendaftaran_asleb:certificate_templates'))
        response = self.client.get(page)
        self.assertContains(response, 'Ketua Jurusan Teknik Informatika')
        self.assertNotContains(response, 'name="nama_penanda_tangan_kiri"')
        self.assertNotContains(response, 'name="tanda_tangan_kiri"')
        url = PenggunaLoginRequiredMiddleware.internal_path(reverse('pendaftaran_asleb:certificate_chair_update'))
        with self.template.tanda_tangan_kiri.open('rb') as signature:
            content = signature.read()
        response = self.client.post(url, {
            'nama': 'Ketua Jurusan Baru',
            'tanda_tangan': SimpleUploadedFile('ketua.png', content, content_type='image/png'),
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PenandaTanganJurusan.objects.get(pk=1).nama, 'Ketua Jurusan Baru')
        for template in (self.template, second_template):
            pdf = render_sertifikat(
                template, nama='Aslab Contoh', nim='0642201401', periode=self.period,
                mata_kuliah=['Pemrograman'], laboratorium=self.lab,
            )
            document = pypdfium2.PdfDocument(pdf)
            text = document[0].get_textpage().get_text_range()
            self.assertIn('Ketua Jurusan Baru', text)
            self.assertNotIn('Nama Lama', text)
            document.close()

    def test_admin_manages_all_signatures_but_not_template_editor(self):
        admin = self._user('999003', 'Super Admin', 'admin')
        other_lab = RuanganLab.objects.create(
            kode='LAB-INACTIVE', nama='Laboratorium Tidak Aktif', aktif=False,
        )
        session = self.client.session
        session['pengguna_id'] = admin.pk
        session.save()
        page = PenggunaLoginRequiredMiddleware.internal_path(reverse('pendaftaran_asleb:certificate_templates'))
        response = self.client.get(page)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Tanda Tangan Sertifikat')
        self.assertContains(response, self.lab.nama)
        self.assertContains(response, other_lab.nama)
        self.assertNotContains(response, 'id="certificate-editor"')
        self.assertIn('Tanda Tangan Sertifikat', [link['title'] for link in response.context['sidebar_links']])
        with self.template.tanda_tangan_kiri.open('rb') as signature:
            content = signature.read()
        chair_url = PenggunaLoginRequiredMiddleware.internal_path(reverse('pendaftaran_asleb:certificate_chair_update'))
        self.assertEqual(self.client.post(chair_url, {
            'nama': 'Ketua Baru',
            'tanda_tangan': SimpleUploadedFile('ketua.png', content, content_type='image/png'),
        }).status_code, 302)
        self.assertEqual(PenandaTanganJurusan.objects.get(pk=1).nama, 'Ketua Baru')
        head_url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_head_update', args=[other_lab.pk]),
        )
        self.assertEqual(self.client.post(head_url, {
            'kepala_lab': 'Kepala Baru',
            'tanda_tangan_kepala_lab': SimpleUploadedFile('kepala.png', content, content_type='image/png'),
        }).status_code, 302)
        other_lab.refresh_from_db()
        self.assertEqual(other_lab.kepala_lab, 'Kepala Baru')
        create_url = PenggunaLoginRequiredMiddleware.internal_path(
            reverse('pendaftaran_asleb:certificate_template_create'),
        )
        self.assertRedirects(self.client.post(create_url), reverse('dashboard:home'), fetch_redirect_response=False)
