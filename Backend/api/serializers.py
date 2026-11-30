from rest_framework import serializers
from .models import MensajeContacto

class MensajeContactoSerializer(serializers.ModelSerializer):
    class Meta: 
        model= MensajeContacto
        fields = (
            'id',
            'nombre',
            'correo',
            'asunto',
            'mensaje',
            'estado',
            'created',
            'updated'
        )
        read_only_fields = (
            'id',
            'estado',
            'created',
            'updated'
        )