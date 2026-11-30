from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import StoredString
from .signals import populate_initial_data


class StoredStringAPITests(TestCase):
    def setUp(self):
        self.palette, _ = StoredString.objects.get_or_create(
            name="nexo3d-palette",
            defaults={"value": "default"},
        )
        self.url = "/api/strings/nexo3d-palette/"
        self.client = APIClient()

    def test_palette_is_readable_without_authentication(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "nexo3d-palette")
        self.assertEqual(response.data["value"], "default")

    def test_only_staff_can_update_palette(self):
        customer = get_user_model().objects.create_user(
            username="cliente",
            password="ClaveSegura!2026",
        )
        self.client.force_authenticate(user=customer)
        customer_response = self.client.put(
            self.url,
            {"name": "nexo3d-palette", "value": "technology"},
            format="json",
        )
        self.client.force_authenticate(user=None)
        anonymous_response = self.client.put(
            self.url,
            {"name": "nexo3d-palette", "value": "technology"},
            format="json",
        )

        self.assertEqual(customer_response.status_code, 403)
        self.assertEqual(anonymous_response.status_code, 403)
        self.palette.refresh_from_db()
        self.assertEqual(self.palette.value, "default")

        admin = get_user_model().objects.create_user(
            username="administrador",
            password="ClaveSegura!2026",
            is_staff=True,
        )
        self.client.force_authenticate(user=admin)
        admin_response = self.client.put(
            self.url,
            {"name": "nexo3d-palette", "value": "technology"},
            format="json",
        )

        self.assertEqual(admin_response.status_code, 200)
        self.palette.refresh_from_db()
        self.assertEqual(self.palette.value, "technology")


class StoredStringSignalTests(TestCase):
    def test_palette_is_created_for_existing_installations(self):
        StoredString.objects.create(name="existing-setting", value="preserve")

        populate_initial_data(sender=apps.get_app_config("strings"))

        palette = StoredString.objects.get(name="nexo3d-palette")
        self.assertEqual(palette.value, "default")
        self.assertEqual(
            StoredString.objects.get(name="existing-setting").value,
            "preserve",
        )

        palette.value = "creative"
        palette.save()
        populate_initial_data(sender=apps.get_app_config("strings"))
        palette.refresh_from_db()
        self.assertEqual(palette.value, "creative")
