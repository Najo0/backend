import smtplib
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from productos.models import Categoria, Producto

from .models import (
    CorreoCompra,
    DetalleOrden,
    DetalleOrdenMongo,
    Orden,
)
from .order_emails import (
    enviar_correo_compra,
    programar_correos_compra,
    reintentar_correo_compra,
)


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    DEFAULT_FROM_EMAIL='ventas@nexo3d.example',
    ORDER_ADMIN_EMAIL='admin@nexo3d.example',
)
class CorreosCompraTests(TestCase):
    def setUp(self):
        usuario = get_user_model().objects.create_user(
            username='cliente@example.com',
            email='cliente@example.com',
            password='ClaveSegura!2026',
        )
        categoria = Categoria.objects.create(nombre='Filamentos', state='Activo')
        producto = Producto.objects.create(
            categoria=categoria,
            nombre='Nombre actual del filamento',
            precio=2500,
            stock_fisico=10,
            state='Activo',
        )
        self.orden = Orden.objects.create(
            usuario=usuario,
            estado=Orden.Estado.PROCESANDO,
            total=7500,
            moneda='CLP',
        )
        DetalleOrden.objects.create(
            orden=self.orden,
            producto=producto,
            nombre_producto='Nombre histórico del filamento',
            precio_unitario=2500,
            cantidad=1,
            subtotal=2500,
        )
        DetalleOrdenMongo.objects.create(
            orden=self.orden,
            producto_mongo_id='a' * 24,
            nombre_producto='Boquilla histórica',
            precio_unitario=5000,
            cantidad=1,
            subtotal=5000,
        )
        mail.outbox.clear()

    def programar_y_enviar(self):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                programar_correos_compra(self.orden)

    def test_confirmed_order_sends_two_emails_from_order_snapshots(self):
        self.programar_y_enviar()

        correos = CorreoCompra.objects.filter(orden=self.orden)
        self.assertEqual(correos.count(), 2)
        self.assertEqual(
            set(correos.values_list('estado', flat=True)),
            {CorreoCompra.Estado.ENVIADO},
        )
        self.assertEqual(
            set(correos.values_list('intentos', flat=True)),
            {1},
        )
        self.assertTrue(
            all(correo.ultimo_intento for correo in correos)
        )
        self.assertCountEqual(
            [mensaje.to[0] for mensaje in mail.outbox],
            ['cliente@example.com', 'admin@nexo3d.example'],
        )
        for mensaje in mail.outbox:
            self.assertIn(f'Orden #{self.orden.pk}', mensaje.body)
            self.assertIn('Estado: Confirmada', mensaje.body)
            self.assertIn('CLP (pesos chilenos)', mensaje.body)
            self.assertIn('Nombre histórico del filamento', mensaje.body)
            self.assertNotIn('Nombre actual del filamento', mensaje.body)
            self.assertIn('Cantidad: 1', mensaje.body)
            self.assertIn('Precio unitario: CLP 2.500', mensaje.body)
            self.assertIn('Subtotal: CLP 2.500', mensaje.body)
            self.assertIn('Boquilla histórica', mensaje.body)
            self.assertIn('Total: CLP 7.500', mensaje.body)

    def test_pending_order_does_not_create_or_send_emails(self):
        self.orden.estado = Orden.Estado.PENDIENTE
        self.orden.save(update_fields=['estado'])

        self.programar_y_enviar()

        self.assertEqual(CorreoCompra.objects.filter(orden=self.orden).count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_repeated_confirmation_keeps_two_records_and_does_not_resend(self):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                programar_correos_compra(self.orden)
                programar_correos_compra(self.orden)

        self.assertEqual(CorreoCompra.objects.filter(orden=self.orden).count(), 2)
        self.assertEqual(len(mail.outbox), 2)

    def test_sent_notification_is_never_sent_again(self):
        self.programar_y_enviar()
        correo = CorreoCompra.objects.filter(orden=self.orden).first()
        self.assertFalse(reintentar_correo_compra(correo.pk))
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                programar_correos_compra(self.orden)

        correo.refresh_from_db()
        self.assertEqual(correo.estado, CorreoCompra.Estado.ENVIADO)
        self.assertEqual(correo.intentos, 1)
        self.assertEqual(len(mail.outbox), 2)

    def test_failed_admin_email_can_be_retried_with_configured_address(self):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.ADMINISTRADOR,
            asunto='Compra confirmada',
            cuerpo='Estado: Confirmada',
            estado=CorreoCompra.Estado.FALLIDO,
            intentos=1,
            error='No se configuró el correo destinatario.',
        )

        with self.captureOnCommitCallbacks(execute=True):
            reintentar_correo_compra(correo.pk)

        correo.refresh_from_db()
        self.assertEqual(correo.destinatario, 'admin@nexo3d.example')
        self.assertEqual(correo.estado, CorreoCompra.Estado.ENVIADO)
        self.assertEqual(correo.intentos, 2)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['admin@nexo3d.example'])

    @patch(
        'ordenes.order_emails.send_mail',
        side_effect=RuntimeError('Connection lost after DATA'),
    )
    def test_transport_exception_is_recorded_as_uncertain(self, send_mail_mock):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.CLIENTE,
            destinatario='cliente@example.com',
            asunto='Compra confirmada',
            cuerpo='Estado: Confirmada',
        )

        self.assertFalse(enviar_correo_compra(correo.pk))

        correo.refresh_from_db()
        self.assertEqual(correo.estado, CorreoCompra.Estado.INCIERTO)
        self.assertEqual(correo.error, 'Connection lost after DATA')
        self.assertEqual(correo.intentos, 1)
        self.assertIsNotNone(correo.ultimo_intento)
        send_mail_mock.assert_called_once()

    @patch(
        'ordenes.order_emails.send_mail',
        side_effect=smtplib.SMTPRecipientsRefused(
            {'cliente@example.com': (550, b'No such recipient')}
        ),
    )
    def test_provider_rejection_is_recorded_as_confirmed_failure(
        self, send_mail_mock
    ):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.CLIENTE,
            destinatario='cliente@example.com',
            asunto='Compra confirmada',
            cuerpo='Estado: Confirmada',
        )

        self.assertFalse(enviar_correo_compra(correo.pk))

        correo.refresh_from_db()
        self.assertEqual(correo.estado, CorreoCompra.Estado.FALLIDO)
        self.assertIn('550', correo.error)
        self.assertEqual(correo.intentos, 1)
        send_mail_mock.assert_called_once()

    def test_uncertain_retry_updates_existing_notification(self):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.CLIENTE,
            destinatario='cliente@example.com',
            asunto='Compra confirmada',
            cuerpo='Estado: Confirmada',
            estado=CorreoCompra.Estado.INCIERTO,
            intentos=1,
            error='Timeout después de enviar.',
        )
        correo_id = correo.pk

        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(reintentar_correo_compra(correo.pk))

        correo.refresh_from_db()
        self.assertEqual(correo.pk, correo_id)
        self.assertEqual(correo.estado, CorreoCompra.Estado.ENVIADO)
        self.assertEqual(correo.intentos, 2)
        self.assertEqual(CorreoCompra.objects.filter(orden=self.orden).count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(EMAIL_TIMEOUT=10)
    def test_stale_sending_notification_can_be_retried_manually(self):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.CLIENTE,
            destinatario='cliente@example.com',
            asunto='Compra confirmada',
            cuerpo='Estado: Confirmada',
            estado=CorreoCompra.Estado.ENVIANDO,
            intentos=1,
            ultimo_intento=timezone.now() - timedelta(seconds=61),
        )

        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(reintentar_correo_compra(correo.pk))

        correo.refresh_from_db()
        self.assertEqual(correo.estado, CorreoCompra.Estado.ENVIADO)
        self.assertEqual(correo.intentos, 2)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(EMAIL_TIMEOUT=10, ORDER_ADMIN_EMAIL='')
    def test_stale_admin_email_without_recipient_stays_uncertain(self):
        correo = CorreoCompra.objects.create(
            orden=self.orden,
            tipo_destinatario=CorreoCompra.TipoDestinatario.ADMINISTRADOR,
            estado=CorreoCompra.Estado.ENVIANDO,
            intentos=1,
            ultimo_intento=timezone.now() - timedelta(seconds=61),
        )

        self.assertFalse(reintentar_correo_compra(correo.pk))

        correo.refresh_from_db()
        self.assertEqual(correo.estado, CorreoCompra.Estado.INCIERTO)
        self.assertIn('correo destinatario', correo.error)
        self.assertEqual(correo.intentos, 1)
