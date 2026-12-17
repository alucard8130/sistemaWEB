from decimal import Decimal

from django.conf import settings
from django.db import models

from empresas.models import Empresa


class ParametrosPrestamo(models.Model):
    """Reglas del programa de préstamos. Es un solo registro global que
    solo edita el superusuario. Mientras `activo` sea False, el menú
    "Solicitar préstamo" no aparece para ningún cliente."""

    activo = models.BooleanField(
        default=False,
        help_text="Si está apagado, el menú Solicitar préstamo no se muestra a los clientes.",
    )
    tasa_anual = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("24.00"),
                                     help_text="Tasa nominal anual en %.")
    comision_apertura_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("2.00"))
    iva_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("16.00"),
                                  help_text="IVA sobre los intereses.")
    cobertura_minima = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("1.30"),
                                           help_text="Veces que el ahorro/ingreso del proyecto debe cubrir el pago mensual.")
    morosidad_maxima_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("15.00"),
                                               help_text="Cartera vencida / facturado de 12 meses, máximo en %.")
    plazo_max_meses = models.PositiveIntegerField(default=36)
    monto_max_pct_ingreso_anual = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("25.00"),
        help_text="El monto solicitado no debe pasar de este % del ingreso cobrado en 12 meses.")
    capital_disponible = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("3000000.00"))

    class Meta:
        verbose_name = "Parámetros de préstamos"
        verbose_name_plural = "Parámetros de préstamos"

    def __str__(self):
        return "Parámetros de préstamos"

    @classmethod
    def obtener(cls):
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj


class SolicitudPrestamo(models.Model):
    ESTATUS_CHOICES = [  # noqa: RUF012
        ("enviada", "Enviada"),
        ("aprobada", "Aprobada"),
        ("rechazada", "Rechazada"),
        ("cancelada", "Cancelada"),
    ]
    RECOMENDACION_CHOICES = [  # noqa: RUF012
        ("aprobar", "Aprobar"),
        ("revisar", "Revisar"),
        ("rechazar", "Rechazar"),
    ]

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="solicitudes_prestamo")
    solicitante = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                    related_name="solicitudes_prestamo")
    fecha_solicitud = models.DateTimeField(auto_now_add=True)

    proyecto = models.CharField(max_length=150)
    descripcion = models.TextField(blank=True)
    monto_solicitado = models.DecimalField(max_digits=14, decimal_places=2)
    plazo_meses = models.PositiveIntegerField()
    ahorro_mensual_estimado = models.DecimalField(
        max_digits=14, decimal_places=2, default=0,
        help_text="Ahorro o ingreso mensual que generará el proyecto.")
    acta_asamblea = models.FileField(upload_to="prestamos/actas/", blank=True, null=True)
    acepta_uso_datos = models.BooleanField(default=False)

    estatus = models.CharField(max_length=20, choices=ESTATUS_CHOICES, default="enviada")

    # Foto de los datos de GESAC y del cálculo al momento de enviar.
    perfil_financiero = models.JSONField(default=dict, blank=True)
    parametros_usados = models.JSONField(default=dict, blank=True)
    pago_mensual = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cobertura_proyecto = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    cobertura_total = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    recomendacion = models.CharField(max_length=10, choices=RECOMENDACION_CHOICES, default="revisar")
    motivos = models.JSONField(default=list, blank=True)

    # Decisión del prestamista (solo superusuario).
    monto_aprobado = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    plazo_aprobado = models.PositiveIntegerField(null=True, blank=True)
    tasa_aprobada = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    notas_decision = models.TextField(blank=True)
    decidido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                     blank=True, related_name="+")
    fecha_decision = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-fecha_solicitud"]

    def __str__(self):
        return f"{self.empresa.nombre} - {self.proyecto} (${self.monto_solicitado})"
