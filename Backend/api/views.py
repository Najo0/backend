from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import viewsets
from rest_framework.permissions import AllowAny, IsAdminUser


from .models import MensajeContacto
from .serializers import MensajeContactoSerializer


@api_view(['GET'])
def health(request):
    return Response({'status': 'ok'})

class MensajeContactoViewSet(viewsets.ModelViewSet):
    queryset = MensajeContacto.objects.all()
    serializer_class = MensajeContactoSerializer

    def get_permissions(self):
        if self.action == 'create':
            return [AllowAny()]
        
        return [IsAdminUser()]