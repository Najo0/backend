
from django.urls import path

from .api_views import (
    CarritoAPIView,
    CarritoItemAPIView,
    CarritoVaciarAPIView,
)

urlpatterns = [
    path('', CarritoAPIView.as_view(), name='api-carrito'),
    path('vaciar/', CarritoVaciarAPIView.as_view(), name='api-carrito-vaciar'),
    path(
        'items/<str:tipo>/<str:producto_id>/',
        CarritoItemAPIView.as_view(),
        name='api-carrito-item',
    ),
]
