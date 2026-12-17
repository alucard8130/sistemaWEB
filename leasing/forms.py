"""Formulario de la pantalla única de contratos de locales."""
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from .models import (
    Apoderado,
    Contraparte,
    Contrato,
    ContratoVersion,
    Documento,
    Giro,
    RelacionMaestroSub,
    Unidad,
)
from .services.contratos import DatosContrato

CLASE = "lc-in"


def _f(campo):
    """Aplica la clase visual a los widgets."""
    w = campo.widget
    w.attrs["class"] = (w.attrs.get("class", "") + " " + CLASE).strip()
    return campo


class ContratoLocalForm(forms.Form):
    # Cabecera
    rol = forms.ChoiceField(
        label="Tipo de contrato",
        choices=[("INGRESO", "Arrendamiento"), ("SUBARRIENDO", "Subarrendamiento")],
    )
    duracion = forms.ChoiceField(label="Duración", choices=Contrato.Duracion.choices)
    apoderado = forms.ModelChoiceField(label="Apoderado de la arrendadora", queryset=Apoderado.objects.none(), required=False)
    sucursal_facturacion = forms.CharField(label="Sucursal de facturación", max_length=80, required=False)
    # Local y cliente
    unidad = forms.ModelChoiceField(label="Local", queryset=Unidad.objects.none())
    cliente = forms.ModelChoiceField(label="Cliente", queryset=Contraparte.objects.none())
    giro = forms.ModelChoiceField(label="Giro autorizado", queryset=Giro.objects.none(), required=False)
    # Vigencia
    fecha_firma = forms.DateField(label="Fecha de firma", widget=forms.DateInput(attrs={"type": "date"}))
    fecha_inicio_renta = forms.DateField(
        label="La renta se causa desde", required=False, widget=forms.DateInput(attrs={"type": "date"}),
        help_text="Vacío = desde la firma. Si hay plazo de gracia, la fecha en que termina.",
    )
    periodos_meses = forms.IntegerField(label="Periodos (meses)", min_value=1, max_value=600, initial=12)
    # Importes (mensuales, sin IVA)
    renta = forms.DecimalField(label="Renta mensual", max_digits=14, decimal_places=2, min_value=Decimal("0"))
    mantenimiento = forms.DecimalField(
        label="Mantenimiento mensual", max_digits=14, decimal_places=2, min_value=Decimal("0"),
        required=False, initial=Decimal("0"),
    )
    deposito = forms.DecimalField(
        label="Depósito en garantía", max_digits=14, decimal_places=2, min_value=Decimal("0"),
        required=False, initial=Decimal("0"),
    )
    deposito_fecha_limite = forms.DateField(
        label="Depósito a más tardar el", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    # Datos del contrato
    tipo_pago = forms.ChoiceField(label="Tipo de pago", choices=[("", "—")] + list(ContratoVersion.TipoPago.choices), required=False)
    plazo_apertura_dias = forms.IntegerField(label="Días para abrir al público", min_value=0, max_value=365, required=False)
    tasa_moratoria_pct = forms.DecimalField(
        label="Interés moratorio mensual (%)", max_digits=5, decimal_places=2, min_value=Decimal("0"),
        initial=Decimal("6.00"),
    )
    notas = forms.CharField(label="Comentarios", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    # Fiador
    fiador_nombre = forms.CharField(label="Fiador", max_length=255, required=False)
    fiador_direccion = forms.CharField(label="Dirección del fiador", max_length=255, required=False)
    inmueble_garantia = forms.CharField(label="Propiedad en garantía", max_length=255, required=False)
    registro_publico = forms.CharField(label="Registro Público de la Propiedad", max_length=255, required=False)
    # Subarrendamiento
    maestro = forms.ModelChoiceField(label="Contrato maestro", queryset=Contrato.objects.none(), required=False)
    m2_subarrendados = forms.DecimalField(label="m² subarrendados", max_digits=10, decimal_places=2, required=False, min_value=Decimal("0"))
    consentimiento = forms.ChoiceField(label="Consentimiento del arrendador", choices=RelacionMaestroSub.Consentimiento.choices, required=False)

    def __init__(self, *args, empresa, editando=False, rol_fijo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.empresa = empresa
        self.fields["apoderado"].queryset = Apoderado.objects.de_empresa(empresa).filter(activo=True)
        self.fields["unidad"].queryset = Unidad.objects.de_empresa(empresa).select_related("inmueble").order_by("inmueble__clave", "clave")
        self.fields["unidad"].label_from_instance = lambda u: f"{u} · {u.m2_rentables} m²"
        self.fields["cliente"].queryset = Contraparte.objects.de_empresa(empresa).filter(activo=True).order_by("razon_social")
        self.fields["giro"].queryset = Giro.objects.de_empresa(empresa).filter(activo=True)
        self.fields["maestro"].queryset = Contrato.objects.de_empresa(empresa).filter(rol="EGRESO").exclude(estado="TERMINADO")
        if editando:
            self.fields["rol"].disabled = True
            self.fields["rol"].initial = rol_fijo
        for campo in self.fields.values():
            _f(campo)

    def clean(self):
        data = super().clean()
        if data.get("rol") == "SUBARRIENDO":
            if not data.get("maestro"):
                self.add_error("maestro", "El subarrendamiento requiere el contrato maestro.")
            if not data.get("consentimiento"):
                data["consentimiento"] = RelacionMaestroSub.Consentimiento.GENERAL
        elif data.get("maestro"):
            self.add_error("maestro", "Solo los subarrendamientos se ligan a un contrato maestro.")
        if data.get("deposito") and not data.get("deposito_fecha_limite"):
            data["deposito_fecha_limite"] = data.get("fecha_firma")
        return data

    def a_datos(self) -> DatosContrato:
        c = self.cleaned_data
        return DatosContrato(
            rol=c["rol"], duracion=c["duracion"], unidad=c["unidad"], cliente=c["cliente"],
            fecha_firma=c["fecha_firma"], periodos_meses=c["periodos_meses"], renta=c["renta"],
            mantenimiento=c.get("mantenimiento") or Decimal("0"), fecha_inicio_renta=c.get("fecha_inicio_renta"),
            deposito=c.get("deposito") or Decimal("0"), deposito_fecha_limite=c.get("deposito_fecha_limite"),
            apoderado=c.get("apoderado"), giro=c.get("giro"), tipo_pago=c.get("tipo_pago") or "",
            sucursal_facturacion=c.get("sucursal_facturacion") or "",
            plazo_apertura_dias=c.get("plazo_apertura_dias"), tasa_moratoria_pct=c["tasa_moratoria_pct"],
            notas=c.get("notas") or "", fiador_nombre=c.get("fiador_nombre") or "",
            fiador_direccion=c.get("fiador_direccion") or "", inmueble_garantia=c.get("inmueble_garantia") or "",
            registro_publico=c.get("registro_publico") or "", maestro=c.get("maestro"),
            m2_subarrendados=c.get("m2_subarrendados"),
            consentimiento=c.get("consentimiento") or RelacionMaestroSub.Consentimiento.GENERAL,
        )

    def errores_de_servicio(self, exc: ValidationError):
        """Reparte los errores del servicio entre los campos del formulario."""
        if hasattr(exc, "error_dict"):
            for campo, lista in exc.message_dict.items():
                destino = campo if campo in self.fields else None
                for m in lista:
                    self.add_error(destino, m)
        else:
            for m in exc.messages:
                self.add_error(None, m)


def inicial_desde_datos(d: DatosContrato) -> dict:
    """Valores iniciales del formulario a partir de la captura (copia / edición)."""
    return {
        "rol": d.rol, "duracion": d.duracion, "apoderado": d.apoderado, "sucursal_facturacion": d.sucursal_facturacion,
        "unidad": d.unidad, "cliente": d.cliente, "giro": d.giro, "fecha_firma": d.fecha_firma,
        "fecha_inicio_renta": d.fecha_inicio_renta, "periodos_meses": d.periodos_meses, "renta": d.renta,
        "mantenimiento": d.mantenimiento, "deposito": d.deposito, "deposito_fecha_limite": d.deposito_fecha_limite,
        "tipo_pago": d.tipo_pago, "plazo_apertura_dias": d.plazo_apertura_dias,
        "tasa_moratoria_pct": d.tasa_moratoria_pct, "notas": d.notas, "fiador_nombre": d.fiador_nombre,
        "fiador_direccion": d.fiador_direccion, "inmueble_garantia": d.inmueble_garantia,
        "registro_publico": d.registro_publico, "maestro": d.maestro, "m2_subarrendados": d.m2_subarrendados,
        "consentimiento": d.consentimiento,
    }


def datos_desde_contrato_borrador(contrato: Contrato) -> DatosContrato:
    """Lee un contrato en borrador como DatosContrato para editarlo."""
    from .services.contratos import meses_entre  # evita ciclo

    v = contrato.version_vigente
    cu = v.unidades.select_related("unidad__inmueble").first()
    arr = contrato.partes.filter(rol_parte="ARRENDATARIO").select_related("contraparte").first()
    fia = contrato.partes.filter(rol_parte="FIADOR").select_related("contraparte").first()
    renta = mant = dep = Decimal("0")
    dep_fecha = None
    for t in v.terminos.select_related("concepto"):
        if t.concepto.clave == "RENTA":
            renta = t.monto
        elif t.concepto.clave == "MANTENIMIENTO":
            mant = t.monto
        elif t.concepto.clave == "DEPOSITO":
            dep, dep_fecha = t.monto, t.fecha_inicio
    return DatosContrato(
        rol=contrato.rol, duracion=contrato.duracion, unidad=cu.unidad, cliente=arr.contraparte,
        fecha_firma=v.fecha_firma or v.fecha_inicio, periodos_meses=meses_entre(v.fecha_inicio, v.fecha_fin),
        renta=renta, mantenimiento=mant, fecha_inicio_renta=v.fecha_inicio_renta, deposito=dep,
        deposito_fecha_limite=dep_fecha, apoderado=contrato.apoderado, giro=v.giro, tipo_pago=v.tipo_pago,
        sucursal_facturacion=contrato.sucursal_facturacion, plazo_apertura_dias=v.plazo_apertura_dias,
        tasa_moratoria_pct=v.tasa_moratoria_mensual_pct, notas=contrato.notas,
        fiador_nombre=fia.contraparte.razon_social if fia else "",
        fiador_direccion=fia.direccion if fia else "", inmueble_garantia=fia.inmueble_garantia if fia else "",
        registro_publico=fia.registro_publico if fia else "", maestro=contrato.maestro,
        m2_subarrendados=contrato.relacion_maestro.m2_asignados if contrato.maestro else None,
        consentimiento=contrato.relacion_maestro.tipo_consentimiento if contrato.maestro else "GENERAL",
    )



class DocumentoForm(forms.Form):
    """Sube un documento al expediente del contrato (PDF, imagen o Word, hasta 15 MB)."""

    EXTENSIONES = (".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx")
    MAX_MB = 15

    categoria = _f(forms.ChoiceField(label="Tipo de documento", choices=Documento.Categoria.choices,
                                     initial=Documento.Categoria.CONTRATO_FIRMADO))
    titulo = _f(forms.CharField(label="Título (opcional)", max_length=255, required=False))
    archivo = _f(forms.FileField(label="Archivo"))
    firmado = forms.BooleanField(label="Es la versión firmada", required=False, initial=True)

    def clean_archivo(self):
        a = self.cleaned_data["archivo"]
        nombre = a.name.lower()
        if not nombre.endswith(self.EXTENSIONES):
            raise ValidationError("Formato no permitido. Sube PDF, imagen (JPG/PNG) o Word.")
        if a.size > self.MAX_MB * 1024 * 1024:
            raise ValidationError(f"El archivo pesa más de {self.MAX_MB} MB.")
        return a


class ConvenioForm(DocumentoForm):
    """Convenio modificatorio o prórroga de un contrato que ya no está en borrador."""

    categoria = None
    titulo = None
    firmado = None
    tipo_evento = _f(forms.ChoiceField(label="Tipo", choices=[
        ("CONVENIO", "Convenio modificatorio"), ("PRORROGA", "Prórroga de vigencia"),
    ]))
    fecha_efectiva = _f(forms.DateField(
        label="Rige desde (mes)", widget=forms.DateInput(attrs={"type": "date"}),
        help_text="Se toma el primer día de ese mes. Antes de esa fecha nada cambia.",
    ))
    renta = _f(forms.DecimalField(
        label="Renta mensual nueva", max_digits=14, decimal_places=2, min_value=Decimal("0"), required=False,
        help_text="Vacío = se conserva la renta vigente.",
    ))
    mantenimiento = _f(forms.DecimalField(
        label="Mantenimiento mensual nuevo", max_digits=14, decimal_places=2, min_value=Decimal("0"), required=False,
        help_text="Vacío = se conserva el vigente.",
    ))
    fecha_fin = _f(forms.DateField(
        label="Nueva fecha de fin de vigencia", required=False, widget=forms.DateInput(attrs={"type": "date"}),
        help_text="Solo si cambia la vigencia (obligatoria en una prórroga).",
    ))
    motivo = _f(forms.CharField(label="Motivo", max_length=255))
    archivo = _f(forms.FileField(label="Convenio firmado (PDF, imagen o Word)"))

    field_order = ["tipo_evento", "fecha_efectiva", "renta", "mantenimiento", "fecha_fin", "motivo", "archivo"]

    def a_datos(self):
        from .services.convenios import DatosConvenio

        c = self.cleaned_data
        return DatosConvenio(
            tipo_evento=c["tipo_evento"], fecha_efectiva=c["fecha_efectiva"], motivo=c["motivo"],
            renta=c.get("renta"), mantenimiento=c.get("mantenimiento"), fecha_fin=c.get("fecha_fin"),
        )
