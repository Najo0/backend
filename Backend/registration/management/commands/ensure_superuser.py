import os

from django.contrib.auth import get_user_model, password_validation
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.core.exceptions import ValidationError


class Command(BaseCommand):
    help = 'Crea el superusuario inicial si todavía no existe.'

    def handle(self, *args, **options):
        user_model = get_user_model()
        username_field = user_model.USERNAME_FIELD
        environment_fields = (username_field, *user_model.REQUIRED_FIELDS)
        user_data = {}

        for field in environment_fields:
            value = os.environ.get(f'DJANGO_SUPERUSER_{field.upper()}')
            if not value:
                raise CommandError(
                    'Configura la variable de entorno '
                    f'DJANGO_SUPERUSER_{field.upper()} en Render.'
                )
            user_data[field] = value

        password = os.environ.get('DJANGO_SUPERUSER_PASSWORD')
        if not password:
            raise CommandError(
                'Configura la variable de entorno '
                'DJANGO_SUPERUSER_PASSWORD en Render.'
            )

        existing_user = user_model._default_manager.filter(
            **{username_field: user_data[username_field]}
        ).first()
        if existing_user:
            if existing_user.is_staff and existing_user.is_superuser:
                self.stdout.write('El superusuario ya existe; no se realizaron cambios.')
                return
            raise CommandError(
                'Ya existe un usuario con ese identificador que no es superusuario.'
            )

        candidate = user_model(**user_data)
        try:
            password_validation.validate_password(password, candidate)
        except ValidationError as error:
            raise CommandError(f'La contraseña no es válida: {error}') from error

        with transaction.atomic():
            user_model._default_manager.create_superuser(
                password=password,
                **user_data,
            )

        self.stdout.write(self.style.SUCCESS('Superusuario creado correctamente.'))
