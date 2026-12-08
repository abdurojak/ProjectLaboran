from django.contrib import messages
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.core.permissions import can_manage_lab_operations, is_admin
from apps.ruangan.models import RuanganLab

from .forms import NomorSertifikatPeriodeForm, PenandaTanganJurusanForm, TandaTanganKepalaLabForm, TemplateSertifikatAslebForm
from .models import PenandaTanganJurusan, PeriodeAsleb, RiwayatAsleb, SertifikatAsleb, TemplateSertifikatAsleb
from .certificate_markup import TOKENS, academic_period_labels
from .sertifikat import certificate_chair, issue_sertificates_for_period, preview_certificate_entries, preview_certificate_number, render_sertifikat, render_sertifikat_batch


def _laboran(request):
    return can_manage_lab_operations(getattr(request, 'current_pengguna', None))


def _signature_manager(request):
    pengguna = getattr(request, 'current_pengguna', None)
    return can_manage_lab_operations(pengguna) or is_admin(pengguna)


def certificate_templates(request):
    return _certificate_templates_page(request)


def _certificate_templates_page(request, form=None, draft_override=None):
    if not _signature_manager(request):
        return HttpResponseForbidden('Hanya laboran atau admin yang dapat mengelola tanda tangan sertifikat.')
    current = TemplateSertifikatAsleb.objects.filter(disetujui_pada__isnull=False, aktif=True).order_by('-disetujui_pada', '-pk').first()
    selected_period = (PeriodeAsleb.objects.filter(pk=request.GET.get('period')).first()
                       if request.GET.get('period', '').isdigit() else None) or PeriodeAsleb.get_for_date()
    tahun_akademik, semester_akademik = academic_period_labels(selected_period)
    draft = draft_override
    if request.GET.get('edit', '').isdigit():
        draft = TemplateSertifikatAsleb.objects.filter(pk=request.GET['edit'], disetujui_pada__isnull=True).first()
    copied = None
    if not draft and request.GET.get('copy', '').isdigit():
        copied = TemplateSertifikatAsleb.objects.filter(pk=request.GET['copy']).first()
    if form is None:
        form = TemplateSertifikatAslebForm(instance=draft) if draft else TemplateSertifikatAslebForm()
    if copied and not form.is_bound:
        for field in ('nama', 'judul', 'pengantar', 'keterangan'):
            value = getattr(copied, field)
            form.fields[field].initial = value
        from .certificate_markup import DEFAULT_CSS, DEFAULT_HTML, combine_certificate_code
        form.fields['kode_template'].initial = combine_certificate_code(
            copied.markup_html or DEFAULT_HTML, copied.stylesheet_css or DEFAULT_CSS,
        )
        form.fields['nama'].initial = f'{copied.nama} - salinan'
    chair = PenandaTanganJurusan.objects.filter(pk=1).first()
    signature_only = is_admin(request.current_pengguna)
    labs = (RuanganLab.objects.all() if signature_only else
            RuanganLab.objects.filter(laboran_akun=request.current_pengguna, aktif=True).distinct())
    templates = list(TemplateSertifikatAsleb.objects.all())
    from .certificate_markup import combine_certificate_code
    for template in templates:
        if not template.disetujui_pada:
            template.editor_code = combine_certificate_code(template.markup_html, template.stylesheet_css)
    return render(request, 'pendaftaran_asleb/certificate_templates.html', {
        'signature_only': signature_only,
        'form': form,
        'chair': chair,
        'chair_form': PenandaTanganJurusanForm(instance=chair),
        'chair_title': certificate_chair(current)[0] if current else 'Ketua Jurusan Teknik Informatika',
        'chair_name': certificate_chair(current)[1] if current else '',
        'chair_complete': bool(chair and chair.nama and chair.tanda_tangan),
        'editing_draft': draft,
        'copying_template': copied,
        'labs': labs,
        'templates': templates,
        'current_template': current,
        'selected_period': selected_period,
        'tahun_akademik': tahun_akademik,
        'semester_akademik': semester_akademik,
        'placeholder_tokens': sorted(TOKENS),
        'periods': PeriodeAsleb.objects.all()[:20],
        'number_form': NomorSertifikatPeriodeForm(instance=selected_period),
        'period_has_certificates': SertifikatAsleb.objects.filter(periode=selected_period).exists(),
        'sample_records': RiwayatAsleb.objects.filter(
            matkul__laboratorium__isnull=False,
        ).select_related('periode', 'matkul__laboratorium').order_by('-periode__tahun', '-periode__semester', 'nama')[:100],
        'completed_periods': PeriodeAsleb.objects.filter(selesai__lt=timezone.localdate()).order_by('-tahun', '-semester')[:20],
        'issued': (SertifikatAsleb.objects.all() if signature_only else
                   SertifikatAsleb.objects.filter(laboratorium__laboran_akun=request.current_pengguna)).select_related('periode').distinct().order_by('-dibuat_pada')[:50],
    })


@require_POST
def certificate_chair_update(request):
    if not _signature_manager(request):
        return HttpResponseForbidden('Hanya laboran atau admin yang dapat mengelola Ketua Jurusan.')
    chair, _ = PenandaTanganJurusan.objects.get_or_create(pk=1)
    old_signature = chair.tanda_tangan.name
    form = PenandaTanganJurusanForm(request.POST, request.FILES, instance=chair)
    if form.is_valid():
        form.save()
        if old_signature and old_signature != chair.tanda_tangan.name and not TemplateSertifikatAsleb.objects.filter(tanda_tangan_kiri=old_signature).exists():
            transaction.on_commit(lambda name=old_signature: default_storage.delete(name))
        messages.success(request, 'Data Ketua Jurusan tersimpan untuk semua sertifikat berikutnya.')
    else:
        messages.error(request, '; '.join(f'{field}: {", ".join(errors)}' for field, errors in form.errors.items()))
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
def certificate_head_update(request, pk):
    if not _signature_manager(request):
        return HttpResponseForbidden('Hanya laboran atau admin yang dapat mengelola tanda tangan kepala lab.')
    labs = RuanganLab.objects.all() if is_admin(request.current_pengguna) else RuanganLab.objects.filter(
        laboran_akun=request.current_pengguna,
    )
    lab = get_object_or_404(labs, pk=pk)
    old_signature = lab.tanda_tangan_kepala_lab.name
    form = TandaTanganKepalaLabForm(request.POST, request.FILES, instance=lab)
    if form.is_valid():
        form.save()
        if old_signature and old_signature != lab.tanda_tangan_kepala_lab.name:
            transaction.on_commit(lambda name=old_signature: default_storage.delete(name))
        messages.success(request, f'Tanda tangan kepala {lab.nama} tersimpan.')
    else:
        messages.error(request, '; '.join(f'{field}: {", ".join(errors)}' for field, errors in form.errors.items()))
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
def certificate_period_number_update(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat mengatur nomor sertifikat.')
    period = get_object_or_404(PeriodeAsleb, pk=pk)
    if SertifikatAsleb.objects.filter(periode=period).exists():
        messages.error(request, 'Nomor periode tidak dapat diubah setelah ada sertifikat terbit.')
    else:
        form = NomorSertifikatPeriodeForm(request.POST, instance=period)
        if form.is_valid():
            form.save()
            messages.success(request, 'Format nomor sertifikat periode tersimpan.')
        else:
            messages.error(request, '; '.join(f'{field}: {", ".join(errors)}' for field, errors in form.errors.items()))
    return redirect(f'{reverse("pendaftaran_asleb:certificate_templates")}?period={period.pk}')


@require_POST
def certificate_template_create(request):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat membuat template sertifikat.')
    form = TemplateSertifikatAslebForm(request.POST, request.FILES)
    if form.is_valid():
        template = form.save(commit=False)
        template.dibuat_oleh = request.current_pengguna
        template.save()
        messages.success(request, 'Template disimpan sebagai draf. Tinjau PDF sebelum menyetujuinya.')
    else:
        messages.error(request, '; '.join(f'{field}: {", ".join(errors)}' for field, errors in form.errors.items()))
        return _certificate_templates_page(request, form=form)
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
def certificate_template_update(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat mengubah template sertifikat.')
    draft = get_object_or_404(TemplateSertifikatAsleb, pk=pk, disetujui_pada__isnull=True)
    form = TemplateSertifikatAslebForm(request.POST, request.FILES, instance=draft)
    if form.is_valid():
        template = form.save(commit=False)
        template.ditinjau_pada = None
        template.save()
        messages.success(request, 'Draf diperbarui. Tinjau ulang PDF sebelum menyetujuinya.')
    else:
        messages.error(request, '; '.join(f'{field}: {", ".join(errors)}' for field, errors in form.errors.items()))
        return _certificate_templates_page(request, form=form, draft_override=draft)
    return redirect(f'{reverse("pendaftaran_asleb:certificate_templates")}?edit={draft.pk}')


@require_POST
def certificate_template_code_update(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat mengubah template sertifikat.')
    draft = get_object_or_404(TemplateSertifikatAsleb, pk=pk, disetujui_pada__isnull=True)
    from .certificate_markup import split_certificate_code, validate_certificate_markup
    try:
        html, css = split_certificate_code(request.POST.get('kode_template', ''))
        if len(html) > 30000 or len(css) > 20000:
            raise ValueError('Template terlalu panjang.')
        validate_certificate_markup(html, css)
        if '{{background_sertifikat}}' in html and not draft.latar:
            raise ValueError('Unggah gambar latar di editor template sebelum memakai placeholder background_sertifikat.')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        draft.markup_html = html
        draft.stylesheet_css = css
        draft.ditinjau_pada = None
        draft.save(update_fields=['markup_html', 'stylesheet_css', 'ditinjau_pada'])
        messages.success(request, 'Kode draf diperbarui. Tinjau ulang PDF sebelum menyetujuinya.')
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
def certificate_template_delete(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat menghapus draf sertifikat.')
    draft = get_object_or_404(TemplateSertifikatAsleb, pk=pk, disetujui_pada__isnull=True)
    if SertifikatAsleb.objects.filter(template=draft).exists():
        messages.error(request, 'Draf tidak dapat dihapus karena sudah dipakai sertifikat terbit.')
        return redirect('pendaftaran_asleb:certificate_templates')
    image_names = {field.name for field in (draft.latar, draft.tanda_tangan_kiri, draft.tanda_tangan) if field.name}
    try:
        with transaction.atomic():
            draft.delete()
            unused_images = [name for name in image_names if not TemplateSertifikatAsleb.objects.filter(
                Q(latar=name) | Q(tanda_tangan_kiri=name) | Q(tanda_tangan=name),
            ).exists()]
            def delete_unused_images():
                for name in unused_images:
                    default_storage.delete(name)

            transaction.on_commit(delete_unused_images)
    except ProtectedError:
        messages.error(request, 'Draf tidak dapat dihapus karena masih dipakai sertifikat terbit.')
    else:
        messages.success(request, 'Draf sertifikat dihapus.')
    return redirect('pendaftaran_asleb:certificate_templates')


def certificate_template_preview(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat meninjau sertifikat.')
    template = get_object_or_404(TemplateSertifikatAsleb, pk=pk)
    if request.GET.get('all') == '1':
        period_id = request.GET.get('period', '')
        if not period_id.isdigit():
            return HttpResponse('Periode tidak valid.', status=400, content_type='text/plain')
        period = get_object_or_404(PeriodeAsleb, pk=period_id)
        try:
            entries = preview_certificate_entries(period)
            if not entries:
                return HttpResponse('Belum ada asleb untuk periode yang dipilih.', status=404, content_type='text/plain')
            pdf = render_sertifikat_batch(template, (
                {
                    'nama': entry['nama'], 'nim': entry['nim'], 'periode': period,
                    'mata_kuliah': entry['matkul'], 'laboratorium': entry['lab'], 'nomor': number,
                }
                for entry, number in entries
            ), preview=True)
        except (OSError, ValueError) as exc:
            return HttpResponse(f'Pratinjau tidak dapat dibuat: {exc}', status=400, content_type='text/plain')
        if not template.ditinjau_pada:
            template.ditinjau_pada = timezone.now()
            template.save(update_fields=['ditinjau_pada'])
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = 'inline; filename="pratinjau-semua-sertifikat.pdf"'
        response['Cache-Control'] = 'private, no-store'
        return response
    record = None
    if request.GET.get('record'):
        record = get_object_or_404(
            RiwayatAsleb.objects.select_related('periode', 'matkul__laboratorium'), pk=request.GET['record'],
        )
    else:
        record = RiwayatAsleb.objects.select_related('periode', 'matkul__laboratorium').first()
    if record:
        lab = record.matkul.laboratorium
        courses = list(RiwayatAsleb.objects.filter(nim=record.nim, periode=record.periode,
                                                    matkul__laboratorium=lab)
                       .order_by('matkul__nama').values_list('matkul__nama', flat=True).distinct())
        nama, nim, periode = record.nama, record.nim, record.periode
        nomor = preview_certificate_number(periode, nim, lab.pk)
    else:
        lab = RuanganLab.objects.filter(laboran_akun=request.current_pengguna, aktif=True,
                                        tanda_tangan_kepala_lab__gt='').first()
        periode = PeriodeAsleb.get_for_date()
        nama, nim, courses = 'Contoh Nama Aslab', '000000000000', ['Contoh Mata Kuliah']
        nomor = 'CONTOH'
    try:
        pdf = render_sertifikat(template, nama=nama, nim=nim, periode=periode,
                                mata_kuliah=courses, laboratorium=lab, nomor=nomor or 'BELUM TERSEDIA',
                                preview=True)
    except (OSError, ValueError) as exc:
        return HttpResponse(f'Pratinjau tidak dapat dibuat: {exc}', status=400, content_type='text/plain')
    if not template.ditinjau_pada:
        template.ditinjau_pada = timezone.now()
        template.save(update_fields=['ditinjau_pada'])
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = 'inline; filename="pratinjau-sertifikat.pdf"'
    response['Cache-Control'] = 'private, no-store'
    return response


@require_POST
@transaction.atomic
def certificate_template_approve(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat menyetujui template.')
    template = get_object_or_404(TemplateSertifikatAsleb, pk=pk)
    _, chair_name, chair_signature = certificate_chair(template)
    if not chair_name or not chair_signature:
        messages.error(request, 'Nama dan tanda tangan kiri wajib diisi pada template baru.')
    elif not template.ditinjau_pada and not template.disetujui_pada:
        messages.error(request, 'Buka pratinjau PDF terlebih dahulu.')
    elif not template.aktif or not template.disetujui_pada:
        TemplateSertifikatAsleb.objects.filter(disetujui_pada__isnull=False, aktif=True).exclude(pk=template.pk).update(aktif=False)
        if not template.disetujui_pada:
            template.disetujui_pada = timezone.now()
        template.aktif = True
        template.save(update_fields=['disetujui_pada', 'aktif'])
        messages.success(request, 'Template aktif untuk sertifikat berikutnya. Sertifikat lama tidak berubah.')
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
@transaction.atomic
def certificate_template_deactivate(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat membatalkan template aktif.')
    template = get_object_or_404(TemplateSertifikatAsleb.objects.select_for_update(), pk=pk,
                                 disetujui_pada__isnull=False, aktif=True)
    latest = TemplateSertifikatAsleb.objects.filter(disetujui_pada__isnull=False, aktif=True).order_by('-disetujui_pada', '-pk').first()
    if latest.pk != template.pk:
        return HttpResponseForbidden('Hanya template yang sedang aktif yang dapat dibatalkan.')
    template.aktif = False
    template.save(update_fields=['aktif'])
    messages.success(request, 'Template dinonaktifkan. Penerbitan sertifikat baru berhenti sampai template diaktifkan kembali atau draf lain disetujui.')
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
def certificate_issue_completed(request, pk):
    if not _laboran(request):
        return HttpResponseForbidden('Hanya laboran yang dapat menerbitkan sertifikat.')
    period = get_object_or_404(PeriodeAsleb, pk=pk)
    if period.selesai >= timezone.localdate() and not period.diakhiri_pada:
        messages.error(request, 'Periode belum selesai.')
    else:
        try:
            count = issue_sertificates_for_period(period)
        except (OSError, ValueError) as exc:
            messages.error(request, f'Penerbitan gagal: {exc}')
        else:
            messages.success(request, f'{count} sertifikat baru diterbitkan. Sertifikat yang sudah ada tetap digunakan.')
    return redirect('pendaftaran_asleb:certificate_templates')


@require_POST
def certificate_email_retry(request, pk):
    if not _signature_manager(request):
        return HttpResponseForbidden('Hanya laboran atau admin yang dapat mengirim sertifikat.')
    certificates = SertifikatAsleb.objects.all()
    if not is_admin(request.current_pengguna):
        certificates = certificates.filter(laboratorium__laboran_akun=request.current_pengguna)
    certificate = get_object_or_404(certificates, pk=pk)
    from .sertifikat import _email_sertifikat
    if _email_sertifikat(certificate.pk, manual=True):
        messages.success(request, 'Email sertifikat sudah terkirim. Pengiriman yang sudah berhasil tidak diulang.')
    else:
        messages.error(request, 'Email belum berhasil dikirim. Periksa status pengiriman di arsip sertifikat.')
    return redirect('pendaftaran_asleb:certificate_templates')
