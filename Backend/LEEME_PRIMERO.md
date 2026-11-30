# ReneGados — APIs de usuarios y catálogo

## Archivos

- `backend/` contiene el proyecto Django completo sin `.venv`, sin credenciales reales, sin Git y sin bases de datos personales.
- El código original de las aplicaciones se conserva y solo se añadieron rutas y módulos REST; se mantiene `/api/health/`.
- La documentación técnica está en `backend/API_USUARIOS_CATALOGO.md`.

## Atención a la versión de origen

El ZIP actualizado que compartiste (`dwebs01BackReneGados(1).zip`) contenía las aplicaciones y vistas, pero no incluía `manage.py`, `requirements.txt`, `.gitignore`, `.env.example` ni el README del directorio `backend`. Se restauraron estos archivos auxiliares desde el ZIP unificado anterior, sin modificar tus modelos ni migraciones recientes. Si ya los tienes en tu repositorio local, **conserva los tuyos y aplica solo los cambios del parche**.

## Para probar en CMD con SQLite local

Desde `backend/` con tu `.venv` activado:

```cmd
python -m pip install -r requirements.txt
set "DJANGO_DB_ENGINE=sqlite"
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test registration.test_api productos.test_api
python manage.py test
python manage.py runserver
```

Deberías encontrar 31 pruebas en total (15 anteriores + 16 nuevas) si tu rama mantiene intactos los tests anteriores. Las nuevas APIs NO se han validado todavía mediante un test runner Django en este entorno. Antes de hacer commit, deben pasar en tu computador.

## Rutas para el navegador

- `http://127.0.0.1:8000/api/health/?format=json`
- `http://127.0.0.1:8000/api/catalogo/categorias/?format=json`
- `http://127.0.0.1:8000/api/catalogo/productos/?format=json`
- `http://127.0.0.1:8000/api/users/csrf/`

Las rutas de usuarios POST/PATCH requieren CSRF. Consulta la documentación para el consumo desde React.

## No sobrescribir datos

No copiar bases `.sqlite3` ni variables `.env` al repositorio. No ejecutar migraciones en PostgreSQL de producción sin comprobar el destino y contar con respaldos. Estas APIs reutilizan los modelos existentes: **no agregan migraciones**.
