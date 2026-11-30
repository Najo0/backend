
"""Reserva de inventario asociada a órdenes pendientes."""

import hashlib
import json

from datetime import datetime
from datetime import timedelta
from datetime import timezone as zona_horaria

from bson import ObjectId
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from productos.models import Producto
from productos.mongo import (
    inventory_movements_collection,
    inventory_reservations_collection,
    prod_collection,
)

from .models import MovimientoInventario, ReservaStock


RESERVA_MINUTOS = 15


class StockInsuficiente(Exception):
    """El stock disponible no alcanza para todos los productos."""


class ConflictoReserva(Exception):
    """La operación no cumple las condiciones de la reserva."""


def _digest(items):

    payload = json.dumps(
        items,
        sort_keys=True,
        separators=(',', ':'),
    )

    return hashlib.sha256(
        payload.encode('utf-8')
    ).hexdigest()


def _registrar_movimiento_orden(
    orden,
    catalogo,
    producto_id,
    cantidad,
):

    movimiento, creado = MovimientoInventario.objects.get_or_create(
        orden=orden,
        catalogo=catalogo,
        producto_id=str(producto_id),
        tipo=MovimientoInventario.Tipo.VENTA,
        defaults={'cantidad': cantidad},
    )

    if movimiento.cantidad != cantidad:
        raise ConflictoReserva(
            'El movimiento de inventario no coincide con la orden.'
        )

    return creado


# ==================================================
# CONSULTAR RESERVAS SQL ACTIVAS
# ==================================================

def reservas_sql_activas(producto_id):

    return ReservaStock.objects.filter(
        tipo='sql',
        producto_id=str(producto_id),
        estado=ReservaStock.Estado.ACTIVA,
    )


# ==================================================
# CONSULTAR STOCK DISPONIBLE
# ==================================================

def stock_disponible(tipo, producto_id):

    if tipo == 'sql':

        producto = Producto.objects.filter(
            pk=producto_id
        ).first()

        if producto is None or producto.stock_fisico is None:

            return None if producto is not None else 0

        reservado = reservas_sql_activas(
            producto_id
        ).aggregate(
            total=Sum('cantidad')
        )['total'] or 0

        return max(
            0,
            producto.stock_fisico - reservado,
        )

    documento = prod_collection.find_one(
        {
            '_id': ObjectId(str(producto_id))
        },
        {
            'stock_fisico': 1,
            'stock_reservado': 1,
        },
    )

    if documento is None:

        return None

    fisico = documento.get('stock_fisico')
    reservado = documento.get('stock_reservado', 0)

    if (
        isinstance(fisico, bool)
        or not isinstance(fisico, int)
        or isinstance(reservado, bool)
        or not isinstance(reservado, int)
        or reservado < 0
    ):

        return None

    return max(0, fisico - reservado)


# ==================================================
# COLECCION DE RESERVAS
# ==================================================

def _reservas_collection():

    inventory_reservations_collection.create_index(
        [
            ('user_id', 1),
            ('idempotency_key', 1),
        ],
        unique=True,
        name='reserva_usuario_idempotency_unica',
    )

    inventory_reservations_collection.create_index(
        [
            ('expires_at', 1),
            ('status', 1),
        ],
        name='reserva_estado_expiracion_idx',
    )

    return inventory_reservations_collection


# ==================================================
# RESERVA ATOMICA EN MONGODB
# ==================================================

def _reservar_mongo(
    orden,
    idempotency_key,
    request_hash,
    lines,
    expires_at,
):

    if not lines:

        return None

    reservations = _reservas_collection()

    reservation_id = (
        f'{orden.usuario_id}:{idempotency_key}'
    )

    normalized_lines = sorted(
        [
            {
                'product_id': str(line['product_id']),
                'quantity': line['quantity'],
            }
            for line in lines
        ],
        key=lambda line: line['product_id'],
    )

    client = prod_collection.database.client

    def reserve_in_transaction(session):

        existing = reservations.find_one(
            {
                '_id': reservation_id
            },
            session=session,
        )

        if existing:

            if (
                existing['request_hash'] != request_hash
                or existing['order_id'] != orden.pk
                or existing['lines'] != normalized_lines
            ):

                raise ConflictoReserva

            if existing['status'] != 'active':

                raise ConflictoReserva

            return existing

        for line in normalized_lines:

            result = prod_collection.update_one(
                {
                    '_id': ObjectId(line['product_id']),
                    'estado': 'Activo',
                    '$expr': {
                        '$gte': [
                            {
                                '$subtract': [
                                    '$stock_fisico',
                                    {
                                        '$ifNull': [
                                            '$stock_reservado',
                                            0,
                                        ]
                                    },
                                ],
                            },
                            line['quantity'],
                        ],
                    },
                },
                {
                    '$inc': {
                        'stock_reservado': line['quantity']
                    }
                },
                session=session,
            )

            if result.matched_count != 1:

                raise StockInsuficiente

        document = {
            '_id': reservation_id,
            'user_id': orden.usuario_id,
            'idempotency_key': idempotency_key,
            'order_id': orden.pk,
            'request_hash': request_hash,
            'lines': normalized_lines,
            'status': 'active',
            'created_at': timezone.now(),
            'expires_at': expires_at,
        }

        reservations.insert_one(
            document,
            session=session,
        )

        return document

    with client.start_session() as session:

        return session.with_transaction(
            reserve_in_transaction
        )


# ==================================================
# RESERVAR STOCK DE UNA ORDEN
# ==================================================

@transaction.atomic
def reservar_stock_orden(
    orden,
    items,
    idempotency_key,
    request_hash,
):

    """Reserva todas las líneas de la orden."""

    expirar_reservas_vencidas(
        include_mongo=any(
            line['tipo'] == 'mongo'
            for line in items
        )
    )

    expires_at = (
        timezone.now()
        + timedelta(minutes=RESERVA_MINUTOS)
    )

    lines_mongo = []

    for line in sorted(
        items,
        key=lambda item: (
            item['tipo'],
            str(item['product_id']),
        ),
    ):

        product_id = str(line['product_id'])

        if line['tipo'] == 'mongo':

            lines_mongo.append({
                'product_id': product_id,
                'quantity': line['cantidad'],
            })

            continue

        product = (
            Producto.objects.select_for_update()
            .filter(pk=product_id)
            .first()
        )

        if product is None:

            raise StockInsuficiente

        if product.stock_fisico is None:

            continue

        reserved_elsewhere = reservas_sql_activas(
            product_id
        ).aggregate(
            total=Sum('cantidad')
        )['total'] or 0

        if (
            product.stock_fisico - reserved_elsewhere
            < line['cantidad']
        ):

            raise StockInsuficiente

        ReservaStock.objects.create(
            propietario=f'order:{orden.pk}',
            tipo='sql',
            producto_id=product_id,
            orden=orden,
            cantidad=line['cantidad'],
            vence_en=expires_at,
        )

    _reservar_mongo(
        orden,
        idempotency_key,
        request_hash,
        lines_mongo,
        expires_at,
    )


def reservas_orden_validas(
    orden,
    *,
    permitir_vencidas=False,
    resultado_verificado=None,
):

    if orden.estado != 'pendiente':
        return False

    if resultado_verificado not in (
        None,
        'aprobado',
        'rechazado',
    ):
        return False

    # Estados permitidos durante una recuperación.
    estados_sql = [
        ReservaStock.Estado.ACTIVA,
    ]

    estados_mongo = [
        'active',
    ]

    if resultado_verificado == 'aprobado':

        estados_sql.append(
            ReservaStock.Estado.CONFIRMADA
        )

        estados_mongo.append('confirmed')

    elif resultado_verificado == 'rechazado':

        estados_sql.extend([
            ReservaStock.Estado.LIBERADA,
            ReservaStock.Estado.VENCIDA,
        ])

        estados_mongo.extend([
            'released',
            'expired',
        ])

    # Verificar las cantidades originales de SQL.
    lineas_sql = {
        str(detalle.producto_id): detalle.cantidad
        for detalle in orden.detalles.select_related(
            'producto'
        ).all()
        if detalle.producto.stock_fisico is not None
    }

    reservas_sql = {
        reserva.producto_id: reserva.cantidad
        for reserva in ReservaStock.objects.filter(
            orden=orden,
            tipo='sql',
            estado__in=estados_sql,
        )
        if (
            permitir_vencidas
            or reserva.vence_en > timezone.now()
        )
    }

    if reservas_sql != lineas_sql:
        return False

    # Verificar las cantidades originales de MongoDB.
    lineas_mongo = sorted(
        [
            {
                'product_id': detalle.producto_mongo_id,
                'quantity': detalle.cantidad,
            }
            for detalle in orden.detalles_mongo.all()
        ],
        key=lambda line: line['product_id'],
    )

    if not lineas_mongo:
        return orden.detalles.exists()

    if not orden.idempotency_key:
        return False

    reserva_mongo = _reservas_collection().find_one({
        '_id': (
            f'{orden.usuario_id}:'
            f'{orden.idempotency_key}'
        ),
    })

    if (
        reserva_mongo is None
        or reserva_mongo.get('status') not in estados_mongo
        or reserva_mongo.get('order_id') != orden.pk
        or reserva_mongo.get('user_id') != orden.usuario_id
        or reserva_mongo.get('lines') != lineas_mongo
    ):
        return False

    vence_en = reserva_mongo.get('expires_at')

    if not isinstance(vence_en, datetime):
        return False

    if timezone.is_naive(vence_en):

        vence_en = timezone.make_aware(
            vence_en,
            zona_horaria.utc,
        )

    return (
        permitir_vencidas
        or vence_en > timezone.now()
    )


# ==================================================
# LIBERACION ATOMICA EN MONGODB
# ==================================================

def _liberar_mongo(
    reservation_id,
    status,
    *,
    pago_descartado=False,
    orden=None,
    reserva_obligatoria=False,
):

    if status not in ('released', 'expired'):

        raise ConflictoReserva(
            "Estado de liberación no válido."
        )

    if status == 'expired' and pago_descartado is not True:

        raise ConflictoReserva(
            "Primero se debe verificar el estado del pago."
        )

    reservations = _reservas_collection()

    client = prod_collection.database.client

    def release_in_transaction(session):

        reservation = reservations.find_one(
            {
                '_id': reservation_id
            },
            session=session,
        )

        if reservation is None:

            if reserva_obligatoria:

                raise ConflictoReserva(
                    "No se encontró la reserva de la orden."
                )

            return None

        # Verificar que la reserva pertenece a la orden.
        if orden is not None:

            if (
                reservation['order_id'] != orden.pk
                or reservation['user_id'] != orden.usuario_id
            ):

                raise ConflictoReserva(
                    "La reserva no pertenece a esta orden."
                )

        # No cancelar inventario consolidado.
        if reservation['status'] == 'confirmed':

            raise ConflictoReserva(
                "La reserva ya fue confirmada."
            )

        # Evitar liberaciones duplicadas.
        if reservation['status'] in ('released', 'expired'):

            return None

        if reservation['status'] != 'active':

            raise ConflictoReserva(
                "La reserva no se encuentra activa."
            )

        # Verificar que el pago fue descartado.
        if pago_descartado is not True:

            raise ConflictoReserva(
                "Primero se debe verificar el estado del pago."
            )

        # Comprobar el plazo de vencimiento.
        if status == 'expired':

            vencimiento = reservation['expires_at']

            if timezone.is_naive(vencimiento):

                vencimiento = timezone.make_aware(
                    vencimiento,
                    zona_horaria.utc,
                )

            if vencimiento > timezone.now():

                raise ConflictoReserva(
                    "La reserva todavía no ha vencido."
                )

        # Liberar únicamente el stock reservado.
        for line in reservation['lines']:

            resultado = prod_collection.update_one(
                {
                    '_id': ObjectId(line['product_id']),
                    'stock_reservado': {
                        '$gte': line['quantity']
                    },
                },
                {
                    '$inc': {
                        'stock_reservado': -line['quantity']
                    }
                },
                session=session,
            )

            if resultado.matched_count != 1:

                raise ConflictoReserva(
                    "Stock reservado inconsistente."
                )

        # Registrar la liberación de la reserva.
        resultado = reservations.update_one(
            {
                '_id': reservation_id,
                'status': 'active',
            },
            {
                '$set': {
                    'status': status,
                    'released_at': timezone.now(),
                },
            },
            session=session,
        )

        if resultado.matched_count != 1:

            raise ConflictoReserva(
                "No se pudo liberar la reserva."
            )

        return reservation['order_id']

    with client.start_session() as session:

        return session.with_transaction(
            release_in_transaction
        )


# ==================================================
# LIBERAR RESERVAS DE UNA ORDEN
# ==================================================

@transaction.atomic
def liberar_reservas_orden(
    orden,
    estado=ReservaStock.Estado.LIBERADA,
    *,
    pago_descartado=False,
):

    from ordenes.models import PagoTransaccion

    if estado not in (
        ReservaStock.Estado.LIBERADA,
        ReservaStock.Estado.VENCIDA,
    ):

        raise ConflictoReserva(
            "Estado de liberación no válido."
        )

    # No liberar reservas SQL confirmadas.
    if ReservaStock.objects.filter(
        orden=orden,
        estado=ReservaStock.Estado.CONFIRMADA,
    ).exists():

        raise ConflictoReserva(
            "La reserva ya fue confirmada."
        )

    # No liberar reservas con pagos aprobados.
    if PagoTransaccion.objects.filter(
        orden=orden,
        estado=PagoTransaccion.Estado.APROBADO,
    ).exists():

        raise ConflictoReserva(
            "La orden tiene un pago aprobado."
        )

    # Verificar el estado del pago.
    if pago_descartado is not True:

        if PagoTransaccion.objects.filter(
            orden=orden,
        ).exists():

            raise ConflictoReserva(
                "Primero se debe verificar el estado del pago."
            )

        if estado == ReservaStock.Estado.VENCIDA:

            raise ConflictoReserva(
                "Primero se debe verificar el estado del pago."
            )

    mongo_status = (
        'expired'
        if estado == ReservaStock.Estado.VENCIDA
        else 'released'
    )

    tiene_productos_mongo = (
        orden.detalles_mongo.exists()
    )

    # Liberar las reservas de MongoDB.
    if tiene_productos_mongo:

        if not orden.idempotency_key:

            raise ConflictoReserva(
                "La orden no tiene una clave de reserva."
            )

        _liberar_mongo(
            f'{orden.usuario_id}:{orden.idempotency_key}',
            mongo_status,
            pago_descartado=pago_descartado,
            orden=orden,
            reserva_obligatoria=True,
        )

    # Liberar únicamente las reservas SQL activas.
    reservas_sql = (
        ReservaStock.objects.select_for_update()
        .filter(
            orden=orden,
            estado=ReservaStock.Estado.ACTIVA,
        )
    )

    reservas_sql.update(
        estado=estado,
        updated=timezone.now(),
    )


# ==================================================
# VENCIMIENTO SEGURO DE RESERVAS
# ==================================================

@transaction.atomic
def expirar_reservas_vencidas(*, include_mongo=False):

    from ordenes.models import (
        Orden,
        DetalleOrdenMongo,
        PagoTransaccion,
    )

    ahora = timezone.now()

    # Identificar órdenes con intentos de pago.
    ordenes_con_pago = PagoTransaccion.objects.values_list(
        'orden_id',
        flat=True,
    )

    # Identificar órdenes con productos MongoDB.
    ordenes_con_mongo = DetalleOrdenMongo.objects.values_list(
        'orden_id',
        flat=True,
    )

    # Buscar reservas SQL activas y vencidas.
    reservas_vencidas = ReservaStock.objects.filter(
        tipo='sql',
        estado=ReservaStock.Estado.ACTIVA,
        vence_en__lte=ahora,
    )

    # Liberar reservas antiguas sin orden asociada.
    reservas_vencidas.filter(
        orden__isnull=True,
    ).update(
        estado=ReservaStock.Estado.VENCIDA,
        updated=ahora,
    )

    # Seleccionar órdenes sin intentos de pago
    # y sin productos MongoDB.
    candidatos = list(
        reservas_vencidas.filter(
            orden__isnull=False,
        ).exclude(
            orden_id__in=ordenes_con_mongo,
        ).exclude(
            orden_id__in=ordenes_con_pago,
        ).values_list(
            'orden_id',
            flat=True,
        ).distinct()
    )

    liberadas = 0

    for orden_id in sorted(candidatos):

        # Bloquear la orden durante la operación.
        orden = Orden.objects.select_for_update().filter(
            pk=orden_id,
            estado=Orden.Estado.PENDIENTE,
        ).first()

        if orden is None:
            continue

        # Verificar nuevamente si existe un pago.
        if PagoTransaccion.objects.filter(
            orden=orden,
        ).exists():
            continue

        # Proteger las órdenes MongoDB y mixtas.
        if orden.detalles_mongo.exists():
            continue

        # No liberar reservas confirmadas.
        if ReservaStock.objects.filter(
            orden=orden,
            estado=ReservaStock.Estado.CONFIRMADA,
        ).exists():
            continue

        # No liberar si todavía hay reservas vigentes.
        if ReservaStock.objects.filter(
            orden=orden,
            estado=ReservaStock.Estado.ACTIVA,
            vence_en__gt=ahora,
        ).exists():
            continue

        # Comprobar que existan reservas vencidas.
        if not ReservaStock.objects.filter(
            orden=orden,
            estado=ReservaStock.Estado.ACTIVA,
            vence_en__lte=ahora,
        ).exists():
            continue

        # Liberar las reservas de forma segura.
        liberar_reservas_orden(
            orden,
            estado=ReservaStock.Estado.VENCIDA,
            pago_descartado=True,
        )

        # Cancelar la orden vencida.
        orden.estado = Orden.Estado.CANCELADO

        orden.save(
            update_fields=['estado', 'updated']
        )

        liberadas += 1

    return liberadas


# ==================================================
# CONSOLIDACION ATOMICA DEL INVENTARIO
# ==================================================

def confirmar_reserva_mongo(
    orden,
    *,
    pago_verificado=False,
):

    # Solo debe llamarse desde el backend después
    # de verificar una aprobación real del pago.
    if pago_verificado is not True:

        raise ConflictoReserva(
            "Primero se debe verificar la aprobación del pago."
        )

    if not orden.idempotency_key:

        raise ConflictoReserva(
            "La orden no tiene una clave de reserva."
        )

    reservation_id = (
        f'{orden.usuario_id}:{orden.idempotency_key}'
    )

    reservations = _reservas_collection()

    client = prod_collection.database.client

    def registrar_movimiento(line, session, permitir_existente=False):

        movement_id = (
            f'{orden.pk}:mongo:venta:{line["product_id"]}'
        )
        movement = inventory_movements_collection.find_one(
            {'_id': movement_id},
            session=session,
        )

        if movement is not None:

            if (
                movement.get('order_id') != orden.pk
                or movement.get('catalogo') != 'mongo'
                or movement.get('producto_id') != line['product_id']
                or movement.get('tipo') != 'venta'
                or movement.get('cantidad') != line['quantity']
            ):

                raise ConflictoReserva(
                    "El movimiento de inventario no coincide con la reserva."
                )

            if permitir_existente:
                return movement

            raise ConflictoReserva(
                "Ya existe un movimiento para una reserva activa."
            )

        movement = {
            '_id': movement_id,
            'order_id': orden.pk,
            'catalogo': 'mongo',
            'producto_id': line['product_id'],
            'tipo': 'venta',
            'cantidad': line['quantity'],
            'created_at': timezone.now(),
        }

        inventory_movements_collection.insert_one(
            movement,
            session=session,
        )

        return movement

    def confirmar_en_transaccion(session):

        reserva = reservations.find_one(
            {
                '_id': reservation_id
            },
            session=session,
        )

        if reserva is None:

            raise ConflictoReserva(
                "La reserva no existe."
            )

        # Verificar que pertenece a la orden.
        if (
            reserva['order_id'] != orden.pk
            or reserva['user_id'] != orden.usuario_id
        ):

            raise ConflictoReserva(
                "La reserva no pertenece a esta orden."
            )

        # Evitar descuentos duplicados.
        if reserva['status'] == 'confirmed':

            for line in reserva['lines']:
                registrar_movimiento(
                    line,
                    session,
                    permitir_existente=True,
                )

            return reserva

        # No confirmar reservas liberadas o vencidas.
        if reserva['status'] != 'active':

            raise ConflictoReserva(
                "La reserva ya no se encuentra activa."
            )

        # Descontar todas las líneas.
        for line in reserva['lines']:

            cantidad = line['quantity']

            resultado = prod_collection.update_one(
                {
                    '_id': ObjectId(line['product_id']),
                    'stock_fisico': {
                        '$gte': cantidad
                    },
                    'stock_reservado': {
                        '$gte': cantidad
                    },
                },
                {
                    '$inc': {
                        'stock_fisico': -cantidad,
                        'stock_reservado': -cantidad,
                    }
                },
                session=session,
            )

            if resultado.matched_count != 1:

                raise StockInsuficiente(
                    "No se pudo consolidar el inventario."
                )

            registrar_movimiento(line, session)

        ahora = timezone.now()

        resultado = reservations.update_one(
            {
                '_id': reservation_id,
                'status': 'active',
            },
            {
                '$set': {
                    'status': 'confirmed',
                    'confirmed_at': ahora,
                }
            },
            session=session,
        )

        if resultado.matched_count != 1:

            raise ConflictoReserva(
                "No se pudo confirmar la reserva."
            )

        reserva['status'] = 'confirmed'
        reserva['confirmed_at'] = ahora

        return reserva

    # Ejecutar todas las modificaciones dentro
    # de una misma transacción MongoDB.
    with client.start_session() as session:

        return session.with_transaction(
            confirmar_en_transaccion
        )


@transaction.atomic
def confirmar_reservas_sql(orden):
    """Consolida reservas SQL una sola vez tras aprobarse el pago."""
    detalles = list(
        orden.detalles.order_by('producto_id')
    )
    productos = {
        str(product.pk): product
        for product in Producto.objects.select_for_update()
        .filter(pk__in=[detalle.producto_id for detalle in detalles])
        .order_by('pk')
    }
    lineas_sql = {
        str(detalle.producto_id): detalle
        for detalle in detalles
        if productos[str(detalle.producto_id)].stock_fisico is not None
    }
    reservas = list(
        ReservaStock.objects.select_for_update()
        .filter(orden=orden, tipo='sql')
        .order_by('producto_id')
    )
    reservas_por_producto = {
        reserva.producto_id: reserva
        for reserva in reservas
    }

    if set(reservas_por_producto) != set(lineas_sql):
        raise ConflictoReserva(
            'Las reservas SQL no coinciden con las líneas de la orden.'
        )

    if any(
        reserva.cantidad != lineas_sql[producto_id].cantidad
        or reserva.estado not in (
            ReservaStock.Estado.ACTIVA,
            ReservaStock.Estado.CONFIRMADA,
        )
        for producto_id, reserva in reservas_por_producto.items()
    ):
        raise ConflictoReserva(
            'La cantidad o el estado de una reserva SQL no coincide con la orden.'
        )

    for detalle in detalles:
        product = productos[str(detalle.producto_id)]
        if product.stock_fisico is None:
            continue

        reserva = reservas_por_producto[str(product.pk)]
        if reserva.estado == ReservaStock.Estado.CONFIRMADA:
            _registrar_movimiento_orden(
                orden,
                MovimientoInventario.Catalogo.SQL,
                detalle.producto_id,
                detalle.cantidad,
            )
            continue

        otras_reservas = ReservaStock.objects.filter(
            tipo='sql',
            producto_id=str(product.pk),
            estado=ReservaStock.Estado.ACTIVA,
        ).exclude(pk=reserva.pk).aggregate(total=Sum('cantidad'))['total'] or 0
        if product.stock_fisico - detalle.cantidad < otras_reservas:
            raise StockInsuficiente('No se pudo consolidar el inventario SQL.')

        product.stock_fisico -= detalle.cantidad
        product.save(update_fields=['stock_fisico'])

        reserva.estado = ReservaStock.Estado.CONFIRMADA
        reserva.save(update_fields=['estado', 'updated'])

        if not _registrar_movimiento_orden(
            orden,
            MovimientoInventario.Catalogo.SQL,
            detalle.producto_id,
            detalle.cantidad,
        ):
            raise ConflictoReserva(
                'Ya existe un movimiento para una reserva SQL activa.'
            )


@transaction.atomic
def confirmar_inventario_orden(orden):
    """Consolida cada catálogo idempotentemente tras verificar aprobación."""
    confirmar_reservas_sql(orden)

    if orden.detalles_mongo.exists():
        reserva = confirmar_reserva_mongo(
            orden,
            pago_verificado=True,
        )

        for line in reserva['lines']:
            _registrar_movimiento_orden(
                orden,
                MovimientoInventario.Catalogo.MONGO,
                line['product_id'],
                line['quantity'],
            )
