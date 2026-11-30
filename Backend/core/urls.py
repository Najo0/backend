from django.urls import path, include
from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter()
router.register(r'db-logs', views.StatusLogViewSet, basename='db-log')

urlpatterns = [
    path('', views.home, name='home'),
    path('logs/', include(router.urls)),
    path('check_profile', views.check_profile, name='check_profile'),
    path('main_admin', views.main_admin, name='main_admin'),
]
