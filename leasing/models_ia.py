"""Registro de las consultas al asistente de IA."""
from django.db import models
from django.utils import timezone

from .models import USER_MODEL, EmpresaScopedModel


def _ruta_extraccion(instance, filename):
    """Se conserva solo porque la migración 0007 (ya aplicada en algunos entornos) la referencia."""
    return f"leasing/{instance.empresa_id}/ia/{filename}"


class ConsultaIA(EmpresaScopedModel):
    """Bitácora de lo que se le preguntó al asistente y con qué datos respondió."""

    usuario = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    pregunta = models.TextField()
    respuesta = models.TextField(blank=True)
    herramientas = models.JSONField(default=list, blank=True)  # [{nombre, args, filas}]
    error = models.TextField(blank=True)
    modelo = models.CharField(max_length=60, blank=True)
    tokens_entrada = models.PositiveIntegerField(default=0)
    tokens_salida = models.PositiveIntegerField(default=0)
    creado_en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-creado_en", "-id"]  # noqa: RUF012
        permissions = [("usar_asistente", "Puede usar el asistente de IA")]  # noqa: RUF012
