
from django.urls import path

from .api_views import (
    OrdenCancelarAPIView,
    OrdenConciliarAPIView,
    OrdenDetalleAPIView,
    OrdenEstadoAPIView,
    OrdenIncidentesAPIView,
    OrdenesAPIView,
)
from .pagos_api import (
    CompletarPagoDemoAPIView,
    IniciarPagoAPIView,
    RetornoWebpayAPIView,
)

urlpatterns = [
    path('', OrdenesAPIView.as_view(), name='api-ordenes-lista'),
    path(
        'pago/webpay/retorno/',
        RetornoWebpayAPIView.as_view(),
        name='api-webpay-retorno',
    ),
    path(
        '<int:pk>/pago/iniciar/',
        IniciarPagoAPIView.as_view(),
        name='api-orden-pago-iniciar',
    ),
    path(
        '<int:pk>/pago/demo/',
        CompletarPagoDemoAPIView.as_view(),
        name='api-orden-pago-demo',
    ),
    path('incidentes/', OrdenIncidentesAPIView.as_view(), name='api-ordenes-incidentes'),
    path('<int:pk>/', OrdenDetalleAPIView.as_view(), name='api-ordenes-detalle'),
    path('<int:pk>/cancelar/', OrdenCancelarAPIView.as_view(), name='api-ordenes-cancelar'),
    path('<int:pk>/estado/', OrdenEstadoAPIView.as_view(), name='api-ordenes-estado'),
    path('<int:pk>/conciliar/', OrdenConciliarAPIView.as_view(), name='api-ordenes-conciliar'),
]