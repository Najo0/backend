
from datetime import timedelta

from bson import ObjectId
from django.contrib.auth import get_user_model
from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone

from ordenes.models import Orden, DetalleOrdenMongo

from .models import ReservaStock

from .inventory import (
    expirar_reservas_vencidas,
    reservas_sql_activas,
)


User = get_user_model()


class VencimientoMixtoTests(TestCase):

    def setUp(self):

        self.cliente = User.objects.create_user(
            username="cliente_mixto",
            password="ClaveSegura2026!",
        )

        self.orden = Orden.objects.create(
            usuario=self.cliente,
            estado=Orden.Estado.PENDIENTE,
            total=10000,
            moneda="CLP",
            idempotency_key="orden-mixta-prueba",
        )

        self.detalle_mongo = DetalleOrdenMongo.objects.create(
            orden=self.orden,
            producto_mongo_id=str(ObjectId()),
            nombre_producto="Producto MongoDB",
            precio_unitario=2000,
            cantidad=2,
            subtotal=4000,
        )

        self.reserva_sql = ReservaStock.objects.create(
            propietario=f"order:{self.orden.pk}",
            tipo="sql",
            producto_id="100",
            orden=self.orden,
            cantidad=3,
            vence_en=timezone.now() - timedelta(minutes=1),
            estado=ReservaStock.Estado.ACTIVA,
        )

    # ==============================================
    # NO LIBERAR PARCIALMENTE UNA ORDEN MIXTA
    # ==============================================

    def test_reserva_mixta_no_vence_automaticamente(self):

        expirar_reservas_vencidas(
            include_mongo=True
        )

        self.reserva_sql.refresh_from_db()

        self.assertEqual(
            self.reserva_sql.estado,
            ReservaStock.Estado.ACTIVA,
        )

        print("\nLiberación parcial: BLOQUEADA")

    # ==============================================
    # NO CANCELAR AUTOMATICAMENTE LA ORDEN MIXTA
    # ==============================================

    def test_orden_mixta_permanece_pendiente(self):

        expirar_reservas_vencidas(
            include_mongo=True
        )

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        print("\nOrden mixta: PENDIENTE")

    # ==============================================
    # CONSERVAR EL STOCK RESERVADO
    # ==============================================

    def test_stock_sql_mixto_sigue_reservado(self):

        reservas = reservas_sql_activas("100")

        self.assertTrue(
            reservas.filter(
                pk=self.reserva_sql.pk
            ).exists()
        )

        total_reservado = reservas.aggregate(
            total=Sum('cantidad')
        )['total'] or 0

        self.assertEqual(
            total_reservado,
            3,
        )

        print("\nStock SQL de orden mixta: PROTEGIDO")

    # ==============================================
    # NO CONTABILIZAR DOS VECES UNA RESERVA
    # ==============================================

    def test_varios_productos_mongo_no_duplican_reserva(self):

        DetalleOrdenMongo.objects.create(
            orden=self.orden,
            producto_mongo_id=str(ObjectId()),
            nombre_producto="Segundo producto MongoDB",
            precio_unitario=1000,
            cantidad=1,
            subtotal=1000,
        )

        reservas = reservas_sql_activas("100")

        self.assertEqual(
            reservas.count(),
            1,
        )

        total_reservado = reservas.aggregate(
            total=Sum('cantidad')
        )['total'] or 0

        self.assertEqual(
            total_reservado,
            3,
        )

        print("\nDuplicación de reserva: BLOQUEADA")

    # ==============================================
    # CONSERVAR EL VENCIMIENTO SQL TRADICIONAL
    # ==============================================

    def test_orden_exclusivamente_sql_puede_vencer(self):

        orden_sql = Orden.objects.create(
            usuario=self.cliente,
            estado=Orden.Estado.PENDIENTE,
            total=3000,
            moneda="CLP",
        )

        reserva = ReservaStock.objects.create(
            propietario=f"order:{orden_sql.pk}",
            tipo="sql",
            producto_id="200",
            orden=orden_sql,
            cantidad=1,
            vence_en=timezone.now() - timedelta(minutes=1),
            estado=ReservaStock.Estado.ACTIVA,
        )

        expirar_reservas_vencidas(
            include_mongo=True
        )

        reserva.refresh_from_db()
        orden_sql.refresh_from_db()

        self.assertEqual(
            reserva.estado,
            ReservaStock.Estado.VENCIDA,
        )

        self.assertEqual(
            orden_sql.estado,
            Orden.Estado.CANCELADO,
        )

        print("\nVencimiento exclusivamente SQL: CORRECTO")
