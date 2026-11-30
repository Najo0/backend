# ReneGados — API REST de usuarios y catálogo

Versión de la propuesta: 2026-10-28. Las vistas HTML existentes siguen funcionando y **no se modificaron modelos ni migraciones**.

## 1. Alcance

**Usuarios:** registro, login/logout mediante sesión Django, consulta y actualización del usuario autenticado, y emisión de cookie CSRF. Se reutilizan `django.contrib.auth` y `registration.Profile`.

**Catálogo:** lectura pública de categorías/productos activos, detalle de producto, búsqueda, filtro por categoría y paginación. **No** habilita cambios públicos de precio, estado o productos. Reutiliza `productos.Categoria` y `productos.Producto`.

## 2. Endpoints

| Método | URL | Acceso | Descripción |
| --- | --- | --- | --- |
| GET | `/api/health/` | Público | Health existente |
| GET | `/api/users/csrf/` | Público | Establece cookie `csrftoken` |
| POST | `/api/users/register/` | Público + CSRF | Crea usuario y perfil; no inicia sesión |
| POST | `/api/users/login/` | Público + CSRF | Abre sesión Django |
| POST | `/api/users/logout/` | Sesión + CSRF | Cierra sesión |
| GET | `/api/users/me/` | Sesión | Devuelve id, username, email, nombres |
| PATCH | `/api/users/me/` | Sesión + CSRF | Edita email, first_name, last_name |
| GET | `/api/catalogo/categorias/` | Público | Categorías activas |
| GET | `/api/catalogo/productos/` | Público | Productos activos en categorías activas |
| GET | `/api/catalogo/productos/<id>/` | Público | Detalle o 404 si inactivo/no existe |
| GET | `/api/productos/` | Público | Lista de productos complementarios almacenados en MongoDB |
| POST | `/api/productos/` | Personal autorizado + CSRF | Crea un documento de producto en MongoDB |
| GET | `/api/productos/<ObjectId>/` | Público | Consulta un documento MongoDB |
| PUT/PATCH/DELETE | `/api/productos/<ObjectId>/` | Personal autorizado + CSRF | Actualiza o elimina un documento MongoDB |

La colección MongoDB es complementaria: el catálogo existente y las órdenes siguen usando los modelos relacionales actuales. La lista pública muestra solo productos activos; el personal autorizado también puede ver los inactivos. MongoDB se configura con `MONGO_URI` y `MONGO_DB_NAME` (por defecto `mongodb://localhost:27017/` y `renegados`). El campo `id` de la API es el `ObjectId` único generado por MongoDB; `precio` se almacena como entero, `estado` acepta `Activo` o `Inactivo`, y `moneda` es un código de tres letras normalizado a mayúsculas. `imagenes` requiere entre 4 y 6 URLs HTTP(S); solo se guardan las URLs, no se cargan ni alojan archivos.

Ejemplo de `POST /api/productos/`:

```json
{
  "nombre": "Impresora 3D",
  "categoria": "Impresoras 3D",
  "descripcion": "Impresora para uso doméstico.",
  "marca": "ReneGados",
  "precio": 199990,
  "moneda": "CLP",
  "stock_fisico": 5,
  "estado": "Activo",
  "imagenes": [
    "https://imagenes.example/producto-1.jpg",
    "https://imagenes.example/producto-2.jpg",
    "https://imagenes.example/producto-3.jpg",
    "https://imagenes.example/producto-4.jpg"
  ]
}
```

La lista de productos devuelve `{ "count": n, "next": ..., "previous": ..., "results": [...] }` y acepta `?buscar=mouse`, `?categoria=2`, `?page=1`, `?page_size=10` (máximo 100).

`POST /api/users/register/` recibe:

```json
{
  "username": "cliente01",
  "email": "cliente@example.com",
  "password": "ClaveSegura!2026",
  "password_confirm": "ClaveSegura!2026"
}
```

`POST /api/users/login/` recibe:

```json
{"username": "cliente01", "password": "ClaveSegura!2026"}
```

`PATCH /api/users/me/` recibe los campos deseados:

```json
{"first_name": "Ana", "last_name": "Paz", "email": "ana@example.com"}
```

No se exponen contraseñas ni el token interno de `Profile`. Se comprueban las contraseñas con las reglas de Django. Los correos duplicados (sin distinción de mayúsculas) se rechazan en los formularios y API; para concurrencia real convendrá definir en el futuro una restricción a nivel de base de datos.

## 3. Sesiones + CSRF (importante para React)

Esta API **no usa JWT**: el navegador guarda una cookie de sesión de Django (HttpOnly) y otra cookie CSRF. **No** desactivar protección CSRF.

1. Solicitar `GET /api/users/csrf/` con cookies habilitadas.
2. En cada `POST`/`PATCH`, enviar `X-CSRFToken` con el valor de la cookie `csrftoken` y `credentials: 'include'` (o `'same-origin'` si frontend/backend están bajo el mismo origen).
3. Tras un login exitoso, Django rota el token CSRF: utilizar el valor actualizado antes de la siguiente modificación.
4. Para el frontend Vite puede configurarse un proxy `/api` al servidor Django; no hay que habilitar CORS indiscriminadamente. Si los headers de desarrollo incluyen `Origin: http://localhost:5173`, definir explícitamente `DJANGO_CSRF_TRUSTED_ORIGINS=http://localhost:5173` (o el origen exacto que utilice el equipo). No colocar comodines.
5. En producción utilizar HTTPS, una clave secreta fuerte, `DEBUG=False` y política de cookies segura de Django.

**Ejemplo React/JavaScript**, suponiendo que Vite proxea `/api`:

```js
async function getCsrf() {
  await fetch('/api/users/csrf/', { credentials: 'same-origin' });
}

function csrfToken() {
  const entry = document.cookie.split('; ').find(x => x.startsWith('csrftoken='));
  return entry ? decodeURIComponent(entry.substring('csrftoken='.length)) : '';
}

async function login(username, password) {
  await getCsrf();
  const response = await fetch('/api/users/login/', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
    body: JSON.stringify({ username, password }),
  });
  if (!response.ok) throw new Error(`Login falló: ${response.status}`);
  return response.json();
}
```

Se pueden repetir las mismas cabeceras para registro, edición de perfil y logout. El frontend **no debe guardar la contraseña**. Las rutas de catálogo son `GET` públicos.

## 4. Pruebas en CMD / VS Code

Desde `backend/` con `.venv` activado y dependencias instaladas:

```cmd
set "DJANGO_DB_ENGINE=sqlite"
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test registration.test_api productos.test_api
python manage.py test
python manage.py runserver
```

Se agregan **16 pruebas nuevas** (`8` de usuarios + `8` de catálogo) sobre las **15 existentes**: se esperan **31**, siempre que la versión de origen conserve las mismas 15. Los resultados deben confirmarse en tu equipo antes de declarar aprobada la implementación.

Para probar PostgreSQL, **no sobrescribir datos reales**: seleccionar una base de prueba, configurar `DJANGO_DB_ENGINE=postgresql` y `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, ejecutar `migrate` y luego `test`. Django puede crear otra base de pruebas `test_<DB_NAME>`; verificar los permisos y que no haya datos importantes con ese nombre antes de ejecutarlo.

## 5. Cambios de código

- `api/urls.py`: conserva health y añade includes de `users/` y `catalogo/`.
- `registration/api_{serializers,views,urls}.py`: API nueva, sin tocar vistas/formularios HTML existentes.
- `registration/test_api.py`: pruebas de usuario, autenticación y CSRF.
- `productos/api_{serializers,views,urls}.py`: API nueva solo lectura.
- `productos/test_api.py`: pruebas de filtro, permisos, búsquedas y visibilidad.
- `config/settings.py`: permite configurar opcionalmente orígenes CSRF mediante entorno.
- `.env.example`: referencia opcional para frontend Vite.

## 6. Pendientes fuera de alcance

- Integrar componentes visuales del catálogo desde el repositorio React; este ZIP solo contiene backend.
- Agregar descripción, imagen y stock cuando se aprueben cambios al modelo Producto.
- Definir carrito, pedidos, pagos, permisos de negocio y roles de usuario.
- Añadir pruebas end-to-end y despliegue seguro.
