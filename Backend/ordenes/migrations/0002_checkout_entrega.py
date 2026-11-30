# Datos de entrega opcionales para checkout, compatibles con órdenes existentes.
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('ordenes', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='orden', name='tipo_entrega',
            field=models.CharField(
                choices=[
                    ('sin_especificar', 'Sin especificar'),
                    ('retiro', 'Retiro'),
                    ('despacho', 'Despacho'),
                ], default='sin_especificar', max_length=16,
            ),
        ),
        migrations.AddField(
            model_name='orden', name='nombre_receptor',
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AddField(
            model_name='orden', name='telefono_contacto',
            field=models.CharField(blank=True, max_length=30),
        ),
        migrations.AddField(
            model_name='orden', name='direccion_entrega',
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name='orden', name='comuna_entrega',
            field=models.CharField(blank=True, max_length=100),
        ),
    ]
