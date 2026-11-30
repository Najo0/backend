"""Email de activación compartido por los registros público y administrativo."""

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


def construir_correo_activacion(usuario):
    uid = urlsafe_base64_encode(force_bytes(usuario.pk))
    token = default_token_generator.make_token(usuario)
    activation_url = (
        f'{settings.FRONTEND_URL.rstrip("/")}/activar/{uid}/{token}'
    )

    return {
        'subject': 'Activa tu cuenta de Nexo3D',
        'to': usuario.email,
        'message': (
            f'Hola {usuario.first_name},\n\n'
            'Para activar tu cuenta y establecer tu contraseña, visita:\n'
            f'{activation_url}\n\n'
            'Este enlace vence en 24 horas y solo puede utilizarse una vez.\n'
            'Luego inicia sesión usando tu correo electrónico.'
        ),
        'activation_url': activation_url,
    }


def enviar_enlace_activacion(usuario):
    correo = construir_correo_activacion(usuario)
    send_mail(
        subject=correo['subject'],
        message=correo['message'],
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[usuario.email],
        fail_silently=False,
    )
    return correo['activation_url']
