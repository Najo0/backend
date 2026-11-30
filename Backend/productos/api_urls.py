from django.urls import path

from .api_views import CategoriasPublicListAPIView, ProductoPublicDetailAPIView, ProductosPublicListAPIView

urlpatterns = [
    path('categorias/', CategoriasPublicListAPIView.as_view(), name='api-catalogo-categorias'),
    path('productos/', ProductosPublicListAPIView.as_view(), name='api-catalogo-productos'),
    path('productos/<int:pk>/', ProductoPublicDetailAPIView.as_view(), name='api-catalogo-producto'),
]
