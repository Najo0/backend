
"""RF-11: creación de usuarios por administrador y activación de cuentas."""

import csv
import io
import unicodedata

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as PasswordValidationError
from django.db import IntegrityError, transaction
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect

from rest_framework import serializers, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .activation import enviar_enlace_activacion
from .models import Profile


User = get_user_model()


# 1. Validar los datos y crear el usuario
class AdminCreateUserSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=150)
    last_name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=['CLIENTE', 'ADMIN'])

    def validate_email(self, value):
        email = value.strip().lower()

        # Comprobar que el correo no esté registrado.
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError(
                'El correo electrónico ya está registrado.'
            )

        # El correo será también el nombre de usuario.
        if User.objects.filter(username__iexact=email).exists():
            raise serializers.ValidationError(
                'Este correo ya está utilizado como nombre de usuario.'
            )

        return email

    @transaction.atomic
    def create(self, validated_data):
        role = validated_data['role']

        # Obtener o crear el grupo correspondiente.
        group, created = Group.objects.get_or_create(name=role)

        # El correo también será el username.
        username = validated_data['email']

        user = User(
            username=username,
            first_name=validated_data['first_name'],
            last_name=validated_data['last_name'],
            email=validated_data['email'],
            is_active=False,
            is_staff=(role == 'ADMIN'),
            is_superuser=False,
        )

        # El administrador no asigna ni conoce la contraseña.
        user.set_unusable_password()
        user.save()

        # Asociar el usuario a su grupo.
        user.groups.add(group)

        profile, created = Profile.objects.get_or_create(user=user)
        profile.group = group
        profile.save(update_fields=['group'])

        enviar_enlace_activacion(user)

        return user


# Importar usuarios desde CSV para el panel de administración.
class AdminBulkCreateUserSerializer(AdminCreateUserSerializer):
    """Importa usuarios pendientes de activación, igual que la creación individual."""
    pass


class AdminBulkCreateUsersAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAdminUser]
    parser_classes = [MultiPartParser, FormParser]
    max_file_size = 2 * 1024 * 1024
    max_rows = 200
    required_headers = {'nombre', 'apellido', 'email', 'rol'}

    @staticmethod
    def normalize_header(value):
        normalized = unicodedata.normalize('NFKD', value.strip().lower())
        return ''.join(char for char in normalized if not unicodedata.combining(char))

    @staticmethod
    def format_errors(errors):
        return ' '.join(
            str(message)
            for field_errors in errors.values()
            for message in field_errors
        )

    def post(self, request):
        uploaded_file = request.FILES.get('archivo')
        if uploaded_file is None:
            return Response(
                {'detail': 'Debes adjuntar un archivo CSV.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if uploaded_file.size > self.max_file_size:
            return Response(
                {'detail': 'El archivo no puede superar los 2 MB.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            content = uploaded_file.read().decode('utf-8-sig')
        except UnicodeDecodeError:
            return Response(
                {'detail': 'El CSV debe estar codificado en UTF-8.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            dialect = csv.Sniffer().sniff(content[:4096], delimiters=',;\t')
            reader = csv.DictReader(io.StringIO(content), dialect=dialect)
        except csv.Error:
            first_line = content.splitlines()[0] if content else ''
            delimiter = max((',', ';', '\t'), key=first_line.count)
            reader = csv.DictReader(io.StringIO(content), delimiter=delimiter)

        try:
            if not reader.fieldnames:
                raise csv.Error('El archivo no contiene encabezados.')
            normalized_headers = [
                self.normalize_header(header)
                for header in reader.fieldnames
                if header is not None
            ]
            if len(normalized_headers) != len(set(normalized_headers)):
                return Response(
                    {'detail': 'El CSV contiene encabezados repetidos.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            header_map = {
                self.normalize_header(header): header
                for header in reader.fieldnames
                if header is not None
            }
            # Compatibilidad con el CSV del Frontend y la cabecera antigua "correo".
            if 'email' not in header_map and 'correo' in header_map:
                header_map['email'] = header_map['correo']

            parsed_rows = []
            for row in reader:
                parsed_rows.append((reader.line_num, row))
        except csv.Error as error:
            return Response(
                {'detail': f'No se pudo leer el CSV: {error}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        missing_headers = self.required_headers - set(header_map)
        if missing_headers:
            return Response(
                {
                    'detail': (
                        'Faltan columnas requeridas: '
                        + ', '.join(sorted(missing_headers))
                        + '. Usa email, nombre, apellido y rol.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        data_rows = [
            (row_number, row)
            for row_number, row in parsed_rows
            if any(
                value.strip()
                for value in row.values()
                if isinstance(value, str)
            )
        ]
        if not data_rows:
            return Response(
                {'detail': 'El CSV no contiene filas de usuarios.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(data_rows) > self.max_rows:
            return Response(
                {'detail': 'El CSV no puede contener más de 200 usuarios.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        created_count = 0
        errors = []
        for row_number, row in data_rows:
            email = (row.get(header_map['email']) or '').strip().lower()
            if None in row:
                errors.append({
                    'row': row_number,
                    'email': email,
                    'detail': 'La fila tiene más columnas de las indicadas en el encabezado.',
                })
                continue

            role = (row.get(header_map['rol']) or '').strip().upper()
            if role == 'ADMINISTRADOR':
                role = 'ADMIN'

            serializer = AdminBulkCreateUserSerializer(data={
                'first_name': row.get(header_map['nombre'], ''),
                'last_name': row.get(header_map['apellido'], ''),
                'email': email,
                'role': role,
            })
            if not serializer.is_valid():
                errors.append({
                    'row': row_number,
                    'email': email,
                    'detail': self.format_errors(serializer.errors),
                })
                continue

            try:
                serializer.save()
            except IntegrityError:
                errors.append({
                    'row': row_number,
                    'email': email,
                    'detail': 'El correo ya está registrado.',
                })
                continue

            created_count += 1

        return Response({
            'detail': f'Se crearon {created_count} de {len(data_rows)} usuarios.',
            'created_count': created_count,
            'error_count': len(errors),
            'errors': errors,
        })


# 2. Validar el enlace y la contraseña
class ActivateUserSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()

    password = serializers.CharField(
        write_only=True,
        trim_whitespace=False
    )

    password_confirm = serializers.CharField(
        write_only=True,
        trim_whitespace=False
    )

    def validate(self, data):
        try:
            user_id = force_str(urlsafe_base64_decode(data['uid']))
            user = User.objects.get(pk=user_id)

        except (
            ValueError,
            TypeError,
            OverflowError,
            User.DoesNotExist
        ):
            raise serializers.ValidationError({
                'token': 'El enlace es inválido o ha vencido.'
            })

        # Verificar que el enlace sea válido y no esté utilizado.
        if (
            user.is_active
            or user.has_usable_password()
            or not default_token_generator.check_token(
                user,
                data['token']
            )
        ):
            raise serializers.ValidationError({
                'token': 'El enlace es inválido, venció o ya fue utilizado.'
            })

        # Verificar que las contraseñas coincidan.
        if data['password'] != data['password_confirm']:
            raise serializers.ValidationError({
                'password_confirm': 'Las contraseñas no coinciden.'
            })

        # Aplicar las validaciones de seguridad de Django.
        try:
            validate_password(data['password'], user=user)

        except PasswordValidationError as error:
            raise serializers.ValidationError({
                'password': list(error.messages)
            })

        data['user'] = user

        return data

    @transaction.atomic
    def save(self, **kwargs):
        # Bloquear el usuario mientras se activa la cuenta.
        user = User.objects.select_for_update().get(
            pk=self.validated_data['user'].pk
        )

        token = self.validated_data['token']

        # Volver a comprobar que el enlace no fue utilizado.
        if (
            user.is_active
            or user.has_usable_password()
            or not default_token_generator.check_token(user, token)
        ):
            raise serializers.ValidationError({
                'token': 'El enlace ya no es válido.'
            })

        # Establecer la contraseña de forma segura.
        user.set_password(self.validated_data['password'])

        # Activar la cuenta.
        user.is_active = True

        user.save(update_fields=['password', 'is_active'])

        return user


# 3. Crear usuarios (solo administradores)
class AdminCreateUserAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request):
        serializer = AdminCreateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.save()

        return Response({
            'id': user.id,
            'first_name': user.first_name,
            'last_name': user.last_name,
            'email': user.email,
            'role': 'ADMIN' if user.is_staff else 'CLIENTE',
            'is_active': user.is_active,
            'detail': 'Usuario creado. Se envió el enlace de activación.'
        }, status=status.HTTP_201_CREATED)


# 4. Activar la cuenta
@method_decorator(csrf_protect, name='dispatch')
class ActivateUserAPIView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ActivateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        serializer.save()

        return Response({
            'detail': 'Cuenta activada correctamente. Ya puedes iniciar sesión.'
        })
