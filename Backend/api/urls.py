from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import health, MensajeContactoViewSet

router = DefaultRouter()
router.register(
    r'mensaje-contacto',
    MensajeContactoViewSet,
    basename='mensaje-contacto'
)

urlpatterns = [
    path('health/', health, name='api-health'),
    path('users/', include('registration.api_urls')),
    path('catalogo/', include('productos.api_urls')),
    path('', include('productos.mongo_api_urls')),
    path('ordenes/', include('ordenes.api_urls')),
    path('checkout/', include('checkout.api_urls')),
    path('', include(router.urls)),
    path('carrito/', include('carrito.api_urls')),
]
