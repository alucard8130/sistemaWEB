from django.core.management.base import BaseCommand

from tutoria.models import TemaTutoria

TEMAS = [
    (1, "Sumas hasta 20", "Sumar con objetos y con números.", "Resuelve sumas con resultado hasta 20 y explica cómo las hizo.", 1),
    (1, "Restas hasta 20", "Quitar y comparar cantidades.", "Resuelve restas con resultado hasta 20 y explica cómo las hizo.", 2),
    (2, "Sumas y restas hasta 100", "Con y sin reagrupar.", "Resuelve sumas y restas hasta 100 y explica el paso de llevar o prestar.", 1),
    (2, "Tablas de multiplicar del 2, 5 y 10", "Grupos iguales y suma repetida.", "Contesta multiplicaciones de 2, 5 y 10 y las relaciona con sumar grupos iguales.", 2),
    (3, "Tablas de multiplicar del 1 al 10", "Memoria y comprensión.", "Resuelve multiplicaciones del 1 al 10 y explica una con suma repetida.", 1),
    (3, "Introducción a la división", "Repartir en partes iguales.", "Resuelve divisiones exactas sencillas relacionándolas con la multiplicación.", 2),
    (4, "Fracciones: qué son y cómo compararlas", "Mitades, cuartos y fracciones comunes.", "Representa fracciones y compara dos fracciones con el mismo denominador.", 1),
    (4, "Multiplicación por 2 cifras", "Multiplicar números grandes paso a paso.", "Resuelve multiplicaciones de 2 cifras por 1 cifra y explica el procedimiento.", 2),
    (5, "Suma y resta de fracciones", "Mismo denominador y denominadores distintos sencillos.", "Suma y resta fracciones con el mismo denominador y simplifica el resultado.", 1),
    (5, "Decimales", "Lectura, comparación y suma de decimales.", "Compara decimales y resuelve sumas y restas de decimales alineando el punto.", 2),
    (6, "Porcentajes básicos", "10%, 25%, 50% y su relación con fracciones.", "Calcula 10%, 25% y 50% de una cantidad y los relaciona con fracciones.", 1),
    (6, "Proporcionalidad", "Reglas de tres sencillas y tablas.", "Resuelve problemas de proporcionalidad directa con una tabla o regla de tres.", 2),
]


class Command(BaseCommand):
    help = "Carga (o actualiza) el temario inicial de matemáticas de primaria para el tutor IA."

    def handle(self, *args, **options):
        creados = 0
        for grado, nombre, descripcion, objetivo, orden in TEMAS:
            _, nuevo = TemaTutoria.objects.update_or_create(
                grado=grado, nombre=nombre,
                defaults={"descripcion": descripcion, "objetivo": objetivo, "orden": orden, "activo": True},
            )
            creados += nuevo
        self.stdout.write(self.style.SUCCESS(f"Temas listos: {len(TEMAS)} ({creados} nuevos)."))
