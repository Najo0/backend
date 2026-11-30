from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class RegistrationIntegrationTests(TestCase):
    def test_legacy_signup_redirects_to_the_activation_aware_frontend(self):
        response = self.client.get(reverse('signup'))
        self.assertRedirects(
            response,
            'http://localhost:5173/registro',
            fetch_redirect_response=False,
        )
        self.assertFalse(get_user_model().objects.filter(username='nuevo').exists())

    def test_user_can_change_name_and_email(self):
        user = get_user_model().objects.create_user(username='cliente', password='segura123')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('login')).status_code, 200)
        response = self.client.post(reverse('profile'), {'first_name': 'Ana', 'last_name': 'Paz'})
        self.assertRedirects(
            response,
            reverse('check_profile'),
            fetch_redirect_response=False
        )
        user.refresh_from_db()
        self.assertEqual(user.first_name, 'Ana')
        response = self.client.post(reverse('profile_email'), {'email': 'ana@example.com'})
        self.assertRedirects(
            response,
            reverse('check_profile'),
            fetch_redirect_response=False
        )
        user.refresh_from_db()
        self.assertEqual(user.email, 'ana@example.com')

    def test_logout_requires_post(self):
        user = get_user_model().objects.create_user(username='cliente', password='segura123')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        self.assertRedirects(self.client.post(reverse('logout')), reverse('login'))
