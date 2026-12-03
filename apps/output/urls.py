from django.urls import re_path
from .views import m3u_endpoint, epg_endpoint

app_name = "output"

urlpatterns = [
    re_path(r"^m3u(?:/(?P<profile_name>[^/]+))?/?$", m3u_endpoint, name="m3u_endpoint"),
    re_path(r"^epg(?:/(?P<profile_name>[^/]+))?/?$", epg_endpoint, name="epg_endpoint"),
]
