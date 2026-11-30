"""Pruebas del checkout MVP sobre el catálogo y las órdenes existentes."""
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from carrito.models import ReservaStock
from ordenes.models import DetalleOrden, Orden
from productos.models import Categoria, Producto


User = get_user_model()


class CheckoutAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.usuario = User.objects.create_user('comprador', password='ClaveSegura!2026')
        self.otro = User.objects.create_user('otro', password='ClaveSegura!2026')
        self.categoria = Categoria.objects.create(nombre='Accesorios', state='Activo')
        self.producto = Producto.objects.create(
            categoria=self.categoria, nombre='Teclado mecánico', precio=20000,
            stock_fisico=100, state='Activo'
        )
        self.segundo = Producto.objects.create(
            categoria=self.categoria, nombre='Mouse', precio=8000,
            stock_fisico=100, state='Activo'
        )
        self.preview = reverse('api-checkout-vista-previa')
        self.confirmar = reverse('api-checkout-confirmar')
        self.items = [{'producto_id': self.producto.id, 'cantidad': 2}]
        self.retiro = {'tipo_entrega': 'retiro', 'nombre_receptor': 'Cliente de prueba'}
        self.despacho = {
            'tipo_entrega': 'despacho', 'nombre_receptor': 'Cliente de prueba',
            'telefono_contacto': '+56912345678', 'direccion_entrega': 'Calle 100',
            'comuna_entrega': 'Maipú',
        }

    def post(self, url, items=None, entrega=None, idempotency_key=None, **extra):
        cuerpo = {'items': self.items if items is None else items}
        if entrega is not None:
            cuerpo['entrega'] = entrega
        cuerpo.update(extra)
        headers = (
            {'HTTP_IDEMPOTENCY_KEY': idempotency_key}
            if idempotency_key else {}
        )
        if not headers:
            headers = {'HTTP_IDEMPOTENCY_KEY': str(uuid4())}
        return self.client.post(url, cuerpo, format='json', **headers)

    def autenticar(self, user=None):
        self.client.force_login(user or self.usuario)

    def test_require_session_for_preview_and_confirmation(self):
        self.assertEqual(self.post(self.preview).status_code, 403)
        self.assertEqual(self.post(self.confirmar, entrega=self.retiro).status_code, 403)
        self.assertFalse(Orden.objects.exists())

    def test_only_active_customers_can_start_checkout(self):
        admin = User.objects.create_user(
            'administrador', password='ClaveSegura!2026', is_staff=True
        )
        bloqueado = User.objects.create_user(
            'bloqueado', password='ClaveSegura!2026', is_active=False
        )

        for usuario in (admin, bloqueado):
            with self.subTest(usuario=usuario.username):
                self.autenticar(usuario)
                self.assertEqual(self.post(self.preview).status_code, 403)
                self.assertEqual(
                    self.post(self.confirmar, entrega=self.retiro).status_code,
                    403,
                )

        self.assertFalse(Orden.objects.exists())
        self.assertFalse(ReservaStock.objects.exists())

    def test_preview_is_server_calculated_and_has_no_side_effects(self):
        self.autenticar()
        resp = self.post(self.preview, items=[
            {'producto_id': self.producto.id, 'cantidad': 2, 'precio_unitario': 1},
            {'producto_id': self.segundo.id, 'cantidad': 1},
        ], total=1)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['moneda'], 'CLP')
        self.assertEqual(resp.data['subtotal_productos'], 48000)
        self.assertEqual(resp.data['items'][0]['precio_unitario'], 20000)
        self.assertEqual(resp.data['items'][0]['subtotal'], 40000)
        self.assertEqual(resp.data['items'][1]['subtotal'], 8000)
        self.assertEqual(resp.data['items'][0]['moneda'], 'CLP')
        self.assertFalse(Orden.objects.exists())
        self.assertFalse(DetalleOrden.objects.exists())

    def test_confirm_pickup_creates_pending_order_owned_by_session(self):
        self.autenticar()
        resp = self.post(self.confirmar, entrega=self.retiro,
                         usuario_id=self.otro.id, estado='entregado', total=1)
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['usuario_id'], self.usuario.id)
        self.assertEqual(resp.data['total'], 40000)
        self.assertEqual(resp.data['moneda'], 'CLP')
        self.assertEqual(resp.data['estado'], 'pendiente')
        self.assertEqual(resp.data['tipo_entrega'], 'retiro')
        self.assertEqual(resp.data['nombre_receptor'], 'Cliente de prueba')
        self.assertEqual(resp.data['direccion_entrega'], '')
        self.assertEqual(Orden.objects.count(), 1)
        self.assertEqual(DetalleOrden.objects.count(), 1)

    def test_confirm_delivery_persists_delivery_data(self):
        self.autenticar()
        resp = self.post(self.confirmar, entrega=self.despacho)
        self.assertEqual(resp.status_code, 201)
        orden = Orden.objects.get(pk=resp.data['id'])
        self.assertEqual(orden.tipo_entrega, 'despacho')
        self.assertEqual(orden.telefono_contacto, '+56912345678')
        self.assertEqual(orden.direccion_entrega, 'Calle 100')
        self.assertEqual(orden.comuna_entrega, 'Maipú')
        detalle = self.client.get(reverse('api-ordenes-detalle', args=[orden.pk]))
        self.assertEqual(detalle.data['direccion_entrega'], 'Calle 100')

    def test_confirmation_reserves_stock_for_pending_order_without_decrementing_physical(self):
        self.autenticar()
        self.producto.stock_fisico = 5
        self.producto.save(update_fields=['stock_fisico'])
        response = self.client.post(
            reverse('api-carrito'),
            {'tipo': 'sql', 'producto_id': self.producto.pk, 'cantidad': 2},
            format='json',
        )
        self.assertEqual(response.status_code, 200)

        response = self.post(self.confirmar, entrega=self.retiro)

        self.assertEqual(response.status_code, 201)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock_fisico, 5)
        reserva = ReservaStock.objects.get()
        self.assertEqual(reserva.estado, ReservaStock.Estado.ACTIVA)
        self.assertEqual(reserva.orden_id, response.data['id'])
        self.assertGreater(reserva.vence_en, reserva.updated)
        self.assertEqual(self.client.get(reverse('api-carrito')).data['items'], [])

    def test_same_idempotency_key_returns_same_order_and_rejects_changed_payload(self):
        self.autenticar()
        key = 'checkout-retry-001'
        first = self.post(
            self.confirmar,
            entrega=self.retiro,
            idempotency_key=key,
        )
        repeated = self.post(
            self.confirmar,
            entrega=self.retiro,
            idempotency_key=key,
        )
        changed = self.post(
            self.confirmar,
            items=[{'producto_id': self.producto.pk, 'cantidad': 1}],
            entrega=self.retiro,
            idempotency_key=key,
        )

        self.assertEqual(first.status_code, 201)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.data['id'], first.data['id'])
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(Orden.objects.count(), 1)

    def test_multi_item_reservation_is_all_or_nothing_for_sql_stock(self):
        self.autenticar()
        self.producto.stock_fisico = 5
        self.producto.save(update_fields=['stock_fisico'])
        self.segundo.stock_fisico = 1
        self.segundo.save(update_fields=['stock_fisico'])
        response = self.post(
            self.confirmar,
            items=[
                {'producto_id': self.producto.pk, 'cantidad': 2},
                {'producto_id': self.segundo.pk, 'cantidad': 2},
            ],
            entrega=self.retiro,
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Orden.objects.exists())
        self.assertFalse(ReservaStock.objects.exists())

    def test_preview_subtracts_active_sql_reservations(self):
        self.autenticar()
        self.producto.stock_fisico = 3
        self.producto.save(update_fields=['stock_fisico'])
        ReservaStock.objects.create(
            propietario='order:existing',
            tipo='sql',
            producto_id=str(self.producto.pk),
            cantidad=2,
            vence_en=timezone.now() + timedelta(minutes=5),
        )

        response = self.post(self.preview)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Orden.objects.count(), 0)

    def test_confirmation_requires_idempotency_key(self):
        self.autenticar()
        response = self.client.post(
            self.confirmar,
            {'items': self.items, 'entrega': self.retiro},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_cancelling_pending_order_releases_its_sql_reservation(self):
        self.autenticar()
        self.producto.stock_fisico = 5
        self.producto.save(update_fields=['stock_fisico'])
        response = self.post(self.confirmar, entrega=self.retiro)
        self.assertEqual(response.status_code, 201)

        cancelled = self.client.post(
            reverse('api-ordenes-cancelar', args=[response.data['id']])
        )

        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(
            ReservaStock.objects.get().estado,
            ReservaStock.Estado.LIBERADA,
        )

    def test_delivery_requires_address_district_and_phone(self):
        self.autenticar()
        resp = self.post(self.confirmar, entrega={
            'tipo_entrega': 'despacho', 'nombre_receptor': 'Cliente de prueba'
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn('entrega', resp.data)
        self.assertFalse(Orden.objects.exists())

    def test_rejects_missing_or_invalid_delivery_type_and_receiver(self):
        self.autenticar()
        for entrega in [
            {},
            {'tipo_entrega': 'teletransporte', 'nombre_receptor': 'Alguien'},
            {'tipo_entrega': 'retiro', 'nombre_receptor': ' '},
            {'tipo_entrega': 'retiro', 'nombre_receptor': 'A'},
        ]:
            with self.subTest(entrega=entrega):
                self.assertEqual(self.post(self.confirmar, entrega=entrega).status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_pickup_does_not_store_unrelated_delivery_address(self):
        self.autenticar()
        entrega = {**self.retiro, 'direccion_entrega': 'No guardar', 'comuna_entrega': 'No guardar'}
        resp = self.post(self.confirmar, entrega=entrega)
        self.assertEqual(resp.status_code, 201)
        orden = Orden.objects.get(pk=resp.data['id'])
        self.assertEqual(orden.direccion_entrega, '')
        self.assertEqual(orden.comuna_entrega, '')

    def test_invalid_cart_is_rejected_in_both_operations(self):
        self.autenticar()
        cases = [
            [],
            [{'producto_id': self.producto.id, 'cantidad': 0}],
            [{'producto_id': self.producto.id, 'cantidad': 101}],
            [{'producto_id': self.producto.id, 'cantidad': 1}] * 2,
            [{'producto_id': 999999, 'cantidad': 1}],
        ]
        for items in cases:
            with self.subTest(items=items):
                self.assertEqual(self.post(self.preview, items=items).status_code, 400)
                self.assertEqual(self.post(self.confirmar, items=items, entrega=self.retiro).status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_decimal_quantities_and_insufficient_stock_are_rejected(self):
        self.autenticar()
        for cantidad in (1.5, 1.0, True):
            with self.subTest(cantidad=cantidad):
                items = [{'producto_id': self.producto.id, 'cantidad': cantidad}]
                self.assertEqual(self.post(self.preview, items=items).status_code, 400)

        self.producto.stock_fisico = 1
        self.producto.save(update_fields=['stock_fisico'])
        self.assertEqual(self.post(self.preview).status_code, 400)
        self.assertEqual(self.post(self.confirmar, entrega=self.retiro).status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_inactive_product_or_category_is_rejected(self):
        self.autenticar()
        self.producto.state = 'Inactivo'
        self.producto.save()
        self.assertEqual(self.post(self.preview).status_code, 400)
        self.assertEqual(self.post(self.confirmar, entrega=self.retiro).status_code, 400)
        self.producto.state = 'Activo'
        self.producto.save()
        self.categoria.state = 'Inactivo'
        self.categoria.save()
        self.assertEqual(self.post(self.preview).status_code, 400)
        self.assertEqual(self.post(self.confirmar, entrega=self.retiro).status_code, 400)
        self.assertFalse(Orden.objects.exists())

    def test_checkout_reports_each_invalid_line(self):
        self.autenticar()
        self.producto.state = 'Inactivo'
        self.producto.save(update_fields=['state'])
        self.segundo.stock_fisico = 0
        self.segundo.save(update_fields=['stock_fisico'])

        response = self.post(self.preview, items=[
            {'producto_id': self.producto.pk, 'cantidad': 1},
            {'producto_id': self.segundo.pk, 'cantidad': 1},
        ])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(response.data['items']), 2)
        self.assertIn('Línea 1', response.data['items'][0])
        self.assertIn('no están activos', response.data['items'][0])
        self.assertIn('Línea 2', response.data['items'][1])
        self.assertIn('Stock insuficiente', response.data['items'][1])

    def test_checkout_rejects_products_without_known_physical_stock(self):
        self.autenticar()
        self.producto.stock_fisico = None
        self.producto.save(update_fields=['stock_fisico'])

        response = self.post(self.preview)

        self.assertEqual(response.status_code, 400)
        self.assertIn('Línea 1', response.data['items'][0])
        self.assertIn('stock físico disponible', response.data['items'][0])

    def test_confirm_recalculates_when_price_changed_after_preview(self):
        self.autenticar()
        self.assertEqual(self.post(self.preview).data['subtotal_productos'], 40000)
        self.producto.precio = 25000
        self.producto.save()
        resp = self.post(self.confirmar, entrega=self.retiro)
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['total'], 50000)
        self.assertEqual(resp.data['detalles'][0]['precio_unitario'], 25000)

    def test_atomic_confirmation_leaves_no_partial_order(self):
        self.autenticar()
        items = [
            {'producto_id': self.producto.id, 'cantidad': 2},
            {'producto_id': 987654321, 'cantidad': 1},
        ]
        self.assertEqual(self.post(self.confirmar, items=items, entrega=self.retiro).status_code, 400)
        self.assertEqual(Orden.objects.count(), 0)
        self.assertEqual(DetalleOrden.objects.count(), 0)

    def test_legacy_order_endpoint_keeps_unspecified_delivery(self):
        self.autenticar()
        self.assertEqual(self.post(
            reverse('api-ordenes-lista'),
            items=[{'producto_id': self.producto.id, 'cantidad': 1.5}],
        ).status_code, 400)
        resp = self.post(reverse('api-ordenes-lista'))
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['tipo_entrega'], 'sin_especificar')
        self.assertEqual(resp.data['nombre_receptor'], '')

    def test_csrf_is_required_for_preview_and_confirm(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.usuario)
        data = {'items': self.items}
        self.assertEqual(client.post(self.preview, data, format='json').status_code, 403)
        self.assertEqual(client.post(self.confirmar, {**data, 'entrega': self.retiro}, format='json').status_code, 403)
        client.get(reverse('api-users-csrf'))
        token = client.cookies['csrftoken'].value
        self.assertEqual(client.post(self.preview, data, format='json', HTTP_X_CSRFTOKEN=token).status_code, 200)
        self.assertEqual(client.post(
            self.confirmar, {**data, 'entrega': self.retiro},
            format='json', HTTP_X_CSRFTOKEN=token,
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        ).status_code, 201)

    def test_checkout_only_supports_post_and_orders_are_independent(self):
        self.autenticar()
        self.assertEqual(self.client.get(self.preview).status_code, 405)
        self.assertEqual(self.client.get(self.confirmar).status_code, 405)
        self.assertEqual(self.client.delete(self.confirmar).status_code, 405)
        resp = self.post(self.confirmar, entrega=self.retiro)
        order = self.client.get(reverse('api-ordenes-detalle', args=[resp.data['id']]))
        self.assertEqual(order.status_code, 200)
        self.assertEqual(order.data['tipo_entrega'], 'retiro')

    def test_order_visibility_stays_private(self):
        self.autenticar()
        order = self.post(self.confirmar, entrega=self.despacho).data['id']
        self.autenticar(self.otro)
        self.assertEqual(self.client.get(reverse('api-ordenes-detalle', args=[order])).status_code, 404)
