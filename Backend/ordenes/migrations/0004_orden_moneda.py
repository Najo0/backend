from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('ordenes', '0003_detalleordenmongo'),
    ]

    operations = [
        migrations.AddField(
            model_name='orden',
            name='moneda',
            field=models.CharField(default='CLP', max_length=3),
        ),
    ]
