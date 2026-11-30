
from django.contrib import admin, messages

from .models import CorreoCompra, DetalleOrden, Orden
from .order_emails import reintentar_correo_compra


class DetalleOrdenInline(admin.TabularInline):

    model = DetalleOrden

    extra = 0

    can_delete = False

    fields = (
        'producto',
        'nombre_producto',
        'precio_unitario',
        'cantidad',
        'subtotal',
    )

    readonly_fields = fields

    def has_add_permission(self, request, obj=None):

        return False


@admin.register(Orden)
class OrdenAdmin(admin.ModelAdmin):

    list_display = (
        'id',
        'usuario',
        'estado',
        'total',
        'moneda',
        'created',
    )

    list_filter = (
        'estado',
        'tipo_entrega',
        'created',
    )

    search_fields = (
        '=id',
        'usuario__username',
    )

    readonly_fields = (
        'usuario',
        'estado',
        'total',
        'moneda',
        'tipo_entrega',
        'nombre_receptor',
        'telefono_contacto',
        'direccion_entrega',
        'comuna_entrega',
        'created',
        'updated',
    )

    fields = (
        'usuario',
        'estado',
        'total',
        'moneda',
        'tipo_entrega',
        'nombre_receptor',
        'telefono_contacto',
        'direccion_entrega',
        'comuna_entrega',
        'created',
        'updated',
    )

    inlines = [DetalleOrdenInline]

    actions = None

    def has_add_permission(self, request):

        # Las órdenes deben crearse desde la API.
        return False

    def has_delete_permission(self, request, obj=None):

        # Conservar el historial de pedidos.
        return False

    def has_change_permission(self, request, obj=None):

        # Los cambios de estado deben realizarse
        # mediante la API protegida.
        return False


@admin.register(CorreoCompra)
class CorreoCompraAdmin(admin.ModelAdmin):
    actions = ('reintentar_correos',)
    list_display = (
        'id',
        'orden',
        'tipo_destinatario',
        'destinatario',
        'estado',
        'intentos',
        'ultimo_intento',
        'error_resumido',
        'enviado',
    )
    list_filter = ('estado', 'tipo_destinatario', 'creado', 'ultimo_intento')
    search_fields = ('=orden__id', 'destinatario', 'error')
    readonly_fields = (
        'orden',
        'tipo_destinatario',
        'destinatario',
        'asunto',
        'cuerpo',
        'estado',
        'intentos',
        'error',
        'ultimo_intento',
        'creado',
        'actualizado',
        'enviado',
    )

    def has_add_permission(self, request):
        return False

    def has_module_permission(self, request):
        return request.user.is_staff

    def has_view_permission(self, request, obj=None):
        return request.user.is_staff

    def has_change_permission(self, request, obj=None):
        return request.user.is_staff

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Último error')
    def error_resumido(self, obj):
        return obj.error[:100]

    @admin.action(description='Reintentar correos fallidos o inciertos')
    def reintentar_correos(self, request, queryset):
        reintentados = sum(
            reintentar_correo_compra(correo.pk)
            for correo in queryset
        )
        if reintentados:
            self.message_user(
                request,
                f'Se programó el reintento de {reintentados} correo(s). '
                'Los envíos inciertos pueden producir duplicados.',
                messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                'No se reintentó ningún correo. Solo se pueden reintentar '
                'envíos fallidos, inciertos o bloqueados por más del tiempo '
                'límite de envío.',
                messages.WARNING,
            )
