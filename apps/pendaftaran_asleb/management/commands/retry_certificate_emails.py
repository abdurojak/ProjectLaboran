import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone

from apps.pendaftaran_asleb.models import PeriodeAsleb, SertifikatAsleb, TemplateSertifikatAsleb
from apps.pendaftaran_asleb.sertifikat import _email_sertifikat, certificate_candidates, issue_sertificates_for_period


class Command(BaseCommand):
    help = 'Retry pending certificate emails; --loop checks every five minutes.'

    def add_arguments(self, parser):
        parser.add_argument('--loop', action='store_true')

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            try:
                if TemplateSertifikatAsleb.objects.filter(disetujui_pada__isnull=False, aktif=True).exists():
                    for period in PeriodeAsleb.objects.filter(selesai__lt=timezone.localdate()):
                        try:
                            candidates = certificate_candidates(period)
                            issued = set(SertifikatAsleb.objects.filter(periode=period).values_list('nim', 'laboratorium_id'))
                            if candidates.keys() - issued:
                                issue_sertificates_for_period(period)
                        except (OSError, ValueError):
                            logging.getLogger(__name__).exception(
                                'Certificate issuance retry failed for period %s', period.pk,
                            )
                ids = list(SertifikatAsleb.objects.filter(
                    dikirim_pada__isnull=True, email_attempts__lt=5,
                ).filter(Q(email_next_attempt__isnull=True) | Q(email_next_attempt__lte=timezone.now()))
                    .order_by('pk').values_list('pk', flat=True)[:50])
                sent = sum(_email_sertifikat(pk) for pk in ids)
                self.stdout.write(f'Certificate emails: checked={len(ids)} sent={sent}')
                self.stdout.flush()
            except Exception:
                logging.getLogger(__name__).exception('Certificate email worker failed')
                if not options['loop']:
                    raise
            if not options['loop']:
                break
            time.sleep(300)
