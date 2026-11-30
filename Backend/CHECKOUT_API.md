# ReneGados — Checkout del backend (Sprint 5)

## Objetivo y alcance

El checkout permite **cotizar un carrito** y **confirmar la compra creando una orden pendiente**. Al confirmarla, reserva todas las unidades del inventario durante 15 minutos. El inicio de pago se integra con Webpay Plus en ambiente de sandbox; también hay un flujo de pago simulado solo para desarrollo.

El importe calculado cubre **solo los productos**; no calcula ni cobra envío. Para despacho, el costo de envío se tendría que resolver antes de implementar cobros reales.

## Endpoints

| Método | Ruta | Qué hace |
| --- | --- | --- |
| POST | `/api/checkout/vista-previa/` | Valida productos y cantidades, devuelve cotización **sin guardar orden** |
| POST | `/api/checkout/confirmar/` | Revalida catálogo y precios, guarda una orden con datos de entrega y devuelve **201** |
| POST | `/api/ordenes/{id}/pago/iniciar/` | Crea un intento Webpay Plus para una orden pendiente con reservas vigentes |
| POST | `/api/ordenes/{id}/pago/demo/` | En desarrollo, simula el pago y completa la orden |

Ambos endpoints requieren un usuario autenticado con sesión Django y cookie CSRF (`X-CSRFToken`). Un usuario anónimo recibe `403`.

### 1) Vista previa

```http
POST /api/checkout/vista-previa/
Content-Type: application/json
X-CSRFToken: <token de la cookie csrf>
```

```json
{
  "items": [
    {"producto_id": 2, "cantidad": 2},
    {"producto_id": 5, "cantidad": 1}
  ]
}
```

Respuesta `200 OK` (valores ficticios):

```json
{
  "moneda": "CLP",
  "subtotal_productos": 42000,
  "items": [
    {"producto_id": 2, "nombre_producto": "Teclado", "precio_unitario": 20000, "cantidad": 2, "subtotal": 40000},
    {"producto_id": 5, "nombre_producto": "Llavero", "precio_unitario": 2000, "cantidad": 1, "subtotal": 2000}
  ],
  "aviso": "Cotización informativa..."
}
```

La vista previa no guarda ni reserva nada. Los precios y stock pueden cambiar entre esta llamada y la confirmación.

### 2) Confirmación de compra

```http
POST /api/checkout/confirmar/
Content-Type: application/json
X-CSRFToken: <token de la cookie csrf>
Idempotency-Key: <clave única para este intento de compra>
```

Retiro (receptor obligatorio):

```json
{
  "items": [{"producto_id": 2, "cantidad": 2}],
  "entrega": {
    "tipo_entrega": "retiro",
    "nombre_receptor": "Persona de ejemplo"
  }
}
```

Despacho (receptor, teléfono, dirección y comuna obligatorios):

```json
{
  "items": [{"producto_id": 2, "cantidad": 2}],
  "entrega": {
    "tipo_entrega": "despacho",
    "nombre_receptor": "Persona de ejemplo",
    "telefono_contacto": "+56912345678",
    "direccion_entrega": "Av. Ejemplo 123",
    "comuna_entrega": "Maipú"
  }
}
```

Respuesta `201 Created`: misma estructura que `POST /api/ordenes/`, con `id`, `usuario_id`, `estado: "pendiente"`, `total`, `detalles` y nuevos campos `tipo_entrega`, `nombre_receptor`, `telefono_contacto`, `direccion_entrega`, `comuna_entrega`. Si se repite la misma clave con el mismo payload, responde `200` con la orden existente; si se reutiliza con datos distintos, responde `409`. La clave es obligatoria.

El servidor obtiene el usuario de la sesión y calcula precios, subtotales, moneda y total; ignora precios, totales o estados enviados adicionalmente. La creación verifica la disponibilidad nuevamente y crea la orden y sus reservas dentro de una transacción SQL. MongoDB actualiza `stock_reservado` con una condición atómica y agrupa todas las líneas Mongo de la orden en una transacción multidocumento. Si falla cualquier línea, no se conserva ninguna reserva.

**Validaciones:** 1–50 productos distintos, cantidades enteras 1–100, sin duplicados; todos los productos y categorías deben estar activos, el stock conocido debe cubrir la cantidad y el precio no puede ser negativo o nulo. Todos los productos de una orden deben compartir moneda. Datos de entrega inválidos generan `400` sin crear la orden.

Las reservas duran 15 minutos y quedan vinculadas a la orden. Si aún no se inició el pago, cancelar una orden pendiente libera sus reservas y las reservas vencidas se procesan al consultar el carrito/checkout o con un job periódico (`python manage.py expirar_reservas`). Una transacción `INICIADO` conserva la reserva hasta verificar el resultado del pago; la confirmación/conciliación de ese resultado corresponde a una etapa posterior.

**MongoDB:** las reservas de órdenes mixtas requieren que MongoDB opere como replica set (también se admite un replica set de un solo nodo en desarrollo), ya que las transacciones multidocumento no funcionan en una instancia standalone. Configura `MONGO_URI` para apuntar a ese replica set. No se usa un fallback sin transacción porque permitiría reservas parciales.

**Órdenes mixtas SQL/MongoDB:** cada base de datos mantiene su propia transacción; no hay una transacción distribuida entre ellas. La falta de stock en cualquier línea revierte las reservas de ambas bases. Una caída de una base durante el commit de la otra puede requerir reconciliación operativa.

### 3) Iniciar un pago en Webpay Plus sandbox

Instala las dependencias (`pip install -r requirements.txt`) y configura en `Backend/.env` —o en las variables del sistema— las credenciales de integración entregadas por Transbank:

```env
TRANSBANK_WEBPAY_ENVIRONMENT=integration
TRANSBANK_WEBPAY_COMMERCE_CODE=<código de comercio de integración>
TRANSBANK_WEBPAY_API_KEY=<llave API de integración>
TRANSBANK_WEBPAY_RETURN_URL=https://<tu-dominio>/api/ordenes/pago/webpay/retorno/
TRANSBANK_WEBPAY_FRONTEND_RESULT_URL=https://<tu-frontend>/pago/retorno
TRANSBANK_WEBPAY_TIMEOUT_SECONDS=20
```

El backend solo acepta `integration`; no permite activar producción mediante estas variables. No guardes las credenciales en el repositorio. La URL de retorno debe ser absoluta, HTTPS y públicamente accesible por el navegador. El endpoint de retorno confirma o consulta el resultado con Transbank y redirige a la URL de resultado del frontend.

```http
POST /api/ordenes/42/pago/iniciar/
X-CSRFToken: <token CSRF>
Idempotency-Key: <clave única para este intento>
```

El endpoint ignora monto y moneda del cliente; usa los valores persistidos en la orden, exige moneda `CLP` y verifica que todas las reservas requeridas sigan activas y vigentes. Una orden solo puede tener un intento activo. Repetir la misma clave devuelve el mismo intento (`200`); una solicitud concurrente devuelve `202`; otra clave mientras haya un intento activo devuelve `409`.

Respuesta `201 Created`:

```json
{
  "id": 9,
  "orden_id": 42,
  "estado": "INICIADO",
  "monto": 42000,
  "moneda": "CLP",
  "url": "https://webpay3gint.transbank.cl/webpayserver/initTransaction",
  "token": "<token de transacción>"
}
```

El frontend debe enviar `token` a `url` mediante un formulario HTML `POST` con el campo `token_ws`. Los datos de tarjeta se ingresan exclusivamente en Transbank.

Al volver desde Webpay, el backend confirma el pago con `commit` o consulta su estado cuando el cliente cancela/reintenta el retorno. Una respuesta aprobada valida los identificadores, monto, estado y código de respuesta antes de consolidar las reservas y pasar la orden a `procesando`. Un rechazo, anulación o timeout libera las reservas y cancela la orden. Si no se puede determinar o persistir el resultado, el intento queda `INDETERMINADO`, mantiene la reserva y requiere conciliación; no inicies otro pago para esa orden. La URL frontend recibe `orden_id` y `pago` (`aprobado`, `rechazado`, `anulado`, `expirado`, `pendiente` o `error`) como parámetros.

### Pago simulado para desarrollo

`POST /api/ordenes/{id}/pago/demo/` no contacta a Transbank ni realiza un cobro. En desarrollo con `DJANGO_DEBUG=true` y `TRANSBANK_WEBPAY_ENVIRONMENT=integration`, simula la aprobación, confirma las reservas de inventario y cambia la orden de `pendiente` a `completada`. Solo el dueño autenticado puede usarlo; requiere CSRF y rechaza órdenes con un intento real de pago o reservas vencidas. La ruta devuelve `404` fuera de ese modo de desarrollo. No habilites `DJANGO_DEBUG` en producción.

```http
POST /api/ordenes/42/pago/demo/
X-CSRFToken: <token CSRF>
```

### Correos de compra (RF-36 / RF-37)

Al aprobarse un pago Webpay o completarse el pago simulado, el backend crea dos
registros idempotentes en `ordenes.CorreoCompra`: uno para el comprador y otro
para `ORDER_ADMIN_EMAIL`. El contenido se toma de las líneas históricas de la
orden. En desarrollo, el backend de correo por consola muestra los mensajes en
la terminal de Django, a menos que se configure otro `DJANGO_EMAIL_BACKEND`.
Configura `ORDER_ADMIN_EMAIL` y el backend de correo en `Backend/.env`; si falta
una dirección o el servidor rechaza explícitamente el mensaje, queda
`fallido`. El flujo registra `pendiente`, `enviando`, `enviado`, `fallido` o
`incierto`. Si se pierde la conexión o el proveedor no permite confirmar si
aceptó el mensaje, queda `incierto`. En ambos casos se conserva el error, el
número de intentos y la fecha del último intento; ningún fallo de correo
revierte la orden ni el inventario.

Un administrador autenticado puede consultar todos los estados en Django admin,
sección “Correos de compra”, y filtrar los fallidos o inciertos. Selecciona los
registros y usa “Reintentar correos fallidos o inciertos”. El reintento cambia
el estado del mismo registro, incrementa intentos y no crea otra notificación.
Los registros `enviado` no se reenvían. Un envío que permanezca `enviando` por
más del timeout configurado más 30 segundos (mínimo 60 segundos) puede
seleccionarse para recuperación manual.

**Idempotencia del proveedor:** el identificador único local por orden y tipo de
destinatario evita duplicar registros, pero SMTP no ofrece una clave de
idempotencia para deduplicar entregas. Si el estado es `incierto`, puede que el
proveedor ya haya aceptado el mensaje; un reintento manual puede causar un
correo duplicado. Revisa el proveedor antes de reintentar un envío incierto.

## Compatibilidad con órdenes anteriores

`POST /api/ordenes/` sigue funcionando sin entrega. Las órdenes previas conservan los datos nuevos en blanco y `tipo_entrega: "sin_especificar"`. El historial de pedidos sigue consultándose en `/api/ordenes/` y la cancelación y transición de estados mantienen las reglas de esa API.

## Instalación y pruebas — Windows CMD

Desde `D:\dwebs01BackReneGados\Backend`:

```cmd
.venv\Scripts\activate.bat
set "DJANGO_DB_ENGINE=sqlite"
pip install -r requirements.txt
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate
python manage.py test checkout.test_api
python manage.py test ordenes.test_api
python manage.py test ordenes.test_pagos_api ordenes.test_webpay
python manage.py test
```

Para PostgreSQL, no configures SQLite. Si trabajas con una base compartida, respáldala antes de migrar. Aplica `ordenes/migrations/0006_pagotransaccion.py`, además de las migraciones previas de idempotencia y reservas.

## Ejemplo desde el frontend React

Con frontend en `http://localhost:5173`, proxy de Vite para `/api` y sesión ya iniciada:

```javascript
const csrf = decodeURIComponent(
  document.cookie.split('; ').find(c => c.startsWith('csrftoken='))?.split('=')[1] ?? ''
);

const body = {
  items: [{ producto_id: 2, cantidad: 2 }],
  entrega: { tipo_entrega: 'retiro', nombre_receptor: 'Persona de ejemplo' }
};

const response = await fetch('/api/checkout/confirmar/', {
  method: 'POST',
  credentials: 'same-origin',
  headers: {
    'Content-Type': 'application/json',
    'X-CSRFToken': csrf,
    'Idempotency-Key': crypto.randomUUID(),
  },
  body: JSON.stringify(body)
});
console.log(response.status, await response.json());
```

Antes del inicio de sesión, el frontend debe pedir `/api/users/csrf/`; al iniciar sesión Django rota el CSRF y debe usarse el valor actualizado.

Después de confirmar la orden, inicia el pago usando el ID devuelto; reusa la misma clave si se reintenta esta petición:

```javascript
const pago = await fetch(`/api/ordenes/${orden.id}/pago/iniciar/`, {
  method: 'POST',
  credentials: 'same-origin',
  headers: {
    'X-CSRFToken': csrf,
    'Idempotency-Key': crypto.randomUUID(),
  },
});
const intento = await pago.json();
```

## Archivos nuevos o actualizados

- Nuevo paquete `checkout/`: `api_views.py`, `api_urls.py`, `serializers.py`, `test_api.py` y `apps.py`.
- `ordenes/models.py`: datos de entrega en Orden.
- `ordenes/serializers.py`: cotización reutilizable, creación y respuesta de orden con los datos de entrega.
- `ordenes/migrations/0005_orden_idempotency_key_orden_request_hash_and_more.py` y `carrito/migrations/0003_reservastock_orden_and_more.py`: idempotencia y vínculo de reservas con órdenes.
- `ordenes/PagoTransaccion`, `ordenes/webpay.py` y `ordenes/pagos_api.py`: intento idempotente y conexión sandbox.
- `ordenes/migrations/0006_pagotransaccion.py`: tabla de transacciones.
- `ordenes/admin.py`: datos de entrega de solo lectura.
- `api/urls.py`: prefijo `/api/checkout/`.
- `config/settings.py`: alta de la aplicación checkout.
- `CHECKOUT_API.md`: esta guía.
