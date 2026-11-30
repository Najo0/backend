"""Pruebas del inicio de pago con una pasarela Webpay simulada."""

from datetime import timedelta
from unittest.mock import patch

from bson import ObjectId
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pymongo.errors import PyMongoError
from rest_framework.test import APIClient

from carrito.inventory import (
    ConflictoReserva,
    confirmar_inventario_orden,
    expirar_reservas_vencidas,
)
from carrito.models import MovimientoInventario, ReservaStock
from productos.models import Categoria, Producto

from .models import (
    CorreoCompra,
    DetalleOrden,
    DetalleOrdenMongo,
    Orden,
    PagoTransaccion,
)
from .webpay import WebpayGatewayError


User = get_user_model()
WEBPAY_RESPONSE = {
    'token': 'a' * 64,
    'url': 'https://webpay3gint.transbank.cl/webpayserver/initTransaction',
}
WEBPAY_APPROVED = {
    'amount': 10000,
    'buy_order': 'unused',
    'session_id': 'unused',
    'status': 'AUTHORIZED',
    'response_code': 0,
}


@override_settings(
    TRANSBANK_WEBPAY_ENVIRONMENT='integration',
    TRANSBANK_WEBPAY_COMMERCE_CODE='597055555532',
    TRANSBANK_WEBPAY_API_KEY='integration-key-from-env',
    TRANSBANK_WEBPAY_RETURN_URL='https://shop.example.test/pago/retorno/',
    TRANSBANK_WEBPAY_TIMEOUT_SECONDS=20,
)
class IniciarPagoAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.usuario = User.objects.create_user(
            username='cliente_pago',
            password='ClaveSegura!2026',
        )
        self.otro_usuario = User.objects.create_user(
            username='otro_pago',
            password='ClaveSegura!2026',
        )
        categoria = Categoria.objects.create(nombre='Accesorios', state='Activo')
        self.producto = Producto.objects.create(
            categoria=categoria,
            nombre='Boquilla',
            precio=5000,
            stock_fisico=5,
            state='Activo',
        )
        self.orden = Orden.objects.create(
            usuario=self.usuario,
            estado=Orden.Estado.PENDIENTE,
            total=10000,
            moneda='CLP',
            idempotency_key='order-create-key',
        )
        DetalleOrden.objects.create(
            orden=self.orden,
            producto=self.producto,
            nombre_producto=self.producto.nombre,
            precio_unitario=self.producto.precio,
            cantidad=2,
            subtotal=10000,
        )
        self.reserva = ReservaStock.objects.create(
            propietario=f'order:{self.orden.pk}',
            tipo='sql',
            producto_id=str(self.producto.pk),
            orden=self.orden,
            cantidad=2,
            vence_en=timezone.now() + timedelta(minutes=15),
        )
        self.url = reverse('api-orden-pago-iniciar', args=[self.orden.pk])
        self.client.force_login(self.usuario)

    def iniciar(self, key='payment-attempt-1', data=None):
        headers = {'HTTP_IDEMPOTENCY_KEY': key} if key else {}
        return self.client.post(
            self.url,
            data or {},
            format='json',
            **headers,
        )

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_creates_sandbox_intent_with_server_amount_and_clp_currency(self, crear):
        crear.return_value = WEBPAY_RESPONSE

        response = self.iniciar(data={'monto': 1, 'moneda': 'USD'})

        self.assertEqual(response.status_code, 201)
        pago = PagoTransaccion.objects.get(orden=self.orden)
        self.assertEqual(pago.estado, PagoTransaccion.Estado.INICIADO)
        self.assertEqual(pago.monto, self.orden.total)
        self.assertEqual(pago.moneda, self.orden.moneda)
        self.assertEqual(pago.token_ws, WEBPAY_RESPONSE['token'])
        self.assertEqual(response.data['url'], WEBPAY_RESPONSE['url'])
        self.assertEqual(response.data['token'], WEBPAY_RESPONSE['token'])
        crear.assert_called_once_with(
            buy_order=pago.buy_order,
            session_id=pago.session_id,
            amount=self.orden.total,
        )

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_repeated_key_returns_existing_intent_without_duplicate_call(self, crear):
        crear.return_value = WEBPAY_RESPONSE

        first = self.iniciar()
        repeated = self.iniciar()

        self.assertEqual(first.status_code, 201)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.data['id'], first.data['id'])
        self.assertEqual(PagoTransaccion.objects.count(), 1)
        crear.assert_called_once()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_second_key_cannot_create_another_active_attempt(self, crear):
        crear.return_value = WEBPAY_RESPONSE

        self.assertEqual(self.iniciar().status_code, 201)
        response = self.iniciar(key='different-key')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(PagoTransaccion.objects.count(), 1)
        crear.assert_called_once()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_missing_idempotency_key_is_rejected(self, crear):
        response = self.iniciar(key=None)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(PagoTransaccion.objects.exists())
        crear.assert_not_called()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_requires_session_and_csrf(self, crear):
        anonymous_client = APIClient(enforce_csrf_checks=True)
        anonymous = anonymous_client.post(
            self.url,
            {},
            format='json',
            HTTP_IDEMPOTENCY_KEY='anonymous-key',
        )
        self.assertEqual(anonymous.status_code, 403)

        csrf_client = APIClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.usuario)
        response = csrf_client.post(
            self.url,
            {},
            format='json',
            HTTP_IDEMPOTENCY_KEY='missing-csrf-key',
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(PagoTransaccion.objects.exists())
        crear.assert_not_called()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_invalid_or_expired_reservation_is_rejected(self, crear):
        self.reserva.vence_en = timezone.now() - timedelta(seconds=1)
        self.reserva.save(update_fields=['vence_en'])

        response = self.iniciar()

        self.assertEqual(response.status_code, 409)
        self.assertFalse(PagoTransaccion.objects.exists())
        crear.assert_not_called()

    @patch('carrito.inventory._reservas_collection')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_validates_active_mongo_reservation(self, crear, reservations):
        crear.return_value = WEBPAY_RESPONSE
        mongo_id = str(ObjectId())
        DetalleOrdenMongo.objects.create(
            orden=self.orden,
            producto_mongo_id=mongo_id,
            nombre_producto='Filamento',
            precio_unitario=3000,
            cantidad=1,
            subtotal=3000,
        )
        self.orden.total = 13000
        self.orden.save(update_fields=['total'])
        reservations.return_value.find_one.return_value = {
            '_id': f'{self.usuario.pk}:{self.orden.idempotency_key}',
            'status': 'active',
            'order_id': self.orden.pk,
            'user_id': self.usuario.pk,
            'lines': [{'product_id': mongo_id, 'quantity': 1}],
            'expires_at': timezone.now() + timedelta(minutes=10),
        }

        response = self.iniciar()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(reservations.return_value.find_one.call_count, 2)
        crear.assert_called_once()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_payment_attempt_is_private_to_order_owner(self, crear):
        self.client.force_login(self.otro_usuario)

        response = self.client.post(
            self.url,
            {},
            format='json',
            HTTP_IDEMPOTENCY_KEY='other-user-key',
        )

        self.assertEqual(response.status_code, 404)
        crear.assert_not_called()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_non_clp_order_is_rejected(self, crear):
        self.orden.moneda = 'USD'
        self.orden.save(update_fields=['moneda'])

        response = self.iniciar()

        self.assertEqual(response.status_code, 400)
        crear.assert_not_called()

    @override_settings(TRANSBANK_WEBPAY_API_KEY='')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_missing_sandbox_credentials_are_reported_without_creating_attempt(
        self, crear
    ):
        response = self.iniciar()

        self.assertEqual(response.status_code, 503)
        self.assertFalse(PagoTransaccion.objects.exists())
        crear.assert_not_called()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_gateway_error_is_recorded_and_same_key_is_not_replayed(self, crear):
        crear.side_effect = WebpayGatewayError

        first = self.iniciar()
        repeated = self.iniciar()

        self.assertEqual(first.status_code, 503)
        self.assertEqual(repeated.status_code, 202)
        self.assertEqual(
            PagoTransaccion.objects.get().estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )
        crear.assert_called_once()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_stale_creation_attempt_requires_reconciliation(self, crear):

        stale = PagoTransaccion.objects.create(
            orden=self.orden,
            idempotency_key='stale-key',
            buy_order='stale-buy-order',
            session_id='stale-session',
            monto=self.orden.total,
            moneda=self.orden.moneda,
            estado=PagoTransaccion.Estado.CREANDO,
        )

        PagoTransaccion.objects.filter(pk=stale.pk).update(
            created=timezone.now() - timedelta(minutes=2),
        )

        response = self.iniciar(key='retry-after-timeout')

        self.assertEqual(response.status_code, 409)

        stale.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()

        self.assertEqual(
            stale.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )

        self.assertEqual(
            PagoTransaccion.objects.count(),
            1,
        )

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(
            self.reserva.estado,
            ReservaStock.Estado.ACTIVA,
        )

        crear.assert_not_called()

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_expiration_does_not_release_reservation_after_payment_is_initiated(
        self, crear
    ):
        crear.return_value = WEBPAY_RESPONSE
        self.assertEqual(self.iniciar().status_code, 201)
        self.reserva.vence_en = timezone.now() - timedelta(seconds=1)
        self.reserva.save(update_fields=['vence_en'])

        expirar_reservas_vencidas()

        self.reserva.refresh_from_db()
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.ACTIVA)

    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_started_payment_prevents_order_cancellation(self, crear):
        crear.return_value = WEBPAY_RESPONSE
        self.assertEqual(self.iniciar().status_code, 201)

        response = self.client.post(
            reverse('api-ordenes-cancelar', args=[self.orden.pk])
        )

        self.assertEqual(response.status_code, 409)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.PENDIENTE)

    def crear_intento_iniciado(self, crear):
        crear.return_value = WEBPAY_RESPONSE
        response = self.iniciar()
        self.assertEqual(response.status_code, 201)
        pago = PagoTransaccion.objects.get(orden=self.orden)
        return pago

    def respuesta_webpay(self, pago, *, status='AUTHORIZED', response_code=0):
        return {
            'amount': pago.monto,
            'buy_order': pago.buy_order,
            'session_id': pago.session_id,
            'status': status,
            'response_code': response_code,
        }

    @patch('ordenes.pagos_api.confirmar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_return_commits_payment_and_consolidates_sql_stock(
        self, crear, confirmar
    ):
        pago = self.crear_intento_iniciado(crear)
        confirmar.return_value = self.respuesta_webpay(pago)
        callback = reverse('api-webpay-retorno')

        response = self.client.post(
            callback,
            {'token_ws': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=aprobado', response['Location'])
        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.assertEqual(pago.estado, PagoTransaccion.Estado.APROBADO)
        self.assertEqual(self.orden.estado, Orden.Estado.PROCESANDO)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.CONFIRMADA)
        self.assertEqual(
            CorreoCompra.objects.filter(orden=self.orden).count(),
            2,
        )
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 3)
        self.assertEqual(
            MovimientoInventario.objects.filter(
                orden=self.orden,
                catalogo=MovimientoInventario.Catalogo.SQL,
                producto_id=str(self.producto.pk),
                tipo=MovimientoInventario.Tipo.VENTA,
                cantidad=2,
            ).count(),
            1,
        )
        confirmar.assert_called_once_with(pago.token_ws)

    @patch('ordenes.pagos_api.reservas_orden_validas')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_inventory_recheck_failure_keeps_attempt_indeterminate(
        self, crear, reservas_validas
    ):
        crear.return_value = WEBPAY_RESPONSE
        reservas_validas.side_effect = [True, PyMongoError()]

        response = self.iniciar()

        self.assertEqual(response.status_code, 503)
        pago = PagoTransaccion.objects.get(orden=self.orden)
        self.assertEqual(pago.estado, PagoTransaccion.Estado.INDETERMINADO)
        self.assertEqual(pago.token_ws, WEBPAY_RESPONSE['token'])
        self.assertEqual(pago.url, WEBPAY_RESPONSE['url'])

        repeated = self.iniciar()

        self.assertEqual(repeated.status_code, 202)
        crear.assert_called_once()

    @patch('ordenes.pagos_api.confirmar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_duplicate_success_return_does_not_commit_or_decrement_twice(
        self, crear, confirmar
    ):
        pago = self.crear_intento_iniciado(crear)
        confirmar.return_value = self.respuesta_webpay(pago)
        callback = reverse('api-webpay-retorno')
        self.client.post(callback, {'token_ws': pago.token_ws}, format='multipart')

        response = self.client.post(
            callback,
            {'token_ws': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=aprobado', response['Location'])
        confirmar.assert_called_once()
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 3)
        self.assertEqual(
            MovimientoInventario.objects.filter(
                orden=self.orden,
                catalogo=MovimientoInventario.Catalogo.SQL,
                producto_id=str(self.producto.pk),
                tipo=MovimientoInventario.Tipo.VENTA,
            ).count(),
            1,
        )

    @patch('carrito.inventory.confirmar_reserva_mongo')
    def test_inventory_registers_mongo_order_movements_once(
        self, confirmar_mongo
    ):
        mongo_id = str(ObjectId())
        DetalleOrdenMongo.objects.create(
            orden=self.orden,
            producto_mongo_id=mongo_id,
            nombre_producto='Filamento',
            precio_unitario=3000,
            cantidad=1,
            subtotal=3000,
        )
        confirmar_mongo.return_value = {
            'status': 'confirmed',
            'lines': [{'product_id': mongo_id, 'quantity': 1}],
        }

        confirmar_inventario_orden(self.orden)
        confirmar_inventario_orden(self.orden)

        self.assertEqual(
            MovimientoInventario.objects.filter(
                orden=self.orden,
                catalogo=MovimientoInventario.Catalogo.MONGO,
                producto_id=mongo_id,
                tipo=MovimientoInventario.Tipo.VENTA,
                cantidad=1,
            ).count(),
            1,
        )
        self.assertEqual(
            MovimientoInventario.objects.filter(
                orden=self.orden,
                catalogo=MovimientoInventario.Catalogo.SQL,
                producto_id=str(self.producto.pk),
            ).count(),
            1,
        )
        self.producto.refresh_from_db()
        self.reserva.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 3)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.CONFIRMADA)
        confirmar_mongo.assert_called_with(
            self.orden,
            pago_verificado=True,
        )

    @patch(
        'carrito.inventory.confirmar_reserva_mongo',
        side_effect=ConflictoReserva,
    )
    def test_mongo_reservation_conflict_rolls_back_sql_consolidation(
        self, confirmar_mongo
    ):
        DetalleOrdenMongo.objects.create(
            orden=self.orden,
            producto_mongo_id=str(ObjectId()),
            nombre_producto='Filamento',
            precio_unitario=3000,
            cantidad=1,
            subtotal=3000,
        )

        with self.assertRaises(ConflictoReserva):
            confirmar_inventario_orden(self.orden)

        self.producto.refresh_from_db()
        self.reserva.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 5)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.ACTIVA)
        self.assertFalse(
            MovimientoInventario.objects.filter(orden=self.orden).exists()
        )
        confirmar_mongo.assert_called_once_with(
            self.orden,
            pago_verificado=True,
        )

    @patch('ordenes.pagos_api.confirmar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_inventory_failure_keeps_all_sql_lines_unmodified(
        self, crear, confirmar
    ):
        segundo_producto = Producto.objects.create(
            categoria=self.producto.categoria,
            nombre='Producto sin stock al confirmar',
            precio=0,
            stock_fisico=0,
            state='Activo',
        )
        DetalleOrden.objects.create(
            orden=self.orden,
            producto=segundo_producto,
            nombre_producto=segundo_producto.nombre,
            precio_unitario=0,
            cantidad=1,
            subtotal=0,
        )
        segunda_reserva = ReservaStock.objects.create(
            propietario=f'order:{self.orden.pk}',
            tipo='sql',
            producto_id=str(segundo_producto.pk),
            orden=self.orden,
            cantidad=1,
            vence_en=timezone.now() + timedelta(minutes=15),
        )
        pago = self.crear_intento_iniciado(crear)
        confirmar.return_value = self.respuesta_webpay(pago)

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {'token_ws': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=pendiente', response['Location'])
        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        segunda_reserva.refresh_from_db()
        self.producto.refresh_from_db()
        segundo_producto.refresh_from_db()
        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )
        self.assertEqual(self.orden.estado, Orden.Estado.PENDIENTE)
        self.assertEqual(self.producto.stock_fisico, 5)
        self.assertEqual(segundo_producto.stock_fisico, 0)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.ACTIVA)
        self.assertEqual(segunda_reserva.estado, ReservaStock.Estado.ACTIVA)
        self.assertFalse(
            MovimientoInventario.objects.filter(orden=self.orden).exists()
        )

    @patch('ordenes.pagos_api.confirmar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_declined_payment_releases_sql_reservation_and_cancels_order(
        self, crear, confirmar
    ):
        pago = self.crear_intento_iniciado(crear)
        confirmar.return_value = self.respuesta_webpay(
            pago,
            status='FAILED',
            response_code=5,
        )

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {'token_ws': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=rechazado', response['Location'])
        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.assertEqual(pago.estado, PagoTransaccion.Estado.RECHAZADO)
        self.assertEqual(self.orden.estado, Orden.Estado.CANCELADO)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.LIBERADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 5)

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_aborted_payment_initialized_keeps_reservation(
        self, crear, consultar
    ):

        pago = self.crear_intento_iniciado(crear)

        consultar.return_value = self.respuesta_webpay(
            pago,
            status='INITIALIZED',
            response_code=0,
        )

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {'TBK_TOKEN': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)

        self.assertIn(
            'pago=pendiente',
            response['Location'],
        )

        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.producto.refresh_from_db()

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(
            self.reserva.estado,
            ReservaStock.Estado.ACTIVA,
        )

        self.assertEqual(
            self.producto.stock_fisico,
            5,
        )

        consultar.assert_called_once_with(pago.token_ws)

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_timeout_return_requires_verified_payment_status(
        self, crear, consultar
    ):

        pago = self.crear_intento_iniciado(crear)

        consultar.return_value = self.respuesta_webpay(
            pago,
            status='INITIALIZED',
            response_code=0,
        )

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {
                'TBK_ORDEN_COMPRA': pago.buy_order,
                'TBK_ID_SESION': pago.session_id,
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)

        self.assertIn(
            'pago=pendiente',
            response['Location'],
        )

        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.producto.refresh_from_db()

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(
            self.reserva.estado,
            ReservaStock.Estado.ACTIVA,
        )

        self.assertEqual(
            self.producto.stock_fisico,
            5,
        )

        consultar.assert_called_once_with(pago.token_ws)

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.confirmar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_ambiguous_commit_can_be_reconciled_by_status(
        self, crear, confirmar, consultar
    ):
        pago = self.crear_intento_iniciado(crear)
        confirmar.side_effect = WebpayGatewayError
        consultar.return_value = self.respuesta_webpay(pago)
        callback = reverse('api-webpay-retorno')

        first = self.client.post(
            callback,
            {'token_ws': pago.token_ws},
            format='multipart',
        )
        self.assertEqual(first.status_code, 302)
        self.assertIn('pago=pendiente', first['Location'])
        pago.refresh_from_db()
        self.assertEqual(pago.estado, PagoTransaccion.Estado.INDETERMINADO)

        second = self.client.post(
            callback,
            {'token_ws': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(second.status_code, 302)
        self.assertIn('pago=aprobado', second['Location'])
        confirmar.assert_called_once_with(pago.token_ws)
        consultar.assert_called_once_with(pago.token_ws)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.PROCESANDO)

    @patch('ordenes.pagos_api.confirmar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_mismatched_amount_does_not_confirm_or_release_stock(
        self, crear, confirmar
    ):
        pago = self.crear_intento_iniciado(crear)
        confirmar.return_value = {
            **self.respuesta_webpay(pago),
            'amount': pago.monto + 1,
        }

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {'token_ws': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=pendiente', response['Location'])
        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.assertEqual(pago.estado, PagoTransaccion.Estado.INDETERMINADO)
        self.assertEqual(self.orden.estado, Orden.Estado.PENDIENTE)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.ACTIVA)

    # ==============================================
    # RF-30: CANCELACION CON RECHAZO VERIFICADO
    # ==============================================

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_rf30_cancelacion_con_rechazo_verificado(
        self, crear, consultar
    ):

        pago = self.crear_intento_iniciado(crear)

        consultar.return_value = self.respuesta_webpay(
            pago,
            status='FAILED',
            response_code=5,
        )

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {'TBK_TOKEN': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=rechazado', response['Location'])

        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.producto.refresh_from_db()

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.RECHAZADO,
        )

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.CANCELADO,
        )

        self.assertEqual(
            self.reserva.estado,
            ReservaStock.Estado.LIBERADA,
        )

        self.assertEqual(self.producto.stock_fisico, 5)

        consultar.assert_called_once_with(pago.token_ws)

        print('\nRF-30: RECHAZO VERIFICADO')
        print('Reserva liberada correctamente')
        print('Stock fisico: SIN MODIFICACIONES')


    # ==============================================
    # RF-30: VENCIMIENTO CON PAGO APROBADO
    # ==============================================

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_rf30_vencimiento_no_oculta_pago_aprobado(
        self, crear, consultar
    ):

        pago = self.crear_intento_iniciado(crear)

        self.reserva.vence_en = (
            timezone.now() - timedelta(minutes=1)
        )

        self.reserva.save(update_fields=['vence_en'])

        consultar.return_value = self.respuesta_webpay(
            pago,
            status='AUTHORIZED',
            response_code=0,
        )

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {
                'TBK_ORDEN_COMPRA': pago.buy_order,
                'TBK_ID_SESION': pago.session_id,
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=aprobado', response['Location'])

        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.producto.refresh_from_db()

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.APROBADO,
        )

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PROCESANDO,
        )

        self.assertEqual(
            self.reserva.estado,
            ReservaStock.Estado.CONFIRMADA,
        )

        self.assertEqual(self.producto.stock_fisico, 3)

        consultar.assert_called_once_with(pago.token_ws)

        print('\nRF-30: PAGO APROBADO PROTEGIDO')
        print('Reserva consolidada, no liberada')


    # ==============================================
    # RF-30: RECHAZOS REPETIDOS
    # ==============================================

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_rf30_rechazo_repetido_no_libera_dos_veces(
        self, crear, consultar
    ):

        pago = self.crear_intento_iniciado(crear)

        consultar.return_value = self.respuesta_webpay(
            pago,
            status='FAILED',
            response_code=5,
        )

        callback = reverse('api-webpay-retorno')

        primera = self.client.post(
            callback,
            {'TBK_TOKEN': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(primera.status_code, 302)
        self.assertIn('pago=rechazado', primera['Location'])

        self.reserva.refresh_from_db()

        fecha_liberacion = self.reserva.updated

        for intento in range(1, 6):

            repetida = self.client.post(
                callback,
                {'TBK_TOKEN': pago.token_ws},
                format='multipart',
            )

            self.assertEqual(repetida.status_code, 302)

            self.assertIn(
                'pago=rechazado',
                repetida['Location'],
            )

            self.reserva.refresh_from_db()
            self.producto.refresh_from_db()

            self.assertEqual(
                self.reserva.estado,
                ReservaStock.Estado.LIBERADA,
            )

            self.assertEqual(
                self.reserva.updated,
                fecha_liberacion,
            )

            self.assertEqual(
                self.producto.stock_fisico,
                5,
            )

            print(
                f'\nRechazo repetido {intento}: CORRECTO'
            )

        consultar.assert_called_once_with(pago.token_ws)

        print('\nRF-30: RECHAZOS REPETIDOS 5/5')
        print('Liberaciones adicionales: 0')


    # ==============================================
    # RF-30: ERROR DE COMUNICACION CON WEBPAY
    # ==============================================

    @patch('ordenes.pagos_api.consultar_transaccion_webpay')
    @patch('ordenes.pagos_api.crear_transaccion_webpay')
    def test_rf30_error_webpay_conserva_reserva(
        self, crear, consultar
    ):

        pago = self.crear_intento_iniciado(crear)

        consultar.side_effect = WebpayGatewayError

        response = self.client.post(
            reverse('api-webpay-retorno'),
            {'TBK_TOKEN': pago.token_ws},
            format='multipart',
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('pago=pendiente', response['Location'])

        pago.refresh_from_db()
        self.orden.refresh_from_db()
        self.reserva.refresh_from_db()
        self.producto.refresh_from_db()

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(
            self.reserva.estado,
            ReservaStock.Estado.ACTIVA,
        )

        self.assertEqual(self.producto.stock_fisico, 5)

        consultar.assert_called_once_with(pago.token_ws)

        print('\nRF-30: ERROR DE COMUNICACION')
        print('Reserva protegida hasta conciliacion')


@override_settings(DEBUG=True, TRANSBANK_WEBPAY_ENVIRONMENT='integration')
class CompletarPagoDemoAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.usuario = User.objects.create_user(
            username='cliente_pago_demo',
            email='cliente_pago_demo@example.com',
            password='ClaveSegura!2026',
        )
        self.otro_usuario = User.objects.create_user(
            username='otro_pago_demo',
            password='ClaveSegura!2026',
        )
        categoria = Categoria.objects.create(nombre='Demo', state='Activo')
        self.producto = Producto.objects.create(
            categoria=categoria,
            nombre='Producto de prueba',
            precio=5000,
            stock_fisico=5,
            state='Activo',
        )
        self.orden = Orden.objects.create(
            usuario=self.usuario,
            estado=Orden.Estado.PENDIENTE,
            total=10000,
            moneda='CLP',
        )
        DetalleOrden.objects.create(
            orden=self.orden,
            producto=self.producto,
            nombre_producto=self.producto.nombre,
            precio_unitario=5000,
            cantidad=2,
            subtotal=10000,
        )
        self.reserva = ReservaStock.objects.create(
            propietario=f'order:{self.orden.pk}',
            tipo='sql',
            producto_id=str(self.producto.pk),
            orden=self.orden,
            cantidad=2,
            vence_en=timezone.now() + timedelta(minutes=15),
        )
        self.url = reverse('api-orden-pago-demo', args=[self.orden.pk])
        self.client.force_login(self.usuario)

    def test_demo_payment_completes_order_and_confirms_inventory_once(self):
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['estado'], Orden.Estado.COMPLETADA)
        self.assertEqual(response.data['estado_pago'], 'pagado')
        self.producto.refresh_from_db()
        self.reserva.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 3)
        self.assertEqual(self.reserva.estado, ReservaStock.Estado.CONFIRMADA)
        self.assertEqual(
            MovimientoInventario.objects.filter(orden=self.orden).count(),
            1,
        )

        repeated_response = self.client.post(self.url)

        self.assertEqual(repeated_response.status_code, 200)
        self.assertEqual(repeated_response.data['estado_pago'], 'pagado')
        detail_response = self.client.get(
            reverse('api-ordenes-detalle', args=[self.orden.pk])
        )
        self.assertEqual(detail_response.data['estado_pago'], 'pagado')
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 3)
        self.assertEqual(
            MovimientoInventario.objects.filter(orden=self.orden).count(),
            1,
        )

    def test_only_order_owner_can_complete_demo_payment(self):
        self.client.force_login(self.otro_usuario)

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 404)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.PENDIENTE)

    def test_demo_payment_rejects_order_with_real_payment_attempt(self):
        PagoTransaccion.objects.create(
            orden=self.orden,
            idempotency_key='real-payment-attempt',
            buy_order='real-payment-order',
            session_id='real-payment-session',
            monto=self.orden.total,
            moneda=self.orden.moneda,
            estado=PagoTransaccion.Estado.ERROR,
        )

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 409)
        self.orden.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.PENDIENTE)

    def test_demo_payment_rejects_expired_inventory_reservation(self):
        self.reserva.vence_en = timezone.now() - timedelta(minutes=1)
        self.reserva.save(update_fields=['vence_en'])

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 409)
        self.producto.refresh_from_db()
        self.orden.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 5)
        self.assertEqual(self.orden.estado, Orden.Estado.PENDIENTE)

    @patch('ordenes.pagos_api.confirmar_inventario_orden')
    @patch('ordenes.pagos_api.reservas_orden_validas', return_value=True)
    def test_demo_payment_accepts_previously_confirmed_reservation(
        self,
        reservas_validas,
        confirmar_inventario,
    ):
        self.reserva.estado = ReservaStock.Estado.CONFIRMADA
        self.reserva.save(update_fields=['estado'])

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['estado'], Orden.Estado.COMPLETADA)
        reservas_validas.assert_called_once()
        self.assertEqual(
            reservas_validas.call_args.kwargs,
            {'resultado_verificado': 'aprobado'},
        )
        self.assertEqual(
            reservas_validas.call_args.args[0].pk,
            self.orden.pk,
        )
        confirmar_inventario.assert_called_once_with(self.orden)

    def test_demo_payment_endpoint_is_hidden_outside_debug(self):
        with self.settings(DEBUG=False):
            response = self.client.post(self.url)

        self.assertEqual(response.status_code, 404)

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        ORDER_ADMIN_EMAIL='admin@example.com',
    )
    @patch(
        'ordenes.order_emails.send_mail',
        side_effect=RuntimeError('Servicio de correo no disponible'),
    )
    def test_email_failure_does_not_undo_confirmed_order_or_inventory(
        self,
        send_mail_mock,
    ):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.orden.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.orden.estado, Orden.Estado.COMPLETADA)
        self.assertEqual(self.producto.stock_fisico, 3)
        correos = CorreoCompra.objects.filter(orden=self.orden)
        self.assertEqual(correos.count(), 2)
        self.assertEqual(
            set(correos.values_list('estado', flat=True)),
            {CorreoCompra.Estado.INCIERTO},
        )
        self.assertEqual(
            set(correos.values_list('error', flat=True)),
            {'Servicio de correo no disponible'},
        )
        self.assertEqual(send_mail_mock.call_count, 2)
