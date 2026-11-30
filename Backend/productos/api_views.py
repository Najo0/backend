"""Catálogo público de solo lectura, independiente de las vistas administrativas HTML."""
from django.db.models import Q
from rest_framework import generics, serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny

from .api_serializers import CategoriaPublicSerializer, ProductoPublicSerializer
from .models import Categoria, Producto


class CatalogoPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class CategoriasPublicListAPIView(generics.ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = CategoriaPublicSerializer
    pagination_class = None

    def get_queryset(self):
        return Categoria.objects.filter(state='Activo').exclude(
            Q(nombre__isnull=True) | Q(nombre='')
        ).order_by('nombre', 'id')


class ProductosPublicListAPIView(generics.ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = ProductoPublicSerializer
    pagination_class = CatalogoPagination

    def get_queryset(self):
        # Base de consulta: productos activos con categorías activas
        queryset = Producto.objects.filter(
            state='Activo', categoria__state='Activo', precio__gte=0
        ).exclude(Q(nombre__isnull=True) | Q(nombre='')).select_related('categoria')

        # 1. Filtro por categoría
        categoria = self.request.query_params.get('categoria')
        if categoria is not None:
            if not categoria.isdigit() or int(categoria) <= 0:
                raise serializers.ValidationError({'categoria': 'Debe ser un ID de categoría válido.'})
            queryset = queryset.filter(categoria_id=int(categoria))

        # 2. Filtros por rango de precios
        precio_min = self.request.query_params.get('precio_min')
        if precio_min is not None:
            if not precio_min.isdigit() or int(precio_min) < 0:
                raise serializers.ValidationError({'precio_min': 'Debe ser un valor numérico mayor o igual a 0.'})
            queryset = queryset.filter(precio__gte=int(precio_min))

        precio_max = self.request.query_params.get('precio_max')
        if precio_max is not None:
            if not precio_max.isdigit() or int(precio_max) < 0:
                raise serializers.ValidationError({'precio_max': 'Debe ser un valor numérico mayor o igual a 0.'})
            queryset = queryset.filter(precio__lte=int(precio_max))

        # 3. Búsqueda por texto (nombre de producto o nombre de categoría)
        buscar = self.request.query_params.get('buscar', '').strip()
        if len(buscar) > 100:
            raise serializers.ValidationError({'buscar': 'La búsqueda no puede superar 100 caracteres.'})
        if buscar:
            queryset = queryset.filter(
                Q(nombre__icontains=buscar) | Q(categoria__nombre__icontains=buscar)
            )

        # 4. Ordenamiento configurable por el cliente
        orden = self.request.query_params.get('orden')
        if orden == 'precio_asc':
            return queryset.order_by('precio', 'id')
        elif orden == 'precio_desc':
            return queryset.order_by('-precio', 'id')

        return queryset.order_by('nombre', 'id')


class ProductoPublicDetailAPIView(generics.RetrieveAPIView):
    permission_classes = [AllowAny]
    serializer_class = ProductoPublicSerializer
    lookup_field = 'pk'

    def get_queryset(self):
        return Producto.objects.filter(
            state='Activo', categoria__state='Activo', precio__gte=0
        ).exclude(Q(nombre__isnull=True) | Q(nombre='')).select_related('categoria')
