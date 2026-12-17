from django.core.management.base import BaseCommand

from apps.asleb.grade_archive import backfill_completed_grade_recaps


class Command(BaseCommand):
    help = 'Arsipkan rekap nilai dari periode asleb lama yang masih tersimpan di database.'

    def handle(self, *args, **options):
        count = backfill_completed_grade_recaps()
        self.stdout.write(self.style.SUCCESS(f'{count} arsip rekap nilai baru dibuat.'))
