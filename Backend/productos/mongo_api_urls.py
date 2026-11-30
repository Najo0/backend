from django.urls import path

from .mongo_api_views import MongoProductoDetailAPIView, MongoProductosAPIView

urlpatterns = [
    path('productos/', MongoProductosAPIView.as_view(), name='mongo-productos'),
    path('productos/<str:pk>/', MongoProductoDetailAPIView.as_view(), name='mongo-producto'),
]
