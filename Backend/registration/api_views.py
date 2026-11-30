"""API de usuarios mediante sesión Django y protección CSRF para React."""
from django.contrib.auth import authenticate, login, logout, get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .api_serializers import (
    LoginSerializer,
    PublicUserSerializer,
    RegisterSerializer,
    UserUpdateSerializer,
    ActivarCuentaSerializer,
)
from .activation import construir_correo_activacion


@ensure_csrf_cookie
def csrf_cookie(request):
    """GET para que el navegador reciba la cookie csrf antes de POST/PATCH."""
    if request.method != 'GET':
        return JsonResponse({'detail': 'Método no permitido.'}, status=405)
    return JsonResponse({'detail': 'Cookie CSRF configurada.'})


@method_decorator(csrf_protect, name='dispatch')
class RegisterAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response({
            **PublicUserSerializer(user).data,
            'detail': 'Registro recibido. Abre el mensaje de activación para continuar.',
            'activation_email': construir_correo_activacion(user),
        }, status=201)


@method_decorator(csrf_protect, name='dispatch')
class LoginAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request,
            username=serializer.validated_data['username'],
            password=serializer.validated_data['password'],
        )
        if user is None:
            return Response({'detail': 'Credenciales inválidas.'}, status=401)
        login(request, user)
        return Response(PublicUserSerializer(user).data)


@method_decorator(csrf_protect, name='dispatch')
class LogoutAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication]

    def post(self, request):
        logout(request)
        return Response({'detail': 'Sesión cerrada.'})


class CurrentUserAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication]

    def get(self, request):
        return Response(PublicUserSerializer(request.user).data)

    def patch(self, request):
        serializer = UserUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(PublicUserSerializer(user).data)


# Activación de cuenta
@method_decorator(csrf_protect, name='dispatch')
class ActivarCuentaAPIView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = ActivarCuentaSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            User = get_user_model()
            usuario = serializer.validated_data['user']
            usuario = User.objects.select_for_update().get(pk=usuario.pk)

            if usuario.is_active:
                return Response({'detail': 'La cuenta ya está activada.'}, status=400)

            if not default_token_generator.check_token(
                usuario, serializer.validated_data['token']
            ):
                return Response({'detail': 'Enlace inválido o vencido.'}, status=400)

            usuario.set_password(serializer.validated_data['password'])
            usuario.is_active = True
            usuario.save(update_fields=['password', 'is_active'])

        return Response({'detail': 'Cuenta activada correctamente.'})
