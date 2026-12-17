from datetime import date, timedelta
from urllib.parse import urljoin

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.urls import reverse

from apps.asleb.models import (
    Asleb,
    HonorAsleb,
    PesertaPraktikum,
    TugasLaporanPraktikum,
)
from apps.core.emails import send_branded_email
from apps.kalender.realtime import send_user_notification
from apps.pengguna.models import PengalamanPengguna, Pengguna

from .models import (
    AslabAssignment, AslabSlot, KoreksiPengalamanAsleb, MataKuliahAsleb, PendaftaranAsleb,
    PengaturanPendaftaranAsleb, PeriodeAsleb, RiwayatAsleb,
)


def _delete_with_protected_dependents(queryset, active_paths=None):
    object_ids = tuple(queryset.values_list('pk', flat=True))
    if not object_ids:
        return 0

    active_paths = active_paths or set()
    path = (queryset.model, object_ids)
    if path in active_paths:
        raise ProtectedError(
            'Relasi data membentuk siklus dan tidak dapat dihapus otomatis.',
            set(queryset),
        )

    active_paths.add(path)
    deleted_total = 0
    try:
        try:
            deleted_count, _ = queryset.filter(pk__in=object_ids).delete()
            return deleted_count
        except ProtectedError as error:
            protected_by_model = {}
            for protected_object in error.protected_objects:
                protected_by_model.setdefault(type(protected_object), set()).add(
                    protected_object.pk
                )

            for model, protected_ids in protected_by_model.items():
                deleted_total += _delete_with_protected_dependents(
                    model._default_manager.filter(pk__in=protected_ids),
                    active_paths,
                )

            deleted_count, _ = queryset.filter(pk__in=object_ids).delete()
            return deleted_total + deleted_count
    finally:
        active_paths.remove(path)


@transaction.atomic
def delete_matkul_with_related_data(matkul):
    """Delete a course and records that depend exclusively on that course."""
    locked_matkul = MataKuliahAsleb.objects.select_for_update().get(pk=matkul.pk)
    return _delete_with_protected_dependents(
        MataKuliahAsleb.objects.filter(pk=locked_matkul.pk)
    )


def get_current_period(value=None):
    return PeriodeAsleb.get_for_date(value or timezone.localdate())


def sync_asleb_person_from_registration(registration, *, period, status='aktif', joined_on=None):
    """Keep regular and replacement activation mapped to Asleb identically."""
    return Asleb.objects.update_or_create(
        nim=registration.nim,
        defaults={
            'nama': registration.nama,
            'no_hp': registration.no_hp,
            'email': registration.email,
            'program_studi': registration.program_studi,
            'semester': registration.semester,
            'matkul': str(registration.matkul),
            'status': status,
            'periode_aktif': period,
            'tanggal_bergabung': joined_on or timezone.localdate(),
            'catatan': (
                f'Digenerate dari pendaftaran aslab tanggal '
                f'{registration.tanggal_daftar:%d-%m-%Y}.'
            ),
        },
    )[0]


def sync_regular_aslab_assignment(registration, asleb, period):
    existing = AslabAssignment.objects.filter(
        asleb=asleb,
        slot__periode=period,
        slot__matkul=registration.matkul,
        status=AslabAssignment.STATUS_ACTIVE,
    ).first()
    if existing:
        return existing

    occupied_numbers = set(AslabAssignment.objects.filter(
        slot__periode=period,
        slot__matkul=registration.matkul,
        status=AslabAssignment.STATUS_ACTIVE,
    ).values_list('slot__nomor', flat=True))
    closed_numbers = set(AslabSlot.objects.filter(
        periode=period,
        matkul=registration.matkul,
        status=AslabSlot.STATUS_CLOSED,
    ).values_list('nomor', flat=True))
    unavailable_numbers = occupied_numbers | closed_numbers
    free_number = next(
        (
            number
            for number in range(1, registration.matkul.maksimal_aslab + 1)
            if number not in unavailable_numbers
        ),
        None,
    )
    if free_number is None:
        raise ValidationError(
            f'Kapasitas {registration.matkul.maksimal_aslab} Aslab untuk '
            f'{registration.matkul} sudah penuh.'
        )

    slot, _created = AslabSlot.objects.get_or_create(
        periode=period,
        matkul=registration.matkul,
        nomor=free_number,
        defaults={'status': AslabSlot.STATUS_ACTIVE},
    )
    if slot.status != AslabSlot.STATUS_ACTIVE:
        slot.status = AslabSlot.STATUS_ACTIVE
        slot.save(update_fields=['status', 'diperbarui_pada'])
    return AslabAssignment.objects.create(
        slot=slot,
        asleb=asleb,
        source_pendaftaran=registration,
        mulai_pada=period.mulai,
        status=AslabAssignment.STATUS_ACTIVE,
    )


def is_registration_open(value=None):
    period = get_current_period(value)
    check_date = value or timezone.localdate()
    setting = PengaturanPendaftaranAsleb.get_solo()
    return setting.dibuka and period.pendaftaran_mulai <= check_date <= period.pendaftaran_selesai


def open_current_registration(days=30):
    today = timezone.localdate()
    period = get_current_period(today)
    if period.selesai < today or period.diakhiri_pada:
        semester_end = date(today.year, 6, 30) if today.month <= 6 else date(today.year, 12, 31)
        period.mulai = today
        period.selesai = semester_end
        period.diakhiri_pada = None
        period.diakhiri_oleh = None
    period.pendaftaran_mulai = today
    period.pendaftaran_selesai = min(period.selesai, today + timedelta(days=days - 1))
    period.save(update_fields=[
        'mulai', 'selesai', 'pendaftaran_mulai', 'pendaftaran_selesai',
        'diakhiri_pada', 'diakhiri_oleh', 'diperbarui_pada',
    ])
    return period


def close_current_registration():
    today = timezone.localdate()
    period = get_current_period(today)
    period.pendaftaran_selesai = today - timedelta(days=1)
    if period.pendaftaran_mulai > period.pendaftaran_selesai:
        period.pendaftaran_mulai = period.pendaftaran_selesai
    period.save(update_fields=['pendaftaran_mulai', 'pendaftaran_selesai', 'diperbarui_pada'])
    return period


def _build_public_url(route_name, **kwargs):
    base_url = settings.PUBLIC_ACCESS_BASE_URL.rstrip('/') + '/'
    return urljoin(base_url, reverse(route_name, kwargs=kwargs).lstrip('/'))


def _append_matkul_to_description(existing_description, matkul):
    if not matkul:
        return existing_description or 'Menyelesaikan penugasan sebagai Asisten Laboratorium.'

    current = (existing_description or '').strip()
    if not current:
        return f'Menyelesaikan penugasan sebagai Asisten Laboratorium untuk mata kuliah {matkul}.'

    if str(matkul) in current:
        return current

    if 'Mata kuliah:' in current:
        return f'{current}, {matkul}'
    return f'{current} Mata kuliah: {matkul}.'


def record_asleb_experience(pengguna, asleb, period=None, assignment=None):
    if not pengguna:
        return None

    period = period or asleb.periode_aktif
    end_date = getattr(period, 'selesai', None) or timezone.localdate()
    start_date = (
        getattr(assignment, 'mulai_pada', None)
        or getattr(period, 'mulai', None)
        or asleb.tanggal_bergabung
        or end_date
    )
    source_key = (
        f'aslab-assignment-experience:{assignment.pk}'
        if assignment else f'aslab-experience:{pengguna.pk}:{end_date:%Y-%m}'
    )
    assignment_matkul = (
        assignment.slot.matkul
        if assignment and getattr(assignment, 'slot_id', None)
        else None
    )
    experience_matkul = assignment_matkul or asleb.matkul or 'laboratorium'
    description = _append_matkul_to_description('', experience_matkul)
    if assignment and assignment.menggantikan_id:
        description = f'{description} Menyelesaikan masa tugas sebagai aslab pengganti.'
    defaults = {
        'pengguna': pengguna,
        'jabatan': 'Asisten Laboratorium',
        'organisasi': 'Universitas Trisakti - LabHub',
        'tanggal_mulai': start_date,
        'tanggal_selesai': end_date,
        'masih_berjalan': False,
        'deskripsi': description,
        'otomatis': True,
    }
    experience, created = PengalamanPengguna.objects.update_or_create(
        source_key=source_key,
        defaults=defaults,
    )
    if not created:
        changed_fields = []
        merged_description = _append_matkul_to_description(experience.deskripsi, experience_matkul)
        if experience.deskripsi != merged_description:
            experience.deskripsi = merged_description
            changed_fields.append('deskripsi')
        if experience.tanggal_mulai > start_date:
            experience.tanggal_mulai = start_date
            changed_fields.append('tanggal_mulai')
        if experience.tanggal_selesai != end_date:
            experience.tanggal_selesai = end_date
            changed_fields.append('tanggal_selesai')
        if experience.masih_berjalan:
            experience.masih_berjalan = False
            changed_fields.append('masih_berjalan')
        if changed_fields:
            experience.save(update_fields=changed_fields + ['diperbarui_pada'])
    return experience


def deactivate_asleb_membership(asleb, *, forced=False, reason='', acted_by=None, today=None):
    today = today or timezone.localdate()
    normalized_reason = (reason or '').strip()
    active_rows = list(Asleb.objects.filter(nim=asleb.nim, status='aktif').select_related('periode_aktif'))
    if not active_rows and asleb.status != 'aktif':
        active_rows = [asleb]

    Asleb.objects.filter(pk__in=[item.pk for item in active_rows]).update(status='nonaktif')

    if normalized_reason:
        timestamp_label = timezone.localtime().strftime('%d %b %Y %H:%M')
        actor_label = acted_by.nama_pengguna if acted_by else 'Sistem LabHub'
        note_line = f'Dinonaktifkan pada {timestamp_label} oleh {actor_label}. Alasan: {normalized_reason}'
        for row in active_rows:
            updated_note = '\n'.join(filter(None, [row.catatan.strip(), note_line]))
            if updated_note != row.catatan:
                row.catatan = updated_note
                row.save(update_fields=['catatan', 'diperbarui_pada'])

    akun = Pengguna.objects.filter(nim_nik=asleb.nim).first()
    if akun and akun.role == 'asisten_lab':
        has_other_active = Asleb.objects.filter(
            nim=asleb.nim,
            status='aktif',
        ).exclude(pk__in=[item.pk for item in active_rows]).exists()
        if not has_other_active:
            akun.role = 'mahasiswa'
            akun.save(update_fields=['role', 'diperbarui_pada'])

    experience = None
    if akun and not forced:
        for row in active_rows:
            experience = record_asleb_experience(akun, row, row.periode_aktif) or experience

    return {
        'akun': akun,
        'active_rows': active_rows,
        'experience': experience,
    }


def notify_manual_asleb_removal(asleb, pengguna, *, reason, acted_by=None):
    if not pengguna:
        return 0

    actor_name = acted_by.nama_pengguna if acted_by else 'Laboran'
    related_url = reverse('dashboard:home')
    payload = {
        'event': 'asleb.membership.removed',
        'source_key': f'asleb-removed:{asleb.pk}:{pengguna.pk}',
        'title': 'Status Asisten Lab dinonaktifkan',
        'message': f'Akses Asisten Lab Anda dihentikan. Alasan: {reason}',
        'notification_type': 'warning',
        'related_object_id': asleb.pk,
        'related_url': related_url,
        'refresh_paths': ['/', '/kalender/notifikasi/'],
        'icon': 'user-round-x',
        'icon_class': 'bg-rose-50 text-rose-700',
    }
    send_user_notification(pengguna.pk, payload)

    if not pengguna.email:
        return 0

    action_url = _build_public_url('dashboard:home')
    text_body = (
        f'Halo {pengguna.nama_pengguna},\n\n'
        f'Status Asisten Lab Anda telah dinonaktifkan oleh {actor_name}.\n'
        f'Alasan: {reason}\n\n'
        f'Buka portal: {action_url}'
    )
    return send_branded_email(
        subject='Status Asisten Lab Dinonaktifkan',
        recipients=[pengguna.email],
        text_body=text_body,
        title='Status Asisten Lab dinonaktifkan',
        greeting=f'Halo {pengguna.nama_pengguna},',
        intro=f'Akses Asisten Lab Anda telah dihentikan oleh {actor_name}.',
        details=[
            {'label': 'Nama', 'value': asleb.nama},
            {'label': 'NIM', 'value': asleb.nim},
            {'label': 'Alasan', 'value': reason},
        ],
        action_url=action_url,
        action_label='Buka LabHub',
        note='Penonaktifan manual ini tidak ditambahkan ke bagian pengalaman otomatis.',
        fail_silently=True,
    )


@transaction.atomic
def sync_expired_asleb_periods(value=None, *, skip_certificate_period_id=None):
    today = value or timezone.localdate()
    expired = Asleb.objects.filter(
        status='aktif',
        periode_aktif__isnull=False,
        periode_aktif__selesai__lt=today,
    )
    expired_rows = list(
        expired.select_for_update().select_related('periode_aktif').order_by('pk')
    )
    completing_assignments = list(
        AslabAssignment.objects.select_for_update().select_related(
            'asleb', 'slot__periode', 'menggantikan',
        ).filter(
            status=AslabAssignment.STATUS_ACTIVE,
            slot__periode__selesai__lt=today,
        ).order_by('pk')
    )
    assignment_asleb_ids = {assignment.asleb_id for assignment in completing_assignments}
    completing_assignment_ids = [assignment.pk for assignment in completing_assignments]
    affected_asleb_ids = {item.pk for item in expired_rows} | assignment_asleb_ids
    affected_nims = {item.nim for item in expired_rows}
    affected_nims.update(assignment.asleb.nim for assignment in completing_assignments)
    expired_nims = list(affected_nims)
    affected_matkul = [item.matkul for item in expired_rows if item.matkul]
    affected_matkul_ids = list(PendaftaranAsleb.objects.filter(
        nim__in=expired_nims,
        periode__in=[item.periode_aktif for item in expired_rows if item.periode_aktif_id],
        matkul__isnull=False,
    ).values_list('matkul_id', flat=True).distinct())
    affected_matkul_ids.extend(RiwayatAsleb.objects.filter(
        nim__in=expired_nims,
        periode__in=[item.periode_aktif for item in expired_rows if item.periode_aktif_id],
        matkul__isnull=False,
    ).values_list('matkul_id', flat=True).distinct())
    if affected_matkul:
        affected_labels = set(affected_matkul)
        affected_matkul_ids.extend([
            matkul.pk
            for matkul in MataKuliahAsleb.objects.all()
            if str(matkul) in affected_labels
        ])
    affected_matkul_ids.extend(
        assignment.slot.matkul_id
        for assignment in completing_assignments
        if assignment.slot.matkul_id
    )
    affected_matkul_ids = set(affected_matkul_ids)

    # A delayed cleanup of an old period must never clear participants/tasks
    # that already belong to a newer active assignment of the same subject.
    protected_matkul_ids = set(AslabAssignment.objects.filter(
        status=AslabAssignment.STATUS_ACTIVE,
        slot__periode__selesai__gte=today,
    ).exclude(pk__in=completing_assignment_ids).values_list('slot__matkul_id', flat=True))
    cleanup_matkul_ids = list(affected_matkul_ids - protected_matkul_ids)

    period_course_ids = set(PendaftaranAsleb.objects.filter(
        nim__in=expired_nims,
        periode_id__in={item.periode_aktif_id for item in expired_rows if item.periode_aktif_id}
        | {item.slot.periode_id for item in completing_assignments},
        matkul__isnull=False,
    ).values_list('periode_id', 'matkul_id'))
    period_course_ids.update(RiwayatAsleb.objects.filter(
        nim__in=expired_nims,
        periode_id__in={item.periode_aktif_id for item in expired_rows if item.periode_aktif_id}
        | {item.slot.periode_id for item in completing_assignments},
        matkul__isnull=False,
    ).values_list('periode_id', 'matkul_id'))
    period_course_ids.update(
        (item.slot.periode_id, item.slot.matkul_id)
        for item in completing_assignments if item.slot.matkul_id
    )
    for asleb in expired_rows:
        if asleb.periode_aktif_id and asleb.matkul:
            period_course_ids.update(
                (asleb.periode_aktif_id, matkul.pk)
                for matkul in MataKuliahAsleb.objects.all()
                if str(matkul) == asleb.matkul
            )
    if period_course_ids:
        from apps.asleb.grade_archive import archive_grade_recaps
        archive_grade_recaps(period_course_ids)

    for asleb in expired_rows:
        has_remaining_assignment = AslabAssignment.objects.filter(
            asleb_id=asleb.pk,
            status=AslabAssignment.STATUS_ACTIVE,
        ).exclude(pk__in=completing_assignment_ids).exists()
        if not has_remaining_assignment:
            asleb.status = 'nonaktif'
            asleb.save(update_fields=['status', 'diperbarui_pada'])

    expired_honor_qs = HonorAsleb.objects.filter(asleb__nim__in=expired_nims).exclude(status='dibayar')
    for honor in expired_honor_qs:
        changed_fields = []
        if not honor.diarsipkan_pada:
            honor.diarsipkan_pada = timezone.now()
            changed_fields.append('diarsipkan_pada')
        note = 'Diarsipkan saat periode Asisten Lab berakhir; pembayaran tetap menunggu konfirmasi dan bukti transfer.'
        existing_note = (honor.keterangan or '').strip()
        if note not in existing_note:
            honor.keterangan = f'{existing_note} {note}'.strip()
            changed_fields.append('keterangan')
        if changed_fields:
            honor.save(update_fields=changed_fields + ['diperbarui_pada'])

    if affected_matkul or cleanup_matkul_ids:
        from apps.jadwal.models import PermintaanPerubahanJadwal
        PesertaPraktikum.objects.filter(
            matkul_id__in=cleanup_matkul_ids,
        ).update(aktif=False)
        TugasLaporanPraktikum.objects.filter(
            matkul_id__in=cleanup_matkul_ids, aktif=True,
        ).update(aktif=False)
        PermintaanPerubahanJadwal.objects.filter(
            diajukan_oleh__nim_nik__in=expired_nims,
            status='diajukan',
        ).update(
            status='ditolak',
            catatan_laboran='Ditutup otomatis karena periode penugasan aslab telah berakhir.',
            diproses_pada=timezone.now(),
        )

    users_by_nim = {
        item.nim_nik: item
        for item in Pengguna.objects.filter(nim_nik__in=affected_nims)
    }
    for assignment in completing_assignments:
        assignment.status = AslabAssignment.STATUS_COMPLETED
        assignment.berakhir_pada = assignment.slot.periode.selesai
        assignment.save(update_fields=['status', 'berakhir_pada', 'diperbarui_pada'])
        if not AslabAssignment.objects.filter(
            asleb_id=assignment.asleb_id,
            status=AslabAssignment.STATUS_ACTIVE,
        ).exists():
            Asleb.objects.filter(pk=assignment.asleb_id).update(status='nonaktif')
        pengguna = users_by_nim.get(assignment.asleb.nim)
        if pengguna:
            record_asleb_experience(
                pengguna, assignment.asleb, assignment.slot.periode,
                assignment=assignment,
            )

    for asleb in expired_rows:
        pengguna = users_by_nim.get(asleb.nim)
        period = asleb.periode_aktif
        if not pengguna or not period or asleb.pk in assignment_asleb_ids:
            continue
        record_asleb_experience(pengguna, asleb, period)

    demoted = 0
    for pengguna in Pengguna.objects.filter(role='asisten_lab', nim_nik__in=expired_nims):
        has_active_period = AslabAssignment.objects.filter(
            asleb__nim=pengguna.nim_nik,
            status=AslabAssignment.STATUS_ACTIVE,
        ).exists() or Asleb.objects.filter(
            nim=pengguna.nim_nik, status='aktif',
            periode_aktif__mulai__lte=today, periode_aktif__selesai__gte=today,
        ).exists()
        if not has_active_period:
            pengguna.role = 'mahasiswa'
            pengguna.save(update_fields=['role', 'diperbarui_pada'])
            demoted += 1
    if affected_asleb_ids:
        from .sertifikat import issue_sertificates_for_period
        completed_periods = {
            item.periode_aktif for item in expired_rows if item.periode_aktif_id
        } | {
            item.slot.periode for item in completing_assignments
        }
        for period in completed_periods:
            if period.pk == skip_certificate_period_id:
                continue
            try:
                issue_sertificates_for_period(period, affected_nims)
            except (OSError, ValueError):
                import logging
                logging.getLogger(__name__).exception('Penerbitan sertifikat otomatis gagal untuk periode %s', period.pk)
    from apps.jadwal.models import JadwalPraktikum
    JadwalPraktikum.objects.filter(periode__selesai__lt=today).delete()
    return len(affected_asleb_ids), demoted


@transaction.atomic
def end_asleb_period(period, ended_by, value=None):
    today = value or timezone.localdate()
    period = PeriodeAsleb.objects.select_for_update().get(pk=period.pk)
    if period.diakhiri_pada:
        return 0, 0
    period.selesai = today - timedelta(days=1)
    if period.pendaftaran_selesai >= today:
        period.pendaftaran_selesai = today - timedelta(days=1)
    if period.pendaftaran_mulai > period.pendaftaran_selesai:
        period.pendaftaran_mulai = period.pendaftaran_selesai
    period.diakhiri_pada = timezone.now()
    period.diakhiri_oleh = ended_by
    period.save(update_fields=[
        'selesai', 'pendaftaran_mulai', 'pendaftaran_selesai',
        'diakhiri_pada', 'diakhiri_oleh', 'diperbarui_pada',
    ])
    inactive_count, demoted_count = sync_expired_asleb_periods(
        today, skip_certificate_period_id=period.pk,
    )
    from .models import TemplateSertifikatAsleb
    from .sertifikat import certificate_candidates, issue_sertificates_for_period
    if certificate_candidates(period) and not TemplateSertifikatAsleb.objects.filter(
        disetujui_pada__isnull=False, aktif=True,
    ).exists():
        raise ValueError('Aktifkan template sertifikat yang sudah disetujui sebelum mengakhiri masa tugas.')
    issue_sertificates_for_period(period)
    return inactive_count, demoted_count


def get_recorded_asleb_period_count(nim):
    period_ids = set(PendaftaranAsleb.objects.filter(
        nim=nim,
        status__in=['diterima', 'digenerate'],
        periode__isnull=False,
    ).values_list('periode_id', flat=True))
    period_ids.update(RiwayatAsleb.objects.filter(nim=nim).values_list('periode_id', flat=True))
    if period_ids:
        return len(period_ids)
    return PendaftaranAsleb.objects.filter(
        nim=nim,
        status__in=['diterima', 'digenerate'],
        periode__isnull=True,
    ).count()


def get_effective_asleb_period_count(nim):
    corrected_count = KoreksiPengalamanAsleb.objects.filter(
        nim=nim,
    ).values_list('jumlah_periode', flat=True).first()
    if corrected_count is not None:
        return corrected_count
    return get_recorded_asleb_period_count(nim)


def get_asleb_experience(nim):
    # A manual level is a persistent laboran decision and must remain effective
    # when the previous membership is inactive during the next registration.
    asleb_profile = Asleb.objects.filter(nim=nim).first()
    if asleb_profile and asleb_profile.level_mode == 'manual':
        level = asleb_profile.level_efektif
        return level, 2 if level == 'senior' else 1

    period_count = get_effective_asleb_period_count(nim)
    # Dua periode yang sudah diterima membuat pendaftaran berikutnya berlevel Senior.
    return ('senior', 2) if period_count >= 2 else ('junior', 1)


def get_period_registration_count(nim, period=None):
    period = period or get_current_period()
    return PendaftaranAsleb.objects.filter(nim=nim, periode=period).exclude(status='ditolak').count()
