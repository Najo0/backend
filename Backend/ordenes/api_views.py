
"""API de pedidos autenticada por sesión Django (CSRF obligatorio en escrituras)."""

import logging

from django.db import IntegrityError, transaction, connection
from django.shortcuts import get_object_or_404
from pymongo.errors import PyMongoError
from rest_framework import generics, serializers, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db.models import Q
from .models import Orden, PagoTransaccion
from .pagos_api import conciliar_pago_pendiente
from carrito.inventory import (
    liberar_reservas_orden,
    reservas_orden_validas,
    ConflictoReserva,
)

from .idempotency import (
    IdempotencyConflict,
    obtener_orden_idempotente,
    preparar_idempotencia,
)

from .serializers import (
    OrdenCrearSerializer,
    OrdenEstadoSerializer,
    OrdenSerializer,
    OrdenConciliacionSerializer,
)


logger = logging.getLogger('ordenes.errores')


# ==================================================
# VERIFICACION SEGURA DE CANCELACIONES - RF-30
# ==================================================

def verificar_cancelacion_segura(orden):
    """
    Comprueba que la orden no tenga intentos de pago
    que impidan liberar sus reservas.

    Las órdenes con intentos de pago requieren
    verificar o conciliar el resultado del pago.
    """

    if PagoTransaccion.objects.filter(
        orden=orden
    ).exists():

        raise ConflictoReserva(
            'La orden tiene intentos de pago que deben '
            'verificarse antes de liberar sus reservas.'
        )

    return True


def registrar_error_orden(
    request,
    accion,
    motivo,
    status_code,
    orden_id=None,
):

    usuario_id = getattr(
        getattr(request, 'user', None),
        'pk',
        None,
    ) or 'anonimo'

    mensaje = 'accion=%s orden_id=%s usuario=%s status=%s motivo=%s'

    datos = (
        accion,
        orden_id if orden_id is not None else '-',
        usuario_id,
        status_code,
        motivo,
    )

    # Evitar guardar logs en una transaccion fallida.
    if connection.needs_rollback:
        logging.getLogger(__name__).warning(mensaje, *datos)
    else:
        logger.warning(mensaje, *datos)


# Transiciones de estado de las órdenes.

TRANSICIONES = {
    Orden.Estado.PENDIENTE: {
        Orden.Estado.PROCESANDO,
        Orden.Estado.CANCELADO,
    },

    Orden.Estado.PROCESANDO: {
        Orden.Estado.ENVIADO,
        Orden.Estado.CANCELADO,
    },

    Orden.Estado.COMPLETADA: set(),

    Orden.Estado.ENVIADO: {
        Orden.Estado.ENTREGADO,
    },

    Orden.Estado.ENTREGADO: set(),

    Orden.Estado.CANCELADO: set(),
}


class OrdenPaginacion(PageNumberPagination):

    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


def ordenes_visibles(user):

    queryset = (
        Orden.objects
        .select_related('usuario')
        .prefetch_related('detalles', 'pagos')
    )

    if not user.is_staff:

        queryset = queryset.filter(usuario=user)

    return queryset


# ==================================================
# LISTAR Y CREAR ORDENES
# ==================================================

class OrdenesAPIView(APIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):

        queryset = ordenes_visibles(request.user)

        estado = request.query_params.get('estado')

        if estado is not None:

            if estado not in Orden.Estado.values:

                raise serializers.ValidationError({
                    'estado': 'Estado de orden no válido.'
                })

            queryset = queryset.filter(estado=estado)

        paginator = OrdenPaginacion()

        pagina = paginator.paginate_queryset(
            queryset,
            request,
            view=self,
        )

        data = OrdenSerializer(
            pagina,
            many=True,
        ).data

        return paginator.get_paginated_response(data)

    def post(self, request):

        try:

            idempotency_key, request_hash, existing = (
                preparar_idempotencia(request)
            )

        except ValueError as error:

            return Response(
                {'detail': str(error)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        except IdempotencyConflict:

            return Response(
                {
                    'detail': (
                        'Idempotency-Key ya fue usada '
                        'con datos diferentes.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        if existing:

            return Response(
                OrdenSerializer(existing).data,
                status=status.HTTP_200_OK,
            )

        serializer = OrdenCrearSerializer(
            data=request.data
        )

        if not serializer.is_valid():

            registrar_error_orden(
                request,
                'crear_orden',
                'validacion_fallida',
                status.HTTP_400_BAD_REQUEST,
            )

            raise serializers.ValidationError(
                serializer.errors
            )

        try:

            orden = serializer.save(
                usuario=request.user,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )

        except IntegrityError:

            try:

                existing = obtener_orden_idempotente(
                    request,
                    idempotency_key,
                    request_hash,
                )

            except IdempotencyConflict:

                return Response(
                    {
                        'detail': (
                            'Idempotency-Key ya fue usada '
                            'con datos diferentes.'
                        )
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            if existing:

                return Response(
                    OrdenSerializer(existing).data,
                    status=status.HTTP_200_OK,
                )

            raise

        except PyMongoError:

            return Response(
                {
                    'detail': (
                        'No se pudo actualizar el '
                        'inventario del catálogo.'
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            OrdenSerializer(orden).data,
            status=status.HTTP_201_CREATED,
        )


# ==================================================
# CONSULTAR DETALLE DE UNA ORDEN
# ==================================================

class OrdenDetalleAPIView(generics.RetrieveAPIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]
    serializer_class = OrdenSerializer

    def get_queryset(self):

        return ordenes_visibles(
            self.request.user
        )


# ==================================================
# CANCELACION DE ORDEN POR EL CLIENTE - RF-30
# ==================================================

class OrdenCancelarAPIView(APIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk):

        # Bloquear la orden durante la operación.
        orden = get_object_or_404(
            Orden.objects.select_for_update().filter(
                usuario=request.user
            ),
            pk=pk,
        )

        # El cliente solo puede cancelar
        # sus propias órdenes pendientes.
        if orden.estado != Orden.Estado.PENDIENTE:

            registrar_error_orden(
                request,
                'cancelar_orden',
                f'estado_no_pendiente:{orden.estado}',
                status.HTTP_400_BAD_REQUEST,
                orden_id=pk,
            )

            return Response(
                {
                    'detail': (
                        'Solo se pueden cancelar '
                        'órdenes pendientes.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:

            # Verificar que no existan intentos de pago.
            verificar_cancelacion_segura(orden)

            # Liberar las reservas sin descontar
            # unidades del stock físico.
            liberar_reservas_orden(
                orden,
                pago_descartado=True,
            )

        # Protección contra conflictos de inventario.
        except ConflictoReserva as error:

            transaction.set_rollback(True)

            registrar_error_orden(
                request,
                'cancelar_orden',
                str(error),
                status.HTTP_409_CONFLICT,
                orden_id=pk,
            )

            return Response(
                {'detail': str(error)},
                status=status.HTTP_409_CONFLICT,
            )

        # Protección contra fallos de MongoDB.
        except PyMongoError:

            transaction.set_rollback(True)

            registrar_error_orden(
                request,
                'cancelar_orden',
                'error_mongodb',
                status.HTTP_503_SERVICE_UNAVAILABLE,
                orden_id=pk,
            )

            return Response(
                {
                    'detail': (
                        'No se pudo liberar la '
                        'reserva de inventario.'
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        # Cambiar el estado únicamente cuando
        # la liberación no haya producido errores.
        orden.estado = Orden.Estado.CANCELADO

        orden.save(
            update_fields=['estado', 'updated']
        )

        return Response(
            OrdenSerializer(orden).data
        )


# ==================================================
# CAMBIO DE ESTADO POR EL ADMINISTRADOR
# ==================================================

class OrdenEstadoAPIView(APIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAdminUser]

    @transaction.atomic
    def patch(self, request, pk):

        serializer = OrdenEstadoSerializer(
            data=request.data
        )

        if not serializer.is_valid():

            registrar_error_orden(
                request,
                'cambiar_estado_orden',
                'payload_invalido',
                status.HTTP_400_BAD_REQUEST,
                orden_id=pk,
            )

            raise serializers.ValidationError(
                serializer.errors
            )

        # Bloquear la orden durante la modificación.
        orden = get_object_or_404(
            Orden.objects.select_for_update(),
            pk=pk,
        )

        nuevo_estado = (
            serializer.validated_data['estado']
        )

        # Validar la transición de estado.
        if nuevo_estado not in TRANSICIONES[orden.estado]:

            registrar_error_orden(
                request,
                'cambiar_estado_orden',
                (
                    f'transicion_invalida:'
                    f'{orden.estado}->{nuevo_estado}'
                ),
                status.HTTP_400_BAD_REQUEST,
                orden_id=pk,
            )

            return Response(
                {
                    'estado': (
                        f'No se permite pasar de '
                        f'{orden.estado} a {nuevo_estado}.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # RF-30: Si el administrador intenta cancelar,
        # primero debe verificarse y liberarse la reserva.
        if nuevo_estado == Orden.Estado.CANCELADO:

            try:

                # Verificar que no existan intentos de pago.
                verificar_cancelacion_segura(orden)

                # Liberar las reservas sin modificar
                # el stock físico de los productos.
                liberar_reservas_orden(
                    orden,
                    pago_descartado=True,
                )

            # Impedir la cancelación ante conflictos.
            except ConflictoReserva as error:

                transaction.set_rollback(True)

                registrar_error_orden(
                    request,
                    'cambiar_estado_orden',
                    str(error),
                    status.HTTP_409_CONFLICT,
                    orden_id=pk,
                )

                return Response(
                    {'detail': str(error)},
                    status=status.HTTP_409_CONFLICT,
                )

            # Impedir la cancelación si falla MongoDB.
            except PyMongoError:

                transaction.set_rollback(True)

                registrar_error_orden(
                    request,
                    'cambiar_estado_orden',
                    'error_mongodb',
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    orden_id=pk,
                )

                return Response(
                    {
                        'detail': (
                            'No se pudo liberar la '
                            'reserva de inventario.'
                        )
                    },
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

        # Guardar el estado solo si la operación
        # anterior se completó correctamente.
        orden.estado = nuevo_estado

        orden.save(
            update_fields=['estado', 'updated']
        )

        return Response(
            OrdenSerializer(orden).data
        )


# ==================================================
# CONCILIACION MANUAL POR EL ADMINISTRADOR
# ==================================================

class OrdenConciliarAPIView(APIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAdminUser]

    # SCRUM-86: Ver inconsistencias sin modificar la orden.
    def get(self, request, pk):

        orden = get_object_or_404(Orden, pk=pk)

        return Response(
            OrdenConciliacionSerializer(orden).data
        )

    def post(self, request, pk):

        orden = get_object_or_404(Orden, pk=pk)
        pago_id_solicitado = request.data.get('pago_id')

        if pago_id_solicitado is not None:
            pago = get_object_or_404(
                PagoTransaccion,
                pk=pago_id_solicitado,
                orden=orden,
            )
            pago_id = pago.pk

        else:
            pagos = orden.pagos.order_by('-created', '-pk')
            pago = pagos.first()

            if pago is None:
                registrar_error_orden(
                    request,
                    'conciliar_orden',
                    'sin_intentos_de_pago',
                    status.HTTP_409_CONFLICT,
                    orden_id=pk,
                )
                return Response(
                    {'detail': 'La orden no tiene intentos de pago para conciliar.'},
                    status=status.HTTP_409_CONFLICT,
                )

            # Verificar si existen varios intentos de pago.
            if pagos.count() > 1:
                registrar_error_orden(
                    request,
                    'conciliar_orden',
                    'intentos_de_pago_ambiguos',
                    status.HTTP_409_CONFLICT,
                    orden_id=pk,
                )
                return Response(
                    {'detail': 'Debe especificar el pago_id para conciliar.'},
                    status=status.HTTP_409_CONFLICT,
                )

            pago_id = pago.pk

        resultado = conciliar_pago_pendiente(pago_id)

        if resultado == 'error':

            registrar_error_orden(
                request,
                'conciliar_orden',
                'pago_no_disponible',
                status.HTTP_409_CONFLICT,
                orden_id=pk,
            )

            return Response(
                {
                    'detail': (
                        'No se pudo encontrar el pago '
                        'para completar la conciliación.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        orden.refresh_from_db()
        pago.refresh_from_db()

        # intento de mergear este set de lineas
        # SCRUM-86: Registrar conciliaciones pendientes en los logs.
        if resultado == 'pendiente':

            registrar_error_orden(
                request,
                'conciliar_orden',
                'conciliacion_pendiente',
                status.HTTP_202_ACCEPTED,
                orden_id=pk,
            )

        response_status = (
            status.HTTP_202_ACCEPTED
            if resultado == 'pendiente'
            else status.HTTP_200_OK
        )

        return Response(
            {
                'orden_id': orden.pk,
                'estado_orden': orden.estado,
                'pago_id': pago.pk,
                'estado_pago': pago.estado,
                'resultado': resultado,
            },
            status=response_status,
        )


class OrdenIncidentesAPIView(APIView):

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        ordenes = (
            Orden.objects.select_related('usuario')
            .prefetch_related('pagos')
            .filter(
                Q(
                    pagos__estado__in=[
                        PagoTransaccion.Estado.CREANDO,
                        PagoTransaccion.Estado.CONFIRMANDO,
                        PagoTransaccion.Estado.INDETERMINADO,
                        PagoTransaccion.Estado.RECHAZADO,
                        PagoTransaccion.Estado.ANULADO,
                        PagoTransaccion.Estado.EXPIRADO,
                        PagoTransaccion.Estado.ERROR,
                    ]
                )
                | Q(estado=Orden.Estado.PENDIENTE, pagos__isnull=True)
            )
            .distinct()
            .order_by('-created', '-id')
        )

        incidentes = []
        for orden in ordenes:
            ultimo_pago = orden.pagos.order_by('-created', '-pk').first()

            try:
                reservas_ok = reservas_orden_validas(orden, permitir_vencidas=True)
                estado_inventario = (
                    'vigente_o_recuperable' if reservas_ok else 'sin_reserva_o_revisar'
                )
            except PyMongoError:
                estado_inventario = 'error_inventario'

            incidentes.append({
                'orden_id': orden.pk,
                'usuario_id': orden.usuario_id,
                'estado_orden': orden.estado,
                'pago_id': ultimo_pago.pk if ultimo_pago else None,
                'estado_pago': ultimo_pago.estado if ultimo_pago else 'SIN_PAGO',
                'estado_inventario': estado_inventario,
                'total': orden.total,
                'moneda': orden.moneda,
            })

        return Response(
            {'count': len(incidentes), 'results': incidentes},
            status=status.HTTP_200_OK,
        )