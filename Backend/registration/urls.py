from django.urls import path
from .views import EmailUpdate, ProfileUpdate, SignUpView

urlpatterns = [
    path('signup/', SignUpView.as_view(), name='signup'),
    path('profile/', ProfileUpdate.as_view(), name='profile'),
    path('profile/email/', EmailUpdate.as_view(), name='profile_email'),
    # Compatibilidad con la URL antigua sin mantener una segunda vista defectuosa.
    path('profile_edit/', ProfileUpdate.as_view(), name='profile_edit'),
]
