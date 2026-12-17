import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


def backfill_schedule_period(apps, schema_editor):
    Schedule = apps.get_model('jadwal', 'JadwalPraktikum')
    Period = apps.get_model('pendaftaran_asleb', 'PeriodeAsleb')
    for schedule in Schedule.objects.filter(periode__isnull=True).iterator():
        created_date = timezone.localtime(schedule.dibuat_pada).date()
        period = Period.objects.filter(
            mulai__lte=created_date, selesai__gte=created_date,
        ).order_by('-mulai').first()
        if period:
            Schedule.objects.filter(pk=schedule.pk).update(periode_id=period.pk)


class Migration(migrations.Migration):
    dependencies = [
        ('jadwal', '0006_permintaanperubahanjadwal'),
        ('pendaftaran_asleb', '0032_matakuliahasleb_email_dosen'),
    ]

    operations = [
        migrations.AddField(
            model_name='jadwalpraktikum',
            name='periode',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='jadwal_praktikum',
                to='pendaftaran_asleb.periodeasleb',
            ),
        ),
        migrations.RunPython(backfill_schedule_period, migrations.RunPython.noop),
    ]
