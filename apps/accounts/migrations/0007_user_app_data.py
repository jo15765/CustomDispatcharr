
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0006_user_stream_limit'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='app_data',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
