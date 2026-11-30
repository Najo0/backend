from django.db import models

# Create your models here.
class Categoria(models.Model):
    nombre = models.CharField(max_length=240, null=True, blank=True)
    descripcion = models.CharField(max_length=240, null=True, blank=True)
    state = models.CharField(max_length=100, null=True, blank=True, default='Activo')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Categoría'
        verbose_name_plural = 'Categorías'
        ordering = ['nombre']

    def __str__(self):
        return self.nombre


class Producto(models.Model):
    categoria = models.ForeignKey(Categoria, on_delete=models.CASCADE)
    nombre = models.CharField(max_length=100, null=True, blank=True)
    precio = models.IntegerField(null=True, blank=True)
    stock_fisico = models.PositiveIntegerField(null=True, blank=True)
    state = models.CharField(max_length=100, null=True, blank=True, default='Activo')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Producto'
        verbose_name_plural = 'Productos'
        ordering = ['nombre']

    def __str__(self):
        return self.nombre