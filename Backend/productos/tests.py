from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from .models import Categoria, Producto


class ProductosIntegrationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='gestor', password='segura123', is_staff=True)
        self.categoria = Categoria.objects.create(nombre='Accesorios')
        self.client.force_login(self.user)

    def test_staff_can_list_create_and_save_product(self):
        self.assertEqual(self.client.get(reverse('main_producto')).status_code, 200)
        self.assertEqual(self.client.get(reverse('producto_crear')).status_code, 200)
        response = self.client.post(reverse('producto_guardar'), {'nombre': 'Bolso', 'precio': '25000', 'categoria_id': self.categoria.pk})
        self.assertRedirects(response, reverse('main_producto'))
        self.assertTrue(Producto.objects.filter(nombre='Bolso', precio=25000).exists())

    def test_invalid_price_is_rejected(self):
        self.client.post(reverse('producto_guardar'), {'nombre': 'Error', 'precio': 'no-num', 'categoria_id': self.categoria.pk})
        self.assertFalse(Producto.objects.filter(nombre='Error').exists())

    def test_non_staff_cannot_create_product(self):
        user = get_user_model().objects.create_user(username='cliente', password='segura123')
        self.client.force_login(user)
        self.assertEqual(self.client.post(reverse('producto_guardar'), {'nombre':'X', 'precio':'10', 'categoria_id':self.categoria.pk}).status_code, 403)
        self.assertFalse(Producto.objects.filter(nombre='X').exists())


class ProductosEdicionTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(username='staff_edicion', password='clave123456', is_staff=True)
        self.categoria = Categoria.objects.create(nombre='Hardware')
        self.producto = Producto.objects.create(nombre='Mouse', precio=15990, categoria=self.categoria)
        self.client.force_login(self.staff)

    def test_staff_can_update_price_and_category(self):
        otra = Categoria.objects.create(nombre='Periféricos')
        self.assertEqual(self.client.get(reverse('producto_editar', args=[self.producto.pk])).status_code, 200)
        resp = self.client.post(reverse('producto_actualizar', args=[self.producto.pk]), {
            'nombre': 'Mouse Gamer', 'precio': '19990', 'categoria_id': str(otra.pk)
        })
        self.assertRedirects(resp, reverse('main_producto'))
        self.producto.refresh_from_db()
        self.assertEqual((self.producto.nombre, self.producto.precio, self.producto.categoria_id), ('Mouse Gamer', 19990, otra.pk))

    def test_invalid_price_does_not_update(self):
        self.client.post(reverse('producto_actualizar', args=[self.producto.pk]), {
            'nombre': 'Mouse Gamer', 'precio': '-1', 'categoria_id': str(self.categoria.pk)
        })
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.precio, 15990)

    def test_desactivar_conserva_registro_y_oculta_de_listado(self):
        resp = self.client.post(reverse('producto_desactivar', args=[self.producto.pk]))
        self.assertRedirects(resp, reverse('main_producto'))
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.state, 'Inactivo')
        self.assertTrue(Producto.objects.filter(pk=self.producto.pk).exists())
        self.assertNotContains(self.client.get(reverse('main_producto')), 'Mouse')

    def test_desactivar_requires_post(self):
        self.assertEqual(self.client.get(reverse('producto_desactivar', args=[self.producto.pk])).status_code, 405)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.state, 'Activo')

    def test_non_staff_cannot_edit_or_desactivar(self):
        no_staff = get_user_model().objects.create_user(username='visitante', password='clave123456')
        self.client.force_login(no_staff)
        self.assertEqual(self.client.get(reverse('producto_editar', args=[self.producto.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('producto_actualizar', args=[self.producto.pk]), {
            'nombre': 'X', 'precio': '1', 'categoria_id': str(self.categoria.pk)
        }).status_code, 403)
        self.assertEqual(self.client.post(reverse('producto_desactivar', args=[self.producto.pk])).status_code, 403)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.state, 'Activo')
        self.assertEqual(self.producto.precio, 15990)
