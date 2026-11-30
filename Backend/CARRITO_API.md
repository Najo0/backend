# API del carrito

## Sesión y persistencia

`/api/carrito/` acepta visitas anónimas y no exige iniciar sesión para agregar
productos. El carrito anónimo se guarda en la sesión Django. Al iniciar sesión,
la primera consulta combina sus líneas con el carrito guardado de la cuenta,
suma las cantidades de productos repetidos, limita cada línea a 100 unidades,
vacía el carrito temporal e informa los cambios en `cambios_combinacion`.
El registro React crea la cuenta y luego inicia sesión, por lo que usa el mismo
flujo de combinación.

## Rutas

| Método | Ruta | Acción |
| --- | --- | --- |
| GET | `/api/carrito/` | Consultar carrito, precios y disponibilidad actuales |
| POST | `/api/carrito/` | Agregar `{ "tipo": "sql|mongo", "producto_id": "...", "cantidad": 1 }` |
| PATCH | `/api/carrito/items/{tipo}/{producto_id}/` | Cambiar cantidad |
| DELETE | `/api/carrito/items/{tipo}/{producto_id}/` | Quitar una línea |
| DELETE | `/api/carrito/vaciar/` | Vaciar el carrito |

Las cantidades deben ser enteros entre 1 y 100; no se aceptan cero, negativos,
decimales ni booleanos. Se permiten hasta 50 productos distintos. Los totales,
precios y subtotales se calculan consultando los catálogos del servidor. El
frontend no puede enviar un precio válido ni modificar esos importes.

La respuesta contiene `items`, `cantidad_total`, `total`, `moneda`,
`total_por_moneda`, `no_disponibles` y `cambios_combinacion`. Cada línea indica
`precio`, `cantidad`, `subtotal`, `moneda`, `stock_disponible` y
`estado_disponibilidad`. Una línea no disponible permanece visible para que
pueda corregirse o quitarse. El total sólo agrupa precios con la misma moneda;
la API impide agregar monedas diferentes a un carrito nuevo.

`stock_fisico` puede ser nulo en productos SQL, lo que significa que ese
catálogo no controla inventario. Los productos MongoDB deben tener stock válido
para poder agregarse. Al agregar o cambiar cantidades, el carrito valida la
disponibilidad actual, pero **no reserva inventario**. Quitar una línea o vaciar
el carrito tampoco modifica reservas de órdenes.

Al confirmar una orden, checkout vuelve a validar precios y disponibilidad en el
servidor y reserva todas sus líneas durante 15 minutos. En SQL el stock
disponible es `stock_fisico - reservas activas`; en MongoDB es
`stock_fisico - stock_reservado`. Reservar no modifica el stock físico. La
operación es indivisible: si no se puede reservar cualquier línea, se rechaza la
orden y se revierten las reservas. MongoDB necesita un replica set para poder
usar transacciones multidocumento.

Al cancelar una orden pendiente sin un pago iniciado se liberan las unidades.
Una transacción de pago `INICIADO` mantiene la reserva hasta verificar su
resultado. Las reservas vencidas elegibles se liberan al procesar solicitudes y
mediante `python manage.py expirar_reservas`; en producción se debe ejecutar
ese comando periódicamente (por ejemplo, cada minuto).
