
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from rest_framework.test import APIClient

from carrito.inventory import ConflictoReserva
from ordenes.models import Orden


User = get_user_model()


class CancelacionesSegurasTests(TestCase):

    def setUp(self):

        self.client = APIClient()

        self.cliente = User.objects.create_user(
            username="cliente_cancelacion",
            password="ClaveSegura2026!",
        )

        self.admin = User.objects.create_user(
            username="admin_cancelacion",
            password="ClaveSegura2026!",
            is_staff=True,
        )

        self.orden = Orden.objects.create(
            usuario=self.cliente,
            estado=Orden.Estado.PENDIENTE,
            total=10000,
            moneda="CLP",
            idempotency_key="cancelacion-prueba",
        )

    # El cliente no puede cancelar si el
    # inventario ya fue consolidado.

    @patch("ordenes.api_views.liberar_reservas_orden")
    def test_cliente_no_cancela_reserva_confirmada(
        self,
        liberar,
    ):

        liberar.side_effect = ConflictoReserva(
            "La reserva ya fue confirmada."
        )

        self.client.force_login(self.cliente)

        response = self.client.post(
            reverse(
                "api-ordenes-cancelar",
                args=[self.orden.pk],
            )
        )

        self.assertEqual(response.status_code, 409)

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

    # El administrador tampoco puede cancelar
    # una reserva confirmada por este flujo.

    @patch("ordenes.api_views.liberar_reservas_orden")
    def test_admin_no_cancela_reserva_confirmada(
        self,
        liberar,
    ):

        liberar.side_effect = ConflictoReserva(
            "La reserva ya fue confirmada."
        )

        self.client.force_login(self.admin)

        response = self.client.patch(
            reverse(
                "api-ordenes-estado",
                args=[self.orden.pk],
            ),
            {"estado": "cancelado"},
            format="json",
        )

        self.assertEqual(response.status_code, 409)

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

    # Si no se conoce el estado del pago,
    # no debe completarse la cancelación.

    @patch("ordenes.api_views.liberar_reservas_orden")
    def test_no_cancelar_con_pago_desconocido(
        self,
        liberar,
    ):

        liberar.side_effect = ConflictoReserva(
            "Primero se debe verificar el estado del pago."
        )

        self.client.force_login(self.cliente)

        response = self.client.post(
            reverse(
                "api-ordenes-cancelar",
                args=[self.orden.pk],
            )
        )

        self.assertEqual(response.status_code, 409)

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.PENDIENTE,
        )

    # Una liberación válida permite cancelar
    # normalmente la orden.

    @patch("ordenes.api_views.liberar_reservas_orden")
    def test_cancelacion_valida(
        self,
        liberar,
    ):

        liberar.return_value = None

        self.client.force_login(self.cliente)

        response = self.client.post(
            reverse(
                "api-ordenes-cancelar",
                args=[self.orden.pk],
            )
        )

        self.assertEqual(response.status_code, 200)

        self.orden.refresh_from_db()

        self.assertEqual(
            self.orden.estado,
            Orden.Estado.CANCELADO,
        )

        liberar.assert_called_once()
