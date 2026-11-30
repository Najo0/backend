"""Vista previa y confirmación: operaciones con sesión Django y protección CSRF."""
from django.db import IntegrityError, transaction
from pymongo.errors import PyMongoError
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from carrito.inventory import expirar_reservas_vencidas
from carrito.models import CarritoUsuario
from ordenes.idempotency import (
    IdempotencyConflict,
    obtener_orden_idempotente,
    preparar_idempotencia,
)
from ordenes.serializers import OrdenSerializer
from .serializers import ConfirmarCheckoutSerializer,ItemsCheckoutSerializer,cotizar_items_mixtos


class EsClienteActivo(BasePermission):
    message = 'Solo un cliente activo puede iniciar el checkout.'

    def has_permission(self, request, view):
        usuario = request.user
        return bool(
            usuario
            and usuario.is_authenticated
            and usuario.is_active
            and not usuario.is_staff
        )


class CheckoutVistaPreviaAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated, EsClienteActivo]

    def post(self, request):
        serializer = ItemsCheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        incluye_mongo = any(
            item['tipo'] == 'mongo'
            for item in serializer.validated_data['items']
        )
        expirar_reservas_vencidas(include_mongo=incluye_mongo)
        lineas, total = cotizar_items_mixtos(
            serializer.validated_data['items']
        )

        return Response({
            'moneda': lineas[0]['moneda'],
            'subtotal_productos': total,
            'items': [
                {
                    'tipo': linea['tipo'],
                    'producto_id': (
                        linea['producto_id']
                        if linea['tipo'] == 'sql'
                        else linea['producto_mongo_id']
                    ),
                    'nombre_producto': linea['nombre_producto'],
                    'precio_unitario': linea['precio_unitario'],
                    'moneda': linea['moneda'],
                    'cantidad': linea['cantidad'],
                    'subtotal': linea['subtotal'],
                }
                for linea in lineas
            ],
            'aviso': (
                'Cotización informativa. No crea órdenes ni reserva inventario. '
                'Los precios se verifican nuevamente al confirmar.'
            ),
        })

class CheckoutConfirmarAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated, EsClienteActivo]

    @transaction.atomic
    def post(self, request):
        try:
            idempotency_key, request_hash, existing = preparar_idempotencia(request)
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        except IdempotencyConflict:
            return Response(
                {'detail': 'Idempotency-Key ya fue usada con datos diferentes.'},
                status=status.HTTP_409_CONFLICT,
            )
        if existing:
            return Response(OrdenSerializer(existing).data, status=status.HTTP_200_OK)

        serializer = ConfirmarCheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            orden = serializer.save(
                usuario=request.user,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            CarritoUsuario.objects.filter(usuario=request.user).update(items={})
            request.session['carrito'] = {}
            request.session.modified = True
            return Response(OrdenSerializer(orden).data, status=status.HTTP_201_CREATED)
        except IntegrityError:
            try:
                existing = obtener_orden_idempotente(
                    request, idempotency_key, request_hash
                )
            except IdempotencyConflict:
                return Response(
                    {'detail': 'Idempotency-Key ya fue usada con datos diferentes.'},
                    status=status.HTTP_409_CONFLICT,
                )
            if existing:
                return Response(OrdenSerializer(existing).data, status=status.HTTP_200_OK)
            raise
        except PyMongoError:
            transaction.set_rollback(True)
            return Response(
                {'detail': 'No se pudo actualizar el inventario del catálogo.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
