from django.db import models

class StoredString(models.Model):
    name = models.SlugField(max_length=100, unique=True)
    value = models.TextField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name
