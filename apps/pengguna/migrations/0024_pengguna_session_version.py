from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('pengguna', '0023_pengalamanpengguna_sertifikat_asleb'),
    ]

    operations = [
        migrations.AddField(
            model_name='pengguna',
            name='session_version',
            field=models.PositiveIntegerField(default=0, db_default=0, editable=False),
        ),
    ]
