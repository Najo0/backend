from django.conf import settings
from django.contrib.auth.models import Group
from django.db import models


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    # La pertenencia a un grupo es opcional: no se asume que el grupo ID 1 exista.
    group = models.ForeignKey(Group, on_delete=models.SET_NULL, null=True, blank=True)
    token_app_session = models.CharField(max_length=240, null=True, blank=True, default='')
    first_session = models.CharField(max_length=240, null=True, blank=True, default='Si')

    class Meta:
        ordering = ['user__username']

    def __str__(self):
        return f'Perfil de {self.user.username}'
