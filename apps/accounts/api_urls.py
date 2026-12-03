from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .api_views import (
    AuthViewSet,
    UserViewSet,
    GroupViewSet,
    APIKeyViewSet,
    UserAppDataCollectionView,
    UserAppDataKeyView,
    TokenObtainPairView,
    TokenRefreshView,
    list_permissions,
    initialize_superuser,
)
from rest_framework_simplejwt import views as jwt_views

app_name = "accounts"

router = DefaultRouter()
router.register(r"users", UserViewSet, basename="user")
router.register(r"groups", GroupViewSet, basename="group")
router.register(r"api-keys", APIKeyViewSet, basename="api-key")

auth_view = AuthViewSet.as_view({"post": "login"})

proxy_login_view = AuthViewSet.as_view({"post": "proxy_login"})

logout_view = AuthViewSet.as_view({"post": "logout"})

urlpatterns = [
    path("auth/login/", auth_view, name="user-login"),
    path("auth/proxy-login/", proxy_login_view, name="user-proxy-login"),
    path("auth/logout/", logout_view, name="user-logout"),
    path("initialize-superuser/", initialize_superuser, name="initialize_superuser"),
    path("permissions/", list_permissions, name="list-permissions"),
    path("token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path(
        "users/me/app-data/",
        UserAppDataCollectionView.as_view(),
        name="user-app-data-me",
    ),
    path(
        "users/me/app-data/<str:key>/",
        UserAppDataKeyView.as_view(),
        name="user-app-data-me-key",
    ),
    path(
        "users/<int:user_id>/app-data/",
        UserAppDataCollectionView.as_view(),
        name="user-app-data",
    ),
    path(
        "users/<int:user_id>/app-data/<str:key>/",
        UserAppDataKeyView.as_view(),
        name="user-app-data-key",
    ),
]

urlpatterns += router.urls
