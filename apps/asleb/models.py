from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class Asleb(models.Model):
    LEVEL_CHOICES = [
        ('junior', 'Junior'),
        ('senior', 'Senior'),
    ]
    LEVEL_MODE_CHOICES = [
        ('otomatis', 'Otomatis'),
        ('manual', 'Manual oleh Laboran'),
    ]
    STATUS_CHOICES = [
        ('aktif', 'Aktif'),
        ('nonaktif', 'Nonaktif'),
    ]

    nama = models.CharField(max_length=150)
    nim = models.CharField('NIM', max_length=30, unique=True)
    no_hp = models.CharField('No HP', max_length=30)
    email = models.EmailField(blank=True)
    program_studi = models.CharField(max_length=120)
    matkul = models.CharField('Matkul', max_length=200, blank=True)
    semester = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='aktif')
    periode_aktif = models.ForeignKey(
        'pendaftaran_asleb.PeriodeAsleb',
        on_delete=models.SET_NULL,
        related_name='asleb_aktif',
        blank=True,
        null=True,
    )
    tanggal_bergabung = models.DateField()
    catatan = models.TextField(blank=True)
    level_mode = models.CharField(
        'Mode level',
        max_length=20,
        choices=LEVEL_MODE_CHOICES,
        default='otomatis',
    )
    level_manual = models.CharField(
        'Level manual',
        max_length=20,
        choices=LEVEL_CHOICES,
        blank=True,
    )
    level_diatur_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        related_name='pengaturan_level_asleb',
        blank=True,
        null=True,
        editable=False,
    )
    level_diatur_pada = models.DateTimeField(blank=True, null=True, editable=False)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nama']
        verbose_name = 'Aslab'
        verbose_name_plural = 'Data Aslab'

    def __str__(self):
        return f'{self.nama} - {self.nim}'

    @property
    def jumlah_periode_asleb(self):
        PendaftaranAsleb = apps.get_model('pendaftaran_asleb', 'PendaftaranAsleb')
        RiwayatAsleb = apps.get_model('pendaftaran_asleb', 'RiwayatAsleb')
        period_ids = set(PendaftaranAsleb.objects.filter(
            nim=self.nim,
            status__in=['diterima', 'digenerate'],
            periode__isnull=False,
        ).values_list('periode_id', flat=True))
        period_ids.update(RiwayatAsleb.objects.filter(nim=self.nim).values_list('periode_id', flat=True))
        periode_count = len(period_ids)
        legacy_count = PendaftaranAsleb.objects.filter(
            nim=self.nim,
            status__in=['diterima', 'digenerate'],
            periode__isnull=True,
        ).count()
        return periode_count or legacy_count or 1

    @property
    def level_otomatis(self):
        return 'senior' if self.jumlah_periode_asleb >= 3 else 'junior'

    @property
    def level_otomatis_display(self):
        return 'Senior' if self.level_otomatis == 'senior' else 'Junior'

    @property
    def level_efektif(self):
        if self.level_mode == 'manual' and self.level_manual in dict(self.LEVEL_CHOICES):
            return self.level_manual
        return self.level_otomatis

    @property
    def level_efektif_display(self):
        return 'Senior' if self.level_efektif == 'senior' else 'Junior'


class HonorAsleb(models.Model):
    LEVEL_CHOICES = [
        ('junior', 'Junior'),
        ('senior', 'Senior'),
    ]

    STATUS_CHOICES = [
        ('diproses', 'Diproses'),
        ('dibayar', 'Dibayar'),
    ]
    METODE_TRANSFER_CHOICES = [
        ('bni', 'BNI'),
        ('bank_lain', 'Bank lain'),
        ('dana', 'DANA'),
        ('shopeepay', 'ShopeePay'),
        ('gopay', 'GoPay'),
        ('ovo', 'OVO'),
    ]

    asleb = models.ForeignKey(Asleb, on_delete=models.CASCADE, related_name='honorarium')
    bulan = models.DateField(default=timezone.localdate)
    level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default='junior')
    jumlah_praktikum = models.PositiveSmallIntegerField('Jumlah Modul', default=1)
    total_pertemuan = models.PositiveSmallIntegerField('Total Pertemuan', default=0)
    kekurangan_bayar = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    catatan_koreksi = models.TextField(blank=True)
    jumlah = models.DecimalField(max_digits=12, decimal_places=2)
    metode_transfer = models.CharField(
        max_length=30,
        choices=METODE_TRANSFER_CHOICES,
        default='bni',
    )
    biaya_admin = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    nomor_transfer = models.CharField('Nomor Rekening/E-Wallet', max_length=150, blank=True)
    nama_pemilik_transfer = models.CharField('Nama Pemilik Rekening/E-Wallet', max_length=150, blank=True)
    tanggal_transfer = models.DateField(blank=True, null=True)
    bukti_transfer = models.FileField('Bukti Screenshot Transfer', upload_to='honor_asleb/bukti_transfer/', blank=True)
    assigned_laboran = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        related_name='tugas_transfer_honor',
        blank=True,
        null=True,
        limit_choices_to={'role': 'laboran'},
        verbose_name='Laboran Penanggung Jawab TF',
    )
    pic_transfer = models.CharField(max_length=120, blank=True)
    keterangan = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='diproses')
    diarsipkan_pada = models.DateTimeField(blank=True, null=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-bulan', 'asleb__nama']
        constraints = [
            models.UniqueConstraint(
                fields=['asleb', 'bulan'],
                name='unique_honor_asleb_per_bulan',
            ),
            models.CheckConstraint(
                check=(
                    ~models.Q(status='dibayar')
                    | (
                        models.Q(tanggal_transfer__isnull=False)
                        & ~models.Q(pic_transfer='')
                        & ~models.Q(bukti_transfer='')
                    )
                ),
                name='paid_honor_requires_transfer_evidence',
            ),
        ]
        verbose_name = 'Honor Aslab'
        verbose_name_plural = 'Honor Aslab'

    def __str__(self):
        return f'{self.asleb.nama} - {self.bulan:%B %Y} - {self.jumlah}'

    @property
    def total_jam_terealisasi(self):
        return 7 * self.jumlah_praktikum * self.total_pertemuan

    @property
    def total_akhir(self):
        return self.total_jam_terealisasi

    @property
    def honor_per_jam(self):
        return 7000 if self.level == 'junior' else 8000

    @property
    def total_honor(self):
        return self.total_akhir * self.honor_per_jam

    @property
    def honor_bersih(self):
        return max(self.total_honor - self.biaya_admin_transfer, 0)

    @property
    def biaya_admin_transfer(self):
        PengaturanBiayaTransfer = apps.get_model('pendaftaran_asleb', 'PengaturanBiayaTransfer')
        return PengaturanBiayaTransfer.get_solo().get_fee(self.metode_transfer)

    @property
    def jumlah_rupiah(self):
        return f'Rp {self.jumlah:,.0f}'.replace(',', '.')

    @property
    def honor_sebelum_potongan(self):
        return self.jumlah + self.biaya_admin

    @property
    def honor_sebelum_potongan_rupiah(self):
        return f'Rp {self.honor_sebelum_potongan:,.0f}'.replace(',', '.')

    @property
    def biaya_admin_rupiah(self):
        return f'Rp {self.biaya_admin:,.0f}'.replace(',', '.')

    @property
    def honor_per_jam_rupiah(self):
        return f'Rp {self.honor_per_jam:,.0f}'.replace(',', '.')

    @property
    def tujuan_transfer(self):
        if not self.nomor_transfer:
            return '-'

        owner = f' a.n. {self.nama_pemilik_transfer}' if self.nama_pemilik_transfer else ''
        return f'{self.get_metode_transfer_display()} {self.nomor_transfer}{owner}'

    def save(self, *args, **kwargs):
        self.bulan = self.bulan.replace(day=1)
        self.level = self.asleb.level_efektif
        self.fill_transfer_from_registration()
        if not self.assigned_laboran_id:
            self.assigned_laboran = self.get_next_laboran_for_transfer()
        self.biaya_admin = self.biaya_admin_transfer
        self.jumlah = self.honor_bersih
        super().save(*args, **kwargs)

    def get_next_laboran_for_transfer(self):
        Pengguna = apps.get_model('pengguna', 'Pengguna')
        laboran_list = list(Pengguna.objects.filter(role='laboran', is_verified=True).order_by('nama_pengguna', 'pk'))
        if not laboran_list:
            return None

        bulan_awal = self.bulan.replace(day=1)
        load_by_laboran = {
            item['assigned_laboran_id']: item['total']
            for item in HonorAsleb.objects.filter(
                bulan__year=bulan_awal.year,
                bulan__month=bulan_awal.month,
                assigned_laboran__isnull=False,
            )
            .exclude(pk=self.pk)
            .values('assigned_laboran_id')
            .annotate(total=models.Count('id'))
        }
        return min(laboran_list, key=lambda laboran: (load_by_laboran.get(laboran.pk, 0), laboran.nama_pengguna, laboran.pk))

    def fill_transfer_from_registration(self):
        if self.nomor_transfer and self.nama_pemilik_transfer:
            return

        PendaftaranAsleb = apps.get_model('pendaftaran_asleb', 'PendaftaranAsleb')
        registration = PendaftaranAsleb.objects.filter(
            nim=self.asleb.nim,
            status__in=['diterima', 'digenerate'],
        ).exclude(rekening='').order_by('-pk').first()

        if not registration:
            RiwayatAsleb = apps.get_model('pendaftaran_asleb', 'RiwayatAsleb')
            registration = RiwayatAsleb.objects.filter(nim=self.asleb.nim).exclude(rekening='').order_by('-pk').first()
        if not registration:
            return

        if not self.nomor_transfer:
            self.metode_transfer = registration.metode_rekening
            self.nomor_transfer = registration.rekening

        if not self.nama_pemilik_transfer:
            self.nama_pemilik_transfer = registration.nama_pemilik_rekening or registration.nama


class BatchHonor(models.Model):
    bulan = models.DateField()
    laboran = models.ForeignKey('pengguna.Pengguna', on_delete=models.PROTECT)
    dana_diterima = models.DecimalField(max_digits=12, decimal_places=2)
    cadangan_admin = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    catatan = models.TextField(blank=True)

    class Meta:
        ordering = ['-dibuat_pada']


class ItemBatchHonor(models.Model):
    rincian_jam = models.JSONField(default=list, blank=True)
    batch = models.ForeignKey(BatchHonor, on_delete=models.PROTECT, related_name='items')
    honor = models.ForeignKey(HonorAsleb, on_delete=models.PROTECT, related_name='batch_items')
    nominal = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    tanggal_transfer = models.DateField(null=True, blank=True)
    bukti_transfer = models.FileField(upload_to='honor_asleb/batch/', blank=True)
    dibayar_pada = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'honor'], name='unique_honor_per_batch')]


class HonorReassignment(models.Model):
    STATUS_HELD = 'held'
    STATUS_REASSIGNED = 'reassigned'
    STATUS_CORRECTION_REQUIRED = 'correction_required'
    STATUS_CHOICES = [
        (STATUS_HELD, 'Ditahan'),
        (STATUS_REASSIGNED, 'Dialihkan'),
        (STATUS_CORRECTION_REQUIRED, 'Perlu Koreksi'),
    ]

    replacement = models.ForeignKey(
        'pendaftaran_asleb.AslabReplacement', on_delete=models.PROTECT,
        related_name='honor_reassignments',
    )
    honor = models.ForeignKey(
        HonorAsleb, on_delete=models.PROTECT, related_name='reassignment_audits',
        null=True, blank=True,
    )
    bulan = models.DateField()
    original_asleb = models.ForeignKey(
        Asleb, on_delete=models.PROTECT, related_name='outgoing_honor_reassignments',
    )
    final_asleb = models.ForeignKey(
        Asleb, on_delete=models.PROTECT, related_name='incoming_honor_reassignments',
        null=True, blank=True,
    )
    status = models.CharField(max_length=24, choices=STATUS_CHOICES)
    reason = models.TextField()
    acted_by = models.ForeignKey(
        'pengguna.Pengguna', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='honor_reassignments_acted',
    )
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['bulan', 'pk']
        constraints = [
            models.UniqueConstraint(
                fields=['replacement', 'honor'], name='unique_replacement_honor_audit',
            ),
            models.CheckConstraint(
                check=(
                    models.Q(
                        status__in=['reassigned', 'correction_required'],
                        final_asleb__isnull=False,
                    )
                    | models.Q(status='held', final_asleb__isnull=True)
                ),
                name='honor_reassignment_final_guard',
            ),
            models.CheckConstraint(
                check=~models.Q(status='held', honor__isnull=True),
                name='held_honor_requires_row',
            ),
        ]


def default_surat_honor_expires_at():
    today = timezone.localdate()
    try:
        return today.replace(year=today.year + 5)
    except ValueError:
        return today.replace(month=2, day=28, year=today.year + 5)


class SuratHonorAsleb(models.Model):
    bulan = models.DateField()
    nomor_surat = models.CharField(max_length=120)
    tanggal_surat = models.DateField(default=timezone.localdate)
    perihal = models.CharField(max_length=200, default='Laporan Kegiatan Asisten Laboratorium Jurusan Teknik Informatika')
    file_pdf = models.FileField(upload_to='surat_honor_asleb/')
    honors = models.ManyToManyField(
        HonorAsleb, related_name='issued_honor_letters', blank=True,
    )
    dibuat_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        related_name='surat_honor_dibuat',
        blank=True,
        null=True,
    )
    total_honor = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    jumlah_asleb = models.PositiveIntegerField(default=0)
    expires_at = models.DateField(default=default_surat_honor_expires_at)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-bulan', '-dibuat_pada']
        verbose_name = 'Surat Honor Aslab'
        verbose_name_plural = 'Arsip Surat Honor Aslab'

    def __str__(self):
        return f'{self.nomor_surat} - {self.bulan:%B %Y}'

    @property
    def bulan_label(self):
        bulan_names = [
            '',
            'Januari',
            'Februari',
            'Maret',
            'April',
            'Mei',
            'Juni',
            'Juli',
            'Agustus',
            'September',
            'Oktober',
            'November',
            'Desember',
        ]
        return f'{bulan_names[self.bulan.month]} {self.bulan.year}'

    @property
    def total_honor_rupiah(self):
        return f'Rp {self.total_honor:,.0f}'.replace(',', '.')


class PengaturanAbsensiAsleb(models.Model):
    dibuka = models.BooleanField(default=False)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Pengaturan Absensi Aslab'
        verbose_name_plural = 'Pengaturan Absensi Aslab'

    @classmethod
    def get_solo(cls):
        pengaturan, _ = cls.objects.get_or_create(pk=1)
        return pengaturan

    def __str__(self):
        return 'Absensi Aslab Dibuka' if self.dibuka else 'Absensi Aslab Ditutup'


class IzinAbsensiManualAsleb(models.Model):
    asleb = models.ForeignKey(Asleb, on_delete=models.CASCADE, related_name='izin_absensi_manual')
    jadwal = models.ForeignKey(
        'jadwal.JadwalPraktikum',
        on_delete=models.SET_NULL,
        related_name='izin_absensi_manual_asleb',
        blank=True,
        null=True,
    )
    tanggal_praktikum = models.DateField()
    berlaku_sampai = models.DateTimeField()
    alasan = models.CharField(max_length=300)
    dibuka_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.PROTECT,
        related_name='izin_absensi_manual_dibuka',
    )
    digunakan_pada = models.DateTimeField(blank=True, null=True)
    dibatalkan_pada = models.DateTimeField(blank=True, null=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-dibuat_pada']
        verbose_name = 'Izin Absensi Manual Aslab'
        verbose_name_plural = 'Izin Absensi Manual Aslab'

    @property
    def aktif(self):
        return bool(self.jadwal_id) and not self.digunakan_pada and not self.dibatalkan_pada and self.berlaku_sampai > timezone.now()

    def __str__(self):
        return f'Izin susulan {self.asleb.nama} - {self.tanggal_praktikum:%d-%m-%Y}'


class ModulPraktikum(models.Model):
    matkul = models.ForeignKey(
        'pendaftaran_asleb.MataKuliahAsleb',
        on_delete=models.PROTECT,
        related_name='modul_praktikum',
    )
    nomor = models.PositiveSmallIntegerField()
    judul = models.CharField(max_length=200)
    file = models.FileField(upload_to='modul_praktikum/')
    file_type = models.CharField(max_length=20, blank=True)
    file_size = models.PositiveBigIntegerField(blank=True, null=True)
    diunggah_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='modul_praktikum_diunggah',
    )
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['matkul__nama', 'matkul__kelas', 'nomor']
        constraints = [
            models.UniqueConstraint(fields=['matkul', 'nomor'], name='unique_nomor_modul_per_matkul'),
        ]
        verbose_name = 'Modul Praktikum'
        verbose_name_plural = 'Modul Praktikum'

    def __str__(self):
        return f'Modul {self.nomor} - {self.judul}'

    @property
    def file_extension(self):
        name = (self.file.name or '').lower()
        return name.rsplit('.', 1)[-1] if '.' in name else ''

    @property
    def is_pdf(self):
        return self.file_extension == 'pdf'

    def save(self, *args, **kwargs):
        filename = (self.file.name or '').lower()
        if filename.endswith('.pdf'):
            self.file_type = 'pdf'
        elif filename.endswith('.doc'):
            self.file_type = 'doc'
        elif filename.endswith('.docx'):
            self.file_type = 'docx'
        if self.file and hasattr(self.file, 'size'):
            self.file_size = self.file.size
        super().save(*args, **kwargs)


class AbsensiAsleb(models.Model):
    MODUL_CHOICES = [(number, f'Modul {number}') for number in range(1, 17)]

    asleb = models.ForeignKey(Asleb, on_delete=models.CASCADE, related_name='absensi')
    periode = models.ForeignKey(
        'pendaftaran_asleb.PeriodeAsleb',
        on_delete=models.PROTECT,
        related_name='absensi_asleb',
    )
    jadwal = models.ForeignKey(
        'jadwal.JadwalPraktikum',
        on_delete=models.SET_NULL,
        related_name='absensi_asleb',
        blank=True,
        null=True,
    )
    izin_manual = models.OneToOneField(
        IzinAbsensiManualAsleb,
        on_delete=models.PROTECT,
        related_name='absensi',
        blank=True,
        null=True,
    )
    modul_praktikum = models.ForeignKey(
        ModulPraktikum,
        on_delete=models.SET_NULL,
        related_name='absensi',
        blank=True,
        null=True,
    )
    tanggal_praktikum = models.DateField(default=timezone.localdate)
    modul = models.PositiveSmallIntegerField(choices=MODUL_CHOICES)
    materi_praktikum = models.CharField(max_length=200, blank=True)
    pekerjaan = models.TextField(blank=True)
    file_modul = models.FileField('Upload Modul Praktikum', upload_to='absensi_asleb/modul/')
    file_modul_hash = models.CharField(max_length=64, blank=True, db_index=True)
    bukti_foto = models.ImageField('Bukti Foto Praktikum', upload_to='absensi_asleb/foto/', blank=True)
    bukti_video = models.FileField('Bukti Video Praktikum', upload_to='absensi_asleb/video/')
    latitude = models.DecimalField(max_digits=10, decimal_places=7, blank=True, null=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, blank=True, null=True)
    jarak_lokasi_meter = models.PositiveIntegerField(blank=True, null=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-tanggal_praktikum', 'asleb__nama', 'modul']
        constraints = [
            models.UniqueConstraint(
                fields=['asleb', 'periode', 'modul_praktikum'],
                name='unique_absensi_asleb_periode_modul_praktikum',
            ),
        ]
        verbose_name = 'Absensi Aslab'
        verbose_name_plural = 'Absensi Aslab'

    def __str__(self):
        return f'{self.asleb.nama} - Modul {self.modul}'

    def save(self, *args, **kwargs):
        if not self.periode_id:
            PeriodeAsleb = apps.get_model('pendaftaran_asleb', 'PeriodeAsleb')
            attendance_date = self.tanggal_praktikum or timezone.localdate()
            period = (
                PeriodeAsleb.objects.filter(
                    mulai__lte=attendance_date,
                    selesai__gte=attendance_date,
                )
                .order_by('-tahun', '-semester')
                .first()
            )
            if period is None and self.asleb_id:
                period = getattr(self.asleb, 'periode_aktif', None)
            self.periode = period or PeriodeAsleb.get_for_date(attendance_date)
        super().save(*args, **kwargs)


class AbsensiMasukAsleb(models.Model):
    STATUS_SUDAH_ABSEN = 'sudah_absen'
    STATUS_CHOICES = [
        (STATUS_SUDAH_ABSEN, 'Sudah Absen'),
    ]

    asleb = models.ForeignKey(Asleb, on_delete=models.PROTECT, related_name='absensi_masuk')
    jadwal = models.ForeignKey(
        'jadwal.JadwalPraktikum',
        on_delete=models.SET_NULL,
        related_name='absensi_masuk_asleb',
        blank=True,
        null=True,
    )
    periode = models.ForeignKey(
        'pendaftaran_asleb.PeriodeAsleb',
        on_delete=models.SET_NULL,
        related_name='absensi_masuk_asleb',
        blank=True,
        null=True,
    )
    modul_praktikum = models.ForeignKey(
        ModulPraktikum,
        on_delete=models.SET_NULL,
        related_name='absensi_masuk_mobile',
        blank=True,
        null=True,
    )
    tanggal_absensi = models.DateField(default=timezone.localdate)
    waktu_masuk = models.DateTimeField(default=timezone.now)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, blank=True, null=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, blank=True, null=True)
    jarak_lokasi_meter = models.DecimalField(max_digits=9, decimal_places=2, blank=True, null=True)
    akurasi_gps_meter = models.DecimalField(max_digits=8, decimal_places=2, blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_SUDAH_ABSEN)
    foto_absensi = models.ImageField(upload_to='absensi_asleb/masuk/foto/%Y/%m/')
    video_absensi = models.FileField(upload_to='absensi_asleb/masuk/video/%Y/%m/', blank=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-tanggal_absensi', '-waktu_masuk']
        constraints = [
            models.UniqueConstraint(
                fields=['asleb', 'periode', 'modul_praktikum'],
                name='unique_absensi_masuk_asleb_periode_modul',
            ),
        ]
        verbose_name = 'Absensi Masuk Aslab'
        verbose_name_plural = 'Absensi Masuk Aslab'

    def __str__(self):
        jadwal_label = self.jadwal or 'Jadwal dihapus'
        return f'{self.asleb.nama} - {jadwal_label} - {self.tanggal_absensi:%d-%m-%Y}'


class PesertaPraktikum(models.Model):
    matkul = models.ForeignKey(
        'pendaftaran_asleb.MataKuliahAsleb',
        on_delete=models.PROTECT,
        related_name='peserta_praktikum',
    )
    pengguna = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='kelas_praktikum',
    )
    nim = models.CharField('NIM', max_length=40)
    nama = models.CharField(max_length=150)
    aktif = models.BooleanField(default=True)
    dibuat_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='peserta_praktikum_dibuat',
    )
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['matkul__nama', 'matkul__kelas', 'nama']
        constraints = [
            models.UniqueConstraint(fields=['matkul', 'nim'], name='unique_peserta_per_matkul'),
        ]
        verbose_name = 'Peserta Praktikum'
        verbose_name_plural = 'Peserta Praktikum'

    def __str__(self):
        return f'{self.nim} - {self.nama} ({self.matkul})'


class HasilPraktikumMahasiswa(models.Model):
    SUMBER_ABSENSI_CHOICES = [('manual', 'Manual'), ('qr', 'QR mahasiswa')]
    STATUS_CHOICES = [
        ('hadir', 'Hadir'),
        ('izin', 'Izin'),
        ('sakit', 'Sakit'),
        ('alpa', 'Alpa'),
    ]

    peserta = models.ForeignKey(PesertaPraktikum, on_delete=models.SET_NULL, blank=True, null=True, related_name='hasil_praktikum')
    modul = models.ForeignKey(
        ModulPraktikum,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='hasil_mahasiswa',
    )
    modul_nomor = models.PositiveSmallIntegerField('Nomor modul', blank=True, null=True)
    modul_judul = models.CharField('Judul modul', max_length=200, blank=True)
    peserta_nim = models.CharField('NIM peserta', max_length=40, blank=True)
    peserta_nama = models.CharField('Nama peserta', max_length=150, blank=True)
    matkul_label = models.CharField('Mata kuliah', max_length=250, blank=True)
    tanggal_praktikum = models.DateField(default=timezone.localdate)
    status_absensi = models.CharField(max_length=12, choices=STATUS_CHOICES, default='hadir')
    sumber_absensi = models.CharField(max_length=10, choices=SUMBER_ABSENSI_CHOICES, default='manual')
    nilai = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    nilai_realtime = models.DecimalField(
        'Nilai realtime',
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    nilai_laporan = models.DecimalField(
        'Nilai laporan',
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    catatan = models.CharField(max_length=250, blank=True)
    dicatat_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='hasil_praktikum_dicatat',
    )
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['modul_nomor', 'peserta__nama']
        constraints = [
            models.UniqueConstraint(fields=['peserta', 'modul'], name='unique_hasil_peserta_per_modul'),
        ]
        verbose_name = 'Nilai dan Absensi Mahasiswa'
        verbose_name_plural = 'Nilai dan Absensi Mahasiswa'

    def clean(self):
        super().clean()
        if self.peserta_id and self.modul_id and self.peserta.matkul_id != self.modul.matkul_id:
            from django.core.exceptions import ValidationError
            raise ValidationError({'modul': 'Modul harus berasal dari mata kuliah peserta.'})

    def save(self, *args, **kwargs):
        if self.modul_id:
            self.modul_nomor = self.modul.nomor
            self.modul_judul = self.modul.judul
        if self.peserta_id:
            self.peserta_nim = self.peserta.nim
            self.peserta_nama = self.peserta.nama
            self.matkul_label = str(self.peserta.matkul)
        elif self.modul_id and not self.matkul_label:
            self.matkul_label = str(self.modul.matkul)
        nilai_rata_rata = self.hitung_nilai_rata_rata()
        if nilai_rata_rata is not None:
            self.nilai = nilai_rata_rata
        super().save(*args, **kwargs)

    def hitung_nilai_rata_rata(self):
        nilai_komponen = [
            nilai for nilai in [self.nilai_realtime, self.nilai_laporan]
            if nilai is not None
        ]
        if not nilai_komponen:
            return self.nilai
        total = sum(nilai_komponen, Decimal('0'))
        return (total / Decimal(len(nilai_komponen))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    @property
    def nilai_rata_rata_display(self):
        nilai = self.hitung_nilai_rata_rata()
        return '-' if nilai is None else f'{nilai:.2f}'

    def __str__(self):
        nama = self.peserta.nama if self.peserta_id else self.peserta_nama
        modul_label = self.modul or f'Modul {self.modul_nomor or "-"}'
        return f'{nama} - {modul_label} - {self.get_status_absensi_display()}'


class TugasLaporanPraktikum(models.Model):
    FORMAT_CHOICES = [
        ('pdf', 'PDF'),
        ('doc', 'DOC'),
        ('docx', 'DOCX'),
    ]

    judul = models.CharField(max_length=200)
    matkul = models.ForeignKey(
        'pendaftaran_asleb.MataKuliahAsleb',
        on_delete=models.PROTECT,
        related_name='tugas_laporan',
    )
    modul = models.ForeignKey(
        ModulPraktikum,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='tugas_laporan',
    )
    pertemuan = models.PositiveSmallIntegerField(blank=True, null=True)
    deskripsi = models.TextField(blank=True)
    lampiran_instruksi = models.FileField(upload_to='instruksi_praktikum/%Y/%m/', blank=True)
    format_file = models.CharField(max_length=120, default='pdf,doc,docx')
    ukuran_maksimal_mb = models.PositiveSmallIntegerField(default=10)
    mulai_pengumpulan = models.DateTimeField(default=timezone.now)
    batas_pengumpulan = models.DateTimeField()
    izinkan_terlambat = models.BooleanField(default=False)
    asisten_pemeriksa = models.ForeignKey(
        Asleb,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='tugas_laporan_diperiksa',
    )
    dibuat_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='tugas_laporan_dibuat',
    )
    aktif = models.BooleanField(default=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-batas_pengumpulan', 'matkul__nama', 'judul']
        verbose_name = 'Tugas Laporan Praktikum'
        verbose_name_plural = 'Tugas Laporan Praktikum'

    @property
    def allowed_extensions(self):
        return [item.strip().lower().lstrip('.') for item in self.format_file.split(',') if item.strip()]

    @property
    def is_open(self):
        now = timezone.now()
        if now < self.mulai_pengumpulan:
            return False
        return self.izinkan_terlambat or now <= self.batas_pengumpulan

    @property
    def is_late(self):
        return timezone.now() > self.batas_pengumpulan

    def __str__(self):
        return f'{self.judul} - {self.matkul}'

    @property
    def kode_tugas(self):
        return f'TGS-{self.pk:05d}' if self.pk else 'TGS-BARU'


class ProgresTugasPraktikum(models.Model):
    TODO = 'todo'
    IN_PROGRESS = 'in_progress'
    SUBMITTED = 'submitted'
    IN_REVIEW = 'in_review'
    GRADED = 'graded'
    STATUS_CHOICES = [
        (TODO, 'To Do'), (IN_PROGRESS, 'In Progress'),
        (SUBMITTED, 'Submitted'), (IN_REVIEW, 'In Review'), (GRADED, 'Graded'),
    ]

    tugas = models.ForeignKey(TugasLaporanPraktikum, on_delete=models.CASCADE, related_name='progres_peserta')
    peserta = models.ForeignKey(PesertaPraktikum, on_delete=models.CASCADE, related_name='progres_tugas')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=TODO)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['tugas', 'peserta'], name='unique_progres_tugas_peserta')]
        verbose_name = 'Progres Tugas Praktikum'
        verbose_name_plural = 'Progres Tugas Praktikum'


class AktivitasTugasPraktikum(models.Model):
    tugas = models.ForeignKey(TugasLaporanPraktikum, on_delete=models.CASCADE, related_name='aktivitas')
    peserta = models.ForeignKey(PesertaPraktikum, on_delete=models.SET_NULL, blank=True, null=True)
    pengguna = models.ForeignKey('pengguna.Pengguna', on_delete=models.SET_NULL, blank=True, null=True)
    aksi = models.CharField(max_length=40)
    keterangan = models.CharField(max_length=250, blank=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-dibuat_pada']
        verbose_name = 'Aktivitas Tugas Praktikum'
        verbose_name_plural = 'Aktivitas Tugas Praktikum'


class PengumpulanLaporanPraktikum(models.Model):
    STATUS_BELUM = 'belum_dikumpulkan'
    STATUS_TERKUMPUL = 'sudah_dikumpulkan'
    STATUS_TERLAMBAT = 'terlambat'
    STATUS_DIPERIKSA = 'sedang_diperiksa'
    STATUS_REVISI = 'perlu_revisi'
    STATUS_DIREVISI = 'sudah_direvisi'
    STATUS_DITERIMA = 'diterima'
    STATUS_DINILAI = 'sudah_dinilai'
    STATUS_DIBATALKAN = 'dibatalkan'
    STATUS_CHOICES = [
        (STATUS_BELUM, 'Belum dikumpulkan'),
        (STATUS_TERKUMPUL, 'Sudah dikumpulkan'),
        (STATUS_TERLAMBAT, 'Terlambat'),
        (STATUS_DIPERIKSA, 'Sedang diperiksa'),
        (STATUS_REVISI, 'Perlu revisi'),
        (STATUS_DIREVISI, 'Sudah direvisi'),
        (STATUS_DITERIMA, 'Diterima'),
        (STATUS_DINILAI, 'Sudah dinilai'),
        (STATUS_DIBATALKAN, 'Dibatalkan'),
    ]

    tugas = models.ForeignKey(TugasLaporanPraktikum, on_delete=models.CASCADE, related_name='pengumpulan')
    peserta = models.ForeignKey(PesertaPraktikum, on_delete=models.CASCADE, related_name='pengumpulan_laporan')
    file_laporan = models.FileField(upload_to='laporan_praktikum/%Y/%m/')
    nama_file_asli = models.CharField(max_length=220, blank=True)
    file_size = models.PositiveBigIntegerField(blank=True, null=True)
    versi = models.PositiveSmallIntegerField(default=1)
    dikumpulkan_pada = models.DateTimeField(default=timezone.now)
    terlambat = models.BooleanField(default=False)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default=STATUS_TERKUMPUL)
    catatan_asisten = models.TextField(blank=True)
    nilai = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    diperiksa_oleh = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='laporan_praktikum_diperiksa',
    )
    diperiksa_pada = models.DateTimeField(blank=True, null=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-dikumpulkan_pada']
        constraints = [
            models.UniqueConstraint(fields=['tugas', 'peserta', 'versi'], name='unique_laporan_tugas_peserta_versi'),
        ]
        verbose_name = 'Pengumpulan Laporan Praktikum'
        verbose_name_plural = 'Pengumpulan Laporan Praktikum'

    @property
    def file_extension(self):
        name = (self.file_laporan.name or self.nama_file_asli or '').lower()
        return name.rsplit('.', 1)[-1] if '.' in name else ''

    @property
    def is_pdf(self):
        return self.file_extension == 'pdf'

    def save(self, *args, **kwargs):
        if self.file_laporan:
            if not self.nama_file_asli:
                self.nama_file_asli = self.file_laporan.name.rsplit('/', 1)[-1]
            if hasattr(self.file_laporan, 'size'):
                self.file_size = self.file_laporan.size
        self.terlambat = self.dikumpulkan_pada > self.tugas.batas_pengumpulan
        if self.terlambat and self.status == self.STATUS_TERKUMPUL:
            self.status = self.STATUS_TERLAMBAT
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.peserta.nama} - {self.tugas.judul} v{self.versi}'


class LogAktivitasPraktikum(models.Model):
    pengguna = models.ForeignKey(
        'pengguna.Pengguna',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='log_aktivitas_praktikum',
    )
    aksi = models.CharField(max_length=120)
    deskripsi = models.TextField(blank=True)
    matkul_label = models.CharField(max_length=250, blank=True)
    peserta_nim = models.CharField(max_length=40, blank=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-dibuat_pada']
        verbose_name = 'Log Aktivitas Praktikum'
        verbose_name_plural = 'Log Aktivitas Praktikum'


class PengingatAbsensiAsleb(models.Model):
    asleb = models.ForeignKey(Asleb, on_delete=models.CASCADE, related_name='pengingat_absensi')
    jadwal = models.ForeignKey(
        'jadwal.JadwalPraktikum', on_delete=models.SET_NULL,
        related_name='pengingat_absensi_asleb', blank=True, null=True,
    )
    tanggal = models.DateField()
    tahap = models.PositiveSmallIntegerField()
    dikirim_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['tanggal', 'jadwal__waktu_mulai', 'tahap']
        constraints = [
            models.UniqueConstraint(
                fields=['asleb', 'jadwal', 'tanggal', 'tahap'],
                name='unique_pengingat_absensi_asleb',
            ),
        ]
        verbose_name = 'Pengingat Absensi Aslab'
        verbose_name_plural = 'Pengingat Absensi Aslab'


class PengirimanNilaiDosen(models.Model):
    STATUS_MENUNGGU = 'menunggu'
    STATUS_TERKIRIM = 'terkirim'
    STATUS_CHOICES = [
        (STATUS_MENUNGGU, 'Menunggu pemeriksaan laboran'),
        (STATUS_TERKIRIM, 'Terkirim ke dosen'),
    ]

    matkul = models.ForeignKey('pendaftaran_asleb.MataKuliahAsleb', on_delete=models.PROTECT, related_name='pengiriman_nilai')
    periode = models.ForeignKey('pendaftaran_asleb.PeriodeAsleb', on_delete=models.PROTECT, related_name='pengiriman_nilai')
    snapshot_rows = models.JSONField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_MENUNGGU)
    diserahkan_oleh = models.ForeignKey('pengguna.Pengguna', on_delete=models.SET_NULL, null=True, related_name='nilai_diserahkan')
    diserahkan_pada = models.DateTimeField(auto_now_add=True)
    diperiksa_oleh = models.ForeignKey('pengguna.Pengguna', on_delete=models.SET_NULL, null=True, blank=True, related_name='nilai_diperiksa')
    email_tujuan = models.EmailField(blank=True)
    dikirim_pada = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['matkul', 'periode'], name='unique_pengiriman_nilai_per_periode')]
        ordering = ['-diserahkan_pada']


class ArsipRekapNilaiPraktikum(models.Model):
    matkul = models.ForeignKey(
        'pendaftaran_asleb.MataKuliahAsleb', on_delete=models.PROTECT,
        related_name='arsip_rekap_nilai',
    )
    periode = models.ForeignKey(
        'pendaftaran_asleb.PeriodeAsleb', on_delete=models.PROTECT,
        related_name='arsip_rekap_nilai',
    )
    rows = models.JSONField()
    jumlah_mahasiswa = models.PositiveIntegerField(default=0)
    nilai_terisi = models.PositiveIntegerField(default=0)
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-periode__mulai', 'matkul__nama', 'matkul__kelas']
        constraints = [
            models.UniqueConstraint(fields=['matkul', 'periode'], name='unique_arsip_rekap_nilai_per_periode'),
        ]
