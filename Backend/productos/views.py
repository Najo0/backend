"""Vistas HTML de productos. No constituyen una API REST."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST
from .models import Categoria, Producto
from .mongo import prod_collection

def _staff_only(request):
    return None if request.user.is_staff else HttpResponseForbidden('Acceso exclusivo para personal autorizado.')


def _datos_validos(request):
    """Devuelve datos validados de un producto, o None si hay errores."""
    nombre = request.POST.get('nombre', '').strip()
    precio_raw = request.POST.get('precio', '').strip()
    stock_raw = request.POST.get('stock_fisico', '').strip()
    categoria_id = request.POST.get('categoria_id', '').strip()
    try:
        precio = int(precio_raw)
    except (TypeError, ValueError):
        precio = -1
    try:
        stock_fisico = int(stock_raw) if stock_raw else None
    except (TypeError, ValueError):
        stock_fisico = -1
    if (
        not nombre
        or precio < 0
        or (stock_fisico is not None and stock_fisico < 0)
        or not categoria_id.isdigit()
    ):
        messages.error(request, 'Debes ingresar nombre, precio, stock entero no negativo o dejarlo vacío, y categoría.')
        return None
    categoria = Categoria.objects.filter(pk=categoria_id, state='Activo').first()
    if categoria is None:
        messages.error(request, 'La categoría indicada no está disponible.')
        return None
    return nombre, precio, stock_fisico, categoria


@login_required
@require_GET
def main_producto(request):
    denied = _staff_only(request)
    if denied is not None:
        return denied
    productos = Producto.objects.filter(state='Activo').select_related('categoria').order_by('nombre')
    return render(request, 'productos/main_producto.html', {'producto_listado': productos})


@login_required
@require_GET
def producto_crear(request):
    denied = _staff_only(request)
    if denied is not None:
        return denied
    categorias = Categoria.objects.filter(state='Activo').order_by('nombre')
    return render(request, 'productos/producto_crear.html', {'categorias': categorias})


@login_required
@require_POST
def producto_guardar(request):
    denied = _staff_only(request)
    if denied is not None:
        return denied
    datos = _datos_validos(request)
    if datos is None:
        return redirect('producto_crear')
    nombre, precio, stock_fisico, categoria = datos
    Producto.objects.create(
        nombre=nombre,
        precio=precio,
        stock_fisico=stock_fisico,
        categoria=categoria,
    )
    messages.success(request, 'Producto ingresado con éxito.')
    return redirect('main_producto')


@login_required
@require_GET
def producto_editar(request, producto_id):
    denied = _staff_only(request)
    if denied is not None:
        return denied
    producto = get_object_or_404(Producto, pk=producto_id, state='Activo')
    categorias = Categoria.objects.filter(state='Activo').order_by('nombre')
    return render(request, 'productos/producto_editar.html', {'producto': producto, 'categorias': categorias})


@login_required
@require_POST
def producto_actualizar(request, producto_id):
    denied = _staff_only(request)
    if denied is not None:
        return denied
    producto = get_object_or_404(Producto, pk=producto_id, state='Activo')
    datos = _datos_validos(request)
    if datos is None:
        return redirect('producto_editar', producto_id=producto.pk)
    producto.nombre, producto.precio, producto.stock_fisico, producto.categoria = datos
    producto.save(update_fields=[
        'nombre', 'precio', 'stock_fisico', 'categoria', 'updated'
    ])
    messages.success(request, 'Producto actualizado con éxito.')
    return redirect('main_producto')


@login_required
@require_POST
def producto_desactivar(request, producto_id):
    """Oculta el producto en la gestión sin borrar sus datos de la base."""
    denied = _staff_only(request)
    if denied is not None:
        return denied
    producto = get_object_or_404(Producto, pk=producto_id, state='Activo')
    producto.state = 'Inactivo'
    producto.save(update_fields=['state', 'updated'])
    messages.success(request, 'Producto desactivado. El registro se conserva.')
    return redirect('main_producto')
