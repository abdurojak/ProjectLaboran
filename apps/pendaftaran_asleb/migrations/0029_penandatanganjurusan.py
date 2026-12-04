from django.db import migrations, models


def copy_current_chair(apps, schema_editor):
    Template = apps.get_model('pendaftaran_asleb', 'TemplateSertifikatAsleb')
    Chair = apps.get_model('pendaftaran_asleb', 'PenandaTanganJurusan')
    current = Template.objects.filter(disetujui_pada__isnull=False).order_by('-disetujui_pada', '-pk').first()
    if current:
        Chair.objects.create(
            pk=1,
            jabatan=current.jabatan_penanda_tangan_kiri,
            nama=current.nama_penanda_tangan_kiri,
            tanda_tangan=current.tanda_tangan_kiri.name,
        )


class Migration(migrations.Migration):
    dependencies = [('pendaftaran_asleb', '0028_templatesertifikatasleb_markup')]

    operations = [
        migrations.CreateModel(
            name='PenandaTanganJurusan',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('jabatan', models.CharField(default='Ketua Jurusan Teknik Informatika', max_length=120)),
                ('nama', models.CharField(blank=True, max_length=150)),
                ('tanda_tangan', models.ImageField(blank=True, upload_to='sertifikat_asleb/tanda_tangan/')),
            ],
        ),
        migrations.RunPython(copy_current_chair, migrations.RunPython.noop),
    ]
