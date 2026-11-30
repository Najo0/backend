"""Pruebas de órdenes: importes, permisos, estado y CSRF."""
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from carrito.models import ReservaStock
from productos.models import Categoria, Producto
from .models import DetalleOrden, Orden, PagoTransaccion


User = get_user_model()


class OrdenesAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.cliente = User.objects.create_user('cliente', password='ClaveSegura!2026')
        self.otro = User.objects.create_user('otro', password='ClaveSegura!2026')
        self.admin = User.objects.create_user('admin', password='ClaveSegura!2026', is_staff=True)
        self.categoria = Categoria.objects.create(nombre='Impresiones', state='Activo')
        self.producto = Producto.objects.create(
            categoria=self.categoria, nombre='Figura 3D', precio=12000, state='Activo'
        )
        self.segundo = Producto.objects.create(
            categoria=self.categoria, nombre='Llavero', precio=3500, state='Activo'
        )
        self.lista = reverse('api-ordenes-lista')

    def crear(self, *items):
        return self.client.post(
            self.lista,
            {'items': list(items)},
            format='json',
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )

    def entrar(self, usuario=None):
        self.client.force_login(usuario or self.cliente)

    def test_requires_login_to_create_list_or_retrieve(self):
        self.assertEqual(self.client.get(self.lista).status_code, 403)
        self.assertEqual(self.crear({'producto_id': self.producto.id, 'cantidad': 1}).status_code, 403)

    def test_creates_order_and_calculates_total_on_server(self):
        self.entrar()
        response = self.client.post(self.lista, {
            'usuario_id': self.otro.id, 'total': 1, 'estado': 'entregado',
            'items': [
                {'producto_id': self.producto.id, 'cantidad': 2, 'precio_unitario': 1},
                {'producto_id': self.segundo.id, 'cantidad': 3},
            ],
        }, format='json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['usuario_id'], self.cliente.pk)
        self.assertEqual(response.data['estado'], 'pendiente')
        self.assertEqual(response.data['total'], 34500)
        self.assertEqual(Orden.objects.count(), 1)
        self.assertEqual(DetalleOrden.objects.count(), 2)
        self.assertEqual(response.data['detalles'][0]['subtotal'], 24000)
        self.assertEqual(response.data['detalles'][1]['subtotal'], 10500)

    def test_order_creation_reserves_sql_stock_without_decrementing_physical(self):
        self.entrar()
        self.producto.stock_fisico = 4
        self.producto.save(update_fields=['stock_fisico'])
        reserved = self.client.post(
            reverse('api-carrito'),
            {'tipo': 'sql', 'producto_id': self.producto.pk, 'cantidad': 2},
            format='json',
        )
        self.assertEqual(reserved.status_code, 200)

        response = self.crear({'producto_id': self.producto.pk, 'cantidad': 2})

        self.assertEqual(response.status_code, 201)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 4)
        reservation = ReservaStock.objects.get()
        self.assertEqual(reservation.estado, ReservaStock.Estado.ACTIVA)
        self.assertEqual(reservation.orden_id, response.data['id'])

    def test_price_and_name_are_snapshots(self):
        self.entrar()
        response = self.crear({'producto_id': self.producto.id, 'cantidad': 1})
        self.producto.precio = 90000
        self.producto.nombre = 'Nuevo nombre'
        self.producto.save()
        detalle = self.client.get(reverse('api-ordenes-detalle', args=[response.data['id']])).data['detalles'][0]
        self.assertEqual(detalle['nombre_producto'], 'Figura 3D')
        self.assertEqual(detalle['precio_unitario'], 12000)
        self.assertEqual(detalle['subtotal'], 12000)

    def test_rejects_empty_repeated_or_invalid_quantities(self):
        self.entrar()
        for items in [
            [],
            [{'producto_id': self.producto.id, 'cantidad': 0}],
            [{'producto_id': self.producto.id, 'cantidad': -1}],
            [{'producto_id': self.producto.id, 'cantidad': 101}],
            [{'producto_id': self.producto.id, 'cantidad': 1}] * 2,
            [{'producto_id': self.producto.id, 'cantidad': 1.5}],
        ]:
            with self.subTest(items=items):
                self.assertEqual(self.crear(*items).status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_rejects_missing_inactive_or_incomplete_products_atomically(self):
        self.entrar()
        casos = [
            {'producto_id': 9999999, 'cantidad': 1},
            {'producto_id': self.producto.id, 'cantidad': 1},
        ]
        self.assertEqual(self.crear(*casos).status_code, 400)
        self.producto.state = 'Inactivo'
        self.producto.save()
        self.assertEqual(self.crear({'producto_id': self.producto.id, 'cantidad': 1}).status_code, 400)
        self.producto.state = 'Activo'
        self.producto.precio = None
        self.producto.save()
        self.assertEqual(self.crear({'producto_id': self.producto.id, 'cantidad': 1}).status_code, 400)
        self.producto.precio = -10
        self.producto.save()
        self.assertEqual(self.crear({'producto_id': self.producto.id, 'cantidad': 1}).status_code, 400)
        self.producto.precio = 100
        self.producto.save()
        self.categoria.state = 'Inactivo'
        self.categoria.save()
        self.assertEqual(self.crear({'producto_id': self.producto.id, 'cantidad': 1}).status_code, 400)
        self.assertFalse(Orden.objects.exists())
        self.assertFalse(DetalleOrden.objects.exists())

    def test_user_sees_only_own_orders(self):
        self.entrar()
        propia = self.crear({'producto_id': self.producto.id, 'cantidad': 1}).data['id']
        self.entrar(self.otro)
        ajena = self.crear({'producto_id': self.segundo.id, 'cantidad': 1}).data['id']
        response = self.client.get(self.lista)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], ajena)
        self.assertEqual(self.client.get(reverse('api-ordenes-detalle', args=[propia])).status_code, 404)
        self.assertEqual(self.client.post(reverse('api-ordenes-cancelar', args=[propia])).status_code, 404)

    def test_list_can_filter_and_paginate(self):
        self.entrar()
        self.crear({'producto_id': self.producto.id, 'cantidad': 1})
        self.crear({'producto_id': self.segundo.id, 'cantidad': 1})
        response = self.client.get(self.lista, {'page_size': 1, 'estado': 'pendiente'})
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(len(response.data['results']), 1)
        self.assertEqual(self.client.get(self.lista, {'estado': 'inventado'}).status_code, 400)

    def test_owner_cancels_only_pending_orders(self):
        self.entrar()
        orden_id = self.crear({'producto_id': self.producto.id, 'cantidad': 1}).data['id']
        url = reverse('api-ordenes-cancelar', args=[orden_id])
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['estado'], 'cancelado')
        self.assertEqual(self.client.post(url).status_code, 400)
        self.assertEqual(Orden.objects.get(pk=orden_id).estado, 'cancelado')

    def test_only_staff_can_change_status_and_transition_is_controlled(self):
        self.entrar()
        orden_id = self.crear({'producto_id': self.producto.id, 'cantidad': 1}).data['id']
        url = reverse('api-ordenes-estado', args=[orden_id])
        self.assertEqual(self.client.patch(url, {'estado': 'procesando'}, format='json').status_code, 403)
        self.entrar(self.admin)
        self.assertEqual(self.client.patch(url, {'estado': 'entregado'}, format='json').status_code, 400)
        for nuevo in ['procesando', 'enviado', 'entregado']:
            response = self.client.patch(url, {'estado': nuevo}, format='json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['estado'], nuevo)
        self.assertEqual(self.client.patch(url, {'estado': 'pendiente'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(url, {'estado': 'inventado'}, format='json').status_code, 400)

    def test_customer_cannot_cancel_after_processing(self):
        self.entrar()
        orden_id = self.crear({'producto_id': self.producto.id, 'cantidad': 1}).data['id']
        url = reverse('api-ordenes-estado', args=[orden_id])
        self.entrar(self.admin)
        self.assertEqual(self.client.patch(url, {'estado': 'procesando'}, format='json').status_code, 200)
        self.entrar()
        self.assertEqual(self.client.post(reverse('api-ordenes-cancelar', args=[orden_id])).status_code, 400)

    def test_staff_can_list_and_view_all_orders(self):
        self.entrar()
        own = self.crear({'producto_id': self.producto.id, 'cantidad': 1}).data['id']
        self.entrar(self.otro)
        self.crear({'producto_id': self.segundo.id, 'cantidad': 1})
        self.entrar(self.admin)
        self.assertEqual(self.client.get(self.lista).data['count'], 2)
        self.assertEqual(self.client.get(reverse('api-ordenes-detalle', args=[own])).status_code, 200)

    @patch('ordenes.api_views.conciliar_pago_pendiente')
    def test_staff_can_request_order_payment_reconciliation(self, conciliar):
        orden = Orden.objects.create(usuario=self.cliente, total=12000)
        pago = PagoTransaccion.objects.create(
            orden=orden,
            idempotency_key='reconcile-key',
            buy_order='reconcile-order',
            session_id='reconcile-session',
            monto=orden.total,
            moneda=orden.moneda,
            estado=PagoTransaccion.Estado.INDETERMINADO,
        )
        conciliar.return_value = 'aprobado'
        self.entrar(self.admin)

        response = self.client.post(
            reverse('api-ordenes-conciliar', args=[orden.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['resultado'], 'aprobado')
        self.assertEqual(response.data['pago_id'], pago.pk)
        conciliar.assert_called_once_with(pago.pk)

    @patch('ordenes.api_views.conciliar_pago_pendiente')
    def test_order_reconciliation_is_admin_only(self, conciliar):
        orden = Orden.objects.create(usuario=self.cliente, total=12000)
        self.entrar(self.cliente)

        response = self.client.post(
            reverse('api-ordenes-conciliar', args=[orden.pk])
        )

        self.assertEqual(response.status_code, 403)
        conciliar.assert_not_called()

    @patch('ordenes.api_views.conciliar_pago_pendiente')
    def test_order_reconciliation_rejects_missing_or_ambiguous_payments(
        self, conciliar
    ):
        orden = Orden.objects.create(usuario=self.cliente, total=12000)
        self.entrar(self.admin)
        url = reverse('api-ordenes-conciliar', args=[orden.pk])

        self.assertEqual(self.client.post(url).status_code, 409)

        PagoTransaccion.objects.create(
            orden=orden,
            idempotency_key='reconcile-key-1',
            buy_order='reconcile-order-1',
            session_id='reconcile-session-1',
            monto=orden.total,
            moneda=orden.moneda,
            estado=PagoTransaccion.Estado.INDETERMINADO,
        )
        PagoTransaccion.objects.create(
            orden=orden,
            idempotency_key='reconcile-key-2',
            buy_order='reconcile-order-2',
            session_id='reconcile-session-2',
            monto=orden.total,
            moneda=orden.moneda,
            estado=PagoTransaccion.Estado.ERROR,
        )

        self.assertEqual(self.client.post(url).status_code, 409)
        conciliar.assert_not_called()

    def test_csrf_blocks_authenticated_order_writes_without_token(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.cliente)
        body = {'items': [{'producto_id': self.producto.id, 'cantidad': 1}]}
        self.assertEqual(client.post(self.lista, body, format='json').status_code, 403)
        client.get(reverse('api-users-csrf'))
        token = client.cookies['csrftoken'].value
        response = client.post(
            self.lista,
            body,
            format='json',
            HTTP_X_CSRFTOKEN=token,
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(client.post(reverse('api-ordenes-cancelar', args=[response.data['id']])).status_code, 403)
        self.assertEqual(client.post(reverse('api-ordenes-cancelar', args=[response.data['id']]), HTTP_X_CSRFTOKEN=token).status_code, 200)

    def test_no_direct_edit_delete_or_anonymous_access(self):
        self.entrar()
        orden_id = self.crear({'producto_id': self.producto.id, 'cantidad': 1}).data['id']
        detail = reverse('api-ordenes-detalle', args=[orden_id])
        self.assertEqual(self.client.patch(detail, {'total': 0}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(detail).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.assertEqual(self.client.post(reverse('api-ordenes-cancelar', args=[orden_id])).status_code, 403)
