"""Pruebas de consulta y filtros del catálogo público."""
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Categoria, Producto


class CatalogoAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.activa = Categoria.objects.create(nombre='Accesorios', state='Activo')
        self.inactiva = Categoria.objects.create(nombre='Oculta', state='Inactivo')
        self.mouse = Producto.objects.create(nombre='Mouse Gamer', precio=15990, categoria=self.activa, state='Activo')
        self.teclado = Producto.objects.create(nombre='Teclado', precio=29990, categoria=self.activa, state='Activo')
        self.oculto = Producto.objects.create(nombre='Mouse Antiguo', precio=5000, categoria=self.activa, state='Inactivo')
        self.categoria_oculta = Producto.objects.create(nombre='Item Oculto', precio=500, categoria=self.inactiva, state='Activo')

    def test_products_are_public_and_only_active_visible(self):
        response = self.client.get(reverse('api-catalogo-productos'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 2)
        nombres = {row['nombre'] for row in response.data['results']}
        self.assertEqual(nombres, {'Mouse Gamer', 'Teclado'})
        self.assertEqual(response.data['results'][0]['categoria']['nombre'], 'Accesorios')

    def test_product_detail_rejects_inactive_or_hidden_category(self):
        self.assertEqual(self.client.get(reverse('api-catalogo-producto', args=[self.mouse.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('api-catalogo-producto', args=[self.oculto.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('api-catalogo-producto', args=[self.categoria_oculta.pk])).status_code, 404)

    def test_search_filters_by_name(self):
        response = self.client.get(reverse('api-catalogo-productos'), {'buscar': 'mouse'})
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], self.mouse.pk)

    def test_category_filter_and_invalid_parameter(self):
        response = self.client.get(reverse('api-catalogo-productos'), {'categoria': self.activa.pk})
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(self.client.get(reverse('api-catalogo-productos'), {'categoria': 'a'}).status_code, 400)

    def test_categories_exclude_inactive(self):
        response = self.client.get(reverse('api-catalogo-categorias'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['nombre'], 'Accesorios')

    def test_public_api_rejects_writes(self):
        url = reverse('api-catalogo-productos')
        self.assertEqual(self.client.post(url, {'nombre': 'Gratis', 'precio': 0}, format='json').status_code, 405)
        url = reverse('api-catalogo-producto', args=[self.mouse.pk])
        self.assertEqual(self.client.patch(url, {'precio': 0}, format='json').status_code, 405)
        self.mouse.refresh_from_db()
        self.assertEqual(self.mouse.precio, 15990)

    def test_catalogue_excludes_products_without_price_or_name(self):
        Producto.objects.create(nombre='Sin precio', precio=None, categoria=self.activa)
        Producto.objects.create(nombre='', precio=200, categoria=self.activa)
        response = self.client.get(reverse('api-catalogo-productos'))
        self.assertEqual(response.data['count'], 2)

    def test_catalogue_supports_pagination(self):
        response = self.client.get(reverse('api-catalogo-productos'), {'page_size': 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['results']), 1)
        self.assertEqual(response.data['count'], 2)
