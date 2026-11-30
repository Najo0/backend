
"""Pruebas de validación y endpoints MongoDB sin requerir un servidor activo."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from bson import Decimal128, ObjectId
from django.contrib.auth import get_user_model
from pymongo.errors import PyMongoError
from rest_framework.test import APITestCase


class MongoProductosAPITests(APITestCase):

    collection_path = 'productos.mongo_api_views.prod_collection'

    def setUp(self):
        user_model = get_user_model()

        self.staff = user_model.objects.create_user(
            username='mongo_staff',
            password='clave123456',
            is_staff=True
        )

        self.client.force_authenticate(user=self.staff)

        self.payload = {
            'nombre': 'Impresora 3D',
            'categoria': 'Impresoras 3D',
            'descripcion': 'Impresora para uso doméstico.',
            'marca': 'ReneGados',
            'precio': '199990',
            'moneda': 'clp',
            'stock_fisico': 5,
            'estado': 'Activo',
            'imagenes': [
                'https://imagenes.example/producto-1.jpg',
                'https://imagenes.example/producto-2.jpg',
                'https://imagenes.example/producto-3.jpg',
                'https://imagenes.example/producto-4.jpg',
            ],
        }

    @patch('productos.mongo_api_serializers._comprobar_imagen_remota')
    @patch(collection_path)
    def test_create_stores_integer_price_and_returns_mongo_id(
        self, collection, comprobar_imagen
    ):
        product_id = ObjectId()

        collection.insert_one.return_value = SimpleNamespace(
            inserted_id=product_id
        )

        payload = {
            **self.payload,
            'imagenes_alt': [
                {
                    'url': url,
                    'alt': f'Vista descriptiva de la impresora {i}'
                }
                for i, url in enumerate(
                    self.payload['imagenes'], start=1
                )
            ]
        }

        response = self.client.post(
            '/api/productos/',
            payload,
            format='json'
        )

        self.assertEqual(comprobar_imagen.call_count, 4)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['id'], str(product_id))
        self.assertEqual(response.data['precio'], 199990)
        self.assertEqual(response.data['moneda'], 'CLP')
        self.assertEqual(response.data['categoria'], 'Impresoras 3D')
        self.assertEqual(len(response.data['imagenes']), 4)

        stored = collection.insert_one.call_args.args[0]

        self.assertEqual(stored['categoria'], 'Impresoras 3D')
        self.assertIs(type(stored['precio']), int)
        self.assertEqual(stored['precio'], 199990)
        self.assertEqual(stored['estado'], 'Activo')
        self.assertEqual(stored['stock_reservado'], 0)
        self.assertEqual(response.data['stock_reservado'], 0)
        self.assertEqual(response.data['stock_disponible'], 5)

    @patch(collection_path)
    def test_create_rejects_invalid_image_count_and_non_http_urls(
        self, collection
    ):
        too_few_images = {
            **self.payload,
            'imagenes': self.payload['imagenes'][:3]
        }

        response = self.client.post(
            '/api/productos/',
            too_few_images,
            format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('imagenes', response.data)
        collection.insert_one.assert_not_called()

        invalid_url = {
            **self.payload,
            'imagenes': [
                'ftp://imagenes.example/producto.jpg'
            ] + self.payload['imagenes'][1:],
        }

        response = self.client.post(
            '/api/productos/',
            invalid_url,
            format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('imagenes', response.data)
        collection.insert_one.assert_not_called()

    @patch(collection_path)
    def test_create_requires_category(self, collection):

        payload = {
            key: value
            for key, value in self.payload.items()
            if key != 'categoria'
        }

        response = self.client.post(
            '/api/productos/',
            payload,
            format='json'
        )

        self.assertEqual(response.status_code, 400)
        collection.insert_one.assert_not_called()

    @patch(collection_path)
    def test_list_serializes_integer_price_documents(self, collection):

        collection.find.return_value.sort.return_value = [{
            '_id': ObjectId(),
            **{
                key: value
                for key, value in self.payload.items()
                if key != 'precio'
            },
            'precio': 199990,
            'created_at': datetime(
                2026, 1, 1, tzinfo=timezone.utc
            ),
            'updated_at': datetime(
                2026, 1, 1, tzinfo=timezone.utc
            ),
        }]

        response = self.client.get('/api/productos/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['precio'], 199990)

    @patch(collection_path)
    def test_list_rejects_legacy_fractional_decimal_prices(
        self, collection
    ):

        collection.find.return_value.sort.return_value = [{
            '_id': ObjectId(),
            **{
                key: value
                for key, value in self.payload.items()
                if key != 'precio'
            },
            'precio': Decimal128('199990.90'),
        }]

        response = self.client.get('/api/productos/')

        self.assertEqual(response.status_code, 400)
        self.assertIn('precio', response.data)

    @patch(collection_path)
    def test_public_list_only_queries_active_products(
        self, collection
    ):

        self.client.force_authenticate(user=None)

        collection.find.return_value.sort.return_value = []

        response = self.client.get('/api/productos/')

        self.assertEqual(response.status_code, 200)

        collection.find.assert_called_once_with({
            'estado': 'Activo'
        })

    @patch(collection_path)
    def test_patch_updates_only_provided_fields(self, collection):

        product_id = ObjectId()

        existing = {
            **self.payload,
            '_id': product_id,
            'precio': 199990,
            'version': 1,
        }

        updated = {
            **existing,
            'nombre': 'Impresora actualizada',
            'version': 2,
        }

        collection.find_one.return_value = existing
        collection.find_one_and_update.return_value = updated

        response = self.client.patch(
            f'/api/productos/{product_id}/',
            {'nombre': 'Impresora actualizada'},
            format='json'
        )

        self.assertEqual(response.status_code, 200, response.data)

        self.assertEqual(
            response.data['nombre'],
            'Impresora actualizada'
        )

        filtro, cambios = (
            collection.find_one_and_update.call_args.args[:2]
        )

        self.assertEqual(filtro, {
            '_id': product_id,
            'version': 1,
        })

        self.assertEqual(
            cambios['$set']['nombre'],
            'Impresora actualizada'
        )

        self.assertNotIn('imagenes', cambios['$set'])
        self.assertNotIn('stock_fisico', cambios['$set'])
        self.assertEqual(cambios['$inc'], {'version': 1})

    @patch(collection_path)
    def test_stock_cannot_be_lowered_below_reserved_quantity(
        self, collection
    ):

        product_id = ObjectId()

        collection.find_one.return_value = {
            **self.payload,
            '_id': product_id,
            'precio': 199990,
            'stock_reservado': 3,
        }

        response = self.client.patch(
            f'/api/productos/{product_id}/',
            {'stock_fisico': 2},
            format='json'
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('stock_fisico', response.data)

        collection.find_one_and_update.assert_not_called()

    @patch(collection_path)
    def test_product_with_reserved_stock_cannot_be_deleted(
        self, collection
    ):

        product_id = ObjectId()

        collection.delete_one.return_value.deleted_count = 0

        collection.find_one.return_value = {
            '_id': product_id,
            'stock_fisico': 5,
            'stock_reservado': 2,
        }

        response = self.client.delete(
            f'/api/productos/{product_id}/'
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn('reservado', response.data['detail'])

        query = collection.delete_one.call_args.args[0]

        self.assertIn('$expr', query)

    @patch(collection_path)
    def test_database_errors_are_reported_as_service_unavailable(
        self, collection
    ):

        collection.find.side_effect = PyMongoError(
            'connection failed'
        )

        response = self.client.get('/api/productos/')

        self.assertEqual(response.status_code, 503)

    # Pruebas de protección de inventario y sobreventa.

    @patch(collection_path)
    def test_delete_product_without_reservations(self, collection):

        product_id = ObjectId()

        collection.delete_one.return_value = SimpleNamespace(
            deleted_count=1
        )

        response = self.client.delete(
            f'/api/productos/{product_id}/'
        )

        self.assertEqual(response.status_code, 204)

        collection.delete_one.assert_called_once_with({
            '_id': product_id,
            '$expr': {
                '$eq': [
                    {'$ifNull': ['$stock_reservado', 0]},
                    0,
                ]
            },
        })

    @patch(collection_path)
    def test_delete_product_with_reservations(self, collection):

        product_id = ObjectId()

        collection.delete_one.return_value = SimpleNamespace(
            deleted_count=0
        )

        collection.find_one.return_value = {
            '_id': product_id,
            'stock_fisico': 10,
            'stock_reservado': 7,
        }

        response = self.client.delete(
            f'/api/productos/{product_id}/'
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn('detail', response.data)

    @patch(collection_path)
    def test_delete_nonexistent_product(self, collection):

        product_id = ObjectId()

        collection.delete_one.return_value = SimpleNamespace(
            deleted_count=0
        )

        collection.find_one.return_value = None

        response = self.client.delete(
            f'/api/productos/{product_id}/'
        )

        self.assertEqual(response.status_code, 404)

    @patch(collection_path)
    def test_direct_stock_increase_is_rejected(self, collection):

        product_id = ObjectId()

        collection.find_one.return_value = {
            **self.payload,
            '_id': product_id,
            'precio': 199990,
            'stock_fisico': 10,
            'stock_reservado': 7,
        }

        response = self.client.patch(
            f'/api/productos/{product_id}/',
            {'stock_fisico': 12},
            format='json'
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('stock_fisico', response.data)

        collection.find_one_and_update.assert_not_called()

    @patch(collection_path)
    def test_stock_can_equal_reserved(self, collection):

        product_id = ObjectId()

        existing = {
            **self.payload,
            '_id': product_id,
            'precio': 199990,
            'stock_fisico': 7,
            'stock_reservado': 7,
            'version': 1,
        }

        updated = {
            **existing,
            'version': 2,
        }

        collection.find_one.return_value = existing
        collection.find_one_and_update.return_value = updated

        response = self.client.patch(
            f'/api/productos/{product_id}/',
            {'stock_fisico': 7},
            format='json'
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['stock_fisico'], 7)
        self.assertEqual(response.data['stock_reservado'], 7)
        self.assertEqual(response.data['stock_disponible'], 0)

        cambios = (
            collection.find_one_and_update.call_args.args[1]
        )

        self.assertNotIn('stock_fisico', cambios['$set'])

    @patch(collection_path)
    def test_reserved_stock_is_read_only(self, collection):

        product_id = ObjectId()

        response = self.client.patch(
            f'/api/productos/{product_id}/',
            {'stock_reservado': 0},
            format='json'
        )

        self.assertEqual(response.status_code, 400, response.data)

        self.assertIn(
            'stock_reservado',
            response.data['detail']
        )

        collection.find_one_and_update.assert_not_called()

    @patch(collection_path)
    def test_available_stock_calculation(self, collection):

        product_id = ObjectId()

        collection.find_one.return_value = {
            **self.payload,
            '_id': product_id,
            'precio': 199990,
            'stock_fisico': 10,
            'stock_reservado': 7,
        }

        response = self.client.get(
            f'/api/productos/{product_id}/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['stock_fisico'], 10)
        self.assertEqual(response.data['stock_reservado'], 7)
        self.assertEqual(response.data['stock_disponible'], 3)
