from django.conf import settings
from django.db import models


class TemaTutoria(models.Model):
    """Tema del temario (por grado) que el tutor de IA puede practicar con un alumno."""

    GRADO_CHOICES = [(i, f"{i}° de primaria") for i in range(1, 7)]

    grado = models.PositiveSmallIntegerField(choices=GRADO_CHOICES)
    nombre = models.CharField(max_length=120)
    descripcion = models.CharField(max_length=255, blank=True, default="")
    objetivo = models.TextField(
        help_text="Qué debe lograr el alumno al terminar (criterio de dominio). "
                  "El tutor lo usa para decidir cuándo el tema está dominado.",
    )
    orden = models.PositiveSmallIntegerField(default=0)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["grado", "orden", "nombre"]
        unique_together = [("grado", "nombre")]

    def __str__(self):
        return f"{self.get_grado_display()} - {self.nombre}"


class SesionTutoria(models.Model):
    ESTADO_CHOICES = [
        ("en_proceso", "En proceso"),
        ("dominado", "Tema dominado"),
        ("cerrada", "Cerrada sin dominar"),
    ]

    empresa = models.ForeignKey("empresas.Empresa", on_delete=models.CASCADE, related_name="sesiones_tutoria")
    alumno = models.ForeignKey("escuelas.Alumno", on_delete=models.CASCADE, related_name="sesiones_tutoria")
    tema = models.ForeignKey(TemaTutoria, on_delete=models.PROTECT, related_name="sesiones")
    iniciada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    estado = models.CharField(max_length=15, choices=ESTADO_CHOICES, default="en_proceso")
    mensajes_alumno = models.PositiveIntegerField(default=0)
    pistas_usadas = models.PositiveIntegerField(default=0)
    inicio = models.DateTimeField(auto_now_add=True)
    ultima_actividad = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-inicio"]
        indexes = [models.Index(fields=["empresa", "alumno"])]

    def __str__(self):
        return f"{self.alumno_id} / {self.tema} ({self.estado})"


class MensajeTutoria(models.Model):
    ROL_CHOICES = [("alumno", "Alumno"), ("tutor", "Tutor")]

    sesion = models.ForeignKey(SesionTutoria, on_delete=models.CASCADE, related_name="mensajes")
    rol = models.CharField(max_length=10, choices=ROL_CHOICES)
    contenido = models.TextField()
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["fecha", "id"]
