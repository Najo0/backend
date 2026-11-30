# Registro de cambios — ReneGados

## Nuevos módulos

- `registration/api_serializers.py`, `registration/api_views.py`, `registration/api_urls.py`, `registration/test_api.py`
- `productos/api_serializers.py`, `productos/api_views.py`, `productos/api_urls.py`, `productos/test_api.py`

## Archivos modificados

- `api/urls.py` (nuevos `include` para las dos APIs).
- `config/settings.py` (variable opcional `DJANGO_CSRF_TRUSTED_ORIGINS`).
- `.env.example` (ejemplo de configuración para el frontend).
- `README.md` (enlace a la nueva documentación).

## Sin modificaciones

- `registration/models.py` y `productos/models.py`.
- Todos los archivos en `migrations/`.
- `registration/views.py`, `registration/forms.py`, `registration/urls.py`.
- `productos/views.py`, `productos/urls.py`, `productos/admin.py`.
- `api/views.py`, `api/tests.py`, otras vistas, templates y recursos.

## Verificaciones realizadas

- AST: 51 archivos Python parseados correctamente.
- `compileall`: completado sin errores de sintaxis.
- Rutas, ficheros necesarios y estructura verificados estáticamente.
- Pruebas Django: pendientes de ejecución en un entorno con dependencias utilizables. No se afirma que 31/31 hayan pasado.
