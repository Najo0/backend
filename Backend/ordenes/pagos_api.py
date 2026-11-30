
"""Inicio idempotente y conciliación segura de pagos Webpay Plus."""

import logging

from datetime import timedelta
from urllib.parse import urlencode
from uuid import uuid4

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt

from pymongo.errors import PyMongoError

from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from carrito.inventory import (
    ConflictoReserva,
    StockInsuficiente,
    confirmar_inventario_orden,
    liberar_reservas_orden,
    reservas_orden_validas,
)

from .models import Orden, PagoTransaccion
from .order_emails import programar_correos_compra
from .serializers import OrdenSerializer

from .webpay import (
    WebpayConfigurationError,
    WebpayGatewayError,
    confirmar_transaccion_webpay,
    consultar_transaccion_webpay,
    crear_transaccion_webpay,
    validar_configuracion_webpay,
)


logger = logging.getLogger(__name__)

CREACION_TIMEOUT = timedelta(minutes=1)


ESTADOS_PAGO_ACTIVO = (
    PagoTransaccion.Estado.CREANDO,
    PagoTransaccion.Estado.INICIADO,
    PagoTransaccion.Estado.CONFIRMANDO,
    PagoTransaccion.Estado.INDETERMINADO,
)


ESTADOS_PAGO_FINALIZADO = (
    PagoTransaccion.Estado.APROBADO,
    PagoTransaccion.Estado.RECHAZADO,
    PagoTransaccion.Estado.ANULADO,
    PagoTransaccion.Estado.EXPIRADO,
)


# ==================================================
# RESPUESTA DEL INTENTO DE PAGO
# ==================================================

def _respuesta_pago(pago, response_status):

    return Response(
        {
            'id': pago.pk,
            'orden_id': pago.orden_id,
            'estado': pago.estado,
            'monto': pago.monto,
            'moneda': pago.moneda,
            'url': pago.url or None,
            'token': pago.token_ws or None,
        },
        status=response_status,
    )


# ==================================================
# VALIDACION DE IDEMPOTENCIA
# ==================================================

def _clave_idempotencia(request):

    key = request.headers.get(
        'Idempotency-Key', ''
    ).strip()

    if not key or len(key) > 128 or any(
        ord(char) < 33 for char in key
    ):
        return None

    return key


# ==================================================
# PROTECCION DE PAGOS INCIERTOS
# ==================================================

def _marcar_indeterminado(pago_id):

    PagoTransaccion.objects.filter(
        pk=pago_id,
        estado=PagoTransaccion.Estado.CREANDO,
    ).update(
        estado=PagoTransaccion.Estado.INDETERMINADO,
        updated=timezone.now(),
    )


def _marcar_error(pago_id):

    PagoTransaccion.objects.filter(
        pk=pago_id,
        estado=PagoTransaccion.Estado.CREANDO,
    ).update(
        estado=PagoTransaccion.Estado.ERROR,
        updated=timezone.now(),
    )


def _marcar_conciliacion_pendiente(pago_id, intento_updated):

    # No sobrescribir un pago que otra solicitud
    # ya haya finalizado o esté conciliando.

    PagoTransaccion.objects.filter(
        pk=pago_id,
        estado=PagoTransaccion.Estado.CONFIRMANDO,
        updated=intento_updated,
    ).update(
        estado=PagoTransaccion.Estado.INDETERMINADO,
        updated=timezone.now(),
    )


# ==================================================
# INICIAR PAGO WEBPAY
# ==================================================

class IniciarPagoAPIView(APIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):

        key = _clave_idempotencia(request)

        if key is None:

            return Response(
                {
                    'detail': (
                        'Debes enviar un encabezado '
                        'Idempotency-Key válido.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:

            with transaction.atomic():

                orden = (
                    Orden.objects.select_for_update()
                    .filter(pk=pk, usuario=request.user)
                    .first()
                )

                if orden is None:

                    return Response(
                        status=status.HTTP_404_NOT_FOUND
                    )

                # RF-30:
                # Un intento antiguo de creación no garantiza
                # que Transbank no haya creado el pago.

                PagoTransaccion.objects.filter(
                    orden=orden,
                    estado=PagoTransaccion.Estado.CREANDO,
                    created__lt=(
                        timezone.now() - CREACION_TIMEOUT
                    ),
                ).update(
                    estado=PagoTransaccion.Estado.INDETERMINADO,
                    updated=timezone.now(),
                )

                pago_existente = PagoTransaccion.objects.filter(
                    orden=orden,
                    idempotency_key=key,
                ).first()

                if pago_existente is not None:

                    if pago_existente.estado == (
                        PagoTransaccion.Estado.INICIADO
                    ):

                        return _respuesta_pago(
                            pago_existente,
                            status.HTTP_200_OK,
                        )

                    elif pago_existente.estado == (
                        PagoTransaccion.Estado.CREANDO
                    ):

                        return Response(
                            {
                                'id': pago_existente.pk,
                                'estado': pago_existente.estado,
                                'detail': (
                                    'El inicio del pago todavía '
                                    'está en proceso.'
                                ),
                            },
                            status=status.HTTP_202_ACCEPTED,
                        )

                    elif pago_existente.estado in (
                        PagoTransaccion.Estado.CONFIRMANDO,
                        PagoTransaccion.Estado.INDETERMINADO,
                    ):

                        return Response(
                            {
                                'id': pago_existente.pk,
                                'estado': pago_existente.estado,
                                'detail': (
                                    'El resultado del intento es incierto. '
                                    'No inicies otro pago para esta orden.'
                                ),
                            },
                            status=status.HTTP_202_ACCEPTED,
                        )

                    else:

                        return Response(
                            {
                                'detail': (
                                    'Esta clave ya corresponde a '
                                    'un intento finalizado o fallido.'
                                )
                            },
                            status=status.HTTP_409_CONFLICT,
                        )

                pago_activo = PagoTransaccion.objects.filter(
                    orden=orden,
                    estado__in=ESTADOS_PAGO_ACTIVO,
                ).first()

                if pago_activo is not None:

                    return Response(
                        {
                            'detail': (
                                'La orden ya tiene un intento '
                                'de pago activo.'
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                # Proteger órdenes con pagos aprobados,
                # incluso si existe una inconsistencia de estado.

                if PagoTransaccion.objects.filter(
                    orden=orden,
                    estado=PagoTransaccion.Estado.APROBADO,
                ).exists():

                    return Response(
                        {
                            'detail': (
                                'La orden ya tiene un pago aprobado.'
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                # Los errores históricos pueden corresponder
                # a intentos cuyo resultado no fue conciliado.

                if PagoTransaccion.objects.filter(
                    orden=orden,
                    estado=PagoTransaccion.Estado.ERROR,
                ).exists():

                    return Response(
                        {
                            'detail': (
                                'Existe un intento de pago que '
                                'requiere revisión antes de reintentar.'
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                if orden.estado != Orden.Estado.PENDIENTE:

                    return Response(
                        {
                            'detail': (
                                'Solo se puede pagar una orden pendiente.'
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                if orden.moneda != 'CLP':

                    return Response(
                        {
                            'detail': (
                                'Webpay Plus solo admite órdenes en CLP.'
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if orden.total <= 0:

                    return Response(
                        {
                            'detail': (
                                'El monto de la orden debe ser '
                                'mayor que cero.'
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if not reservas_orden_validas(orden):

                    return Response(
                        {
                            'detail': (
                                'La orden no tiene todas sus '
                                'reservas activas y vigentes.'
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                try:

                    validar_configuracion_webpay()

                except WebpayConfigurationError:

                    return Response(
                        {
                            'detail': (
                                'Webpay sandbox no está '
                                'configurado correctamente.'
                            )
                        },
                        status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    )

                pago = PagoTransaccion.objects.create(
                    orden=orden,
                    idempotency_key=key,
                    buy_order=uuid4().hex[:26],
                    session_id=f'pago-{uuid4().hex}',
                    monto=orden.total,
                    moneda=orden.moneda,
                    estado=PagoTransaccion.Estado.CREANDO,
                )

        except IntegrityError:

            return Response(
                {
                    'detail': (
                        'La orden ya tiene un intento de pago activo.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        except PyMongoError:

            return Response(
                {
                    'detail': (
                        'No se pudo verificar la reserva de inventario.'
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        # Crear el intento fuera de la transacción SQL.

        try:

            webpay_response = crear_transaccion_webpay(
                buy_order=pago.buy_order,
                session_id=pago.session_id,
                amount=pago.monto,
            )

        except WebpayConfigurationError:

            _marcar_error(pago.pk)

            return Response(
                {
                    'detail': (
                        'Webpay sandbox no está '
                        'configurado correctamente.'
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        except WebpayGatewayError:

            _marcar_indeterminado(pago.pk)

            logger.warning(
                'No se pudo iniciar Webpay para pago_id=%s.',
                pago.pk,
            )

            return Response(
                {
                    'detail': (
                        'No se pudo confirmar si Transbank creó '
                        'el intento. No reintentes con otra clave; '
                        'el pago requiere conciliación.'
                    ),
                    'estado': PagoTransaccion.Estado.INDETERMINADO,
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:

            with transaction.atomic():

                # Mantener el mismo orden de bloqueo:
                # primero la orden y después el pago.

                orden = Orden.objects.select_for_update().get(
                    pk=pago.orden_id
                )

                pago = PagoTransaccion.objects.select_for_update().get(
                    pk=pago.pk
                )

                if (
                    pago.estado != PagoTransaccion.Estado.CREANDO
                    or not reservas_orden_validas(orden)
                ):

                    if pago.estado in (
                        PagoTransaccion.Estado.CREANDO,
                        PagoTransaccion.Estado.INDETERMINADO,
                    ):

                        # Conservar el token para una futura
                        # conciliación con Webpay.

                        pago.token_ws = webpay_response['token']
                        pago.url = webpay_response['url']

                        pago.estado = (
                            PagoTransaccion.Estado.INDETERMINADO
                        )

                        pago.save(
                            update_fields=[
                                'token_ws',
                                'url',
                                'estado',
                                'updated',
                            ]
                        )

                    return Response(
                        {
                            'detail': (
                                'No se pudo validar la reserva '
                                'después de crear el intento en Webpay. '
                                'El pago requiere conciliación.'
                            )
                        },
                        status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    )

                pago.token_ws = webpay_response['token']
                pago.url = webpay_response['url']
                pago.estado = PagoTransaccion.Estado.INICIADO

                pago.save(
                    update_fields=[
                        'token_ws',
                        'url',
                        'estado',
                        'updated',
                    ]
                )

        except PyMongoError:

            PagoTransaccion.objects.filter(
                pk=pago.pk,
                estado__in=(
                    PagoTransaccion.Estado.CREANDO,
                    PagoTransaccion.Estado.INDETERMINADO,
                ),
            ).update(
                estado=PagoTransaccion.Estado.INDETERMINADO,
                token_ws=webpay_response['token'],
                url=webpay_response['url'],
                updated=timezone.now(),
            )

            return Response(
                {
                    'detail': (
                        'No se pudo volver a validar '
                        'la reserva de inventario.'
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return _respuesta_pago(
            pago,
            status.HTTP_201_CREATED,
        )


class CompletarPagoDemoAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not (
            settings.DEBUG
            and settings.TRANSBANK_WEBPAY_ENVIRONMENT == 'integration'
        ):
            return Response(status=status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            orden = (
                Orden.objects.select_for_update()
                .filter(pk=pk, usuario=request.user)
                .first()
            )
            if orden is None:
                return Response(status=status.HTTP_404_NOT_FOUND)

            if orden.estado == Orden.Estado.COMPLETADA:
                return Response(OrdenSerializer(orden).data)

            if orden.estado != Orden.Estado.PENDIENTE:
                return Response(
                    {'detail': 'Solo se puede completar una orden pendiente.'},
                    status=status.HTTP_409_CONFLICT,
                )

            if orden.pagos.exists():
                return Response(
                    {'detail': 'La orden ya tiene un intento de pago real.'},
                    status=status.HTTP_409_CONFLICT,
                )

            try:
                if not reservas_orden_validas(
                    orden,
                    resultado_verificado='aprobado',
                ):
                    return Response(
                        {'detail': 'La reserva de inventario no está vigente.'},
                        status=status.HTTP_409_CONFLICT,
                    )

                confirmar_inventario_orden(orden)
            except (ConflictoReserva, StockInsuficiente) as error:
                logger.warning(
                    'No se pudo completar pago demo para orden_id=%s: %s',
                    orden.pk,
                    error,
                )
                return Response(
                    {'detail': str(error)},
                    status=status.HTTP_409_CONFLICT,
                )
            except PyMongoError:
                logger.exception(
                    'Error de inventario al completar pago demo para orden_id=%s.',
                    orden.pk,
                )
                return Response(
                    {'detail': 'No se pudo confirmar el inventario de la orden.'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            orden.estado = Orden.Estado.COMPLETADA
            orden.save(update_fields=['estado', 'updated'])
            programar_correos_compra(orden)

        logger.info(
            'Pago simulado completado: orden_id=%s usuario_id=%s',
            orden.pk,
            request.user.pk,
        )
        return Response(OrdenSerializer(orden).data)


# ==================================================
# REDIRECCION AL FRONTEND
# ==================================================

def _redirigir_resultado(pago, estado):

    return _redirigir_estado_pago(
        pago.orden_id,
        estado,
    )


def _redirigir_estado_pago(orden_id, estado):

    base = settings.TRANSBANK_WEBPAY_FRONTEND_RESULT_URL

    query = urlencode({
        'orden_id': orden_id,
        'pago': estado,
    })

    return HttpResponseRedirect(
        f'{base}?{query}'
    )


# ==================================================
# FINALIZAR PAGO RECHAZADO - RF-30
# ==================================================

def _finalizar_rechazo(
    pago,
    nuevo_estado,
    transbank_status='',
    response_code=None,
):

    orden = Orden.objects.select_for_update().get(
        pk=pago.orden_id
    )

    if orden.estado != Orden.Estado.PENDIENTE:

        raise ConflictoReserva(
            'La orden ya no está pendiente.'
        )

    # No liberar si existe otro intento cuyo resultado
    # todavía no ha sido descartado.

    if PagoTransaccion.objects.filter(
        orden=orden,
        estado__in=(
            *ESTADOS_PAGO_ACTIVO,
            PagoTransaccion.Estado.APROBADO,
            PagoTransaccion.Estado.ERROR,
        ),
    ).exclude(pk=pago.pk).exists():

        raise ConflictoReserva(
            'Existe otro intento de pago que requiere revisión.'
        )

    # RF-30:
    # Liberar únicamente el stock reservado.
    # El stock físico debe permanecer intacto.

    liberar_reservas_orden(
        orden,
        pago_descartado=True,
    )

    orden.estado = Orden.Estado.CANCELADO

    orden.save(
        update_fields=['estado', 'updated']
    )

    pago.estado = nuevo_estado
    pago.transbank_status = transbank_status[:24]
    pago.response_code = response_code
    pago.finalized_at = timezone.now()

    pago.save(
        update_fields=[
            'estado',
            'transbank_status',
            'response_code',
            'finalized_at',
            'updated',
        ]
    )

    logger.info(
        'Reservas liberadas: orden_id=%s pago_id=%s estado=%s',
        orden.pk,
        pago.pk,
        nuevo_estado,
    )


# ==================================================
# FINALIZAR PAGO APROBADO
# ==================================================

def _finalizar_aprobacion(pago, respuesta):

    orden = Orden.objects.select_for_update().get(
        pk=pago.orden_id
    )

    if orden.estado != Orden.Estado.PENDIENTE:

        raise ConflictoReserva(
            'La orden ya no está pendiente.'
        )

    confirmar_inventario_orden(orden)

    orden.estado = Orden.Estado.PROCESANDO

    orden.save(
        update_fields=['estado', 'updated']
    )

    pago.estado = PagoTransaccion.Estado.APROBADO
    pago.transbank_status = 'AUTHORIZED'
    pago.response_code = 0
    pago.finalized_at = timezone.now()

    pago.save(
        update_fields=[
            'estado',
            'transbank_status',
            'response_code',
            'finalized_at',
            'updated',
        ]
    )
    programar_correos_compra(orden)


# ==================================================
# VALIDAR RESPUESTA REAL DE TRANSBANK
# ==================================================

def _respuesta_transbank_valida(pago, respuesta):

    if not isinstance(respuesta, dict):

        return False

    amount = respuesta.get('amount')

    return (
        respuesta.get('buy_order') == pago.buy_order
        and respuesta.get('session_id') == pago.session_id
        and isinstance(amount, (int, float))
        and not isinstance(amount, bool)
        and amount == pago.monto
        and isinstance(respuesta.get('status'), str)
        and isinstance(respuesta.get('response_code'), int)
        and not isinstance(respuesta.get('response_code'), bool)
        and pago.moneda == 'CLP'
    )


def _resultado_transbank(pago, respuesta):

    # Verificar que la respuesta corresponda al pago.
    if not _respuesta_transbank_valida(
        pago,
        respuesta,
    ):

        pago.estado = (
            PagoTransaccion.Estado.INDETERMINADO
        )

        pago.save(
            update_fields=['estado', 'updated']
        )

        logger.warning(
            'Respuesta de Webpay inconsistente para pago_id=%s.',
            pago.pk,
        )

        return 'pendiente'

    orden = Orden.objects.select_for_update().get(
        pk=pago.orden_id
    )

    response_code = respuesta['response_code']
    transbank_status = respuesta['status']

    # ==============================================
    # PAGO APROBADO Y VERIFICADO
    # ==============================================

    if (
        response_code == 0
        and transbank_status == 'AUTHORIZED'
    ):

        if not reservas_orden_validas(
            orden,
            permitir_vencidas=True,
            resultado_verificado='aprobado',
        ):

            raise ConflictoReserva(
                'La reserva requiere revisión antes '
                'de confirmar el pago.'
            )

        _finalizar_aprobacion(
            pago,
            respuesta,
        )

        return 'aprobado'

    # ==============================================
    # PAGO RECHAZADO Y VERIFICADO
    # ==============================================

    if (
        transbank_status == 'FAILED'
        and response_code != 0
    ):

        if not reservas_orden_validas(
            orden,
            permitir_vencidas=True,
            resultado_verificado='rechazado',
        ):

            raise ConflictoReserva(
                'La reserva requiere revisión antes '
                'de liberar el inventario.'
            )

        _finalizar_rechazo(
            pago,
            PagoTransaccion.Estado.RECHAZADO,
            transbank_status,
            response_code,
        )

        return 'rechazado'

    # ==============================================
    # RESULTADO INCIERTO
    # ==============================================

    pago.estado = (
        PagoTransaccion.Estado.INDETERMINADO
    )

    pago.transbank_status = transbank_status[:24]
    pago.response_code = response_code

    pago.save(
        update_fields=[
            'estado',
            'transbank_status',
            'response_code',
            'updated',
        ]
    )

    logger.warning(
        'Pago pendiente de conciliación: pago_id=%s estado=%s',
        pago.pk,
        transbank_status,
    )

    return 'pendiente'


# ==================================================
# RETORNO DE WEBPAY
# ==================================================

@method_decorator(csrf_exempt, name='dispatch')
class RetornoWebpayAPIView(APIView):

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):

        return self._procesar(
            request.query_params
        )

    def post(self, request):

        return self._procesar(
            request.data
        )

    def _procesar(self, data):

        token = (
            data.get('token_ws')
            or data.get('TBK_TOKEN')
        )

        buy_order = data.get('TBK_ORDEN_COMPRA')
        session_id = data.get('TBK_ID_SESION')

        if token:

            pago = PagoTransaccion.objects.filter(
                token_ws=token
            ).select_related('orden').first()

        elif buy_order and session_id:

            pago = PagoTransaccion.objects.filter(
                buy_order=buy_order,
                session_id=session_id,
            ).select_related('orden').first()

        else:

            return _redirigir_estado_pago(
                '',
                'error',
            )

        if pago is None:

            return _redirigir_estado_pago(
                '',
                'error',
            )

        abortado = bool(
            data.get('TBK_TOKEN')
        )

        timeout_sin_token = (
            not token
            and bool(buy_order and session_id)
        )

        estado_previo = None

        try:

            with transaction.atomic():

                # Bloquear primero la orden.

                orden = Orden.objects.select_for_update().get(
                    pk=pago.orden_id
                )

                pago = PagoTransaccion.objects.select_for_update().get(
                    pk=pago.pk
                )

                # Verificar los identificadores recibidos,
                # cuando estén presentes.

                if buy_order and pago.buy_order != buy_order:

                    return _redirigir_resultado(
                        pago,
                        'error',
                    )

                if session_id and pago.session_id != session_id:

                    return _redirigir_resultado(
                        pago,
                        'error',
                    )

                # IDEMPOTENCIA:
                # No volver a procesar pagos finalizados.

                if pago.estado in ESTADOS_PAGO_FINALIZADO:

                    return _redirigir_resultado(
                        pago,
                        pago.estado.lower(),
                    )

                estado_previo = pago.estado

                if (
                    estado_previo == PagoTransaccion.Estado.CONFIRMANDO
                    and pago.updated >= (
                        timezone.now() - CREACION_TIMEOUT
                    )
                ):

                    return _redirigir_resultado(
                        pago,
                        'pendiente',
                    )

                if estado_previo == (
                    PagoTransaccion.Estado.CONFIRMANDO
                ):

                    estado_previo = (
                        PagoTransaccion.Estado.INDETERMINADO
                    )

                if pago.estado not in (
                    PagoTransaccion.Estado.INICIADO,
                    PagoTransaccion.Estado.CONFIRMANDO,
                    PagoTransaccion.Estado.INDETERMINADO,
                ):

                    return Response(
                        {
                            'detail': (
                                'El intento de pago no puede procesarse.'
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                # RF-30:
                # Utilizar el token almacenado en el backend.
                # El navegador no demuestra el resultado del pago.

                token_verificado = pago.token_ws

                if not token_verificado:

                    pago.estado = (
                        PagoTransaccion.Estado.INDETERMINADO
                    )

                    pago.save(
                        update_fields=['estado', 'updated']
                    )

                    return _redirigir_resultado(
                        pago,
                        'pendiente',
                    )

                pago.estado = (
                    PagoTransaccion.Estado.CONFIRMANDO
                )

                pago.save(
                    update_fields=['estado', 'updated']
                )

                intento_updated = pago.updated

        except (
            PagoTransaccion.DoesNotExist,
            Orden.DoesNotExist,
        ):

            return _redirigir_estado_pago(
                '',
                'error',
            )

        # ==================================================
        # CONSULTAR O CONFIRMAR CON WEBPAY
        # ==================================================

        try:

            # En cancelaciones, vencimientos y resultados
            # inciertos, consultar directamente a Transbank.

            if (
                abortado
                or timeout_sin_token
                or estado_previo == (
                    PagoTransaccion.Estado.INDETERMINADO
                )
            ):

                respuesta = consultar_transaccion_webpay(
                    token_verificado
                )

            else:

                respuesta = confirmar_transaccion_webpay(
                    token_verificado
                )

        except (
            WebpayGatewayError,
            WebpayConfigurationError,
        ):

            _marcar_conciliacion_pendiente(
                pago.pk,
                intento_updated,
            )

            logger.warning(
                'No se pudo confirmar Webpay para pago_id=%s.',
                pago.pk,
            )

            return _redirigir_resultado(
                pago,
                'pendiente',
            )

        # ==================================================
        # APLICAR RESULTADO VERIFICADO
        # ==================================================

        try:

            with transaction.atomic():

                orden = Orden.objects.select_for_update().get(
                    pk=pago.orden_id
                )

                pago = PagoTransaccion.objects.select_for_update().get(
                    pk=pago.pk
                )

                # Otra solicitud pudo finalizar el pago
                # mientras se consultaba a Transbank.

                if pago.estado in ESTADOS_PAGO_FINALIZADO:

                    return _redirigir_resultado(
                        pago,
                        pago.estado.lower(),
                    )

                if (
                    pago.estado != PagoTransaccion.Estado.CONFIRMANDO
                    or pago.updated != intento_updated
                ):

                    return _redirigir_resultado(
                        pago,
                        'pendiente',
                    )

                resultado = _resultado_transbank(
                    pago,
                    respuesta,
                )

        except (
            ConflictoReserva,
            StockInsuficiente,
            PyMongoError,
        ) as error:

            _marcar_conciliacion_pendiente(
                pago.pk,
                intento_updated,
            )

            logger.error(
                'No se pudo finalizar pago_id=%s: %s',
                pago.pk,
                type(error).__name__,
            )

            return _redirigir_resultado(
                pago,
                'pendiente',
            )

        pago.refresh_from_db()

        return _redirigir_resultado(
            pago,
            resultado,
        )

# ==================================================
# CONCILIACION AUTOMATICA DE PAGOS - RF-30
# ==================================================

def conciliar_pago_pendiente(pago_id):

    try:

        pago = PagoTransaccion.objects.get(pk=pago_id)

        with transaction.atomic():

            orden = Orden.objects.select_for_update().get(
                pk=pago.orden_id
            )

            pago = PagoTransaccion.objects.select_for_update().get(
                pk=pago_id
            )

            if pago.estado in ESTADOS_PAGO_FINALIZADO:

                return pago.estado.lower()

            if orden.estado != Orden.Estado.PENDIENTE:

                return 'pendiente'

            # No interrumpir una confirmacion en proceso.
            if (
                pago.estado == PagoTransaccion.Estado.CONFIRMANDO
                and pago.updated >= (
                    timezone.now() - CREACION_TIMEOUT
                )
            ):

                return 'pendiente'

            # Proteger intentos que todavia se estan creando.
            if (
                pago.estado == PagoTransaccion.Estado.CREANDO
                and pago.created >= (
                    timezone.now() - CREACION_TIMEOUT
                )
            ):

                return 'pendiente'

            # Sin token no podemos verificar el pago.
            if not pago.token_ws:

                pago.estado = (
                    PagoTransaccion.Estado.INDETERMINADO
                )

                pago.save(
                    update_fields=['estado', 'updated']
                )

                return 'pendiente'

            token_verificado = pago.token_ws

            pago.estado = (
                PagoTransaccion.Estado.CONFIRMANDO
            )

            pago.save(
                update_fields=['estado', 'updated']
            )

            intento_updated = pago.updated

    except (
        Orden.DoesNotExist,
        PagoTransaccion.DoesNotExist,
    ):

        return 'error'

    # Consultar Webpay fuera de la transaccion SQL.
    try:

        respuesta = consultar_transaccion_webpay(
            token_verificado
        )

    except (
        WebpayGatewayError,
        WebpayConfigurationError,
    ):

        _marcar_conciliacion_pendiente(
            pago_id,
            intento_updated,
        )

        logger.warning(
            'RF-30: No se pudo conciliar pago_id=%s',
            pago_id,
        )

        return 'pendiente'

    # Aplicar solamente resultados verificados.
    try:

        with transaction.atomic():

            orden = Orden.objects.select_for_update().get(
                pk=pago.orden_id
            )

            pago = PagoTransaccion.objects.select_for_update().get(
                pk=pago_id
            )

            # Evitar procesar dos veces el mismo pago.
            if pago.estado in ESTADOS_PAGO_FINALIZADO:

                return pago.estado.lower()

            if (
                pago.estado != PagoTransaccion.Estado.CONFIRMANDO
                or pago.updated != intento_updated
            ):

                return 'pendiente'

            resultado = _resultado_transbank(
                pago,
                respuesta,
            )

            return resultado

    except (
        ConflictoReserva,
        StockInsuficiente,
        PyMongoError,
        Orden.DoesNotExist,
        PagoTransaccion.DoesNotExist,
    ) as error:

        _marcar_conciliacion_pendiente(
            pago_id,
            intento_updated,
        )

        logger.error(
            'RF-30: Error conciliando pago_id=%s: %s',
            pago_id,
            type(error).__name__,
        )

        return 'pendiente'