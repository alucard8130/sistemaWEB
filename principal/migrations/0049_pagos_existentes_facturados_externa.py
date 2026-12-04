from django.db import migrations, models


def marcar_pagos_existentes(apps, schema_editor):
    """Todo pago que ya existia antes de la facturacion en linea se facturo por
    fuera del sistema: se marca para que NO se pueda facturar dos veces."""
    Pago = apps.get_model('principal', 'PagoMembresiaTransferencia')
    Pago.objects.exclude(cfdi_estatus='timbrada').update(cfdi_estatus='externa')


class Migration(migrations.Migration):

    dependencies = [
        ('principal', '0048_pagomembresiatransferencia_cfdi'),
    ]

    operations = [
        migrations.AlterField(
            model_name='pagomembresiatransferencia',
            name='cfdi_estatus',
            field=models.CharField(
                choices=[('sin_datos', 'Faltan datos fiscales'), ('pendiente', 'Pendiente de timbrar'),
                         ('timbrada', 'Facturada'), ('error', 'Error al timbrar'),
                         ('externa', 'Facturada fuera del sistema')],
                default='sin_datos', max_length=20),
        ),
        migrations.RunPython(marcar_pagos_existentes, migrations.RunPython.noop),
    ]
