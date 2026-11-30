import logging
import smtplib
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import CorreoCompra, Orden


logger = logging.getLogger('ordenes.errores')


def _formatear_monto(monto, moneda):
    valor = f'{monto:,}'.replace(',', '.')
    return f'{moneda} {valor}'


def _crear_contenido(orden):
    lineas = [
        f'Confirmación de compra - Orden #{orden.pk}',
        '',
        'Estado: Confirmada',
        f'Moneda: {orden.moneda} (pesos chilenos)'
        if orden.moneda == 'CLP'
        else f'Moneda: {orden.moneda}',
        '',
        'Productos:',
    ]

    detalles = [
        *orden.detalles.all(),
        *orden.detalles_mongo.all(),
    ]
    for detalle in detalles:
        lineas.append(
            f'- {detalle.nombre_producto} | '
            f'Cantidad: {detalle.cantidad} | '
            f'Precio unitario: {_formatear_monto(detalle.precio_unitario, orden.moneda)} | '
            f'Subtotal: {_formatear_monto(detalle.subtotal, orden.moneda)}'
        )

    lineas.extend(('', f'Total: {_formatear_monto(orden.total, orden.moneda)}'))
    return f'Compra confirmada - Orden #{orden.pk}', '\n'.join(lineas)


def programar_correos_compra(orden):
    if orden.estado not in (
        Orden.Estado.PROCESANDO,
        Orden.Estado.COMPLETADA,
    ):
        return

    asunto, cuerpo = _crear_contenido(orden)
    destinatarios = (
        (CorreoCompra.TipoDestinatario.CLIENTE, orden.usuario.email),
        (
            CorreoCompra.TipoDestinatario.ADMINISTRADOR,
            settings.ORDER_ADMIN_EMAIL,
        ),
    )

    for tipo, email in destinatarios:
        correo, _ = CorreoCompra.objects.get_or_create(
            orden=orden,
            tipo_destinatario=tipo,
            defaults={
                'destinatario': email,
                'asunto': asunto,
                'cuerpo': cuerpo,
            },
        )
        transaction.on_commit(
            lambda correo_id=correo.pk: enviar_correo_compra(correo_id)
        )


def enviar_correo_compra(correo_id):
    with transaction.atomic():
        correo = CorreoCompra.objects.select_for_update().get(pk=correo_id)
        if correo.estado != CorreoCompra.Estado.PENDIENTE:
            return False

        correo.estado = CorreoCompra.Estado.ENVIANDO
        correo.intentos += 1
        correo.ultimo_intento = timezone.now()
        correo.error = ''
        correo.save(
            update_fields=[
                'estado',
                'intentos',
                'ultimo_intento',
                'error',
                'actualizado',
            ]
        )

    try:
        if not correo.destinatario:
            raise ValueError('No se configuró el correo destinatario.')

        enviados = send_mail(
            subject=correo.asunto,
            message=correo.cuerpo,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[correo.destinatario],
            fail_silently=False,
        )
        if not enviados:
            _registrar_resultado_envio(
                correo_id,
                CorreoCompra.Estado.FALLIDO,
                'El backend de correo no confirmó el envío.',
            )
            logger.warning(
                'Falló el correo de compra id=%s orden_id=%s: '
                'el backend no confirmó el envío.',
                correo.pk,
                correo.orden_id,
            )
            return False
    except (
        ValueError,
        smtplib.SMTPResponseException,
        smtplib.SMTPRecipientsRefused,
    ) as error:
        _registrar_resultado_envio(
            correo_id,
            CorreoCompra.Estado.FALLIDO,
            str(error) or error.__class__.__name__,
        )
        logger.warning(
            'Falló el correo de compra id=%s orden_id=%s error_tipo=%s.',
            correo.pk,
            correo.orden_id,
            error.__class__.__name__,
        )
        return False
    except Exception as error:
        _registrar_resultado_envio(
            correo_id,
            CorreoCompra.Estado.INCIERTO,
            str(error) or error.__class__.__name__,
        )
        logger.error(
            'Resultado incierto al enviar correo id=%s orden_id=%s '
            'error_tipo=%s.',
            correo.pk,
            correo.orden_id,
            error.__class__.__name__,
        )
        return False

    _registrar_resultado_envio(
        correo_id,
        CorreoCompra.Estado.ENVIADO,
        '',
        enviado=timezone.now(),
    )
    return True


def _registrar_resultado_envio(correo_id, estado, error, *, enviado=None):
    with transaction.atomic():
        correo = CorreoCompra.objects.select_for_update().get(pk=correo_id)
        if correo.estado != CorreoCompra.Estado.ENVIANDO:
            return

        correo.estado = estado
        correo.error = error
        fields = ['estado', 'error', 'actualizado']
        if enviado is not None:
            correo.enviado = enviado
            fields.append('enviado')
        correo.save(update_fields=fields)


def reintentar_correo_compra(correo_id):
    with transaction.atomic():
        correo = CorreoCompra.objects.select_for_update().get(pk=correo_id)
        estados_reintentables = {
            CorreoCompra.Estado.FALLIDO,
            CorreoCompra.Estado.INCIERTO,
        }
        if correo.estado == CorreoCompra.Estado.ENVIANDO:
            timeout = max(settings.EMAIL_TIMEOUT + 30, 60)
            intento_vencido = (
                correo.ultimo_intento is not None
                and correo.ultimo_intento
                <= timezone.now() - timedelta(seconds=timeout)
            )
            if not intento_vencido:
                return False
            correo.estado = CorreoCompra.Estado.INCIERTO
        elif correo.estado not in estados_reintentables:
            return False

        if correo.tipo_destinatario == CorreoCompra.TipoDestinatario.ADMINISTRADOR:
            correo.destinatario = settings.ORDER_ADMIN_EMAIL
        elif not correo.destinatario:
            correo.destinatario = correo.orden.usuario.email

        if not correo.destinatario:
            correo.error = 'No se configuró el correo destinatario.'
            correo.save(
                update_fields=[
                    'destinatario',
                    'estado',
                    'error',
                    'actualizado',
                ]
            )
            return False

        correo.estado = CorreoCompra.Estado.PENDIENTE
        correo.save(
            update_fields=['destinatario', 'estado', 'actualizado']
        )
        correo_id = correo.pk
        transaction.on_commit(
            lambda: enviar_correo_compra(correo_id)
        )
    return True
