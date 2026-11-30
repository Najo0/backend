from django.contrib import admin
from .models import Categoria, Producto


@admin.register(Categoria)
class CategoriaAdmin(admin.ModelAdmin):
    list_display = ('id', 'nombre', 'state')
    search_fields = ('nombre',)
    list_filter = ('state',)


@admin.register(Producto)
class ProductoAdmin(admin.ModelAdmin):
    list_display = ('id', 'nombre', 'precio', 'stock_fisico', 'categoria', 'state')
    search_fields = ('nombre',)
    list_filter = ('categoria', 'state')
