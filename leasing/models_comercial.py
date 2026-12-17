"""Comercialización: ocupar locales vacíos y renovar los que vencen.

Flujo: ficha del local → prospecto → oportunidad (visita, propuesta, negociación, firma) →
contrato en borrador (sin recapturar). Las renovaciones usan la misma oportunidad con tipo RENOVACION.
Este módulo no factura ni toca el calendario de rentas: eso empieza cuando el contrato se activa.
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from .models import EMPRESA_MODEL, USER_MODEL, Contraparte, Contrato, EmpresaScopedModel, Giro, Unidad  # noqa: F401


def _ruta_archivo_local(instance, filename):
    return f"leasing/{instance.empresa_id}/locales/{instance.ficha.unidad_id}/{filename}"


class FichaLocal(EmpresaScopedModel):
    """Datos comerciales del local (lo que se enseña a un prospecto)."""

    unidad = models.OneToOneField(Unidad, on_delete=models.CASCADE, related_name="ficha")
    renta_pedida = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True, help_text="Renta mensual que se pide hoy por el local."
    )
    mantenimiento_pedido = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    giros_permitidos = models.ManyToManyField(Giro, blank=True, related_name="fichas")
    descripcion = models.TextField(blank=True, help_text="Características, frente, instalaciones, restricciones.")
    disponible_desde = models.DateField(
        null=True, blank=True, help_text="Solo si no se puede deducir de los contratos (p. ej. local nuevo)."
    )
    publicable = models.BooleanField(
        default=False, help_text="Se puede publicar en portales externos (p. ej. Spot2)."
    )

    class Meta:
        verbose_name = "ficha comercial del local"
        verbose_name_plural = "fichas comerciales"

    def __str__(self):
        return f"Ficha {self.unidad}"


class ArchivoLocal(EmpresaScopedModel):
    class Tipo(models.TextChoices):
        FOTO = "FOTO", "Foto"
        PLANO = "PLANO", "Plano"
        OTRO = "OTRO", "Otro"

    EXTENSIONES = (".jpg", ".jpeg", ".png", ".webp", ".pdf", ".dwg")
    MAX_MB = 15

    ficha = models.ForeignKey(FichaLocal, on_delete=models.CASCADE, related_name="archivos")
    tipo = models.CharField(max_length=6, choices=Tipo.choices, default=Tipo.FOTO)
    titulo = models.CharField(max_length=120, blank=True)
    archivo = models.FileField(upload_to=_ruta_archivo_local)
    subido_por = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["tipo", "id"]


class Prospecto(EmpresaScopedModel):
    class Origen(models.TextChoices):
        DIRECTO = "DIRECTO", "Directo"
        CORREDOR = "CORREDOR", "Corredor"
        SPOT2 = "SPOT2", "Spot2"
        REFERIDO = "REFERIDO", "Referido"
        OTRO = "OTRO", "Otro"

    nombre_comercial = models.CharField(max_length=160)
    razon_social = models.CharField(max_length=255, blank=True)
    rfc = models.CharField(max_length=13, blank=True)
    contacto = models.CharField(max_length=160, blank=True)
    email = models.EmailField(blank=True)
    telefono = models.CharField(max_length=30, blank=True)
    giro = models.ForeignKey(Giro, null=True, blank=True, on_delete=models.SET_NULL, related_name="prospectos")
    origen = models.CharField(max_length=10, choices=Origen.choices, default=Origen.DIRECTO)
    notas = models.TextField(blank=True)

    class Meta:
        ordering = ["nombre_comercial"]

    def __str__(self):
        return self.nombre_comercial


class Oportunidad(EmpresaScopedModel):
    class Tipo(models.TextChoices):
        NUEVA = "NUEVA", "Local vacío"
        RENOVACION = "RENOVACION", "Renovación"

    class Etapa(models.TextChoices):
        PROSPECTO = "PROSPECTO", "Prospecto"
        VISITA = "VISITA", "Visita"
        PROPUESTA = "PROPUESTA", "Propuesta"
        NEGOCIACION = "NEGOCIACION", "Negociación"
        FIRMA = "FIRMA", "En firma"
        GANADA = "GANADA", "Ganada"
        PERDIDA = "PERDIDA", "Perdida"

    ABIERTAS = ("PROSPECTO", "VISITA", "PROPUESTA", "NEGOCIACION", "FIRMA")  # noqa: RUF012
    ORDEN = {"PROSPECTO": 1, "VISITA": 2, "PROPUESTA": 3, "NEGOCIACION": 4, "FIRMA": 5}  # noqa: RUF012

    tipo = models.CharField(max_length=10, choices=Tipo.choices, default=Tipo.NUEVA)
    unidad = models.ForeignKey(Unidad, on_delete=models.PROTECT, related_name="oportunidades")
    prospecto = models.ForeignKey(Prospecto, null=True, blank=True, on_delete=models.PROTECT, related_name="oportunidades")
    contrato_origen = models.ForeignKey(
        Contrato, null=True, blank=True, on_delete=models.PROTECT, related_name="oportunidades_renovacion",
        help_text="Contrato que se renueva (solo renovaciones).",
    )
    etapa = models.CharField(max_length=12, choices=Etapa.choices, default=Etapa.PROSPECTO)
    etapa_desde = models.DateTimeField(default=timezone.now)
    responsable = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    # Lo que se pedía y lo que se negocia
    renta_pedida = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    renta_actual = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True, help_text="Renta vigente del contrato (renovaciones)."
    )
    renta_propuesta = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    mantenimiento_propuesto = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    periodos_meses = models.PositiveSmallIntegerField(default=12, help_text="Plazo propuesto en meses.")
    duracion = models.CharField(max_length=10, choices=Contrato.Duracion.choices, default=Contrato.Duracion.ANUAL)
    giro = models.ForeignKey(Giro, null=True, blank=True, on_delete=models.SET_NULL, related_name="oportunidades")
    fecha_firma_estimada = models.DateField(null=True, blank=True)

    proxima_accion = models.CharField(max_length=200, blank=True)
    proxima_accion_fecha = models.DateField(null=True, blank=True)

    vacio_desde = models.DateField(null=True, blank=True, help_text="Desde cuándo estaba vacío el local al abrir la oportunidad.")
    fecha_cierre = models.DateField(null=True, blank=True)
    motivo_perdida = models.CharField(max_length=255, blank=True)
    contrato = models.ForeignKey(
        Contrato, null=True, blank=True, on_delete=models.PROTECT, related_name="oportunidad_origen",
        help_text="Contrato en borrador creado desde esta oportunidad.",
    )

    class Meta:
        ordering = ["-actualizado_en"]
        indexes = [models.Index(fields=["empresa", "etapa"])]  # noqa: RUF012
        permissions = [("convertir_oportunidad", "Puede crear el contrato borrador desde una oportunidad")]  # noqa: RUF012

    def __str__(self):
        return f"{self.get_tipo_display()} · {self.unidad} · {self.get_etapa_display()}"

    @property
    def abierta(self):
        return self.etapa in self.ABIERTAS

    @property
    def diferencia_vs_pedida(self):
        base = self.renta_pedida if self.tipo == self.Tipo.NUEVA else self.renta_actual
        if base is None or self.renta_propuesta is None:
            return None
        return self.renta_propuesta - base

    def clean(self):
        if self.tipo == self.Tipo.RENOVACION and self.contrato_origen_id is None:
            raise ValidationError({"contrato_origen": "La renovación requiere el contrato que se renueva."})
        if self.tipo == self.Tipo.NUEVA and self.prospecto_id is None:
            raise ValidationError({"prospecto": "Indica el prospecto."})


class Actividad(EmpresaScopedModel):
    class Tipo(models.TextChoices):
        NOTA = "NOTA", "Nota"
        LLAMADA = "LLAMADA", "Llamada"
        CORREO = "CORREO", "Correo"
        VISITA = "VISITA", "Visita al local"
        PROPUESTA = "PROPUESTA", "Propuesta enviada"
        ETAPA = "ETAPA", "Cambio de etapa"

    oportunidad = models.ForeignKey(Oportunidad, on_delete=models.CASCADE, related_name="actividades")
    tipo = models.CharField(max_length=10, choices=Tipo.choices, default=Tipo.NOTA)
    fecha = models.DateTimeField(default=timezone.now)
    texto = models.TextField(blank=True)
    usuario = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-fecha", "-id"]
        verbose_name_plural = "actividades"
