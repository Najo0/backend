"""Registro y edición de datos de usuario para el backend unificado."""
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.generic import UpdateView, View

from .forms import EmailForm, UserNameForm
from .models import Profile


class SignUpView(View):
    def get(self, request, *args, **kwargs):
        frontend_url = settings.FRONTEND_URL.rstrip('/')
        return redirect(f'{frontend_url}/registro')

    post = get


@method_decorator(login_required, name='dispatch')
class ProfileUpdate(UpdateView):
    # La versión anterior intentaba editar un Profile sin definir fields/form_class.
    # Los nombres pertenecen realmente al modelo User.
    model = User
    form_class = UserNameForm
    template_name = 'registration/profiles_form.html'
    success_url = reverse_lazy('check_profile')

    def get_object(self, queryset=None):
        return self.request.user


@method_decorator(login_required, name='dispatch')
class EmailUpdate(UpdateView):
    model = User
    form_class = EmailForm
    success_url = reverse_lazy('check_profile')
    template_name = 'registration/profile_email_form.html'

    def get_object(self, queryset=None):
        return self.request.user

    def form_valid(self, form):
        response = super().form_valid(form)
        Profile.objects.filter(user=self.request.user).update(first_session='No')
        return response
