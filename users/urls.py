from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView

from .views import LoginView, ProfileView, RegisterView

urlpatterns = [
    path("auth/register/", RegisterView.as_view(), name="api_register"),
    path("auth/login/", LoginView.as_view(), name="api_login"),
    path("users/me/", ProfileView.as_view(), name="user_profile"),
    path("token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
]
