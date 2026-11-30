from django.urls import path
from . import views

urlpatterns = [
    path('main_producto/', views.main_producto, name='main_producto'),
    path('producto_crear/', views.producto_crear, name='producto_crear'),
    path('producto_guardar/', views.producto_guardar, name='producto_guardar'),
    path('producto_editar/<int:producto_id>/', views.producto_editar, name='producto_editar'),
    path('producto_actualizar/<int:producto_id>/', views.producto_actualizar, name='producto_actualizar'),
    path('producto_desactivar/<int:producto_id>/', views.producto_desactivar, name='producto_desactivar'),
]
