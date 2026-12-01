from io import BytesIO

import pypdfium2

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

from apps.core.emails import send_branded_email
from apps.pengguna.models import PengalamanPengguna, Pengguna

from .models import PendaftaranAsleb, RiwayatAsleb, SertifikatAsleb, TemplateSertifikatAsleb


def _draw_text(pdf, text, *, y, font, maximum, width, lines=1):
    text = str(text).strip()
    for size in range(maximum, 10, -1):
        wrapped = simpleSplit(text, font, size, width)
        if len(wrapped) <= lines and all(pdf.stringWidth(line, font, size) <= width for line in wrapped):
            break
    else:
        raise ValueError(f'Teks sertifikat terlalu panjang: {text[:60]}')
    pdf.setFont(font, size)
    for index, line in enumerate(wrapped):
        pdf.drawCentredString(421, y - index * (size + 3), line)


def format_nomor_sertifikat(periode, urut):
    roman = ('I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI', 'XII')
    return f'{urut}/{periode.kode_sertifikat}/{periode.kode_unit_sertifikat}/{roman[periode.selesai.month - 1]}/{periode.selesai.year}'


def render_sertifikat(template, *, nama, nim, periode, mata_kuliah, nomor=None):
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
        pdf.setFillColorRGB(1, 1, 1)
        pdf.rect(0, 0, width, height, fill=1, stroke=0)
        pdf.setStrokeColorRGB(.05, .37, .39)
        pdf.setLineWidth(3)
        pdf.rect(25, 25, width - 50, height - 50, fill=0, stroke=1)

    pdf.setFillColorRGB(.08, .12, .24)
    for value, y, font, size, lines in (
        (template.judul, 488, 'Helvetica-Bold', 36, 1),
        (f'Nomor: {nomor or format_nomor_sertifikat(periode, periode.nomor_awal_sertifikat)}', 457, 'Helvetica', 12, 1),
        (template.pengantar, 435, 'Helvetica', 18, 2),
        (nama, 355, 'Helvetica-Bold', 31, 2),
        (nim, 295, 'Helvetica', 17, 1),
        (template.keterangan, 255, 'Helvetica-Bold', 17, 2),
        (f'{periode.nama} - {", ".join(mata_kuliah)}', 208, 'Helvetica', 15, 3),
        (template.jabatan_penanda_tangan, 151, 'Helvetica', 12, 1),
        (template.nama_penanda_tangan, 81, 'Helvetica-Bold', 13, 1),
    ):
        _draw_text(pdf, value, y=y, font=font, maximum=size,
                   width=width - 110, lines=lines)
    if template.tanda_tangan:
        with template.tanda_tangan.open('rb') as signature:
            pdf.drawImage(ImageReader(signature), width / 2 - 65, 99, 130, 48,
                          preserveAspectRatio=True, anchor='c', mask='auto')
    pdf.showPage()
    pdf.save()
    return output.getvalue()


def _email_sertifikat(sertifikat_id):
    sertifikat = SertifikatAsleb.objects.select_related('periode').get(pk=sertifikat_id)
    if sertifikat.dikirim_pada:
        return
    pengguna = Pengguna.objects.filter(nim_nik=sertifikat.nim).first()
    if not pengguna or not pengguna.email:
        return
    with sertifikat.berkas.open('rb') as document:
        content = document.read()
    sent = send_branded_email(
        subject=f'Sertifikat Asisten Laboratorium {sertifikat.periode.nama}',
        recipients=[pengguna.email],
        text_body=f'Halo {sertifikat.nama}, sertifikat Asisten Laboratorium Anda terlampir dan tersedia pada pengalaman di profil LabHub.',
        title='Sertifikat Asisten Laboratorium',
        intro=f'Masa tugas {sertifikat.periode.nama} telah selesai. Sertifikat Anda terlampir.',
        attachments=[(f'sertifikat-aslab-{sertifikat.nim}.pdf', content, 'application/pdf')],
        fail_silently=True,
    )
    if sent:
        SertifikatAsleb.objects.filter(pk=sertifikat.pk, dikirim_pada__isnull=True).update(dikirim_pada=timezone.now())


@transaction.atomic
def issue_sertificates_for_period(period, nims=None):
    period = type(period).objects.select_for_update().get(pk=period.pk)
    template = TemplateSertifikatAsleb.objects.filter(disetujui_pada__isnull=False).order_by('-disetujui_pada', '-pk').first()
    if not template:
        return 0
    records = RiwayatAsleb.objects.filter(periode=period).select_related('matkul').order_by('nim', 'matkul__nama')
    if nims is not None:
        records = records.filter(nim__in=nims)
    grouped = {}
    for record in records:
        entry = grouped.setdefault(record.nim, {'nama': record.nama, 'matkul': []})
        if record.matkul.nama not in entry['matkul']:
            entry['matkul'].append(record.matkul.nama)
    registrations = PendaftaranAsleb.objects.filter(
        periode=period, status='digenerate',
    ).select_related('matkul').order_by('nim', 'matkul__nama')
    if nims is not None:
        registrations = registrations.filter(nim__in=nims)
    for registration in registrations:
        entry = grouped.setdefault(registration.nim, {'nama': registration.nama, 'matkul': []})
        if registration.matkul.nama not in entry['matkul']:
            entry['matkul'].append(registration.matkul.nama)
    created_count = 0
    last_number = SertifikatAsleb.objects.filter(periode=period).aggregate(value=Max('nomor_urut'))['value']
    next_number = (last_number + 1) if last_number is not None else period.nomor_awal_sertifikat
    for nim, entry in grouped.items():
        pengguna = Pengguna.objects.filter(nim_nik=nim).first()
        if not pengguna:
            continue
        sertifikat = SertifikatAsleb.objects.filter(nim=nim, periode=period).first()
        if not sertifikat:
            nomor = format_nomor_sertifikat(period, next_number)
            pdf = render_sertifikat(template, nama=entry['nama'], nim=nim,
                                    periode=period, mata_kuliah=entry['matkul'], nomor=nomor)
            sertifikat = SertifikatAsleb(
                nim=nim, nama=entry['nama'], periode=period, template=template,
                mata_kuliah=', '.join(entry['matkul']), nomor_urut=next_number,
                nomor=nomor,
            )
            sertifikat.berkas.save(f'{period.tahun}-{period.semester}-{nim}.pdf', ContentFile(pdf), save=False)
            document = pypdfium2.PdfDocument(pdf)
            thumbnail = document[0].render(scale=.5).to_pil()
            thumbnail_bytes = BytesIO()
            thumbnail.save(thumbnail_bytes, format='PNG')
            sertifikat.pratinjau.save(f'{period.tahun}-{period.semester}-{nim}.png',
                                      ContentFile(thumbnail_bytes.getvalue()), save=False)
            document.close()
            sertifikat.save()
            created_count += 1
            next_number += 1
        experiences = PengalamanPengguna.objects.filter(
            pengguna=pengguna, otomatis=True, jabatan='Asisten Laboratorium',
            tanggal_selesai=period.selesai,
        )
        if experiences.exists():
            experiences.update(file_sertifikat=sertifikat.berkas.name, sertifikat_asleb=sertifikat)
        else:
            PengalamanPengguna.objects.update_or_create(
                source_key=f'aslab-certificate-experience:{period.pk}:{nim}',
                defaults={
                    'pengguna': pengguna,
                    'jabatan': 'Asisten Laboratorium',
                    'organisasi': 'Universitas Trisakti - LabHub',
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
