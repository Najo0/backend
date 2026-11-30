from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from registration.models import Profile


class CoreIntegrationTests(TestCase):
    def test_home_redirects_to_login_when_anonymous(self):
        self.assertRedirects(self.client.get('/'), reverse('login'))

    def test_user_without_profile_gets_one_and_can_edit(self):
        user = get_user_model().objects.create_user(username='cliente', password='segura123')
        self.client.force_login(user)
        self.assertRedirects(self.client.get(reverse('check_profile')), reverse('profile'))
        self.assertTrue(Profile.objects.filter(user=user).exists())
        self.assertEqual(self.client.get(reverse('profile')).status_code, 200)

    def test_staff_main_admin_loads_and_nonstaff_forbidden(self):
        staff = get_user_model().objects.create_user(username='staff', password='segura123', is_staff=True)
        self.client.force_login(staff)
        self.assertRedirects(self.client.get(reverse('check_profile')), reverse('main_admin'))
        response = self.client.get(reverse('main_admin'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="productos"')
        self.assertContains(response, 'id="usuarios"')
        self.assertContains(response, 'id="mensajes"')
        self.assertContains(response, 'id="textos"')
        self.assertContains(response, '/api/productos/')
        self.assertContains(response, '/api/users/admin/create/')
        self.assertContains(response, '/api/mensaje-contacto/')
        self.assertContains(response, '/api/strings/')
        other = get_user_model().objects.create_user(username='cliente2', password='segura123')
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse('main_admin')).status_code, 403)
