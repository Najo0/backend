from rest_framework import serializers
from .models import StoredString

class StoredStringSerializer(serializers.ModelSerializer):
    class Meta:
        model = StoredString
        fields = ['name', 'value', 'updated_at']
