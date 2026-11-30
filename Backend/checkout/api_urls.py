from django.urls import path

from .api_views import CheckoutConfirmarAPIView, CheckoutVistaPreviaAPIView

urlpatterns = [
    path('vista-previa/', CheckoutVistaPreviaAPIView.as_view(), name='api-checkout-vista-previa'),
    path('confirmar/', CheckoutConfirmarAPIView.as_view(), name='api-checkout-confirmar'),
]
