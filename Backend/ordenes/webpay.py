"""Adaptador Webpay Plus restringido al ambiente de integración."""

from urllib.parse import urlparse

import requests
from django.conf import settings
from transbank.error.transbank_error import TransbankError
from transbank.webpay.webpay_plus.transaction import Transaction


class WebpayConfigurationError(Exception):
    """Falta una configuración válida para el ambiente sandbox."""


class WebpayGatewayError(Exception):
    """Transbank no pudo crear una transacción válida."""


def validar_configuracion_webpay():
    if settings.TRANSBANK_WEBPAY_ENVIRONMENT != 'integration':
        raise WebpayConfigurationError(
            'Webpay Plus está habilitado únicamente en ambiente de integración.'
        )
    if not settings.TRANSBANK_WEBPAY_COMMERCE_CODE:
        raise WebpayConfigurationError('Falta TRANSBANK_WEBPAY_COMMERCE_CODE.')
    if not settings.TRANSBANK_WEBPAY_API_KEY:
        raise WebpayConfigurationError('Falta TRANSBANK_WEBPAY_API_KEY.')
    return_url = settings.TRANSBANK_WEBPAY_RETURN_URL
    parsed_return_url = urlparse(return_url)
    if parsed_return_url.scheme not in ('http', 'https') or not parsed_return_url.netloc:
        raise WebpayConfigurationError(
            'TRANSBANK_WEBPAY_RETURN_URL debe ser una URL HTTP o HTTPS absoluta.'
        )
    if len(return_url) > 255:
        raise WebpayConfigurationError(
            'TRANSBANK_WEBPAY_RETURN_URL no puede superar 255 caracteres.'
        )
    if settings.TRANSBANK_WEBPAY_TIMEOUT_SECONDS < 1:
        raise WebpayConfigurationError(
            'TRANSBANK_WEBPAY_TIMEOUT_SECONDS debe ser mayor que cero.'
        )


def crear_transaccion_webpay(*, buy_order, session_id, amount):
    validar_configuracion_webpay()
    transaccion = Transaction.build_for_integration(
        settings.TRANSBANK_WEBPAY_COMMERCE_CODE,
        settings.TRANSBANK_WEBPAY_API_KEY,
    )
    transaccion.options.timeout = settings.TRANSBANK_WEBPAY_TIMEOUT_SECONDS
    try:
        response = transaccion.create(
            buy_order,
            session_id,
            amount,
            settings.TRANSBANK_WEBPAY_RETURN_URL,
        )
    except (TransbankError, requests.exceptions.RequestException, ValueError) as error:
        raise WebpayGatewayError from error

    token = response.get('token') if isinstance(response, dict) else None
    url = response.get('url') if isinstance(response, dict) else None
    parsed_url = urlparse(url) if isinstance(url, str) else None
    if (
        not isinstance(token, str)
        or len(token) != 64
        or parsed_url is None
        or parsed_url.scheme != 'https'
        or parsed_url.hostname != 'webpay3gint.transbank.cl'
        or not parsed_url.netloc
        or len(url) > 255
    ):
        raise WebpayGatewayError
    return {'token': token, 'url': url}


def _crear_cliente_webpay():
    validar_configuracion_webpay()
    transaccion = Transaction.build_for_integration(
        settings.TRANSBANK_WEBPAY_COMMERCE_CODE,
        settings.TRANSBANK_WEBPAY_API_KEY,
    )
    transaccion.options.timeout = settings.TRANSBANK_WEBPAY_TIMEOUT_SECONDS
    return transaccion


def confirmar_transaccion_webpay(token):
    try:
        return _crear_cliente_webpay().commit(token)
    except (TransbankError, requests.exceptions.RequestException, ValueError) as error:
        raise WebpayGatewayError from error


def consultar_transaccion_webpay(token):
    try:
        return _crear_cliente_webpay().status(token)
    except (TransbankError, requests.exceptions.RequestException, ValueError) as error:
        raise WebpayGatewayError from error
