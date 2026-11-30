# Migración NUEVA de integración: elimina la dependencia de Group(id=1).
# Las migraciones originales 0001 y 0002 se conservan sin modificaciones.
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('registration', '0002_alter_profile_id')]

    operations = [
        migrations.AlterField(
            model_name='profile',
            name='group',
            field=models.ForeignKey(
                to='auth.group', on_delete=django.db.models.deletion.SET_NULL,
                blank=True, null=True,
            ),
        ),
    ]
