import logging
import mimetypes
import zipfile
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from html import escape
from pathlib import Path

from django.contrib import messages
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Prefetch, Q, Sum
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse, reverse_lazy
from django.utils.http import content_disposition_header
from django.utils.text import slugify
from django.utils.dateparse import parse_date
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import CreateView, DeleteView, DetailView, FormView, ListView, TemplateView, UpdateView

from apps.core.views import PostOnlyDeleteMixin
from apps.core.permissions import ASISTEN_LAB_ROLE, LABORAN_ROLE, MAHASISWA_ROLE, can_manage_lab_operations
from apps.core.rar import build_rar4
from apps.jadwal.models import JadwalPraktikum
from apps.kalender.realtime import send_attendance_update, send_data_refresh, send_honor_update
from apps.pengguna.models import Pengguna
from apps.pendaftaran_asleb.forms import PengaturanBiayaTransferForm
from apps.pendaftaran_asleb.models import AslabAssignment, PendaftaranAsleb, PengaturanBiayaTransfer, PeriodeAsleb, RiwayatAsleb
from apps.pendaftaran_asleb.replacement_services import (
    end_single_active_assignment_for_replacement,
    payment_eligible_honors,
    reconcile_retrospective_honor,
    with_replacement_hold_state,
)

from .forms import (
    AbsensiAslebForm,
    AslebForm,
    ENABLE_CAMERA_LOCATION_CAPTURE,
    HonorAslebForm,
    KonfirmasiTransferHonorForm,
    HasilPraktikumMahasiswaForm,
    ModulPraktikumForm,
    PengumpulanLaporanPraktikumForm,
    PesertaPraktikumBulkForm,
    PesertaPraktikumForm,
    ReviewLaporanPraktikumForm,
    SuratHonorAslebGenerateForm,
    TugasLaporanPraktikumForm,
    get_asleb_matkul,
    validate_document_upload,
)
from .models import (
    AbsensiAsleb,
    AbsensiMasukAsleb,
    ArsipRekapNilaiPraktikum,
    AktivitasTugasPraktikum,
    Asleb,
    HasilPraktikumMahasiswa,
    HonorAsleb,
    IzinAbsensiManualAsleb,
    LogAktivitasPraktikum,
    ModulPraktikum,
    PengumpulanLaporanPraktikum,
    ProgresTugasPraktikum,
    PengaturanAbsensiAsleb,
    PesertaPraktikum,
    SuratHonorAsleb,
    TugasLaporanPraktikum,
)
from .notifications import send_honor_paid_email
from .grade_archive import archived_attendance, asleb_grade_archives, completed_asleb_courses, exclude_archived_grades
from .services import (
    can_access_asleb_history,
    get_active_asleb_matkul_ids,
    get_asleb_schedule_queryset,
    get_asleb_matkul_for_schedule,
    get_attendance_count_for_slot,
    get_attendance_source_for_slot,
    matkul_matches_schedule,
)
from .surat_honor import generate_surat_honor_pdf, month_year_label


logger = logging.getLogger(__name__)


def get_active_manual_attendance_permission(asleb):
    if not asleb:
        return None
    return (
        IzinAbsensiManualAsleb.objects
        .filter(
            asleb=asleb,
            jadwal__isnull=False,
            digunakan_pada__isnull=True,
            dibatalkan_pada__isnull=True,
            berlaku_sampai__gt=timezone.now(),
        )
        .select_related('jadwal', 'dibuka_oleh')
        .order_by('-dibuat_pada')
        .first()
    )


def nilai_huruf(nilai):
    if nilai is None:
        return '-'
    nilai = Decimal(nilai)
    if nilai >= Decimal('80'):
        return 'A'
    if nilai >= Decimal('70'):
        return 'B'
    return 'C'


class HonorAdminRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not can_manage_lab_operations(pengguna):
            messages.error(request, 'Hanya laboran yang bisa mengelola rekap honorarium.')
            return redirect('asleb:honor_list')
        return super().dispatch(request, *args, **kwargs)


class LabOperationsRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not can_manage_lab_operations(pengguna):
            messages.error(request, 'Menu ini hanya tersedia untuk Laboran.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)


class HonorAccessMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna or (pengguna.role not in {LABORAN_ROLE, 'admin'} and not can_access_asleb_history(pengguna)):
            messages.error(request, 'Anda tidak memiliki akses ke rekap honorarium.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)


class AslebListView(LabOperationsRequiredMixin, ListView):
    model = Asleb
    template_name = 'asleb/asleb_list.html'
    context_object_name = 'asleb_list'

    def get_queryset(self):
        queryset = super().get_queryset().prefetch_related(Prefetch(
            'assignments',
            queryset=AslabAssignment.objects.filter(
                status=AslabAssignment.STATUS_ACTIVE,
            ).select_related('slot__matkul', 'slot__periode').order_by('pk'),
            to_attr='active_assignments',
        ))
        search = self.request.GET.get('q', '').strip()
        status = self.request.GET.get('status', '').strip()

        if search:
            queryset = queryset.filter(
                Q(nama__icontains=search) |
                Q(nim__icontains=search) |
                Q(no_hp__icontains=search) |
                Q(program_studi__icontains=search) |
                Q(matkul__icontains=search)
            )

        if status:
            queryset = queryset.filter(status=status)

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '').strip()
        context['selected_status'] = self.request.GET.get('status', '').strip()
        context['status_choices'] = Asleb.STATUS_CHOICES
        pengguna = getattr(self.request, 'current_pengguna', None)
        context['can_end_asleb'] = can_manage_lab_operations(pengguna)
        completed_periods = PeriodeAsleb.objects.filter(
            Q(diakhiri_pada__isnull=False) | Q(selesai__lt=timezone.localdate()),
        ).prefetch_related(
            Prefetch(
                'riwayat_asleb',
                queryset=RiwayatAsleb.objects.select_related('matkul__laboratorium').order_by('nama', 'nim', 'matkul__nama'),
            ),
            Prefetch('asleb_aktif', queryset=Asleb.objects.filter(status='nonaktif'), to_attr='archived_asleb_rows'),
        )
        archive_groups = []
        for period in completed_periods:
            members = {}
            for record in period.riwayat_asleb.all():
                member = members.setdefault(record.nim, {
                    'nim': record.nim, 'nama': record.nama, 'courses': [],
                })
                member['courses'].append(record.matkul.nama)
            for asleb in period.archived_asleb_rows:
                members.setdefault(asleb.nim, {
                    'nim': asleb.nim, 'nama': asleb.nama,
                    'courses': [asleb.matkul] if asleb.matkul else [],
                })
            if members:
                archive_groups.append({'period': period, 'members': list(members.values())})
        context['archive_groups'] = archive_groups
        return context


@require_POST
@transaction.atomic
def end_asleb_membership(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat mengakhiri masa tugas aslab.')
        return redirect('asleb:asleb_list')

    asleb = get_object_or_404(Asleb, pk=pk)
    alasan_pengeluaran = request.POST.get('alasan_pengeluaran', '').strip()
    if not alasan_pengeluaran:
        messages.error(request, 'Alasan pengeluaran Aslab wajib diisi sebelum akun dinonaktifkan.')
        return redirect('asleb:asleb_list')

    try:
        end_single_active_assignment_for_replacement(
            asleb_id=asleb.pk,
            actor=pengguna,
            reason_type='dismissal',
            reason=alasan_pengeluaran,
            effective_date=timezone.localdate(),
        )
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
        return redirect('asleb:asleb_list')

    asleb.refresh_from_db()
    akun = Pengguna.objects.filter(nim_nik=asleb.nim).first()
    person_access_ended = (
        asleb.status == 'nonaktif'
        and akun is not None
        and akun.role == MAHASISWA_ROLE
        and not AslabAssignment.objects.filter(
            asleb=asleb,
            status=AslabAssignment.STATUS_ACTIVE,
        ).exists()
    )
    if person_access_ended:
        messages.success(
            request,
            f'{asleb.nama} dikeluarkan dari Aslab dan proses penggantian berhasil dibuat. '
            'notifikasi telah dikirim.',
        )
    else:
        messages.success(
            request,
            f'Satu penugasan Aslab {asleb.nama} telah diakhiri dan proses penggantian berhasil dibuat.',
        )
    return redirect('asleb:asleb_list')


class AslebDetailView(LabOperationsRequiredMixin, DetailView):
    model = Asleb
    template_name = 'asleb/asleb_detail.html'
    context_object_name = 'asleb'

    def get_queryset(self):
        return super().get_queryset().prefetch_related(Prefetch(
            'assignments',
            queryset=AslabAssignment.objects.filter(
                status=AslabAssignment.STATUS_ACTIVE,
            ).select_related('slot__matkul', 'slot__periode').order_by('pk'),
            to_attr='active_assignments',
        ))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['has_operational_history'] = asleb_has_operational_history(self.object)
        registrations = list(PendaftaranAsleb.objects.filter(
            nim=self.object.nim,
        ).select_related('periode', 'matkul').order_by('-tanggal_daftar', '-pk'))
        context['registration_documents'] = registrations
        signatures = [registration for registration in registrations
                      if registration.status in {'diterima', 'digenerate'} and registration.tanda_tangan]
        context['registration_signature'] = (
            next((registration for registration in signatures
                  if registration.periode_id == self.object.periode_aktif_id), None)
            if self.object.periode_aktif_id else None
        ) or (signatures[0] if signatures else None)
        return context


@require_POST
@transaction.atomic
def update_asleb_level(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != LABORAN_ROLE:
        messages.error(request, 'Hanya Laboran yang dapat mengatur level Aslab.')
        return redirect('dashboard:home')

    asleb = get_object_or_404(Asleb.objects.select_for_update(), pk=pk)
    level_mode = request.POST.get('level_mode', '').strip().lower()
    level_manual = request.POST.get('level_manual', '').strip().lower()

    valid_modes = {value for value, _label in Asleb.LEVEL_MODE_CHOICES}
    valid_levels = {value for value, _label in Asleb.LEVEL_CHOICES}
    if level_mode not in valid_modes:
        messages.error(request, 'Mode level tidak valid.')
        return redirect('asleb:asleb_detail', pk=asleb.pk)
    if level_mode == 'manual' and level_manual not in valid_levels:
        messages.error(request, 'Pilih level Junior atau Senior untuk mode manual.')
        return redirect('asleb:asleb_detail', pk=asleb.pk)

    asleb.level_mode = level_mode
    asleb.level_manual = level_manual if level_mode == 'manual' else ''
    asleb.level_diatur_oleh = pengguna
    asleb.level_diatur_pada = timezone.now()
    asleb.save(update_fields=[
        'level_mode', 'level_manual', 'level_diatur_oleh',
        'level_diatur_pada', 'diperbarui_pada',
    ])
    recalculated = 0
    for honor in HonorAsleb.objects.select_for_update().filter(asleb=asleb).exclude(status='dibayar'):
        honor.save()
        recalculated += 1
    messages.success(
        request,
        f'Level {asleb.nama} sekarang {asleb.level_efektif_display} '
        f'({asleb.get_level_mode_display().lower()}). '
        f'{recalculated} rekap honor aktif dihitung ulang.',
    )
    return redirect('asleb:asleb_detail', pk=asleb.pk)


class AslebCreateView(LabOperationsRequiredMixin, CreateView):
    model = Asleb
    form_class = AslebForm
    template_name = 'asleb/asleb_form.html'
    success_url = reverse_lazy('asleb:asleb_list')


class AslebUpdateView(LabOperationsRequiredMixin, UpdateView):
    model = Asleb
    form_class = AslebForm
    template_name = 'asleb/asleb_form.html'
    success_url = reverse_lazy('asleb:asleb_list')


class AslebDeleteView(LabOperationsRequiredMixin, PostOnlyDeleteMixin, DeleteView):
    model = Asleb
    template_name = 'asleb/asleb_confirm_delete.html'
    context_object_name = 'asleb'
    success_url = reverse_lazy('asleb:asleb_list')

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = get_object_or_404(Asleb.objects.select_for_update(), pk=kwargs['pk'])
        if asleb_has_operational_history(self.object):
            messages.error(
                request,
                'Data Aslab memiliki histori operasional dan tidak boleh dihapus. '
                'Gunakan Ganti/Akhiri Masa Tugas untuk penugasan aktif.',
            )
            return redirect('asleb:asleb_detail', pk=self.object.pk)
        return super().post(request, *args, **kwargs)


def asleb_has_operational_history(asleb):
    direct_relations = (
        asleb.assignments,
        asleb.honorarium,
        asleb.absensi,
        asleb.absensi_masuk,
        asleb.pengingat_absensi,
    )
    if any(relation.exists() for relation in direct_relations):
        return True
    return PengumpulanLaporanPraktikum.objects.filter(
        diperiksa_oleh__nim_nik=asleb.nim,
    ).exists()


def filter_honor_queryset(request, queryset, *, report_errors=True):
    search = request.GET.get('q', '').strip()
    bulan = request.GET.get('bulan', '').strip()
    status = request.GET.get('status', '').strip()

    if search:
        queryset = queryset.filter(
            Q(asleb__nama__icontains=search) |
            Q(asleb__nim__icontains=search) |
            Q(asleb__matkul__icontains=search) |
            Q(pic_transfer__icontains=search) |
            Q(assigned_laboran__nama_pengguna__icontains=search)
        )

    if bulan and bulan != 'semua':
        try:
            month = parse_date(f'{bulan}-01')
            if not month:
                raise ValueError
            queryset = queryset.filter(bulan=month)
        except ValueError:
            if report_errors:
                messages.error(request, 'Format bulan tidak valid.')
            queryset = queryset.none()

    if status:
        queryset = queryset.annotate(
            batch_count=Count('batch_items', distinct=True),
            batch_paid_count=Count('batch_items', filter=Q(batch_items__dibayar_pada__isnull=False), distinct=True),
        )
        complete = Q(batch_count__gt=0, batch_count=F('batch_paid_count'))
        if status == 'dibayar':
            queryset = queryset.filter(Q(status='dibayar') | complete)
        elif status == 'diproses':
            queryset = queryset.filter(status=status).exclude(complete)
        else:
            queryset = queryset.filter(status=status)
    return queryset


class HonorAslebListView(HonorAccessMixin, ListView):
    model = HonorAsleb
    template_name = 'asleb/honor_list.html'
    context_object_name = 'honor_list'

    def get_template_names(self):
        pengguna = getattr(self.request, 'current_pengguna', None)
        if pengguna and pengguna.role in {ASISTEN_LAB_ROLE, MAHASISWA_ROLE}:
            return ['asleb/honor_payments_student.html']
        return [self.template_name]

    def _apply_request_filters(self, queryset, *, report_errors=True):
        queryset = filter_honor_queryset(self.request, queryset, report_errors=report_errors)
        pengguna = self.request.current_pengguna
        if pengguna.role in {LABORAN_ROLE, 'admin'} and not self.request.GET.get('bulan', '').strip():
            queryset = queryset.filter(bulan=timezone.localdate().replace(day=1))
        return queryset

    def get_global_filtered_queryset(self):
        return self._apply_request_filters(
            HonorAsleb.objects.select_related('asleb', 'assigned_laboran'),
            report_errors=False,
        )

    def get_queryset(self):
        queryset = with_replacement_hold_state(
            HonorAsleb.objects.select_related('asleb', 'assigned_laboran')
        )
        pengguna = getattr(self.request, 'current_pengguna', None)

        if pengguna and pengguna.role == LABORAN_ROLE:
            queryset = queryset.filter(assigned_laboran=pengguna)
        elif pengguna and pengguna.role in {ASISTEN_LAB_ROLE, MAHASISWA_ROLE}:
            queryset = queryset.filter(asleb__nim=pengguna.nim_nik)
        elif pengguna and pengguna.role != 'admin':
            queryset = queryset.none()
        return self._apply_request_filters(queryset)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        bulan_ini = timezone.localdate().replace(day=1)
        pengguna = self.request.current_pengguna
        if pengguna.role in {ASISTEN_LAB_ROLE, MAHASISWA_ROLE}:
            from .models import ItemBatchHonor
            from .paid_honor import personal_honor_history

            selected_bulan = self.request.GET.get('bulan', '').strip()
            try:
                selected_date = parse_date(f'{selected_bulan}-01') if selected_bulan and selected_bulan != 'semua' else None
            except ValueError:
                selected_date = None
            payments = list(ItemBatchHonor.objects.filter(
                honor__asleb__nim=pengguna.nim_nik,
            ).select_related('honor', 'batch').order_by('-batch__bulan', '-pk'))
            honors = list(context['honor_list'])
            context['honor_list'] = personal_honor_history(honors, payments)
            batch_payments = [payment for payment in payments if payment.dibayar_pada and (
                not selected_date or payment.honor.bulan == selected_date
            )]
            legacy_payments = [honor for honor in honors if honor.status == 'dibayar']
            total = sum((honor.jumlah for honor in legacy_payments), Decimal(0))
            total += sum((payment.nominal for payment in batch_payments), Decimal(0))
            context.update({
                'selected_bulan': selected_date.strftime('%Y-%m') if selected_date else '',
                'selected_bulan_label': month_year_label(selected_date) if selected_date else 'Semua bulan',
                'legacy_payments': legacy_payments,
                'batch_payments': batch_payments,
                'total_diterima': f'Rp {total:,.0f}'.replace(',', '.'),
                'unpaid_count': sum(honor.history_status in {'Belum ditransfer', 'Dibayar sebagian'} for honor in honors),
            })
            return context

        selected_bulan = self.request.GET.get('bulan', bulan_ini.strftime('%Y-%m'))
        global_honor_qs = self.get_global_filtered_queryset()
        total_honor = global_honor_qs.aggregate(total=Sum('jumlah'))['total'] or 0
        total_honor_kotor = sum(honor.total_honor for honor in global_honor_qs)
        transfer_totals = {}
        for honor in global_honor_qs.filter(assigned_laboran__isnull=False):
            transfer = transfer_totals.setdefault(honor.assigned_laboran_id, {'total': 0, 'count': 0})
            transfer['total'] += honor.total_honor
            transfer['count'] += 1
        laboran_transfer_summary = []
        for laboran in Pengguna.objects.filter(role=LABORAN_ROLE, is_verified=True).order_by('nama_pengguna', 'pk'):
            transfer = transfer_totals.get(laboran.pk, {})
            total = transfer.get('total') or 0
            laboran_transfer_summary.append({
                'laboran': laboran,
                'count': transfer.get('count', 0),
                'total': f'Rp {total:,.0f}'.replace(',', '.'),
            })

        context['search_query'] = self.request.GET.get('q', '').strip()
        context['selected_bulan'] = selected_bulan
        try:
            selected_bulan_date = parse_date(f'{selected_bulan}-01') if selected_bulan != 'semua' else None
        except ValueError:
            selected_bulan_date = None
        context['selected_bulan_label'] = (
            month_year_label(selected_bulan_date) if selected_bulan_date else 'Semua bulan'
        )
        context['action_bulan'] = selected_bulan if selected_bulan_date else bulan_ini.strftime('%Y-%m')
        months = set(HonorAsleb.objects.order_by().values_list('bulan', flat=True)) | {bulan_ini}
        context['honor_months'] = [(item.strftime('%Y-%m'), month_year_label(item)) for item in sorted(months, reverse=True)]
        archived = HonorAsleb.objects.filter(diarsipkan_pada__isnull=False, status='diproses', bulan__lt=bulan_ini)
        if pengguna.role == LABORAN_ROLE:
            archived = archived.filter(assigned_laboran=pengguna)
        context['archived_pending_count'] = archived.exclude(batch_items__dibayar_pada__isnull=False).count()
        context['selected_status'] = self.request.GET.get('status', '').strip()
        context['status_choices'] = HonorAsleb.STATUS_CHOICES
        context['total_honor'] = f'Rp {total_honor:,.0f}'.replace(',', '.')
        context['total_honor_kotor'] = f'Rp {total_honor_kotor:,.0f}'.replace(',', '.')
        context['laboran_count'] = Pengguna.objects.filter(role='laboran', is_verified=True).count()
        context['unassigned_honor_count'] = global_honor_qs.filter(assigned_laboran__isnull=True).count()
        context['laboran_transfer_summary'] = laboran_transfer_summary
        context['is_admin'] = False
        context['is_laboran'] = bool(pengguna and pengguna.role == LABORAN_ROLE)
        context['is_asisten_lab'] = bool(pengguna and pengguna.role == ASISTEN_LAB_ROLE)
        if not context['is_asisten_lab']:
            from .honor_carry import carry_balance
            for honor in context['honor_list']:
                items = list(honor.batch_items.select_related('batch__laboran').order_by('batch_id', 'pk'))
                if items:
                    paid = sum((item.nominal for item in items if item.dibayar_pada), Decimal(0))
                    allocated = sum((item.nominal for item in items), Decimal(0))
                    carry = carry_balance(honor)
                    honor.batch_summary = {
                        'items': items, 'paid': paid, 'allocated': allocated,
                        'pending': allocated - paid,
                        'complete': all(item.dibayar_pada for item in items),
                        'carried': sum((s['hours'] for s in carry['sources']), Decimal(0)),
                    }
        context['formula_note'] = 'Total jam = jumlah modul × total pertemuan × 7 jam, tanpa batas jam bulanan. Periode ke-1 dan ke-2 Junior Rp7.000/jam; mulai periode ke-3 Senior Rp8.000/jam.'
        context['biaya_transfer_form'] = PengaturanBiayaTransferForm(instance=PengaturanBiayaTransfer.get_solo())
        return context


@require_POST
def update_transfer_fees(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat mengubah biaya transfer.')
        return redirect('asleb:honor_list')
    form = PengaturanBiayaTransferForm(request.POST, instance=PengaturanBiayaTransfer.get_solo())
    if form.is_valid():
        form.save()
        for honor in payment_eligible_honors(HonorAsleb.objects.exclude(status='dibayar')):
            honor.save()
        messages.success(request, 'Biaya admin transfer berhasil diperbarui.')
    else:
        messages.error(request, 'Biaya admin tidak valid. Gunakan angka nol atau lebih besar.')
    return redirect('asleb:honor_list')


@require_GET
def export_honor_asleb_excel(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat mengekspor rekap honorarium keseluruhan.')
        return redirect('asleb:honor_list')

    honor_qs = filter_honor_queryset(
        request,
        HonorAsleb.objects.select_related('asleb', 'assigned_laboran').order_by(
            'bulan', 'asleb__nama', 'asleb__nim'
        ),
        report_errors=False,
    )
    rows = [[
        'No',
        'Nama',
        'NIM',
        'Jumlah Praktikum',
        'Status Junior/Senior',
        'Total Pertemuan',
        'Total Jam Terealisasi',
        'Total Jam Dibayar',
        'Honor/Jam',
        'Total Honor',
        'PIC Transfer',
    ]]
    for number, honor in enumerate(honor_qs, start=1):
        pic_transfer = honor.pic_transfer
        if not pic_transfer and honor.assigned_laboran_id:
            pic_transfer = honor.assigned_laboran.nama_pengguna
        rows.append([
            number,
            honor.asleb.nama,
            honor.asleb.nim,
            honor.jumlah_praktikum,
            honor.get_level_display(),
            honor.total_pertemuan,
            honor.total_jam_terealisasi,
            honor.total_akhir,
            honor.honor_per_jam,
            honor.total_honor,
            pic_transfer or '-',
        ])

    workbook = build_simple_xlsx(rows, sheet_name='Rekap Honorarium')
    selected_month = request.GET.get('bulan', '').strip()
    suffix = selected_month if selected_month else timezone.localdate().isoformat()
    response = HttpResponse(
        workbook,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="rekap-honorarium-aslab-{suffix}.xlsx"'
    return response


@require_GET
def download_all_paid_honor_proofs(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != LABORAN_ROLE:
        messages.error(request, 'Hanya Laboran yang dapat mengunduh seluruh bukti transfer honor.')
        return redirect('asleb:honor_list')

    selected_month = request.GET.get('bulan', '').strip()
    try:
        year, month = (int(part) for part in selected_month.split('-', 1))
        if month < 1 or month > 12:
            raise ValueError
    except (TypeError, ValueError):
        messages.error(request, 'Pilih bulan bukti transfer yang ingin diunduh.')
        return redirect('asleb:honor_list')

    honors = HonorAsleb.objects.select_related('asleb').filter(
        status='dibayar',
        bulan__year=year,
        bulan__month=month,
    ).exclude(bukti_transfer='').order_by('bulan', 'asleb__nama', 'pk')
    archive_files = []
    used_names = set()
    for honor in honors:
        try:
            with honor.bukti_transfer.open('rb') as proof_file:
                content = proof_file.read()
        except (OSError, ValueError):
            continue
        extension = Path(honor.bukti_transfer.name).suffix.lower() or '.bin'
        base_name = slugify(f'{honor.asleb.nama}-{honor.asleb.nim}') or f'aslab-{honor.asleb_id}'
        archive_name = f'{honor.bulan:%Y-%m}/{base_name}{extension}'
        if archive_name in used_names:
            archive_name = f'{honor.bulan:%Y-%m}/{base_name}-{honor.pk}{extension}'
        used_names.add(archive_name)
        archive_files.append((archive_name, content, honor.diperbarui_pada))

    if not archive_files:
        messages.warning(request, f'Belum ada bukti transfer honor untuk periode {selected_month}.')
        return redirect('asleb:honor_list')

    archive = build_rar4(archive_files)
    response = HttpResponse(archive, content_type='application/vnd.rar')
    response['Content-Disposition'] = content_disposition_header(
        True,
        f'bukti-transfer-honor-aslab-{selected_month}.rar',
    )
    response['Content-Length'] = len(archive)
    return response


class HonorAslebCreateView(HonorAdminRequiredMixin, CreateView):
    model = HonorAsleb
    form_class = HonorAslebForm
    template_name = 'asleb/honor_form.html'
    success_url = reverse_lazy('asleb:honor_list')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['current_pengguna'] = getattr(self.request, 'current_pengguna', None)
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        response = super().form_valid(form)
        reconcile_retrospective_honor(
            honor=self.object,
            actor=getattr(self.request, 'current_pengguna', None),
        )
        transaction.on_commit(lambda: send_honor_update(self.object, event='honor.created'))
        return response


class HonorAslebUpdateView(UpdateView):
    model = HonorAsleb
    form_class = HonorAslebForm
    template_name = 'asleb/honor_form.html'
    success_url = reverse_lazy('asleb:honor_list')

    def get_queryset(self):
        queryset = super().get_queryset()
        pengguna = getattr(self.request, 'current_pengguna', None)
        if pengguna and pengguna.role == LABORAN_ROLE:
            return queryset.filter(
                assigned_laboran=pengguna,
                diarsipkan_pada__isnull=True,
            ).exclude(status='dibayar')
        if pengguna and pengguna.role != LABORAN_ROLE:
            return queryset.none()
        return queryset

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['current_pengguna'] = getattr(self.request, 'current_pengguna', None)
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        response = super().form_valid(form)
        reconcile_retrospective_honor(
            honor=self.object,
            actor=getattr(self.request, 'current_pengguna', None),
        )
        transaction.on_commit(lambda: send_honor_update(self.object, event='honor.updated'))
        return response


class HonorAslebDeleteView(HonorAdminRequiredMixin, PostOnlyDeleteMixin, DeleteView):
    model = HonorAsleb
    template_name = 'asleb/honor_confirm_delete.html'
    context_object_name = 'honor'
    success_url = reverse_lazy('asleb:honor_list')

    def get_queryset(self):
        pengguna = getattr(self.request, 'current_pengguna', None)
        if not pengguna or pengguna.role != LABORAN_ROLE:
            return HonorAsleb.objects.none()
        return HonorAsleb.objects.filter(
            assigned_laboran=pengguna,
            diarsipkan_pada__isnull=True,
        ).exclude(status='dibayar')


class SuratHonorAccessMixin:
    def dispatch(self, request, *args, **kwargs):
        cleanup_expired_surat_honor()
        pengguna = getattr(request, 'current_pengguna', None)
        if not can_manage_lab_operations(pengguna):
            messages.error(request, 'Hanya laboran yang bisa mengakses arsip surat honor.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)


class SuratHonorAslebListView(SuratHonorAccessMixin, ListView):
    model = SuratHonorAsleb
    template_name = 'asleb/surat_honor_list.html'
    context_object_name = 'surat_list'

    def get_queryset(self):
        queryset = SuratHonorAsleb.objects.select_related('dibuat_oleh')
        search = self.request.GET.get('q', '').strip()
        bulan = self.request.GET.get('bulan', '').strip()

        if search:
            queryset = queryset.filter(
                Q(nomor_surat__icontains=search) |
                Q(perihal__icontains=search) |
                Q(dibuat_oleh__nama_pengguna__icontains=search)
            )

        if bulan:
            queryset = queryset.filter(bulan__year=bulan.split('-')[0], bulan__month=bulan.split('-')[1])

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '').strip()
        context['selected_bulan'] = self.request.GET.get('bulan', timezone.localdate().replace(day=1).strftime('%Y-%m'))
        return context


class SuratHonorAslebGenerateView(SuratHonorAccessMixin, FormView):
    form_class = SuratHonorAslebGenerateForm
    template_name = 'asleb/surat_honor_generate.html'
    success_url = reverse_lazy('asleb:surat_honor_list')

    def get_initial(self):
        today = timezone.localdate()
        bulan = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        return {
            'bulan': bulan.strftime('%Y-%m'),
            'tanggal_surat': today,
            'nomor_surat': f'0001/AK.01.02/FTI-Kajur.TIF/{roman_month(today.month)}/{today.year}',
            'perihal': SuratHonorAsleb._meta.get_field('perihal').default,
        }

    @transaction.atomic
    def form_valid(self, form):
        pengguna = getattr(self.request, 'current_pengguna', None)
        bulan = form.cleaned_data['bulan']

        # Surat bulanan harus mencakup setiap Aslab aktif, termasuk yang belum
        # memiliki baris honor karena belum mencatat pertemuan pada bulan ini.
        for active_asleb in Asleb.objects.select_for_update().filter(status='aktif'):
            _sync_honor_attendance(active_asleb, bulan)

        honors = list(payment_eligible_honors(
            HonorAsleb.objects.select_for_update().select_related('asleb').filter(
                bulan__year=bulan.year,
                bulan__month=bulan.month,
                asleb__status='aktif',
            )
        ).order_by('asleb__nama', 'asleb__nim'))
        # Surat pengajuan pembayaran hanya memuat Aslab yang benar-benar
        # memiliki jam terealisasi. Rekap nol jam tetap tersimpan di sistem,
        # tetapi tidak perlu menjadi baris pengajuan honor.
        honors = [honor for honor in honors if honor.total_akhir > 0]

        if not honors:
            form.add_error('bulan', 'Belum ada jam absensi terealisasi untuk bulan ini.')
            return self.form_invalid(form)

        total_honor = sum(honor.jumlah for honor in honors)
        pdf_bytes = generate_surat_honor_pdf(
            honors=honors,
            nomor_surat=form.cleaned_data['nomor_surat'],
            tanggal_surat=form.cleaned_data['tanggal_surat'],
            bulan=bulan,
            perihal=form.cleaned_data['perihal'],
        )
        filename = f"surat-honor-aslab-{slugify(month_year_label(bulan))}-{timezone.now():%Y%m%d%H%M%S}.pdf"
        surat = SuratHonorAsleb(
            bulan=bulan,
            nomor_surat=form.cleaned_data['nomor_surat'],
            tanggal_surat=form.cleaned_data['tanggal_surat'],
            perihal=form.cleaned_data['perihal'],
            dibuat_oleh=pengguna,
            total_honor=total_honor,
            jumlah_asleb=len(honors),
        )
        surat.file_pdf.save(filename, ContentFile(pdf_bytes), save=True)
        surat.honors.set(honors)
        messages.success(self.request, f'Surat honor {surat.bulan_label} berhasil digenerate dan disimpan ke arsip.')
        return super().form_valid(form)


def download_surat_honor(request, pk):
    cleanup_expired_surat_honor()
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang bisa mengunduh surat honor.')
        return redirect('dashboard:home')

    surat = get_object_or_404(SuratHonorAsleb, pk=pk)
    return FileResponse(
        surat.file_pdf.open('rb'),
        as_attachment=True,
        filename=f'surat-honor-aslab-{slugify(surat.bulan_label)}.pdf',
        content_type='application/pdf',
    )


class AbsensiAslebListView(ListView):
    model = AbsensiAsleb
    template_name = 'asleb/absensi_list.html'
    context_object_name = 'absensi_list'
    paginate_by = 25
    page_kwarg = 'web_page'

    def attendance_filters(self):
        params = self.request.GET
        return {
            'asleb': params.get('asleb', '').strip(),
            'matkul': params.get('matkul', '').strip(),
            'date_from': params.get('date_from', '').strip(),
            'date_to': params.get('date_to', '').strip(),
            'source': params.get('source', '').strip(),
        }

    def filter_attendance(self, queryset, *, mobile=False):
        filters = self.attendance_filters()
        date_field = 'tanggal_absensi' if mobile else 'tanggal_praktikum'
        if filters['asleb'].isdigit():
            queryset = queryset.filter(asleb_id=filters['asleb'])
        if filters['matkul']:
            course = Q(jadwal__mata_kuliah__icontains=filters['matkul'])
            if not mobile:
                course |= Q(modul_praktikum__matkul__nama__icontains=filters['matkul'])
            queryset = queryset.filter(course)
        start = parse_date(filters['date_from'])
        end = parse_date(filters['date_to'])
        if start:
            queryset = queryset.filter(**{f'{date_field}__gte': start})
        if end:
            queryset = queryset.filter(**{f'{date_field}__lte': end})
        if filters['source'] == ('web' if mobile else 'mobile'):
            queryset = queryset.none()
        return queryset

    def get_queryset(self):
        queryset = AbsensiAsleb.objects.select_related('asleb', 'modul_praktikum', 'modul_praktikum__matkul')
        pengguna = getattr(self.request, 'current_pengguna', None)
        search = self.request.GET.get('q', '').strip()
        modul = self.request.GET.get('modul', '').strip()

        if pengguna and pengguna.role == ASISTEN_LAB_ROLE:
            queryset = queryset.filter(asleb__nim=pengguna.nim_nik)
        elif pengguna and pengguna.role != LABORAN_ROLE:
            queryset = queryset.none()

        if search:
            queryset = queryset.filter(
                Q(asleb__nama__icontains=search) |
                Q(asleb__nim__icontains=search) |
                Q(materi_praktikum__icontains=search) |
                Q(pekerjaan__icontains=search)
            )

        if modul:
            queryset = queryset.filter(modul=modul)

        return self.filter_attendance(queryset, mobile=False).order_by('-tanggal_praktikum', '-dibuat_pada', '-pk')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pengguna = getattr(self.request, 'current_pengguna', None)
        context['pengaturan_absensi'] = PengaturanAbsensiAsleb.get_solo()
        context['is_asisten_lab'] = bool(pengguna and pengguna.role == ASISTEN_LAB_ROLE)
        context['search_query'] = self.request.GET.get('q', '').strip()
        context['selected_modul'] = self.request.GET.get('modul', '').strip()
        context['modul_choices'] = AbsensiAsleb.MODUL_CHOICES
        context['asleb_profile'] = self.get_asleb_profile(pengguna) if pengguna else None
        context['jadwal_aktif'] = (
            get_active_absensi_schedule(context['asleb_profile'])
            if context['asleb_profile'] and context['pengaturan_absensi'].dibuka
            else None
        )
        context['modul_list'] = self.get_modul_list(pengguna, context['asleb_profile'])
        context['can_manage_modul'] = can_manage_lab_operations(pengguna)
        mobile_page = Paginator(self.get_mobile_absensi_queryset(pengguna), 25).get_page(
            self.request.GET.get('mobile_page')
        )
        context['mobile_absensi_list'] = mobile_page
        context['mobile_page'] = mobile_page
        context['attendance_filters'] = self.attendance_filters()
        context['attendance_asleb_list'] = Asleb.objects.filter(
            Q(absensi__isnull=False) | Q(absensi_masuk__isnull=False)
        ).distinct().order_by('nama', 'pk') if can_manage_lab_operations(pengguna) else Asleb.objects.none()
        query = self.request.GET.copy()
        query.pop('web_page', None)
        query.pop('mobile_page', None)
        context['attendance_query'] = query.urlencode()
        context['manual_attendance_permission'] = get_active_manual_attendance_permission(context['asleb_profile'])
        if can_manage_lab_operations(pengguna):
            context['manual_permission_asleb_list'] = Asleb.objects.filter(status='aktif').order_by('nama')
            context['active_manual_permissions'] = IzinAbsensiManualAsleb.objects.filter(
                jadwal__isnull=False,
                digunakan_pada__isnull=True,
                dibatalkan_pada__isnull=True,
                berlaku_sampai__gt=timezone.now(),
            ).select_related('asleb', 'jadwal', 'dibuka_oleh')
        return context

    def get_mobile_absensi_queryset(self, pengguna):
        queryset = AbsensiMasukAsleb.objects.select_related(
            'asleb',
            'jadwal',
            'jadwal__ruangan',
            'jadwal__ruangan_tambahan',
            'modul_praktikum',
            'modul_praktikum__matkul',
        )
        search = self.request.GET.get('q', '').strip()

        if pengguna and pengguna.role == ASISTEN_LAB_ROLE:
            queryset = queryset.filter(asleb__nim=pengguna.nim_nik)
        elif pengguna and pengguna.role != LABORAN_ROLE:
            queryset = queryset.none()

        if search:
            queryset = queryset.filter(
                Q(asleb__nama__icontains=search) |
                Q(asleb__nim__icontains=search) |
                Q(jadwal__mata_kuliah__icontains=search) |
                Q(jadwal__kelas__icontains=search)
            )

        return self.filter_attendance(queryset, mobile=True).order_by('-tanggal_absensi', '-waktu_masuk', '-pk')

    def get_modul_list(self, pengguna, asleb_profile):
        queryset = ModulPraktikum.objects.select_related('matkul', 'diunggah_oleh')
        if pengguna and pengguna.role == ASISTEN_LAB_ROLE:
            matkul_ids = get_active_asleb_matkul_ids(asleb_profile)
            return queryset.filter(matkul_id__in=matkul_ids) if matkul_ids else queryset.none()
        return queryset

    def get_asleb_profile(self, pengguna):
        if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
            return None

        return (
            Asleb.objects.filter(nim=pengguna.nim_nik, status='aktif')
            .order_by('-diperbarui_pada', '-pk')
            .first()
        )


def _delete_attendance_files_on_commit(attendance, field_names):
    files = []
    for field_name in field_names:
        field_file = getattr(attendance, field_name, None)
        if field_file and field_file.name:
            files.append((field_file.storage, field_file.name))

    def cleanup():
        for storage, name in files:
            if storage.exists(name):
                storage.delete(name)

    transaction.on_commit(cleanup)


def _attendance_delete_response(request, *, success, message, status=200):
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'success': success, 'message': message}, status=status)
    messages.success(request, message) if success else messages.error(request, message)
    return redirect('asleb:absensi_list')


@require_POST
@transaction.atomic
def delete_web_attendance(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != LABORAN_ROLE:
        return _attendance_delete_response(
            request,
            success=False,
            message='Hanya Laboran yang dapat menghapus absensi Aslab.',
            status=403,
        )

    attendance = get_object_or_404(
        AbsensiAsleb.objects.select_for_update().select_related('asleb'),
        pk=pk,
    )
    asleb = attendance.asleb
    bulan = attendance.tanggal_praktikum.replace(day=1)
    label = f'{asleb.nama} · {attendance.tanggal_praktikum:%d-%m-%Y}'
    _delete_attendance_files_on_commit(attendance, ('bukti_foto', 'bukti_video'))
    attendance.delete()
    _sync_honor_attendance(asleb, bulan)
    return _attendance_delete_response(
        request,
        success=True,
        message=f'Absensi web {label} berhasil dihapus dan honor dihitung ulang.',
    )


@require_POST
@transaction.atomic
def delete_mobile_attendance(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != LABORAN_ROLE:
        return _attendance_delete_response(
            request,
            success=False,
            message='Hanya Laboran yang dapat menghapus absensi Aslab.',
            status=403,
        )

    attendance = get_object_or_404(
        AbsensiMasukAsleb.objects.select_for_update().select_related('asleb'),
        pk=pk,
    )
    asleb = attendance.asleb
    bulan = attendance.tanggal_absensi.replace(day=1)
    label = f'{asleb.nama} · {attendance.tanggal_absensi:%d-%m-%Y}'
    _delete_attendance_files_on_commit(attendance, ('foto_absensi', 'video_absensi'))
    attendance.delete()
    _sync_honor_attendance(asleb, bulan)
    return _attendance_delete_response(
        request,
        success=True,
        message=f'Absensi mobile {label} berhasil dihapus dan honor dihitung ulang.',
    )


class RiwayatAbsensiAslebView(TemplateView):
    template_name = 'asleb/riwayat_absensi.html'

    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
            messages.error(request, 'Riwayat absensi pribadi hanya tersedia untuk Asisten Lab.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pengguna = self.request.current_pengguna
        asleb_profile = (
            Asleb.objects.filter(nim=pengguna.nim_nik)
            .order_by('-diperbarui_pada', '-pk')
            .first()
        )
        web_history = AbsensiAsleb.objects.none()
        mobile_history = AbsensiMasukAsleb.objects.none()
        if asleb_profile:
            web_history = (
                AbsensiAsleb.objects
                .filter(asleb=asleb_profile)
                .select_related(
                    'jadwal', 'jadwal__ruangan', 'modul_praktikum', 'modul_praktikum__matkul',
                    'periode', 'izin_manual', 'izin_manual__dibuka_oleh',
                )
                .order_by('-dibuat_pada')
            )
            mobile_history = (
                AbsensiMasukAsleb.objects
                .filter(asleb=asleb_profile)
                .select_related('jadwal', 'jadwal__ruangan', 'jadwal__ruangan_tambahan')
                .order_by('-waktu_masuk')
            )

        context.update({
            'asleb_profile': asleb_profile,
            'web_history': web_history,
            'mobile_history': mobile_history,
            'total_web': web_history.count(),
            'total_mobile': mobile_history.count(),
            'total_absensi': web_history.count() + mobile_history.count(),
        })
        return context


class AbsensiAslebCreateView(CreateView):
    model = AbsensiAsleb
    form_class = AbsensiAslebForm
    template_name = 'asleb/absensi_form.html'
    success_url = reverse_lazy('asleb:absensi_list')

    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        self.asleb = (
            Asleb.objects.filter(nim=getattr(pengguna, 'nim_nik', ''), status='aktif')
            .order_by('-diperbarui_pada', '-pk')
            .first()
        )

        if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
            messages.error(request, 'Absensi hanya bisa diisi oleh role Asisten Lab.')
            return redirect('dashboard:home')

        if pengguna.wajib_ganti_foto or not pengguna.foto:
            messages.error(request, 'Ganti foto profil dengan foto wajah asli sebelum mengisi absensi.')
            return redirect('pengguna:detail', pk=pengguna.pk)

        if not self.asleb:
            messages.error(request, 'Data Aslab untuk akun ini belum ditemukan.')
            return redirect('dashboard:home')

        self.manual_permission = get_active_manual_attendance_permission(self.asleb)
        if not self.manual_permission and not PengaturanAbsensiAsleb.get_solo().dibuka:
            messages.warning(request, 'Absensi aslab sedang ditutup oleh laboran.')
            return redirect('asleb:absensi_list')

        self.attendance_date = (
            self.manual_permission.tanggal_praktikum
            if self.manual_permission
            else timezone.localdate()
        )
        self.available_schedules = (
            [self.manual_permission.jadwal]
            if self.manual_permission
            else get_available_absensi_schedules(self.asleb)
        )
        if not self.available_schedules:
            messages.warning(request, 'Absensi hanya dapat diisi pada hari jadwal praktikum.')
            return redirect('asleb:absensi_list')

        selected_id = request.POST.get('jadwal') if request.method == 'POST' else request.GET.get('jadwal')
        if selected_id:
            self.jadwal = next((item for item in self.available_schedules if str(item.pk) == selected_id), None)
            if self.jadwal is None:
                messages.error(request, 'Jadwal praktikum tidak tersedia untuk aslab ini hari ini.')
                return redirect('asleb:absensi_list')
        else:
            self.jadwal = self.available_schedules[0]

        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['files'] = self.request.FILES or None
        kwargs['asleb'] = self.asleb
        kwargs['jadwal'] = self.jadwal
        kwargs['attendance_date'] = self.attendance_date
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['enable_camera_location_capture'] = ENABLE_CAMERA_LOCATION_CAPTURE
        context['available_schedules'] = self.available_schedules
        context['manual_permission'] = self.manual_permission
        return context

    @transaction.atomic
    def form_valid(self, form):
        Asleb.objects.select_for_update().get(pk=self.asleb.pk)
        if self.manual_permission:
            permission = IzinAbsensiManualAsleb.objects.select_for_update().filter(
                pk=self.manual_permission.pk,
                asleb=self.asleb,
                jadwal=self.jadwal,
                tanggal_praktikum=self.attendance_date,
                digunakan_pada__isnull=True,
                dibatalkan_pada__isnull=True,
                berlaku_sampai__gt=timezone.now(),
            ).first()
            if permission is None or self.attendance_date not in get_missing_attendance_dates(self.asleb, self.jadwal):
                form.add_error(None, 'Izin absensi susulan sudah tidak berlaku atau tanggalnya telah diabsen.')
                return self.form_invalid(form)
            self.manual_permission = permission
        if get_attendance_count_for_slot(self.asleb, self.jadwal, self.attendance_date) >= (
            1 if self.manual_permission else 2
        ):
            form.add_error(None, 'Batas modul untuk jadwal dan tanggal ini sudah tercapai.')
            return self.form_invalid(form)
        form.instance.asleb = self.asleb
        form.instance.izin_manual = self.manual_permission
        try:
            with transaction.atomic():
                response = super().form_valid(form)
        except IntegrityError:
            modul = form.cleaned_data.get('modul_praktikum')
            if modul:
                form.add_error(
                    'modul_praktikum',
                    f'Modul {modul.nomor} sudah pernah diabsen. Data tidak disimpan dua kali.'
                )
            else:
                form.add_error(None, 'Absensi modul ini sudah pernah tersimpan sebelumnya.')
            return self.form_invalid(form)
        sync_honor_from_absensi(self.object)
        if self.manual_permission:
            self.manual_permission.digunakan_pada = timezone.now()
            self.manual_permission.save(update_fields=['digunakan_pada'])
        transaction.on_commit(lambda: send_attendance_update(self.object))
        messages.success(self.request, f'Absensi Modul {self.object.modul} berhasil disimpan.')
        return response

    def form_invalid(self, form):
        error_messages = []
        for field_name, errors in form.errors.items():
            label = 'Form'
            if field_name != '__all__':
                label = form.fields.get(field_name).label if form.fields.get(field_name) else field_name
            for error in errors:
                error_messages.append(f'{label}: {error}')

        if error_messages:
            messages.error(self.request, 'Absensi belum bisa disimpan: ' + ' | '.join(error_messages))

        logger.warning(
            'Absensi form invalid for nim=%s errors=%s post=%s files=%s',
            getattr(self.asleb, 'nim', ''),
            form.errors.get_json_data(),
            {
                key: value
                for key, value in self.request.POST.items()
                if key not in {'csrfmiddlewaretoken'}
            },
            {
                key: {
                    'name': uploaded_file.name,
                    'content_type': getattr(uploaded_file, 'content_type', ''),
                    'size': getattr(uploaded_file, 'size', 0),
                }
                for key, uploaded_file in self.request.FILES.items()
            },
        )
        return super().form_invalid(form)


def get_active_absensi_schedule(asleb, current_time=None):
    schedules = get_available_absensi_schedules(asleb, current_time)
    return schedules[0] if schedules else None


def get_available_absensi_schedules(asleb, current_time=None):
    current_time = current_time or timezone.localtime()
    from apps.pendaftaran_asleb.models import MataKuliahAsleb

    assigned_courses = list(MataKuliahAsleb.objects.filter(
        pk__in=get_active_asleb_matkul_ids(asleb),
    ))
    if not assigned_courses:
        return []
    day_keys = [key for key, _ in JadwalPraktikum.HARI_CHOICES]
    weekday = current_time.weekday()
    if weekday >= len(day_keys):
        return []
    schedules = JadwalPraktikum.objects.filter(
        hari=day_keys[weekday],
        status=JadwalPraktikum.STATUS_DITERIMA,
    ).order_by('waktu_mulai', 'pk')
    return [
        schedule
        for schedule in schedules
        if any(matkul_matches_schedule(matkul, schedule) for matkul in assigned_courses)
    ]


class ModulManageRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not can_manage_lab_operations(pengguna):
            messages.error(request, 'Hanya laboran yang bisa mengelola modul praktikum.')
            return redirect('asleb:absensi_list')
        return super().dispatch(request, *args, **kwargs)


class ModulPraktikumCreateView(ModulManageRequiredMixin, CreateView):
    model = ModulPraktikum
    form_class = ModulPraktikumForm
    template_name = 'asleb/modul_form.html'
    success_url = reverse_lazy('asleb:absensi_list')
    allowed_bulk_extensions = {'.pdf', '.doc', '.docx'}
    max_bulk_file_size = 15 * 1024 * 1024

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['existing_modules'] = (
            ModulPraktikum.objects.select_related('matkul', 'diunggah_oleh')
            .order_by('matkul__nama', 'matkul__kelas', 'nomor')[:18]
        )
        return context

    def post(self, request, *args, **kwargs):
        if request.POST.get('bulk_upload') == '1':
            return self.handle_bulk_upload(request)
        return super().post(request, *args, **kwargs)

    def handle_bulk_upload(self, request):
        from apps.pendaftaran_asleb.models import MataKuliahAsleb

        matkul = get_object_or_404(MataKuliahAsleb, pk=request.POST.get('bulk_matkul'), aktif=True)
        files = request.FILES.getlist('bulk_files')
        titles = request.POST.getlist('bulk_judul')
        uploader = getattr(request, 'current_pengguna', None)

        if not files:
            messages.error(request, 'Pilih minimal satu file modul terlebih dahulu.')
            return redirect('asleb:modul_create')

        errors = []
        for uploaded in files:
            lower_name = uploaded.name.lower()
            extension = lower_name[lower_name.rfind('.'):] if '.' in lower_name else ''
            if extension not in self.allowed_bulk_extensions:
                errors.append(f'{uploaded.name}: File modul hanya boleh PDF atau Word.')
            if uploaded.size > self.max_bulk_file_size:
                errors.append(f'{uploaded.name}: ukuran maksimal 15 MB.')
            if extension in self.allowed_bulk_extensions:
                try:
                    validate_document_upload(uploaded)
                except ValidationError as exc:
                    errors.extend(f'{uploaded.name}: {message}' for message in exc.messages)

        if errors:
            for error in errors:
                messages.error(request, error)
            return redirect('asleb:modul_create')

        last_number = (
            ModulPraktikum.objects
            .filter(matkul=matkul)
            .order_by('-nomor')
            .values_list('nomor', flat=True)
            .first()
            or 0
        )

        with transaction.atomic():
            for index, uploaded in enumerate(files, start=1):
                raw_title = titles[index - 1].strip() if index - 1 < len(titles) else ''
                fallback_title = uploaded.name.rsplit('.', 1)[0].replace('-', ' ').replace('_', ' ').strip()
                ModulPraktikum.objects.create(
                    matkul=matkul,
                    nomor=last_number + index,
                    judul=raw_title or fallback_title or f'Modul {last_number + index}',
                    file=uploaded,
                    diunggah_oleh=uploader,
                )

        messages.success(request, f'{len(files)} modul praktikum berhasil diupload sekaligus.')
        return redirect(self.success_url)

    def form_valid(self, form):
        form.instance.diunggah_oleh = getattr(self.request, 'current_pengguna', None)
        messages.success(self.request, 'Modul praktikum berhasil ditambahkan.')
        return super().form_valid(form)


class ModulPraktikumUpdateView(ModulManageRequiredMixin, UpdateView):
    model = ModulPraktikum
    form_class = ModulPraktikumForm
    template_name = 'asleb/modul_form.html'
    success_url = reverse_lazy('asleb:absensi_list')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['existing_modules'] = (
            ModulPraktikum.objects.select_related('matkul', 'diunggah_oleh')
            .filter(matkul=self.object.matkul)
            .order_by('nomor')
        )
        return context

    def form_valid(self, form):
        form.instance.diunggah_oleh = getattr(self.request, 'current_pengguna', None)
        messages.success(self.request, 'Modul praktikum berhasil diperbarui.')
        return super().form_valid(form)


class ModulPraktikumDeleteView(ModulManageRequiredMixin, PostOnlyDeleteMixin, DeleteView):
    model = ModulPraktikum
    success_url = reverse_lazy('asleb:absensi_list')

    def form_valid(self, form):
        messages.success(
            self.request,
            'Modul praktikum berhasil dihapus. Riwayat absensi dan nilai lama tetap tersimpan sebagai arsip.'
        )
        return super().form_valid(form)


def get_praktikum_matkul_queryset(pengguna):
    from apps.pendaftaran_asleb.models import MataKuliahAsleb

    queryset = MataKuliahAsleb.objects.filter(aktif=True)
    if not pengguna:
        return queryset.none()
    if pengguna.role == LABORAN_ROLE:
        return queryset
    if pengguna.role != ASISTEN_LAB_ROLE:
        return queryset.none()

    active_asleb_rows = list(
        Asleb.objects.filter(nim=pengguna.nim_nik, status='aktif').order_by('-diperbarui_pada', '-pk')
    )
    if active_asleb_rows:
        active_matkul_ids = set()
        for asleb in active_asleb_rows:
            active_matkul_ids.update(get_active_asleb_matkul_ids(asleb))
        return queryset.filter(pk__in=active_matkul_ids) if active_matkul_ids else queryset.none()

    return queryset.none()


def get_peserta_praktikum_manager(matkul):
    peserta_pertama = (
        matkul.peserta_praktikum
        .filter(dibuat_oleh__isnull=False)
        .select_related('dibuat_oleh')
        .order_by('dibuat_pada', 'pk')
        .first()
    )
    return peserta_pertama.dibuat_oleh if peserta_pertama else None


def can_manage_peserta_praktikum(pengguna, matkul):
    if not pengguna or pengguna.role != ASISTEN_LAB_ROLE or not matkul:
        return False
    if not get_praktikum_matkul_queryset(pengguna).filter(pk=matkul.pk).exists():
        return False

    manager = get_peserta_praktikum_manager(matkul)
    if not manager or manager.pk == pengguna.pk:
        return True

    # Pengelolaan dapat diambil alih jika Aslab pembuat sudah tidak aktif
    # atau tidak lagi ditugaskan pada mata kuliah yang sama.
    return not get_praktikum_matkul_queryset(manager).filter(pk=matkul.pk).exists()


def get_manageable_peserta_matkul_queryset(pengguna):
    queryset = get_praktikum_matkul_queryset(pengguna)
    manageable_ids = [
        matkul.pk for matkul in queryset
        if can_manage_peserta_praktikum(pengguna, matkul)
    ]
    return queryset.filter(pk__in=manageable_ids)


def get_active_asleb_for_matkul(pengguna, matkul):
    if not pengguna or pengguna.role != ASISTEN_LAB_ROLE or not matkul:
        return None
    for asleb in Asleb.objects.filter(
        nim=pengguna.nim_nik,
        status='aktif',
    ).order_by('-diperbarui_pada', '-pk'):
        if matkul.pk in get_active_asleb_matkul_ids(asleb):
            return asleb
    return None


def can_manage_laporan(pengguna, tugas):
    if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
        return False
    active_asleb = get_active_asleb_for_matkul(pengguna, tugas.matkul)
    if not active_asleb:
        return False
    return not tugas.asisten_pemeriksa_id or tugas.asisten_pemeriksa_id == active_asleb.pk


def can_review_laporan(pengguna, tugas):
    if pengguna and pengguna.role == ASISTEN_LAB_ROLE:
        return can_manage_laporan(pengguna, tugas)
    return bool(
        pengguna and pengguna.role == LABORAN_ROLE
        and tugas.matkul.laboratorium_id
        and tugas.matkul.laboratorium.laboran_akun.filter(pk=pengguna.pk).exists()
    )


def get_participant_for_task(pengguna, tugas):
    if not pengguna:
        return None
    return (
        PesertaPraktikum.objects.filter(
            pengguna=pengguna,
            matkul=tugas.matkul,
            aktif=True,
        )
        .select_related('matkul')
        .first()
    )


def can_access_laporan(pengguna, laporan):
    if not pengguna:
        return False
    if laporan.peserta.pengguna_id == pengguna.pk:
        return True
    return can_review_laporan(pengguna, laporan.tugas) or can_manage_laporan(pengguna, laporan.tugas)


def sync_laporan_score_to_praktikum_result(laporan, reviewer):
    if not laporan.tugas.modul_id:
        return None
    is_final = (
        laporan.status == PengumpulanLaporanPraktikum.STATUS_DINILAI
        and laporan.nilai is not None
    )
    if not is_final:
        hasil = HasilPraktikumMahasiswa.objects.filter(
            peserta=laporan.peserta,
            modul=laporan.tugas.modul,
        ).first()
        if hasil and hasil.nilai_laporan is not None:
            hasil.nilai_laporan = None
            hasil.dicatat_oleh = reviewer
            hasil.save(update_fields=['nilai_laporan', 'nilai', 'dicatat_oleh', 'diperbarui_pada'])
        return None
    hasil = HasilPraktikumMahasiswa.objects.filter(
        peserta=laporan.peserta, modul=laporan.tugas.modul,
    ).first()
    if not hasil:
        return None
    hasil.nilai_laporan = laporan.nilai
    hasil.dicatat_oleh = reviewer
    hasil.catatan = laporan.catatan_asisten[:250]
    hasil.save(update_fields=['nilai_laporan', 'nilai', 'dicatat_oleh', 'catatan', 'diperbarui_pada'])
    return hasil


def log_praktikum_activity(pengguna, aksi, deskripsi='', matkul=None, peserta=None):
    LogAktivitasPraktikum.objects.create(
        pengguna=pengguna,
        aksi=aksi,
        deskripsi=deskripsi,
        matkul_label=str(matkul or getattr(peserta, 'matkul', '') or ''),
        peserta_nim=getattr(peserta, 'nim', '') or '',
    )


def notify_pengguna(pengguna, source_key, title, description, url='', badge='Laporan', icon='clipboard-check'):
    if not pengguna:
        return
    from apps.kalender.models import Notifikasi

    Notifikasi.objects.update_or_create(
        pengguna=pengguna,
        source_key=source_key,
        defaults={
            'judul': title,
            'deskripsi': description,
            'tanggal': timezone.localdate(),
            'waktu_label': timezone.localtime().strftime('%H:%M'),
            'url': url,
            'badge': badge,
            'icon': icon,
            'icon_class': 'bg-cyan-100 text-cyan-700',
            'source_updated_at': timezone.now(),
        },
    )


def notify_task_created(tugas, request):
    url = request.build_absolute_uri(reverse_lazy('asleb:laporan_tugas_list'))
    for peserta in tugas.matkul.peserta_praktikum.select_related('pengguna').filter(aktif=True, pengguna__isnull=False):
        notify_pengguna(
            peserta.pengguna,
            f'laporan-task:{tugas.pk}:peserta:{peserta.pk}',
            f'Tugas laporan baru: {tugas.judul}',
            f'{tugas.matkul} memiliki tugas laporan baru. Batas: {timezone.localtime(tugas.batas_pengumpulan):%d %b %Y %H:%M}.',
            url=url,
        )


class PraktikumMahasiswaAccessMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna or pengguna.role not in {LABORAN_ROLE, ASISTEN_LAB_ROLE}:
            messages.error(request, 'Anda tidak memiliki akses ke nilai dan absensi mahasiswa.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)


class PesertaPraktikumManageMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
            messages.error(request, 'Hanya Asisten Lab yang dapat mengelola peserta praktikum.')
            return redirect('asleb:praktikum_mahasiswa_list')
        return super().dispatch(request, *args, **kwargs)

    def get_manageable_matkul_queryset(self):
        return get_manageable_peserta_matkul_queryset(self.request.current_pengguna)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['matkul_queryset'] = self.get_manageable_matkul_queryset()
        return kwargs

    def get_queryset(self):
        queryset = super().get_queryset()
        return queryset.filter(matkul__in=self.get_manageable_matkul_queryset())


class PraktikumMahasiswaListView(PraktikumMahasiswaAccessMixin, TemplateView):
    template_name = 'asleb/praktikum_mahasiswa_list.html'

    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if pengguna and pengguna.role == MAHASISWA_ROLE and can_access_asleb_history(pengguna):
            return redirect('asleb:praktikum_nilai_arsip_list')
        return super().dispatch(request, *args, **kwargs)

    def get_template_names(self):
        if self.request.GET.get('panel') == 'rekap':
            return ['asleb/_praktikum_rekap.html']
        return super().get_template_names()

    def attach_participant_summaries(self, peserta_list):
        if not peserta_list:
            return
        nilai_queryset = exclude_archived_grades(
            HasilPraktikumMahasiswa.objects.filter(peserta__in=peserta_list, nilai__isnull=False),
            {item.matkul_id for item in peserta_list},
        )
        nilai_summary = {
            item['peserta_id']: item
            for item in nilai_queryset.values('peserta_id').annotate(
                rata_rata=Avg('nilai'),
                jumlah_nilai=Count('id'),
            )
        }
        for peserta in peserta_list:
            summary = nilai_summary.get(peserta.pk, {})
            peserta.rata_rata_nilai = summary.get('rata_rata')
            peserta.jumlah_nilai = summary.get('jumlah_nilai', 0)
            peserta.nilai_huruf = nilai_huruf(peserta.rata_rata_nilai) if peserta.rata_rata_nilai is not None else '-'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pengguna = self.request.current_pengguna
        base_matkul_qs = get_praktikum_matkul_queryset(pengguna).order_by('nama', 'kelas')
        class_options = list(
            base_matkul_qs.exclude(kelas='').values_list('kelas', flat=True).distinct().order_by('kelas')
        )
        search_query = self.request.GET.get('q', '').strip()
        selected_kelas = self.request.GET.get('kelas', '').strip()
        if search_query:
            base_matkul_qs = base_matkul_qs.filter(
                Q(nama__icontains=search_query)
                | Q(kode__icontains=search_query)
                | Q(kode_mk__icontains=search_query)
                | Q(kelas__icontains=search_query)
                | Q(dosen__icontains=search_query)
            )
        if selected_kelas:
            base_matkul_qs = base_matkul_qs.filter(kelas=selected_kelas)
        panel_only = self.request.GET.get('panel') == 'rekap'
        selected_id = self.request.GET.get('matkul', '').strip()
        matkul_options = base_matkul_qs.values('pk', 'nama', 'kelas')
        if panel_only:
            if not selected_id.isascii() or not selected_id.isdecimal() or len(selected_id) > 18:
                raise Http404('Mata kuliah tidak ditemukan.')
            base_matkul_qs = base_matkul_qs.filter(pk=selected_id)
        matkul_list = list(
            base_matkul_qs
            .annotate(jumlah_peserta=Count('peserta_praktikum', filter=Q(peserta_praktikum__aktif=True)))
            .select_related('laboratorium')
            .prefetch_related('modul_praktikum')
        )
        assigned_lab_ids = set(pengguna.laboratorium_ditugaskan.values_list('pk', flat=True)) if pengguna.role == LABORAN_ROLE else set()
        for matkul in matkul_list:
            matkul.can_review_nilai = pengguna.role == ASISTEN_LAB_ROLE or matkul.laboratorium_id in assigned_lab_ids
            matkul.modul_tersedia = list(matkul.modul_praktikum.all())
            matkul.peserta_modal_list = []
            matkul.can_manage_peserta = False
            if pengguna.role == ASISTEN_LAB_ROLE and not panel_only:
                matkul.peserta_modal_list = list(matkul.peserta_praktikum.select_related('pengguna'))
                matkul.peserta_manager = get_peserta_praktikum_manager(matkul)
                matkul.can_manage_peserta = can_manage_peserta_praktikum(pengguna, matkul)
                self.attach_participant_summaries(matkul.peserta_modal_list)

        if panel_only and not matkul_list:
            raise Http404('Mata kuliah tidak ditemukan.')
        selected_matkul = next((item for item in matkul_list if str(item.pk) == selected_id), None)
        if not selected_matkul and len(matkul_list) == 1:
            selected_matkul = matkul_list[0]
        peserta_list = selected_matkul.peserta_modal_list if selected_matkul else []
        rekap_matkul = selected_matkul or (matkul_list[0] if matkul_list else None)
        rekap_hasil = list(exclude_archived_grades(
            HasilPraktikumMahasiswa.objects
                .select_related('peserta', 'modul', 'modul__matkul')
                .filter(modul__matkul=rekap_matkul)
                .order_by('peserta_nama', 'peserta__nama', 'modul__nomor'),
            [rekap_matkul.pk],
        )) if rekap_matkul else []
        rekap_data = build_rekap_nilai_matkul(rekap_matkul, rekap_hasil) if rekap_matkul else {
            'modules': [],
            'rows': [],
            'total_mahasiswa': 0,
            'nilai_terisi': 0,
            'nilai_target': 0,
            'kelengkapan': 0,
        }
        total_modul = sum(len(item.modul_tersedia) for item in matkul_list)
        total_mahasiswa = sum(item.jumlah_peserta for item in matkul_list)

        effective_selected_id = str(rekap_matkul.pk) if rekap_matkul else ''
        context.update({
            'matkul_list': matkul_list,
            'matkul_options': matkul_options if panel_only else matkul_list,
            'selected_matkul': selected_matkul,
            'rekap_matkul': rekap_matkul,
            'rekap_modules': rekap_data['modules'],
            'rekap_rows': rekap_data['rows'],
            'rekap_summary': {
                'total_mahasiswa': total_mahasiswa,
                'jumlah_matkul': len(matkul_list),
                'jumlah_modul': total_modul,
                'kelengkapan': rekap_data['kelengkapan'],
            },
            'class_options': class_options,
            'selected_kelas': selected_kelas,
            'search_query': search_query,
            'peserta_list': peserta_list,
            'selected_matkul_id': effective_selected_id,
            'can_manage_peserta': any(item.can_manage_peserta for item in matkul_list),
            'is_asisten_lab': pengguna.role == ASISTEN_LAB_ROLE,
            'show_peserta_modal': self.request.GET.get('show_peserta') == '1',
            'arsip_rekap_nilai': list(
                accessible_grade_archives(pengguna).defer('rows')[:3]
            ) if not panel_only else [],
            'arsip_rekap_count': accessible_grade_archives(pengguna).count() if not panel_only else 0,
        })
        return context


def accessible_grade_archives(pengguna):
    if pengguna and pengguna.role == LABORAN_ROLE:
        queryset = ArsipRekapNilaiPraktikum.objects.filter(matkul__laboratorium__laboran_akun=pengguna)
    elif can_access_asleb_history(pengguna):
        queryset = asleb_grade_archives(pengguna.nim_nik)
    else:
        queryset = ArsipRekapNilaiPraktikum.objects.none()
    return queryset.select_related('matkul', 'periode').distinct()


class GradeArchiveAccessMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna or (pengguna.role != LABORAN_ROLE and not can_access_asleb_history(pengguna)):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class GradeArchiveListView(GradeArchiveAccessMixin, TemplateView):
    template_name = 'asleb/grade_archive_list.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pengguna = self.request.current_pengguna
        queryset = accessible_grade_archives(pengguna).defer('rows')
        periode_options = PeriodeAsleb.objects.filter(pk__in=queryset.order_by().values('periode_id')).order_by('-mulai')
        search_query = self.request.GET.get('q', '').strip()[:100]
        selected_periode = self.request.GET.get('periode', '').strip()
        if search_query:
            queryset = queryset.filter(
                Q(matkul__nama__icontains=search_query)
                | Q(matkul__kelas__icontains=search_query)
            )
        if selected_periode.isdigit() and len(selected_periode) <= 18:
            queryset = queryset.filter(periode_id=int(selected_periode))
        elif selected_periode:
            selected_periode = ''
        paginator = Paginator(queryset, 12)
        context.update({
            'arsip_page': paginator.get_page(self.request.GET.get('page')),
            'arsip_count': paginator.count,
            'search_query': search_query,
            'selected_periode': selected_periode,
            'periode_options': periode_options,
            'can_view_active_grades': pengguna.role in {LABORAN_ROLE, ASISTEN_LAB_ROLE},
        })
        return context


class AttendanceArchiveView(TemplateView):
    template_name = 'asleb/attendance_archive.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        from apps.pendaftaran_asleb.models import MataKuliahAsleb

        context = super().get_context_data(**kwargs)
        pengguna = getattr(self.request, 'current_pengguna', None)
        if not can_access_asleb_history(pengguna):
            raise PermissionDenied
        pairs = completed_asleb_courses(pengguna.nim_nik)
        periods = PeriodeAsleb.objects.filter(pk__in={p for p, _ in pairs}).order_by('-mulai')
        courses = list(MataKuliahAsleb.objects.filter(pk__in={c for _, c in pairs}))
        classes = {
            f'{period.pk}:{course.pk}': (period, course)
            for period in periods for course in courses if (period.pk, course.pk) in pairs
        }
        params = self.request.GET
        selected = params.get('kelas') or next(iter(classes), None)
        if selected is None:
            return context
        if selected not in classes:
            raise Http404
        period, course = classes[selected]
        rows = archived_attendance(period, course)
        modules = list(
            rows.exclude(modul_nomor=None).order_by('modul_nomor').values_list('modul_nomor', flat=True).distinct()
        )
        module = params.get('modul', '')
        if module in {str(number) for number in modules}:
            rows = rows.filter(modul_nomor=int(module))
        else:
            module = ''
        query = params.get('q', '').strip()[:100]
        if query:
            rows = rows.filter(Q(peserta_nama__icontains=query) | Q(peserta_nim__icontains=query))
        totals = dict(rows.order_by().values_list('status_absensi').annotate(total=Count('pk')))
        page = Paginator(rows.order_by('-tanggal_praktikum', 'modul_nomor', 'peserta_nama', 'pk'), 40)
        context.update({
            'classes': classes, 'selected': selected, 'period': period, 'course': course,
            'modules': modules, 'selected_module': module, 'search_query': query,
            'summary': [(label, totals.get(key, 0)) for key, label in HasilPraktikumMahasiswa.STATUS_CHOICES],
            'attendance_page': page.get_page(params.get('page')),
        })
        return context


class GradeArchiveDetailView(GradeArchiveAccessMixin, DetailView):
    template_name = 'asleb/grade_archive_detail.html'
    context_object_name = 'arsip'

    def get_queryset(self):
        return accessible_grade_archives(self.request.current_pengguna)


class LaporanPraktikumListView(TemplateView):
    template_name = 'asleb/laporan_praktikum_list.html'

    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna:
            messages.error(request, 'Silakan login untuk membuka laporan praktikum.')
            return redirect('pengguna:login')
        if pengguna.role not in {MAHASISWA_ROLE, ASISTEN_LAB_ROLE, LABORAN_ROLE}:
            messages.error(request, 'Anda tidak memiliki akses ke laporan praktikum.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pengguna = self.request.current_pengguna
        peserta_qs = PesertaPraktikum.objects.select_related('matkul').filter(pengguna=pengguna, aktif=True)
        participant_matkul_ids = peserta_qs.values_list('matkul_id', flat=True)
        tugas_peserta = (
            TugasLaporanPraktikum.objects
            .select_related('matkul', 'modul', 'asisten_pemeriksa')
            .filter(aktif=True, matkul_id__in=participant_matkul_ids)
            .order_by('batas_pengumpulan')
        )
        latest_submissions = {}
        for laporan in (
            PengumpulanLaporanPraktikum.objects
            .select_related('tugas', 'peserta')
            .filter(peserta__in=peserta_qs)
            .exclude(status=PengumpulanLaporanPraktikum.STATUS_DIBATALKAN)
            .order_by('tugas_id', 'peserta_id', '-versi')
        ):
            latest_submissions.setdefault((laporan.tugas_id, laporan.peserta_id), laporan)
        participant_cards = []
        peserta_by_matkul = {peserta.matkul_id: peserta for peserta in peserta_qs}
        progress_map = {
            (progress.tugas_id, progress.peserta_id): progress.status
            for progress in ProgresTugasPraktikum.objects.filter(peserta__in=peserta_qs)
        }
        for tugas in tugas_peserta:
            peserta = peserta_by_matkul.get(tugas.matkul_id)
            laporan = latest_submissions.get((tugas.pk, peserta.pk)) if peserta else None
            status = progress_map.get((tugas.pk, peserta.pk), ProgresTugasPraktikum.TODO) if peserta else ProgresTugasPraktikum.TODO
            if laporan:
                status = (ProgresTugasPraktikum.GRADED if laporan.nilai is not None
                          else ProgresTugasPraktikum.IN_REVIEW)
            participant_cards.append({
                'tugas': tugas,
                'peserta': peserta,
                'laporan': laporan,
                'status': status,
            })

        participant_groups = []
        participant_group_index = {}
        for item in participant_cards:
            matkul = item['tugas'].matkul
            if matkul.pk not in participant_group_index:
                participant_group_index[matkul.pk] = len(participant_groups)
                participant_groups.append({'matkul': matkul, 'items': []})
            participant_groups[participant_group_index[matkul.pk]]['items'].append(item)

        review_tasks = TugasLaporanPraktikum.objects.none()
        if pengguna.role in {ASISTEN_LAB_ROLE, LABORAN_ROLE}:
            assigned_matkul_ids = (
                get_praktikum_matkul_queryset(pengguna).filter(laboratorium__laboran_akun=pengguna)
                if pengguna.role == LABORAN_ROLE else get_praktikum_matkul_queryset(pengguna)
            ).values_list('pk', flat=True)
            review_tasks = TugasLaporanPraktikum.objects.select_related('matkul', 'modul', 'asisten_pemeriksa').filter(
                aktif=True,
                matkul_id__in=assigned_matkul_ids,
            )
        submissions_for_review = (
            PengumpulanLaporanPraktikum.objects
            .select_related('tugas', 'tugas__matkul', 'peserta', 'diperiksa_oleh')
            .filter(tugas__in=review_tasks)
            .exclude(status=PengumpulanLaporanPraktikum.STATUS_DIBATALKAN)
            .order_by('tugas__matkul__nama', 'tugas__modul__nomor', 'tugas__judul', '-dikumpulkan_pada')
        )
        review_groups = []
        group_index = {}
        for tugas in review_tasks.order_by('matkul__nama', 'matkul__kelas', 'modul__nomor', 'judul'):
            group_index[tugas.pk] = len(review_groups)
            review_groups.append({
                'tugas': tugas,
                'modul_label': f'Modul {tugas.modul.nomor}' if tugas.modul_id else 'Tanpa modul',
                'laporan_list': [],
            })
        for laporan in submissions_for_review:
            tugas = laporan.tugas
            group_key = tugas.pk
            if group_key in group_index:
                review_groups[group_index[group_key]]['laporan_list'].append(laporan)

        classroom_card_map = {}
        for peserta in peserta_qs.filter(matkul__aktif=True):
            matkul = peserta.matkul
            classroom_card_map[matkul.pk] = {
                'matkul': matkul,
                'anchor': f'participant-class-{matkul.pk}',
                'roles': {'Mahasiswa'},
                'task_ids': set(),
                'pending_count': 0,
                'report_count': 0,
            }
        if pengguna.role == ASISTEN_LAB_ROLE:
            for matkul in get_praktikum_matkul_queryset(pengguna):
                card = classroom_card_map.setdefault(matkul.pk, {
                    'matkul': matkul,
                    'anchor': f'course-{matkul.pk}',
                    'roles': set(),
                    'task_ids': set(),
                    'pending_count': 0,
                    'report_count': 0,
                })
                card['roles'].add('Asisten Lab')
        for group in participant_groups:
            matkul = group['matkul']
            card = classroom_card_map.setdefault(matkul.pk, {
                'matkul': matkul,
                'anchor': f'participant-class-{matkul.pk}',
                'roles': set(),
                'task_ids': set(),
                'pending_count': 0,
                'report_count': 0,
            })
            card['roles'].add('Mahasiswa')
            card['task_ids'].update(item['tugas'].pk for item in group['items'])
            card['pending_count'] += sum(1 for item in group['items'] if not item['laporan'])
        for group in review_groups:
            matkul = group['tugas'].matkul
            card = classroom_card_map.setdefault(matkul.pk, {
                'matkul': matkul,
                'anchor': f'review-task-{group["tugas"].pk}',
                'roles': set(),
                'task_ids': set(),
                'pending_count': 0,
                'report_count': 0,
            })
            card['roles'].add('Laboran' if pengguna.role == LABORAN_ROLE else 'Asisten Lab')
            card['task_ids'].add(group['tugas'].pk)
            card['report_count'] += len(group['laporan_list'])

        classroom_cards = []
        for card in classroom_card_map.values():
            card['role_label'] = ' & '.join(sorted(card.pop('roles')))
            card['task_count'] = len(card.pop('task_ids'))
            classroom_cards.append(card)
        classroom_cards.sort(key=lambda card: (card['matkul'].nama, card['matkul'].kelas))
        class_options = sorted({card['matkul'].kelas for card in classroom_cards if card['matkul'].kelas})
        laboratory_options = sorted(
            {card['matkul'].laboratorium for card in classroom_cards if card['matkul'].laboratorium_id},
            key=lambda lab: lab.nama,
        )

        selected_classroom = None
        selected_matkul_pk = self.kwargs.get('matkul_pk')
        if selected_matkul_pk is not None:
            selected_classroom = next(
                (card for card in classroom_cards if card['matkul'].pk == selected_matkul_pk),
                None,
            )
            if selected_classroom is None:
                raise Http404('Kelas laporan tidak ditemukan atau tidak dapat Anda akses.')
            participant_groups = [
                group for group in participant_groups if group['matkul'].pk == selected_matkul_pk
            ]
            review_groups = [
                group for group in review_groups if group['tugas'].matkul_id == selected_matkul_pk
            ]

        selected_kelas = self.request.GET.get('kelas', '').strip()
        selected_laboratorium = self.request.GET.get('laboratorium', '').strip()
        def matches_class(matkul):
            return ((not selected_kelas or matkul.kelas == selected_kelas)
                    and (not selected_laboratorium or str(matkul.laboratorium_id) == selected_laboratorium))

        classroom_cards = [card for card in classroom_cards if matches_class(card['matkul'])]
        participant_groups = [group for group in participant_groups if matches_class(group['matkul'])]
        review_groups = [group for group in review_groups if matches_class(group['tugas'].matkul)]

        query = self.request.GET.get('q', '').strip().lower()
        selected_status = self.request.GET.get('status', '').strip()
        if selected_status == ProgresTugasPraktikum.SUBMITTED:
            selected_status = ProgresTugasPraktikum.IN_REVIEW
        status_choices = [
            (ProgresTugasPraktikum.TODO, 'Belum dimulai'),
            (ProgresTugasPraktikum.IN_PROGRESS, 'Dikerjakan'),
            (ProgresTugasPraktikum.IN_REVIEW, 'Perlu diperiksa'),
            (ProgresTugasPraktikum.GRADED, 'Selesai'),
        ]
        board_columns = [
            {'key': key, 'label': label, 'items': []}
            for key, label in status_choices
        ]
        for group in participant_groups:
            group['items'] = [item for item in group['items'] if (
                (not query or query in item['tugas'].judul.lower() or query in item['tugas'].matkul.nama.lower())
                and (not selected_status or item['status'] == selected_status)
            )]
            for item in group['items']:
                next(column for column in board_columns if column['key'] == item['status'])['items'].append(item)
        if query or selected_status:
            participant_groups = [group for group in participant_groups if group['items']]
        if query:
            review_groups = [group for group in review_groups if (
                query in group['tugas'].judul.lower() or query in group['tugas'].matkul.nama.lower()
                or any(query in laporan.peserta.nama.lower() or query in laporan.peserta.nim.lower()
                       for laporan in group['laporan_list'])
            )]
        for group in review_groups:
            group['laporan_list'] = [laporan for laporan in group['laporan_list'] if not selected_status or (
                selected_status == ProgresTugasPraktikum.GRADED and laporan.nilai is not None
                or selected_status == ProgresTugasPraktikum.IN_REVIEW and laporan.nilai is None
            )]
        review_board_columns = [
            {'key': ProgresTugasPraktikum.IN_REVIEW, 'label': 'Perlu diperiksa', 'items': []},
            {'key': ProgresTugasPraktikum.GRADED, 'label': 'Selesai', 'items': []},
        ]
        for group in review_groups:
            for laporan in group['laporan_list']:
                status = (ProgresTugasPraktikum.GRADED if laporan.nilai is not None
                          else ProgresTugasPraktikum.IN_REVIEW)
                next(column for column in review_board_columns if column['key'] == status)['items'].append(laporan)
        review_stats = {
            'in_review': len(review_board_columns[0]['items']),
            'graded': len(review_board_columns[1]['items']),
        }
        review_page = Paginator(
            [laporan for group in review_groups for laporan in group['laporan_list']], 25,
        ).get_page(self.request.GET.get('page'))
        visible_report_ids = {laporan.pk for laporan in review_page.object_list}
        for group in review_groups:
            group['laporan_list'] = [laporan for laporan in group['laporan_list'] if laporan.pk in visible_report_ids]

        context.update({
            'participant_cards': participant_cards,
            'participant_groups': participant_groups,
            'review_tasks': review_tasks,
            'submissions_for_review': submissions_for_review,
            'review_groups': review_groups,
            'classroom_cards': classroom_cards,
            'selected_classroom': selected_classroom,
            'can_create_task': pengguna.role == ASISTEN_LAB_ROLE,
            'can_grade': pengguna.role == ASISTEN_LAB_ROLE,
            'can_inspect': pengguna.role in {LABORAN_ROLE, ASISTEN_LAB_ROLE},
            'is_laboran': pengguna.role == LABORAN_ROLE,
            'is_participant': peserta_qs.exists(),
            'board_columns': board_columns,
            'review_board_columns': review_board_columns,
            'review_stats': review_stats,
            'review_page': review_page,
            'class_options': class_options,
            'laboratory_options': laboratory_options,
            'selected_kelas': selected_kelas,
            'selected_laboratorium': selected_laboratorium,
            'view_mode': self.request.GET.get('tampilan', 'board'),
            'search_query': self.request.GET.get('q', '').strip(),
            'selected_status': selected_status,
            'status_choices': status_choices,
        })
        return context


class TugasLaporanPraktikumCreateView(PraktikumMahasiswaAccessMixin, CreateView):
    model = TugasLaporanPraktikum
    form_class = TugasLaporanPraktikumForm
    template_name = 'asleb/laporan_tugas_form.html'
    success_url = reverse_lazy('asleb:laporan_tugas_list')

    def get_success_url(self):
        return reverse('asleb:laporan_kelas_detail', args=[self.object.matkul_id])

    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
            messages.error(request, 'Tugas laporan praktikum hanya dapat dibuat oleh Asisten Lab aktif pada mata kuliah terkait.')
            return redirect('asleb:laporan_tugas_list')
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['pengguna'] = self.request.current_pengguna
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        matkul_id = self.request.GET.get('matkul', '')
        if matkul_id.isdecimal() and get_praktikum_matkul_queryset(
            self.request.current_pengguna
        ).filter(pk=matkul_id).exists():
            initial['matkul'] = matkul_id
        return initial

    def form_valid(self, form):
        pengguna = self.request.current_pengguna
        active_asleb = get_active_asleb_for_matkul(pengguna, form.cleaned_data['matkul'])
        if pengguna.role == ASISTEN_LAB_ROLE and not active_asleb:
            form.add_error('matkul', 'Anda hanya dapat membuat tugas pada mata kuliah yang ditugaskan kepada Anda.')
            return self.form_invalid(form)
        form.instance.dibuat_oleh = pengguna
        # Biarkan kosong agar semua asisten aktif pada mata kuliah yang sama bisa memeriksa laporan.
        form.instance.asisten_pemeriksa = None
        response = super().form_valid(form)
        AktivitasTugasPraktikum.objects.create(tugas=self.object, pengguna=pengguna, aksi='dibuat')
        log_praktikum_activity(pengguna, 'tugas_laporan_dibuat', self.object.judul, self.object.matkul)
        notify_task_created(self.object, self.request)
        messages.success(self.request, 'Tugas laporan berhasil dibuat dan peserta terkait mendapat notifikasi.')
        return response


class TugasLaporanPraktikumUpdateView(PraktikumMahasiswaAccessMixin, UpdateView):
    model = TugasLaporanPraktikum
    form_class = TugasLaporanPraktikumForm
    template_name = 'asleb/laporan_tugas_form.html'

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not can_manage_laporan(getattr(request, 'current_pengguna', None), self.object):
            raise PermissionDenied('Anda tidak ditugaskan untuk mengubah tugas ini.')
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['pengguna'] = self.request.current_pengguna
        return kwargs

    def get_success_url(self):
        return reverse('asleb:laporan_kelas_detail', args=[self.object.matkul_id])

    def form_valid(self, form):
        response = super().form_valid(form)
        AktivitasTugasPraktikum.objects.create(
            tugas=self.object, pengguna=self.request.current_pengguna, aksi='diubah',
        )
        messages.success(self.request, 'Tugas berhasil diperbarui.')
        return response


@require_POST
def delete_tugas_laporan_praktikum(request, pk):
    tugas = get_object_or_404(TugasLaporanPraktikum.objects.select_related('matkul'), pk=pk)
    if not can_manage_laporan(getattr(request, 'current_pengguna', None), tugas):
        raise PermissionDenied('Anda tidak ditugaskan untuk menghapus tugas ini.')
    if tugas.pengumpulan.exists():
        raise PermissionDenied('Tugas dengan laporan terkumpul tidak dapat dihapus. Nonaktifkan tugas untuk mengarsipkannya.')
    matkul_pk = tugas.matkul_id
    tugas.delete()
    messages.success(request, 'Tugas berhasil dihapus.')
    return redirect('asleb:laporan_kelas_detail', matkul_pk=matkul_pk)


@require_POST
def update_progres_tugas(request, pk):
    tugas = get_object_or_404(TugasLaporanPraktikum.objects.select_related('matkul'), pk=pk, aktif=True)
    peserta = get_participant_for_task(getattr(request, 'current_pengguna', None), tugas)
    if not peserta:
        raise PermissionDenied('Anda bukan peserta tugas ini.')
    if PengumpulanLaporanPraktikum.objects.filter(tugas=tugas, peserta=peserta).exists():
        raise PermissionDenied('Progres tugas yang sudah dikumpulkan tidak dapat diubah.')
    status = request.POST.get('status')
    if status not in {ProgresTugasPraktikum.TODO, ProgresTugasPraktikum.IN_PROGRESS}:
        raise PermissionDenied('Status progres tidak diizinkan.')
    ProgresTugasPraktikum.objects.update_or_create(
        tugas=tugas, peserta=peserta, defaults={'status': status},
    )
    AktivitasTugasPraktikum.objects.create(
        tugas=tugas, peserta=peserta, pengguna=request.current_pengguna,
        aksi='progres_diubah', keterangan=dict(ProgresTugasPraktikum.STATUS_CHOICES)[status],
    )
    return redirect('asleb:laporan_tugas_detail', pk=tugas.pk)


class TugasLaporanPraktikumDetailView(DetailView):
    model = TugasLaporanPraktikum
    template_name = 'asleb/laporan_tugas_detail.html'

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        pengguna = getattr(request, 'current_pengguna', None)
        self.peserta = get_participant_for_task(pengguna, self.object)
        self.can_manage = can_manage_laporan(pengguna, self.object)
        self.can_inspect = can_review_laporan(pengguna, self.object)
        self.can_grade = self.can_manage
        if not (self.peserta or self.can_inspect):
            raise PermissionDenied('Anda tidak memiliki akses ke tugas ini.')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        laporan = None
        progres = None
        if self.peserta:
            laporan = (
                PengumpulanLaporanPraktikum.objects.filter(tugas=self.object, peserta=self.peserta)
                .order_by('-dikumpulkan_pada', '-pk').first()
            )
            progres = ProgresTugasPraktikum.objects.filter(tugas=self.object, peserta=self.peserta).first()
        aktivitas = self.object.aktivitas.select_related('pengguna')
        if not self.can_inspect:
            aktivitas = aktivitas.filter(peserta=self.peserta)
        context.update({
            'peserta': self.peserta, 'laporan': laporan, 'progres': progres,
            'can_manage': self.can_manage, 'can_grade': self.can_grade,
            'can_inspect': self.can_inspect,
            'is_laboran': self.request.current_pengguna.role == LABORAN_ROLE,
            'aktivitas': aktivitas[:30],
            'laporan_list': (
                PengumpulanLaporanPraktikum.objects.filter(tugas=self.object)
                .select_related('peserta').order_by('-dikumpulkan_pada')
                if self.can_inspect else []
            ),
        })
        return context


@require_GET
def download_lampiran_tugas(request, pk):
    tugas = get_object_or_404(TugasLaporanPraktikum.objects.select_related('matkul'), pk=pk)
    pengguna = getattr(request, 'current_pengguna', None)
    if not (
        get_participant_for_task(pengguna, tugas)
        or can_manage_laporan(pengguna, tugas)
        or can_review_laporan(pengguna, tugas)
    ):
        raise PermissionDenied('Anda tidak memiliki akses ke lampiran ini.')
    if not tugas.lampiran_instruksi:
        raise Http404('Lampiran tidak tersedia.')
    filename = Path(tugas.lampiran_instruksi.name).name
    response = FileResponse(tugas.lampiran_instruksi.open('rb'), as_attachment=True, filename=filename)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, max-age=0, must-revalidate'
    return response


class PengumpulanLaporanPraktikumCreateView(FormView):
    form_class = PengumpulanLaporanPraktikumForm
    template_name = 'asleb/laporan_submit_form.html'
    success_url = reverse_lazy('asleb:laporan_tugas_list')

    def get_success_url(self):
        return reverse('asleb:laporan_kelas_detail', args=[self.tugas.matkul_id])

    def dispatch(self, request, *args, **kwargs):
        self.tugas = get_object_or_404(TugasLaporanPraktikum.objects.select_related('matkul'), pk=kwargs['pk'], aktif=True)
        self.peserta = get_participant_for_task(getattr(request, 'current_pengguna', None), self.tugas)
        if not self.peserta:
            messages.error(request, 'Anda bukan peserta pada mata kuliah tugas ini.')
            return redirect('asleb:laporan_tugas_list')
        if timezone.now() < self.tugas.mulai_pengumpulan:
            messages.error(request, 'Periode pengumpulan laporan belum dibuka.')
            return redirect('asleb:laporan_tugas_list')
        if not self.tugas.is_open:
            messages.error(request, 'Periode pengumpulan laporan sudah ditutup.')
            return redirect('asleb:laporan_tugas_detail', pk=self.tugas.pk)
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['tugas'] = self.tugas
        return kwargs

    def form_valid(self, form):
        with transaction.atomic():
            PesertaPraktikum.objects.select_for_update().get(pk=self.peserta.pk)
            if not self.tugas.is_open:
                form.add_error(None, 'Periode pengumpulan laporan sudah ditutup.')
                return self.form_invalid(form)
            if PengumpulanLaporanPraktikum.objects.filter(tugas=self.tugas, peserta=self.peserta).exists():
                form.add_error(None, 'Laporan untuk tugas ini sudah dikumpulkan. Pengumpulan ulang tidak tersedia.')
                return self.form_invalid(form)
            laporan = form.save(commit=False)
            laporan.tugas = self.tugas
            laporan.peserta = self.peserta
            laporan.versi = 1
            if timezone.now() > self.tugas.batas_pengumpulan:
                laporan.status = PengumpulanLaporanPraktikum.STATUS_TERLAMBAT
            laporan.save()
            ProgresTugasPraktikum.objects.update_or_create(
                tugas=self.tugas, peserta=self.peserta,
                defaults={'status': ProgresTugasPraktikum.IN_REVIEW},
            )
            AktivitasTugasPraktikum.objects.create(
                tugas=self.tugas, peserta=self.peserta, pengguna=self.request.current_pengguna,
                aksi='dikumpulkan', keterangan=laporan.nama_file_asli[:250],
            )
            log_praktikum_activity(self.request.current_pengguna, 'laporan_dikumpulkan', self.tugas.judul, self.tugas.matkul, self.peserta)
        if self.tugas.asisten_pemeriksa and self.tugas.asisten_pemeriksa.email:
            reviewer = Pengguna.objects.filter(nim_nik=self.tugas.asisten_pemeriksa.nim).first()
            notify_pengguna(
                reviewer,
                f'laporan-submitted:{laporan.pk}',
                f'Laporan masuk: {self.tugas.judul}',
                f'{self.peserta.nama} mengumpulkan laporan {self.tugas.matkul}.',
                url=str(reverse_lazy('asleb:laporan_tugas_list')),
            )
        messages.success(self.request, 'Laporan berhasil dikumpulkan.')
        transaction.on_commit(lambda: send_data_refresh(
            ('asisten_lab', 'mahasiswa'), 'practicum.report.submitted',
            ['/asleb/laporan-praktikum/'], related_object_id=laporan.pk,
            title='Laporan praktikum dikumpulkan',
        ))
        return redirect(self.get_success_url())


@require_POST
def cancel_laporan_praktikum(request, pk):
    raise PermissionDenied('Pengumpulan ulang laporan tidak tersedia.')


class ReviewLaporanPraktikumUpdateView(UpdateView):
    model = PengumpulanLaporanPraktikum
    form_class = ReviewLaporanPraktikumForm
    template_name = 'asleb/laporan_review_form.html'
    success_url = reverse_lazy('asleb:laporan_tugas_list')

    def get_success_url(self):
        return reverse('asleb:laporan_kelas_detail', args=[self.object.tugas.matkul_id])

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        current_pengguna = getattr(request, 'current_pengguna', None)
        if not can_review_laporan(current_pengguna, self.object.tugas):
            raise PermissionDenied('Anda tidak ditugaskan pada laboratorium laporan ini.')
        if self.object.status == PengumpulanLaporanPraktikum.STATUS_DIBATALKAN:
            raise PermissionDenied('Laporan yang dibatalkan tidak dapat dinilai.')
        if request.method == 'POST' and current_pengguna.role != ASISTEN_LAB_ROLE:
            raise PermissionDenied('Penilaian laporan dilakukan oleh Asisten Lab. Laboran memeriksa rekap nilai sebelum mengirim ke dosen.')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['is_laboran'] = self.request.current_pengguna.role == LABORAN_ROLE
        return context

    def form_valid(self, form):
        is_async = self.request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        form.instance.status = PengumpulanLaporanPraktikum.STATUS_DINILAI
        form.instance.diperiksa_oleh = self.request.current_pengguna
        form.instance.diperiksa_pada = timezone.now()
        with transaction.atomic():
            response = super().form_valid(form)
            synced_result = sync_laporan_score_to_praktikum_result(self.object, self.request.current_pengguna)
            ProgresTugasPraktikum.objects.update_or_create(
                tugas=self.object.tugas, peserta=self.object.peserta,
                defaults={'status': ProgresTugasPraktikum.GRADED},
            )
            AktivitasTugasPraktikum.objects.create(
                tugas=self.object.tugas, peserta=self.object.peserta,
                pengguna=self.request.current_pengguna, aksi='dinilai',
                keterangan=f'Nilai {self.object.nilai}',
            )
        log_praktikum_activity(
            self.request.current_pengguna,
            'laporan_direview',
            f'{self.object.get_status_display()} - {self.object.tugas.judul}',
            self.object.tugas.matkul,
            self.object.peserta,
        )
        notify_pengguna(
            self.object.peserta.pengguna,
            f'laporan-reviewed:{self.object.pk}:{self.object.status}',
            f'Status laporan: {self.object.get_status_display()}',
            self.object.catatan_asisten or f'Laporan {self.object.tugas.judul} sudah diperbarui statusnya.',
            url=str(reverse_lazy('asleb:laporan_tugas_list')),
        )
        if not is_async:
            if synced_result:
                messages.success(self.request, 'Status laporan berhasil diperbarui dan nilai laporan otomatis masuk ke rekap nilai mahasiswa.')
            else:
                messages.success(self.request, 'Status laporan berhasil diperbarui.')
        transaction.on_commit(lambda: send_data_refresh(
            ('asisten_lab', 'mahasiswa', 'laboran'), 'practicum.report.reviewed',
            ['/asleb/laporan-praktikum/', '/asleb/praktikum-mahasiswa/'],
            related_object_id=self.object.pk, title='Penilaian laporan diperbarui',
        ))
        if is_async:
            return JsonResponse({
                'id': self.object.pk,
                'nilai': str(self.object.nilai),
                'catatan_asisten': self.object.catatan_asisten or '',
                'status': self.object.status,
            })
        return response

    def form_invalid(self, form):
        if self.request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'errors': form.errors.get_json_data()}, status=400)
        return super().form_invalid(form)


@require_POST
def start_review_laporan(request, pk):
    laporan = get_object_or_404(
        PengumpulanLaporanPraktikum.objects.select_related('tugas__matkul__laboratorium', 'peserta'),
        pk=pk,
    )
    if not can_review_laporan(getattr(request, 'current_pengguna', None), laporan.tugas):
        raise PermissionDenied('Anda tidak ditugaskan pada laboratorium laporan ini.')
    if request.current_pengguna.role != ASISTEN_LAB_ROLE:
        raise PermissionDenied('Koreksi laporan dilakukan oleh Asisten Lab.')
    if laporan.status == PengumpulanLaporanPraktikum.STATUS_DIBATALKAN:
        raise PermissionDenied('Laporan dibatalkan dan tidak dapat diperiksa.')
    if laporan.status != PengumpulanLaporanPraktikum.STATUS_DINILAI:
        laporan.status = PengumpulanLaporanPraktikum.STATUS_DIPERIKSA
        laporan.save(update_fields=['status', 'diperbarui_pada'])
        ProgresTugasPraktikum.objects.update_or_create(
            tugas=laporan.tugas, peserta=laporan.peserta,
            defaults={'status': ProgresTugasPraktikum.IN_REVIEW},
        )
        AktivitasTugasPraktikum.objects.create(
            tugas=laporan.tugas, peserta=laporan.peserta,
            pengguna=request.current_pengguna, aksi='diperiksa',
        )
    return redirect('asleb:laporan_review', pk=laporan.pk)


@require_POST
def delete_laporan_praktikum(request, pk):
    laporan = get_object_or_404(
        PengumpulanLaporanPraktikum.objects.select_related(
            'tugas',
            'tugas__matkul',
            'tugas__modul',
            'peserta',
            'peserta__pengguna',
        ),
        pk=pk,
    )
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_laporan(pengguna, laporan.tugas):
        raise PermissionDenied('Anda tidak memiliki akses untuk menghapus laporan ini.')
    if laporan.nilai is not None:
        raise PermissionDenied('Laporan yang sudah dinilai tidak dapat dihapus oleh Asisten Lab.')
    if laporan.peserta.pengguna_id == getattr(pengguna, 'pk', None):
        messages.error(request, 'Asisten Lab tidak dapat menghapus laporan miliknya sendiri melalui menu pemeriksaan.')
        return redirect('asleb:laporan_tugas_list')

    peserta = laporan.peserta
    tugas = laporan.tugas
    file_name = laporan.file_laporan.name if laporan.file_laporan else ''
    file_storage = laporan.file_laporan.storage if laporan.file_laporan else None

    with transaction.atomic():
        laporan.delete()

        if tugas.modul_id:
            hasil = HasilPraktikumMahasiswa.objects.filter(
                peserta=peserta,
                modul=tugas.modul,
            ).first()
            if hasil:
                laporan_pengganti = (
                    PengumpulanLaporanPraktikum.objects
                    .filter(
                        tugas__matkul=tugas.matkul,
                        tugas__modul=tugas.modul,
                        peserta=peserta,
                        nilai__isnull=False,
                    )
                    .select_related('diperiksa_oleh')
                    .order_by('-diperiksa_pada', '-dikumpulkan_pada', '-versi')
                    .first()
                )
                hasil.nilai_laporan = laporan_pengganti.nilai if laporan_pengganti else None
                hasil.dicatat_oleh = laporan_pengganti.diperiksa_oleh if laporan_pengganti else None
                hasil.catatan = laporan_pengganti.catatan_asisten[:250] if laporan_pengganti else ''
                if hasil.nilai_realtime is None and not laporan_pengganti:
                    hasil.nilai = None
                hasil.save(update_fields=[
                    'nilai_laporan',
                    'nilai',
                    'dicatat_oleh',
                    'catatan',
                    'diperbarui_pada',
                ])

        if file_name and file_storage:
            transaction.on_commit(lambda: file_storage.delete(file_name))

    log_praktikum_activity(
        pengguna,
        'laporan_dihapus',
        f'{tugas.judul} - {peserta.nama}',
        tugas.matkul,
        peserta,
    )
    notify_pengguna(
        peserta.pengguna,
        f'laporan-deleted:{pk}',
        f'Laporan dihapus: {tugas.judul}',
        'Laporan praktikum Anda dihapus oleh Asisten Lab. Silakan hubungi Asisten Lab jika memerlukan informasi lebih lanjut.',
        url=str(reverse_lazy('asleb:laporan_tugas_list')),
    )
    messages.success(request, f'Laporan {peserta.nama} berhasil dihapus.')
    transaction.on_commit(lambda: send_data_refresh(
        ('asisten_lab', 'mahasiswa', 'laboran'), 'practicum.report.deleted',
        ['/asleb/laporan-praktikum/', '/asleb/praktikum-mahasiswa/'],
        related_object_id=pk, title='Laporan praktikum dihapus',
    ))
    return redirect('asleb:laporan_kelas_detail', matkul_pk=tugas.matkul_id)


def _serve_laporan_file(request, pk, *, inline=False):
    laporan = get_object_or_404(
        PengumpulanLaporanPraktikum.objects.select_related('tugas', 'peserta', 'peserta__pengguna'),
        pk=pk,
    )
    if not can_access_laporan(getattr(request, 'current_pengguna', None), laporan):
        raise PermissionDenied('Anda tidak memiliki akses ke file laporan ini.')
    if not laporan.file_laporan:
        messages.error(request, 'File laporan tidak ditemukan.')
        return redirect('asleb:laporan_tugas_list')
    filename = laporan.nama_file_asli or laporan.file_laporan.name.rsplit('/', 1)[-1] or 'laporan-praktikum'
    disposition = 'inline' if inline and laporan.is_pdf else 'attachment'

    if disposition == 'inline':
        # A concrete response keeps PDF headers and body intact behind
        # Daphne/reverse proxies, which can otherwise mishandle file streams.
        with laporan.file_laporan.open('rb') as source:
            file_content = source.read()
        if not file_content.startswith(b'%PDF-'):
            return HttpResponse(
                'File laporan tidak memiliki struktur PDF yang valid.',
                status=422,
                content_type='text/plain; charset=utf-8',
            )
        response = HttpResponse(file_content, content_type='application/pdf')
        response['Content-Length'] = str(len(file_content))
        response['Cross-Origin-Resource-Policy'] = 'same-origin'
    else:
        content_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
        response = FileResponse(laporan.file_laporan.open('rb'), content_type=content_type)

    response['Content-Disposition'] = (
        content_disposition_header(disposition == 'attachment', filename)
        or f'{disposition}; filename="laporan-praktikum"'
    )
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, max-age=0, must-revalidate'
    if inline and laporan.is_pdf:
        response['X-Frame-Options'] = 'SAMEORIGIN'
    return response


def preview_laporan_praktikum(request, pk):
    laporan = get_object_or_404(
        PengumpulanLaporanPraktikum.objects.select_related('tugas', 'peserta', 'peserta__pengguna'),
        pk=pk,
    )
    if not can_access_laporan(getattr(request, 'current_pengguna', None), laporan):
        messages.error(request, 'Anda tidak memiliki akses ke file laporan ini.')
        return redirect('asleb:laporan_tugas_list')
    if not laporan.file_laporan:
        messages.error(request, 'File laporan tidak ditemukan.')
        return redirect('asleb:laporan_tugas_list')
    return render(request, 'asleb/laporan_preview.html', {'laporan': laporan})


@xframe_options_sameorigin
def preview_laporan_praktikum_file(request, pk):
    return _serve_laporan_file(request, pk, inline=True)


def download_laporan_praktikum(request, pk):
    return _serve_laporan_file(request, pk, inline=False)


class PesertaPraktikumBulkCreateView(PesertaPraktikumManageMixin, FormView):
    form_class = PesertaPraktikumBulkForm
    template_name = 'asleb/peserta_praktikum_form.html'
    success_url = reverse_lazy('asleb:praktikum_mahasiswa_list')

    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if (
            pengguna
            and pengguna.role == ASISTEN_LAB_ROLE
            and get_praktikum_matkul_queryset(pengguna).exists()
            and not get_manageable_peserta_matkul_queryset(pengguna).exists()
        ):
            messages.info(
                request,
                'Daftar peserta sudah dikelola Aslab lain dan otomatis tersambung ke akun Anda.',
            )
            return redirect('asleb:praktikum_mahasiswa_list')
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        created = 0
        updated = 0
        with transaction.atomic():
            from apps.pendaftaran_asleb.models import MataKuliahAsleb

            matkul = MataKuliahAsleb.objects.select_for_update().get(pk=form.cleaned_data['matkul'].pk)
            list(matkul.peserta_praktikum.select_for_update().values_list('pk', flat=True))
            if not can_manage_peserta_praktikum(self.request.current_pengguna, matkul):
                messages.info(
                    self.request,
                    'Daftar peserta sudah diinput Aslab lain dan otomatis tersambung ke akun Anda.',
                )
                return redirect(f'{self.success_url}?matkul={matkul.pk}')
            for row in form.cleaned_data['peserta_rows']:
                account = Pengguna.objects.filter(nim_nik=row['nim']).first()
                peserta, was_created = PesertaPraktikum.objects.get_or_create(
                    matkul=matkul,
                    nim=row['nim'],
                    defaults={
                        'nama': row['nama'],
                        'pengguna': account,
                        'aktif': True,
                        'dibuat_oleh': self.request.current_pengguna,
                    },
                )
                if not was_created:
                    peserta.nama = row['nama']
                    peserta.pengguna = account
                    peserta.aktif = True
                    if not peserta.dibuat_oleh_id:
                        peserta.dibuat_oleh = self.request.current_pengguna
                    peserta.save(update_fields=['nama', 'pengguna', 'aktif', 'dibuat_oleh', 'diperbarui_pada'])
                created += int(was_created)
                updated += int(not was_created)
        messages.success(self.request, f'{created} peserta ditambahkan dan {updated} peserta diperbarui.')
        transaction.on_commit(lambda: send_data_refresh(
            ('laboran', 'asisten_lab', 'mahasiswa'), 'practicum.participants.updated',
            ['/asleb/praktikum-mahasiswa/', '/'], related_object_id=matkul.pk,
            title='Daftar peserta praktikum diperbarui',
        ))
        return redirect(f'{self.success_url}?matkul={matkul.pk}')


class PesertaPraktikumUpdateView(PesertaPraktikumManageMixin, UpdateView):
    model = PesertaPraktikum
    form_class = PesertaPraktikumForm
    template_name = 'asleb/peserta_praktikum_form.html'

    def form_valid(self, form):
        account = Pengguna.objects.filter(nim_nik=form.cleaned_data['nim']).first()
        form.instance.pengguna = account
        messages.success(self.request, 'Data peserta praktikum berhasil diperbarui.')
        response = super().form_valid(form)
        transaction.on_commit(lambda: send_data_refresh(
            ('laboran', 'asisten_lab', 'mahasiswa'), 'practicum.participants.updated',
            ['/asleb/praktikum-mahasiswa/', '/'], related_object_id=self.object.matkul_id,
            title='Daftar peserta praktikum diperbarui',
        ))
        return response

    def get_success_url(self):
        return f'{reverse_lazy("asleb:praktikum_mahasiswa_list")}?matkul={self.object.matkul_id}'


def delete_participant(peserta):
    if peserta.hasil_praktikum.exists():
        peserta.aktif = False
        peserta.save(update_fields=['aktif', 'diperbarui_pada'])
        return 'deactivated'
    peserta.delete()
    return 'deleted'


def wants_json_response(request):
    return request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', '')


@require_POST
def delete_peserta_praktikum(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
        messages.error(request, 'Hanya Asisten Lab yang dapat menghapus peserta praktikum.')
        return redirect('asleb:praktikum_mahasiswa_list')
    peserta = get_object_or_404(
        PesertaPraktikum.objects.select_related('matkul').filter(
            matkul__in=get_manageable_peserta_matkul_queryset(pengguna),
        ),
        pk=pk,
    )
    matkul_id = peserta.matkul_id
    result = delete_participant(peserta)
    transaction.on_commit(lambda: send_data_refresh(
        ('laboran', 'asisten_lab', 'mahasiswa'), 'practicum.participants.updated',
        ['/asleb/praktikum-mahasiswa/', '/'], related_object_id=matkul_id,
        title='Daftar peserta praktikum diperbarui',
    ))
    if wants_json_response(request):
        return JsonResponse({
            'ok': True,
            'result': result,
            'message': 'Peserta dinonaktifkan agar riwayat nilai dan absensi tetap tersimpan.' if result == 'deactivated' else 'Peserta praktikum berhasil dihapus.',
            'participant_id': pk,
            'matkul_id': matkul_id,
        })
    if result == 'deactivated':
        messages.success(request, 'Peserta dinonaktifkan agar riwayat nilai dan absensi tetap tersimpan.')
    else:
        messages.success(request, 'Peserta praktikum berhasil dihapus.')
    return redirect(f'{reverse_lazy("asleb:praktikum_mahasiswa_list")}?matkul={matkul_id}')


@require_POST
def bulk_delete_peserta_praktikum(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
        messages.error(request, 'Hanya Asisten Lab yang dapat menghapus peserta praktikum.')
        return redirect('asleb:praktikum_mahasiswa_list')
    participant_ids = request.POST.getlist('peserta_ids')
    matkul_id = request.POST.get('matkul_id', '').strip()
    manageable_matkul = get_manageable_peserta_matkul_queryset(pengguna)
    peserta_queryset = PesertaPraktikum.objects.filter(
        pk__in=participant_ids,
        matkul__in=manageable_matkul,
    )
    if matkul_id:
        matkul = get_object_or_404(manageable_matkul, pk=matkul_id)
        peserta_queryset = peserta_queryset.filter(matkul=matkul)
    deleted = 0
    deactivated = 0
    affected_ids = []
    for peserta in peserta_queryset:
        affected_ids.append(peserta.pk)
        result = delete_participant(peserta)
        deleted += int(result == 'deleted')
        deactivated += int(result == 'deactivated')
    if deleted or deactivated:
        transaction.on_commit(lambda: send_data_refresh(
            ('laboran', 'asisten_lab', 'mahasiswa'), 'practicum.participants.updated',
            ['/asleb/praktikum-mahasiswa/', '/'], related_object_id=matkul_id or None,
            title='Daftar peserta praktikum diperbarui',
        ))
    if wants_json_response(request):
        return JsonResponse({
            'ok': bool(deleted or deactivated),
            'deleted': deleted,
            'deactivated': deactivated,
            'affected_ids': affected_ids,
            'matkul_id': matkul_id,
            'message': f'{deleted} peserta dihapus dan {deactivated} peserta dinonaktifkan.' if deleted or deactivated else 'Pilih minimal satu peserta untuk dihapus.',
        }, status=200 if deleted or deactivated else 400)
    if deleted or deactivated:
        messages.success(request, f'{deleted} peserta dihapus dan {deactivated} peserta dinonaktifkan.')
    else:
        messages.error(request, 'Pilih minimal satu peserta untuk dihapus.')
    redirect_url = reverse_lazy('asleb:praktikum_mahasiswa_list')
    return redirect(f'{redirect_url}?matkul={matkul_id}' if matkul_id else redirect_url)


@require_POST
def delete_all_peserta_praktikum(request, matkul_pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role != ASISTEN_LAB_ROLE:
        messages.error(request, 'Hanya Asisten Lab yang dapat menghapus peserta praktikum.')
        return redirect('asleb:praktikum_mahasiswa_list')
    matkul = get_object_or_404(get_manageable_peserta_matkul_queryset(pengguna), pk=matkul_pk)
    peserta_qs = matkul.peserta_praktikum.all()
    total = peserta_qs.count()
    with transaction.atomic():
        peserta_with_history = peserta_qs.filter(hasil_praktikum__isnull=False).distinct()
        peserta_with_history.update(aktif=False)
        peserta_qs.filter(hasil_praktikum__isnull=True).delete()
    transaction.on_commit(lambda: send_data_refresh(
        ('laboran', 'asisten_lab', 'mahasiswa'), 'practicum.participants.updated',
        ['/asleb/praktikum-mahasiswa/', '/'], related_object_id=matkul.pk,
        title='Daftar peserta praktikum diperbarui',
    ))
    if wants_json_response(request):
        return JsonResponse({
            'ok': True,
            'deleted_all': True,
            'matkul_id': matkul.pk,
            'total': total,
            'message': f'{total} peserta praktikum berhasil dihapus dari daftar. Riwayat nilai tetap disimpan.',
        })
    messages.success(request, f'{total} peserta praktikum berhasil dihapus dari daftar. Riwayat nilai tetap disimpan.')
    return redirect(f'{reverse_lazy("asleb:praktikum_mahasiswa_list")}?matkul={matkul.pk}')


class NilaiAbsensiMahasiswaView(PraktikumMahasiswaAccessMixin, TemplateView):
    template_name = 'asleb/nilai_absensi_mahasiswa.html'

    def dispatch(self, request, *args, **kwargs):
        self.matkul = get_object_or_404(get_praktikum_matkul_queryset(getattr(request, 'current_pengguna', None)), pk=kwargs['matkul_pk'])
        self.modul = get_object_or_404(ModulPraktikum, pk=kwargs['modul_pk'], matkul=self.matkul)
        return super().dispatch(request, *args, **kwargs)

    def build_rows(self, data=None):
        peserta_list = self.matkul.peserta_praktikum.filter(aktif=True).order_by('nama')
        existing = {
            item.peserta_id: item
            for item in HasilPraktikumMahasiswa.objects.filter(peserta__in=peserta_list, modul=self.modul)
        }
        return [
            {
                'peserta': peserta,
                'form': HasilPraktikumMahasiswaForm(
                    data=data,
                    instance=existing.get(peserta.pk),
                    prefix=f'peserta-{peserta.pk}',
                    attendance_only=False,
                ),
                'rata_rata': existing[peserta.pk].nilai_rata_rata_display if peserta.pk in existing else '-',
                'sumber_absensi': existing[peserta.pk].sumber_absensi if peserta.pk in existing else '',
            }
            for peserta in peserta_list
        ]

    def post(self, request, *args, **kwargs):
        pengguna = request.current_pengguna
        if pengguna.role not in {ASISTEN_LAB_ROLE, LABORAN_ROLE}:
            raise PermissionDenied('Anda tidak memiliki akses mengisi nilai mahasiswa.')
        if pengguna.role == LABORAN_ROLE and not (
            self.matkul.laboratorium_id
            and self.matkul.laboratorium.laboran_akun.filter(pk=pengguna.pk).exists()
        ):
            raise PermissionDenied('Anda tidak ditugaskan pada laboratorium ini.')
        rows = self.build_rows(request.POST)
        tanggal = request.POST.get('tanggal_praktikum', '').strip()
        from django.utils.dateparse import parse_date
        tanggal_praktikum = parse_date(tanggal)
        forms_valid = all([row['form'].is_valid() for row in rows])
        if not tanggal_praktikum:
            messages.error(request, 'Tanggal praktikum wajib diisi dengan format yang valid.')
            forms_valid = False
        if forms_valid:
            with transaction.atomic():
                for row in rows:
                    result = row['form'].save(commit=False)
                    result.peserta = row['peserta']
                    result.modul = self.modul
                    result.tanggal_praktikum = tanggal_praktikum
                    graded_report = (
                        PengumpulanLaporanPraktikum.objects.filter(
                            tugas__modul=self.modul, peserta=row['peserta'],
                            status=PengumpulanLaporanPraktikum.STATUS_DINILAI,
                            nilai__isnull=False,
                        ).order_by('-diperiksa_pada', '-pk').first()
                    )
                    if graded_report:
                        result.nilai_laporan = graded_report.nilai
                    result.dicatat_oleh = request.current_pengguna
                    result.full_clean()
                    result.save()
            transaction.on_commit(lambda: send_data_refresh(
                ('laboran', 'asisten_lab', 'mahasiswa'), 'practicum.grades.updated',
                ['/asleb/praktikum-mahasiswa/', '/'], related_object_id=self.matkul.pk,
                title='Nilai dan absensi mahasiswa diperbarui',
            ))
            messages.success(request, f'Nilai dan absensi {len(rows)} mahasiswa berhasil disimpan.')
            return redirect('asleb:praktikum_nilai', matkul_pk=self.matkul.pk, modul_pk=self.modul.pk)
        return self.render_to_response(self.get_context_data(rows=rows, tanggal_praktikum=tanggal))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({
            'matkul': self.matkul,
            'modul': self.modul,
            'rows': kwargs.get('rows') or self.build_rows(),
            'tanggal_praktikum': kwargs.get('tanggal_praktikum') or timezone.localdate().isoformat(),
            'is_asisten_lab': self.request.current_pengguna.role == ASISTEN_LAB_ROLE,
        })
        return context


@require_GET
def download_arsip_rekap_nilai(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or (pengguna.role != LABORAN_ROLE and not can_access_asleb_history(pengguna)):
        raise PermissionDenied
    arsip = get_object_or_404(
        accessible_grade_archives(pengguna), pk=pk,
    )
    filename = slugify(f'rekap-nilai-{arsip.matkul.nama}-{arsip.matkul.kelas}-{arsip.periode.nama}')
    response = HttpResponse(
        build_simple_xlsx(arsip.rows, sheet_name='Rekap Nilai'),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'
    return response


def export_nilai_praktikum_excel(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not pengguna or pengguna.role not in {LABORAN_ROLE, ASISTEN_LAB_ROLE}:
        messages.error(request, 'Anda tidak memiliki akses mengunduh rekap nilai praktikum.')
        return redirect('dashboard:home')

    matkul_qs = get_praktikum_matkul_queryset(pengguna)
    matkul_id = request.GET.get('matkul', '').strip()
    matkul_list = list(matkul_qs.order_by('nama', 'kelas'))
    matkul_labels = [str(matkul) for matkul in matkul_list]
    hasil_qs = (
        HasilPraktikumMahasiswa.objects
        .select_related('peserta', 'modul', 'modul__matkul', 'dicatat_oleh')
        .filter(Q(modul__matkul__in=matkul_qs) | Q(modul__isnull=True, matkul_label__in=matkul_labels))
        .order_by('modul__matkul__nama', 'modul__matkul__kelas', 'modul__nomor', 'peserta_nama')
    )
    if matkul_id:
        hasil_qs = hasil_qs.filter(modul__matkul_id=matkul_id)
        matkul_list = [item for item in matkul_list if str(item.pk) == matkul_id]
        if matkul_list:
            selected_label = str(matkul_list[0])
            hasil_qs = (
                HasilPraktikumMahasiswa.objects
                .select_related('peserta', 'modul', 'modul__matkul', 'dicatat_oleh')
                .filter(Q(modul__matkul_id=matkul_id) | Q(modul__isnull=True, matkul_label=selected_label))
                .order_by('modul__matkul__nama', 'modul__matkul__kelas', 'modul__nomor', 'peserta_nama')
            )
    hasil_list = list(exclude_archived_grades(hasil_qs, [item.pk for item in matkul_list]))

    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        used_names = set()
        for matkul in matkul_list:
            matkul_label = str(matkul)
            matkul_results = [
                hasil for hasil in hasil_list
                if (hasil.modul_id and hasil.modul.matkul_id == matkul.pk) or (not hasil.modul_id and hasil.matkul_label == matkul_label)
            ]
            rekap = build_rekap_nilai_matkul(matkul, matkul_results)
            rows = build_rekap_nilai_excel_rows(matkul, rekap)
            base_filename = slugify(f'{matkul.nama}-{matkul.kelas}') or f'rekap-nilai-{matkul.pk}'
            filename = base_filename
            if filename in used_names:
                filename = f'{base_filename}-{matkul.pk}'
            used_names.add(filename)
            archive.writestr(f'{filename}.xlsx', build_simple_xlsx(rows, sheet_name='Rekap Nilai'))
    response = HttpResponse(zip_buffer.getvalue(), content_type='application/zip')
    zip_suffix = ''
    if len(matkul_list) == 1:
        zip_suffix = '-' + (slugify(f'{matkul_list[0].nama}-{matkul_list[0].kelas}') or str(matkul_list[0].pk))
    response['Content-Disposition'] = f'attachment; filename="rekap-nilai-per-mata-kuliah{zip_suffix}.zip"'
    return response


def build_rekap_nilai_matkul(matkul, hasil_list, *, include_active_participants=True):
    if not matkul:
        return {'modules': [], 'rows': [], 'total_mahasiswa': 0, 'nilai_terisi': 0, 'nilai_target': 0, 'kelengkapan': 0}

    modules = list(ModulPraktikum.objects.filter(matkul=matkul).order_by('nomor', 'pk'))
    module_numbers = {module.nomor for module in modules}
    archived_modules = []
    for hasil in hasil_list:
        if hasil.modul_id:
            module_number = hasil.modul.nomor
            module_title = hasil.modul.judul
        else:
            module_number = hasil.modul_nomor
            module_title = hasil.modul_judul
        if module_number and module_number not in module_numbers:
            archived_modules.append(type('ArchivedModule', (), {
                'nomor': module_number,
                'judul': module_title or f'Modul {module_number}',
            })())
            module_numbers.add(module_number)
    modules.extend(sorted(archived_modules, key=lambda item: item.nomor))
    peserta_map = {}
    active_participants = matkul.peserta_praktikum.filter(aktif=True).order_by('nama', 'nim') if include_active_participants else []
    for peserta in active_participants:
        peserta_map[peserta.nim] = {
            'nim': peserta.nim,
            'nama': peserta.nama,
            'kelas': matkul.kelas,
            'matkul': matkul.nama,
            'module_scores': {},
        }

    for hasil in hasil_list:
        nim = hasil.peserta.nim if hasil.peserta_id else hasil.peserta_nim
        if not nim:
            continue
        peserta_map.setdefault(nim, {
            'nim': nim,
            'nama': hasil.peserta.nama if hasil.peserta_id else hasil.peserta_nama,
            'kelas': matkul.kelas,
            'matkul': matkul.nama,
            'module_scores': {},
        })
        score = hasil.hitung_nilai_rata_rata()
        if score is not None:
            module_number = hasil.modul.nomor if hasil.modul_id else hasil.modul_nomor
            if module_number:
                peserta_map[nim]['module_scores'][module_number] = score

    rows = []
    nilai_terisi = 0
    for index, row in enumerate(sorted(peserta_map.values(), key=lambda item: (item['nama'], item['nim'])), start=1):
        scores = [row['module_scores'].get(module.nomor) for module in modules]
        filled_scores = [score for score in scores if score is not None]
        total = sum(filled_scores, Decimal('0')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if filled_scores else None
        average = (total / Decimal(len(filled_scores))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if filled_scores else None
        nilai_terisi += len(filled_scores)
        row.update({
            'no': index,
            'scores': scores,
            'total': total,
            'average': average,
            'letter': nilai_huruf(average) if average is not None else '-',
            'keterangan': 'Lengkap' if modules and len(filled_scores) == len(modules) else 'Belum lengkap',
        })
        rows.append(row)

    nilai_target = len(rows) * len(modules)
    kelengkapan = round((nilai_terisi / nilai_target) * 100) if nilai_target else 0
    return {
        'modules': modules,
        'rows': rows,
        'total_mahasiswa': len(rows),
        'nilai_terisi': nilai_terisi,
        'nilai_target': nilai_target,
        'kelengkapan': kelengkapan,
    }


def build_rekap_nilai_excel_rows(matkul, rekap):
    headers = ['No', 'NIM', 'Nama Mahasiswa', 'Kelas', 'Mata Kuliah']
    headers.extend([f'Modul {module.nomor}' for module in rekap['modules']])
    headers.extend(['Total Nilai', 'Rata-rata Nilai', 'Nilai Huruf', 'Keterangan'])
    rows = [headers]
    for row in rekap['rows']:
        values = [row['no'], row['nim'], row['nama'], row['kelas'], row['matkul']]
        values.extend('' if score is None else f'{score:.2f}' for score in row['scores'])
        values.extend([
            '' if row['total'] is None else f'{row["total"]:.2f}',
            '' if row['average'] is None else f'{row["average"]:.2f}',
            row['letter'],
            row['keterangan'],
        ])
        rows.append(values)
    if len(rows) == 1 and matkul:
        rows.append(['', '', 'Belum ada data nilai', matkul.kelas, matkul.nama] + [''] * (len(headers) - 5))
    return rows


def build_nilai_praktikum_rows(hasil_list):
    nilai_by_nim = {}
    for hasil in hasil_list:
        nim = hasil.peserta.nim if hasil.peserta_id else hasil.peserta_nim
        nilai = hasil.hitung_nilai_rata_rata()
        if nim and nilai is not None:
            nilai_by_nim.setdefault(nim, []).append(nilai)
    rata_rata_mahasiswa = {
        nim: (sum(values, Decimal('0')) / Decimal(len(values))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        for nim, values in nilai_by_nim.items()
        if values
    }

    rows = [[
        'Mata Kuliah',
        'Kelas',
        'Dosen',
        'Modul',
        'Tanggal Praktikum',
        'NIM',
        'Nama Mahasiswa',
        'Status Absensi',
        'Nilai Realtime',
        'Nilai Laporan',
        'Rata-rata Modul',
        'Rata-rata Mahasiswa',
        'Nilai Huruf',
        'Catatan',
        'Dicatat Oleh',
    ]]
    for hasil in hasil_list:
        matkul = hasil.modul.matkul if hasil.modul_id else None
        nim = hasil.peserta.nim if hasil.peserta_id else hasil.peserta_nim
        matkul_label = hasil.matkul_label or (str(matkul) if matkul else 'Arsip mata kuliah')
        modul_number = hasil.modul.nomor if hasil.modul_id else hasil.modul_nomor
        modul_title = hasil.modul.judul if hasil.modul_id else hasil.modul_judul
        rows.append([
            matkul.nama if matkul else matkul_label,
            matkul.kelas if matkul else '',
            matkul.dosen if matkul else '',
            f'Modul {modul_number or "-"} - {modul_title or "Arsip modul"}',
            hasil.tanggal_praktikum.isoformat(),
            nim,
            hasil.peserta.nama if hasil.peserta_id else hasil.peserta_nama,
            hasil.get_status_absensi_display(),
            '' if hasil.nilai_realtime is None else str(hasil.nilai_realtime),
            '' if hasil.nilai_laporan is None else str(hasil.nilai_laporan),
            '' if hasil.hitung_nilai_rata_rata() is None else str(hasil.hitung_nilai_rata_rata()),
            '' if nim not in rata_rata_mahasiswa else str(rata_rata_mahasiswa[nim]),
            '' if nim not in rata_rata_mahasiswa else nilai_huruf(rata_rata_mahasiswa[nim]),
            hasil.catatan,
            hasil.dicatat_oleh.nama_pengguna if hasil.dicatat_oleh_id else '',
        ])
    return rows


def build_simple_xlsx(rows, sheet_name='Sheet1'):
    def col_name(index):
        name = ''
        while index:
            index, remainder = divmod(index - 1, 26)
            name = chr(65 + remainder) + name
        return name

    column_widths = []
    for col_index in range(1, (len(rows[0]) if rows else 1) + 1):
        max_length = max((len(str(row[col_index - 1])) for row in rows if len(row) >= col_index), default=10)
        column_widths.append(min(max(max_length + 4, 12), 34))
    cols = ''.join(
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, width in enumerate(column_widths, start=1)
    )

    sheet_rows = []
    for row_index, row in enumerate(rows, start=1):
        cells = []
        for col_index, value in enumerate(row, start=1):
            coordinate = f'{col_name(col_index)}{row_index}'
            style = ' s="1"' if row_index == 1 else ' s="2"'
            if row_index > 1 and isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
                cells.append(f'<c r="{coordinate}"{style}><v>{value}</v></c>')
            else:
                safe_value = escape(str('' if value is None else value))
                cells.append(f'<c r="{coordinate}"{style} t="inlineStr"><is><t>{safe_value}</t></is></c>')
        sheet_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')

    last_col = col_name(len(rows[0])) if rows and rows[0] else 'A'
    last_row = max(len(rows), 1)
    worksheet = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>
  <sheetFormatPr defaultRowHeight="15"/>
  <cols>{cols}</cols>
  <sheetData>{''.join(sheet_rows)}</sheetData>
  <autoFilter ref="A1:{last_col}{last_row}"/>
</worksheet>'''
    workbook = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>
</workbook>'''
    content_types = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>'''
    root_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>'''
    workbook_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''
    styles = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><sz val="11"/><name val="Calibri"/></font>
    <font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF0F766E"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left style="thin"><color rgb="FFE2E8F0"/></left><right style="thin"><color rgb="FFE2E8F0"/></right><top style="thin"><color rgb="FFE2E8F0"/></top><bottom style="thin"><color rgb="FFE2E8F0"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="3">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''

    output = BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', content_types)
        archive.writestr('_rels/.rels', root_rels)
        archive.writestr('xl/workbook.xml', workbook)
        archive.writestr('xl/_rels/workbook.xml.rels', workbook_rels)
        archive.writestr('xl/worksheets/sheet1.xml', worksheet)
        archive.writestr('xl/styles.xml', styles)
    return output.getvalue()


def _get_accessible_modul_praktikum(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    modul = get_object_or_404(ModulPraktikum.objects.select_related('matkul'), pk=pk)
    allowed = can_manage_lab_operations(pengguna)

    if pengguna and pengguna.role == ASISTEN_LAB_ROLE:
        asleb = (
            Asleb.objects.filter(nim=pengguna.nim_nik, status='aktif')
            .order_by('-diperbarui_pada', '-pk')
            .first()
        )
        allowed = bool(asleb and modul.matkul_id in get_active_asleb_matkul_ids(asleb))

    if pengguna and pengguna.role == MAHASISWA_ROLE:
        allowed = PesertaPraktikum.objects.filter(
            matkul=modul.matkul,
            aktif=True,
        ).filter(
            Q(pengguna=pengguna) | Q(nim=pengguna.nim_nik)
        ).exists()

    if not allowed:
        messages.error(request, 'Anda tidak memiliki akses ke modul praktikum ini.')
        return None

    return modul


def download_modul_praktikum(request, pk):
    modul = _get_accessible_modul_praktikum(request, pk)
    if not modul:
        return redirect('asleb:absensi_list')

    return FileResponse(
        modul.file.open('rb'),
        as_attachment=True,
        filename=modul.file.name.rsplit('/', 1)[-1],
    )


@xframe_options_sameorigin
def preview_modul_praktikum(request, pk):
    modul = _get_accessible_modul_praktikum(request, pk)
    if not modul:
        return redirect('asleb:absensi_list')

    filename = modul.file.name.rsplit('/', 1)[-1]
    content_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    response = FileResponse(
        modul.file.open('rb'),
        as_attachment=False,
        filename=filename,
        content_type=content_type,
    )
    response['Content-Disposition'] = content_disposition_header(False, filename) or f'inline; filename="{filename.replace(chr(34), "")}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def _read_modul_pdf_bytes(modul):
    if not modul.is_pdf:
        raise Http404('Preview gambar hanya tersedia untuk file PDF.')
    with modul.file.open('rb') as file_obj:
        return file_obj.read()


def _get_modul_pdf_page_count(modul):
    try:
        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(_read_modul_pdf_bytes(modul))
        return len(document)
    except Exception:
        return 0


def viewer_modul_praktikum(request, pk):
    modul = _get_accessible_modul_praktikum(request, pk)
    if not modul:
        return redirect('asleb:absensi_list')
    if not modul.is_pdf:
        return redirect('asleb:modul_preview', pk=modul.pk)

    return TemplateResponse(request, 'asleb/modul_pdf_viewer.html', {
        'modul': modul,
    })


def preview_modul_praktikum_page(request, pk, page):
    modul = _get_accessible_modul_praktikum(request, pk)
    if not modul:
        return redirect('asleb:absensi_list')

    try:
        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(_read_modul_pdf_bytes(modul))
        page_index = page - 1
        if page_index < 0 or page_index >= len(document):
            raise Http404('Halaman PDF tidak ditemukan.')
        pdf_page = document[page_index]
        bitmap = pdf_page.render(scale=2.2)
        image = bitmap.to_pil()
        output = BytesIO()
        image.save(output, format='PNG', optimize=True)
    except Http404:
        raise
    except Exception as exc:
        logger.warning('Gagal membuat preview modul %s halaman %s: %s', modul.pk, page, exc)
        raise Http404('Preview PDF tidak dapat dibuat.')

    response = HttpResponse(output.getvalue(), content_type='image/png')
    response['Cache-Control'] = 'private, max-age=300'
    return response


@require_POST
def toggle_absensi_status(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang bisa membuka atau menutup absensi.')
        return redirect('asleb:absensi_list')

    pengaturan = PengaturanAbsensiAsleb.get_solo()
    pengaturan.dibuka = not pengaturan.dibuka
    pengaturan.save(update_fields=['dibuka', 'diperbarui_pada'])

    status = 'dibuka' if pengaturan.dibuka else 'ditutup'
    messages.success(request, f'Absensi aslab berhasil {status}.')
    return redirect('asleb:absensi_list')


def get_missing_attendance_dates(asleb, schedule):
    today = timezone.localdate()
    period = asleb.periode_aktif
    matching_assignment_dates = [
        assignment.mulai_pada
        for assignment in AslabAssignment.objects.filter(
            asleb=asleb,
            status=AslabAssignment.STATUS_ACTIVE,
        ).select_related('slot__matkul')
        if matkul_matches_schedule(assignment.slot.matkul, schedule)
    ]
    start = min(matching_assignment_dates) if matching_assignment_dates else (asleb.tanggal_bergabung or today)
    if period:
        start = max(start, period.mulai)
    day_keys = [key for key, _ in JadwalPraktikum.HARI_CHOICES]
    try:
        target_weekday = day_keys.index(schedule.hari)
    except ValueError:
        return []
    cursor = start + timedelta(days=(target_weekday - start.weekday()) % 7)
    candidate_dates = []
    while cursor <= today:
        candidate_dates.append(cursor)
        cursor += timedelta(days=7)
    web_dates = set(AbsensiAsleb.objects.filter(
        asleb=asleb, jadwal=schedule, tanggal_praktikum__in=candidate_dates,
    ).values_list('tanggal_praktikum', flat=True))
    mobile_dates = set(AbsensiMasukAsleb.objects.filter(
        asleb=asleb, jadwal=schedule, tanggal_absensi__in=candidate_dates,
    ).values_list('tanggal_absensi', flat=True))
    return [value for value in candidate_dates if value not in web_dates | mobile_dates]


def manual_attendance_schedule_options(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        return JsonResponse({'detail': 'Akses ditolak.'}, status=403)

    asleb = get_object_or_404(Asleb, pk=request.GET.get('asleb'), status='aktif')
    schedules = get_asleb_schedule_queryset(
        asleb,
        statuses=[JadwalPraktikum.STATUS_DITERIMA],
    ).order_by('mata_kuliah', 'kelas', 'hari', 'waktu_mulai')
    return JsonResponse({
        'schedules': [
            {
                'id': schedule.pk,
                'label': (
                    f'{schedule.mata_kuliah} · {schedule.kelas} · '
                    f'{schedule.get_hari_display()} {schedule.waktu_mulai:%H:%M} · '
                    f'{schedule.get_display_ruangan_nama()}'
                ),
                'day': schedule.hari,
                'missing_dates': [
                    {
                        'value': value.isoformat(),
                        'label': value.strftime('%d-%m-%Y'),
                    }
                    for value in reversed(get_missing_attendance_dates(asleb, schedule))
                ],
            }
            for schedule in schedules
        ],
    })


@require_POST
@transaction.atomic
def grant_manual_attendance_permission(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat membuka izin absensi susulan.')
        return redirect('asleb:absensi_list')

    asleb = get_object_or_404(Asleb.objects.select_for_update(), pk=request.POST.get('asleb_id'), status='aktif')
    jadwal = get_object_or_404(
        JadwalPraktikum,
        pk=request.POST.get('jadwal_id'),
        status=JadwalPraktikum.STATUS_DITERIMA,
    )
    from django.utils.dateparse import parse_date

    attendance_date = parse_date(request.POST.get('tanggal_praktikum', '').strip())
    reason = request.POST.get('alasan', '').strip()
    try:
        duration_hours = int(request.POST.get('durasi_jam', '2'))
    except (TypeError, ValueError):
        duration_hours = 0

    errors = []
    if not attendance_date or attendance_date > timezone.localdate():
        errors.append('Tanggal praktikum harus valid dan tidak boleh melewati hari ini.')
    elif attendance_date.weekday() >= len(JadwalPraktikum.HARI_CHOICES) or JadwalPraktikum.HARI_CHOICES[attendance_date.weekday()][0] != jadwal.hari:
        errors.append('Tanggal yang dipilih tidak sesuai dengan hari pada jadwal praktikum.')
    if not get_asleb_matkul_for_schedule(asleb, jadwal):
        errors.append('Jadwal tersebut tidak termasuk mata kuliah yang diampu Aslab ini.')
    elif attendance_date and attendance_date not in get_missing_attendance_dates(asleb, jadwal):
        errors.append('Tanggal tersebut bukan jadwal yang terlewat atau absensinya sudah tersimpan.')
    if not reason:
        errors.append('Alasan pembukaan absensi susulan wajib diisi.')
    if duration_hours not in {1, 2, 4, 8, 12, 24}:
        errors.append('Durasi izin tidak valid.')
    if attendance_date and AbsensiAsleb.objects.filter(
        asleb=asleb,
        jadwal=jadwal,
        tanggal_praktikum=attendance_date,
    ).exists():
        errors.append('Aslab tersebut sudah memiliki absensi untuk jadwal dan tanggal yang dipilih.')
    if errors:
        for error in errors:
            messages.error(request, error)
        return redirect('asleb:absensi_list')

    now = timezone.now()
    IzinAbsensiManualAsleb.objects.filter(
        asleb=asleb,
        digunakan_pada__isnull=True,
        dibatalkan_pada__isnull=True,
        berlaku_sampai__gt=now,
    ).update(dibatalkan_pada=now)
    permission = IzinAbsensiManualAsleb.objects.create(
        asleb=asleb,
        jadwal=jadwal,
        tanggal_praktikum=attendance_date,
        berlaku_sampai=now + timedelta(hours=duration_hours),
        alasan=reason,
        dibuka_oleh=pengguna,
    )
    messages.success(
        request,
        f'Absensi susulan untuk {asleb.nama} dibuka selama {duration_hours} jam sampai '
        f'{timezone.localtime(permission.berlaku_sampai):%d %b %Y %H:%M}.',
    )
    return redirect('asleb:absensi_list')


@require_POST
def revoke_manual_attendance_permission(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat membatalkan izin absensi susulan.')
        return redirect('asleb:absensi_list')
    permission = get_object_or_404(
        IzinAbsensiManualAsleb,
        pk=pk,
        digunakan_pada__isnull=True,
        dibatalkan_pada__isnull=True,
    )
    permission.dibatalkan_pada = timezone.now()
    permission.save(update_fields=['dibatalkan_pada'])
    messages.success(request, f'Izin absensi susulan {permission.asleb.nama} dibatalkan.')
    return redirect('asleb:absensi_list')


@require_POST
@transaction.atomic
def confirm_honor_transfer(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    async_request = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    def failure(message, status=400):
        if async_request:
            return JsonResponse({'success': False, 'message': message}, status=status)
        messages.error(request, message)
        return redirect('asleb:honor_list')

    if not can_manage_lab_operations(pengguna):
        return failure('Hanya laboran yang bisa mengonfirmasi transfer honor.', 403)

    asleb_id = get_object_or_404(HonorAsleb.objects.only('asleb_id'), pk=pk).asleb_id
    Asleb.objects.select_for_update().get(pk=asleb_id)
    honor = get_object_or_404(HonorAsleb.objects.select_for_update(), pk=pk)
    if honor.batch_items.exists():
        return failure('Honor ini sudah dialokasikan dalam batch. Catat transfer melalui Batch Pembayaran.')
    from .honor_carry import carry_balance
    carry = carry_balance(honor)
    if carry['carried_hours'] or carry['deferred_hours']:
        return failure('Honor memiliki modul bawaan atau sisa jam. Gunakan Batch Pembayaran agar asal modul tercatat.')
    if not payment_eligible_honors(HonorAsleb.objects.filter(pk=honor.pk)).exists():
        return failure('Honor sedang ditahan sampai proses penggantian aslab selesai.')
    if pengguna.role == LABORAN_ROLE and honor.assigned_laboran_id != pengguna.pk:
        return failure('Tugas TF honor ini bukan milik akun laboran Anda.', 403)

    if honor.status == 'dibayar':
        if async_request:
            return JsonResponse({'success': False, 'message': 'Honor ini sudah dikonfirmasi dibayar.'}, status=409)
        messages.warning(request, 'Honor ini sudah dikonfirmasi dibayar dan tidak dapat dikonfirmasi ulang.')
        return redirect('asleb:honor_list')

    form = KonfirmasiTransferHonorForm(request.POST, request.FILES, instance=honor)

    if not form.is_valid():
        errors = '; '.join(
            str(error)
            for field_errors in form.errors.values()
            for error in field_errors
        )
        return failure(f'Konfirmasi transfer gagal. {errors}')

    honor = form.save(commit=False)
    if not honor.tanggal_transfer:
        honor.tanggal_transfer = timezone.localdate()
    honor.pic_transfer = pengguna.nama_pengguna
    honor.status = 'dibayar'
    honor.save()
    transaction.on_commit(
        lambda honor_id=honor.pk: send_honor_paid_email(honor_id),
        robust=True,
    )
    transaction.on_commit(lambda: send_honor_update(honor, event='honor.paid'))
    if async_request:
        return JsonResponse({
            'success': True,
            'message': f'Honor {honor.asleb.nama} berhasil dikonfirmasi sudah ditransfer.',
            'tanggal_transfer': honor.tanggal_transfer.strftime('%d %b %Y'),
            'pic_transfer': honor.pic_transfer,
            'bukti_transfer_url': honor.bukti_transfer.url,
        })
    messages.success(request, f'Honor {honor.asleb.nama} berhasil dikonfirmasi sudah ditransfer.')
    return redirect('asleb:honor_list')


@require_POST
def auto_assign_honor_transfers(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang bisa membagi tugas TF otomatis.')
        return redirect('asleb:honor_list')

    selected_bulan = request.POST.get('bulan', '').strip()
    with transaction.atomic():
        honor_qs = payment_eligible_honors(
            HonorAsleb.objects.select_for_update().select_related('asleb').exclude(status='dibayar')
        ).order_by('bulan', 'asleb__nama', 'pk')
        if selected_bulan:
            try:
                year, month = selected_bulan.split('-')
                honor_qs = honor_qs.filter(bulan__year=year, bulan__month=month)
            except ValueError:
                messages.error(request, 'Format bulan tidak valid.')
                return redirect('asleb:honor_list')
        assigned_count = rebalance_honor_transfers(honor_qs)

    if assigned_count:
        messages.success(request, f'{assigned_count} tugas TF honor berhasil dibagi rata otomatis ke laboran.')
    else:
        messages.info(request, 'Tidak ada honor belum dibayar yang perlu dibagi, atau belum ada akun laboran terverifikasi.')
    return redirect('asleb:honor_list')


def assign_unassigned_honor_transfers(honor_qs):
    assigned_count = 0
    for honor in payment_eligible_honors(honor_qs):
        laboran = honor.get_next_laboran_for_transfer()
        if not laboran:
            continue
        honor.assigned_laboran = laboran
        honor.save(update_fields=['assigned_laboran', 'level', 'jumlah', 'diperbarui_pada'])
        assigned_count += 1
    return assigned_count


def rebalance_honor_transfers(honor_qs):
    laboran_list = list(Pengguna.objects.filter(role=LABORAN_ROLE, is_verified=True).order_by('nama_pengguna', 'pk'))
    if not laboran_list:
        return 0

    honors_by_month = {}
    for honor in payment_eligible_honors(honor_qs):
        month_key = honor.bulan.replace(day=1)
        honors_by_month.setdefault(month_key, []).append(honor)

    changed_count = 0
    for honors in honors_by_month.values():
        for index, honor in enumerate(honors):
            target_laboran = laboran_list[index % len(laboran_list)]
            if honor.assigned_laboran_id == target_laboran.pk:
                continue
            honor.assigned_laboran = target_laboran
            honor.save(update_fields=['assigned_laboran', 'level', 'jumlah', 'diperbarui_pada'])
            changed_count += 1
    return changed_count


def cleanup_expired_surat_honor():
    today = timezone.localdate()
    for surat in SuratHonorAsleb.objects.filter(expires_at__lt=today):
        if surat.file_pdf:
            surat.file_pdf.delete(save=False)
        surat.delete()


def roman_month(month):
    numerals = {
        1: 'I',
        2: 'II',
        3: 'III',
        4: 'IV',
        5: 'V',
        6: 'VI',
        7: 'VII',
        8: 'VIII',
        9: 'IX',
        10: 'X',
        11: 'XI',
        12: 'XII',
    }
    return numerals[month]


@transaction.atomic
def sync_honor_from_absensi(absensi):
    bulan = absensi.tanggal_praktikum.replace(day=1)
    return _sync_honor_attendance(absensi.asleb, bulan)


def get_total_honor_attendance_count(asleb, bulan):
    web_absensi = AbsensiAsleb.objects.filter(
        asleb=asleb,
        tanggal_praktikum__year=bulan.year,
        tanggal_praktikum__month=bulan.month,
    )
    mobile_absensi = AbsensiMasukAsleb.objects.filter(
        asleb=asleb,
        tanggal_absensi__year=bulan.year,
        tanggal_absensi__month=bulan.month,
    )

    web_keys = set(web_absensi.exclude(jadwal__isnull=True).values_list('jadwal_id', 'tanggal_praktikum'))
    mobile_keys = set(mobile_absensi.exclude(jadwal__isnull=True).values_list('jadwal_id', 'tanggal_absensi'))
    legacy_count = web_absensi.filter(jadwal__isnull=True).count() + mobile_absensi.filter(jadwal__isnull=True).count()
    # Each submitted module counts; mobile check-in only fills sessions without a module submission.
    return web_absensi.count() + len(mobile_keys - web_keys) + mobile_absensi.filter(jadwal__isnull=True).count()


@transaction.atomic
def _sync_honor_attendance(asleb, bulan):
    # Baris Aslab selalu ada dan menjadi mutex saat rekap bulan belum terbentuk.
    asleb = Asleb.objects.select_for_update().get(pk=asleb.pk)
    honor = HonorAsleb.objects.select_for_update().filter(asleb=asleb, bulan=bulan).first()
    if honor is None:
        honor = HonorAsleb.objects.create(
            asleb=asleb,
            bulan=bulan,
            jumlah_praktikum=1,
            pic_transfer='',
            status='diproses',
        )
    # Bukti transfer mengunci nominal pembayaran yang sudah diselesaikan.
    if honor.status == 'dibayar':
        count = get_total_honor_attendance_count(asleb, bulan)
        expected = 7 * count * honor.honor_per_jam
        shortage = max(expected - honor.honor_sebelum_potongan, 0)
        HonorAsleb.objects.filter(pk=honor.pk).update(
            kekurangan_bayar=shortage,
            catatan_koreksi=(
                f'Koreksi absensi per modul: {count} modul x 7 jam; tanpa batas jam bulanan. '
                f'Honor kotor seharusnya Rp{expected:,}; tercatat Rp{honor.honor_sebelum_potongan:,}. '
                f'Kekurangan Rp{shortage:,}, belum dibayarkan.'
            ) if shortage else '',
        )
        return honor
    honor.jumlah_praktikum = 1
    honor.total_pertemuan = get_total_honor_attendance_count(asleb, bulan)
    honor.save()
    return reconcile_retrospective_honor(honor=honor)


def sync_honor_from_mobile_absensi(absensi_masuk):
    # `tanggal_absensi` adalah tanggal praktikum efektif. Untuk absensi
    # susulan nilainya berasal dari izin Laboran, bukan tanggal upload bukti.
    # Karena itu izin September yang digunakan pada Oktober tetap dibukukan
    # ke rekap honor September.
    bulan = absensi_masuk.tanggal_absensi.replace(day=1)
    return _sync_honor_attendance(absensi_masuk.asleb, bulan)
