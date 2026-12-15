from django.contrib import messages
from django.contrib.auth.hashers import check_password
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.contrib.staticfiles import finders
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.http import HttpResponse, JsonResponse
from django.urls import reverse_lazy
from django.utils.text import get_valid_filename
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView, View
import uuid
from io import BytesIO

import qrcode
from PIL import Image, ImageDraw

from apps.asleb.models import Asleb, HonorAsleb
from apps.jadwal.models import JadwalPraktikum
from apps.kalender.realtime import send_data_refresh, send_registration_status_update
from apps.core.views import PostOnlyDeleteMixin
from apps.core.permissions import LABORAN_ROLE, can_manage_lab_operations
from apps.core.emails import send_branded_email
from apps.pengguna.models import Pengguna
from apps.pengguna.cv import build_cv_pdf, has_complete_asleb_profile

from .forms import (
    KoreksiPengalamanAslebForm,
    MataKuliahAslebForm,
    AkhiriPeriodeAslebForm,
    MasaTugasAslebForm,
    PendaftaranAslebForm,
    PendaftaranAslebPublicForm,
    PublicBerkasPendaftaranForm,
    PeriodeAslebForm,
    PublicPilihMatkulForm,
    PublicTranskripForm,
    RekeningPendaftaranForm,
    decode_signature_data,
)
from .models import (
    AslabAssignment,
    KeputusanSeleksiAsleb,
    KoreksiPengalamanAsleb,
    MataKuliahAsleb,
    PendaftaranAsleb,
    PengaturanPendaftaranAsleb,
    PeriodeAsleb,
    RiwayatAsleb,
)
from .selection import (
    OVERRIDE_PHRASE, REGISTRATION_LIMIT, acceptance_limit,
    accepted_course_ids, academic_semester_from_nim,
)
from .services import (
    delete_matkul_with_related_data,
    get_asleb_experience,
    get_effective_asleb_period_count,
    get_current_period,
    get_period_registration_count,
    get_recorded_asleb_period_count,
    is_registration_open,
    end_asleb_period,
    sync_expired_asleb_periods,
    sync_regular_aslab_assignment,
    sync_asleb_person_from_registration,
)
from .utils import (
    analyze_transcript, extract_transcript_text, find_grade_for_course,
    get_public_registration_url, is_passing_grade, transcript_contains_nim,
)


WIZARD_SESSION_KEY = 'pendaftaran_asleb_wizard'


class LaboranPendaftaranRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        pengguna = getattr(request, 'current_pengguna', None)
        if not can_manage_lab_operations(pengguna):
            messages.error(request, 'Menu pendaftaran aslab hanya tersedia untuk Laboran.')
            return redirect('dashboard:home')
        return super().dispatch(request, *args, **kwargs)


def require_laboran_operation(request, message='Aksi ini hanya tersedia untuk Laboran.'):
    pengguna = getattr(request, 'current_pengguna', None)
    if can_manage_lab_operations(pengguna):
        return True
    messages.error(request, message)
    return False


class PendaftaranAslebListView(LaboranPendaftaranRequiredMixin, ListView):
    model = PendaftaranAsleb
    template_name = 'pendaftaran_asleb/pendaftaran_list.html'
    context_object_name = 'pendaftaran_list'

    def get_queryset(self):
        queryset = super().get_queryset().select_related('periode', 'matkul').order_by(
            '-periode__tahun',
            '-periode__semester',
            'matkul__nama',
            'matkul__kelas',
            '-skor_nilai',
        )
        search = self.request.GET.get('q', '').strip()
        status = self.request.GET.get('status', '').strip()

        if search:
            queryset = queryset.filter(
                Q(nama__icontains=search) |
                Q(nim__icontains=search) |
                Q(no_hp__icontains=search) |
                Q(program_studi__icontains=search) |
                Q(matkul__kode__icontains=search) |
                Q(matkul__nama__icontains=search) |
                Q(matkul__dosen__icontains=search) |
                Q(matkul__kelas__icontains=search)
            )

        if status:
            queryset = queryset.filter(status=status)

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.request.GET.get('q', '').strip()
        context['selected_status'] = self.request.GET.get('status', '').strip()
        context['status_choices'] = PendaftaranAsleb.STATUS_CHOICES
        context['public_registration_url'] = get_public_registration_url()
        current_period = get_current_period()
        context['periode_aktif'] = current_period
        context['periode_form'] = PeriodeAslebForm(instance=current_period)
        context['pendaftaran_dibuka'] = is_registration_open()
        registration_setting = PengaturanPendaftaranAsleb.get_solo()
        context['pengaturan_pendaftaran'] = registration_setting
        today = timezone.localdate()
        context['pendaftaran_dijadwalkan'] = bool(
            registration_setting.dibuka
            and today < current_period.pendaftaran_mulai
        )
        context['pendaftaran_diaktifkan'] = registration_setting.dibuka
        pengguna = getattr(self.request, 'current_pengguna', None)
        context['is_super_admin'] = bool(pengguna and pengguna.role == LABORAN_ROLE)
        context['akhiri_periode_form'] = AkhiriPeriodeAslebForm()
        context['masa_tugas_form'] = MasaTugasAslebForm(instance=current_period)
        context['masa_tugas_hari_tersisa'] = max(0, (current_period.selesai - today).days)
        context['masa_tugas_bisa_diakhiri'] = not current_period.diakhiri_pada and current_period.selesai >= today
        return context


class PendaftaranAslebDetailView(LaboranPendaftaranRequiredMixin, DetailView):
    model = PendaftaranAsleb
    template_name = 'pendaftaran_asleb/pendaftaran_detail.html'
    context_object_name = 'pendaftaran'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        correction = KoreksiPengalamanAsleb.objects.filter(nim=self.object.nim).select_related(
            'diatur_oleh'
        ).first()
        level, _ = get_asleb_experience(self.object.nim)
        period = self.object.periode or get_current_period()
        limit = acceptance_limit(self.object.nim, period)
        recorded_count = get_recorded_asleb_period_count(self.object.nim)
        context.update({
            'experience_correction': correction,
            'recorded_experience_count': recorded_count,
            'effective_experience_count': get_effective_asleb_period_count(self.object.nim),
            'experience_level': level,
            'experience_limit': limit,
            'academic_semester': academic_semester_from_nim(self.object.nim, period),
            'selection_decisions': KeputusanSeleksiAsleb.objects.filter(
                source_pendaftaran_id=self.object.pk,
            ).select_related('matkul_pilihan', 'matkul_tujuan', 'diatur_oleh'),
            'experience_form': KoreksiPengalamanAslebForm(
                instance=correction,
                initial={'jumlah_periode': recorded_count},
            ),
        })
        return context


@require_POST
@transaction.atomic
def update_asleb_experience_count(request, pk):
    if not require_laboran_operation(
        request,
        'Hanya Laboran yang dapat mengubah jumlah pengalaman Aslab.',
    ):
        return redirect('dashboard:home')

    registration = get_object_or_404(PendaftaranAsleb.objects.select_for_update(), pk=pk)
    correction = KoreksiPengalamanAsleb.objects.select_for_update().filter(
        nim=registration.nim,
    ).first()
    if request.POST.get('action') == 'reset':
        if correction:
            correction.delete()
        messages.success(request, 'Jumlah pengalaman kembali menggunakan riwayat sistem.')
        return redirect('pendaftaran_asleb:pendaftaran_detail', pk=registration.pk)

    form = KoreksiPengalamanAslebForm(request.POST, instance=correction)
    if not form.is_valid():
        messages.error(request, next(iter(form.errors.values()))[0])
        return redirect('pendaftaran_asleb:pendaftaran_detail', pk=registration.pk)

    correction = form.save(commit=False)
    correction.nim = registration.nim
    correction.diatur_oleh = request.current_pengguna
    correction.save()
    level, _ = get_asleb_experience(registration.nim)
    messages.success(
        request,
        f'Jumlah pengalaman diperbarui menjadi {correction.jumlah_periode} periode. '
        f'Level sekarang {level.title()}. Batas pendaftaran tetap {REGISTRATION_LIMIT} pilihan.',
    )
    return redirect('pendaftaran_asleb:pendaftaran_detail', pk=registration.pk)


class PendaftaranAslebCreateView(LaboranPendaftaranRequiredMixin, CreateView):
    model = PendaftaranAsleb
    form_class = PendaftaranAslebForm
    template_name = 'pendaftaran_asleb/pendaftaran_form.html'
    success_url = reverse_lazy('pendaftaran_asleb:pendaftaran_list')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['files'] = self.request.FILES or None
        return kwargs

    def form_valid(self, form):
        if form.cleaned_data['status'] in {'diterima', 'digenerate'}:
            form.add_error('status', 'Penerimaan harus melalui tombol Terima agar batas penugasan diperiksa.')
            return self.form_invalid(form)
        form.instance.periode = get_current_period()
        return super().form_valid(form)


class PendaftaranAslebUpdateView(LaboranPendaftaranRequiredMixin, UpdateView):
    model = PendaftaranAsleb
    form_class = PendaftaranAslebForm
    template_name = 'pendaftaran_asleb/pendaftaran_form.html'
    success_url = reverse_lazy('pendaftaran_asleb:pendaftaran_list')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['files'] = self.request.FILES or None
        return kwargs

    def form_valid(self, form):
        original = PendaftaranAsleb.objects.get(pk=self.object.pk)
        new_status = form.cleaned_data['status']
        if new_status in {'diterima', 'digenerate'} and original.status not in {'diterima', 'digenerate'}:
            form.add_error('status', 'Penerimaan harus melalui tombol Terima agar batas penugasan diperiksa.')
        if original.status in {'diterima', 'digenerate'} and (
            new_status != original.status
            or form.cleaned_data['matkul'].pk != original.matkul_id
            or form.cleaned_data['nim'] != original.nim
        ):
            form.add_error('status', 'Status, NIM, dan mata kuliah yang sudah diterima tidak dapat diubah melalui edit.')
        if form.errors:
            return self.form_invalid(form)
        return super().form_valid(form)


class PendaftaranAslebDeleteView(LaboranPendaftaranRequiredMixin, PostOnlyDeleteMixin, DeleteView):
    model = PendaftaranAsleb
    template_name = 'pendaftaran_asleb/pendaftaran_confirm_delete.html'
    context_object_name = 'pendaftaran'
    success_url = reverse_lazy('pendaftaran_asleb:pendaftaran_list')


class PendaftaranAslebPublicCreateView(View):
    template_name = 'pendaftaran_asleb/pendaftaran_public_form.html'

    def dispatch(self, request, *args, **kwargs):
        if not is_registration_open():
            return render(request, 'pendaftaran_asleb/pendaftaran_closed.html')

        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        if request.GET.get('reset') == '1':
            self.clear_wizard(request)
        profile_redirect = self.ensure_public_profile_ready(request)
        if profile_redirect:
            return profile_redirect
        return self.render_current_step(request)

    def ensure_public_profile_ready(self, request):
        current_pengguna = getattr(request, 'current_pengguna', None) or get_session_pengguna(request)
        if not current_pengguna:
            messages.warning(request, 'Silakan login terlebih dahulu sebelum mendaftar sebagai aslab.')
            return redirect('pengguna:login')
        if has_complete_asleb_profile(current_pengguna):
            return None
        messages.warning(request, 'Lengkapi data diri, foto, dan minimal satu pengalaman pada profil sebelum mendaftar sebagai aslab.')
        return redirect('pengguna:detail', pk=current_pengguna.pk)

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action', '')
        if action == 'reset':
            self.clear_wizard(request)
            return redirect('pendaftaran_asleb:pendaftaran_public')
        if action == 'back':
            return self.go_back(request)

        wizard = self.get_wizard(request)
        step = wizard.get('step', 'matkul')
        if step == 'matkul':
            return self.handle_matkul_step(request)
        if step == 'transkrip':
            return self.handle_transkrip_step(request)
        if step == 'berkas':
            return self.handle_berkas_step(request)
        return self.render_current_step(request)

    def get_wizard(self, request):
        current_pengguna = getattr(request, 'current_pengguna', None) or get_session_pengguna(request)
        owner_id = current_pengguna.pk if current_pengguna else None
        wizard = request.session.get(WIZARD_SESSION_KEY)
        if wizard and wizard.get('owner_pengguna_id') != owner_id:
            self.delete_temporary_transcript(wizard)
            wizard = None
        if not wizard:
            wizard = {'step': 'matkul', 'owner_pengguna_id': owner_id}
        request.session[WIZARD_SESSION_KEY] = wizard
        request.session.modified = True
        return wizard

    def clear_wizard(self, request):
        wizard = request.session.pop(WIZARD_SESSION_KEY, None)
        self.delete_temporary_transcript(wizard)
        request.session.modified = True

    @staticmethod
    def delete_temporary_transcript(wizard):
        if wizard and wizard.get('transkrip_path'):
            default_storage.delete(wizard['transkrip_path'])

    def go_back(self, request):
        wizard = self.get_wizard(request)
        if wizard.get('step') == 'berkas':
            wizard['step'] = 'transkrip'
        elif wizard.get('step') == 'transkrip':
            wizard['step'] = 'matkul'
        request.session.modified = True
        return redirect('pendaftaran_asleb:pendaftaran_public')

    def handle_matkul_step(self, request):
        current_pengguna = getattr(request, 'current_pengguna', None) or get_session_pengguna(request)
        if not current_pengguna or not has_complete_asleb_profile(current_pengguna):
            messages.warning(request, 'Lengkapi data diri, foto, dan minimal satu pengalaman pada profil sebelum mendaftar sebagai aslab.')
            if current_pengguna:
                return redirect('pengguna:detail', pk=current_pengguna.pk)
            return redirect('pengguna:login')

        if get_period_registration_count(current_pengguna.nim_nik) >= REGISTRATION_LIMIT:
            messages.warning(
                request,
                f'Batas pendaftaran adalah {REGISTRATION_LIMIT} matkul per periode.',
            )
            return redirect('pendaftaran_asleb:pendaftaran_success')

        form = PublicPilihMatkulForm(request.POST)
        if not form.is_valid():
            return self.render_current_step(request, matkul_form=form)
        if PendaftaranAsleb.objects.filter(
            nim=current_pengguna.nim_nik,
            periode=get_current_period(),
            matkul=form.cleaned_data['matkul'],
        ).exclude(status='ditolak').exists():
            form.add_error('matkul', 'Matkul ini sudah Anda ambil pada periode sekarang.')
            return self.render_current_step(request, matkul_form=form)

        wizard = self.get_wizard(request)
        old_transkrip_path = wizard.get('transkrip_path')
        if old_transkrip_path:
            default_storage.delete(old_transkrip_path)
        wizard.clear()
        wizard.update({
            'step': 'transkrip',
            'matkul_id': form.cleaned_data['matkul'].pk,
            'owner_pengguna_id': current_pengguna.pk,
        })
        request.session.modified = True
        return redirect('pendaftaran_asleb:pendaftaran_public')

    def handle_transkrip_step(self, request):
        wizard = self.get_wizard(request)
        matkul = self.get_selected_matkul(wizard)
        if not matkul:
            wizard['step'] = 'matkul'
            request.session.modified = True
            return redirect('pendaftaran_asleb:pendaftaran_public')

        current_pengguna = getattr(request, 'current_pengguna', None) or get_session_pengguna(request)
        if not current_pengguna or not has_complete_asleb_profile(current_pengguna):
            messages.warning(request, 'Profil belum lengkap. Lengkapi data diri, foto, dan pengalaman sebelum melanjutkan.')
            if current_pengguna:
                return redirect('pengguna:detail', pk=current_pengguna.pk)
            return redirect('pengguna:login')

        form = PublicTranskripForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.render_current_step(request, transkrip_form=form)

        transkrip = form.cleaned_data['transkrip']
        detected_grade, nim_matches = analyze_transcript(
            transkrip,
            matkul,
            getattr(current_pengguna, 'nim_nik', ''),
        )
        detected_grade = detected_grade or 'tidak_terbaca'
        transkrip.seek(0)
        old_transkrip_path = wizard.get('transkrip_path')
        if old_transkrip_path:
            default_storage.delete(old_transkrip_path)
        if not nim_matches:
            wizard.update({
                'step': 'transkrip',
                'transkrip_path': None,
                'transkrip_name': None,
                'nilai_transkrip': None,
                'nilai_lolos': False,
                'nim_terverifikasi': False,
            })
            request.session.modified = True
            messages.error(
                request,
                'NIM pada transkrip tidak cocok dengan NIM akun atau tidak dapat dibaca. Upload transkrip milik Anda.',
            )
            return redirect('pendaftaran_asleb:pendaftaran_public')

        safe_name = get_valid_filename(transkrip.name)
        temp_path = default_storage.save(
            f'pendaftaran_asleb/transkrip_tmp/{uuid.uuid4().hex}-{safe_name}',
            transkrip,
        )
        wizard.update({
            'step': 'berkas' if is_passing_grade(detected_grade) else 'transkrip',
            'transkrip_path': temp_path,
            'transkrip_name': safe_name,
            'nilai_transkrip': detected_grade,
            'nilai_lolos': is_passing_grade(detected_grade),
            'nim_terverifikasi': True,
        })
        request.session.modified = True
        if is_passing_grade(detected_grade):
            messages.success(request, f'Nilai {detected_grade} terbaca untuk {matkul.nama}. Anda bisa lanjut mengisi berkas.')
        else:
            messages.error(request, 'Nilai mata kuliah belum memenuhi minimal B atau tidak terbaca. Upload transkrip yang benar untuk melanjutkan.')
        return redirect('pendaftaran_asleb:pendaftaran_public')

    def handle_berkas_step(self, request):
        wizard = self.get_wizard(request)
        matkul = self.get_selected_matkul(wizard)
        if (
            not matkul
            or not wizard.get('nim_terverifikasi')
            or not wizard.get('nilai_lolos')
            or not wizard.get('transkrip_path')
        ):
            wizard['step'] = 'matkul'
            request.session.modified = True
            return redirect('pendaftaran_asleb:pendaftaran_public')

        current_pengguna = getattr(request, 'current_pengguna', None) or get_session_pengguna(request)
        if not current_pengguna or not has_complete_asleb_profile(current_pengguna):
            messages.warning(request, 'Profil belum lengkap. Lengkapi data diri, foto, dan pengalaman sebelum melanjutkan.')
            if current_pengguna:
                return redirect('pengguna:detail', pk=current_pengguna.pk)
            return redirect('pengguna:login')
        form = PublicBerkasPendaftaranForm(request.POST, request.FILES, current_pengguna=current_pengguna)
        if not form.is_valid():
            return self.render_current_step(request, berkas_form=form)

        signature_file = decode_signature_data(form.cleaned_data.get('signature_data'))
        with default_storage.open(wizard['transkrip_path'], 'rb') as transkrip_file:
            transkrip_content = ContentFile(transkrip_file.read(), name=wizard.get('transkrip_name') or 'transkrip.pdf')
        cv_content = ContentFile(build_cv_pdf(current_pengguna), name=f'cv-{current_pengguna.nim_nik}.pdf')

        period = get_current_period()
        with transaction.atomic():
            # Mengunci akun membuat pemeriksaan limit aman dari klik/request paralel.
            locked_pengguna = Pengguna.objects.select_for_update().get(pk=current_pengguna.pk)
            active_registrations = PendaftaranAsleb.objects.filter(
                nim=locked_pengguna.nim_nik,
                periode=period,
            ).exclude(status='ditolak')
            if active_registrations.count() >= REGISTRATION_LIMIT:
                self.clear_wizard(request)
                messages.error(
                    request,
                    f'Batas pendaftaran {REGISTRATION_LIMIT} matkul untuk periode ini sudah tercapai.',
                )
                return redirect('pendaftaran_asleb:pendaftaran_success')
            if active_registrations.filter(matkul=matkul).exists():
                self.clear_wizard(request)
                messages.error(request, 'Matkul ini sudah Anda ambil pada periode sekarang.')
                return redirect('pendaftaran_asleb:pendaftaran_success')

            PendaftaranAsleb.objects.create(
                nama=form.cleaned_data['nama'],
                nim=form.cleaned_data['nim'],
                no_hp=form.cleaned_data['no_hp'],
                email=form.cleaned_data.get('email', ''),
                program_studi=form.cleaned_data['program_studi'],
                semester=form.cleaned_data['semester'],
                matkul=matkul,
                periode=period,
                cv=cv_content,
                transkrip=transkrip_content,
                tanda_tangan=signature_file,
                metode_rekening=form.cleaned_data['metode_rekening'],
                rekening=form.cleaned_data['rekening'],
                nama_pemilik_rekening=form.cleaned_data['nama_pemilik_rekening'],
                nilai_transkrip=wizard['nilai_transkrip'],
                skor_nilai=PendaftaranAsleb.grade_to_score(wizard['nilai_transkrip']),
                alasan=form.cleaned_data.get('alasan', ''),
                status='diajukan',
            )
        default_storage.delete(wizard['transkrip_path'])
        request.session.pop(WIZARD_SESSION_KEY, None)
        request.session.modified = True
        messages.success(request, 'Pendaftaran aslab berhasil dikirim.')
        return redirect('pendaftaran_asleb:pendaftaran_success')

    def render_current_step(self, request, **forms):
        wizard = self.get_wizard(request)
        step = wizard.get('step', 'matkul')
        matkul = self.get_selected_matkul(wizard)
        current_pengguna = getattr(request, 'current_pengguna', None) or get_session_pengguna(request)

        context = {
            'step': step,
            'selected_matkul': matkul,
            'nilai_transkrip': wizard.get('nilai_transkrip'),
            'nilai_lolos': wizard.get('nilai_lolos'),
            'current_pengguna': current_pengguna,
            'matkul_form': forms.get('matkul_form') or PublicPilihMatkulForm(),
            'transkrip_form': forms.get('transkrip_form') or PublicTranskripForm(),
            'berkas_form': forms.get('berkas_form') or PublicBerkasPendaftaranForm(current_pengguna=current_pengguna),
        }
        if current_pengguna:
            level, _ = get_asleb_experience(current_pengguna.nim_nik)
            context['registration_level'] = level
            context['registration_limit'] = REGISTRATION_LIMIT
            context['registration_count'] = get_period_registration_count(current_pengguna.nim_nik)
        if step == 'transkrip' and not matkul:
            wizard['step'] = 'matkul'
            request.session.modified = True
            context['step'] = 'matkul'
        if step == 'berkas' and (
            not matkul
            or not wizard.get('nim_terverifikasi')
            or not wizard.get('nilai_lolos')
        ):
            wizard['step'] = 'transkrip'
            request.session.modified = True
            context['step'] = 'transkrip'
        return render(request, self.template_name, context)

    def get_selected_matkul(self, wizard):
        matkul_id = wizard.get('matkul_id')
        if not matkul_id:
            return None
        return MataKuliahAsleb.objects.filter(pk=matkul_id, aktif=True).first()


class PendaftaranAslebSuccessView(ListView):
    model = PendaftaranAsleb
    template_name = 'pendaftaran_asleb/pendaftaran_success.html'
    context_object_name = 'pendaftaran_list'

    def get_queryset(self):
        return PendaftaranAsleb.objects.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pengguna = get_session_pengguna(self.request)
        context['pendaftaran_terakhir'] = (
            PendaftaranAsleb.objects.filter(nim=pengguna.nim_nik).order_by('-pk').first()
            if pengguna else None
        )
        return context


class RekeningPendaftaranUpdateView(UpdateView):
    model = PendaftaranAsleb
    form_class = RekeningPendaftaranForm
    template_name = 'pendaftaran_asleb/rekening_form.html'
    success_url = reverse_lazy('pendaftaran_asleb:pendaftaran_success')

    def get_queryset(self):
        pengguna = get_session_pengguna(self.request)
        if not pengguna:
            return PendaftaranAsleb.objects.none()
        return PendaftaranAsleb.objects.filter(nim=pengguna.nim_nik)

    def form_valid(self, form):
        registration = form.save()
        for honor in HonorAsleb.objects.filter(asleb__nim=registration.nim).exclude(status='dibayar'):
            honor.metode_transfer = registration.metode_rekening
            honor.nomor_transfer = registration.rekening
            honor.nama_pemilik_transfer = registration.nama_pemilik_rekening
            honor.save()
        messages.success(self.request, 'Metode pembayaran honor berhasil diperbarui.')
        return redirect(self.success_url)


@require_POST
@transaction.atomic
def accept_pendaftaran(request, pk):
    if not require_laboran_operation(request, 'Hanya laboran yang dapat menerima pendaftaran aslab.'):
        return redirect('pendaftaran_asleb:pendaftaran_list')
    pendaftaran = get_object_or_404(
        PendaftaranAsleb.objects.select_for_update().select_related('matkul', 'periode'),
        pk=pk,
    )
    period = pendaftaran.periode or get_current_period()
    if pendaftaran.status != 'diajukan':
        messages.error(request, 'Hanya pendaftaran yang masih diajukan yang dapat diterima.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    Pengguna.objects.select_for_update().filter(nim_nik=pendaftaran.nim).first()
    accepted_courses = accepted_course_ids(pendaftaran.nim, period)
    if pendaftaran.matkul_id in accepted_courses:
        messages.error(request, 'Mahasiswa ini sudah diterima untuk matkul yang sama pada periode ini.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    limit = acceptance_limit(pendaftaran.nim, period)
    exceeds_limit = pendaftaran.matkul_id not in accepted_courses and len(accepted_courses) >= limit
    if exceeds_limit and request.POST.get('override_phrase', '').strip() != OVERRIDE_PHRASE:
        return redirect('pendaftaran_asleb:pendaftaran_accept_confirm', pk=pk)
    MataKuliahAsleb.objects.select_for_update().get(pk=pendaftaran.matkul_id)
    occupied_count = PendaftaranAsleb.objects.filter(
        matkul=pendaftaran.matkul,
        status__in=['diterima', 'digenerate'],
    ).filter(
        Q(periode=period) | Q(periode__isnull=True)
    ).exclude(pk=pendaftaran.pk).count()
    active_assignment_count = AslabAssignment.objects.filter(
        slot__periode=period,
        slot__matkul=pendaftaran.matkul,
        status=AslabAssignment.STATUS_ACTIVE,
    ).exclude(asleb__nim=pendaftaran.nim).count()
    if max(occupied_count, active_assignment_count) >= pendaftaran.matkul.maksimal_aslab:
        messages.error(
            request,
            f'Kuota {pendaftaran.matkul.maksimal_aslab} Aslab untuk '
            f'{pendaftaran.matkul} sudah penuh.',
        )
        return redirect('pendaftaran_asleb:pendaftaran_list')
    pendaftaran.status = 'diterima'
    pendaftaran.save(update_fields=['status', 'diperbarui_pada'])
    if exceeds_limit:
        KeputusanSeleksiAsleb.objects.create(
            nim=pendaftaran.nim, periode=period, source_pendaftaran_id=pendaftaran.pk,
            matkul_pilihan=pendaftaran.matkul, matkul_tujuan=pendaftaran.matkul,
            melewati_batas=True, diatur_oleh=request.current_pengguna,
        )
    transaction.on_commit(lambda: send_pendaftaran_status_email(pendaftaran))
    transaction.on_commit(lambda: send_registration_status_update(pendaftaran))
    transaction.on_commit(lambda: send_data_refresh(
        ('laboran',), 'registration.list.updated', ['/pendaftaran-asleb/', '/'],
        related_object_id=pendaftaran.pk, title='Status pendaftaran diperbarui',
    ))
    messages.success(request, 'Pendaftaran aslab ditandai diterima. Role akan berubah setelah proses Generate berhasil.')
    return redirect('pendaftaran_asleb:pendaftaran_list')


def confirm_accept_pendaftaran(request, pk):
    if not require_laboran_operation(request):
        return redirect('pendaftaran_asleb:pendaftaran_list')
    registration = get_object_or_404(
        PendaftaranAsleb.objects.select_related('matkul', 'periode'), pk=pk,
    )
    period = registration.periode or get_current_period()
    if request.method == 'POST':
        return accept_pendaftaran(request, pk)
    return render(request, 'pendaftaran_asleb/pendaftaran_accept_confirm.html', {
        'pendaftaran': registration,
        'accepted_count': len(accepted_course_ids(registration.nim, period)),
        'acceptance_limit': acceptance_limit(registration.nim, period),
        'academic_semester': academic_semester_from_nim(registration.nim, period),
        'override_phrase': OVERRIDE_PHRASE,
    })


@transaction.atomic
def move_pendaftaran(request, pk):
    if not require_laboran_operation(request):
        return redirect('pendaftaran_asleb:pendaftaran_list')
    registration = get_object_or_404(
        PendaftaranAsleb.objects.select_for_update().select_related('matkul', 'periode'), pk=pk,
    )
    period = registration.periode or get_current_period()
    courses = MataKuliahAsleb.objects.filter(aktif=True).exclude(pk=registration.matkul_id)
    target_id = request.POST.get('target_matkul') if request.method == 'POST' else request.GET.get('target_matkul')
    target = courses.filter(pk=target_id).first() if target_id and str(target_id).isdigit() else None
    grade = None
    if target and registration.transkrip:
        with registration.transkrip.open('rb') as transcript:
            text = extract_transcript_text(transcript)
        if transcript_contains_nim(text, registration.nim):
            grade = find_grade_for_course(text, target)
    context = {
        'pendaftaran': registration, 'courses': courses, 'target': target,
        'grade': grade, 'override_phrase': OVERRIDE_PHRASE,
        'acceptance_limit': acceptance_limit(registration.nim, period),
        'accepted_count': len(accepted_course_ids(registration.nim, period)),
    }
    if request.method != 'POST':
        return render(request, 'pendaftaran_asleb/pendaftaran_move.html', context)
    if registration.status != 'diajukan' or registration.jenis != PendaftaranAsleb.JENIS_REGULER:
        messages.error(request, 'Hanya pendaftar reguler yang belum ditugaskan dapat dipindahkan.')
    elif accepted_course_ids(registration.nim, period):
        messages.error(request, 'Pendaftar ini sudah mendapat tugas pada periode tersebut.')
    elif not target or not is_passing_grade(grade) or request.POST.get('verify_grade') != 'on':
        messages.error(request, 'Nilai matkul tujuan wajib terbukti minimal B dari transkrip dan diverifikasi Laboran.')
    elif PendaftaranAsleb.objects.filter(
        nim=registration.nim, periode=period, matkul=target,
    ).exclude(status='ditolak').exists():
        messages.error(request, 'Pendaftar sudah memiliki pilihan untuk matkul tujuan.')
    else:
        Pengguna.objects.select_for_update().filter(nim_nik=registration.nim).first()
        MataKuliahAsleb.objects.select_for_update().get(pk=target.pk)
        occupied = PendaftaranAsleb.objects.filter(
            matkul=target, periode=period, status__in=['diterima', 'digenerate'],
        ).count()
        active = AslabAssignment.objects.filter(
            slot__periode=period, slot__matkul=target,
            status=AslabAssignment.STATUS_ACTIVE,
        ).count()
        if max(occupied, active) >= target.maksimal_aslab:
            messages.error(request, 'Kuota Aslab matkul tujuan sudah penuh.')
        else:
            original = registration.matkul
            registration.matkul = target
            registration.nilai_transkrip = grade
            registration.skor_nilai = PendaftaranAsleb.grade_to_score(grade)
            registration.status = 'diterima'
            registration.save(update_fields=[
                'matkul', 'nilai_transkrip', 'skor_nilai', 'status', 'diperbarui_pada',
            ])
            KeputusanSeleksiAsleb.objects.create(
                nim=registration.nim, periode=period, source_pendaftaran_id=registration.pk,
                matkul_pilihan=original, matkul_tujuan=target, nilai_tujuan=grade,
                diatur_oleh=request.current_pengguna,
            )
            transaction.on_commit(lambda: send_pendaftaran_status_email(registration))
            transaction.on_commit(lambda: send_registration_status_update(registration))
            messages.success(request, 'Pendaftar berhasil ditempatkan pada matkul tujuan.')
            return redirect('pendaftaran_asleb:pendaftaran_detail', pk=pk)
    return render(request, 'pendaftaran_asleb/pendaftaran_move.html', context)


@require_POST
@transaction.atomic
def reject_pendaftaran(request, pk):
    if not require_laboran_operation(request, 'Hanya laboran yang dapat menolak pendaftaran aslab.'):
        return redirect('pendaftaran_asleb:pendaftaran_list')
    pendaftaran = get_object_or_404(PendaftaranAsleb.objects.select_for_update(), pk=pk)
    pendaftaran.status = 'ditolak'
    pendaftaran.save(update_fields=['status', 'diperbarui_pada'])
    transaction.on_commit(lambda: send_pendaftaran_status_email(pendaftaran))
    transaction.on_commit(lambda: send_registration_status_update(pendaftaran))
    transaction.on_commit(lambda: send_data_refresh(
        ('laboran',), 'registration.list.updated', ['/pendaftaran-asleb/', '/'],
        related_object_id=pendaftaran.pk, title='Status pendaftaran diperbarui',
    ))
    messages.warning(request, 'Pendaftaran aslab ditandai ditolak.')
    return redirect('pendaftaran_asleb:pendaftaran_list')


@require_POST
def generate_asleb(request, pk):
    if not require_laboran_operation(request, 'Hanya laboran yang dapat generate Data Aslab.'):
        return redirect('pendaftaran_asleb:pendaftaran_list')
    get_object_or_404(PendaftaranAsleb, pk=pk)
    return generate_all_accepted_asleb(request)


@require_POST
@transaction.atomic
def generate_all_accepted_asleb(request):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat melakukan generate Data Aslab.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    current_period = PeriodeAsleb.objects.select_for_update().get(pk=get_current_period().pk)
    if current_period.diakhiri_pada or current_period.selesai < timezone.localdate():
        messages.error(request, 'Generate dibatalkan karena periode Asisten Lab sudah berakhir.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    registrations = PendaftaranAsleb.objects.select_for_update().select_related('matkul', 'periode').filter(
        Q(periode=current_period) | Q(periode__isnull=True)
    )
    registration_list = list(registrations)
    if not registration_list:
        messages.warning(request, 'Tidak ada data pendaftaran yang perlu diproses.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    if any(item.status == 'diajukan' for item in registration_list):
        messages.error(request, 'Masih ada pendaftar berstatus Diajukan. Terima atau tolak seluruh pendaftar sebelum Generate.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    accepted_registrations = [item for item in registration_list if item.status in {'diterima', 'digenerate'}]
    rejected_count = sum(item.status == 'ditolak' for item in registration_list)
    for matkul_id in {item.matkul_id for item in accepted_registrations}:
        course = MataKuliahAsleb.objects.select_for_update().get(pk=matkul_id)
        candidate_nims = {
            item.nim for item in accepted_registrations if item.matkul_id == matkul_id
        }
        active_nims = set(AslabAssignment.objects.filter(
            slot__periode=current_period,
            slot__matkul_id=matkul_id,
            status=AslabAssignment.STATUS_ACTIVE,
        ).values_list('asleb__nim', flat=True))
        if len(candidate_nims | active_nims) > course.maksimal_aslab:
            messages.error(
                request,
                f'Generate dibatalkan: {course} memiliki lebih dari '
                f'{course.maksimal_aslab} Aslab yang diterima.',
            )
            return redirect('pendaftaran_asleb:pendaftaran_list')
    for pendaftaran in accepted_registrations:
        period = pendaftaran.periode or current_period
        RiwayatAsleb.objects.update_or_create(
            nim=pendaftaran.nim,
            periode=period,
            matkul=pendaftaran.matkul,
            defaults={
                'nama': pendaftaran.nama,
                'email': pendaftaran.email,
                'metode_rekening': pendaftaran.metode_rekening,
                'rekening': pendaftaran.rekening,
                'nama_pemilik_rekening': pendaftaran.nama_pemilik_rekening or pendaftaran.nama,
                'source_pendaftaran_id': pendaftaran.pk,
            },
        )
        create_or_update_asleb_from_pendaftaran(pendaftaran)
        pendaftaran.status = 'digenerate'
        transaction.on_commit(lambda item=pendaftaran: send_pendaftaran_status_email(item))
        transaction.on_commit(lambda item=pendaftaran: send_registration_status_update(item))

    registrations.delete()
    transaction.on_commit(lambda: send_data_refresh(
        ('laboran',), 'registration.generated', ['/pendaftaran-asleb/', '/asleb/', '/'],
        title='Data Asisten Lab berhasil digenerate',
    ))
    messages.success(
        request,
        f'Generate selesai: {len(accepted_registrations)} pendaftar masuk Data Aslab dan '
        f'{rejected_count} pendaftar ditolak dibersihkan dari tabel pendaftaran.',
    )
    return redirect('asleb:asleb_list' if accepted_registrations else 'pendaftaran_asleb:pendaftaran_list')


@require_POST
@transaction.atomic
def toggle_pendaftaran_status(request):
    if not require_laboran_operation(request, 'Hanya laboran yang dapat membuka atau menutup pendaftaran aslab.'):
        return redirect('pendaftaran_asleb:pendaftaran_list')
    pengaturan = PengaturanPendaftaranAsleb.get_solo()
    current_period = get_current_period()
    period_can_be_closed = not current_period.diakhiri_pada and current_period.selesai >= timezone.localdate()
    if pengaturan.dibuka and period_can_be_closed:
        pengaturan.dibuka = False
    else:
        today = timezone.localdate()
        if current_period.pendaftaran_selesai < today:
            messages.error(
                request,
                'Jadwal pendaftaran sudah berakhir. Isi tanggal mulai dan tanggal selesai, '
                'lalu tekan Simpan Jadwal Otomatis.',
            )
            return redirect('pendaftaran_asleb:pendaftaran_list')
        pengaturan.dibuka = True
    pengaturan.save(update_fields=['dibuka', 'diperbarui_pada'])

    actually_open = is_registration_open()
    if pengaturan.dibuka and not actually_open:
        pengaturan.dibuka = False
        pengaturan.save(update_fields=['dibuka', 'diperbarui_pada'])
        messages.error(request, 'Pendaftaran gagal dibuka karena rentang periode tidak valid. Atur masa tugas terlebih dahulu.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    status = 'dibuka sampai batas tanggal pendaftaran' if actually_open else 'ditutup'
    notified_count = notify_pendaftaran_dibuka() if actually_open else 0

    if notified_count:
        messages.success(request, f'Pendaftaran aslab berhasil {status}. Notifikasi email dikirim ke {notified_count} akun.')
    else:
        messages.success(request, f'Pendaftaran aslab berhasil {status}.')
    return redirect('pendaftaran_asleb:pendaftaran_list')


def get_session_pengguna(request):
    pengguna_id = request.session.get('pengguna_id')
    if not pengguna_id:
        return None

    return Pengguna.objects.filter(pk=pengguna_id).first()


def notify_pendaftaran_dibuka():
    recipients = list(
        Pengguna.objects.filter(
            role='mahasiswa',
            is_verified=True,
        ).exclude(email='').values_list('email', flat=True).distinct()
    )

    if not recipients:
        return 0

    registration_url = get_public_registration_url()
    sent_count = 0

    for email in recipients:
        text_body = (
            'Pendaftaran asisten laboratorium sudah dibuka.\n\n'
            f'Silakan daftar melalui link berikut:\n{registration_url}\n\n'
            'Jika Anda membuka link dalam kondisi sudah login, nama dan NIM akan otomatis terisi dari akun.'
        )
        current_period = get_current_period()
        sent = send_branded_email(
            subject='Pendaftaran Aslab Project Laboran Dibuka',
            recipients=[email],
            text_body=text_body,
            title='Pendaftaran aslab dibuka',
            greeting='Halo Mahasiswa,',
            intro='Pendaftaran asisten laboratorium LabHub sudah dibuka. Lengkapi profil dan pengalaman, lalu siapkan transkrip sebelum memilih mata kuliah.',
            details=[
                {'label': 'Periode', 'value': current_period.nama},
                {'label': 'Batas pendaftaran', 'value': f'{current_period.pendaftaran_selesai:%d %b %Y}'},
                {'label': 'Persyaratan', 'value': 'Profil dan pengalaman lengkap, transkrip sesuai NIM, dan nilai minimal B'},
            ],
            action_url=registration_url,
            action_label='Daftar Sebagai Aslab',
            note='Setiap mahasiswa dapat memilih maksimal 3 matkul dalam satu periode.',
            fail_silently=True,
        )
        sent_count += sent

    return sent_count


def registration_qr(request):
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=10,
        border=4,
    )
    qr.add_data(get_public_registration_url())
    qr.make(fit=True)
    image = qr.make_image(fill_color='#006d6f', back_color='white').convert('RGBA')

    logo_path = finders.find('core/img/labhub-logo.png')
    if logo_path:
        logo = Image.open(logo_path).convert('RGBA')
        plate_size = max(72, image.width // 5)
        logo_size = int(plate_size * 0.82)
        logo.thumbnail((logo_size, logo_size), Image.Resampling.LANCZOS)

        plate = Image.new('RGBA', (plate_size, plate_size), (255, 255, 255, 0))
        draw = ImageDraw.Draw(plate)
        draw.rounded_rectangle(
            (1, 1, plate_size - 2, plate_size - 2),
            radius=plate_size // 4,
            fill='#0f1f38',
            outline='#5eead4',
            width=max(2, plate_size // 28),
        )
        logo_position = (
            (plate_size - logo.width) // 2,
            (plate_size - logo.height) // 2,
        )
        plate.alpha_composite(logo, logo_position)
        image.alpha_composite(
            plate,
            ((image.width - plate_size) // 2, (image.height - plate_size) // 2),
        )

    output = BytesIO()
    image.save(output, format='PNG')
    response = HttpResponse(output.getvalue(), content_type='image/png')
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


def send_pendaftaran_status_email(pendaftaran):
    status_meta = {
        'diterima': (
            'Pendaftaran Aslab Diterima',
            'Selamat, pendaftaran Anda diterima',
            'Pengajuan Anda telah lolos seleksi dan akan diproses menjadi data Asisten Laboratorium.',
            'Diterima',
        ),
        'ditolak': (
            'Pendaftaran Aslab Ditolak',
            'Pendaftaran Anda belum diterima',
            'Pengajuan Anda belum dapat diterima pada periode ini. Anda tetap dapat mencoba kembali pada periode berikutnya.',
            'Ditolak',
        ),
        'digenerate': (
            'Akun Asisten Laboratorium Aktif',
            'Data Aslab Anda sudah aktif',
            'Data Anda telah masuk ke Data Aslab dan akses Asisten Laboratorium sudah tersedia.',
            'Aktif',
        ),
    }
    meta = status_meta.get(pendaftaran.status)
    if not meta or not pendaftaran.email:
        return 0
    subject, title, intro, highlight = meta
    portal_url = settings.PUBLIC_ACCESS_BASE_URL.rstrip('/') + '/'
    return send_branded_email(
        subject=subject,
        recipients=[pendaftaran.email],
        text_body=(
            f'{intro}\n\nMata kuliah: {pendaftaran.matkul}\n'
            f'Status: {pendaftaran.get_status_display()}\n\nBuka LabHub: {portal_url}'
        ),
        title=title,
        greeting=f'Halo {pendaftaran.nama},',
        intro=intro,
        details=[
            {'label': 'Mata kuliah', 'value': str(pendaftaran.matkul)},
            {'label': 'Periode', 'value': pendaftaran.periode.nama if pendaftaran.periode else '-'},
            {'label': 'Status', 'value': pendaftaran.get_status_display()},
        ],
        action_url=portal_url,
        action_label='Buka LabHub',
        highlight=highlight,
        fail_silently=True,
    )


def create_or_update_asleb_from_pendaftaran(pendaftaran):
    period = pendaftaran.periode or get_current_period()
    asleb = sync_asleb_person_from_registration(
        pendaftaran,
        period=period,
    )
    sync_regular_aslab_assignment(pendaftaran, asleb, period)
    promote_pengguna_to_asisten_lab(pendaftaran)


def promote_pengguna_to_asisten_lab(pendaftaran):
    Pengguna.objects.filter(
        nim_nik=pendaftaran.nim,
        role='mahasiswa',
    ).update(role='asisten_lab')


@require_POST
def update_periode_schedule(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat mengatur jadwal pendaftaran.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    period = get_object_or_404(PeriodeAsleb, pk=pk)
    form = PeriodeAslebForm(request.POST, instance=period)
    if form.is_valid():
        period = form.save()
        today = timezone.localdate()
        setting = PengaturanPendaftaranAsleb.get_solo()
        PengaturanPendaftaranAsleb.objects.filter(pk=setting.pk).update(
            dibuka=period.pendaftaran_selesai >= today,
            diperbarui_pada=timezone.now(),
        )
        if period.pendaftaran_mulai > today:
            status = f'dijadwalkan mulai {period.pendaftaran_mulai:%d-%m-%Y}'
        elif period.pendaftaran_selesai >= today:
            status = f'dibuka sampai {period.pendaftaran_selesai:%d-%m-%Y}'
        else:
            status = 'ditutup karena jadwal telah berakhir'
        messages.success(request, f'Jadwal pendaftaran periode {period.nama} berhasil diperbarui dan {status}.')
    else:
        messages.error(request, 'Jadwal periode tidak valid. Pastikan tanggal berada dalam periode enam bulan.')
    return redirect('pendaftaran_asleb:pendaftaran_list')


@require_POST
def update_period_dates(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat mengubah masa tugas Asisten Lab.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    period = get_object_or_404(PeriodeAsleb, pk=pk)
    form = MasaTugasAslebForm(request.POST, instance=period)
    if not form.is_valid():
        messages.error(request, 'Rentang masa tugas tidak valid. Pastikan tanggal akhir setelah tanggal mulai.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    period = form.save()
    inactive_count, demoted_count = sync_expired_asleb_periods()
    messages.success(
        request,
        f'Masa tugas berhasil diatur: {period.mulai:%d-%m-%Y} sampai {period.selesai:%d-%m-%Y}. '
        f'{inactive_count} data Aslab dinonaktifkan dan {demoted_count} akun dikembalikan menjadi Mahasiswa.',
    )
    return redirect('pendaftaran_asleb:pendaftaran_list')


@require_POST
def end_period_manually(request, pk):
    pengguna = getattr(request, 'current_pengguna', None)
    if not can_manage_lab_operations(pengguna):
        messages.error(request, 'Hanya laboran yang dapat mengakhiri periode Asisten Lab.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    period = get_object_or_404(PeriodeAsleb, pk=pk)
    form = AkhiriPeriodeAslebForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Konfirmasi dan password wajib diisi untuk mengakhiri periode.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    if not check_password(form.cleaned_data['password'], pengguna.password):
        messages.error(request, 'Password Laboran tidak sesuai. Periode tidak diakhiri.')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    if period.selesai < timezone.localdate() or period.diakhiri_pada:
        messages.warning(request, 'Periode ini sudah berakhir.')
        return redirect('pendaftaran_asleb:pendaftaran_list')

    try:
        inactive_count, demoted_count = end_asleb_period(period, pengguna)
    except (OSError, ValueError) as exc:
        messages.error(request, f'Periode belum diakhiri. Sertifikat belum siap: {exc}')
        return redirect('pendaftaran_asleb:pendaftaran_list')
    messages.success(
        request,
        f'Periode {period.nama} berhasil diakhiri. {inactive_count} data Aslab dinonaktifkan '
        f'dan {demoted_count} akun dikembalikan menjadi Mahasiswa.',
    )
    return redirect('pendaftaran_asleb:pendaftaran_list')


class MataKuliahAslebListView(LaboranPendaftaranRequiredMixin, ListView):
    model = MataKuliahAsleb
    template_name = 'pendaftaran_asleb/matkul_list.html'
    context_object_name = 'matkul_list'

    def get_queryset(self):
        current_period = get_current_period()
        queryset = super().get_queryset().annotate(
            accepted_count=Count(
                'pendaftaran',
                filter=(
                    Q(pendaftaran__status__in=['diterima', 'digenerate'])
                    & (Q(pendaftaran__periode=current_period) | Q(pendaftaran__periode__isnull=True))
                ),
                distinct=True,
            ),
            assigned_count=Count(
                'aslab_slots__assignments',
                filter=(
                    Q(aslab_slots__periode=current_period)
                    & Q(aslab_slots__assignments__status=AslabAssignment.STATUS_ACTIVE)
                ),
                distinct=True,
            ),
        )
        for course in queryset:
            course.aslab_terisi = max(course.accepted_count, course.assigned_count)
        return queryset


class MataKuliahAslebStatusView(LaboranPendaftaranRequiredMixin, View):
    def post(self, request, pk):
        value = request.POST.get('aktif')
        if value not in ('0', '1'):
            return JsonResponse({'error': 'Status tidak valid.'}, status=400)
        matkul = get_object_or_404(MataKuliahAsleb, pk=pk)
        matkul.aktif = value == '1'
        matkul.save(update_fields=['aktif'])
        return JsonResponse({'aktif': matkul.aktif})


class MataKuliahAslebCreateView(LaboranPendaftaranRequiredMixin, CreateView):
    model = MataKuliahAsleb
    form_class = MataKuliahAslebForm
    template_name = 'pendaftaran_asleb/matkul_form.html'
    success_url = reverse_lazy('pendaftaran_asleb:matkul_list')

    def form_valid(self, form):
        form.instance.kapasitas_diatur_oleh = self.request.current_pengguna
        form.instance.kapasitas_diatur_pada = timezone.now()
        return super().form_valid(form)


class MataKuliahAslebUpdateView(LaboranPendaftaranRequiredMixin, UpdateView):
    model = MataKuliahAsleb
    form_class = MataKuliahAslebForm
    template_name = 'pendaftaran_asleb/matkul_form.html'
    success_url = reverse_lazy('pendaftaran_asleb:matkul_list')

    def form_valid(self, form):
        old_label = str(MataKuliahAsleb.objects.get(pk=form.instance.pk))
        if 'maksimal_aslab' in form.changed_data:
            form.instance.kapasitas_diatur_oleh = self.request.current_pengguna
            form.instance.kapasitas_diatur_pada = timezone.now()
        with transaction.atomic():
            response = super().form_valid(form)
            new_label = str(self.object)
            if old_label != new_label:
                updated = JadwalPraktikum.objects.filter(mata_kuliah=old_label).update(
                    mata_kuliah=new_label,
                    kelas=self.object.kelas,
                    pengampu=self.object.dosen,
                    diperbarui_pada=timezone.now(),
                )
                if updated:
                    transaction.on_commit(lambda: send_data_refresh(
                        ('laboran', 'asisten_lab', 'mahasiswa'),
                        'schedule.course_updated',
                        ['/jadwal/', '/kalender/', '/'],
                        related_object_id=self.object.pk,
                    ))
        return response


class MataKuliahAslebDeleteView(LaboranPendaftaranRequiredMixin, PostOnlyDeleteMixin, DeleteView):
    model = MataKuliahAsleb
    template_name = 'pendaftaran_asleb/matkul_confirm_delete.html'
    context_object_name = 'matkul'
    success_url = reverse_lazy('pendaftaran_asleb:matkul_list')

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        matkul_label = str(self.object)
        delete_matkul_with_related_data(self.object)
        messages.success(
            request,
            f'{matkul_label} beserta data terkait berhasil dihapus.',
        )
        return redirect(self.success_url)
