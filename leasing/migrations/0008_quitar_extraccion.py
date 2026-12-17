from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("leasing", "0007_ia"),
    ]

    operations = [
        migrations.DeleteModel(
            name="ExtraccionContrato",
        ),
    ]
