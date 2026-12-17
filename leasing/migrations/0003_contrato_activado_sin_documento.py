from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("leasing", "0002_captura_contratos_locales"),
    ]

    operations = [
        migrations.AddField(
            model_name="contrato",
            name="activado_sin_documento",
            field=models.BooleanField(
                default=False,
                help_text="Activado por la carga inicial sin documento firmado; falta adjuntarlo al expediente.",
            ),
        ),
    ]
