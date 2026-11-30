# ReneGados — Implementación de órdenes (backend)

## Alcance

Esta implementación añade la aplicación Django `ordenes` y su API REST.
Reutiliza `registration`/usuarios y `productos.Producto`. Incluye el inicio de
pagos Webpay Plus en sandbox; la confirmación del pago y la interfaz React quedan
fuera de este flujo.

- Una orden pertenece a un usuario autenticado.
- Contiene de 1 a 50 productos distintos; cantidad de 1 a 100 por producto.
- El backend consulta productos activos y categorías activas. **No recibe precios del cliente**.
- Los precios, nombres de producto, subtotales y total se almacenan al crear la orden.
  Cambiar el precio del catálogo no cambia las órdenes existentes.
- Una orden comienza `pendiente` y reserva el inventario disponible por 15 minutos sin descontar el stock físico. Un usuario puede cancelarla mientras esté pendiente y antes de iniciar un pago; la cancelación libera la reserva.
- El inicio de un pago Webpay Plus requiere reservas vigentes y no confirma ni marca la orden como pagada.
- Un administrador (`is_staff`) ve todas las órdenes y puede cambiar su estado
  según las transiciones permitidas.
- No se ofrecen métodos para eliminar o editar directamente órdenes ni sus detalles.

## Rutas

| Método | Ruta | Acceso | Función |
| --- | --- | --- | --- |
| `GET` | `/api/ordenes/` | Usuario autenticado | Historial propio (admin: todas) |
| `POST` | `/api/ordenes/` | Usuario autenticado + CSRF | Crear orden |
| `POST` | `/api/ordenes/<id>/pago/iniciar/` | Dueño + CSRF + `Idempotency-Key` | Iniciar Webpay Plus sandbox |
| `POST` | `/api/ordenes/<id>/pago/demo/` | Dueño + CSRF (solo desarrollo) | Simular pago y completar la orden |
| `GET` | `/api/ordenes/<id>/` | Dueño o admin | Ver detalle |
| `POST` | `/api/ordenes/<id>/cancelar/` | Dueño + CSRF | Cancelar pendiente |
| `PATCH` | `/api/ordenes/<id>/estado/` | Admin + CSRF | Cambiar estado |

`GET /api/ordenes/` entrega paginación DRF `count`, `next`, `previous`, `results`;
acepta `?page=1`, `?page_size=10` (máximo 100) y `?estado=pendiente`.
Cada orden incluye `estado_pago`; por ejemplo, `pagado` para un pago aprobado o
una orden completada en el flujo de demostración.

### Solicitud de compra

`POST /api/ordenes/` requiere el encabezado `Idempotency-Key` (1–128 caracteres) además del JSON:

```http
Idempotency-Key: <clave única para este intento de compra>
```

```json
{
  "items": [
    {"producto_id": 1, "cantidad": 2},
    {"producto_id": 3, "cantidad": 1}
  ]
}
```

**El usuario se toma de la sesión.** No enviar `usuario_id`, `total`, `precio_unitario` o
`estado` como atributos de compra: el servidor los determina. Se rechazan
productos inexistentes o inactivos, precios inválidos, cantidades fuera del rango
permitido y productos repetidos. Todos los cambios de la creación se hacen en una
transacción SQL (si una línea falla, no se guarda una orden parcial). El servidor
reserva todas las líneas para la orden pendiente. El stock SQL físico no se
descuenta al reservar; las unidades activas se descuentan del stock disponible.
La reserva MongoDB incrementa `stock_reservado` de forma atómica sin modificar
`stock_fisico`. Si alguna línea no tiene disponibilidad, se rechaza toda la orden.
Repetir la misma clave y payload devuelve la orden existente (`200`); repetir la
clave con un payload diferente devuelve `409`.

### Inicio y retorno del pago sandbox

`POST /api/ordenes/<id>/pago/iniciar/` usa el monto y moneda almacenados por el
backend, solo admite CLP y requiere que todas las reservas estén activas y no
vencidas. Requiere `Idempotency-Key`; la misma clave devuelve el intento
existente, y la orden no admite más de un intento activo. La respuesta contiene
`url` y `token` para enviar `token_ws` al formulario Webpay. Al regresar, el
backend confirma o consulta la transacción, valida el monto y los identificadores
de orden/sesión, y consolida inventario solo si el pago fue autorizado. Un
rechazo, cancelación o timeout libera reservas y cancela la orden. Los resultados
inciertos permanecen activos para conciliación y no deben reintentarse con una
clave nueva. La configuración y el flujo de retorno están en
[CHECKOUT_API.md](./CHECKOUT_API.md).

En desarrollo (`DJANGO_DEBUG=true` y `TRANSBANK_WEBPAY_ENVIRONMENT=integration`),
`POST /api/ordenes/<id>/pago/demo/` ofrece un pago simulado: no cobra ni redirige
a un banco, pero confirma las reservas y cambia la orden pendiente a
`completada`. La ruta no está disponible fuera de ese modo.

Respuesta `201 Created` (precios ficticios de ejemplo):

```json
{
  "id": 8,
  "usuario_id": 3,
  "estado": "pendiente",
  "total": 27500,
  "created": "2026-11-17T15:00:00-03:00",
  "updated": "2026-11-17T15:00:00-03:00",
  "detalles": [
    {"producto_id": 1, "nombre_producto": "Figura 3D", "precio_unitario": 12000, "cantidad": 2, "subtotal": 24000},
    {"producto_id": 3, "nombre_producto": "Llavero", "precio_unitario": 3500, "cantidad": 1, "subtotal": 3500}
  ]
}
```

### Cambio de estado por administrador

`PATCH /api/ordenes/<id>/estado/`:

```json
{"estado": "procesando"}
```

Flujo permitido:

```text
pendiente -> procesando -> enviado -> entregado
    |             |
    v             v
 cancelado     cancelado
```

Los estados `cancelado` y `entregado` son finales. El cliente solo puede usar
`POST /cancelar/` mientras la orden esté pendiente y no tenga un pago iniciado.
Un staff puede cancelar desde `pendiente` o `procesando` con el endpoint de estado
si no hay pago iniciado. Cancelar libera las reservas.
Las reservas vencen a los 15 minutos y el comando `python manage.py expirar_reservas`
las libera y cancela las órdenes pendientes asociadas; configura un job periódico
(por ejemplo, cada minuto).

### Panel de correos fallidos (RF-37)

En `/admin/ordenes/correocompra/`, los usuarios administradores autorizados
pueden consultar los correos de cliente y administrador, filtrar por estado,
destinatario o tipo, y ver orden, intentos, último intento y error. Los estados
son `pendiente`, `enviando`, `enviado`, `fallido` y `incierto`. Selecciona
notificaciones `fallido` o `incierto` y ejecuta la acción
“Reintentar correos fallidos o inciertos”; se actualiza el mismo registro.
Un envío `enviado` no se reenvía automáticamente ni puede ser reintentado desde
la acción.

SMTP no ofrece idempotencia de entrega. Un resultado `incierto` puede significar
que el proveedor aceptó el mensaje antes de perderse la respuesta; el reintento
manual puede duplicarlo. Revisa los registros del proveedor antes de reintentar
un envío incierto. Consulta también [CHECKOUT_API.md](./CHECKOUT_API.md) para el
detalle de estados y configuración del correo.

Las reservas de productos Mongo usan transacciones multidocumento, por lo que
MongoDB debe ejecutarse como replica set. No se permite continuar con una reserva
parcial si el servidor no soporta transacciones.

## Preparación / migraciones (Windows CMD)

Desde `D:\dwebs01BackReneGados\Backend`:

```cmd
.venv\Scripts\activate.bat
set "DJANGO_DB_ENGINE=sqlite"
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate
python manage.py test ordenes.test_api
python manage.py test
python manage.py runserver
```

**Si usas PostgreSQL**, no configures SQLite: asegúrate de usar la base correcta.
Antes de migrar una base compartida, respáldala y coordina con el equipo.
Los tests de Django crean una base de datos de prueba; en PostgreSQL puede requerir
permisos para crearla y eliminarla.

Requiere Django y Django REST Framework ya instalados en el entorno del proyecto.
No se incluye ni modifica `.venv`, `.env` ni `local_dev.sqlite3`.

## Ejemplo desde el frontend React

La API usa sesiones Django (cookie) y CSRF como `/api/users/login/`, **no JWT**.
Después de iniciar sesión, desde el frontend con proxy `/api`, se puede crear una orden:

```js
const token = document.cookie.split('; ')
  .find((x) => x.startsWith('csrftoken='))?.split('=')[1] ?? '';

const response = await fetch('/api/ordenes/', {
  method: 'POST',
  credentials: 'same-origin',
  headers: {
    'Content-Type': 'application/json',
    'X-CSRFToken': decodeURIComponent(token),
    'Idempotency-Key': crypto.randomUUID(),
  },
  body: JSON.stringify({ items: [{ producto_id: 1, cantidad: 2 }] }),
});

console.log(response.status, await response.json());
```

Reemplaza el ID por uno existente de `GET /api/catalogo/productos/`.
Antes del login el frontend debe solicitar `GET /api/users/csrf/`; Django rota el
CSRF al iniciar sesión y debe utilizarse el token actualizado. Si frontend y
backend están en distintos orígenes, adapta las cookies/proxy a la configuración del proyecto.

## Django admin

El superusuario puede ver las órdenes en `http://localhost:8000/admin/`.
Se muestran los detalles sin permitir editarlos. El administrador puede editar el
estado en el panel; al marcar una orden como cancelada, el panel libera sus
reservas. **El panel admin no aplica las restricciones de transición de la API**,
por lo que se recomienda usar la API de estado para un flujo controlado.

## Archivos

- Nuevos: `ordenes/{models,serializers,api_views,api_urls,admin,apps,test_api}.py`
- Migraciones: `ordenes/migrations/0005_orden_idempotency_key_orden_request_hash_and_more.py` y `carrito/migrations/0003_reservastock_orden_and_more.py`
- Cambios mínimos: `config/settings.py` (`INSTALLED_APPS`) y `api/urls.py` (`/api/ordenes/`)
- Esta documentación: `ORDENES_API.md`

> Validación: el código se revisó y compiló sintácticamente, pero los tests de
> Django deben ejecutarse en un entorno con sus dependencias instaladas.
