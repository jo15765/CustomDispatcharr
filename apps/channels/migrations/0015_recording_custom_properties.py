
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dispatcharr_channels', '0014_recording'),
    ]

    operations = [
        migrations.AddField(
            model_name='recording',
            name='custom_properties',
            field=models.TextField(blank=True, null=True),
        ),
    ]
