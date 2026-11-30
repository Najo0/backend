from rest_framework import permissions

class IsAdminToEditOrReadCreate(permissions.BasePermission):
    def has_permission(self, request, view):
        # Allow GET, HEAD, or OPTIONS requests for anyone
        if request.method in permissions.SAFE_METHODS:
            return True

        # Allow write methods (POST, PUT, etc.) only for admin/staff users
        return bool(request.user and request.user.is_staff)