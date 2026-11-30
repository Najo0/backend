"""Pruebas del adaptador SDK sin conectar con Transbank."""

from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from requests.exceptions import Timeout

from .webpay import (
    WebpayConfigurationError,
    WebpayGatewayError,
    crear_transaccion_webpay,
)


@override_settings(
    TRANSBANK_WEBPAY_ENVIRONMENT='integration',
    TRANSBANK_WEBPAY_COMMERCE_CODE='sandbox-commerce-code',
    TRANSBANK_WEBPAY_API_KEY='sandbox-api-key',
    TRANSBANK_WEBPAY_RETURN_URL='https://shop.example.test/pago/retorno/',
    TRANSBANK_WEBPAY_TIMEOUT_SECONDS=12,
)
class WebpayAdapterTests(SimpleTestCase):
    @patch('ordenes.webpay.Transaction.build_for_integration')
    def test_builds_sdk_integration_transaction_with_backend_arguments(
        self, build_transaction
    ):
        sdk_transaction = build_transaction.return_value
        sdk_transaction.create.return_value = {
            'token': 'b' * 64,
            'url': 'https://webpay3gint.transbank.cl/webpayserver/initTransaction',
        }

        response = crear_transaccion_webpay(
            buy_order='purchase-order-01',
            session_id='session-01',
            amount=24990,
        )

        build_transaction.assert_called_once_with(
            'sandbox-commerce-code',
            'sandbox-api-key',
        )
        self.assertEqual(sdk_transaction.options.timeout, 12)
        sdk_transaction.create.assert_called_once_with(
            'purchase-order-01',
            'session-01',
            24990,
            'https://shop.example.test/pago/retorno/',
        )
        self.assertEqual(response['token'], 'b' * 64)

    @override_settings(TRANSBANK_WEBPAY_ENVIRONMENT='production')
    def test_refuses_to_use_production_environment(self):
        with self.assertRaises(WebpayConfigurationError):
            crear_transaccion_webpay(
                buy_order='purchase-order-01',
                session_id='session-01',
                amount=24990,
            )

    @patch('ordenes.webpay.Transaction.build_for_integration')
    def test_rejects_malformed_gateway_response(self, build_transaction):
        build_transaction.return_value.create.return_value = {
            'token': 'short-token',
            'url': 'https://webpay3gint.transbank.cl/',
        }

        with self.assertRaises(WebpayGatewayError):
            crear_transaccion_webpay(
                buy_order='purchase-order-01',
                session_id='session-01',
                amount=24990,
            )

    @patch('ordenes.webpay.Transaction.build_for_integration')
    def test_rejects_non_sandbox_redirect_url(self, build_transaction):
        build_transaction.return_value.create.return_value = {
            'token': 'b' * 64,
            'url': 'https://webpay3g.transbank.cl/webpayserver/initTransaction',
        }

        with self.assertRaises(WebpayGatewayError):
            crear_transaccion_webpay(
                buy_order='purchase-order-01',
                session_id='session-01',
                amount=24990,
            )

    @patch('ordenes.webpay.Transaction.build_for_integration')
    def test_translates_network_timeout_to_gateway_error(self, build_transaction):
        build_transaction.return_value.create.side_effect = Timeout

        with self.assertRaises(WebpayGatewayError):
            crear_transaccion_webpay(
                buy_order='purchase-order-01',
                session_id='session-01',
                amount=24990,
            )
