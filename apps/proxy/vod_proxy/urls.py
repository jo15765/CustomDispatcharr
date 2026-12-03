from django.urls import path
from . import views
from .views import stream_vod

app_name = 'vod_proxy'

urlpatterns = [
    path('<str:content_type>/<uuid:content_id>/<str:session_id>', stream_vod, name='vod_stream_with_session'),
    path('<str:content_type>/<uuid:content_id>/<str:session_id>/<int:profile_id>/', stream_vod, name='vod_stream_with_session_and_profile'),

    path('<str:content_type>/<uuid:content_id>', stream_vod, name='vod_stream'),
    path('<str:content_type>/<uuid:content_id>/<int:profile_id>/', stream_vod, name='vod_stream_with_profile'),

    path('stats/', views.vod_stats, name='vod_stats'),

    path('stop_client/', views.stop_vod_client, name='stop_vod_client'),
]
