
from django.db import migrations

def add_vlc_profile(apps, schema_editor):
    StreamProfile = apps.get_model("core", "StreamProfile")
    UserAgent = apps.get_model("core", "UserAgent")

    if not StreamProfile.objects.filter(name="VLC").exists():
        try:
            tivimate_ua = UserAgent.objects.get(pk=1)
        except UserAgent.DoesNotExist:
            tivimate_ua = UserAgent.objects.first()
            if not tivimate_ua:
                return

        StreamProfile.objects.create(
            name="VLC",
            command="cvlc",
            parameters="-vv -I dummy --no-video-title-show --play-and-exit --http-user-agent {userAgent} {streamUrl} --sout #standard{access=file,mux=ts,dst=-}",
            is_active=True,
            user_agent=tivimate_ua,
            locked=True,
        )

def remove_vlc_profile(apps, schema_editor):
    StreamProfile = apps.get_model("core", "StreamProfile")
    StreamProfile.objects.filter(name="VLC").delete()

class Migration(migrations.Migration):

    dependencies = [
        ('core', '0018_alter_systemevent_event_type'),
    ]

    operations = [
        migrations.RunPython(add_vlc_profile, remove_vlc_profile),
    ]
