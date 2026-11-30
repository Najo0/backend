# Registro público y activación de cuentas

## Registro público

`POST /api/users/register/` crea la cuenta pendiente (`is_active=False`), sin
contraseña utilizable, y envía un enlace de activación al correo. El usuario y
perfil se guardan solo si el envío del correo termina correctamente.

```json
{
  "username": "cliente@example.com",
  "email": "cliente@example.com",
  "first_name": "Nombre",
  "last_name": "Apellido"
}
```

La respuesta es `201` e incluye los datos públicos del usuario y un mensaje para
revisar el correo. El endpoint no inicia sesión. Mientras la cuenta siga
pendiente, el inicio de sesión no se completa.

El enlace enviado apunta a
`${FRONTEND_URL}/activar/{uid}/{token}`. Tiene vigencia de 24 horas y solo se
puede utilizar una vez.

## Activación pública

La ruta `/activar/:uid/:token` del frontend debe pedir y confirmar una contraseña.
La confirmación se valida en el frontend; el backend recibe:

```http
POST /api/users/activate/
Content-Type: application/json
X-CSRFToken: <token>
```

```json
{
  "uid": "<uid>",
  "token": "<token>",
  "password": "<nueva contraseña>"
}
```

El backend verifica la cuenta, el token y las reglas de contraseña de Django;
después establece la contraseña y activa la cuenta. Devuelve `200` al completar
la activación y `400` ante un enlace inválido, vencido, usado o una contraseña
no válida. La activación no inicia sesión: la persona debe ir a `/login`.

Registro y activación requieren CSRF. Antes del POST, el frontend obtiene la
cookie mediante `GET /api/users/csrf/` y envía su valor en `X-CSRFToken`, con
credenciales incluidas.

La ruta Django heredada `/accounts/signup/` redirige a `${FRONTEND_URL}/registro`
para mantener un único flujo de registro público.

## Correo

En desarrollo (`DEBUG=true`), el enlace se imprime en la consola. Para producción
configura `FRONTEND_URL`, `DJANGO_DEFAULT_FROM_EMAIL` y los valores
`DJANGO_EMAIL_HOST`, `DJANGO_EMAIL_PORT`, `DJANGO_EMAIL_HOST_USER`,
`DJANGO_EMAIL_HOST_PASSWORD`, `DJANGO_EMAIL_USE_TLS` y `DJANGO_EMAIL_USE_SSL`.
No guardes credenciales SMTP en el repositorio.

## Creación administrativa

`POST /api/users/admin/create/` continúa creando cuentas pendientes y reutiliza
el mismo formato de enlace. Su activación administrativa es
`POST /api/users/admin/activate/` y, a diferencia del endpoint público, requiere
`password_confirm`.
