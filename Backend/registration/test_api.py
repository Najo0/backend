"""Pruebas de registro, sesión, perfil y CSRF para la API de usuarios."""
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient

from .models import Profile


User = get_user_model()
PASS = 'ClaveSegura!2026'


class UserAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_admin_bulk_import_creates_valid_users_and_reports_invalid_rows(self):
        admin = User.objects.create_user(
            username='admin', password=PASS, is_staff=True
        )
        self.client.force_authenticate(user=admin)
        csv_content = (
            'nombre,apellido,correo,contraseña,rol\n'
            f'Ana,Paz,ana@example.com,{PASS},CLIENTE\n'
            'Luis,Diaz,luis@example.com,123,ADMIN\n'
            f'Maria,Reyes,maria@example.com,{PASS},ADMIN\n'
        ).encode('utf-8')
        upload = SimpleUploadedFile('usuarios.csv', csv_content, content_type='text/csv')

        response = self.client.post(
            reverse('api-users-admin-bulk-create'),
            {'archivo': upload},
            format='multipart',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['created_count'], 2)
        self.assertEqual(response.data['error_count'], 1)
        self.assertEqual(response.data['errors'][0]['row'], 3)
        client_user = User.objects.get(email='ana@example.com')
        self.assertTrue(client_user.is_active)
        self.assertTrue(client_user.check_password(PASS))
        self.assertFalse(User.objects.filter(email='luis@example.com').exists())
        admin_user = User.objects.get(email='maria@example.com')
        self.assertTrue(admin_user.is_active)
        self.assertTrue(admin_user.is_staff)
        self.assertTrue(admin_user.check_password(PASS))

    def test_admin_bulk_import_requires_staff_user(self):
        upload = SimpleUploadedFile(
            'usuarios.csv',
            b'nombre,apellido,correo,contrasena,rol\nAna,Paz,ana@example.com,ClaveSegura!2026,CLIENTE\n',
            content_type='text/csv',
        )

        response = self.client.post(
            reverse('api-users-admin-bulk-create'),
            {'archivo': upload},
            format='multipart',
        )

        self.assertEqual(response.status_code, 403)

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        FRONTEND_URL='http://localhost:5173',
    )
    def test_admin_create_keeps_sending_activation_link(self):
        admin = User.objects.create_user(
            username='admin', password=PASS, is_staff=True
        )
        self.client.force_login(admin)

        response = self.client.post(
            reverse('api-users-admin-create'),
            {
                'first_name': 'Ana',
                'last_name': 'Paz',
                'email': 'ana@example.com',
                'role': 'CLIENTE',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        user = User.objects.get(email='ana@example.com')
        self.assertFalse(user.is_active)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('http://localhost:5173/activar/', mail.outbox[0].body)

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        FRONTEND_URL='http://localhost:5173',
    )
    def test_public_register_sends_activation_link_and_activation_sets_password(self):
        response = self.client.post(reverse('api-users-register'), {
            'username': 'comprador', 'email': 'comprador@example.com',
            'first_name': 'Ana', 'last_name': 'Paz',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIn('Revisa tu correo', response.data['detail'])
        self.assertTrue(Profile.objects.filter(user__username='comprador').exists())
        user = User.objects.get(username='comprador')
        self.assertFalse(user.is_active)
        self.assertFalse(user.has_usable_password())
        self.assertEqual((user.first_name, user.last_name), ('Ana', 'Paz'))
        self.assertEqual((response.data['first_name'], response.data['last_name']), ('Ana', 'Paz'))
        self.assertNotIn('password', response.data)
        self.assertEqual(self.client.get(reverse('api-users-me')).status_code, 403)
        self.assertEqual(len(mail.outbox), 1)

        activation_url = next(
            line for line in mail.outbox[0].body.splitlines()
            if '/activar/' in line
        )
        _, uid, token = activation_url.rsplit('/', 2)
        self.assertEqual(
            activation_url,
            f'http://localhost:5173/activar/{uid}/{token}',
        )
        activated = self.client.post(
            reverse('api-users-activate'),
            {'uid': uid, 'token': token, 'password': PASS},
            format='json',
        )
        self.assertEqual(activated.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertTrue(user.check_password(PASS))

        repeated = self.client.post(
            reverse('api-users-activate'),
            {'uid': uid, 'token': token, 'password': PASS},
            format='json',
        )
        self.assertEqual(repeated.status_code, 400)

    def test_register_rejects_reused_email_case_insensitive(self):
        User.objects.create_user(username='uno', email='cliente@example.com', password=PASS)
        response = self.client.post(reverse('api-users-register'), {
            'username': 'dos', 'email': 'CLIENTE@example.com',
            'first_name': 'Ana', 'last_name': 'Paz',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username='dos').exists())

    def test_register_rejects_missing_username_or_email(self):
        response = self.client.post(
            reverse('api-users-register'),
            {'email': 'nuevo@example.com'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username='nuevo').exists())

    def test_login_profile_update_and_logout(self):
        user = User.objects.create_user(username='cliente', email='original@example.com', password=PASS)
        response = self.client.post(reverse('api-users-login'), {
            'username': 'cliente', 'password': PASS,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['username'], 'cliente')
        self.assertEqual(self.client.get(reverse('api-users-me')).data['id'], user.pk)
        response = self.client.patch(reverse('api-users-me'), {
            'first_name': 'Ana', 'last_name': 'Paz', 'email': 'ana@example.com'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.last_name, user.email), ('Ana', 'Paz', 'ana@example.com'))
        self.assertEqual(self.client.post(reverse('api-users-logout')).status_code, 200)
        self.assertEqual(self.client.get(reverse('api-users-me')).status_code, 403)

    def test_login_rejects_wrong_credentials(self):
        User.objects.create_user(username='ana', password=PASS)
        response = self.client.post(reverse('api-users-login'), {
            'username': 'ana', 'password': 'incorrecta',
        }, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('password', response.data)

    def test_user_cannot_edit_another_user_or_private_fields(self):
        user = User.objects.create_user(username='cliente', email='c@example.com', password=PASS)
        other = User.objects.create_user(username='otro', email='o@example.com', password=PASS)
        self.client.force_login(user)
        response = self.client.patch(reverse('api-users-me'), {
            'username': 'admin', 'is_staff': True, 'password': 'nueva',
            'first_name': 'Ana',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(user.is_staff)
        self.assertEqual(user.username, 'cliente')
        self.assertTrue(user.check_password(PASS))
        self.assertEqual(other.first_name, '')

    def test_user_update_rejects_duplicate_email(self):
        User.objects.create_user(username='tom', email='tom@example.com', password=PASS)
        self.client.force_login(User.objects.create_user(username='ana', email='ana@example.com', password=PASS))
        response = self.client.patch(reverse('api-users-me'), {'email': 'TOM@example.com'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_csrf_protection_for_login_and_account_change(self):
        client = APIClient(enforce_csrf_checks=True)
        user = User.objects.create_user(username='cliente', password=PASS)
        login_url = reverse('api-users-login')
        payload = {'username': user.username, 'password': PASS}
        self.assertEqual(client.post(login_url, payload, format='json').status_code, 403)
        self.assertEqual(client.get(reverse('api-users-csrf')).status_code, 200)
        token = client.cookies['csrftoken'].value
        logged = client.post(login_url, payload, format='json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(logged.status_code, 200)
        # Los tokens deben renovarse tras iniciar sesión.
        fresh_token = client.cookies['csrftoken'].value
        self.assertEqual(client.patch(reverse('api-users-me'), {'first_name': 'X'}, format='json').status_code, 403)
        changed = client.patch(reverse('api-users-me'), {'first_name': 'X'}, format='json', HTTP_X_CSRFTOKEN=fresh_token)
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(client.post(reverse('api-users-logout'), HTTP_X_CSRFTOKEN=fresh_token).status_code, 200)

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        FRONTEND_URL='http://localhost:5173',
    )
    def test_public_registration_and_activation_require_csrf(self):
        client = APIClient(enforce_csrf_checks=True)
        payload = {
            'username': 'csrf@example.com',
            'email': 'csrf@example.com',
            'first_name': 'CSRF',
            'last_name': 'Prueba',
        }
        register_url = reverse('api-users-register')
        activate_url = reverse('api-users-activate')
        self.assertEqual(
            client.post(register_url, payload, format='json').status_code,
            403,
        )

        client.get(reverse('api-users-csrf'))
        csrf = client.cookies['csrftoken'].value
        registered = client.post(
            register_url,
            payload,
            format='json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(registered.status_code, 201)
        user = User.objects.get(username='csrf@example.com')
        activation_data = {
            'uid': urlsafe_base64_encode(force_bytes(user.pk)),
            'token': default_token_generator.make_token(user),
            'password': PASS,
        }
        self.assertEqual(
            client.post(activate_url, activation_data, format='json').status_code,
            403,
        )
        activated = client.post(
            activate_url,
            activation_data,
            format='json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(activated.status_code, 200)
