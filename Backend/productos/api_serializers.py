"""Datos públicos para el catálogo del e-commerce."""
from rest_framework import serializers

from .models import Categoria, Producto


class CategoriaPublicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Categoria
        fields = ('id', 'nombre', 'descripcion')
        read_only_fields = fields


class ProductoPublicSerializer(serializers.ModelSerializer):
    categoria = CategoriaPublicSerializer(read_only=True)

    class Meta:
        model = Producto
        fields = ('id', 'nombre', 'precio', 'stock_fisico', 'categoria')
        read_only_fields = fields
