from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('pendaftaran_asleb', '0027_templatesertifikatasleb_design')]

    operations = [
        migrations.AddField(
            model_name='templatesertifikatasleb', name='markup_html',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='templatesertifikatasleb', name='stylesheet_css',
            field=models.TextField(blank=True),
        ),
    ]
