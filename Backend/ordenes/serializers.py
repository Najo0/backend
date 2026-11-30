"""Validaciones de pedidos; el cliente nunca determina el precio ni el dueño."""
import re
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from pymongo.errors import PyMongoError
from rest_framework import serializers

from carrito.inventory import (
    StockInsuficiente,
    reservar_stock_orden,
    stock_disponible,
)
from carrito.models import ReservaStock
from productos.models import Producto
from productos.mongo import (
    inventory_reservations_collection,
    inventory_movements_collection,
)
from .models import DetalleOrden, DetalleOrdenMongo, Orden, PagoTransaccion


class CantidadEnteraField(serializers.IntegerField):
    def to_internal_value(self, data):
        if (
            isinstance(data, bool)
            or isinstance(data, (float, Decimal))
            or (
                isinstance(data, str)
                and not re.fullmatch(r'[0-9]+', data.strip())
            )
        ):
            raise serializers.ValidationError(
                'La cantidad debe ser un número entero.'
            )
        return super().to_internal_value(data)


class DetalleOrdenSerializer(serializers.ModelSerializer):
    producto_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = DetalleOrden
        fields = ('producto_id', 'nombre_producto', 'precio_unitario', 'cantidad', 'subtotal')
        read_only_fields = fields


class DetalleOrdenMongoSerializer(serializers.ModelSerializer):

    class Meta:
        model = DetalleOrdenMongo
        fields = (
            'producto_mongo_id',
            'nombre_producto',
            'precio_unitario',
            'cantidad',
            'subtotal',
        )
        read_only_fields = fields


class OrdenSerializer(serializers.ModelSerializer):
    usuario_id = serializers.IntegerField(read_only=True)
    detalles = DetalleOrdenSerializer(many=True, read_only=True)
    detalles_mongo = DetalleOrdenMongoSerializer(many=True,read_only=True)
    estado_pago = serializers.SerializerMethodField()

    class Meta:
        model = Orden
        fields = (
            'id', 'usuario_id', 'estado', 'total', 'tipo_entrega', 'nombre_receptor',
            'moneda', 'estado_pago', 'telefono_contacto', 'direccion_entrega', 'comuna_entrega',
            'created', 'updated', 'detalles', "detalles_mongo",
        )
        read_only_fields = fields

    def get_estado_pago(self, orden):
        if orden.estado == Orden.Estado.COMPLETADA:
            return 'pagado'

        pago = next(iter(orden.pagos.all()), None)
        if pago is None:
            return 'no informado'

        estados_pago = {
            PagoTransaccion.Estado.APROBADO: 'pagado',
            PagoTransaccion.Estado.RECHAZADO: 'rechazado',
            PagoTransaccion.Estado.ANULADO: 'anulado',
            PagoTransaccion.Estado.EXPIRADO: 'expirado',
            PagoTransaccion.Estado.ERROR: 'error',
            PagoTransaccion.Estado.CREANDO: 'pendiente',
            PagoTransaccion.Estado.INICIADO: 'pendiente',
            PagoTransaccion.Estado.CONFIRMANDO: 'pendiente',
            PagoTransaccion.Estado.INDETERMINADO: 'pendiente',
        }
        return estados_pago.get(pago.estado, 'no informado')


# SCRUM-86: Revisar pagos y reservas interrumpidas.
class OrdenConciliacionSerializer(OrdenSerializer):
    diagnostico = serializers.SerializerMethodField()

    class Meta(OrdenSerializer.Meta):
        fields = OrdenSerializer.Meta.fields + ('diagnostico',)
        read_only_fields = fields

    def get_diagnostico(self, orden):
        problemas = []
        pagos = orden.pagos.all()
        reservas = orden.reservas_stock.all()

        aprobado = pagos.filter(
            estado=PagoTransaccion.Estado.APROBADO
        ).exists()

        pendiente = pagos.filter(
            estado__in=[
                PagoTransaccion.Estado.INDETERMINADO,
                PagoTransaccion.Estado.ERROR,
            ]
        ).exists()

        procesada = orden.estado in (
            Orden.Estado.PROCESANDO,
            Orden.Estado.COMPLETADA,
            Orden.Estado.ENVIADO,
            Orden.Estado.ENTREGADO,
        )

        if pendiente:
            problemas.append('Pago pendiente de conciliacion')

        if aprobado and not procesada:
            problemas.append('Pago aprobado con orden pendiente')

        if pagos.exists() and procesada and not aprobado:
            problemas.append('Orden procesada sin pago aprobado')

        if reservas.filter(
            estado=ReservaStock.Estado.CONFIRMADA
        ).exists() and not aprobado:
            problemas.append('Reserva confirmada sin pago aprobado')

        if reservas.filter(
            estado=ReservaStock.Estado.ACTIVA,
            vence_en__lte=timezone.now(),
        ).exists():
            problemas.append('Reserva vencida y activa')

        # SCRUM-86: Revisar movimientos de inventario.
        movimientos = orden.movimientos_inventario.filter(tipo='venta')

        if aprobado:
            for detalle in orden.detalles.all():
                if not movimientos.filter(
                    catalogo='sql',
                    producto_id=str(detalle.producto_id),
                    cantidad=detalle.cantidad,
                ).exists():
                    problemas.append(
                        f'Stock SQL inconsistente: {detalle.producto_id}'
                    )

        # SCRUM-86: Verificar productos y reservas MongoDB.
        detalles_mongo = list(orden.detalles_mongo.all())

        if detalles_mongo:
            try:
                reserva_mongo = None

                if orden.idempotency_key:
                    reserva_mongo = inventory_reservations_collection.find_one({
                        '_id': f'{orden.usuario_id}:{orden.idempotency_key}',
                        'order_id': orden.pk,
                    })

                estado_reserva = (
                    reserva_mongo.get('status')
                    if reserva_mongo
                    else 'sin_reserva'
                )

                if aprobado or (pagos.exists() and procesada):
                    lineas = sorted([
                        {
                            'product_id': detalle.producto_mongo_id,
                            'quantity': detalle.cantidad,
                        }
                        for detalle in detalles_mongo
                    ], key=lambda item: item['product_id'])

                    if (
                        not reserva_mongo
                        or estado_reserva != 'confirmed'
                        or reserva_mongo.get('user_id') != orden.usuario_id
                        or reserva_mongo.get('lines') != lineas
                    ):
                        problemas.append('Reserva MongoDB inconsistente')

                elif estado_reserva == 'confirmed':
                    problemas.append('Reserva MongoDB confirmada sin pago')

                # SCRUM-86: Comparar movimientos MongoDB.
                for detalle in detalles_mongo:
                    producto_id = detalle.producto_mongo_id

                    movimiento_sql = movimientos.filter(
                        catalogo='mongo',
                        producto_id=producto_id,
                        cantidad=detalle.cantidad,
                    ).exists()

                    movimiento_mongo = inventory_movements_collection.find_one({
                        '_id': f'{orden.pk}:mongo:venta:{producto_id}',
                    })

                    if aprobado or (pagos.exists() and procesada):
                        if (
                            not movimiento_sql
                            or not movimiento_mongo
                            or movimiento_mongo.get('cantidad') != detalle.cantidad
                            or movimiento_mongo.get('order_id') != orden.pk
                            or movimiento_mongo.get('tipo') != 'venta'
                        ):
                            problemas.append(
                                f'Stock MongoDB inconsistente: {producto_id}'
                            )

                    elif movimiento_sql or movimiento_mongo:
                        problemas.append(
                            f'Stock MongoDB confirmado sin pago: {producto_id}'
                        )

            except PyMongoError:
                problemas.append('No se pudo consultar MongoDB')

        return {
            'requiere_revision': bool(problemas),
            'problemas': problemas,
        }


class ItemOrdenEntradaSerializer(serializers.Serializer):
    producto_id = serializers.IntegerField(min_value=1)
    cantidad = CantidadEnteraField(min_value=1, max_value=100)


def cotizar_items(items, *, bloquear=False):
    """Valida el catálogo y cotiza los ítems usando solo precios del servidor.

    La confirmación usa bloqueo de filas y una transacción; la vista previa
    no reserva precio, inventario ni genera una orden.
    """
    ids = sorted(item['producto_id'] for item in items)
    productos = Producto.objects.select_related('categoria').filter(pk__in=ids).order_by('pk')
    if bloquear:
        productos = productos.select_for_update()
    por_id = {producto.pk: producto for producto in productos}
    for producto_id in ids:
        producto = por_id.get(producto_id)
        if (producto is None or producto.state != 'Activo' or
                producto.categoria.state != 'Activo' or not producto.nombre or
                producto.precio is None or producto.precio < 0):
            raise serializers.ValidationError({
                'items': f'El producto {producto_id} no existe o no está disponible.'
            })
        disponible = stock_disponible('sql', producto.pk)
        cantidad = next(
            item['cantidad'] for item in items
            if item['producto_id'] == producto_id
        )
        if disponible is not None and disponible < cantidad:
            raise serializers.ValidationError({
                'items': f'No hay suficientes unidades disponibles del producto {producto_id}.'
            })

    lineas = []
    total = 0
    for item in items:
        producto = por_id[item['producto_id']]
        subtotal = producto.precio * item['cantidad']
        total += subtotal
        lineas.append({
            'producto': producto, 'producto_id': producto.pk,
            'nombre_producto': producto.nombre,
            'precio_unitario': producto.precio,
            'moneda': 'CLP',
            'cantidad': item['cantidad'], 'subtotal': subtotal,
        })
    return lineas, total


class OrdenCrearSerializer(serializers.Serializer):
    items = ItemOrdenEntradaSerializer(many=True, allow_empty=False)

    def validate_items(self, items):
        if len(items) > 50:
            raise serializers.ValidationError('Una orden admite hasta 50 productos diferentes.')
        ids = [item['producto_id'] for item in items]
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError('No repitas productos; suma las cantidades.')
        return items

    @transaction.atomic
    def create(self, validated_data):
        items = validated_data['items']
        usuario = validated_data['usuario']
        idempotency_key = validated_data.pop('idempotency_key')
        request_hash = validated_data.pop('request_hash')
        lineas, total = cotizar_items(items, bloquear=True)
        # La API tradicional de órdenes continúa funcionando sin datos de entrega.
        campos_entrega = (
            'tipo_entrega', 'nombre_receptor', 'telefono_contacto',
            'direccion_entrega', 'comuna_entrega',
        )
        datos_entrega = {
            campo: validated_data[campo]
            for campo in campos_entrega if campo in validated_data
        }
        orden = Orden.objects.create(
            usuario=usuario,
            total=total,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            **datos_entrega,
        )
        DetalleOrden.objects.bulk_create([
            DetalleOrden(
                orden=orden, producto=linea['producto'],
                nombre_producto=linea['nombre_producto'],
                precio_unitario=linea['precio_unitario'],
                cantidad=linea['cantidad'], subtotal=linea['subtotal'],
            ) for linea in lineas
        ])
        try:
            reservar_stock_orden(
                orden,
                [
                    {
                        'tipo': 'sql',
                        'product_id': linea['producto_id'],
                        'cantidad': linea['cantidad'],
                    }
                    for linea in lineas
                ],
                idempotency_key,
                request_hash,
            )
        except StockInsuficiente:
            raise serializers.ValidationError({
                'items': 'No hay suficiente stock disponible para reservar la orden.'
            })
        return orden


class OrdenEstadoSerializer(serializers.Serializer):
    estado = serializers.ChoiceField(choices=Orden.Estado.choices)