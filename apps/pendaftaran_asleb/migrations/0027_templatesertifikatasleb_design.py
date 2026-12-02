from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('pendaftaran_asleb', '0026_remove_sertifikatasleb_unique_sertifikat_asleb_nim_periode_and_more')]

    operations = [
        migrations.AddField(
            model_name='templatesertifikatasleb', name='gaya',
            field=models.CharField(choices=[('klasik', 'Klasik'), ('modern', 'Modern')], default='klasik', max_length=12),
        ),
        migrations.AddField(
            model_name='templatesertifikatasleb', name='warna_utama',
            field=models.CharField(default='#173579', max_length=7),
        ),
        migrations.AddField(
            model_name='templatesertifikatasleb', name='warna_aksen',
            field=models.CharField(default='#e8ad16', max_length=7),
        ),
    ]
