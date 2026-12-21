from datetime import date, time, timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import override_script_prefix
from django.utils import timezone
from django.urls import reverse

from apps.asleb.models import Asleb, PesertaPraktikum
from apps.pengguna.models import Pengguna
from apps.inventaris.models import Barang
from apps.peminjaman.models import PeminjamanAlat
from apps.pendaftaran_asleb.models import MataKuliahAsleb, PendaftaranAsleb, PengaturanPendaftaranAsleb
from apps.kalender.context_processors import get_unread_notification_count, get_unread_peminjaman_notification_count
from apps.jadwal.models import JadwalPraktikum
from apps.ruangan.models import RuanganLab

from .models import EmailPerayaanTerkirim, KegiatanKalender, Notifikasi
from .realtime import send_peminjaman_status_update, send_user_notification, user_group_name
from .utils import get_perayaan_calendar_events, get_perayaan_notifications
from project_laboran.asgi import application


class PerayaanEmailTests(TestCase):
    def setUp(self):
        self.pengguna = Pengguna.objects.create(
            nama_pengguna='Siti', nim_nik='0640020999',
            email='siti@std.trisakti.ac.id', password='rahasia123',
            no_hp='081200000999', alamat='Jakarta', fakultas='FTI',
            prodi='Informatika', gender='perempuan', role='mahasiswa',
        )

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    @patch('apps.kalender.management.commands.send_perayaan_emails.timezone.localdate', return_value=date(2026, 11, 25))
    def test_hari_h_mengirim_sekali_dan_menampilkan_ucapan(self, _today):
        call_command('send_perayaan_emails')
        call_command('send_perayaan_emails')

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Hari Guru Nasional', mail.outbox[0].subject)
        self.assertIn('Siti', mail.outbox[0].body)
        self.assertEqual(EmailPerayaanTerkirim.objects.count(), 1)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    @patch('apps.kalender.management.commands.send_perayaan_emails.timezone.localdate', return_value=date(2026, 11, 26))
    def test_di_luar_hari_perayaan_tidak_mengirim(self, _today):
        call_command('send_perayaan_emails')
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    @patch('apps.kalender.management.commands.send_perayaan_emails.timezone.localdate', return_value=date(2026, 5, 12))
    def test_peringatan_trisakti_memakai_bahasa_mengenang(self, _today):
        call_command('send_perayaan_emails')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Mengenang', mail.outbox[0].subject)
        self.assertNotIn('Selamat', mail.outbox[0].body)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    @patch('apps.kalender.management.commands.send_perayaan_emails.timezone.localdate', return_value=date(2026, 11, 25))
    def test_akun_belum_terverifikasi_tidak_menerima_email(self, _today):
        self.pengguna.is_verified = False
        self.pengguna.save(update_fields=['is_verified'])
        call_command('send_perayaan_emails')
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    @patch('apps.kalender.management.commands.send_perayaan_emails.send_branded_email', side_effect=RuntimeError('SMTP gagal'))
    @patch('apps.kalender.management.commands.send_perayaan_emails.timezone.localdate', return_value=date(2026, 11, 25))
    def test_gagal_kirim_tidak_mencatat_sebagai_terkirim(self, _today, _send):
        with self.assertRaises(RuntimeError):
            call_command('send_perayaan_emails')
        self.assertFalse(EmailPerayaanTerkirim.objects.exists())


class NotificationRealtimeTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Realtime', nim_nik='0640020991',
            email='realtime1@std.trisakti.ac.id', password='rahasia123',
            no_hp='081200000991', alamat='Jakarta', fakultas='FTI',
            prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        self.mahasiswa_lain = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Realtime Lain', nim_nik='0640020992',
            email='realtime2@std.trisakti.ac.id', password='rahasia123',
            no_hp='081200000992', alamat='Jakarta', fakultas='FTI',
            prodi='Informatika', gender='perempuan', role='mahasiswa',
        )

    def session_headers(self, pengguna):
        session = SessionStore()
        session['pengguna_id'] = pengguna.pk
        session.save()
        return [
            (b'origin', b'https://testserver'),
            (b'cookie', f'{settings.SESSION_COOKIE_NAME}={session.session_key}'.encode()),
        ]

    def test_websocket_notifikasi_menolak_pengguna_tanpa_login(self):
        async def scenario():
            socket = WebsocketCommunicator(application, '/ws/notifikasi/', headers=[(b'origin', b'https://testserver')])
            connected, close_code = await socket.connect()
            self.assertFalse(connected)
            self.assertEqual(close_code, 4401)

        async_to_sync(scenario)()

    def test_origin_di_luar_labhub_ditolak(self):
        headers = self.session_headers(self.mahasiswa)
        headers[0] = (b'origin', b'https://other.invalid')

        async def scenario():
            socket = WebsocketCommunicator(application, '/ws/notifikasi/', headers=headers)
            connected, _ = await socket.connect()
            self.assertFalse(connected)
            await socket.disconnect()

        async_to_sync(scenario)()

    def test_logout_hanya_menutup_websocket_browser_yang_keluar(self):
        from channels.db import database_sync_to_async

        session = self.client.session
        session['pengguna_id'] = self.mahasiswa.pk
        session.save()
        headers = [
            (b'origin', b'https://testserver'),
            (b'cookie', f'{settings.SESSION_COOKIE_NAME}={session.session_key}'.encode()),
        ]
        other_headers = self.session_headers(self.mahasiswa)

        async def scenario():
            browser = WebsocketCommunicator(application, '/ws/notifikasi/', headers=headers)
            other = WebsocketCommunicator(application, '/ws/notifikasi/', headers=other_headers)
            for socket in (browser, other):
                self.assertTrue((await socket.connect())[0])
                await socket.receive_json_from()
            response = await database_sync_to_async(self.client.post)(reverse('pengguna:logout'))
            self.assertEqual(response.status_code, 302)
            self.assertEqual((await browser.receive_output())['code'], 4401)
            await other.send_json_to({'action': 'heartbeat'})
            self.assertEqual((await other.receive_json_from())['payload']['event'], 'presence.updated')
            await browser.disconnect()
            await other.disconnect()

        async_to_sync(scenario)()

    def test_notifikasi_berhenti_ketika_password_berubah(self):
        from channels.db import database_sync_to_async
        from apps.pengguna.sessions import change_password

        headers = self.session_headers(self.mahasiswa)

        async def scenario():
            socket = WebsocketCommunicator(application, '/ws/notifikasi/', headers=headers)
            connected, _ = await socket.connect()
            self.assertTrue(connected)
            await socket.receive_json_from()
            await database_sync_to_async(change_password)(self.mahasiswa, 'sandiBaru-2026')
            event = await socket.receive_output()
            self.assertEqual(event['type'], 'websocket.close')
            self.assertEqual(event['code'], 4401)
            await socket.disconnect()

        async_to_sync(scenario)()

    @override_settings(FORCE_SCRIPT_NAME='/labhub')
    def test_websocket_notifikasi_berjalan_di_bawah_prefix_aplikasi(self):
        headers = self.session_headers(self.mahasiswa)

        async def scenario():
            socket = WebsocketCommunicator(application, '/labhub/ws/notifikasi/', headers=headers)
            connected, _ = await socket.connect()
            self.assertTrue(connected)
            payload = await socket.receive_json_from()
            self.assertEqual(payload['payload']['event'], 'notification.sync')
            await socket.disconnect()

        async_to_sync(scenario)()

    def test_event_pribadi_tidak_bocor_ke_pengguna_lain(self):
        owner_headers = self.session_headers(self.mahasiswa)
        other_headers = self.session_headers(self.mahasiswa_lain)

        async def scenario():
            owner_socket = WebsocketCommunicator(
                application, '/ws/notifikasi/', headers=owner_headers
            )
            other_socket = WebsocketCommunicator(
                application, '/ws/notifikasi/', headers=other_headers
            )
            owner_connected, _ = await owner_socket.connect()
            other_connected, _ = await other_socket.connect()
            self.assertTrue(owner_connected)
            self.assertTrue(other_connected)
            await owner_socket.receive_json_from()
            await other_socket.receive_json_from()

            await get_channel_layer().group_send(user_group_name(self.mahasiswa.pk), {
                'type': 'realtime.event',
                'payload': {'title': 'Khusus pemilik akun'},
            })
            payload = await owner_socket.receive_json_from()
            self.assertEqual(payload['payload']['title'], 'Khusus pemilik akun')
            self.assertTrue(await other_socket.receive_nothing(timeout=0.1))
            await owner_socket.disconnect()
            await other_socket.disconnect()

        async_to_sync(scenario)()

    def test_websocket_notifikasi_mengirim_jumlah_awal(self):
        Notifikasi.objects.create(
            pengguna=self.mahasiswa,
            source_key='initial-unread',
            judul='Belum dibaca',
            tanggal=date.today(),
            source_updated_at=timezone.now(),
        )
        headers = self.session_headers(self.mahasiswa)

        async def scenario():
            socket = WebsocketCommunicator(application, '/ws/notifikasi/', headers=headers)
            connected, _ = await socket.connect()
            self.assertTrue(connected)

            payload = await socket.receive_json_from()
            self.assertEqual(payload['type'], 'notification')
            self.assertEqual(payload['payload']['event'], 'notification.sync')
            self.assertEqual(payload['payload']['unread_count'], 1)
            self.assertTrue(payload['payload']['silent'])

            await socket.disconnect()

        async_to_sync(scenario)()

    def test_heartbeat_menandai_pengguna_aktif(self):
        headers = self.session_headers(self.mahasiswa)

        async def scenario():
            socket = WebsocketCommunicator(application, '/ws/notifikasi/', headers=headers)
            connected, _ = await socket.connect()
            self.assertTrue(connected)
            await socket.receive_json_from()
            await socket.send_json_to({'action': 'heartbeat'})
            payload = await socket.receive_json_from()
            self.assertEqual(payload['payload']['event'], 'presence.updated')
            self.assertEqual(payload['payload']['user_id'], self.mahasiswa.pk)
            await socket.disconnect()

        async_to_sync(scenario)()
        self.mahasiswa.refresh_from_db()
        self.assertIsNotNone(self.mahasiswa.terakhir_aktif_pada)

    def test_notifikasi_realtime_tetap_disimpan_tanpa_socket_aktif(self):
        sent = send_user_notification(self.mahasiswa.pk, {
            'event': 'test.persisted',
            'source_key': 'realtime-test:persisted',
            'title': 'Notifikasi tersimpan',
            'message': 'Riwayat tetap tersedia setelah login ulang.',
            'related_url': '/',
        })

        self.assertTrue(sent)
        notification = Notifikasi.objects.get(
            pengguna=self.mahasiswa,
            source_key='realtime-test:persisted',
        )
        self.assertEqual(notification.judul, 'Notifikasi tersimpan')
        self.assertIsNone(notification.dibaca_pada)

    def test_notifikasi_status_peminjaman_tidak_memicu_reload_halamaan(self):
        barang = Barang.objects.create(nama='Kamera Realtime', jumlah=1)
        peminjaman = PeminjamanAlat.objects.create(
            barang=barang,
            nama_peminjam=self.mahasiswa.nama_pengguna,
            nim=self.mahasiswa.nim_nik,
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='dipinjam',
        )

        send_peminjaman_status_update(peminjaman)

        notification = Notifikasi.objects.get(
            pengguna=self.mahasiswa,
            source_key=f'peminjaman:{peminjaman.pk}:dipinjam',
        )
        self.assertEqual(notification.judul, 'Peminjaman disetujui')

    def test_ringkasan_notifikasi_mengembalikan_jumlah_unread(self):
        Notifikasi.objects.create(
            pengguna=self.mahasiswa,
            source_key='summary-unread',
            judul='Ringkasan belum dibaca',
            tanggal=date.today(),
            source_updated_at=timezone.now(),
        )
        session = self.client.session
        session['pengguna_id'] = self.mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_summary'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        expected_unread = Notifikasi.objects.filter(
            pengguna=self.mahasiswa,
            dibaca_pada__isnull=True,
        ).count()
        self.assertEqual(payload['unread_count'], expected_unread)
        self.assertTrue(Notifikasi.objects.filter(
            pengguna=self.mahasiswa,
            source_key='summary-unread',
            dibaca_pada__isnull=True,
        ).exists())


class KalenderViewsTests(TestCase):
    def setUp(self):
        self.admin = Pengguna.objects.create(
            nama_pengguna='Lab Admin',
            nim_nik='ADM-KALENDER',
            email='admin-kalender@example.com',
            password='rahasia123',
            no_hp='081234567801',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='admin',
        )
        self.laboran = Pengguna.objects.create(
            nama_pengguna='Lab Laboran',
            nim_nik='LAB-KALENDER',
            email='laboran-kalender@example.com',
            password='rahasia123',
            no_hp='081234567802',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = self.admin.pk
        session.save()

        KegiatanKalender.objects.create(
            judul='Praktikum Jaringan',
            tanggal=date.today() + timedelta(days=1),
            waktu_mulai=time(9, 0),
            waktu_selesai=time(11, 0),
            lokasi='Lab Sistem Keamanan Informasi',
            tampilkan_notifikasi=True,
        )
        self.barang = Barang.objects.create(nama='Kamera', kode_barang='CAM-001', jumlah=1, kondisi='baik')

    def test_kalender_page_loads(self):
        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kalender Kegiatan')
        self.assertContains(response, 'Tambah Kegiatan')
        self.assertContains(response, 'Hari Perayaan Otomatis')
        self.assertContains(response, 'Peringatan Universitas Trisakti')
        self.assertContains(response, 'Keterangan Notifikasi')
        self.assertContains(response, 'Hari Kemerdekaan Republik Indonesia')
        self.assertContains(response, 'Hari Guru Nasional')
        self.assertContains(response, 'Peringatan Tragedi Trisakti')
        self.assertContains(response, 'Dies Natalis Universitas Trisakti')

    def test_agenda_terdekat_tidak_menampilkan_kegiatan_yang_sudah_lewat(self):
        kegiatan_lama = KegiatanKalender.objects.create(
            judul='Kegiatan September yang Sudah Lewat',
            tanggal=timezone.localdate() - timedelta(days=10),
            waktu_mulai=time(8, 0),
            waktu_selesai=time(9, 0),
            lokasi='Gedung Lama',
        )

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(kegiatan_lama, response.context['upcoming_kegiatan'])
        self.assertContains(response, 'Kegiatan September yang Sudah Lewat')
        self.assertContains(response, 'Praktikum Jaringan')

    def test_kalender_dark_mode_dioptimalkan(self):
        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertContains(response, 'html[data-theme="dark"] .calendar-shell')
        self.assertContains(response, 'html[data-theme="dark"] .fc .fc-button')
        self.assertContains(response, 'html[data-theme="dark"] .fc-theme-standard .fc-scrollgrid')
        self.assertContains(response, 'html[data-theme="dark"] .fc .fc-scrollgrid-section-header > th')
        self.assertContains(response, 'html[data-theme="dark"] .fc .fc-daygrid-day')
        self.assertContains(response, 'background: rgba(15, 23, 42, 0.66) !important;')
        self.assertContains(response, 'html[data-theme="dark"] .fc .fc-popover')
        self.assertContains(response, 'html[data-theme="dark"] .calendar-scroll::-webkit-scrollbar-thumb')
        self.assertContains(response, 'border-color: rgba(71, 85, 105, 0.30) !important;')

    def test_form_kegiatan_dark_mode_dioptimalkan(self):
        response = self.client.get(reverse('kalender:kegiatan_create'))

        self.assertContains(response, 'calendar-form-page')
        self.assertContains(response, 'html[data-theme="dark"] .calendar-form-page .calendar-form-header')
        self.assertContains(response, 'html[data-theme="dark"] .kalender-form input[type="date"]')
        self.assertContains(response, 'html[data-theme="dark"] .kalender-form input[type="date"]::-webkit-calendar-picker-indicator')
        self.assertContains(response, 'html[data-theme="dark"] .notification-toggle')
        self.assertContains(response, 'html[data-theme="dark"] .role-panel')
        self.assertContains(response, 'html[data-theme="dark"] .role-choice:has(input[type="checkbox"]:checked)')

    def test_mahasiswa_kalender_hanya_menampilkan_agenda_terdekat(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Agenda Terdekat')
        self.assertContains(response, 'Tambah Kegiatan')
        self.assertContains(response, 'Kegiatan Pribadi')
        self.assertNotContains(response, 'Hari Perayaan Otomatis')
        self.assertNotContains(response, 'Peringatan Universitas Trisakti')
        self.assertNotContains(response, 'Keterangan Notifikasi')

    def test_asisten_lab_kalender_sama_seperti_mahasiswa(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Asisten Lab',
            nim_nik='ASL-001',
            email='asisten@example.com',
            password='rahasia123',
            no_hp='081111111112',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Agenda Terdekat')
        self.assertContains(response, 'Tambah Kegiatan')
        self.assertNotContains(response, 'Jadwal Praktikum Saya')
        self.assertNotContains(response, 'Hari Perayaan Otomatis')
        self.assertNotContains(response, 'Peringatan Universitas Trisakti')
        self.assertNotContains(response, 'Keterangan Notifikasi')

    def test_jadwal_mahasiswa_tidak_muncul_di_menu_kalender(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Kalender', nim_nik='0640020009',
            email='0640020009@std.trisakti.ac.id', password='rahasia123',
            no_hp='081234560009', alamat='Jakarta', fakultas='Teknologi Industri',
            prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='KAL-PESERTA', nama='Komputasi Awan', dosen='Dosen Cloud', kelas='TIF-02'
        )
        ruangan = RuanganLab.objects.create(nama='Lab Kalender', kode='LAB-KAL-PESERTA', kapasitas=20)
        PesertaPraktikum.objects.create(
            matkul=matkul, pengguna=mahasiswa, nim=mahasiswa.nim_nik, nama=mahasiswa.nama_pengguna
        )
        JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul), kelas=matkul.kelas, ruangan=ruangan,
            pengampu=matkul.dosen, hari='rabu', waktu_mulai=time(10),
            waktu_selesai=time(12), status=JadwalPraktikum.STATUS_DITERIMA,
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        event_titles = [event['title'] for event in response.context['calendar_events']]
        self.assertNotIn(f'Praktikum {matkul}', event_titles)
        self.assertNotContains(response, str(matkul))

    def test_admin_bisa_share_kegiatan_ke_role_tertentu(self):
        response = self.client.post(reverse('kalender:kegiatan_create'), {
            'judul': 'Briefing Praktikum',
            'tanggal': date.today() + timedelta(days=2),
            'waktu_mulai': '09:00',
            'waktu_selesai': '10:00',
            'lokasi': 'Lab Pemrograman',
            'deskripsi': 'Briefing untuk asisten lab.',
            'tampilkan_notifikasi': 'on',
            'target_role': ['asisten_lab', 'laboran'],
        })

        self.assertRedirects(response, reverse('kalender:kegiatan_list'))
        kegiatan = KegiatanKalender.objects.get(judul='Briefing Praktikum')
        self.assertEqual(kegiatan.target_role_list, ['asisten_lab', 'laboran'])
        self.assertEqual(kegiatan.target_role_display, 'Asisten Lab, Laboran')

    def test_laboran_event_lab_otomatis_terlihat_oleh_aslab_dan_pengelola(self):
        room = RuanganLab.objects.create(nama='Lab Event', kode='LAB-EVENT', kapasitas=20)
        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()

        response = self.client.post(reverse('kalender:kegiatan_create'), {
            'judul': 'Seminar di lab',
            'tanggal': date.today() + timedelta(days=2),
            'waktu_mulai': '09:00', 'waktu_selesai': '10:00',
            'ruangan': room.pk,
        })

        self.assertRedirects(response, reverse('kalender:kegiatan_list'))
        event = KegiatanKalender.objects.get(judul='Seminar di lab')
        self.assertEqual(event.ruangan, room)
        self.assertTrue({'admin', 'laboran', 'asisten_lab'} <= set(event.target_role_list))

    def test_booking_mingguan_satu_semester_membuat_setiap_pekan(self):
        room = RuanganLab.objects.create(nama='Lab Semester', kode='LAB-SEMESTER', kapasitas=20)
        start = date(2026, 9, 23)
        response = self.client.post(reverse('kalender:kegiatan_create'), {
            'judul': 'Booking semester', 'tanggal': start.isoformat(),
            'tanggal_akhir': date(2026, 10, 14).isoformat(),
            'ulang_mingguan': 'on', 'waktu_mulai': '13:00',
            'waktu_selesai': '15:00', 'ruangan': room.pk,
        })
        self.assertRedirects(response, reverse('kalender:kegiatan_list'))
        self.assertEqual(
            list(KegiatanKalender.objects.filter(judul='Booking semester').values_list('tanggal', flat=True)),
            [start + timedelta(weeks=week) for week in range(4)],
        )

    def test_booking_mingguan_bentrok_tidak_menyimpan_sebagian(self):
        room = RuanganLab.objects.create(nama='Lab Bentrok Semester', kode='LAB-BENTROK-SEM', kapasitas=20)
        KegiatanKalender.objects.create(
            judul='Sudah dibooking', tanggal=date(2026, 9, 30),
            waktu_mulai=time(14), waktu_selesai=time(16), ruangan=room,
        )
        response = self.client.post(reverse('kalender:kegiatan_create'), {
            'judul': 'Booking semester', 'tanggal': '2026-09-23',
            'tanggal_akhir': '2026-10-14', 'ulang_mingguan': 'on',
            'waktu_mulai': '13:00', 'waktu_selesai': '15:00', 'ruangan': room.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'bentrok')
        self.assertFalse(KegiatanKalender.objects.filter(judul='Booking semester').exists())

    def test_mahasiswa_tidak_bisa_memesan_lab_melalui_event_pribadi(self):
        room = RuanganLab.objects.create(nama='Lab Privat', kode='LAB-PRIVAT', kapasitas=20)
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa', nim_nik='MHS-EVENT', email='mhs-event@example.com',
            password='secret', no_hp='08123', alamat='Jakarta', fakultas='FTI',
            prodi='Informatika', gender='laki_laki', role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.post(reverse('kalender:kegiatan_create'), {
            'judul': 'Catatan pribadi',
            'tanggal': date.today() + timedelta(days=2),
            'waktu_mulai': '09:00', 'waktu_selesai': '10:00',
            'ruangan': room.pk,
        })

        self.assertRedirects(response, reverse('kalender:kegiatan_list'))
        self.assertIsNone(KegiatanKalender.objects.get(judul='Catatan pribadi').ruangan_id)

    def test_mahasiswa_membuat_kegiatan_pribadi(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti.private@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.post(reverse('kalender:kegiatan_create'), {
            'judul': 'Belajar Struktur Data',
            'tanggal': date.today() + timedelta(days=2),
            'waktu_mulai': '19:00',
            'waktu_selesai': '20:00',
            'lokasi': 'Rumah',
            'deskripsi': 'Catatan pribadi.',
            'tampilkan_notifikasi': 'on',
            'target_role': ['admin', 'laboran', 'mahasiswa'],
        })

        self.assertRedirects(response, reverse('kalender:kegiatan_list'))
        kegiatan = KegiatanKalender.objects.get(judul='Belajar Struktur Data')
        self.assertEqual(kegiatan.dibuat_oleh, mahasiswa)
        self.assertEqual(kegiatan.target_role, '')

    def test_mahasiswa_tidak_melihat_kegiatan_pribadi_mahasiswa_lain(self):
        pemilik = Pengguna.objects.create(
            nama_pengguna='Pemilik Agenda',
            nim_nik='2201010',
            email='pemilik@example.com',
            password='rahasia123',
            no_hp='081111111110',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        penonton = Pengguna.objects.create(
            nama_pengguna='Penonton Agenda',
            nim_nik='2201011',
            email='penonton@example.com',
            password='rahasia123',
            no_hp='081111111119',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        KegiatanKalender.objects.create(
            judul='Agenda Pribadi Pemilik',
            tanggal=date.today() + timedelta(days=3),
            waktu_mulai=time(8, 0),
            dibuat_oleh=pemilik,
        )
        KegiatanKalender.objects.create(
            judul='Pengumuman Untuk Mahasiswa',
            tanggal=date.today() + timedelta(days=3),
            waktu_mulai=time(9, 0),
            target_role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = penonton.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertNotContains(response, 'Agenda Pribadi Pemilik')
        self.assertContains(response, 'Pengumuman Untuk Mahasiswa')

    def test_asisten_lab_tidak_melihat_kegiatan_pribadi_asisten_lab_lain(self):
        pemilik = Pengguna.objects.create(
            nama_pengguna='Aslab Pemilik',
            nim_nik='2203010',
            email='aslab-pemilik@example.com',
            password='rahasia123',
            no_hp='081333333310',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        penonton = Pengguna.objects.create(
            nama_pengguna='Aslab Penonton',
            nim_nik='2203011',
            email='aslab-penonton@example.com',
            password='rahasia123',
            no_hp='081333333311',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        KegiatanKalender.objects.create(
            judul='Catatan Praktikum Pribadi',
            tanggal=date.today() + timedelta(days=4),
            waktu_mulai=time(14, 0),
            dibuat_oleh=pemilik,
            target_role='asisten_lab',
        )
        KegiatanKalender.objects.create(
            judul='Briefing Untuk Semua Aslab',
            tanggal=date.today() + timedelta(days=4),
            waktu_mulai=time(15, 0),
            dibuat_oleh=self.laboran,
            target_role='asisten_lab',
        )
        session = self.client.session
        session['pengguna_id'] = penonton.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertNotContains(response, 'Catatan Praktikum Pribadi')
        self.assertContains(response, 'Briefing Untuk Semua Aslab')

    def test_admin_tidak_melihat_kegiatan_pribadi_pengguna_lain(self):
        pemilik = Pengguna.objects.create(
            nama_pengguna='Pemilik Agenda Admin Hidden',
            nim_nik='2204010',
            email='pemilik-admin-hidden@example.com',
            password='rahasia123',
            no_hp='081444444410',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        private_kegiatan = KegiatanKalender.objects.create(
            judul='Agenda Pribadi Tidak Untuk Admin',
            tanggal=date.today() + timedelta(days=2),
            waktu_mulai=time(7, 30),
            dibuat_oleh=pemilik,
            tampilkan_notifikasi=True,
        )
        shared_kegiatan = KegiatanKalender.objects.create(
            judul='Agenda Operasional Admin',
            tanggal=date.today() + timedelta(days=2),
            waktu_mulai=time(8, 30),
            dibuat_oleh=self.admin,
            target_role='admin,laboran',
        )

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertNotContains(response, private_kegiatan.judul)
        self.assertContains(response, shared_kegiatan.judul)
        self.assertEqual(
            self.client.get(reverse('kalender:kegiatan_detail', args=[private_kegiatan.pk])).status_code,
            404,
        )

    def test_laboran_tidak_melihat_kegiatan_pribadi_admin_lain(self):
        laboran = Pengguna.objects.create(
            nama_pengguna='Laboran Penonton Kalender',
            nim_nik='LAB-KALENDER-PENONTON',
            email='laboran-penonton-kalender@example.com',
            password='rahasia123',
            no_hp='081555555510',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='laboran',
        )
        private_kegiatan = KegiatanKalender.objects.create(
            judul='Catatan Pribadi Admin Kalender',
            tanggal=date.today() + timedelta(days=2),
            waktu_mulai=time(10, 0),
            dibuat_oleh=self.admin,
            tampilkan_notifikasi=True,
        )
        shared_kegiatan = KegiatanKalender.objects.create(
            judul='Agenda Dibagikan Untuk Laboran',
            tanggal=date.today() + timedelta(days=2),
            waktu_mulai=time(11, 0),
            dibuat_oleh=self.admin,
            target_role='laboran',
        )
        session = self.client.session
        session['pengguna_id'] = laboran.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertNotContains(response, private_kegiatan.judul)
        self.assertContains(response, shared_kegiatan.judul)
        self.assertEqual(
            self.client.get(reverse('kalender:kegiatan_detail', args=[private_kegiatan.pk])).status_code,
            404,
        )

    def test_jadwal_praktikum_asisten_lab_tidak_muncul_di_menu_kalender(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Asisten SDA',
            nim_nik='2202001',
            email='asisten.sda@example.com',
            password='rahasia123',
            no_hp='081222222222',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='asisten_lab',
        )
        Asleb.objects.create(
            nama='Asisten SDA',
            nim='2202001',
            no_hp='081222222222',
            email='asisten.sda@example.com',
            program_studi='Informatika',
            matkul='Struktur Data dan Algoritma - Abdul Roohman, M.Kom - TIF-01',
            semester=5,
            tanggal_bergabung=date.today(),
        )
        ruangan = RuanganLab.objects.create(
            nama='Lab Pemrograman',
            kode='LAB-PROG-KAL',
            kapasitas=39,
            warna='blue',
        )
        JadwalPraktikum.objects.create(
            mata_kuliah='Struktur Data dan Algoritma',
            kelas='TIF-01',
            ruangan=ruangan,
            pengampu='Abdul Roohman, M.Kom',
            hari='senin',
            waktu_mulai=time(10, 0),
            waktu_selesai=time(12, 0),
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        event_titles = [event['title'] for event in response.context['calendar_events']]
        self.assertNotIn('Praktikum Struktur Data dan Algoritma - TIF-01', event_titles)
        self.assertNotContains(response, 'Jadwal Praktikum Saya')
        self.assertNotContains(response, 'Struktur Data dan Algoritma - TIF-01')

    def test_jadwal_praktikum_tidak_muncul_sebagai_event_kalender_global(self):
        ruangan = RuanganLab.objects.create(
            nama='Lab Kalender Global',
            kode='LAB-KAL-GLOBAL',
            kapasitas=24,
            warna='teal',
        )
        JadwalPraktikum.objects.create(
            mata_kuliah='Pemrograman Web',
            kelas='TIF-02',
            ruangan=ruangan,
            pengampu='Pak Global',
            hari='rabu',
            waktu_mulai=time(13, 0),
            waktu_selesai=time(15, 0),
            status=JadwalPraktikum.STATUS_DIAJUKAN,
        )
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Mahasiswa Global',
            nim_nik='2201099',
            email='mahasiswa-global@example.com',
            password='rahasia123',
            no_hp='081111111113',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:kegiatan_list'))

        event_titles = [event['title'] for event in response.context['calendar_events']]
        self.assertNotIn('Praktikum Pemrograman Web - TIF-02', event_titles)
        self.assertNotContains(response, 'Jadwal Praktikum Otomatis')
        self.assertNotContains(response, 'Pemrograman Web - TIF-02')

    def test_notifikasi_page_loads(self):
        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Notifikasi')

    def test_kalender_tidak_memakai_scroll_horizontal(self):
        response = self.client.get(reverse('kalender:kegiatan_list'))

        self.assertContains(response, 'overflow-x: hidden;')
        self.assertContains(response, '.calendar-scroll .fc table,')
        self.assertContains(response, 'width: 100% !important;')
        self.assertNotContains(response, 'min-width: 680px;')
        self.assertNotContains(response, 'min-width: 600px;')
        self.assertNotContains(response, 'min-width: 540px;')

    def test_notifikasi_dark_mode_dioptimalkan(self):
        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'notification-page')
        self.assertContains(response, 'html[data-theme="dark"] .notification-page .notification-hero')
        self.assertContains(response, 'html[data-theme="dark"] .notification-page .notification-inbox-header')
        self.assertContains(response, 'html[data-theme="dark"] .notification-page .notification-item')
        self.assertContains(response, 'html[data-theme="dark"] .notification-page .notification-item[data-unread="true"]')
        self.assertContains(response, 'html[data-theme="dark"] .notification-page .notification-empty')
        self.assertContains(response, 'data-unread="')

    def test_realtime_notifikasi_memiliki_suara(self):
        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'function playNotificationSound()')
        self.assertContains(response, 'window.AudioContext || window.webkitAudioContext')
        self.assertContains(response, 'playNotificationSound();')
        self.assertContains(response, "document.addEventListener('pointerdown', unlockNotificationSound, {once: true});")

    @override_script_prefix('/labhub/')
    def test_realtime_urls_follow_script_prefix(self):
        response = self.client.get('/kalender/notifikasi/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'const appPath = "/labhub/".replace(/\\/$/, \'\');',
        )
        self.assertContains(
            response,
            "appPath + '/ws/notifikasi/'",
        )
        self.assertContains(
            response,
            'window.location.pathname.slice(appPath.length)',
        )

    def test_notifikasi_mahasiswa_menampilkan_perubahan_status_peminjaman_saya(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        barang = Barang.objects.create(nama='Kamera', jumlah=1)
        peminjaman_saya = PeminjamanAlat.objects.create(
            barang=barang,
            nama_peminjam='Siti Aminah',
            nim='2201002',
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='dipinjam',
        )
        PeminjamanAlat.objects.create(
            barang=barang,
            nama_peminjam='Budi',
            nim='2201003',
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='dikembalikan',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'Status peminjaman Kamera: Dipinjam')
        self.assertContains(response, 'bg-brand-50/45')
        self.assertNotContains(response, 'Belum dibaca')
        self.assertContains(response, reverse('peminjaman:peminjaman_detail', args=[peminjaman_saya.pk]))
        self.assertNotContains(response, 'Budi')

        mahasiswa.refresh_from_db()
        self.assertIsNotNone(mahasiswa.notifikasi_dibaca_pada)

        second_response = self.client.get(reverse('kalender:notifikasi_list'))
        self.assertContains(second_response, 'Status peminjaman Kamera: Dipinjam')

    def test_notifikasi_disimpan_di_tabel_dan_diurutkan_terbaru(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti.order@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        barang_lama = Barang.objects.create(nama='Kamera Lama', jumlah=1)
        barang_baru = Barang.objects.create(nama='Kamera Baru', jumlah=1)
        PeminjamanAlat.objects.create(
            barang=barang_lama,
            nama_peminjam='Siti Aminah',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='dipinjam',
        )
        PeminjamanAlat.objects.create(
            barang=barang_baru,
            nama_peminjam='Siti Aminah',
            nim=mahasiswa.nim_nik,
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='rusak',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertGreaterEqual(Notifikasi.objects.filter(pengguna=mahasiswa).count(), 2)
        titles = [notifikasi.judul for notifikasi in response.context['notifikasi_list']]
        self.assertLess(
            titles.index('Status peminjaman Kamera Baru: Rusak'),
            titles.index('Status peminjaman Kamera Lama: Dipinjam'),
        )

    def test_notifikasi_laboran_menampilkan_pengajuan_peminjaman_baru(self):
        PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Budi',
            nim='2201002',
            no_hp='081234567890',
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='diajukan',
        )

        session = self.client.session
        session['pengguna_id'] = self.laboran.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pengajuan peminjaman baru: Kamera')
        self.assertContains(response, 'Budi mengajukan peminjaman alat')

    def test_notifikasi_asisten_lab_menampilkan_status_peminjaman_saya(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Siti Asisten',
            nim_nik='2202001',
            email='siti.asisten@trisakti.ac.id',
            password='rahasia123',
            no_hp='081222222222',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
            is_verified=True,
        )
        PeminjamanAlat.objects.create(
            barang=self.barang,
            nama_peminjam='Siti Asisten',
            nim=asisten.nim_nik,
            no_hp=asisten.no_hp,
            tanggal_pinjam=timezone.localdate(),
            tanggal_kembali=timezone.localdate(),
            status='dipinjam',
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Status peminjaman Kamera: Dipinjam')

    def test_notifikasi_asisten_lab_menampilkan_jadwal_praktikum_diterima(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Siti Asisten',
            nim_nik='2202002',
            email='siti.jadwal@trisakti.ac.id',
            password='rahasia123',
            no_hp='081222222223',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
            is_verified=True,
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='PBO_JADWAL_TEST',
            nama='Pemrograman Berorientasi Objek',
            dosen='Dosen Test',
            kelas='TIF-01',
        )
        PendaftaranAsleb.objects.create(
            nama='Siti Asisten',
            nim=asisten.nim_nik,
            no_hp=asisten.no_hp,
            email=asisten.email,
            program_studi='Informatika',
            semester=4,
            matkul=matkul,
            status='digenerate',
        )
        Asleb.objects.create(
            nama=asisten.nama_pengguna,
            nim=asisten.nim_nik,
            no_hp=asisten.no_hp,
            email=asisten.email,
            program_studi='Informatika',
            matkul=str(matkul),
            semester=4,
            tanggal_bergabung=timezone.localdate(),
        )
        ruangan = RuanganLab.objects.create(kode='LAB-JADWAL-NOTIF', nama='Lab Notifikasi Jadwal')
        JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul),
            kelas=matkul.kelas,
            ruangan=ruangan,
            pengampu=matkul.dosen,
            hari='senin',
            waktu_mulai=time(9, 0),
            waktu_selesai=time(10, 30),
            status=JadwalPraktikum.STATUS_DITERIMA,
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        self.assertGreaterEqual(get_unread_notification_count(asisten), 1)

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Jadwal praktikum Anda diterima')
        self.assertContains(response, 'Pemrograman Berorientasi Objek')
        self.assertContains(response, 'Senin, 09:00-10:30')
        self.assertContains(response, 'Lab Notifikasi Jadwal')

        asisten.refresh_from_db()
        self.assertEqual(get_unread_notification_count(asisten), 0)

    def test_notifikasi_asisten_lab_menampilkan_jadwal_praktikum_ditolak(self):
        asisten = Pengguna.objects.create(
            nama_pengguna='Rani Asisten',
            nim_nik='2202003',
            email='rani.jadwal@trisakti.ac.id',
            password='rahasia123',
            no_hp='081222222224',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
            is_verified=True,
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='PBO_JADWAL_TOLAK_TEST',
            nama='Pemrograman Berorientasi Objek',
            dosen='Dosen Test',
            kelas='TIF-02',
        )
        PendaftaranAsleb.objects.create(
            nama='Rani Asisten',
            nim=asisten.nim_nik,
            no_hp=asisten.no_hp,
            email=asisten.email,
            program_studi='Informatika',
            semester=4,
            matkul=matkul,
            status='digenerate',
        )
        Asleb.objects.create(
            nama=asisten.nama_pengguna,
            nim=asisten.nim_nik,
            no_hp=asisten.no_hp,
            email=asisten.email,
            program_studi='Informatika',
            matkul=str(matkul),
            semester=4,
            tanggal_bergabung=timezone.localdate(),
        )
        ruangan = RuanganLab.objects.create(kode='LAB-JADWAL-TOLAK', nama='Lab Jadwal Ditolak')
        JadwalPraktikum.objects.create(
            mata_kuliah=str(matkul),
            kelas=matkul.kelas,
            ruangan=ruangan,
            pengampu=matkul.dosen,
            hari='rabu',
            waktu_mulai=time(13, 0),
            waktu_selesai=time(14, 30),
            status=JadwalPraktikum.STATUS_DITOLAK,
        )
        session = self.client.session
        session['pengguna_id'] = asisten.pk
        session.save()

        self.assertGreaterEqual(get_unread_notification_count(asisten), 1)

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Jadwal praktikum Anda ditolak')
        self.assertContains(response, 'Pemrograman Berorientasi Objek')
        self.assertContains(response, 'Rabu, 13:00-14:30')
        self.assertContains(response, 'Ditolak')

        asisten.refresh_from_db()
        self.assertEqual(get_unread_notification_count(asisten), 0)

    def test_notifikasi_mahasiswa_menampilkan_barang_dipinjam_rusak_dan_hilang(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Reno Pratama',
            nim_nik='2201012',
            email='reno@example.com',
            password='rahasia123',
            no_hp='081111111112',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        status_data = [
            ('Kamera Lapangan', 'dipinjam', 'Dipinjam'),
            ('Tripod Praktikum', 'rusak', 'Rusak'),
            ('Recorder Audio', 'hilang', 'Hilang'),
        ]
        for nama_barang, status, _label in status_data:
            barang = Barang.objects.create(nama=nama_barang, jumlah=1)
            PeminjamanAlat.objects.create(
                barang=barang,
                nama_peminjam='Reno Pratama',
                nim=mahasiswa.nim_nik,
                tanggal_pinjam=date.today(),
                tanggal_kembali=date.today(),
                status=status,
            )
        PeminjamanAlat.objects.create(
            barang=Barang.objects.create(nama='Laptop Lain', jumlah=1),
            nama_peminjam='User Lain',
            nim='2201999',
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='rusak',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        for nama_barang, _status, label in status_data:
            self.assertContains(response, f'Status peminjaman {nama_barang}: {label}')
        self.assertNotContains(response, 'Laptop Lain')

    def test_unread_notification_count_menghitung_status_peminjaman_mahasiswa(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Siti Aminah',
            nim_nik='2201002',
            email='siti2@example.com',
            password='rahasia123',
            no_hp='081111111111',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        barang = Barang.objects.create(nama='Tripod', jumlah=1)
        PeminjamanAlat.objects.create(
            barang=barang,
            nama_peminjam='Siti Aminah',
            nim='2201002',
            tanggal_pinjam=date.today(),
            tanggal_kembali=date.today(),
            status='dipinjam',
        )

        self.assertEqual(get_unread_peminjaman_notification_count(mahasiswa), 1)

        mahasiswa.notifikasi_dibaca_pada = timezone.now()
        mahasiswa.save(update_fields=['notifikasi_dibaca_pada'])

        self.assertEqual(get_unread_peminjaman_notification_count(mahasiswa), 0)

    def test_notifikasi_mahasiswa_menampilkan_pendaftaran_aslab_saat_dibuka(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Ari Mahendra',
            nim_nik='2201004',
            email='ari@example.com',
            password='rahasia123',
            no_hp='081111111114',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = True
        pengaturan.save(update_fields=['dibuka', 'diperbarui_pada'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        self.assertEqual(get_unread_notification_count(mahasiswa), 1)

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'Pendaftaran aslab sedang dibuka')
        self.assertContains(response, reverse('pendaftaran_asleb:pendaftaran_public'))
        self.assertContains(response, 'bg-brand-50/45')

        mahasiswa.refresh_from_db()
        self.assertEqual(get_unread_notification_count(mahasiswa), 0)

        second_response = self.client.get(reverse('kalender:notifikasi_list'))
        self.assertContains(second_response, 'Pendaftaran aslab sedang dibuka')
        self.assertContains(second_response, 'bg-white')

    def test_notifikasi_mahasiswa_menampilkan_pendaftaran_aslab_saat_ditutup(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Nadia Putri',
            nim_nik='2201005',
            email='nadia@example.com',
            password='rahasia123',
            no_hp='081111111115',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        pengaturan = PengaturanPendaftaranAsleb.get_solo()
        pengaturan.dibuka = False
        pengaturan.save(update_fields=['dibuka', 'diperbarui_pada'])
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        self.assertEqual(get_unread_notification_count(mahasiswa), 1)

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'Pendaftaran aslab sudah ditutup')
        self.assertContains(response, 'Form pendaftaran asisten laboratorium sudah ditutup')
        self.assertContains(response, 'Ditutup')
        self.assertContains(response, 'bg-brand-50/45')

        mahasiswa.refresh_from_db()
        self.assertEqual(get_unread_notification_count(mahasiswa), 0)

    def test_notifikasi_mahasiswa_menampilkan_pendaftaran_aslab_saya_yang_diterima(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Dina Maharani',
            nim_nik='2201007',
            email='dina@example.com',
            password='rahasia123',
            no_hp='081111111117',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='mahasiswa',
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='SDA_TEST',
            nama='Struktur Data',
            dosen='Dosen Test',
            kelas='TIF-01',
        )
        PendaftaranAsleb.objects.create(
            nama='Dina Maharani',
            nim='2201007',
            no_hp='081111111117',
            email='dina@example.com',
            program_studi='Informatika',
            semester=4,
            matkul=matkul,
            status='diterima',
        )
        PendaftaranAsleb.objects.create(
            nama='Mahasiswa Lain',
            nim='2201999',
            no_hp='081111119999',
            email='lain@example.com',
            program_studi='Informatika',
            semester=4,
            matkul=matkul,
            status='diterima',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        self.assertGreaterEqual(get_unread_notification_count(mahasiswa), 1)

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'Pendaftaran aslab Anda diterima')
        self.assertContains(response, 'Struktur Data')
        self.assertContains(response, 'Diterima')
        self.assertNotContains(response, 'Mahasiswa Lain')

        mahasiswa.refresh_from_db()
        self.assertEqual(get_unread_notification_count(mahasiswa), 0)

    def test_notifikasi_mahasiswa_menampilkan_pendaftaran_aslab_ditolak(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Rani Ditolak', nim_nik='2201017', email='rani@example.com',
            password='rahasia123', no_hp='081111111127', alamat='Jakarta',
            fakultas='Teknologi Industri', prodi='Informatika', gender='perempuan', role='mahasiswa',
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='SDA_REJECTED', nama='Struktur Data Lanjut', dosen='Dosen Test', kelas='TIF-02',
        )
        PendaftaranAsleb.objects.create(
            nama=mahasiswa.nama_pengguna, nim=mahasiswa.nim_nik, no_hp=mahasiswa.no_hp,
            email=mahasiswa.email, program_studi=mahasiswa.prodi, semester=5,
            matkul=matkul, status='ditolak',
        )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'Pendaftaran aslab Anda ditolak')
        self.assertContains(response, 'Struktur Data Lanjut')
        self.assertContains(response, 'Ditolak')
        self.assertContains(response, 'bg-rose-50 text-rose-700')

    def test_notifikasi_aslab_menampilkan_pendaftaran_yang_sudah_digenerate(self):
        aslab = Pengguna.objects.create(
            nama_pengguna='Dina Maharani',
            nim_nik='2201008',
            email='dina-aslab@example.com',
            password='rahasia123',
            no_hp='081111111118',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='perempuan',
            role='asisten_lab',
        )
        matkul = MataKuliahAsleb.objects.create(
            kode='SDA_GENERATE_TEST',
            nama='Struktur Data',
            dosen='Dosen Test',
            kelas='TIF-01',
        )
        PendaftaranAsleb.objects.create(
            nama='Dina Maharani',
            nim='2201008',
            no_hp='081111111118',
            email='dina-aslab@example.com',
            program_studi='Informatika',
            semester=4,
            matkul=matkul,
            status='digenerate',
        )
        session = self.client.session
        session['pengguna_id'] = aslab.pk
        session.save()

        self.assertGreaterEqual(get_unread_notification_count(aslab), 1)

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertContains(response, 'Pendaftaran aslab Anda masuk Data Aslab')
        self.assertContains(response, 'Struktur Data')
        self.assertContains(response, 'Data Aslab')

        aslab.refresh_from_db()
        self.assertEqual(get_unread_notification_count(aslab), 0)

    def test_notifikasi_mahasiswa_ditampilkan_per_20_dengan_tombol_lainnya(self):
        mahasiswa = Pengguna.objects.create(
            nama_pengguna='Raka Saputra',
            nim_nik='2201006',
            email='raka@example.com',
            password='rahasia123',
            no_hp='081111111116',
            alamat='Jakarta',
            fakultas='Teknologi Industri',
            prodi='Informatika',
            gender='laki_laki',
            role='mahasiswa',
        )
        barang = Barang.objects.create(nama='Kit Praktikum', jumlah=30)
        for index in range(25):
            PeminjamanAlat.objects.create(
                barang=barang,
                nama_peminjam='Raka Saputra',
                nim='2201006',
                tanggal_pinjam=date.today() - timedelta(days=index),
                tanggal_kembali=date.today(),
                status='dipinjam',
            )
        session = self.client.session
        session['pengguna_id'] = mahasiswa.pk
        session.save()

        response = self.client.get(reverse('kalender:notifikasi_list'))

        self.assertEqual(len(response.context['notifikasi_list']), 20)
        self.assertContains(response, 'Tampilkan lainnya')
        self.assertContains(response, '?page=2')

        second_response = self.client.get(reverse('kalender:notifikasi_list'), {'page': 2})

        self.assertGreater(len(second_response.context['notifikasi_list']), 0)
        self.assertLessEqual(len(second_response.context['notifikasi_list']), 20)
        self.assertNotContains(second_response, '?page=3')

    def test_perayaan_otomatis_masuk_notifikasi(self):
        notifications = get_perayaan_notifications(date(2026, 8, 15), days=7)

        titles = [notification['judul'] for notification in notifications]
        self.assertIn('Hari Kemerdekaan Republik Indonesia', titles)

    def test_hari_guru_nasional_muncul_pada_25_november_tiap_tahun(self):
        for year in (2026, 2027):
            events = get_perayaan_calendar_events(year)
            self.assertIn(
                ('Hari Guru Nasional', f'{year}-11-25'),
                {(event['title'], event['start']) for event in events},
            )
        notifications = get_perayaan_notifications(date(2026, 11, 24), days=2)
        self.assertIn('Hari Guru Nasional', [item['judul'] for item in notifications])
        self.assertNotIn('Tahun Baru Imlek', [event['title'] for event in get_perayaan_calendar_events(2027)])


