
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dispatcharr_channels', '0026_recurringrecordingrule'),
    ]

    operations = [
        migrations.AddField(
            model_name='recurringrecordingrule',
            name='end_date',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='recurringrecordingrule',
            name='start_date',
            field=models.DateField(blank=True, null=True),
        ),
    ]
