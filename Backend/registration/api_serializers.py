"""Serializadores de la API REST de usuarios (sin modificar modelos existentes)."""
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import serializers

from .activation import enviar_enlace_activacion
from .models import Profile


User = get_user_model()


class PublicUserSerializer(serializers.ModelSerializer):
    """Nunca exponer contraseñas, tokens internos ni grupos privados."""

    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'first_name', 'last_name', 'is_staff')
        read_only_fields = fields


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150, trim_whitespace=True)
    email = serializers.EmailField()
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)

    def validate_username(self, username):
        if User.objects.filter(username__iexact=username).exists():
            raise serializers.ValidationError('El nombre de usuario ya está registrado.')
        # Reutilizar el validador del modelo User de Django.
        try:
            User._meta.get_field('username').run_validators(username)
        except DjangoValidationError as error:
            raise serializers.ValidationError(list(error.messages)) from error
        return username

    def validate_email(self, email):
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError('El correo electrónico ya está registrado.')
        return email

    @transaction.atomic
    def create(self, validated_data):
        first_name = validated_data.pop('first_name', '')
        last_name = validated_data.pop('last_name', '')
        user = User(
            **validated_data,
            first_name=first_name,
            last_name=last_name,
            is_active=False,
        )
        user.set_unusable_password()
        user.save()
        Profile.objects.get_or_create(user=user)
        enviar_enlace_activacion(user)
        return user


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(trim_whitespace=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class UserUpdateSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=False, allow_blank=False)

    class Meta:
        model = User
        fields = ('email', 'first_name', 'last_name')
        extra_kwargs = {'first_name': {'required': False}, 'last_name': {'required': False}}

    def validate_email(self, email):
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise serializers.ValidationError('El correo electrónico ya está registrado.')
        return email

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if validated_data:
            instance.save(update_fields=list(validated_data))
            if 'email' in validated_data:
                Profile.objects.filter(user=instance).update(first_session='No')
        return instance


class ActivarCuentaSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        try:
            user_id = force_str(urlsafe_base64_decode(attrs['uid']))
            user = User.objects.get(pk=user_id)
        except (ValueError, TypeError, OverflowError, User.DoesNotExist):
            raise serializers.ValidationError('Enlace no válido.')

        if user.is_active:
            raise serializers.ValidationError('La cuenta ya está activada.')

        if not default_token_generator.check_token(user, attrs['token']):
            raise serializers.ValidationError('Enlace inválido o vencido.')

        try:
            validate_password(attrs['password'], user=user)
        except DjangoValidationError as error:
            raise serializers.ValidationError({'password': list(error.messages)}) from error

        attrs['user'] = user
        return attrs
