from datetime import date
from io import BytesIO
from zipfile import ZipFile

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.pendaftaran_asleb.models import AslabAssignment, AslabSlot, MataKuliahAsleb, PeriodeAsleb
from apps.pengguna.models import Pengguna

from .models import ArsipRekapNilaiPraktikum, Asleb, BatchHonor, HonorAsleb, ItemBatchHonor


class AslebHistoryAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def create_user(nim, role='mahasiswa'):
            return Pengguna.objects.create(
                nama_pengguna=nim, nim_nik=nim, email=f'{nim}@example.com', password='test-password',
                no_hp='0800000000', alamat='Jakarta', fakultas='FTI', prodi='Informatika',
                gender='perempuan', role=role, is_verified=True,
            )

        def create_period(year):
            return PeriodeAsleb.objects.create(
                tahun=year, semester=1, mulai=date(year, 1, 1), selesai=date(year, 6, 30),
                pendaftaran_mulai=date(year - 1, 12, 1), pendaftaran_selesai=date(year - 1, 12, 31),
            )

        year = timezone.localdate().year - 1
        cls.period = create_period(year)
        cls.other_period = create_period(year - 1)
        cls.alumni = create_user('alumni-history')
        cls.other = create_user('other-history')
        cls.student = create_user('ordinary-student')
        cls.laboran = create_user('laboran-history', 'laboran')
        cls.course = MataKuliahAsleb.objects.create(kode='HIST-A', nama='Kelas Arsip A', dosen='Dosen', kelas='A')
        cls.other_course = MataKuliahAsleb.objects.create(kode='HIST-B', nama='Kelas Arsip B', dosen='Dosen', kelas='B')

        def create_asleb(user, course):
            asleb = Asleb.objects.create(
                nama=user.nama_pengguna, nim=user.nim_nik, no_hp=user.no_hp, email=user.email,
                program_studi=user.prodi, semester=5, status='nonaktif', periode_aktif=cls.period,
                matkul=str(course), tanggal_bergabung=cls.period.mulai,
            )
            slot = AslabSlot.objects.create(periode=cls.period, matkul=course, nomor=1)
            AslabAssignment.objects.create(slot=slot, asleb=asleb, status=AslabAssignment.STATUS_COMPLETED,
                                           mulai_pada=cls.period.mulai, berakhir_pada=cls.period.selesai)
            return asleb

        cls.asleb = create_asleb(cls.alumni, cls.course)
        cls.other_asleb = create_asleb(cls.other, cls.other_course)
        cls.archive = ArsipRekapNilaiPraktikum.objects.create(
            matkul=cls.course, periode=cls.period, rows=[['NIM', 'Nilai'], ['123', 85]],
        )
        cls.other_archive = ArsipRekapNilaiPraktikum.objects.create(
            matkul=cls.other_course, periode=cls.period, rows=[['NIM', 'Nilai'], ['456', 90]],
        )
        cls.other_period_archive = ArsipRekapNilaiPraktikum.objects.create(
            matkul=cls.course, periode=cls.other_period, rows=[['NIM', 'Nilai'], ['789', 90]],
        )
        cls.unpaid = HonorAsleb.objects.create(asleb=cls.asleb, bulan=cls.period.mulai, total_pertemuan=2,
                                               assigned_laboran=cls.laboran, diarsipkan_pada=timezone.now())
        cls.paid = HonorAsleb.objects.create(asleb=cls.asleb, bulan=cls.period.mulai.replace(month=2), total_pertemuan=1,
                                             status='dibayar', tanggal_transfer=cls.period.mulai.replace(month=3),
                                             pic_transfer='Laboran', bukti_transfer='honor_asleb/test.png')
        cls.other_honor = HonorAsleb.objects.create(asleb=cls.other_asleb, bulan=cls.period.mulai, total_pertemuan=5)

    def login(self, user):
        session = self.client.session
        session['pengguna_id'] = user.pk
        session.save()

    def test_alumni_sees_all_own_honors_and_sidebar(self):
        self.login(self.alumni)
        response = self.client.get(reverse('asleb:honor_list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual({row.pk for row in response.context['honor_list']}, {self.unpaid.pk, self.paid.pk})
        self.assertContains(response, 'Belum ditransfer')
        self.assertContains(response, 'honor_asleb/test.png')
        self.assertTrue(response.context['has_asleb_history'])
        monthly = self.client.get(reverse('asleb:honor_list'), {'bulan': self.unpaid.bulan.strftime('%Y-%m')})
        self.assertEqual([row.pk for row in monthly.context['honor_list']], [self.unpaid.pk])

    def test_archive_only_own_course_and_period_can_be_viewed_and_downloaded(self):
        self.login(self.alumni)
        response = self.client.get(reverse('asleb:praktikum_nilai_arsip_list'))
        self.assertEqual([row.pk for row in response.context['arsip_page']], [self.archive.pk])
        detail_url = reverse('asleb:praktikum_nilai_arsip_detail', args=[self.archive.pk])
        download_url = reverse('asleb:praktikum_nilai_arsip_download', args=[self.archive.pk])
        self.assertContains(self.client.get(detail_url), 'Arsip hanya-baca')
        self.assertEqual(self.client.post(detail_url, {'nilai': 100}).status_code, 405)
        download = self.client.get(download_url)
        self.assertEqual(download.status_code, 200)
        with ZipFile(BytesIO(download.content)) as workbook:
            self.assertIn('xl/worksheets/sheet1.xml', workbook.namelist())
        for archive in (self.other_archive, self.other_period_archive):
            for route in ('praktikum_nilai_arsip_detail', 'praktikum_nilai_arsip_download'):
                self.assertEqual(self.client.get(reverse(f'asleb:{route}', args=[archive.pk])).status_code, 404)
        self.assertRedirects(self.client.get(reverse('asleb:praktikum_mahasiswa_list')),
                             reverse('asleb:praktikum_nilai_arsip_list'))

    def test_ordinary_student_cannot_access_asleb_history(self):
        self.login(self.student)
        for route, args in (('honor_list', []), ('praktikum_nilai_arsip_list', []),
                            ('praktikum_nilai_arsip_download', [self.archive.pk])):
            self.assertRedirects(self.client.get(reverse(f'asleb:{route}', args=args)), reverse('dashboard:home'),
                                 fetch_redirect_response=False)

    def test_batch_paid_later_updates_original_month_without_counting_transfer_twice(self):
        self.login(self.alumni)
        batch = BatchHonor.objects.create(bulan=self.paid.bulan, laboran=self.laboran, dana_diterima=self.unpaid.jumlah)
        ItemBatchHonor.objects.create(
            batch=batch, honor=self.paid, nominal=self.unpaid.jumlah,
            rincian_jam=[{'source_id': self.unpaid.pk, 'hours': str(self.unpaid.total_jam_terealisasi),
                          'gross': str(self.unpaid.total_honor)}],
            dibayar_pada=timezone.now(), tanggal_transfer=self.paid.tanggal_transfer,
        )
        response = self.client.get(reverse('asleb:honor_list'))
        rows = {row.pk: row for row in response.context['honor_list']}
        self.assertEqual(rows[self.unpaid.pk].history_status, 'Dibayar')
        self.assertEqual(response.context['total_diterima'], f'Rp {self.paid.jumlah + self.unpaid.jumlah:,.0f}'.replace(',', '.'))

    def test_staff_can_filter_all_months_for_archived_honor(self):
        self.login(self.laboran)
        response = self.client.get(reverse('asleb:honor_list'), {'bulan': 'semua', 'status': 'diproses'})
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.unpaid.pk, [honor.pk for honor in response.context['honor_list']])
