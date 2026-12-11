from io import BytesIO
from datetime import timedelta
import logging

import pypdfium2

from django.core.files.base import ContentFile
from django.core.mail import get_connection
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.lib.utils import simpleSplit
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas

from apps.core.emails import send_branded_email
from apps.pengguna.models import PengalamanPengguna, Pengguna

from .models import PendaftaranAsleb, PenandaTanganJurusan, RiwayatAsleb, SertifikatAsleb, TemplateSertifikatAsleb
from .certificate_markup import academic_period_labels, image_data_url, render_markup, render_stylesheet, validate_certificate_markup


def _draw_text(pdf, text, *, y, font, maximum, width, lines=1, x=421):
    text = str(text).strip()
    for size in range(maximum, 10, -1):
        wrapped = simpleSplit(text, font, size, width)
        if len(wrapped) <= lines and all(pdf.stringWidth(line, font, size) <= width for line in wrapped):
            break
    else:
        raise ValueError(f'Teks sertifikat terlalu panjang: {text[:60]}')
    pdf.setFont(font, size)
    for index, line in enumerate(wrapped):
        pdf.drawCentredString(x, y - index * (size + 3), line)


def format_nomor_sertifikat(periode, urut):
    roman = ('I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI', 'XII')
    return f'{urut}/{periode.kode_sertifikat}/{periode.kode_unit_sertifikat}/{roman[periode.selesai.month - 1]}/{periode.selesai.year}'


def certificate_chair(template):
    shared = PenandaTanganJurusan.objects.filter(pk=1).first()
    if shared and shared.nama and shared.tanda_tangan:
        return shared.jabatan, shared.nama, shared.tanda_tangan
    return template.jabatan_penanda_tangan_kiri, template.nama_penanda_tangan_kiri, template.tanda_tangan_kiri


def certificate_candidates(period, nims=None):
    records = RiwayatAsleb.objects.filter(periode=period).select_related('matkul__laboratorium').order_by('nim', 'matkul__nama')
    if nims is not None:
        records = records.filter(nim__in=nims)
    grouped = {}

    def add_course(nim, name, course):
        lab = course.laboratorium
        if not lab:
            raise ValueError(f'Laboratorium mata kuliah {course.nama} belum ditentukan.')
        entry = grouped.setdefault((nim, lab.pk), {'nama': name, 'matkul': [], 'lab': lab})
        if course.nama not in entry['matkul']:
            entry['matkul'].append(course.nama)

    for record in records:
        add_course(record.nim, record.nama, record.matkul)
    registrations = PendaftaranAsleb.objects.filter(
        periode=period, status='digenerate',
    ).select_related('matkul__laboratorium').order_by('nim', 'matkul__nama')
    if nims is not None:
        registrations = registrations.filter(nim__in=nims)
    for registration in registrations:
        add_course(registration.nim, registration.nama, registration.matkul)
    return grouped


def preview_certificate_number(period, nim, lab_id):
    for entry, number in preview_certificate_entries(period):
        if (entry['nim'], entry['lab'].pk) == (nim, lab_id):
            return number
    return None


def preview_certificate_entries(period):
    last_number = SertifikatAsleb.objects.filter(periode=period).aggregate(value=Max('nomor_urut'))['value']
    next_number = (last_number + 1) if last_number is not None else period.nomor_awal_sertifikat
    issued = {
        (certificate.nim, certificate.laboratorium_id): certificate.nomor
        for certificate in SertifikatAsleb.objects.filter(periode=period)
    }
    candidates = certificate_candidates(period)
    valid_nims = set(Pengguna.objects.filter(
        nim_nik__in={nim for nim, _ in candidates},
    ).values_list('nim_nik', flat=True))
    entries = []
    for (candidate_nim, candidate_lab_id), entry in candidates.items():
        if candidate_nim not in valid_nims:
            continue
        number = issued.get((candidate_nim, candidate_lab_id))
        if not number:
            number = format_nomor_sertifikat(period, next_number)
            next_number += 1
        entries.append(({'nim': candidate_nim, **entry}, number))
    return entries


def _render_html_certificates(template, certificates, *, preview=False):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    validate_certificate_markup(template.markup_html, template.stylesheet_css)
    if '{{background_sertifikat}}' in template.markup_html and not template.latar:
        raise ValueError('Gambar latar sertifikat belum diunggah pada template.')

    class CertificateURLFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            if url.startswith(('data:image/png;base64,', 'data:image/jpeg;base64,')):
                return super().fetch(url, headers)
            raise ValueError('Aset eksternal tidak diizinkan pada sertifikat.')

    images = {}

    def image_url(field):
        if not field:
            return ''
        if field.name not in images:
            images[field.name] = image_data_url(field)
        return images[field.name]

    background = image_url(template.latar)
    chair_title, chair_name, chair_signature = certificate_chair(template)
    stylesheet = render_stylesheet(template.stylesheet_css, {
        'latar': background, 'background_sertifikat': background,
    })
    pages = []
    for certificate in certificates:
        nama = certificate['nama']
        nim = certificate['nim']
        periode = certificate['periode']
        mata_kuliah = certificate['mata_kuliah']
        laboratorium = certificate['laboratorium']
        nomor = certificate['nomor']
        if not laboratorium:
            raise ValueError('Laboratorium mata kuliah belum ditentukan.')
        missing_head = not laboratorium.kepala_lab or not laboratorium.tanda_tangan_kepala_lab
        if missing_head and not preview:
            raise ValueError('Nama dan tanda tangan kepala laboratorium belum lengkap.')
        tahun_akademik, semester_akademik = academic_period_labels(periode)
        values = {
            'judul': template.judul,
            'nomor_sertifikat': nomor or format_nomor_sertifikat(periode, periode.nomor_awal_sertifikat),
            'pengantar': template.pengantar,
            'nama': nama,
            'nim': nim,
            'keterangan': template.keterangan,
            'mata_kuliah': ', '.join(mata_kuliah),
            'periode': periode.nama,
            'tahun_akademik': tahun_akademik,
            'semester_akademik': semester_akademik,
            'semester': semester_akademik,
            'jabatan_kajur': chair_title,
            'nama_kajur': chair_name,
            'ttd_kajur': image_url(chair_signature),
            'laboratorium': laboratorium.nama,
            'nama_kepala_lab': laboratorium.kepala_lab or 'Nama kepala lab belum diisi',
            'kepala_lab': laboratorium.kepala_lab or 'Nama kepala lab belum diisi',
            'ttd_kepala_lab': image_url(laboratorium.tanda_tangan_kepala_lab),
            'latar': background,
            'background_sertifikat': background,
        }
        markup = render_markup(template.markup_html, values)
        warning = ('<div class="labhub-signature-warning">PRATINJAU: Tanda tangan kepala lab belum diisi</div>'
                   if missing_head else '')
        pages.append(f'<div class="labhub-certificate-sheet">{markup}{warning}</div>')

    if not pages:
        raise ValueError('Tidak ada sertifikat untuk dipratinjau.')
    pagination = '''.labhub-certificate-sheet { position: relative; }
    .labhub-certificate-sheet + .labhub-certificate-sheet { break-before: page; }
    .labhub-signature-warning { position: absolute; bottom: 7mm; left: 25%; width: 50%;
        text-align: center; color: #b91c1c; background: white; font: bold 10pt Arial, sans-serif; }'''
    try:
        document = HTML(
            string='<html><head><meta charset="utf-8"><style>' + stylesheet + pagination +
            '</style></head><body>' + ''.join(pages) + '</body></html>',
            url_fetcher=CertificateURLFetcher(),
        ).render()
        if len(document.pages) != len(pages):
            raise ValueError('Sertifikat harus muat satu orang per halaman. Periksa ukuran HTML/CSS.')
        return document.write_pdf()
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError('HTML/CSS sertifikat tidak dapat dirender. Periksa kode template.') from exc


def render_sertifikat_batch(template, certificates, *, preview=False):
    certificates = list(certificates)
    if template.markup_html:
        return _render_html_certificates(template, certificates, preview=preview)
    from pypdf import PdfWriter

    writer = PdfWriter()
    for certificate in certificates:
        writer.append(BytesIO(render_sertifikat(template, **certificate)))
    output = BytesIO()
    writer.write(output)
    writer.close()
    return output.getvalue()


def render_sertifikat(template, *, nama, nim, periode, mata_kuliah, laboratorium, nomor=None, preview=False):
    if (not preview or not template.markup_html) and (
        not laboratorium or not laboratorium.kepala_lab or not laboratorium.tanda_tangan_kepala_lab
    ):
        raise ValueError('Nama dan tanda tangan kepala laboratorium belum lengkap.')
    if template.markup_html:
        return _render_html_certificates(template, [{
            'nama': nama, 'nim': nim, 'periode': periode, 'mata_kuliah': mata_kuliah,
            'laboratorium': laboratorium, 'nomor': nomor,
        }], preview=preview)
    width, height = 842, 595
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=(width, height))
    pdf.setTitle(f'Sertifikat Aslab {nama} - {periode.nama}')
    if template.latar:
        with template.latar.open('rb') as background:
            image = Image.open(background)
            image.verify()
        with template.latar.open('rb') as background:
            pdf.drawImage(ImageReader(background), 0, 0, width, height)
    else:
        primary = HexColor(template.warna_utama)
        accent = HexColor(template.warna_aksen)
        pdf.setFillColorRGB(1, 1, 1)
        pdf.rect(0, 0, width, height, fill=1, stroke=0)
        if template.gaya == 'modern':
            pdf.setFillColor(primary)
            pdf.rect(0, height - 22, width, 22, fill=1, stroke=0)
            pdf.rect(0, 0, width, 12, fill=1, stroke=0)
            pdf.setFillColor(accent)
            pdf.rect(0, height - 28, width, 6, fill=1, stroke=0)
            pdf.setStrokeColor(primary)
            pdf.setLineWidth(1)
            pdf.line(120, 275, width - 120, 275)
        else:
            pdf.setStrokeColor(primary)
            pdf.setLineWidth(3)
            pdf.rect(25, 25, width - 50, height - 50, fill=0, stroke=1)
            pdf.setStrokeColor(accent)
            pdf.setLineWidth(2)
            pdf.rect(34, 34, width - 68, height - 68, fill=0, stroke=1)
            pdf.line(130, 322, width - 130, 322)

    pdf.setFillColor(HexColor(template.warna_utama))
    for value, y, font, size, lines in (
        (template.judul, 488, 'Helvetica-Bold', 36, 1),
        (f'Nomor: {nomor or format_nomor_sertifikat(periode, periode.nomor_awal_sertifikat)}', 457, 'Helvetica', 12, 1),
        (template.pengantar, 435, 'Helvetica', 18, 2),
        (nama, 355, 'Helvetica-Bold', 31, 2),
        (nim, 295, 'Helvetica', 17, 1),
        (template.keterangan, 255, 'Helvetica-Bold', 17, 2),
        (f'{periode.nama} - {", ".join(mata_kuliah)}', 208, 'Helvetica', 15, 3),
    ):
        _draw_text(pdf, value, y=y, font=font, maximum=size,
                   width=width - 110, lines=lines)
    chair_title, chair_name, chair_signature = certificate_chair(template)
    for x, title, signer, signature in (
        (218, chair_title, chair_name, chair_signature),
        (624, 'Kepala Laboratorium', laboratorium.kepala_lab, laboratorium.tanda_tangan_kepala_lab),
    ):
        _draw_text(pdf, title, y=150, font='Helvetica', maximum=12, width=310, lines=2, x=x)
        _draw_text(pdf, signer, y=77, font='Helvetica-Bold', maximum=13, width=310, lines=2, x=x)
        if signature:
            with signature.open('rb') as image:
                pdf.drawImage(ImageReader(image), x - 75, 97, 150, 46,
                              preserveAspectRatio=True, anchor='c', mask='auto')
    pdf.showPage()
    pdf.save()
    return output.getvalue()


@transaction.atomic
def _email_sertifikat(sertifikat_id, *, manual=False):
    # Serialize worker, manual action, and issuance callbacks for this certificate.
    sertifikat = SertifikatAsleb.objects.select_for_update().select_related('periode').get(pk=sertifikat_id)
    if sertifikat.dikirim_pada:
        return True
    now = timezone.now()
    if not manual and (sertifikat.email_attempts >= 5 or (
        sertifikat.email_next_attempt and sertifikat.email_next_attempt > now
    )):
        return False
    sertifikat.email_attempts += 1
    sertifikat.email_last_attempt = now
    sent = False
    try:
        pengguna = Pengguna.objects.filter(nim_nik=sertifikat.nim).first()
        if not pengguna or not pengguna.email:
            raise ValueError('Email pengguna belum tersedia.')
        with sertifikat.berkas.open('rb') as document:
            content = document.read()
        sent = send_branded_email(
            subject=f'Sertifikat Asisten Laboratorium {sertifikat.periode.nama}',
            recipients=[pengguna.email],
            text_body=(
                f'Halo {sertifikat.nama}, selamat telah menyelesaikan masa tugas sebagai Asisten Laboratorium '
                f'pada periode {sertifikat.periode.nama}. Terima kasih atas waktu, kontribusi, dan dedikasi Anda '
                'dalam mendampingi kegiatan praktikum. Sertifikat Anda terlampir dan tersedia pada bagian '
                'Pengalaman di profil LabHub.'
            ),
            title='Sertifikat Asisten Laboratorium',
            greeting=f'Halo {sertifikat.nama},',
            intro=(f'Selamat menyelesaikan masa tugas {sertifikat.periode.nama}. '
                   'Terima kasih atas kontribusi dan dedikasi Anda sebagai Asisten Laboratorium.'),
            note='Sertifikat terlampir dan juga tersedia di bagian Pengalaman pada profil LabHub.',
            attachments=[(f'sertifikat-aslab-{sertifikat.nim}.pdf', content, 'application/pdf')],
            fail_silently=False,
            connection=get_connection(timeout=30),
        )
        sertifikat.email_error = '' if sent else 'Layanan email belum berhasil mengirim. Periksa konfigurasi server.'
    except Exception as exc:
        # Never expose SMTP credentials or raw provider responses in the UI.
        logging.getLogger(__name__).warning('Certificate email %s failed (%s)', sertifikat.pk, type(exc).__name__)
        sertifikat.email_error = 'Pengiriman gagal. Periksa alamat email, berkas, dan layanan email server.'
    if sent:
        sertifikat.dikirim_pada = timezone.now()
        sertifikat.email_next_attempt = None
    else:
        sertifikat.email_next_attempt = (
            now + timedelta(minutes=15 * 2 ** min(sertifikat.email_attempts - 1, 6))
            if sertifikat.email_attempts < 5 else None
        )
    sertifikat.save(update_fields=['dikirim_pada', 'email_attempts', 'email_last_attempt', 'email_next_attempt', 'email_error'])
    return bool(sent)


@transaction.atomic
def issue_sertificates_for_period(period, nims=None):
    period = type(period).objects.select_for_update().get(pk=period.pk)
    template = TemplateSertifikatAsleb.objects.filter(disetujui_pada__isnull=False, aktif=True).order_by('-disetujui_pada', '-pk').first()
    if not template:
        return 0
    _, chair_name, chair_signature = certificate_chair(template)
    if not chair_name or not chair_signature:
        raise ValueError('Template aktif belum memiliki nama dan tanda tangan penanda tangan kiri.')
    grouped = certificate_candidates(period, nims)
    created_count = 0
    last_number = SertifikatAsleb.objects.filter(periode=period).aggregate(value=Max('nomor_urut'))['value']
    next_number = (last_number + 1) if last_number is not None else period.nomor_awal_sertifikat
    for (nim, lab_id), entry in grouped.items():
        pengguna = Pengguna.objects.filter(nim_nik=nim).first()
        if not pengguna:
            continue
        lab = entry['lab']
        sertifikat = SertifikatAsleb.objects.filter(nim=nim, periode=period, laboratorium_id=lab_id).first()
        if not sertifikat:
            if not lab.kepala_lab or not lab.tanda_tangan_kepala_lab:
                raise ValueError(f'Nama atau tanda tangan kepala {lab.nama} belum lengkap.')
            nomor = format_nomor_sertifikat(period, next_number)
            pdf = render_sertifikat(template, nama=entry['nama'], nim=nim,
                                    periode=period, mata_kuliah=entry['matkul'],
                                    laboratorium=lab, nomor=nomor)
            sertifikat = SertifikatAsleb(
                nim=nim, nama=entry['nama'], periode=period, template=template, laboratorium=lab,
                mata_kuliah=', '.join(entry['matkul']), nomor_urut=next_number,
                nomor=nomor,
            )
            sertifikat.berkas.save(f'{period.tahun}-{period.semester}-{nim}-{lab.kode}.pdf', ContentFile(pdf), save=False)
            document = pypdfium2.PdfDocument(pdf)
            thumbnail = document[0].render(scale=.5).to_pil()
            thumbnail_bytes = BytesIO()
            thumbnail.save(thumbnail_bytes, format='PNG')
            sertifikat.pratinjau.save(f'{period.tahun}-{period.semester}-{nim}-{lab.kode}.png',
                                      ContentFile(thumbnail_bytes.getvalue()), save=False)
            document.close()
            sertifikat.save()
            created_count += 1
            next_number += 1
        experiences = PengalamanPengguna.objects.filter(
            pengguna=pengguna, otomatis=True, jabatan='Asisten Laboratorium',
            tanggal_selesai=period.selesai,
        )
        experience = experiences.filter(sertifikat_asleb=sertifikat).first()
        if not experience:
            experience = experiences.filter(
                sertifikat_asleb__isnull=True, deskripsi__icontains=entry['matkul'][0],
            ).first()
        if not experience:
            experience = experiences.filter(sertifikat_asleb__isnull=True).first()
        if experience:
            PengalamanPengguna.objects.filter(pk=experience.pk).update(
                file_sertifikat=sertifikat.berkas.name, sertifikat_asleb=sertifikat,
            )
        else:
            PengalamanPengguna.objects.update_or_create(
                source_key=f'aslab-certificate-experience:{period.pk}:{nim}:{lab_id}',
                defaults={
                    'pengguna': pengguna,
                    'jabatan': 'Asisten Laboratorium',
                    'organisasi': f'Universitas Trisakti - {lab.nama}',
                    'tanggal_mulai': period.mulai,
                    'tanggal_selesai': period.selesai,
                    'masih_berjalan': False,
                    'deskripsi': f'Mata kuliah: {sertifikat.mata_kuliah}.',
                    'otomatis': True,
                    'file_sertifikat': sertifikat.berkas.name,
                    'sertifikat_asleb': sertifikat,
                },
            )
        if not sertifikat.dikirim_pada:
            transaction.on_commit(lambda pk=sertifikat.pk: _email_sertifikat(pk))
    return created_count
