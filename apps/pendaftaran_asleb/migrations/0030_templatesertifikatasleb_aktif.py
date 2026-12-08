from django.db import migrations, models


def keep_latest_approved_active(apps, schema_editor):
    Template = apps.get_model('pendaftaran_asleb', 'TemplateSertifikatAsleb')
    approved = Template.objects.filter(disetujui_pada__isnull=False).order_by('-disetujui_pada', '-pk')
    current = approved.first()
    if current:
        approved.exclude(pk=current.pk).update(aktif=False)


class Migration(migrations.Migration):
    dependencies = [('pendaftaran_asleb', '0029_penandatanganjurusan')]

    operations = [
        migrations.AddField(
            model_name='templatesertifikatasleb',
            name='aktif',
            field=models.BooleanField(default=True),
        ),
        migrations.RunPython(keep_latest_approved_active, migrations.RunPython.noop),
    ]
