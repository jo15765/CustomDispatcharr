from django.contrib import admin
from django.urls import path, include, re_path
from django.conf import settings
from django.conf.urls.static import static
from django.views.generic import TemplateView, RedirectView
from .routing import websocket_urlpatterns
from apps.output.views import xc_player_api, xc_panel_api, xc_get, xc_xmltv
from apps.proxy.live_proxy.views import stream_xc
from apps.proxy.vod_proxy.views import stream_xc_movie, stream_xc_episode
from apps.timeshift.views import timeshift_proxy, timeshift_proxy_query

urlpatterns = [
    path("api/", include(("apps.api.urls", "api"), namespace="api")),
    path("api", RedirectView.as_view(url="/api/", permanent=True)),
    path("swagger/", RedirectView.as_view(url="/api/swagger/", permanent=True)),
    path("swagger", RedirectView.as_view(url="/api/swagger/", permanent=True)),
    path("redoc/", RedirectView.as_view(url="/api/redoc/", permanent=True)),
    path("redoc", RedirectView.as_view(url="/api/redoc/", permanent=True)),
    path("output", RedirectView.as_view(url="/output/", permanent=True)),
    path("output/", include(("apps.output.urls", "output"), namespace="output")),
    path("hdhr", RedirectView.as_view(url="/hdhr/", permanent=True)),
    path("hdhr/", include(("apps.hdhr.urls", "hdhr"), namespace="hdhr")),
    path("proxy/", include(("apps.proxy.urls", "proxy"), namespace="proxy")),
    path("proxy", RedirectView.as_view(url="/proxy/", permanent=True)),
    re_path("player_api.php", xc_player_api, name="xc_player_api"),
    re_path("panel_api.php", xc_panel_api, name="xc_panel_api"),
    re_path("get.php", xc_get, name="xc_get"),
    re_path("xmltv.php", xc_xmltv, name="xc_xmltv"),
    path(
        "live/<str:username>/<str:password>/<str:channel_id>",
        stream_xc,
        name="xc_live_stream_endpoint",
    ),
    path(
        "<str:username>/<str:password>/<str:channel_id>",
        stream_xc,
        name="xc_stream_endpoint",
    ),
    path(
        "timeshift/<str:username>/<str:password>/<str:duration>/<str:timestamp>/<str:channel_id>",
        timeshift_proxy,
        name="timeshift_proxy",
    ),
    path(
        "streaming/timeshift.php",
        timeshift_proxy_query,
        name="timeshift_proxy_query",
    ),
    path(
        "movie/<str:username>/<str:password>/<str:stream_id>.<str:extension>",
        stream_xc_movie,
        name="stream_xc_movie",
    ),
    path(
        "series/<str:username>/<str:password>/<str:stream_id>.<str:extension>",
        stream_xc_episode,
        name="stream_xc_episode",
    ),
    path("admin", RedirectView.as_view(url="/admin/", permanent=True)),
    path("admin/", admin.site.urls),

    path("", TemplateView.as_view(template_name="index.html")),
    path("<path:unused_path>", TemplateView.as_view(template_name="index.html")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

urlpatterns += websocket_urlpatterns

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
