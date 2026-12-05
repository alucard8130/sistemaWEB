from django.db import migrations, models


def activar_nomina_en_escuelas_premium(apps, schema_editor):
    """Las escuelas que hoy ya pagan (es_premium) conservan Nómina; las demás la contratan aparte."""
    Empresa = apps.get_model('empresas', 'Empresa')
    Empresa.objects.filter(segmento='escuela', es_premium=True).update(modulo_nomina=True)


class Migration(migrations.Migration):

    dependencies = [
        ('empresas', '0034_alter_empresa_segmento'),
    ]

    operations = [
        migrations.AddField(
            model_name='empresa',
            name='modulo_nomina',
            field=models.BooleanField(
                default=False,
                help_text='Módulo de Nómina contratado por separado. Solo aplica a empresas de Campus (escuela); '
                          'en condominios la nómina sigue ligada a la versión premium.',
            ),
        ),
        migrations.RunPython(activar_nomina_en_escuelas_premium, migrations.RunPython.noop),
    ]
