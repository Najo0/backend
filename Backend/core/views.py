"""Navegación inicial del e-commerce unificado."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from registration.models import Profile
from rest_framework import viewsets, serializers
from rest_framework.permissions import IsAdminUser
from django_db_logger.models import StatusLog


# Consultar logs desde la API.
class StatusLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = StatusLog
        fields = '__all__'


def home(request):
    return redirect('check_profile' if request.user.is_authenticated else 'login')


@login_required
def check_profile(request):
    # Signup crea el perfil; los usuarios heredados pueden no tenerlo todavía.
    Profile.objects.get_or_create(user=request.user)
    if request.user.is_staff:
        return redirect('main_admin')
    return redirect('profile')


@login_required
def main_admin(request):
    if not request.user.is_staff:
        return HttpResponseForbidden('No tienes permiso para acceder a administración.')
    return render(request, 'core/main_admin.html')


class StatusLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = StatusLog.objects.all()
    serializer_class = StatusLogSerializer
    permission_classes = [IsAdminUser]