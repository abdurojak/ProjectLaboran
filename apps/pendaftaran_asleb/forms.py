import base64
import binascii
import uuid

from django import forms
from django.core.files.base import ContentFile
from django.db.models import Count, F, Q

from apps.ruangan.models import RuanganLab

from .models import (
    AslabAssignment,
    KoreksiPengalamanAsleb,
    MataKuliahAsleb,
    PendaftaranAsleb,
    PengaturanBiayaTransfer,
    PeriodeAsleb,
    PenandaTanganJurusan,
    TemplateSertifikatAsleb,
)
from .utils import extract_grade_from_transcript, is_passing_grade


def available_aslab_courses():
    current_period = PeriodeAsleb.get_for_date()
    return MataKuliahAsleb.objects.filter(aktif=True).annotate(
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
    ).filter(
        accepted_count__lt=F('maksimal_aslab'),
        assigned_count__lt=F('maksimal_aslab'),
    )


class PendaftaranAslebForm(forms.ModelForm):
    SEMESTER_CHOICES = [(semester, f'Semester {semester}') for semester in range(1, 9)]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['matkul'].queryset = MataKuliahAsleb.objects.filter(aktif=True)
        self.fields['matkul'].empty_label = 'Pilih mata kuliah'
        self.fields['semester'].widget = forms.Select(choices=self.SEMESTER_CHOICES)

    class Meta:
        model = PendaftaranAsleb
        fields = [
            'nama',
            'nim',
            'no_hp',
            'email',
            'program_studi',
            'semester',
            'matkul',
            'transkrip',
            'tanda_tangan',
            'metode_rekening',
            'rekening',
            'nama_pemilik_rekening',
            'nilai_transkrip',
            'alasan',
            'status',
        ]
        widgets = {
            'nama': forms.TextInput(attrs={'placeholder': 'Nama lengkap calon aslab'}),
            'nim': forms.TextInput(attrs={'placeholder': 'NIM mahasiswa'}),
            'no_hp': forms.TextInput(attrs={'placeholder': 'Nomor HP aktif'}),
            'program_studi': forms.TextInput(attrs={'placeholder': 'Contoh: Rekayasa Perangkat Lunak'}),
            'matkul': forms.Select(attrs={'class': 'min-h-12'}),
            'tanda_tangan': forms.FileInput(attrs={'accept': 'image/*'}),
            'rekening': forms.TextInput(attrs={'placeholder': 'Nomor rekening atau e-wallet'}),
            'nama_pemilik_rekening': forms.TextInput(attrs={'placeholder': 'Nama pemilik rekening/e-wallet'}),
            'alasan': forms.Textarea(attrs={'rows': 4, 'placeholder': 'Alasan atau catatan pendaftaran'}),
        }

    def clean_semester(self):
        semester = self.cleaned_data['semester']
        if semester < 1 or semester > 8:
            raise forms.ValidationError('Semester hanya boleh 1 sampai 8.')
        return semester

    def clean(self):
        cleaned_data = super().clean()
        validate_payment_account(self, cleaned_data)
        transcript = cleaned_data.get('transkrip') or getattr(self.instance, 'transkrip', None)
        detected_grade = extract_grade_from_transcript(transcript, cleaned_data.get('matkul'))

        if detected_grade:
            cleaned_data['nilai_transkrip'] = detected_grade
        elif not cleaned_data.get('nilai_transkrip'):
            cleaned_data['nilai_transkrip'] = 'tidak_terbaca'

        cleaned_data['skor_nilai'] = PendaftaranAsleb.grade_to_score(cleaned_data['nilai_transkrip'])
        if cleaned_data['nilai_transkrip'] != 'tidak_terbaca' and not is_passing_grade(cleaned_data['nilai_transkrip']):
            self.add_error('transkrip', 'Nilai mata kuliah minimal B untuk mendaftar sebagai aslab.')
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        if not instance.periode_id:
            from .services import get_current_period
            instance.periode = get_current_period()
        detected_grade = self.cleaned_data.get('nilai_transkrip') or instance.nilai_transkrip
        instance.nilai_transkrip = detected_grade
        instance.skor_nilai = PendaftaranAsleb.grade_to_score(detected_grade)

        if commit:
            instance.save()
            self.save_m2m()

        return instance


class KoreksiPengalamanAslebForm(forms.ModelForm):
    class Meta:
        model = KoreksiPengalamanAsleb
        fields = ['jumlah_periode']
        widgets = {
            'jumlah_periode': forms.NumberInput(attrs={
                'min': 0,
                'max': 99,
                'inputmode': 'numeric',
                'placeholder': 'Contoh: 2',
            }),
        }
        labels = {
            'jumlah_periode': 'Jumlah periode pernah menjadi Aslab',
        }


class PendaftaranAslebPublicForm(PendaftaranAslebForm):
    signature_data = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, **kwargs):
        self.current_pengguna = kwargs.pop('current_pengguna', None)
        super().__init__(*args, **kwargs)
        if self.current_pengguna and self.current_pengguna.role in ['mahasiswa', 'asisten_lab']:
            self.fields['nama'].initial = self.current_pengguna.nama_pengguna
            self.fields['nim'].initial = self.current_pengguna.nim_nik
            self.fields['no_hp'].initial = self.current_pengguna.no_hp
            self.fields['email'].initial = self.current_pengguna.email
            self.fields['program_studi'].initial = self.current_pengguna.prodi

            for field_name in ['nama', 'nim', 'no_hp', 'email', 'program_studi']:
                self.fields[field_name].required = False
                self.fields[field_name].widget = forms.HiddenInput()

    def clean(self):
        cleaned_data = super().clean()
        if self.current_pengguna and self.current_pengguna.role in ['mahasiswa', 'asisten_lab']:
            cleaned_data['nama'] = self.current_pengguna.nama_pengguna
            cleaned_data['nim'] = self.current_pengguna.nim_nik
            cleaned_data['no_hp'] = self.current_pengguna.no_hp
            cleaned_data['email'] = self.current_pengguna.email
            cleaned_data['program_studi'] = self.current_pengguna.prodi
        return cleaned_data

    def clean_signature_data(self):
        signature_data = self.cleaned_data.get('signature_data')
        decode_signature_data(signature_data)
        return signature_data

    class Meta(PendaftaranAslebForm.Meta):
        fields = [
            'nama',
            'nim',
            'no_hp',
            'email',
            'program_studi',
            'semester',
            'matkul',
            'transkrip',
            'metode_rekening',
            'rekening',
            'alasan',
            'signature_data',
        ]

    def save(self, commit=True):
        instance = super().save(commit=False)
        signature_file = decode_signature_data(self.cleaned_data.get('signature_data'))

        if self.current_pengguna:
            instance.nama = self.current_pengguna.nama_pengguna
            instance.nim = self.current_pengguna.nim_nik
            instance.no_hp = self.current_pengguna.no_hp
            instance.email = self.current_pengguna.email
            instance.program_studi = self.current_pengguna.prodi

        if signature_file:
            instance.tanda_tangan = signature_file

        if commit:
            instance.save()
            self.save_m2m()

        return instance


class PublicPilihMatkulForm(forms.Form):
    matkul = forms.ModelChoiceField(
        queryset=MataKuliahAsleb.objects.none(),
        empty_label='Pilih mata kuliah',
        widget=forms.Select(attrs={'class': 'min-h-12'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['matkul'].queryset = available_aslab_courses()


class PublicTranskripForm(forms.Form):
    transkrip = forms.FileField(
        label='Upload Transkrip Nilai',
        widget=forms.FileInput(attrs={'accept': '.pdf,.png,.jpg,.jpeg,.webp,.txt,.csv'}),
        help_text='Gunakan file PDF agar hasil pembacaan paling akurat. Sistem mencocokkan NIM dan memastikan nilai mata kuliah minimal B.',
    )


class PublicBerkasPendaftaranForm(forms.Form):
    SEMESTER_CHOICES = [(semester, f'Semester {semester}') for semester in range(1, 9)]
    signature_data = forms.CharField(widget=forms.HiddenInput, required=False)
    pernyataan_data = forms.BooleanField(
        required=True,
        widget=forms.CheckboxInput(attrs={'class': 'registration-check-input'}),
        error_messages={'required': 'Anda wajib memverifikasi dan menyetujui pernyataan data sebelum mengirim pendaftaran.'},
    )
    pernyataan_kesanggupan = forms.BooleanField(
        required=True,
        widget=forms.CheckboxInput(attrs={'class': 'registration-check-input'}),
        error_messages={'required': 'Anda wajib menyetujui pernyataan kesanggupan menjalankan tugas asisten laboratorium.'},
    )

    nama = forms.CharField(max_length=150, widget=forms.TextInput(attrs={'placeholder': 'Nama lengkap calon aslab'}))
    nim = forms.CharField(max_length=30, widget=forms.TextInput(attrs={'placeholder': 'NIM mahasiswa'}))
    no_hp = forms.CharField(max_length=30, widget=forms.TextInput(attrs={'placeholder': 'Nomor HP aktif'}))
    email = forms.EmailField(required=False)
    program_studi = forms.CharField(max_length=120, widget=forms.TextInput(attrs={'placeholder': 'Program studi'}))
    semester = forms.ChoiceField(choices=SEMESTER_CHOICES)
    metode_rekening = forms.ChoiceField(choices=PendaftaranAsleb.METODE_REKENING_CHOICES)
    rekening = forms.CharField(max_length=150, widget=forms.TextInput(attrs={'placeholder': 'Masukkan nomor rekening atau nomor e-wallet'}))
    nama_pemilik_rekening = forms.CharField(
        label='Atas Nama',
        max_length=150,
        widget=forms.TextInput(attrs={'placeholder': 'Nama pemilik rekening atau e-wallet'}),
    )
    alasan = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 4, 'placeholder': 'Alasan atau catatan pendaftaran'}))

    def __init__(self, *args, **kwargs):
        self.current_pengguna = kwargs.pop('current_pengguna', None)
        super().__init__(*args, **kwargs)
        if self.current_pengguna and self.current_pengguna.role in ['mahasiswa', 'asisten_lab']:
            self.fields['nama'].initial = self.current_pengguna.nama_pengguna
            self.fields['nim'].initial = self.current_pengguna.nim_nik
            self.fields['no_hp'].initial = self.current_pengguna.no_hp
            self.fields['email'].initial = self.current_pengguna.email
            self.fields['program_studi'].initial = self.current_pengguna.prodi

            for field_name in ['nama', 'nim', 'no_hp', 'email', 'program_studi']:
                self.fields[field_name].required = False
                self.fields[field_name].widget = forms.HiddenInput()

    def clean_semester(self):
        semester = int(self.cleaned_data['semester'])
        if semester < 1 or semester > 8:
            raise forms.ValidationError('Semester hanya boleh 1 sampai 8.')
        return semester

    def clean_signature_data(self):
        signature_data = self.cleaned_data.get('signature_data')
        decode_signature_data(signature_data)
        return signature_data

    def clean(self):
        cleaned_data = super().clean()
        validate_payment_account(self, cleaned_data)
        if self.current_pengguna and self.current_pengguna.role in ['mahasiswa', 'asisten_lab']:
            cleaned_data['nama'] = self.current_pengguna.nama_pengguna
            cleaned_data['nim'] = self.current_pengguna.nim_nik
            cleaned_data['no_hp'] = self.current_pengguna.no_hp
            cleaned_data['email'] = self.current_pengguna.email
            cleaned_data['program_studi'] = self.current_pengguna.prodi
        return cleaned_data


class RekeningPendaftaranForm(forms.ModelForm):
    class Meta:
        model = PendaftaranAsleb
        fields = ['metode_rekening', 'rekening', 'nama_pemilik_rekening']
        widgets = {
            'rekening': forms.TextInput(attrs={'placeholder': 'Nomor rekening atau e-wallet'}),
            'nama_pemilik_rekening': forms.TextInput(attrs={'placeholder': 'Nama pemilik rekening atau e-wallet'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        validate_payment_account(self, cleaned_data)
        return cleaned_data


class PengaturanBiayaTransferForm(forms.ModelForm):
    class Meta:
        model = PengaturanBiayaTransfer
        fields = [
            'biaya_bni', 'biaya_bank_lain', 'biaya_dana',
            'biaya_shopeepay', 'biaya_gopay', 'biaya_ovo',
        ]
        widgets = {
            'biaya_bni': forms.NumberInput(attrs={'min': 0, 'step': 500}),
            'biaya_bank_lain': forms.NumberInput(attrs={'min': 0, 'step': 500}),
            'biaya_dana': forms.NumberInput(attrs={'min': 0, 'step': 500}),
            'biaya_shopeepay': forms.NumberInput(attrs={'min': 0, 'step': 500}),
            'biaya_gopay': forms.NumberInput(attrs={'min': 0, 'step': 500}),
            'biaya_ovo': forms.NumberInput(attrs={'min': 0, 'step': 500}),
        }


def validate_payment_account(form, cleaned_data):
    method = cleaned_data.get('metode_rekening')
    account = (cleaned_data.get('rekening') or '').strip()
    owner = (cleaned_data.get('nama_pemilik_rekening') or '').strip()
    if method == 'bni' and account and not account.isdigit():
        form.add_error('rekening', 'Nomor rekening BNI hanya boleh berisi angka.')
    elif method == 'bank_lain' and account:
        if not any(char.isalpha() for char in account) or not any(char.isdigit() for char in account):
            form.add_error('rekening', 'Tulis nama bank dan nomor rekening, contoh: BCA 1234567890.')
    elif method in {'dana', 'shopeepay', 'gopay', 'ovo'} and account and not account.isdigit():
        form.add_error('rekening', 'Nomor e-wallet hanya boleh berisi angka.')
    if 'nama_pemilik_rekening' in form.fields and not owner:
        form.add_error('nama_pemilik_rekening', 'Nama pemilik rekening atau e-wallet wajib diisi.')


class PeriodeAslebForm(forms.ModelForm):
    class Meta:
        model = PeriodeAsleb
        fields = ['pendaftaran_mulai', 'pendaftaran_selesai']
        widgets = {
            'pendaftaran_mulai': forms.DateInput(attrs={'type': 'date'}),
            'pendaftaran_selesai': forms.DateInput(attrs={'type': 'date'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get('pendaftaran_mulai')
        end = cleaned_data.get('pendaftaran_selesai')
        if start and end and start > end:
            self.add_error('pendaftaran_selesai', 'Tanggal tutup harus setelah tanggal buka.')
        if start and (start < self.instance.mulai or start > self.instance.selesai):
            self.add_error('pendaftaran_mulai', 'Tanggal buka harus berada dalam periode aslab.')
        if end and (end < self.instance.mulai or end > self.instance.selesai):
            self.add_error('pendaftaran_selesai', 'Tanggal tutup harus berada dalam periode aslab.')
        return cleaned_data


class MasaTugasAslebForm(forms.ModelForm):
    class Meta:
        model = PeriodeAsleb
        fields = ['mulai', 'selesai']
        labels = {
            'mulai': 'Tanggal mulai masa tugas',
            'selesai': 'Tanggal akhir masa tugas',
        }
        widgets = {
            'mulai': forms.DateInput(attrs={'type': 'date'}),
            'selesai': forms.DateInput(attrs={'type': 'date'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get('mulai')
        end = cleaned_data.get('selesai')
        if start and end and start > end:
            self.add_error('selesai', 'Tanggal akhir masa tugas harus setelah tanggal mulai.')
        return cleaned_data

    def save(self, commit=True):
        period = super().save(commit=False)
        period.pendaftaran_mulai = max(period.pendaftaran_mulai, period.mulai)
        period.pendaftaran_selesai = min(period.pendaftaran_selesai, period.selesai)
        if period.pendaftaran_mulai > period.pendaftaran_selesai:
            period.pendaftaran_mulai = period.mulai
            period.pendaftaran_selesai = period.mulai
        if commit:
            period.save()
        return period


class AkhiriPeriodeAslebForm(forms.Form):
    password = forms.CharField(
        label='Verifikasi password laboran',
        widget=forms.PasswordInput(attrs={
            'placeholder': 'Masukkan password akun Anda',
            'autocomplete': 'current-password',
        }),
    )
    konfirmasi = forms.BooleanField(
        required=True,
        label='Saya memahami seluruh Asisten Lab pada periode ini akan dikembalikan menjadi Mahasiswa.',
    )


class MataKuliahAslebForm(forms.ModelForm):
    LAB_CODES = ('LAB-PRG', 'LAB-RD', 'LAB-SDA', 'LAB-SKI', 'LAB-RPL')

    class Meta:
        model = MataKuliahAsleb
        fields = [
            'kode', 'kode_mk', 'nama', 'sks', 'dosen', 'email_dosen', 'kelas', 'laboratorium',
            'maksimal_aslab', 'aktif',
        ]
        widgets = {
            'kode': forms.TextInput(attrs={'placeholder': 'Contoh: PW_TIF01_NAMA'}),
            'kode_mk': forms.TextInput(attrs={'placeholder': 'Contoh: IKS6316'}),
            'nama': forms.TextInput(attrs={'placeholder': 'Nama mata kuliah'}),
            'sks': forms.NumberInput(attrs={'min': 0, 'placeholder': 'Contoh: 3'}),
            'dosen': forms.TextInput(attrs={'placeholder': 'Nama dosen'}),
            'email_dosen': forms.EmailInput(attrs={'placeholder': 'nama@trisakti.ac.id'}),
            'kelas': forms.TextInput(attrs={'placeholder': 'Contoh: TIF-01'}),
            'maksimal_aslab': forms.NumberInput(attrs={'min': 1, 'max': 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['laboratorium'].queryset = RuanganLab.objects.filter(
            kode__in=self.LAB_CODES,
            aktif=True,
        ).order_by('nama')
        self.fields['laboratorium'].required = True
        self.fields['laboratorium'].empty_label = 'Pilih laboratorium pengelola'

    def clean_maksimal_aslab(self):
        capacity = self.cleaned_data['maksimal_aslab']
        if not self.instance.pk:
            return capacity

        current_period = PeriodeAsleb.get_for_date()
        accepted_count = PendaftaranAsleb.objects.filter(
            matkul=self.instance,
            status__in=['diterima', 'digenerate'],
        ).filter(
            Q(periode=current_period) | Q(periode__isnull=True)
        ).count()
        highest_active_slot = AslabAssignment.objects.filter(
            slot__matkul=self.instance,
            slot__periode=current_period,
            status=AslabAssignment.STATUS_ACTIVE,
        ).order_by('-slot__nomor').values_list('slot__nomor', flat=True).first() or 0
        minimum_capacity = max(accepted_count, highest_active_slot)
        if capacity < minimum_capacity:
            raise forms.ValidationError(
                f'Kapasitas tidak dapat dikurangi di bawah {minimum_capacity} karena masih '
                'ada pendaftar diterima atau slot Aslab aktif.'
            )
        return capacity


class TemplateSertifikatAslebForm(forms.ModelForm):
    kode_template = forms.CharField(
        label='Kode sertifikat (HTML + CSS)',
        widget=forms.Textarea(attrs={'rows': 28, 'spellcheck': 'false', 'class': 'w-full font-mono text-sm'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            from .certificate_markup import DEFAULT_CSS, DEFAULT_HTML, combine_certificate_code
            html = self.instance.markup_html or DEFAULT_HTML
            css = self.instance.stylesheet_css or DEFAULT_CSS
            self.fields['kode_template'].initial = combine_certificate_code(html, css)

    class Meta:
        model = TemplateSertifikatAsleb
        fields = [
            'nama', 'kode_template', 'judul', 'pengantar', 'keterangan',
            'latar',
        ]
        widgets = {
            'latar': forms.ClearableFileInput(attrs={'accept': 'image/png,image/jpeg'}),
        }
        labels = {
            'nama': 'Nama template',
            'latar': 'Gambar latar opsional (tanpa teks)',
        }

    def clean(self):
        cleaned = super().clean()
        from PIL import Image, UnidentifiedImageError
        for field in ('latar',):
            if field not in self.files:
                continue
            upload = cleaned.get(field)
            if not upload:
                continue
            if upload.size > 5 * 1024 * 1024:
                self.add_error(field, 'Ukuran gambar maksimal 5 MB.')
                continue
            try:
                image = Image.open(upload)
                if image.format not in {'PNG', 'JPEG'}:
                    self.add_error(field, 'Gunakan gambar PNG atau JPEG.')
                image.verify()
            except (UnidentifiedImageError, OSError, ValueError):
                self.add_error(field, 'Gambar tidak valid.')
            finally:
                upload.seek(0)
        from .certificate_markup import split_certificate_code, validate_certificate_markup
        code = cleaned.get('kode_template', '')
        try:
            html, css = split_certificate_code(code)
        except ValueError as exc:
            self.add_error('kode_template', str(exc))
            return cleaned
        if len(html) > 30000 or len(css) > 20000:
            self.add_error('kode_template', 'Template terlalu panjang.')
        else:
            try:
                validate_certificate_markup(html, css)
            except ValueError as exc:
                self.add_error('kode_template', str(exc))
        if '{{background_sertifikat}}' in html and not cleaned.get('latar'):
            self.add_error('latar', 'Unggah gambar latar yang digunakan oleh kode template.')
        cleaned['markup_html'] = html
        cleaned['stylesheet_css'] = css
        return cleaned

    def save(self, commit=True):
        template = super().save(commit=False)
        template.markup_html = self.cleaned_data['markup_html']
        template.stylesheet_css = self.cleaned_data['stylesheet_css']
        if commit:
            template.save()
            self.save_m2m()
        return template

class PenandaTanganJurusanForm(forms.ModelForm):
    class Meta:
        model = PenandaTanganJurusan
        fields = ['nama', 'tanda_tangan']
        labels = {'nama': 'Nama Ketua Jurusan', 'tanda_tangan': 'Tanda tangan Ketua Jurusan'}
        widgets = {
            'tanda_tangan': forms.ClearableFileInput(attrs={'accept': 'image/png,image/jpeg'}),
        }

    def clean_nama(self):
        name = self.cleaned_data['nama'].strip()
        if not name:
            raise forms.ValidationError('Nama Ketua Jurusan wajib diisi.')
        return name

    def clean_tanda_tangan(self):
        from PIL import Image, UnidentifiedImageError

        upload = self.cleaned_data.get('tanda_tangan')
        if not upload:
            raise forms.ValidationError('Tanda tangan Ketua Jurusan wajib diunggah.')
        if upload.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Ukuran gambar maksimal 5 MB.')
        try:
            image = Image.open(upload)
            if image.format not in {'PNG', 'JPEG'}:
                raise forms.ValidationError('Gunakan gambar PNG atau JPEG.')
            image.verify()
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise forms.ValidationError('Gambar tidak valid.') from exc
        finally:
            upload.seek(0)
        return upload


class TandaTanganKepalaLabForm(forms.ModelForm):
    class Meta:
        model = RuanganLab
        fields = ['kepala_lab', 'tanda_tangan_kepala_lab']
        labels = {'kepala_lab': 'Nama Kepala Laboratorium'}
        widgets = {
            'tanda_tangan_kepala_lab': forms.ClearableFileInput(attrs={'accept': 'image/png,image/jpeg'}),
        }

    def clean_tanda_tangan_kepala_lab(self):
        from PIL import Image, UnidentifiedImageError

        upload = self.cleaned_data.get('tanda_tangan_kepala_lab')
        if not upload:
            raise forms.ValidationError('Tanda tangan kepala laboratorium wajib diunggah.')
        if upload.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Ukuran gambar maksimal 5 MB.')
        try:
            image = Image.open(upload)
            if image.format not in {'PNG', 'JPEG'}:
                raise forms.ValidationError('Gunakan gambar PNG atau JPEG.')
            image.verify()
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise forms.ValidationError('Gambar tidak valid.') from exc
        finally:
            upload.seek(0)
        return upload


class NomorSertifikatPeriodeForm(forms.ModelForm):
    class Meta:
        model = PeriodeAsleb
        fields = ['nomor_awal_sertifikat', 'kode_sertifikat', 'kode_unit_sertifikat']
        labels = {
            'nomor_awal_sertifikat': 'Nomor awal',
            'kode_sertifikat': 'Kode sertifikat',
            'kode_unit_sertifikat': 'Kode unit',
        }

    def clean_nomor_awal_sertifikat(self):
        value = self.cleaned_data['nomor_awal_sertifikat']
        if value < 1:
            raise forms.ValidationError('Nomor awal minimal 1.')
        return value

    def clean_kode_sertifikat(self):
        value = self.cleaned_data['kode_sertifikat'].strip()
        if not value or not all(character.isalnum() or character in '.-' for character in value):
            raise forms.ValidationError('Kode surat hanya boleh berisi huruf, angka, titik, dan tanda hubung.')
        return value

    def clean_kode_unit_sertifikat(self):
        value = self.cleaned_data['kode_unit_sertifikat'].strip()
        if not value or not all(character.isalnum() or character in '.-' for character in value):
            raise forms.ValidationError('Kode unit hanya boleh berisi huruf, angka, titik, dan tanda hubung.')
        return value


def decode_signature_data(signature_data):
    if not signature_data:
        raise forms.ValidationError('Tanda tangan wajib diisi.')

    header = 'data:image/png;base64,'
    if not signature_data.startswith(header):
        raise forms.ValidationError('Format tanda tangan tidak valid.')

    try:
        signature_bytes = base64.b64decode(signature_data[len(header):])
    except (binascii.Error, ValueError) as exc:
        raise forms.ValidationError('Tanda tangan tidak bisa diproses.') from exc

    if len(signature_bytes) < 500:
        raise forms.ValidationError('Tanda tangan terlalu kosong. Silakan tanda tangani ulang.')

    filename = f'tanda-tangan-{uuid.uuid4().hex}.png'
    return ContentFile(signature_bytes, name=filename)
