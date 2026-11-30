# SCRUM-56: Implementación de mensajes de contacto en Backend

## Descripción
Se implementó la estructura Backend para gestionar los mensajes enviados por los clientes desde el formulario de contacto de Nexo3D, utilizando Django REST Framework.

## Archivos implementados

**1. `api/models.py`**

Se creó el modelo `MensajeContacto`, que define la estructura de los mensajes mediante los campos:
- ID
- Nombre
- Correo electrónico
- Asunto
- Mensaje
- Estado
- Fecha de creación
- Fecha de actualización

El estado inicial de cada mensaje es `Pendiente`.

**2. `api/serializers.py`**

Se implementó `MensajeContactoSerializer` mediante `ModelSerializer`, para validar y transformar los datos de los mensajes.

Los campos de identificación, estado y fechas se configuraron como solo lectura.

**3. `api/views.py`**

Se implementó `MensajeContactoViewSet` mediante `ModelViewSet`, que proporciona las operaciones CRUD.

Se establecieron permisos para permitir el envío de mensajes sin autenticación y restringir las operaciones de consulta y administración a usuarios con permisos de personal (`is_staff`).

**4. `api/urls.py`**

Se registró el ViewSet mediante `DefaultRouter`, utilizando el prefijo `mensaje-contacto`.

La ruta prevista es `/api/mensaje-contacto/`, siempre que las URLs de la aplicación estén incluidas bajo `/api/`.

## Integración con Frontend

El Backend proporciona el endpoint que podrá utilizar el formulario de contacto desarrollado por el equipo de Frontend.

La implementación de la interfaz visual no forma parte de SCRUM-56.

## Pruebas pendientes

- Verificar las migraciones de la base de datos.
- Comprobar la creación de mensajes mediante POST.
- Verificar que usuarios no autorizados no puedan consultar los mensajes.
- Confirmar que el personal autorizado pueda listar los registros.

## Estado

Implementación del código Backend realizada. Pendiente de validación funcional completa e integración con Frontend.