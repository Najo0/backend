from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import StoredStringViewSet

router = DefaultRouter()
router.register(r'strings', StoredStringViewSet, basename='storedstring')

urlpatterns = [
    path('', include(router.urls)),
]
