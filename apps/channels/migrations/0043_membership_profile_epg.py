from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("epg", "0028_programdata_epg_end_index"),
        ("dispatcharr_channels", "0042_profile_channel_groups"),
    ]

    operations = [
        migrations.AddField(
            model_name="channelprofilemembership",
            name="profile_epg",
            field=models.ForeignKey(
                blank=True,
                help_text="Guide used on this playlist when it differs from the channel guide.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="epg.epgdata",
            ),
        ),
    ]
