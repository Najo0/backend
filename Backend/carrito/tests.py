
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from bson import ObjectId
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils import timezone
from rest_framework.test import APIClient

from productos.models import Categoria, Producto

from .inventory import (
    StockInsuficiente,
    _liberar_mongo,
    _reservar_mongo,
    expirar_reservas_vencidas,
    stock_disponible,
)

from .models import CarritoUsuario, ReservaStock


class CarritoAPITests(TestCase):

    def setUp(self):

        self.client = APIClient()

        self.categoria = Categoria.objects.create(
            nombre='Accesorios',
            state='Activo',
        )

        self.producto = Producto.objects.create(
            categoria=self.categoria,
            nombre='Boquilla',
            precio=5000,
            stock_fisico=5,
            state='Activo',
        )

        self.carrito_url = reverse('api-carrito')

        self.item_url = reverse(
            'api-carrito-item',
            args=['sql', self.producto.pk],
        )

    def agregar(self, cantidad=1):

        return self.client.post(
            self.carrito_url,
            {
                'tipo': 'sql',
                'producto_id': self.producto.pk,
                'cantidad': cantidad,
                'precio': 1,
                'total': 1,
            },
            format='json',
        )

    def test_anonymous_cart_does_not_reserve_before_order_creation(self):

        response = self.agregar(2)

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.data['items'][0]['precio'],
            5000,
        )

        self.assertEqual(
            response.data['items'][0]['subtotal'],
            10000,
        )

        self.assertEqual(response.data['total'], 10000)
        self.assertEqual(response.data['moneda'], 'CLP')

        self.producto.refresh_from_db()

        self.assertEqual(self.producto.stock_fisico, 5)

        self.assertFalse(
            ReservaStock.objects.exists()
        )

    def test_rejects_zero_negative_decimal_and_overstock_quantities(self):

        for cantidad in (0, -1, 1.5, True, 6):

            with self.subTest(cantidad=cantidad):

                response = self.agregar(cantidad)

                self.assertIn(
                    response.status_code,
                    (400, 409),
                )

        self.assertEqual(
            self.client.get(self.carrito_url).data['items'],
            [],
        )

    def test_quantity_update_recalculates_and_last_delete_returns_empty_cart(self):

        self.assertEqual(
            self.agregar(2).status_code,
            200,
        )

        updated = self.client.patch(
            self.item_url,
            {'cantidad': 3},
            format='json',
        )

        self.assertEqual(
            updated.data['items'][0]['subtotal'],
            15000,
        )

        self.assertEqual(
            updated.data['total'],
            15000,
        )

        removed = self.client.delete(self.item_url)

        self.assertEqual(removed.data['items'], [])
        self.assertEqual(removed.data['total'], 0)
        self.assertEqual(removed.data['cantidad_total'], 0)

    def test_cart_quantities_are_checked_without_reserving_stock(self):

        self.assertEqual(
            self.agregar(4).status_code,
            200,
        )

        other_client = APIClient()

        other = other_client.post(
            self.carrito_url,
            {
                'tipo': 'sql',
                'producto_id': self.producto.pk,
                'cantidad': 2,
            },
            format='json',
        )

        self.assertEqual(other.status_code, 200)

        self.assertEqual(
            self.client.delete(self.item_url).status_code,
            200,
        )

        other = other_client.post(
            self.carrito_url,
            {
                'tipo': 'sql',
                'producto_id': self.producto.pk,
                'cantidad': 4,
            },
            format='json',
        )

        self.assertEqual(other.status_code, 409)

        self.assertFalse(
            ReservaStock.objects.exists()
        )

    def test_emptying_cart_does_not_create_or_release_order_reservations(self):

        self.assertEqual(
            self.agregar(5).status_code,
            200,
        )

        response = self.client.delete(
            reverse('api-carrito-vaciar')
        )

        self.assertEqual(response.status_code, 200)

        self.assertFalse(
            ReservaStock.objects.exists()
        )

    def test_lowering_quantity_updates_cart_without_reserving_stock(self):

        self.assertEqual(
            self.agregar(3).status_code,
            200,
        )

        response = self.client.patch(
            self.item_url,
            {'cantidad': 1},
            format='json',
        )

        self.assertEqual(response.status_code, 200)

        self.assertFalse(
            ReservaStock.objects.exists()
        )

    def test_expired_reservation_is_released(self):

        ReservaStock.objects.create(
            propietario='order:1',
            tipo='sql',
            producto_id=str(self.producto.pk),
            cantidad=4,
            vence_en=timezone.now() - timedelta(minutes=1),
        )

        expirar_reservas_vencidas()

        self.assertEqual(
            ReservaStock.objects.get().estado,
            ReservaStock.Estado.VENCIDA,
        )

        other_client = APIClient()

        response = other_client.post(
            self.carrito_url,
            {
                'tipo': 'sql',
                'producto_id': self.producto.pk,
                'cantidad': 5,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)

    @patch('carrito.inventory.prod_collection.find_one')
    def test_mongo_available_stock_subtracts_existing_reservations(
        self,
        find_one,
    ):

        producto_id = ObjectId()

        find_one.return_value = {
            'stock_fisico': 3,
            'stock_reservado': 2,
        }

        self.assertEqual(
            stock_disponible('mongo', producto_id),
            1,
        )

    def test_unavailable_quantity_is_reported_without_hiding_line(self):

        self.assertEqual(
            self.agregar(4).status_code,
            200,
        )

        self.producto.stock_fisico = 2

        self.producto.save(
            update_fields=['stock_fisico']
        )

        response = self.client.get(self.carrito_url)

        self.assertEqual(
            response.data['items'][0]['estado_disponibilidad'],
            'cantidad_no_disponible',
        )

        self.assertEqual(
            response.data['no_disponibles'][0]['stock_disponible'],
            2,
        )

    def test_inactive_and_sold_out_products_are_identified(self):

        self.assertEqual(
            self.agregar(1).status_code,
            200,
        )

        self.producto.stock_fisico = 0

        self.producto.save(
            update_fields=['stock_fisico']
        )

        response = self.client.get(self.carrito_url)

        self.assertEqual(
            response.data['items'][0]['estado_disponibilidad'],
            'agotado',
        )

        self.producto.state = 'Inactivo'

        self.producto.save(
            update_fields=['state']
        )

        response = self.client.get(self.carrito_url)

        self.assertEqual(
            response.data['items'][0]['estado_disponibilidad'],
            'desactivado',
        )

    @patch('carrito.inventory.prod_collection.find_one_and_update')
    @patch('carrito.api_views.prod_collection.find_one')
    def test_cart_displays_product_currency_and_rejects_mixed_currency(
        self,
        find_one,
        find_one_and_update,
    ):

        find_one_and_update.return_value = {
            'stock_fisico': 3
        }

        product_id = ObjectId()

        find_one.return_value = {
            '_id': product_id,
            'nombre': 'Filamento',
            'precio': 12,
            'moneda': 'USD',
            'stock_fisico': 5,
            'estado': 'Activo',
            'imagenes': [],
        }

        response = self.client.post(
            self.carrito_url,
            {
                'tipo': 'mongo',
                'producto_id': str(product_id),
                'cantidad': 2,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)

        find_one_and_update.assert_not_called()

        self.assertFalse(
            ReservaStock.objects.exists()
        )

        self.assertEqual(
            response.data['items'][0]['subtotal'],
            24,
        )

        self.assertEqual(response.data['total'], 24)
        self.assertEqual(response.data['moneda'], 'USD')

        self.assertEqual(
            self.agregar(1).status_code,
            400,
        )

    def test_login_merges_anonymous_and_existing_user_lines(self):

        self.assertEqual(
            self.agregar(2).status_code,
            200,
        )

        user = get_user_model().objects.create_user(
            username='cliente',
            password='ClaveSegura!2026',
        )

        CarritoUsuario.objects.create(
            usuario=user,
            items={
                f'sql:{self.producto.pk}': {
                    'cantidad': 1
                }
            },
        )

        self.client.force_login(user)

        response = self.client.get(self.carrito_url)

        self.assertEqual(
            response.data['items'][0]['cantidad'],
            3,
        )

        self.assertEqual(
            response.data['total'],
            15000,
        )

        self.assertEqual(
            response.data['cambios_combinacion'][0]['tipo'],
            'combinado',
        )

        self.assertTrue(
            response.data['cambios_combinacion'][0]['mensaje']
        )

        self.assertEqual(
            self.client.get(self.carrito_url).data['cambios_combinacion'],
            [],
        )

        self.assertEqual(
            self.client.session.get('carrito'),
            {},
        )

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'
    )
    def test_registration_activation_then_login_keeps_the_anonymous_cart(self):

        self.assertEqual(
            self.agregar(1).status_code,
            200,
        )

        password = 'ClaveSegura!2026'

        registered = self.client.post(
            reverse('api-users-register'),
            {
                'username': 'nueva@example.com',
                'email': 'nueva@example.com',
                'first_name': 'Nueva',
                'last_name': 'Cliente',
            },
            format='json',
        )

        self.assertEqual(
            registered.status_code,
            201,
        )

        self.assertEqual(
            self.client.post(
                reverse('api-users-login'),
                {
                    'username': 'nueva@example.com',
                    'password': password,
                },
                format='json',
            ).status_code,
            401,
        )

        user = get_user_model().objects.get(
            username='nueva@example.com'
        )

        activated = self.client.post(
            reverse('api-users-activate'),
            {
                'uid': urlsafe_base64_encode(
                    force_bytes(user.pk)
                ),
                'token': default_token_generator.make_token(user),
                'password': password,
            },
            format='json',
        )

        self.assertEqual(
            activated.status_code,
            200,
        )

        logged = self.client.post(
            reverse('api-users-login'),
            {
                'username': 'nueva@example.com',
                'password': password,
            },
            format='json',
        )

        self.assertEqual(
            logged.status_code,
            200,
        )

        carrito = self.client.get(self.carrito_url)

        self.assertEqual(
            carrito.data['items'][0]['cantidad'],
            1,
        )

        self.assertEqual(
            carrito.data['cambios_combinacion'][0]['tipo'],
            'agregado',
        )


# ==================================================
# PRUEBAS UNITARIAS DE TRANSACCIONES MONGODB
# ==================================================

class MongoReservationTransactionTests(TestCase):

    class FakeSession:

        def __enter__(self):

            return self

        def __exit__(self, *args):

            return False

        def with_transaction(self, callback):

            self.transaction_callback = callback

            return callback(self)

    @patch('carrito.inventory.prod_collection')
    @patch('carrito.inventory._reservas_collection')
    def test_multi_product_reservation_uses_one_transaction_and_never_touches_physical_stock(
        self,
        reservations,
        products,
    ):

        session = self.FakeSession()

        products.database.client.start_session.return_value = session

        reservations.return_value.find_one.return_value = None

        products.update_one.side_effect = [
            SimpleNamespace(matched_count=1),
            SimpleNamespace(matched_count=0),
        ]

        order = SimpleNamespace(
            pk=17,
            usuario_id=8,
        )

        first_id = str(ObjectId())
        second_id = str(ObjectId())

        with self.assertRaises(StockInsuficiente):

            _reservar_mongo(
                order,
                'checkout-key',
                'payload-hash',
                [
                    {
                        'product_id': first_id,
                        'quantity': 1,
                    },
                    {
                        'product_id': second_id,
                        'quantity': 2,
                    },
                ],
                timezone.now() + timedelta(minutes=15),
            )

        self.assertTrue(
            hasattr(session, 'transaction_callback')
        )

        self.assertEqual(
            products.update_one.call_count,
            2,
        )

        for call in products.update_one.call_args_list:

            self.assertEqual(
                set(call.args[1]['$inc']),
                {'stock_reservado'},
            )

            self.assertIn(
                '$expr',
                call.args[0],
            )

            self.assertEqual(
                call.kwargs['session'],
                session,
            )

        reservations.return_value.insert_one.assert_not_called()

        self.assertTrue(
            products.database.client.start_session.called
        )

    @patch('carrito.inventory.prod_collection')
    @patch('carrito.inventory._reservas_collection')
    def test_repeating_same_order_reservation_is_idempotent(
        self,
        reservations,
        products,
    ):

        session = self.FakeSession()

        products.database.client.start_session.return_value = session

        order = SimpleNamespace(
            pk=17,
            usuario_id=8,
        )

        lines = [{
            'product_id': str(ObjectId()),
            'quantity': 2,
        }]

        reservation = {
            '_id': '8:checkout-key',
            'request_hash': 'payload-hash',
            'order_id': 17,
            'lines': lines,
            'status': 'active',
        }

        reservations.return_value.find_one.return_value = reservation

        result = _reservar_mongo(
            order,
            'checkout-key',
            'payload-hash',
            lines,
            timezone.now() + timedelta(minutes=15),
        )

        self.assertEqual(
            result,
            reservation,
        )

        products.update_one.assert_not_called()

        reservations.return_value.insert_one.assert_not_called()

    @patch('carrito.inventory.prod_collection')
    @patch('carrito.inventory._reservas_collection')
    def test_releasing_mongo_reservation_only_decrements_reserved_stock(
        self,
        reservations,
        products,
    ):

        session = self.FakeSession()

        products.database.client.start_session.return_value = session

        reservation = {
            '_id': '8:checkout-key',
            'order_id': 17,
            'status': 'active',
            'lines': [
                {
                    'product_id': str(ObjectId()),
                    'quantity': 2,
                }
            ],
        }

        reservations.return_value.find_one.return_value = reservation

        products.update_one.return_value = SimpleNamespace(
            matched_count=1
        )

        reservations.return_value.update_one.return_value = (
            SimpleNamespace(matched_count=1)
        )

        result = _liberar_mongo(
            '8:checkout-key',
            'released',
            pago_descartado=True,
        )

        self.assertEqual(
            result,
            17,
        )

        self.assertEqual(
            products.update_one.call_args.args[1],
            {'$inc': {'stock_reservado': -2}},
        )

        reservations.return_value.update_one.assert_called_once()
