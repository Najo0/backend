
from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.test import TestCase, override_settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from rest_framework.test import APIClient


User = get_user_model()


class PruebasRF11(TestCase):

    @override_settings(PASSWORD_RESET_TIMEOUT=86400)
    def test_enlace_expira_despues_de_24_horas(self):

        # 1. Crear un usuario inactivo de prueba
        usuario = User(
            username="usuario_prueba_expiracion",
            email="expiracion@example.com",
            is_active=False
        )

        usuario.set_unusable_password()
        usuario.save()

        # 2. Generar el identificador del usuario
        uid = urlsafe_base64_encode(force_bytes(usuario.pk))

        # 3. Simular la fecha en que se crea el enlace
        momento_inicial = datetime(2026, 11, 22, 12, 0, 0)

        with patch(
            "django.contrib.auth.tokens.PasswordResetTokenGenerator._now",
            return_value=momento_inicial
        ):
            token = default_token_generator.make_token(usuario)

        # 4. Simular que pasaron 24 horas y 1 segundo
        momento_futuro = momento_inicial + timedelta(
            hours=24,
            seconds=1
        )

        # 5. Intentar activar la cuenta con el enlace vencido
        with patch(
            "django.contrib.auth.tokens.PasswordResetTokenGenerator._now",
            return_value=momento_futuro
        ):
            cliente = APIClient()

            respuesta = cliente.post(
                "/api/users/admin/activate/",
                {
                    "uid": uid,
                    "token": token,
                    "password": "ClaveSeguraPrueba2026!",
                    "password_confirm": "ClaveSeguraPrueba2026!"
                },
                format="json"
            )

        # 6. Comprobar que Django rechaza el enlace
        self.assertEqual(respuesta.status_code, 400)

        # 7. Comprobar que la cuenta sigue inactiva
        usuario.refresh_from_db()
        self.assertFalse(usuario.is_active)

        # 8. Mostrar confirmación
        print("RF-11: Enlace vencido rechazado correctamente")
