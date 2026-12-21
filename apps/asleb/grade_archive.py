from django.db.models import Q
from django.utils import timezone

from apps.pendaftaran_asleb.models import AslabAssignment, AslabSlot, MataKuliahAsleb, PendaftaranAsleb, PeriodeAsleb, RiwayatAsleb

from .models import ArsipRekapNilaiPraktikum, Asleb, HasilPraktikumMahasiswa


def completed_asleb_courses(nim):
    """Match the assistant's actual course and period, including legacy history."""
    completed = PeriodeAsleb.objects.filter(selesai__lt=timezone.localdate())
    pairs = set(AslabAssignment.objects.filter(
        asleb__nim=nim, slot__periode__in=completed,
        status=AslabAssignment.STATUS_COMPLETED,
    ).values_list('slot__periode_id', 'slot__matkul_id'))
    pairs.update(RiwayatAsleb.objects.filter(
        nim=nim, periode__in=completed,
    ).values_list('periode_id', 'matkul_id'))
    pairs.update(PendaftaranAsleb.objects.filter(
        nim=nim, periode__in=completed, status='digenerate', matkul__isnull=False,
    ).values_list('periode_id', 'matkul_id'))
    legacy = Asleb.objects.filter(nim=nim, periode_aktif__in=completed).exclude(matkul='').values_list(
        'periode_aktif_id', 'matkul',
    )
    if legacy:
        # A legacy label is not proof of assignment if multiple courses share it.
        by_label = {}
        for course in MataKuliahAsleb.objects.all():
            label = str(course)
            by_label[label] = None if label in by_label else course.pk
        pairs.update((period, by_label[label]) for period, label in legacy if by_label.get(label))
    return pairs


def asleb_grade_archives(nim):
    allowed = Q(pk__in=[])
    for period_id, matkul_id in completed_asleb_courses(nim):
        allowed |= Q(periode_id=period_id, matkul_id=matkul_id)
    return ArsipRekapNilaiPraktikum.objects.filter(allowed)


def archived_attendance(period, course):
    # Surviving foreign keys take precedence over the saved display label.
    matches = (
        Q(peserta__matkul=course) & (Q(modul=None) | Q(modul__matkul=course))
        | Q(peserta=None, modul__matkul=course)
    )
    if not MataKuliahAsleb.objects.filter(
        nama=course.nama, dosen=course.dosen, kelas=course.kelas,
    ).exclude(pk=course.pk).exists():
        matches |= Q(peserta=None, modul=None, matkul_label=str(course))
    return HasilPraktikumMahasiswa.objects.filter(
        matches, tanggal_praktikum__range=(period.mulai, period.selesai),
    )


def exclude_archived_grades(queryset, matkul_ids):
    archived = ArsipRekapNilaiPraktikum.objects.filter(
        matkul_id__in=matkul_ids,
    ).select_related('periode', 'matkul')
    excluded = Q()
    for item in archived:
        excluded |= Q(
            tanggal_praktikum__range=(item.periode.mulai, item.periode.selesai),
        ) & (
            Q(modul__matkul_id=item.matkul_id)
            | Q(peserta__matkul_id=item.matkul_id)
            | Q(matkul_label=str(item.matkul))
        )
    return queryset.exclude(excluded) if excluded else queryset


def archive_grade_recaps(period_course_ids):
    from .views import build_rekap_nilai_excel_rows, build_rekap_nilai_matkul

    for period_id, matkul_id in sorted(period_course_ids):
        if ArsipRekapNilaiPraktikum.objects.filter(periode_id=period_id, matkul_id=matkul_id).exists():
            continue
        period = PeriodeAsleb.objects.get(pk=period_id)
        matkul = MataKuliahAsleb.objects.get(pk=matkul_id)
        hasil = list(
            HasilPraktikumMahasiswa.objects.select_related('peserta', 'modul')
            .filter(
                Q(modul__matkul_id=matkul_id) | Q(peserta__matkul_id=matkul_id)
                | Q(matkul_label=str(matkul)),
                tanggal_praktikum__range=(period.mulai, period.selesai),
            )
            .filter(Q(nilai__isnull=False) | Q(nilai_realtime__isnull=False) | Q(nilai_laporan__isnull=False))
        )
        if not hasil:
            continue
        rekap = build_rekap_nilai_matkul(matkul, hasil, include_active_participants=False)
        ArsipRekapNilaiPraktikum.objects.get_or_create(
            periode=period,
            matkul=matkul,
            defaults={
                'rows': build_rekap_nilai_excel_rows(matkul, rekap),
                'jumlah_mahasiswa': rekap['total_mahasiswa'],
                'nilai_terisi': rekap['nilai_terisi'],
            },
        )


def backfill_completed_grade_recaps(today=None):
    from django.utils import timezone

    today = today or timezone.localdate()
    completed_ids = list(PeriodeAsleb.objects.filter(selesai__lt=today).values_list('pk', flat=True))
    pairs = set(PendaftaranAsleb.objects.filter(
        periode_id__in=completed_ids, matkul__isnull=False,
    ).values_list('periode_id', 'matkul_id'))
    pairs.update(RiwayatAsleb.objects.filter(
        periode_id__in=completed_ids, matkul__isnull=False,
    ).values_list('periode_id', 'matkul_id'))
    pairs.update(AslabSlot.objects.filter(
        periode_id__in=completed_ids,
    ).values_list('periode_id', 'matkul_id'))
    for asleb in Asleb.objects.filter(periode_aktif_id__in=completed_ids):
        if asleb.matkul:
            pairs.update(
                (asleb.periode_aktif_id, matkul.pk)
                for matkul in MataKuliahAsleb.objects.all()
                if str(matkul) == asleb.matkul
            )
    before = ArsipRekapNilaiPraktikum.objects.count()
    archive_grade_recaps(pairs)
    return ArsipRekapNilaiPraktikum.objects.count() - before
