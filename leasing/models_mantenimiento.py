"""Mantenimiento: quién puede reportar, enlaces públicos por local y fotos de evidencia.

Reportan: gerente de tienda, administrador de plaza (solo en algunas plazas) o el propio locatario.
Atiende y cierra: el gerente central de mantenimiento. Si la reparación es del locatario se le cobra
como ingreso «recuperación de reparaciones» (ver services/mantenimiento.py).
"""
import secrets

from django.db import models

from .models import USER_MODEL, EmpresaScopedModel, Incidencia, Inmueble, Unidad


def _ruta_foto(instance, filename):
    return f"leasing/{instance.empresa_id}/incidencias/{instance.incidencia_id}/{filename}"


class AccesoInmueble(EmpresaScopedModel):
    """Inmuebles (tiendas / plazas) que un reportante puede ver y en los que puede reportar.

    Quien tiene permiso de gestión (``change_incidencia``) ve todo; los demás, solo estos inmuebles.
    """

    usuario = models.ForeignKey(USER_MODEL, on_delete=models.CASCADE, related_name="accesos_inmueble")
    inmueble = models.ForeignKey(Inmueble, on_delete=models.CASCADE, related_name="accesos")

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["usuario", "inmueble"], name="uq_acceso_inmueble")
        ]
        verbose_name = "acceso a inmueble"
        verbose_name_plural = "accesos a inmuebles"

    def __str__(self):
        return f"{self.usuario} → {self.inmueble}"


class EnlaceReporte(EmpresaScopedModel):
    """Enlace público (sin login) para que el locatario reporte una falla de SU local."""

    unidad = models.OneToOneField(Unidad, on_delete=models.CASCADE, related_name="enlace_reporte")
    token = models.CharField(max_length=40, unique=True, editable=False)
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "enlace de reporte"
        verbose_name_plural = "enlaces de reporte"

    def save(self, *a, **kw):
        if not self.token:
            self.token = secrets.token_urlsafe(24)
        super().save(*a, **kw)

    def regenerar(self):
        self.token = secrets.token_urlsafe(24)
        self.save(update_fields=["token"])


class FotoIncidencia(EmpresaScopedModel):
    class Momento(models.TextChoices):
        REPORTE = "REPORTE", "Del reporte"
        CIERRE = "CIERRE", "Evidencia de cierre"

    EXTENSIONES = (".jpg", ".jpeg", ".png", ".webp")
    MAX_MB = 5

    incidencia = models.ForeignKey(Incidencia, on_delete=models.CASCADE, related_name="fotos")
    momento = models.CharField(max_length=8, choices=Momento.choices, default=Momento.REPORTE)
    archivo = models.FileField(upload_to=_ruta_foto)
    subido_por = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["momento", "id"]
