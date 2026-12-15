import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('asleb', '0042_itembatchhonor_rincian_jam'),
        ('pendaftaran_asleb', '0032_matakuliahasleb_email_dosen'),
        ('pengguna', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='PengirimanNilaiDosen',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('snapshot_rows', models.JSONField()),
                ('status', models.CharField(choices=[('menunggu', 'Menunggu pemeriksaan laboran'), ('terkirim', 'Terkirim ke dosen')], default='menunggu', max_length=12)),
                ('diserahkan_pada', models.DateTimeField(auto_now_add=True)),
                ('email_tujuan', models.EmailField(blank=True, max_length=254)),
                ('dikirim_pada', models.DateTimeField(blank=True, null=True)),
                ('diperiksa_oleh', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='nilai_diperiksa', to='pengguna.pengguna')),
                ('diserahkan_oleh', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='nilai_diserahkan', to='pengguna.pengguna')),
                ('matkul', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='pengiriman_nilai', to='pendaftaran_asleb.matakuliahasleb')),
                ('periode', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='pengiriman_nilai', to='pendaftaran_asleb.periodeasleb')),
            ],
            options={
                'ordering': ['-diserahkan_pada'],
                'constraints': [models.UniqueConstraint(fields=('matkul', 'periode'), name='unique_pengiriman_nilai_per_periode')],
            },
        ),
    ]
