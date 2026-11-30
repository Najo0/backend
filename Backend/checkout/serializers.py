"""Validación y creación de checkout para productos SQL y MongoDB."""

from decimal import Decimal
from bson import Decimal128, ObjectId
from django.db import transaction
from rest_framework import serializers
from ordenes.models import Orden, DetalleOrdenMongo, DetalleOrden
from ordenes.serializers import CantidadEnteraField
from productos.models import Producto
from productos.mongo import prod_collection
from carrito.inventory import (
    StockInsuficiente,
    reservar_stock_orden,
    stock_disponible,
)

class EntregaCheckoutSerializer(serializers.Serializer):
    tipo_entrega = serializers.ChoiceField(choices=[
        Orden.TipoEntrega.RETIRO,
        Orden.TipoEntrega.DESPACHO,
    ])

    nombre_receptor = serializers.CharField(
        min_length=2,
        max_length=120,
        trim_whitespace=True
    )

    telefono_contacto = serializers.CharField(
        max_length=30,
        required=False,
        allow_blank=True,
        trim_whitespace=True
    )

    direccion_entrega = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
        trim_whitespace=True
    )

    comuna_entrega = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
        trim_whitespace=True
    )

    def validate(self, attrs):
        if attrs['tipo_entrega'] == Orden.TipoEntrega.DESPACHO:
            errores = {}

            for campo in (
                'telefono_contacto',
                'direccion_entrega',
                'comuna_entrega'
            ):
                if not attrs.get(campo, '').strip():
                    errores[campo] = 'Obligatorio para entrega por despacho.'

            if errores:
                raise serializers.ValidationError(errores)
        else:
            attrs['direccion_entrega'] = ''
            attrs['comuna_entrega'] = ''

        return attrs


class ItemCheckoutSerializer(serializers.Serializer):
    tipo = serializers.ChoiceField(
        choices=['sql', 'mongo'],
        default='sql'
    )

    producto_id = serializers.CharField(max_length=24)
    cantidad = CantidadEnteraField(min_value=1, max_value=100)

    def validate(self, attrs):
        tipo = attrs['tipo']
        producto_id = attrs['producto_id']

        if tipo == 'sql':
            try:
                attrs['producto_id'] = int(producto_id)

                if attrs['producto_id'] < 1:
                    raise ValueError
            except (ValueError, TypeError):
                raise serializers.ValidationError({
                    'producto_id': 'ID SQL no válido.'
                })

        elif tipo == 'mongo':
            if not ObjectId.is_valid(producto_id):
                raise serializers.ValidationError({
                    'producto_id': 'ObjectId de MongoDB no válido.'
                })

        return attrs


class ItemsCheckoutSerializer(serializers.Serializer):
    items = ItemCheckoutSerializer(many=True, allow_empty=False)

    def validate_items(self, items):
        if len(items) > 50:
            raise serializers.ValidationError(
                'Una orden admite hasta 50 productos diferentes.'
            )

        claves = [
            (item['tipo'], str(item['producto_id']))
            for item in items
        ]

        if len(set(claves)) != len(claves):
            raise serializers.ValidationError(
                'No repitas productos; suma las cantidades.'
            )

        return items

def cotizar_items_mixtos(items, *, bloquear=False):
    lineas = []
    errores = []
    ids_sql = sorted({
        item['producto_id']
        for item in items
        if item['tipo'] == 'sql'
    })
    productos_sql = Producto.objects.select_related('categoria').filter(
        pk__in=ids_sql
    ).order_by('pk')
    if bloquear:
        productos_sql = productos_sql.select_for_update()
    por_id_sql = {producto.pk: producto for producto in productos_sql}

    for numero_linea, item in enumerate(items, start=1):
        errores_linea = []
        producto_id = str(item['producto_id'])
        cantidad = item['cantidad']

        if item['tipo'] == 'sql':
            producto = por_id_sql.get(item['producto_id'])
            if producto is None:
                errores_linea.append('El producto no existe.')
            else:
                if (
                    producto.state != 'Activo'
                    or producto.categoria.state != 'Activo'
                ):
                    errores_linea.append('El producto o su categoría no están activos.')
                if not producto.nombre:
                    errores_linea.append('El producto no tiene nombre válido.')
                if producto.precio is None or producto.precio < 0:
                    errores_linea.append('El precio vigente no es válido.')

                stock = stock_disponible('sql', producto.pk)
                if stock is None:
                    errores_linea.append('No se pudo determinar el stock físico disponible.')
                elif stock < cantidad:
                    errores_linea.append(
                        f'Stock insuficiente: disponibles {stock}, solicitadas {cantidad}.'
                    )

                if not errores_linea:
                    subtotal = producto.precio * cantidad
                    lineas.append({
                        'tipo': 'sql',
                        'producto': producto,
                        'producto_id': producto.pk,
                        'nombre_producto': producto.nombre,
                        'precio_unitario': producto.precio,
                        'moneda': 'CLP',
                        'cantidad': cantidad,
                        'subtotal': subtotal,
                    })

            if errores_linea:
                errores.append(
                    f'Línea {numero_linea} (SQL, producto {producto_id}): '
                    + ' '.join(errores_linea)
                )
            continue

        documento = prod_collection.find_one({
            '_id': ObjectId(item['producto_id']),
        })

        if documento is None:
            errores.append(
                f'Línea {numero_linea} (MongoDB, producto {producto_id}): '
                'El producto no existe.'
            )
            continue

        if documento.get('estado') != 'Activo':
            errores_linea.append('El producto no está activo.')

        precio = documento.get('precio')

        if isinstance(precio, Decimal128):
            precio = precio.to_decimal()

        if isinstance(precio, Decimal):
            if precio != precio.to_integral_value():
                errores_linea.append('El precio vigente debe ser un entero.')
            else:
                precio = int(precio)

        if isinstance(precio, bool) or not isinstance(precio, int) or precio < 0:
            errores_linea.append('El precio vigente no es válido.')

        stock = stock_disponible('mongo', item['producto_id'])
        if isinstance(stock, bool) or not isinstance(stock, int):
            errores_linea.append('No se pudo determinar el stock físico disponible.')
        elif stock < cantidad:
            errores_linea.append(
                f'Stock insuficiente: disponibles {stock}, solicitadas {cantidad}.'
            )

        moneda = documento.get('moneda', 'CLP')
        if (not isinstance(moneda, str) or len(moneda) != 3
                or not moneda.isascii() or not moneda.isalpha()):
            errores_linea.append('La moneda del producto no es válida.')

        nombre = documento.get('nombre')
        if not isinstance(nombre, str) or not nombre.strip():
            errores_linea.append('El producto no tiene nombre válido.')

        if errores_linea:
            errores.append(
                f'Línea {numero_linea} (MongoDB, producto {producto_id}): '
                + ' '.join(errores_linea)
            )
        else:
            subtotal = precio * cantidad
            lineas.append({
                'tipo': 'mongo',
                'producto_mongo_id': str(documento['_id']),
                'nombre_producto': nombre,
                'precio_unitario': precio,
                'moneda': moneda.upper(),
                'cantidad': cantidad,
                'subtotal': subtotal,
            })

    if errores:
        raise serializers.ValidationError({'items': errores})

    total = sum(linea['subtotal'] for linea in lineas)
    monedas = {linea['moneda'] for linea in lineas}
    if len(monedas) != 1:
        raise serializers.ValidationError({
            'items': ['Todos los productos de una orden deben usar la misma moneda.']
        })

    return lineas, total


class ConfirmarCheckoutSerializer(ItemsCheckoutSerializer):
    entrega = EntregaCheckoutSerializer()
    @transaction.atomic
    def create(self, validated_data):
        items = validated_data['items']
        entrega = validated_data.pop('entrega')
        idempotency_key = validated_data.pop('idempotency_key')
        request_hash = validated_data.pop('request_hash')
        lineas, total = cotizar_items_mixtos(items, bloquear=True)
        monedas = {linea['moneda'] for linea in lineas}
        if len(monedas) != 1:
            raise serializers.ValidationError({
                'items': 'Todos los productos de una orden deben usar la misma moneda.'
            })
        usuario = validated_data['usuario']
        orden = Orden.objects.create(
            usuario=usuario,
            total=total,
            moneda=monedas.pop(),
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            **entrega
        )

        for linea in lineas:

            if linea['tipo'] == 'sql':

                DetalleOrden.objects.create(
                    orden=orden,
                    producto=linea['producto'],
                    nombre_producto=linea['nombre_producto'],
                    precio_unitario=linea['precio_unitario'],
                    cantidad=linea['cantidad'],
                    subtotal=linea['subtotal'],
                )

            else:
                DetalleOrdenMongo.objects.create(
                    orden=orden,
                    producto_mongo_id=linea['producto_mongo_id'],
                    nombre_producto=linea['nombre_producto'],
                    precio_unitario=linea['precio_unitario'],
                    cantidad=linea['cantidad'],
                    subtotal=linea['subtotal'],
                )

        inventory_lines = [
            {
                'tipo': linea['tipo'],
                'product_id': str(
                    linea['producto_id']
                    if linea['tipo'] == 'sql'
                    else linea['producto_mongo_id']
                ),
                'cantidad': linea['cantidad'],
            }
            for linea in lineas
        ]
        try:
            reservar_stock_orden(
                orden,
                inventory_lines,
                idempotency_key,
                request_hash,
            )
        except StockInsuficiente:
            raise serializers.ValidationError({
                'items': 'No hay suficiente stock disponible para reservar la orden.'
            })
        return orden
