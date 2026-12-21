from django.contrib.auth.hashers import identify_hasher, make_password
from django.db import models
from django.urls import reverse


class Fakultas(models.Model):
    nama = models.CharField(max_length=120, unique=True)
    aktif = models.BooleanField(default=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nama']
        verbose_name = 'Fakultas'
        verbose_name_plural = 'Fakultas'

    def __str__(self):
        return self.nama


class Prodi(models.Model):
    nama = models.CharField(max_length=120, unique=True)
    aktif = models.BooleanField(default=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nama']
        verbose_name = 'Prodi'
        verbose_name_plural = 'Prodi'

    def __str__(self):
        return self.nama


class Pengguna(models.Model):
    PRODI_BY_NIM_PREFIX = {
        '064': 'Informatika',
        '065': 'Sistem Informasi',
    }
    ROLE_CHOICES = [
        ('admin', 'Admin'),
        ('laboran', 'Laboran'),
        ('asisten_lab', 'Asisten Lab'),
        ('mahasiswa', 'Mahasiswa'),
    ]

    GENDER_CHOICES = [
        ('laki_laki', 'Laki-laki'),
        ('perempuan', 'Perempuan'),
    ]
    THEME_MODE_CHOICES = [
        ('light', 'Terang'),
        ('dark', 'Gelap'),
    ]
    BACKGROUND_MODE_CHOICES = [
        ('default', 'Default'),
        ('clean', 'Clean'),
        ('lab', 'Lab'),
        ('aurora', 'Aurora'),
        ('grid', 'Grid'),
        ('custom', 'Custom'),
    ]

    foto = models.ImageField(upload_to='pengguna/', blank=True, null=True)
    wajib_ganti_foto = models.BooleanField(default=False)
    cover_image = models.ImageField('Foto sampul', upload_to='pengguna/covers/', blank=True, null=True)
    cv = models.FileField('CV', upload_to='pengguna/cv/', blank=True, null=True)
    kode_pengguna = models.CharField(max_length=10, unique=True, blank=True, editable=False)
    nama_pengguna = models.CharField(max_length=150)
    nim_nik = models.CharField('NIM/NIK', max_length=40, unique=True)
    email = models.EmailField(unique=True)
    password = models.CharField(max_length=128)
    session_version = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    no_hp = models.CharField('No HP', max_length=30)
    alamat = models.TextField()
    fakultas = models.CharField(max_length=120)
    prodi = models.CharField(max_length=120)
    gender = models.CharField(max_length=20, choices=GENDER_CHOICES)
    role = models.CharField(max_length=30, choices=ROLE_CHOICES, default='mahasiswa')
    is_verified = models.BooleanField('Terverifikasi', default=True)
    must_change_password = models.BooleanField('Wajib ganti password', default=False)
    theme_mode = models.CharField(max_length=20, choices=THEME_MODE_CHOICES, default='light')
    background_mode = models.CharField(max_length=20, choices=BACKGROUND_MODE_CHOICES, default='default')
    background_image = models.ImageField(upload_to='pengguna/backgrounds/', blank=True, null=True)
    ringkasan_profesional = models.TextField('Tentang', blank=True)
    keahlian = models.TextField('Keahlian', blank=True, help_text='Pisahkan setiap keahlian dengan koma.')
    notifikasi_dibaca_pada = models.DateTimeField(blank=True, null=True)
    terakhir_aktif_pada = models.DateTimeField(blank=True, null=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nama_pengguna']
        verbose_name = 'Pengguna'
        verbose_name_plural = 'Pengguna'

    def save(self, *args, **kwargs):
        inferred_prodi = self.PRODI_BY_NIM_PREFIX.get((self.nim_nik or '').strip()[:3])
        if inferred_prodi:
            self.prodi = inferred_prodi
        if self.password and not self.password_is_hashed():
            self.password = make_password(self.password)

        super().save(*args, **kwargs)

        if not self.kode_pengguna:
            self.kode_pengguna = f'USR-{self.id:06d}'
            super().save(update_fields=['kode_pengguna'])

    def password_is_hashed(self):
        try:
            identify_hasher(self.password)
        except ValueError:
            return False

        return True

    @classmethod
    def infer_prodi_from_nim(cls, nim_nik):
        return cls.PRODI_BY_NIM_PREFIX.get((nim_nik or '').strip()[:3], '')

    def get_absolute_url(self):
        return reverse('pengguna:detail', args=[self.pk])

    def __str__(self):
        return f'{self.kode_pengguna or "USR"} - {self.nama_pengguna}'


class KoneksiPengguna(models.Model):
    pengikut = models.ForeignKey(
        Pengguna, on_delete=models.CASCADE, related_name='koneksi_diikuti'
    )
    mengikuti = models.ForeignKey(
        Pengguna, on_delete=models.CASCADE, related_name='koneksi_pengikut'
    )
    dibuat_pada = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['pengikut', 'mengikuti'], name='unique_koneksi_pengguna'
            ),
            models.CheckConstraint(
                condition=~models.Q(pengikut=models.F('mengikuti')),
                name='koneksi_pengguna_bukan_diri_sendiri',
            ),
        ]
        ordering = ['-dibuat_pada']

    def __str__(self):
        return f'{self.pengikut} mengikuti {self.mengikuti}'


class PesanPribadi(models.Model):
    JENIS_CHOICES = [('teks', 'Teks'), ('stiker', 'Stiker')]
    pengirim = models.ForeignKey(Pengguna, on_delete=models.PROTECT, related_name='pesan_terkirim')
    penerima = models.ForeignKey(Pengguna, on_delete=models.PROTECT, related_name='pesan_diterima')
    isi = models.TextField(max_length=2000)
    jenis = models.CharField(max_length=10, choices=JENIS_CHOICES, default='teks')
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    dibaca_pada = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['dibuat_pada', 'pk']
        indexes = [
            models.Index(fields=['pengirim', 'penerima', 'dibuat_pada']),
            models.Index(fields=['penerima', 'pengirim', 'dibaca_pada']),
        ]

    def __str__(self):
        return f'Pesan {self.pengirim_id} ke {self.penerima_id}'


class PengalamanPengguna(models.Model):
    KATEGORI_CHOICES = [
        ('pengalaman', 'Pengalaman'),
        ('pendidikan', 'Pendidikan'),
        ('organisasi', 'Organisasi'),
        ('proyek', 'Proyek'),
        ('sertifikasi', 'Lisensi & Sertifikasi'),
    ]

    pengguna = models.ForeignKey(Pengguna, on_delete=models.CASCADE, related_name='pengalaman')
    kategori = models.CharField(max_length=20, choices=KATEGORI_CHOICES, default='pengalaman')
    jabatan = models.CharField(max_length=150)
    organisasi = models.CharField(max_length=150)
    bidang_studi = models.CharField(max_length=150, blank=True)
    lokasi = models.CharField(max_length=150, blank=True)
    teknologi = models.CharField(max_length=250, blank=True)
    tautan = models.URLField('Tautan', blank=True)
    nomor_kredensial = models.CharField(max_length=120, blank=True)
    file_sertifikat = models.FileField(
        upload_to='pengguna/sertifikat/',
        blank=True,
    )
    sertifikat_asleb = models.ForeignKey(
        'pendaftaran_asleb.SertifikatAsleb', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='pengalaman',
    )
    tanggal_mulai = models.DateField()
    tanggal_selesai = models.DateField(blank=True, null=True)
    masih_berjalan = models.BooleanField(default=False)
    deskripsi = models.TextField(blank=True)
    otomatis = models.BooleanField(default=False, editable=False)
    source_key = models.CharField(max_length=100, blank=True, unique=True, null=True, editable=False)
    jenjang_pendidikan = models.CharField(max_length=20, blank=True)
    sekolah = models.ForeignKey(
        'School',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='riwayat_pendidikan',
    )
    sekolah_npsn = models.CharField(max_length=20, blank=True)
    sekolah_snapshot = models.CharField(max_length=180, blank=True)
    nama_sekolah_manual = models.CharField(max_length=180, blank=True)
    nilai_akhir = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-masih_berjalan', '-tanggal_mulai', '-pk']
        verbose_name = 'Pengalaman Pengguna'
        verbose_name_plural = 'Pengalaman Pengguna'

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.masih_berjalan:
            self.tanggal_selesai = None
        elif not self.tanggal_selesai:
            raise ValidationError({'tanggal_selesai': 'Tanggal selesai wajib diisi jika kegiatan sudah berakhir.'})
        elif self.tanggal_selesai < self.tanggal_mulai:
            raise ValidationError({'tanggal_selesai': 'Tanggal selesai tidak boleh lebih awal dari tanggal mulai.'})

        if self.file_sertifikat:
            extension = self.file_sertifikat.name.rsplit('.', 1)[-1].lower()
            if extension not in {'pdf', 'jpg', 'jpeg', 'png'}:
                raise ValidationError({'file_sertifikat': 'File sertifikat harus berformat PDF, JPG, JPEG, atau PNG.'})
            if self.file_sertifikat.size > 5 * 1024 * 1024:
                raise ValidationError({'file_sertifikat': 'Ukuran file sertifikat maksimal 5 MB.'})

    def __str__(self):
        return f'{self.jabatan} - {self.organisasi}'

    @property
    def nama_pendidikan_display(self):
        return self.sekolah_snapshot or self.nama_sekolah_manual or self.organisasi


class School(models.Model):
    LEVEL_CHOICES = [
        ('SD', 'SD'),
        ('SMP', 'SMP'),
        ('SMA', 'SMA'),
        ('SMK', 'SMK'),
    ]
    STATUS_CHOICES = [
        ('negeri', 'Negeri'),
        ('swasta', 'Swasta'),
        ('lainnya', 'Lainnya'),
    ]

    npsn = models.CharField(max_length=20, unique=True)
    nama = models.CharField(max_length=180, db_index=True)
    jenjang = models.CharField(max_length=20, choices=LEVEL_CHOICES, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='lainnya')
    provinsi = models.CharField(max_length=120, blank=True, db_index=True)
    kabupaten_kota = models.CharField(max_length=120, blank=True, db_index=True)
    kecamatan = models.CharField(max_length=120, blank=True)
    alamat = models.CharField(max_length=260, blank=True)
    aktif = models.BooleanField(default=True)
    dibuat_pada = models.DateTimeField(auto_now_add=True)
    diperbarui_pada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nama']
        indexes = [
            models.Index(fields=['npsn']),
            models.Index(fields=['jenjang', 'nama']),
            models.Index(fields=['provinsi', 'kabupaten_kota']),
        ]
        verbose_name = 'Sekolah'
        verbose_name_plural = 'Sekolah'

    def __str__(self):
        return f'{self.nama} ({self.npsn})'
