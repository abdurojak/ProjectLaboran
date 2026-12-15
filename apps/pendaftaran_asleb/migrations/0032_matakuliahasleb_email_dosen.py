from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('pendaftaran_asleb', '0031_certificate_email_retry')]

    operations = [
        migrations.AddField(
            model_name='matakuliahasleb',
            name='email_dosen',
            field=models.EmailField(blank=True, max_length=254, verbose_name='Email dosen'),
        ),
    ]
