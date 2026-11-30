
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import CorreoCompra, Orden


User = get_user_model()


class OrdenAdminSeguridadTests(TestCase):

    def setUp(self):

        self.admin = User.objects.create_superuser(
            username="admin_prueba",
            email="admin@example.com",
            password="ClaveSegura2026!",
        )

        self.cliente = User.objects.create_user(
            username="cliente_prueba",
            password="ClaveSegura2026!",
        )

        self.orden = Orden.objects.create(
            usuario=self.cliente,
            estado=Orden.Estado.PENDIENTE,
            total=10000,
            moneda="CLP",
        )

        self.client.force_login(self.admin)

        self.url_orden = reverse(
            "admin:ordenes_orden_change",
            args=[self.orden.pk],
        )

    # ==============================================
    # CONSULTAR ORDENES
    # ==============================================

    def test_admin_puede_consultar_orden(self):

        response = self.client.get(
            self.url_orden
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        print("\nConsulta de orden: PERMITIDA")

    # ==============================================
    # IMPEDIR CANCELACION DIRECTA
    # ==============================================

    def test_admin_no_puede_cancelar_directamente(self):

        response = self.client.post(
            self.url_orden,
            {
                "estado": "cancelado",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        print("\nCancelación directa: BLOQUEADA")

    # ==============================================
    # IMPEDIR CAMBIO DE ESTADO DIRECTO
    # ==============================================

    def test_admin_no_puede_cambiar_estado_directamente(self):

        response = self.client.post(
            self.url_orden,
            {
                "estado": "procesando",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

        print("\nCambio directo de estado: BLOQUEADO")

    # ==============================================
    # IMPEDIR CREACION DIRECTA
    # ==============================================

    def test_admin_no_puede_crear_orden_directamente(self):

        response = self.client.get(
            reverse("admin:ordenes_orden_add")
        )

        self.assertEqual(
            response.status_code,
            403,
        )

        print("\nCreación directa de orden: BLOQUEADA")

    # ==============================================
    # IMPEDIR ELIMINACION DIRECTA
    # ==============================================

    def test_admin_no_puede_eliminar_orden(self):

        response = self.client.post(
            reverse(
                "admin:ordenes_orden_delete",
                args=[self.orden.pk],
            ),
            {
                "post": "yes",
            },
        )

        self.assertEqual(
            response.status_code,
            403,
        )

        self.assertTrue(
            Orden.objects.filter(
                pk=self.orden.pk
            ).exists()
        )

        print("\nEliminación directa de orden: BLOQUEADA")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        DEFAULT_FROM_EMAIL="ventas@example.com",
        ORDER_ADMIN_EMAIL="admin@example.com",
    )
    @patch("ordenes.order_emails.send_mail", return_value=1)
    def test_admin_retries_failed_email_in_same_record(self, send_mail_mock):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.CLIENTE,
            destinatario="cliente@example.com",
            asunto="Compra confirmada",
            cuerpo="Estado: Confirmada",
            estado=CorreoCompra.Estado.FALLIDO,
            intentos=1,
            error="SMTP rechazó el envío",
        )
        correo_id = correo.pk

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("admin:ordenes_correocompra_changelist"),
                {
                    "action": "reintentar_correos",
                    "_selected_action": [str(correo.pk)],
                },
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        correo.refresh_from_db()
        self.assertEqual(correo.pk, correo_id)
        self.assertEqual(correo.estado, CorreoCompra.Estado.ENVIADO)
        self.assertEqual(correo.intentos, 2)
        self.assertEqual(CorreoCompra.objects.count(), 1)
        send_mail_mock.assert_called_once()

    def test_non_staff_cannot_view_email_panel(self):
        self.client.force_login(self.cliente)

        response = self.client.get(
            reverse("admin:ordenes_correocompra_changelist")
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])
