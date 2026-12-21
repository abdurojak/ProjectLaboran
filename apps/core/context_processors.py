from django.utils import timezone
from apps.pengguna.models import PesanPribadi

from apps.core.permissions import (
    ADMIN_ROLE,
    ASISTEN_LAB_ROLE,
    LABORAN_ROLE,
    MAHASISWA_ROLE,
)


TONES = {
    'teal': {
        'icon_bg': 'bg-cyan-50',
        'icon_text': 'text-cyan-700',
    },
    'orange': {
        'icon_bg': 'bg-amber-50',
        'icon_text': 'text-amber-600',
    },
    'blue': {
        'icon_bg': 'bg-blue-50',
        'icon_text': 'text-blue-700',
    },
    'purple': {
        'icon_bg': 'bg-violet-50',
        'icon_text': 'text-violet-700',
    },
    'green': {
        'icon_bg': 'bg-emerald-50',
        'icon_text': 'text-emerald-700',
    },
    'gray': {
        'icon_bg': 'bg-slate-100',
        'icon_text': 'text-slate-500',
    },
}


SIDEBAR_LINKS = [
    {'title': 'Rekap Honorarium', 'icon': 'file-chart-column', 'url': 'asleb:honor_list', 'namespace': 'asleb', 'roles': {ADMIN_ROLE}},
    {'title': 'Dashboard', 'icon': 'layout-grid', 'url': 'dashboard:home', 'namespace': 'dashboard'},
    {'title': 'Kalender', 'icon': 'calendar-days', 'url': 'kalender:kegiatan_list', 'namespace': 'kalender'},
    {
        'title': 'Barang & Peminjaman',
        'icon': 'boxes',
        'namespace': 'barang_peminjaman',
        'children': [
            {
                'title': 'Inventaris',
                'icon': 'package',
                'url': 'inventaris:barang_list',
                'namespace': 'inventaris',
                'url_names': {
                    'barang_list', 'barang_create', 'inventaris_detail', 'detail_barang_create',
                    'detail_barang_update', 'detail_barang_delete', 'barang_detail', 'barang_update',
                    'barang_delete', 'lokasi_list', 'lokasi_create', 'lokasi_detail',
                    'lokasi_update', 'lokasi_delete', 'paket_list', 'paket_create',
                    'paket_detail', 'paket_update', 'paket_delete',
                },
                'roles': {LABORAN_ROLE},
            },
            {
                'title': 'Barang Tertinggal',
                'icon': 'briefcase',
                'url': 'barang_tertinggal:list',
                'namespace': 'barang_tertinggal',
                'roles': {LABORAN_ROLE},
            },
            {
                'title': 'Peminjaman Alat',
                'icon': 'arrow-left-right',
                'url': 'peminjaman:peminjaman_list',
                'namespace': 'peminjaman',
                'roles': {LABORAN_ROLE, ASISTEN_LAB_ROLE, MAHASISWA_ROLE},
            },
        ],
    },
    {'title': 'Jadwal Praktikum', 'icon': 'calendar-clock', 'url': 'jadwal:jadwal_list', 'namespace': 'jadwal'},
    {
        'title': 'Laporan Praktikum',
        'icon': 'file-up',
        'url': 'asleb:laporan_tugas_list',
        'namespace': 'asleb',
        'url_names': {
            'laporan_tugas_list', 'laporan_kelas_detail', 'laporan_tugas_detail',
            'laporan_tugas_attachment', 'laporan_tugas_progress', 'laporan_submit',
            'laporan_delete', 'laporan_preview', 'laporan_preview_file', 'laporan_download',
        },
        'roles': {MAHASISWA_ROLE},
    },
    {
        'title': 'QR Absensi Saya', 'icon': 'qr-code',
        'url': 'asleb:qr_mahasiswa', 'namespace': 'asleb',
        'url_names': {'qr_mahasiswa'}, 'roles': {MAHASISWA_ROLE},
    },
    {
        'title': 'Asisten Laboratorium',
        'icon': 'users-round',
        'namespace': 'asisten_laboratorium',
        'children': [
            {
                'title': 'Absensi Aslab',
                'icon': 'clipboard-check',
                'url': 'asleb:absensi_list',
                'namespace': 'asleb',
                'url_names': {
                    'absensi_list', 'absensi_create', 'absensi_toggle_status',
                    'modul_create', 'modul_update', 'modul_delete', 'modul_preview',
                    'modul_viewer', 'modul_preview_page', 'modul_download',
                },
                'roles': {LABORAN_ROLE, ASISTEN_LAB_ROLE},
            },
            {
                'title': 'Riwayat Absensi Saya',
                'icon': 'history',
                'url': 'asleb:absensi_history',
                'namespace': 'asleb',
                'url_names': {'absensi_history'},
                'roles': {ASISTEN_LAB_ROLE},
            },
            {
                'title': 'Nilai & Absensi Mahasiswa',
                'laboran_section': 'praktikum',
                'icon': 'clipboard-pen-line',
                'url': 'asleb:praktikum_mahasiswa_list',
                'namespace': 'asleb',
                'url_names': {
                    'praktikum_mahasiswa_list', 'praktikum_peserta_create',
                    'praktikum_peserta_update', 'praktikum_peserta_bulk_delete',
                    'praktikum_peserta_delete', 'praktikum_peserta_delete_all',
                    'praktikum_nilai', 'praktikum_nilai_export',
                    'praktikum_qr_preview', 'praktikum_qr_confirm',
                },
                'roles': {LABORAN_ROLE, ASISTEN_LAB_ROLE},
            },
            {
                'title': 'Absensi Mahasiswa',
                'icon': 'calendar-check',
                'url': 'asleb:praktikum_absensi_arsip',
                'namespace': 'asleb',
                'url_names': {'praktikum_absensi_arsip'},
                'roles': {MAHASISWA_ROLE},
                'requires_asleb_history': True,
            },
            {
                'title': 'Arsip Rekap Nilai',
                'laboran_section': 'praktikum',
                'icon': 'archive',
                'url': 'asleb:praktikum_nilai_arsip_list',
                'namespace': 'asleb',
                'url_names': {'praktikum_nilai_arsip_list', 'praktikum_nilai_arsip_detail', 'praktikum_nilai_arsip_download'},
                'roles': {LABORAN_ROLE, ASISTEN_LAB_ROLE, MAHASISWA_ROLE},
                'requires_asleb_history': True,
            },
            {
                'title': 'Laporan Praktikum',
                'laboran_section': 'praktikum',
                'icon': 'file-up',
                'url': 'asleb:laporan_tugas_list',
                'namespace': 'asleb',
                'url_names': {
                    'laporan_tugas_list', 'laporan_kelas_detail', 'laporan_tugas_create',
                    'laporan_tugas_detail', 'laporan_tugas_update', 'laporan_tugas_delete',
                    'laporan_tugas_attachment', 'laporan_tugas_progress', 'laporan_start_review', 'laporan_submit',
                    'laporan_review', 'laporan_delete', 'laporan_cancel',
                    'laporan_preview', 'laporan_preview_file', 'laporan_download',
                },
                'roles': {ASISTEN_LAB_ROLE, LABORAN_ROLE},
            },
            {
                'title': 'Data Aslab',
                'laboran_section': 'aslab',
                'icon': 'contact-round',
                'url': 'asleb:asleb_list',
                'namespace': 'asleb',
                'url_names': {
                    'asleb_list', 'asleb_create', 'asleb_detail', 'asleb_update',
                    'asleb_update_level', 'asleb_end_membership', 'asleb_delete',
                },
                'roles': {LABORAN_ROLE},
            },
            {
                'title': 'Pergantian Aslab',
                'laboran_section': 'aslab',
                'icon': 'refresh-cw',
                'url': 'pendaftaran_asleb:replacement_list',
                'namespace': 'pendaftaran_asleb',
                'url_names': {
                    'replacement_list', 'replacement_detail', 'replacement_end',
                    'replacement_offer_create', 'replacement_verify', 'replacement_opening',
                },
                'roles': {LABORAN_ROLE},
            },
            {
                'title': 'Pendaftaran Aslab',
                'laboran_section': 'aslab',
                'icon': 'user-round-plus',
                'url': 'pendaftaran_asleb:pendaftaran_list',
                'namespace': 'pendaftaran_asleb',
                'url_names': {
                    'pendaftaran_list', 'pendaftaran_create', 'pendaftaran_detail', 'pendaftaran_update',
                    'pendaftaran_delete', 'pendaftaran_accept', 'pendaftaran_reject',
                    'pendaftaran_generate_asleb', 'pendaftaran_generate_all_accepted',
                    'pendaftaran_experience_update', 'pendaftaran_toggle_status',
                    'periode_schedule_update', 'periode_dates_update', 'periode_end', 'matkul_list',
                    'matkul_create', 'matkul_update', 'matkul_delete',
                },
                'roles': {LABORAN_ROLE},
            },
            {
                'title': 'Rekap Honorarium',
                'icon': 'file-chart-column',
                'url': 'asleb:honor_list',
                'namespace': 'asleb',
                'url_names': {
                    'honor_list', 'honor_export_excel', 'honor_create', 'honor_auto_assign_transfers',
                    'honor_confirm_transfer', 'honor_update', 'honor_delete',
                    'surat_honor_list', 'surat_honor_generate', 'surat_honor_download',
                },
                'roles': {LABORAN_ROLE, ASISTEN_LAB_ROLE, MAHASISWA_ROLE},
                'requires_asleb_history': True,
            },
        ],
    },
    {'title': 'Ruangan', 'icon': 'door-open', 'url': 'ruangan:ruangan_list', 'namespace': 'ruangan', 'roles': {ADMIN_ROLE, LABORAN_ROLE, ASISTEN_LAB_ROLE, MAHASISWA_ROLE}},
    {'title': 'Tanda Tangan Sertifikat', 'icon': 'signature', 'url': 'pendaftaran_asleb:certificate_templates', 'namespace': 'pendaftaran_asleb', 'url_names': {'certificate_templates', 'certificate_chair_update', 'certificate_head_update'}, 'roles': {ADMIN_ROLE}},
    {
        'title': 'Chat', 'icon': 'messages-square', 'url': 'pengguna:list',
        'namespace': 'pengguna', 'url_names': {'list', 'chat_room'},
        'roles': {ADMIN_ROLE, LABORAN_ROLE, ASISTEN_LAB_ROLE, MAHASISWA_ROLE},
    },
    {'title': 'Surat Laboran', 'icon': 'mails', 'url': 'surat:list', 'namespace': 'surat', 'roles': {LABORAN_ROLE}},
    {'title': 'Bug & Error List', 'icon': 'bug', 'url': 'core:bug_error_list', 'namespace': 'core', 'url_names': {'bug_error_list'}, 'roles': {ADMIN_ROLE, LABORAN_ROLE}},
    {
        'title': 'Pengaturan', 'icon': 'settings', 'url': 'core:settings',
        'namespace': 'core', 'url_names': {'settings'},
        'active_routes': {
            ('core', 'settings'),
            ('pengguna', 'manage_list'),
            ('pengguna', 'create'),
            ('pengguna', 'update'),
            ('pengguna', 'delete'),
            ('pengguna', 'change_password'),
        },
    },
]

MAHASISWA_VISIBLE_NAMESPACES = {'core', 'dashboard', 'kalender', 'peminjaman', 'jadwal', 'asleb', 'ruangan', 'pengguna'}
ASISTEN_LAB_HIDDEN_NAMESPACES = {'inventaris', 'barang_tertinggal', 'asleb', 'pendaftaran_asleb'}
ADMIN_VISIBLE_NAMESPACES = {'core', 'dashboard', 'kalender', 'pengguna', 'ruangan', 'asleb', 'pendaftaran_asleb'}

PUBLIC_PAGE_META = {
    ('pengguna', 'login'): {'title': 'Login', 'icon': 'log-in'},
    ('pengguna', 'register'): {'title': 'Register', 'icon': 'user-plus'},
    ('pengguna', 'verify_register'): {'title': 'Verifikasi Register', 'icon': 'shield-check'},
    ('pengguna', 'forgot_password'): {'title': 'Lupa Password', 'icon': 'key-round'},
    ('pengguna', 'verify_reset_password'): {'title': 'Verifikasi Reset Password', 'icon': 'shield-check'},
    ('pengguna', 'reset_password'): {'title': 'Reset Password', 'icon': 'lock-keyhole'},
}


def _set_active(item, current_namespace, current_url_name):
    if item.get('active_routes'):
        return (current_namespace, current_url_name) in item['active_routes']
    url_names = item.get('url_names')
    if url_names:
        active_namespace = item.get('active_namespace', item['namespace'])
        return current_namespace == active_namespace and current_url_name in url_names
    return bool(item.get('namespace') and item['namespace'] == current_namespace)


def _laboran_aslab_rows(children):
    sections = {
        'praktikum': {'title': 'Praktikum Mahasiswa', 'icon': 'graduation-cap', 'links': []},
        'aslab': {'title': 'Kelola Aslab', 'icon': 'users-round', 'links': []},
    }
    rows = []
    for child in children:
        section = sections.get(child.get('laboran_section'))
        if section is None:
            rows.append(child)
            continue
        if not section['links']:
            rows.append(section)
        section['links'].append(child)
        if child['active']:
            section['active'] = True
    return rows


def dashboard_sidebar(request):
    current_namespace = getattr(request.resolver_match, 'namespace', '')
    current_url_name = getattr(request.resolver_match, 'url_name', '')
    links = []
    active_sidebar = None
    public_page_meta = PUBLIC_PAGE_META.get((current_namespace, current_url_name))
    current_pengguna = getattr(request, 'current_pengguna', None)
    from apps.asleb.services import can_access_asleb_history
    has_asleb_history = can_access_asleb_history(current_pengguna)
    chat_unread_senders = (
        PesanPribadi.objects.filter(penerima=current_pengguna, dibaca_pada__isnull=True)
        .values('pengirim_id').distinct().count()
        if current_pengguna else 0
    )

    for link in SIDEBAR_LINKS:
        current_pengguna = getattr(request, 'current_pengguna', None)
        role = getattr(current_pengguna, 'role', None)

        if link.get('children'):
            children = []
            for child_link in link['children']:
                if role and role not in child_link.get('roles', set()):
                    continue
                if role == MAHASISWA_ROLE and child_link.get('requires_asleb_history') and not has_asleb_history:
                    continue
                child = child_link.copy()
                child['active'] = _set_active(child, current_namespace, current_url_name)
                child.update(TONES['teal'] if child['active'] else TONES['gray'])
                if child['active']:
                    active_sidebar = child
                children.append(child)
            if not children:
                continue
            item = link.copy()
            item['children'] = children
            if role == LABORAN_ROLE and link['namespace'] == 'asisten_laboratorium':
                item['rows'] = _laboran_aslab_rows(children)
            item['active'] = any(child['active'] for child in children)
            item['expanded'] = item['active']
            item.update(TONES['teal'] if item['active'] else TONES['gray'])
            links.append(item)
            continue

        if role and role not in link.get('roles', {role}):
            continue

        if current_pengguna and current_pengguna.role == ADMIN_ROLE and link['namespace'] not in ADMIN_VISIBLE_NAMESPACES:
            continue

        if current_pengguna and current_pengguna.role == MAHASISWA_ROLE and link['namespace'] not in MAHASISWA_VISIBLE_NAMESPACES:
            continue

        if current_pengguna and current_pengguna.role == ASISTEN_LAB_ROLE:
            if link['namespace'] in ASISTEN_LAB_HIDDEN_NAMESPACES:
                continue

        item = link.copy()
        if item['title'] == 'Chat':
            item['unread_count'] = chat_unread_senders
        item['active'] = _set_active(item, current_namespace, current_url_name)
        item.update(TONES['teal'] if item['active'] else TONES['gray'])
        if item['active']:
            active_sidebar = item
        links.append(item)

    return {
        'sidebar_links': links,
        'has_asleb_history': has_asleb_history,
        'active_sidebar_title': (
            active_sidebar['title'] if active_sidebar else (public_page_meta or {}).get('title', 'Dashboard')
        ),
        'active_sidebar_icon': (
            active_sidebar['icon'] if active_sidebar else (public_page_meta or {}).get('icon', 'layout-dashboard')
        ),
        'today': timezone.localdate(),
        'chat_unread_senders': chat_unread_senders,
    }
