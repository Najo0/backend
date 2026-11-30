from rest_framework import viewsets
from .models import StoredString
from .serializers import StoredStringSerializer
from .permissions import IsAdminToEditOrReadCreate

class StoredStringViewSet(viewsets.ModelViewSet):
    queryset = StoredString.objects.all()
    serializer_class = StoredStringSerializer
    permission_classes = [IsAdminToEditOrReadCreate]
    lookup_field = 'name'
