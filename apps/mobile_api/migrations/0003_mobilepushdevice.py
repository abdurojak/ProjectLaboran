from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('mobile_api', '0002_widen_mobile_session_uuid')]

    operations = [
        migrations.CreateModel(
            name='MobilePushDevice',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('token', models.CharField(max_length=512, unique=True)),
                ('sound', models.CharField(default='default', max_length=16)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('session', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='push_device', to='mobile_api.mobilesession')),
            ],
        ),
    ]
