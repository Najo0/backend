
from django.urls import path

from .api_views import (
    csrf_cookie,
    CurrentUserAPIView,
    LoginAPIView,
    LogoutAPIView,
    RegisterAPIView,
    ActivarCuentaAPIView,
)

from .admin_users import (
    AdminBulkCreateUsersAPIView,
    AdminCreateUserAPIView,
    ActivateUserAPIView,
)


urlpatterns = [
    # Rutas existentes
    path('csrf/', csrf_cookie, name='api-users-csrf'),
    path('register/', RegisterAPIView.as_view(), name='api-users-register'),
    path('login/', LoginAPIView.as_view(), name='api-users-login'),
    path('logout/', LogoutAPIView.as_view(), name='api-users-logout'),
    path('me/', CurrentUserAPIView.as_view(), name='api-users-me'),

    # Activacion de cuenta implementada por tus compañeros
    path(
        'activate/',
        ActivarCuentaAPIView.as_view(),
        name='api-users-activate'
    ),

    # RF-11: creacion de usuarios por administrador
    path(
        'admin/create/',
        AdminCreateUserAPIView.as_view(),
        name='api-users-admin-create'
    ),
    path(
        'admin/bulk-create/',
        AdminBulkCreateUsersAPIView.as_view(),
        name='api-users-admin-bulk-create'
    ),

    # RF-11: activacion de usuarios creados por administrador
    path(
        'admin/activate/',
        ActivateUserAPIView.as_view(),
        name='api-users-admin-activate'
    ),
]
