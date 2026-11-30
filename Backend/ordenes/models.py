"""Órdenes y líneas de compra. Los precios quedan congelados al crear el pedido."""
from django.conf import settings
from django.db import models


class Orden(models.Model):
    class TipoEntrega(models.TextChoices):
        SIN_ESPECIFICAR = 'sin_especificar', 'Sin especificar'
        RETIRO = 'retiro', 'Retiro'
        DESPACHO = 'despacho', 'Despacho'

    class Estado(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente'
        PROCESANDO = 'procesando', 'Procesando'
        COMPLETADA = 'completada', 'Completada'
        ENVIADO = 'enviado', 'Enviado'
        ENTREGADO = 'entregado', 'Entregado'
        CANCELADO = 'cancelado', 'Cancelado'

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='ordenes'
    )
    estado = models.CharField(
        max_length=20, choices=Estado.choices, default=Estado.PENDIENTE
    )
    total = models.PositiveBigIntegerField(default=0)
    moneda = models.CharField(max_length=3, default='CLP')
    # Órdenes creadas antes del checkout conservan entrega sin especificar.
    tipo_entrega = models.CharField(
        max_length=16, choices=TipoEntrega.choices, default=TipoEntrega.SIN_ESPECIFICAR
    )
    nombre_receptor = models.CharField(max_length=120, blank=True)
    telefono_contacto = models.CharField(max_length=30, blank=True)
    direccion_entrega = models.CharField(max_length=255, blank=True)
    comuna_entrega = models.CharField(max_length=100, blank=True)
    idempotency_key = models.CharField(max_length=128, null=True, blank=True)
    request_hash = models.CharField(max_length=64, blank=True, default='')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created', '-id']
        verbose_name = 'Orden'
        verbose_name_plural = 'Órdenes'
        constraints = [
            models.UniqueConstraint(
                fields=['usuario', 'idempotency_key'],
                condition=models.Q(idempotency_key__isnull=False),
                name='orden_usuario_idempotency_unico',
            ),
        ]

    def __str__(self):
        return f'Orden #{self.pk} ({self.get_estado_display()})'


class PagoTransaccion(models.Model):
    class Estado(models.TextChoices):
        CREANDO = 'CREANDO', 'Creando'
        INICIADO = 'INICIADO', 'Iniciado'
        CONFIRMANDO = 'CONFIRMANDO', 'Confirmando'
        INDETERMINADO = 'INDETERMINADO', 'Indeterminado'
        APROBADO = 'APROBADO', 'Aprobado'
        RECHAZADO = 'RECHAZADO', 'Rechazado'
        ANULADO = 'ANULADO', 'Anulado'
        EXPIRADO = 'EXPIRADO', 'Expirado'
        ERROR = 'ERROR', 'Error'

    orden = models.ForeignKey(
        Orden,
        on_delete=models.PROTECT,
        related_name='pagos',
    )
    idempotency_key = models.CharField(max_length=128)
    buy_order = models.CharField(max_length=26, unique=True)
    session_id = models.CharField(max_length=61)
    monto = models.PositiveBigIntegerField()
    moneda = models.CharField(max_length=3)
    estado = models.CharField(
        max_length=13,
        choices=Estado.choices,
        default=Estado.CREANDO,
    )
    token_ws = models.CharField(max_length=64, blank=True)
    url = models.URLField(max_length=255, blank=True)
    transbank_status = models.CharField(max_length=24, blank=True)
    response_code = models.IntegerField(null=True, blank=True)
    finalized_at = models.DateTimeField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['orden', 'idempotency_key'],
                name='pago_orden_idempotency_unico',
            ),
            models.UniqueConstraint(
                fields=['orden'],
                condition=models.Q(
                    estado__in=[
                        'CREANDO',
                        'INICIADO',
                        'CONFIRMANDO',
                        'INDETERMINADO',
                    ]
                ),
                name='pago_orden_intento_activo_unico',
            ),
            models.CheckConstraint(
                condition=models.Q(monto__gt=0),
                name='pago_monto_positivo',
            ),
        ]

    def __str__(self):
        return f'Pago orden #{self.orden_id} ({self.estado})'


class CorreoCompra(models.Model):
    class TipoDestinatario(models.TextChoices):
        CLIENTE = 'cliente', 'Cliente'
        ADMINISTRADOR = 'administrador', 'Administrador'

    class Estado(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente'
        ENVIANDO = 'enviando', 'Enviando'
        ENVIADO = 'enviado', 'Enviado'
        FALLIDO = 'fallido', 'Fallido'
        INCIERTO = 'incierto', 'Resultado incierto'

    orden = models.ForeignKey(
        Orden,
        on_delete=models.PROTECT,
        related_name='correos_compra',
    )
    tipo_destinatario = models.CharField(
        max_length=16,
        choices=TipoDestinatario.choices,
    )
    destinatario = models.EmailField(blank=True)
    asunto = models.CharField(max_length=255)
    cuerpo = models.TextField()
    estado = models.CharField(
        max_length=10,
        choices=Estado.choices,
        default=Estado.PENDIENTE,
    )
    intentos = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    ultimo_intento = models.DateTimeField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)
    enviado = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['creado', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['orden', 'tipo_destinatario'],
                name='correo_compra_orden_destinatario_unico',
            ),
        ]

    def __str__(self):
        return f'Correo {self.tipo_destinatario} de orden #{self.orden_id}'


class DetalleOrden(models.Model):
    orden = models.ForeignKey(Orden, on_delete=models.CASCADE, related_name='detalles')
    producto = models.ForeignKey(
        'productos.Producto', on_delete=models.PROTECT, related_name='detalles_orden'
    )
    nombre_producto = models.CharField(max_length=100)
    precio_unitario = models.PositiveIntegerField()  # Precio en el momento de la compra.
    cantidad = models.PositiveIntegerField()
    subtotal = models.PositiveBigIntegerField()

    class Meta:
        ordering = ['id']
        verbose_name = 'Detalle de orden'
        verbose_name_plural = 'Detalles de órdenes'
        constraints = [
            models.UniqueConstraint(fields=['orden', 'producto'], name='orden_producto_unico'),
            models.CheckConstraint(condition=models.Q(cantidad__gt=0), name='detalle_cantidad_positiva'),
        ]

    def __str__(self):
        return f'{self.cantidad} × {self.nombre_producto} (orden #{self.orden_id})'


class DetalleOrdenMongo(models.Model):
    """Detalle de una orden correspondiente a un producto de MongoDB."""

    orden = models.ForeignKey(
        Orden,
        on_delete=models.CASCADE,
        related_name='detalles_mongo'
    )

    producto_mongo_id = models.CharField(max_length=24)

    nombre_producto = models.CharField(max_length=100)

    precio_unitario = models.PositiveIntegerField()

    cantidad = models.PositiveIntegerField()

    subtotal = models.PositiveBigIntegerField()

    class Meta:
        ordering = ['id']
        verbose_name = 'Detalle de orden MongoDB'
        verbose_name_plural = 'Detalles de órdenes MongoDB'

        constraints = [
            models.UniqueConstraint(
                fields=['orden', 'producto_mongo_id'],
                name='orden_producto_mongo_unico'
            ),
            models.CheckConstraint(
                condition=models.Q(cantidad__gt=0),
                name='detalle_mongo_cantidad_positiva'
            ),
        ]

    def __str__(self):
        return f'{self.cantidad} × {self.nombre_producto} (orden #{self.orden_id})'