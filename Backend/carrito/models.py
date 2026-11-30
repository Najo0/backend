from django.db import models
from django.conf import settings
from django.db.models import Q


class CarritoUsuario(models.Model):
    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='carrito_persistente',
    )
    items = models.JSONField(default=dict, blank=True)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Carrito de {self.usuario}'


class ReservaStock(models.Model):
    class Estado(models.TextChoices):
        ACTIVA = 'activa', 'Activa'
        LIBERADA = 'liberada', 'Liberada'
        VENCIDA = 'vencida', 'Vencida'
        CONFIRMADA = 'confirmada', 'Confirmada'

    propietario = models.CharField(max_length=100)
    tipo = models.CharField(max_length=5, choices=[('sql', 'SQL'), ('mongo', 'MongoDB')])
    producto_id = models.CharField(max_length=24)
    orden = models.ForeignKey(
        'ordenes.Orden',
        on_delete=models.CASCADE,
        related_name='reservas_stock',
        null=True,
        blank=True,
    )
    cantidad = models.PositiveIntegerField()
    vence_en = models.DateTimeField()
    estado = models.CharField(
        max_length=12, choices=Estado.choices, default=Estado.ACTIVA
    )
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['propietario', 'tipo', 'producto_id'],
                name='reserva_stock_propietario_producto_unico',
            ),
            models.UniqueConstraint(
                fields=['orden', 'tipo', 'producto_id'],
                condition=Q(orden__isnull=False),
                name='reserva_stock_orden_producto_unico',
            ),
            models.CheckConstraint(
                condition=models.Q(cantidad__gt=0),
                name='reserva_stock_cantidad_positiva',
            ),
        ]
        indexes = [
            models.Index(fields=['estado', 'vence_en'], name='reserva_stock_vencimiento_idx'),
        ]


class MovimientoInventario(models.Model):
    class Catalogo(models.TextChoices):
        SQL = 'sql', 'SQL'
        MONGO = 'mongo', 'MongoDB'

    class Tipo(models.TextChoices):
        VENTA = 'venta', 'Venta'

    orden = models.ForeignKey(
        'ordenes.Orden',
        on_delete=models.PROTECT,
        related_name='movimientos_inventario',
    )
    catalogo = models.CharField(max_length=5, choices=Catalogo.choices)
    producto_id = models.CharField(max_length=24)
    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    cantidad = models.PositiveIntegerField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['orden', 'catalogo', 'producto_id', 'tipo'],
                name='mov_inv_orden_catalogo_producto_tipo_unico',
            ),
            models.CheckConstraint(
                condition=models.Q(cantidad__gt=0),
                name='mov_inv_cantidad_positiva',
            ),
        ]
