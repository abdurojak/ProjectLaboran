from .models import PesertaPraktikum


def can_access_asleb_history(pengguna):
    if not pengguna:
        return False
    if pengguna.role == 'asisten_lab':
        return True
    if pengguna.role != 'mahasiswa':
        return False
    from apps.pendaftaran_asleb.models import RiwayatAsleb
    from .models import Asleb

    return (Asleb.objects.filter(nim=pengguna.nim_nik).exists()
            or RiwayatAsleb.objects.filter(nim=pengguna.nim_nik).exists())


def get_attendance_source_for_slot(asleb, jadwal, attendance_date):
    from .models import AbsensiAsleb, AbsensiMasukAsleb

    if AbsensiAsleb.objects.filter(
        asleb=asleb, jadwal=jadwal, tanggal_praktikum=attendance_date,
    ).exists():
        return 'web'
    if AbsensiMasukAsleb.objects.filter(
        asleb=asleb, jadwal=jadwal, tanggal_absensi=attendance_date,
    ).exists():
        return 'mobile'
    return None


def get_attendance_count_for_slot(asleb, jadwal, attendance_date):
    from django.db.models import Q

    from .models import AbsensiAsleb, AbsensiMasukAsleb

    # Rescheduling a class must not reset the daily limit for the same course.
    slot = Q(jadwal=jadwal)
    if jadwal and jadwal.mata_kuliah and jadwal.kelas:
        slot |= Q(
            jadwal__mata_kuliah=jadwal.mata_kuliah,
            jadwal__kelas=jadwal.kelas,
            jadwal__pengampu=jadwal.pengampu,
        )
    return (
        AbsensiAsleb.objects.filter(
            slot, asleb=asleb, tanggal_praktikum=attendance_date,
        ).count()
        + AbsensiMasukAsleb.objects.filter(
            slot, asleb=asleb, tanggal_absensi=attendance_date,
        ).count()
    )


def get_active_asleb_for_pengguna(pengguna):
    """Resolve the currently active Aslab profile for an authenticated user."""
    if not pengguna or getattr(pengguna, 'role', '') != 'asisten_lab':
        return None

    from .models import Asleb

    return (
        Asleb.objects.filter(
            nim=getattr(pengguna, 'nim_nik', ''),
            status='aktif',
        )
        .order_by('-diperbarui_pada', '-pk')
        .first()
    )


def get_active_asleb_matkul_ids(asleb):
    """Return every course currently assigned to an active Aslab profile.

    AslabAssignment is the authoritative source for current periods. The
    legacy fallbacks keep older generated records usable while they are being
    migrated to assignment slots.
    """
    if not asleb or asleb.status != 'aktif':
        return set()

    from apps.pendaftaran_asleb.models import AslabAssignment, MataKuliahAsleb, PendaftaranAsleb

    assignment_ids = set(
        AslabAssignment.objects.filter(
            asleb=asleb,
            status=AslabAssignment.STATUS_ACTIVE,
        ).values_list('slot__matkul_id', flat=True)
    )
    if assignment_ids:
        return assignment_ids

    legacy_match = MataKuliahAsleb.objects.filter(
        aktif=True,
    ).filter(
        nama__isnull=False,
    )
    legacy_id = next(
        (matkul.pk for matkul in legacy_match if str(matkul) == asleb.matkul),
        None,
    )
    if legacy_id:
        return {legacy_id}

    registration_matkul_id = (
        PendaftaranAsleb.objects.filter(
            nim=asleb.nim,
            status='digenerate',
        )
        .order_by('-pk')
        .values_list('matkul_id', flat=True)
        .first()
    )
    return {registration_matkul_id} if registration_matkul_id else set()


def get_active_asleb_period(asleb):
    """Resolve the period that owns new operational records for an Aslab."""
    if not asleb or asleb.status != 'aktif':
        return None

    from apps.pendaftaran_asleb.models import AslabAssignment

    assignment_period = (
        AslabAssignment.objects.filter(
            asleb=asleb,
            status=AslabAssignment.STATUS_ACTIVE,
        )
        .select_related('slot__periode')
        .order_by('-mulai_pada', '-pk')
        .values_list('slot__periode_id', flat=True)
        .first()
    )
    if assignment_period:
        from apps.pendaftaran_asleb.models import PeriodeAsleb

        return PeriodeAsleb.objects.filter(pk=assignment_period).first()
    return asleb.periode_aktif


def get_active_asleb_matkul_ids_for_pengguna(pengguna):
    """Return course IDs from the active assignment owned by ``pengguna``."""
    return get_active_asleb_matkul_ids(get_active_asleb_for_pengguna(pengguna))


def get_active_asleb_matkul_labels(pengguna):
    """Return canonical schedule labels for every currently assigned course."""
    from apps.pendaftaran_asleb.models import MataKuliahAsleb

    matkul_ids = get_active_asleb_matkul_ids_for_pengguna(pengguna)
    if not matkul_ids:
        return []
    return [
        str(matkul)
        for matkul in MataKuliahAsleb.objects.filter(
            pk__in=matkul_ids,
        ).order_by('nama', 'kelas', 'pk')
    ]


def get_active_asleb_matkul(asleb):
    """Return a deterministic primary course for legacy single-course callers."""
    from apps.pendaftaran_asleb.models import MataKuliahAsleb

    matkul_ids = get_active_asleb_matkul_ids(asleb)
    if not matkul_ids:
        return None

    preferred = next(
        (
            matkul
            for matkul in MataKuliahAsleb.objects.filter(pk__in=matkul_ids)
            if str(matkul) == asleb.matkul
        ),
        None,
    )
    if preferred:
        return preferred
    return MataKuliahAsleb.objects.filter(pk__in=matkul_ids).order_by('pk').first()


def matkul_matches_schedule(matkul, jadwal):
    """Match a schedule to its course without depending on lecturer title text."""
    if not matkul or not jadwal:
        return False
    if str(matkul) == jadwal.mata_kuliah:
        return True

    matkul_class = (matkul.kelas or '').strip().casefold()
    schedule_class = (jadwal.kelas or '').strip().casefold()
    if not matkul_class or matkul_class != schedule_class:
        return False

    course_name = (matkul.nama or '').strip().casefold()
    schedule_label = (jadwal.mata_kuliah or '').strip().casefold()
    return schedule_label == course_name or schedule_label.startswith(f'{course_name} - ')


def get_asleb_schedule_queryset(asleb, *, statuses=None):
    """Return every schedule owned by an Aslab's active assignments.

    Schedule rows still keep a denormalized course label.  Building the
    matching query here prevents individual web/mobile features from falling
    back to the legacy single ``Asleb.matkul`` value or exact lecturer text.
    """
    from django.db.models import Q

    from apps.jadwal.models import JadwalPraktikum
    from apps.pendaftaran_asleb.models import MataKuliahAsleb

    course_ids = get_active_asleb_matkul_ids(asleb)
    courses = MataKuliahAsleb.objects.filter(pk__in=course_ids)
    schedule_match = Q(pk__in=[])
    for course in courses:
        schedule_match |= Q(mata_kuliah=str(course))
        course_name = (course.nama or '').strip()
        course_class = (course.kelas or '').strip()
        if course_name and course_class:
            schedule_match |= Q(
                mata_kuliah__istartswith=f'{course_name} - ',
                kelas__iexact=course_class,
            )

    queryset = JadwalPraktikum.objects.filter(schedule_match)
    if statuses is not None:
        queryset = queryset.filter(status__in=statuses)
    return queryset.select_related('ruangan', 'ruangan_tambahan').distinct()


def get_asleb_matkul_for_schedule(asleb, jadwal):
    """Resolve the assigned course represented by a schedule label."""
    if not jadwal:
        return None

    from apps.pendaftaran_asleb.models import MataKuliahAsleb

    return next(
        (
            matkul
            for matkul in MataKuliahAsleb.objects.filter(
                pk__in=get_active_asleb_matkul_ids(asleb),
            )
            if matkul_matches_schedule(matkul, jadwal)
        ),
        None,
    )


def link_peserta_praktikum_to_pengguna(pengguna):
    if not pengguna or not getattr(pengguna, 'nim_nik', None):
        return 0
    nim = pengguna.nim_nik.strip()
    if not nim:
        return 0
    return PesertaPraktikum.objects.filter(
        nim=nim,
        pengguna__isnull=True,
    ).update(pengguna=pengguna)
