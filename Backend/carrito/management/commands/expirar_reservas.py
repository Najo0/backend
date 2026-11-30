
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from pymongo.errors import PyMongoError

from carrito.inventory import (
    ConflictoReserva,
    expirar_reservas_vencidas,
    liberar_reservas_orden,
)

from carrito.models import ReservaStock

from ordenes.models import Orden, PagoTransaccion

from ordenes.pagos_api import conciliar_pago_pendiente

from productos.mongo import inventory_reservations_collection


class Command(BaseCommand):

    help = (
        'Procesa reservas vencidas SQL y MongoDB '
        'verificando el estado de los pagos.'
    )

    def handle(self, *args, **options):

        ahora = timezone.now()

        liberadas = 0
        aprobadas = 0
        rechazadas = 0
        pendientes = 0
        errores = 0

        # ==========================================
        # PROCESAR RESERVAS SQL SIN PAGO
        # ==========================================

        cantidad_sql = expirar_reservas_vencidas()

        liberadas += cantidad_sql

        self.stdout.write(
            self.style.SUCCESS(
                f'Ordenes SQL vencidas: {cantidad_sql}'
            )
        )

        # ==========================================
        # BUSCAR RESERVAS VENCIDAS
        # ==========================================

        candidatos = set(
            ReservaStock.objects.filter(
                estado=ReservaStock.Estado.ACTIVA,
                vence_en__lte=ahora,
                orden__isnull=False,
            ).values_list(
                'orden_id',
                flat=True,
            )
        )

        try:

            reservas_mongo = (
                inventory_reservations_collection.find(
                    {
                        'status': 'active',
                        'expires_at': {
                            '$lte': ahora
                        },
                    },
                    {
                        'order_id': 1
                    },
                )
            )

            for reserva in reservas_mongo:

                orden_id = reserva.get('order_id')

                if (
                    isinstance(orden_id, int)
                    and not isinstance(orden_id, bool)
                ):

                    candidatos.add(orden_id)

        except PyMongoError:

            errores += 1

            self.stdout.write(
                self.style.ERROR(
                    'No se pudieron consultar las reservas MongoDB.'
                )
            )

        # ==========================================
        # PROCESAR CADA ORDEN
        # ==========================================

        for orden_id in sorted(candidatos):

            try:

                resultado, pago_id = (
                    self.procesar_orden(
                        orden_id,
                        ahora,
                    )
                )

                # Consultar Webpay fuera de la
                # transaccion de inventario.
                if resultado == 'conciliar':

                    resultado = conciliar_pago_pendiente(
                        pago_id
                    )

                if resultado == 'liberada':

                    liberadas += 1

                    self.stdout.write(
                        self.style.SUCCESS(
                            f'Orden {orden_id}: RESERVA LIBERADA'
                        )
                    )

                elif resultado == 'aprobado':

                    aprobadas += 1

                    self.stdout.write(
                        self.style.SUCCESS(
                            f'Orden {orden_id}: PAGO APROBADO'
                        )
                    )

                elif resultado in (
                    'rechazado',
                    'anulado',
                    'expirado',
                ):

                    rechazadas += 1

                    self.stdout.write(
                        self.style.SUCCESS(
                            f'Orden {orden_id}: PAGO {resultado.upper()}'
                        )
                    )

                elif resultado == 'pendiente':

                    pendientes += 1

                    self.stdout.write(
                        self.style.WARNING(
                            f'Orden {orden_id}: REQUIERE CONCILIACION'
                        )
                    )

                elif resultado == 'error':

                    errores += 1

            except (
                ConflictoReserva,
                PyMongoError,
            ) as error:

                errores += 1

                self.stdout.write(
                    self.style.ERROR(
                        f'Orden {orden_id}: {error}'
                    )
                )

        # ==========================================
        # RESUMEN FINAL
        # ==========================================

        self.stdout.write(
            '\n=========================================='
        )

        self.stdout.write(
            'RESULTADO RF-30 - LIBERACION DE RESERVAS'
        )

        self.stdout.write(
            '=========================================='
        )

        self.stdout.write(
            f'Ordenes vencidas sin pago: {liberadas}'
        )

        self.stdout.write(
            f'Pagos aprobados conciliados: {aprobadas}'
        )

        self.stdout.write(
            f'Pagos descartados conciliados: {rechazadas}'
        )

        self.stdout.write(
            f'Ordenes pendientes de conciliacion: {pendientes}'
        )

        self.stdout.write(
            f'Errores detectados: {errores}'
        )

        self.stdout.write(
            '=========================================='
        )

    # ==============================================
    # PROCESAMIENTO SEGURO DE UNA ORDEN
    # ==============================================

    @transaction.atomic
    def procesar_orden(self, orden_id, ahora):

        orden = Orden.objects.select_for_update().filter(
            pk=orden_id,
        ).first()

        if orden is None:

            return 'omitida', None

        if orden.estado != Orden.Estado.PENDIENTE:

            return 'omitida', None

        # Proteger reservas confirmadas.
        if ReservaStock.objects.filter(
            orden=orden,
            estado=ReservaStock.Estado.CONFIRMADA,
        ).exists():

            return 'pendiente', None

        # Comprobar que no existan reservas SQL vigentes.
        if ReservaStock.objects.filter(
            orden=orden,
            estado=ReservaStock.Estado.ACTIVA,
            vence_en__gt=ahora,
        ).exists():

            return 'omitida', None

        # Verificar reservas MongoDB.
        if orden.detalles_mongo.exists():

            if not orden.idempotency_key:

                return 'pendiente', None

            reserva_id = (
                f'{orden.usuario_id}:'
                f'{orden.idempotency_key}'
            )

            reserva = (
                inventory_reservations_collection.find_one(
                    {
                        '_id': reserva_id,
                        'order_id': orden.pk,
                        'user_id': orden.usuario_id,
                    }
                )
            )

            if reserva is None:

                return 'pendiente', None

            if reserva.get('status') != 'active':

                return 'pendiente', None

            # Confirmar que realmente haya vencido.
            reserva_vencida = (
                inventory_reservations_collection.find_one(
                    {
                        '_id': reserva_id,
                        'status': 'active',
                        'expires_at': {
                            '$lte': ahora
                        },
                    }
                )
            )

            if reserva_vencida is None:

                return 'omitida', None

        else:

            # Confirmar vencimiento para ordenes SQL.
            if not ReservaStock.objects.filter(
                orden=orden,
                estado=ReservaStock.Estado.ACTIVA,
                vence_en__lte=ahora,
            ).exists():

                return 'omitida', None

        # ==========================================
        # VERIFICAR INTENTOS DE PAGO
        # ==========================================

        pagos = list(
            PagoTransaccion.objects.select_for_update()
            .filter(orden=orden)
            .order_by('-created', '-pk')
        )

        # Un pago aprobado nunca permite liberar.
        for pago in pagos:

            if pago.estado == PagoTransaccion.Estado.APROBADO:

                return 'pendiente', None

        # Si existe un intento, consultar Webpay.
        if pagos:

            if len(pagos) != 1:

                return 'pendiente', None

            pago = pagos[0]

            if pago.estado in (
                PagoTransaccion.Estado.RECHAZADO,
                PagoTransaccion.Estado.ANULADO,
                PagoTransaccion.Estado.EXPIRADO,
            ):

                # Estado inconsistente: el pago figura
                # finalizado, pero la orden sigue pendiente.
                return 'pendiente', None

            return 'conciliar', pago.pk

        # ==========================================
        # ORDEN VENCIDA SIN INTENTOS DE PAGO
        # ==========================================

        liberar_reservas_orden(
            orden,
            estado=ReservaStock.Estado.VENCIDA,
            pago_descartado=True,
        )

        orden.estado = Orden.Estado.CANCELADO

        orden.save(
            update_fields=['estado', 'updated']
        )

        return 'liberada', None
