from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("dispatcharr_channels", "0041_alter_stream_url_max_length"),
    ]

    operations = [
        migrations.AlterField(
            model_name="channelgroup",
            name="name",
            field=models.TextField(db_index=True),
        ),
        migrations.AddField(
            model_name="channelgroup",
            name="channel_profile",
            field=models.ForeignKey(
                blank=True,
                help_text="When set, this group exists only on that playlist.",
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="owned_groups",
                to="dispatcharr_channels.channelprofile",
            ),
        ),
        migrations.AddField(
            model_name="channelgroup",
            name="visible_profiles",
            field=models.ManyToManyField(
                blank=True,
                help_text="When set on a shared group, only these playlists show it.",
                related_name="limited_groups",
                to="dispatcharr_channels.channelprofile",
            ),
        ),
        migrations.AddField(
            model_name="channelprofilemembership",
            name="profile_group",
            field=models.ForeignKey(
                blank=True,
                help_text="Group name used on this playlist when it differs from the channel group.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="profile_memberships",
                to="dispatcharr_channels.channelgroup",
            ),
        ),
        migrations.AddConstraint(
            model_name="channelgroup",
            constraint=models.UniqueConstraint(
                condition=models.Q(("channel_profile__isnull", True)),
                fields=("name",),
                name="unique_global_channel_group_name",
            ),
        ),
        migrations.AddConstraint(
            model_name="channelgroup",
            constraint=models.UniqueConstraint(
                condition=models.Q(("channel_profile__isnull", False)),
                fields=("name", "channel_profile"),
                name="unique_profile_channel_group_name",
            ),
        ),
    ]
