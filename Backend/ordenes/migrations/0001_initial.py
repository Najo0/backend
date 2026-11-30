# Migración inicial de órdenes para Django 5.2.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('productos', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='Orden',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('estado', models.CharField(choices=[('pendiente', 'Pendiente'), ('procesando', 'Procesando'), ('enviado', 'Enviado'), ('entregado', 'Entregado'), ('cancelado', 'Cancelado')], default='pendiente', max_length=20)),
                ('total', models.PositiveBigIntegerField(default=0)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('updated', models.DateTimeField(auto_now=True)),
                ('usuario', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='ordenes', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name': 'Orden', 'verbose_name_plural': 'Órdenes', 'ordering': ['-created', '-id']},
        ),
        migrations.CreateModel(
            name='DetalleOrden',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nombre_producto', models.CharField(max_length=100)),
                ('precio_unitario', models.PositiveIntegerField()),
                ('cantidad', models.PositiveIntegerField()),
                ('subtotal', models.PositiveBigIntegerField()),
                ('orden', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='detalles', to='ordenes.orden')),
                ('producto', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='detalles_orden', to='productos.producto')),
            ],
            options={'verbose_name': 'Detalle de orden', 'verbose_name_plural': 'Detalles de órdenes', 'ordering': ['id']},
        ),
        migrations.AddConstraint(
            model_name='detalleorden',
            constraint=models.UniqueConstraint(fields=('orden', 'producto'), name='orden_producto_unico'),
        ),
        migrations.AddConstraint(
            model_name='detalleorden',
            constraint=models.CheckConstraint(condition=models.Q(cantidad__gt=0), name='detalle_cantidad_positiva'),
        ),
    ]
