import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('asleb', '0044_alter_izinabsensimanualasleb_jadwal_and_more'),
        ('pendaftaran_asleb', '0027_templatesertifikatasleb_design'),
    ]

    operations = [
        migrations.CreateModel(
            name='ArsipRekapNilaiPraktikum',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('rows', models.JSONField()),
                ('jumlah_mahasiswa', models.PositiveIntegerField(default=0)),
                ('nilai_terisi', models.PositiveIntegerField(default=0)),
                ('dibuat_pada', models.DateTimeField(auto_now_add=True)),
                ('matkul', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='arsip_rekap_nilai', to='pendaftaran_asleb.matakuliahasleb')),
                ('periode', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='arsip_rekap_nilai', to='pendaftaran_asleb.periodeasleb')),
            ],
            options={
                'ordering': ['-periode__mulai', 'matkul__nama', 'matkul__kelas'],
                'constraints': [models.UniqueConstraint(fields=('matkul', 'periode'), name='unique_arsip_rekap_nilai_per_periode')],
            },
        ),
    ]
