import hashlib
import json

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.core.emails import send_branded_email
from apps.core.permissions import ASISTEN_LAB_ROLE, LABORAN_ROLE
from apps.pendaftaran_asleb.models import MataKuliahAsleb

from .models import Asleb, HasilPraktikumMahasiswa, PengirimanNilaiDosen


def _assigned_course(pengguna, matkul_pk):
    if not pengguna or pengguna.role not in {ASISTEN_LAB_ROLE, LABORAN_ROLE}:
        raise PermissionDenied
    matkul = get_object_or_404(MataKuliahAsleb.objects.select_related('laboratorium'), pk=matkul_pk, aktif=True)
    if pengguna.role == LABORAN_ROLE:
        if not matkul.laboratorium_id or not matkul.laboratorium.laboran_akun.filter(pk=pengguna.pk).exists():
            raise PermissionDenied('Mata kuliah ini bukan tanggung jawab laboratorium Anda.')
    else:
        from .views import get_praktikum_matkul_queryset
        if not get_praktikum_matkul_queryset(pengguna).filter(pk=matkul.pk).exists():
            raise PermissionDenied('Anda tidak ditugaskan pada mata kuliah ini.')
    return matkul


def _current_asleb_period(pengguna):
    asleb = Asleb.objects.filter(nim=pengguna.nim_nik, status='aktif', periode_aktif__isnull=False).order_by('-periode_aktif__mulai').first()
    if not asleb:
        raise PermissionDenied('Masa tugas Asisten Lab sudah tidak aktif.')
    return asleb.periode_aktif


def _snapshot_for(matkul, periode):
    from .views import build_rekap_nilai_excel_rows, build_rekap_nilai_matkul

    hasil = list(HasilPraktikumMahasiswa.objects.select_related('peserta', 'modul').filter(
        modul__matkul=matkul,
        tanggal_praktikum__range=(periode.mulai, periode.selesai),
    ))
    rekap = build_rekap_nilai_matkul(matkul, hasil)
    if not rekap['nilai_target'] or rekap['nilai_terisi'] != rekap['nilai_target']:
        raise ValueError('Nilai semua peserta pada setiap modul harus lengkap sebelum diserahkan.')
    return build_rekap_nilai_excel_rows(matkul, rekap)


def _snapshot_digest(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@require_GET
def review_nilai_dosen(request, matkul_pk):
    pengguna = getattr(request, 'current_pengguna', None)
    matkul = _assigned_course(pengguna, matkul_pk)
    if pengguna.role == ASISTEN_LAB_ROLE:
        periode = _current_asleb_period(pengguna)
        delivery = PengirimanNilaiDosen.objects.filter(matkul=matkul, periode=periode).first()
        try:
            rows = _snapshot_for(matkul, periode) if not delivery or delivery.status != PengirimanNilaiDosen.STATUS_TERKIRIM else delivery.snapshot_rows
            ready = True
        except ValueError:
            rows, ready = [], False
    else:
        delivery = PengirimanNilaiDosen.objects.filter(matkul=matkul).select_related('periode', 'diserahkan_oleh').first()
        rows = delivery.snapshot_rows if delivery else []
        ready = bool(delivery)
    return render(request, 'asleb/review_nilai_dosen.html', {
        'matkul': matkul, 'delivery': delivery, 'rows': rows,
        'digest': _snapshot_digest(rows), 'ready': ready,
        'is_asleb': pengguna.role == ASISTEN_LAB_ROLE,
    })


@require_POST
def submit_nilai_dosen(request, matkul_pk):
    pengguna = getattr(request, 'current_pengguna', None)
    matkul = _assigned_course(pengguna, matkul_pk)
    if pengguna.role != ASISTEN_LAB_ROLE:
        raise PermissionDenied
    periode = _current_asleb_period(pengguna)
    try:
        rows = _snapshot_for(matkul, periode)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
    with transaction.atomic():
        delivery, _ = PengirimanNilaiDosen.objects.select_for_update().get_or_create(
            matkul=matkul, periode=periode,
            defaults={'snapshot_rows': rows, 'diserahkan_oleh': pengguna},
        )
        if delivery.status == PengirimanNilaiDosen.STATUS_TERKIRIM:
            messages.warning(request, 'Rekap periode ini sudah dikirim ke dosen.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        delivery.snapshot_rows = rows
        delivery.diserahkan_oleh = pengguna
        delivery.diserahkan_pada = timezone.now()
        delivery.save(update_fields=['snapshot_rows', 'diserahkan_oleh', 'diserahkan_pada'])
    messages.success(request, 'Rekap nilai diserahkan untuk diperiksa laboran.')
    return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)


@require_POST
def send_nilai_dosen(request, matkul_pk):
    pengguna = getattr(request, 'current_pengguna', None)
    matkul = _assigned_course(pengguna, matkul_pk)
    if pengguna.role != LABORAN_ROLE:
        raise PermissionDenied
    try:
        validate_email(matkul.email_dosen)
    except ValidationError:
        messages.error(request, 'Isi email dosen yang valid pada data mata kuliah terlebih dahulu.')
        return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
    with transaction.atomic():
        delivery = PengirimanNilaiDosen.objects.select_for_update().filter(matkul=matkul).order_by('-diserahkan_pada').first()
        if not delivery:
            messages.error(request, 'Asisten Lab belum menyerahkan rekap nilai.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        if delivery.status == PengirimanNilaiDosen.STATUS_TERKIRIM:
            messages.warning(request, 'Rekap ini sudah dikirim ke dosen.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        if request.POST.get('snapshot_digest') != _snapshot_digest(delivery.snapshot_rows):
            messages.error(request, 'Rekap berubah sejak dibuka. Periksa lagi sebelum mengirim.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        try:
            current_rows = _snapshot_for(matkul, delivery.periode)
        except ValueError:
            current_rows = None
        if current_rows != delivery.snapshot_rows:
            messages.error(request, 'Nilai saat ini berbeda dari rekap yang diserahkan. Minta Asisten Lab menyerahkan ulang.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        from .views import build_simple_xlsx
        attachment = build_simple_xlsx(delivery.snapshot_rows, sheet_name='Rekap Nilai')
        subject = f'Rekap nilai praktikum {matkul.nama} - {matkul.kelas} - {delivery.periode.nama}'
        try:
            sent = send_branded_email(
                subject=subject, recipients=[matkul.email_dosen],
                text_body=f'Yth. {matkul.dosen},\n\nTerlampir rekap nilai praktikum {matkul.nama} kelas {matkul.kelas} periode {delivery.periode.nama} yang telah diperiksa laboran.\n\nSalam,\nLabHub',
                title='Rekap nilai praktikum',
                intro=f'Rekap nilai {matkul.nama} kelas {matkul.kelas} telah diperiksa laboran. Berkas nilai terlampir.',
                greeting=f'Yth. {matkul.dosen},',
                details=[('Mata kuliah', matkul.nama), ('Kelas', matkul.kelas), ('Periode', delivery.periode.nama)],
                attachments=[(f'rekap-nilai-{matkul.pk}-{delivery.periode.pk}.xlsx', attachment, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')],
            )
        except Exception:
            messages.error(request, 'Email gagal dikirim. Silakan coba lagi.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        if sent != 1:
            messages.error(request, 'Email gagal dikirim. Silakan coba lagi.')
            return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
        delivery.status = PengirimanNilaiDosen.STATUS_TERKIRIM
        delivery.diperiksa_oleh = pengguna
        delivery.email_tujuan = matkul.email_dosen
        delivery.dikirim_pada = timezone.now()
        delivery.save(update_fields=['status', 'diperiksa_oleh', 'email_tujuan', 'dikirim_pada'])
    messages.success(request, f'Rekap nilai berhasil dikirim ke {matkul.email_dosen}.')
    return redirect('asleb:review_nilai_dosen', matkul_pk=matkul.pk)
