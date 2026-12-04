from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('principal', '0047_configuracionmembresia_precio_plus_escuela'),
    ]

    operations = [
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_rfc',
            field=models.CharField(blank=True, default='', max_length=13)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_razon_social',
            field=models.CharField(blank=True, default='', max_length=255)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_regimen',
            field=models.CharField(blank=True, default='', max_length=3)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_cp',
            field=models.CharField(blank=True, default='', max_length=5)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_uso',
            field=models.CharField(blank=True, default='G03', max_length=4)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_estatus',
            field=models.CharField(choices=[('sin_datos', 'Faltan datos fiscales'), ('pendiente', 'Pendiente de timbrar'), ('timbrada', 'Facturada'), ('error', 'Error al timbrar')], default='sin_datos', max_length=20)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_facturama_id',
            field=models.CharField(blank=True, default='', max_length=64)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_uuid',
            field=models.CharField(blank=True, default='', max_length=40)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_fecha',
            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='pagomembresiatransferencia', name='cfdi_error',
            field=models.TextField(blank=True, default='')),
    ]
