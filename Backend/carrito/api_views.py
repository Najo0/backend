"""API de carrito anónimo y persistente por usuario."""

import re
from decimal import Decimal

from bson import Decimal128, ObjectId
from django.db import transaction
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from pymongo.errors import PyMongoError
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from productos.models import Producto
from productos.mongo import prod_collection
from .inventory import (
    expirar_reservas_vencidas,
    stock_disponible,
)
from .models import CarritoUsuario


MAX_CANTIDAD = 100
MAX_PRODUCTOS = 50


def validar_cantidad(valor):
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor
    if isinstance(valor, str) and re.fullmatch(r'[0-9]+', valor.strip()):
        return int(valor)
    return None


def obtener_detalle_producto(tipo, producto_id):
    if tipo == 'sql':
        if not str(producto_id).isdigit():
            return None

        producto = (
            Producto.objects
            .select_related('categoria')
            .filter(pk=int(producto_id))
            .first()
        )
        if producto is None:
            return None

        precio = producto.precio
        detalle = {
            'id': str(producto.pk),
            'tipo': 'sql',
            'nombre': producto.nombre or f'Producto {producto.pk}',
            'precio': (
                precio
                if isinstance(precio, int) and not isinstance(precio, bool) and precio >= 0
                else None
            ),
            'moneda': 'CLP',
            'stock_disponible': stock_disponible(tipo, producto.pk),
        }

        if (producto.state != 'Activo' or producto.categoria.state != 'Activo'
                or not producto.nombre or detalle['precio'] is None):
            detalle['estado_disponibilidad'] = 'desactivado'
        elif detalle['stock_disponible'] == 0:
            detalle['estado_disponibilidad'] = 'agotado'
        else:
            detalle['estado_disponibilidad'] = 'disponible'
        return detalle

    if tipo != 'mongo' or not ObjectId.is_valid(str(producto_id)):
        return None

    documento = prod_collection.find_one({'_id': ObjectId(producto_id)})
    if documento is None:
        return None

    precio = documento.get('precio')
    if isinstance(precio, Decimal128):
        precio = precio.to_decimal()
    if isinstance(precio, Decimal):
        if precio != precio.to_integral_value():
            precio = None
        else:
            precio = int(precio)
    if isinstance(precio, bool) or not isinstance(precio, int) or precio < 0:
        precio = None

    moneda = documento.get('moneda', 'CLP')
    if not isinstance(moneda, str) or not re.fullmatch(r'[A-Za-z]{3}', moneda):
        moneda = None
    elif moneda:
        moneda = moneda.upper()

    stock = stock_disponible(tipo, producto_id)

    detalle = {
        'id': str(documento['_id']),
        'tipo': 'mongo',
        'nombre': documento.get('nombre') or f'Producto {producto_id}',
        'precio': precio,
        'moneda': moneda,
        'stock_disponible': stock,
        'imagenes': documento.get('imagenes', []),
    }
    if documento.get('estado') != 'Activo' or precio is None or moneda is None:
        detalle['estado_disponibilidad'] = 'desactivado'
    elif stock is None:
        detalle['estado_disponibilidad'] = 'disponibilidad_no_informada'
    elif stock == 0:
        detalle['estado_disponibilidad'] = 'agotado'
    else:
        detalle['estado_disponibilidad'] = 'disponible'
    return detalle


def mensaje_disponibilidad(estado, cantidad=None, stock=None):
    mensajes = {
        'desactivado': 'Este producto está desactivado o ya no está disponible.',
        'agotado': 'Este producto está agotado.',
        'disponibilidad_no_informada': 'No se pudo verificar el stock de este producto.',
        'no_encontrado': 'Este producto ya no existe en el catálogo.',
    }
    if estado == 'cantidad_no_disponible':
        return f'Solo quedan {stock} unidades disponibles; tienes {cantidad} en el carrito.'
    return mensajes.get(estado, 'Este producto no está disponible.')


def obtener_contenedor(request):
    if request.user.is_authenticated:
        carrito, _ = CarritoUsuario.objects.select_for_update().get_or_create(
            usuario=request.user
        )
        return carrito.items, carrito
    return request.session.get('carrito', {}), None


def guardar_contenedor(request, items, contenedor=None):
    if contenedor is not None:
        contenedor.items = items
        contenedor.save(update_fields=['items', 'updated'])
    else:
        request.session['carrito'] = items
        request.session.modified = True


def combinar_carrito_sesion(request, contenedor):
    items_sesion = request.session.get('carrito', {})
    if not items_sesion:
        return []

    cambios = []
    items_usuario = dict(contenedor.items or {})
    for clave, datos in items_sesion.items():
        try:
            tipo, producto_id = clave.split(':', 1)
            cantidad_sesion = validar_cantidad(datos.get('cantidad'))
        except (AttributeError, ValueError):
            cantidad_sesion = None
            tipo, producto_id = '', ''

        if (tipo not in ('sql', 'mongo') or not producto_id
                or cantidad_sesion is None or cantidad_sesion < 1):
            cambios.append({
                'tipo': 'descartado',
                'mensaje': 'Se quitó un producto inválido del carrito temporal.',
            })
            continue

        anterior = items_usuario.get(clave, {}).get('cantidad', 0)
        anterior = validar_cantidad(anterior) or 0
        if clave not in items_usuario and len(items_usuario) >= MAX_PRODUCTOS:
            cambios.append({
                'tipo': 'descartado',
                'producto_id': producto_id,
                'mensaje': (
                    f'Se omitió {producto_id}: el carrito admite hasta '
                    f'{MAX_PRODUCTOS} productos diferentes.'
                ),
            })
            continue
        final = min(anterior + cantidad_sesion, MAX_CANTIDAD)
        items_usuario[clave] = {'cantidad': final}
        detalle = obtener_detalle_producto(tipo, producto_id)
        nombre = detalle['nombre'] if detalle else f'Producto {producto_id}'
        cambios.append({
            'tipo': 'combinado' if anterior else 'agregado',
            'producto_id': producto_id,
            'nombre': nombre,
            'cantidad_anterior': anterior,
            'cantidad_temporal': cantidad_sesion,
            'cantidad_final': final,
            'mensaje': (
                f'Se combinaron las cantidades de {nombre}.'
                if anterior
                else f'Se conservó {nombre} en tu cuenta.'
            ),
        })
        if anterior + cantidad_sesion > MAX_CANTIDAD:
            cambios[-1]['mensaje'] = (
                f'Se ajustó {nombre} al máximo de '
                f'{MAX_CANTIDAD} unidades por producto.'
            )

    contenedor.items = items_usuario
    contenedor.save(update_fields=['items', 'updated'])
    request.session['carrito'] = {}
    request.session.modified = True
    return cambios


def obtener_carrito(request, cambios_combinacion=None):
    expirar_reservas_vencidas()
    if request.user.is_authenticated:
        with transaction.atomic():
            contenedor, _ = CarritoUsuario.objects.select_for_update().get_or_create(
                usuario=request.user
            )
            cambios = combinar_carrito_sesion(request, contenedor)
            carrito = dict(contenedor.items or {})
    else:
        carrito = request.session.get('carrito', {})
        cambios = []

    if any(clave.startswith('mongo:') for clave in carrito):
        expirar_reservas_vencidas(include_mongo=True)

    items = []
    no_disponibles = []
    total_por_moneda = {}
    cantidad_total = 0

    for clave, datos in carrito.items():
        try:
            tipo, producto_id = clave.split(':', 1)
            cantidad = validar_cantidad(datos.get('cantidad'))
        except (AttributeError, ValueError):
            tipo, producto_id, cantidad = '', clave, None

        if tipo not in ('sql', 'mongo') or cantidad is None or cantidad < 1:
            no_disponibles.append({
                'tipo': tipo,
                'id': producto_id,
                'cantidad': cantidad,
                'estado_disponibilidad': 'no_disponible',
                'mensaje': 'La línea del carrito no tiene una cantidad válida.',
            })
            continue

        detalle = obtener_detalle_producto(tipo, producto_id)
        if detalle is None:
            detalle = {
                'id': producto_id,
                'tipo': tipo,
                'nombre': f'Producto {producto_id}',
                'precio': None,
                'moneda': None,
                'stock_disponible': None,
                'estado_disponibilidad': 'no_encontrado',
            }

        estado = detalle['estado_disponibilidad']
        stock = detalle['stock_disponible']
        if estado == 'disponible' and stock is not None and cantidad > stock:
            estado = 'cantidad_no_disponible'

        subtotal = (
            detalle['precio'] * cantidad
            if detalle['precio'] is not None
            else None
        )
        item = {
            **detalle,
            'cantidad': cantidad,
            'subtotal': subtotal,
            'estado_disponibilidad': estado,
            'disponible': estado == 'disponible',
        }
        items.append(item)
        cantidad_total += cantidad

        if estado != 'disponible':
            no_disponibles.append({
                'tipo': tipo,
                'id': producto_id,
                'nombre': detalle['nombre'],
                'cantidad': cantidad,
                'stock_disponible': stock,
                'estado_disponibilidad': estado,
                'mensaje': mensaje_disponibilidad(estado, cantidad, stock),
            })

        if subtotal is not None and detalle['moneda']:
            moneda = detalle['moneda']
            total_por_moneda[moneda] = total_por_moneda.get(moneda, 0) + subtotal

    moneda = next(iter(total_por_moneda)) if len(total_por_moneda) == 1 else None
    if not total_por_moneda:
        moneda = 'CLP'
        total = 0
    else:
        total = next(iter(total_por_moneda.values())) if moneda else None

    return {
        'items': items,
        'total': total,
        'total_por_moneda': total_por_moneda,
        'cantidad_total': cantidad_total,
        'moneda': moneda,
        'no_disponibles': no_disponibles,
        'cambios_combinacion': cambios_combinacion or cambios,
    }


def error_catalogo():
    return Response(
        {'detail': 'No se pudo consultar el catálogo.'},
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


@method_decorator(csrf_protect, name='dispatch')
class CarritoAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = [SessionAuthentication]

    def get(self, request):
        try:
            return Response(obtener_carrito(request))
        except PyMongoError:
            return error_catalogo()

    @transaction.atomic
    def post(self, request):
        tipo = request.data.get('tipo')
        producto_id = str(request.data.get('producto_id', ''))
        cantidad = validar_cantidad(request.data.get('cantidad', 1))

        if tipo not in ('sql', 'mongo'):
            return Response(
                {'detail': 'Tipo de producto no válido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if cantidad is None or cantidad < 1 or cantidad > MAX_CANTIDAD:
            return Response(
                {'detail': f'La cantidad debe ser un entero entre 1 y {MAX_CANTIDAD}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            expirar_reservas_vencidas(include_mongo=tipo == 'mongo')
            producto = obtener_detalle_producto(tipo, producto_id)
            if producto is None or producto['estado_disponibilidad'] != 'disponible':
                return Response(
                    {'detail': mensaje_disponibilidad(
                        producto['estado_disponibilidad'] if producto else 'no_encontrado'
                    )},
                    status=status.HTTP_409_CONFLICT,
                )

            items, contenedor = obtener_contenedor(request)
            clave = f'{tipo}:{producto_id}'
            cantidad_actual = validar_cantidad(items.get(clave, {}).get('cantidad', 0)) or 0
            nueva_cantidad = cantidad_actual + cantidad
            if nueva_cantidad > MAX_CANTIDAD:
                return Response(
                    {'detail': f'No puedes superar {MAX_CANTIDAD} unidades por producto.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if (producto['stock_disponible'] is not None
                    and nueva_cantidad > producto['stock_disponible']):
                return Response(
                    {'detail': f"Solo hay {producto['stock_disponible']} unidades disponibles."},
                    status=status.HTTP_409_CONFLICT,
                )
            if clave not in items and len(items) >= MAX_PRODUCTOS:
                return Response(
                    {'detail': f'El carrito admite hasta {MAX_PRODUCTOS} productos diferentes.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            monedas_existentes = set()
            for clave_existente in items:
                try:
                    tipo_existente, id_existente = clave_existente.split(':', 1)
                except ValueError:
                    continue
                detalle_existente = obtener_detalle_producto(tipo_existente, id_existente)
                if detalle_existente and detalle_existente['moneda']:
                    monedas_existentes.add(detalle_existente['moneda'])
            if monedas_existentes and producto['moneda'] not in monedas_existentes:
                return Response(
                    {'detail': 'El carrito solo puede contener productos de la misma moneda.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            items = dict(items)
            items[clave] = {'cantidad': nueva_cantidad}
            guardar_contenedor(request, items, contenedor)
            return Response(obtener_carrito(request))
        except PyMongoError:
            return error_catalogo()


@method_decorator(csrf_protect, name='dispatch')
class CarritoItemAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = [SessionAuthentication]

    @transaction.atomic
    def patch(self, request, tipo, producto_id):
        cantidad = validar_cantidad(request.data.get('cantidad'))
        if tipo not in ('sql', 'mongo'):
            return Response(
                {'detail': 'Tipo de producto no válido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if cantidad is None or cantidad < 1 or cantidad > MAX_CANTIDAD:
            return Response(
                {'detail': f'La cantidad debe ser un entero entre 1 y {MAX_CANTIDAD}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            expirar_reservas_vencidas(include_mongo=tipo == 'mongo')
            items, contenedor = obtener_contenedor(request)
            clave = f'{tipo}:{producto_id}'
            if clave not in items:
                return Response(
                    {'detail': 'Producto no encontrado en el carrito.'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            producto = obtener_detalle_producto(tipo, producto_id)
            if producto is None or producto['estado_disponibilidad'] in (
                'desactivado',
                'disponibilidad_no_informada',
            ):
                return Response(
                    {'detail': mensaje_disponibilidad(
                        producto['estado_disponibilidad'] if producto else 'no_encontrado'
                    )},
                    status=status.HTTP_409_CONFLICT,
                )
            if (producto['stock_disponible'] is not None
                    and cantidad > producto['stock_disponible']):
                return Response(
                    {'detail': f"Solo hay {producto['stock_disponible']} unidades disponibles."},
                    status=status.HTTP_409_CONFLICT,
                )

            items = dict(items)
            items[clave] = {'cantidad': cantidad}
            guardar_contenedor(request, items, contenedor)
            return Response(obtener_carrito(request))
        except PyMongoError:
            return error_catalogo()

    @transaction.atomic
    def delete(self, request, tipo, producto_id):
        if tipo not in ('sql', 'mongo'):
            return Response(
                {'detail': 'Tipo de producto no válido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            expirar_reservas_vencidas(include_mongo=tipo == 'mongo')
            items, contenedor = obtener_contenedor(request)
            clave = f'{tipo}:{producto_id}'
            if clave not in items:
                return Response(
                    {'detail': 'Producto no encontrado.'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            items = dict(items)
            del items[clave]
            guardar_contenedor(request, items, contenedor)
            return Response(obtener_carrito(request))
        except PyMongoError:
            return error_catalogo()


@method_decorator(csrf_protect, name='dispatch')
class CarritoVaciarAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = [SessionAuthentication]

    @transaction.atomic
    def delete(self, request):
        try:
            expirar_reservas_vencidas()
            _, contenedor = obtener_contenedor(request)
            guardar_contenedor(request, {}, contenedor)
            return Response(obtener_carrito(request))
        except PyMongoError:
            return error_catalogo()
