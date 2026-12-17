from django import forms
from django.core.exceptions import ValidationError

from .forms import _f
from .models import (
    Actividad, ArchivoLocal, Contrato, FichaLocal, Giro, Oportunidad, Prospecto, Unidad,
)


class FichaLocalForm(forms.ModelForm):
    class Meta:
        model = FichaLocal
        fields = ["renta_pedida", "mantenimiento_pedido", "giros_permitidos", "descripcion", "disponible_desde", "publicable"]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 4}),
            "disponible_desde": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "giros_permitidos": forms.SelectMultiple(attrs={"size": 6}),
        }

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.fields["giros_permitidos"].queryset = Giro.objects.de_empresa(empresa).filter(activo=True)
        for n, f in self.fields.items():
            if n != "publicable":
                _f(f)


class ArchivoLocalForm(forms.Form):
    tipo = _f(forms.ChoiceField(label="Tipo", choices=ArchivoLocal.Tipo.choices))
    titulo = _f(forms.CharField(label="Título (opcional)", max_length=120, required=False))
    archivo = _f(forms.FileField(label="Archivo"))

    def clean_archivo(self):
        a = self.cleaned_data["archivo"]
        if not a.name.lower().endswith(ArchivoLocal.EXTENSIONES):
            raise ValidationError("Formato no permitido. Sube JPG, PNG, WEBP, PDF o DWG.")
        if a.size > ArchivoLocal.MAX_MB * 1024 * 1024:
            raise ValidationError(f"El archivo pesa más de {ArchivoLocal.MAX_MB} MB.")
        return a


class ProspectoForm(forms.ModelForm):
    class Meta:
        model = Prospecto
        fields = ["nombre_comercial", "razon_social", "rfc", "contacto", "email", "telefono", "giro", "origen", "notas"]
        widgets = {"notas": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.fields["giro"].queryset = Giro.objects.de_empresa(empresa).filter(activo=True)
        for f in self.fields.values():
            _f(f)

    def clean_rfc(self):
        return self.cleaned_data["rfc"].strip().upper()


class OportunidadNuevaForm(forms.Form):
    """Abre una oportunidad de local vacío: prospecto existente o uno nuevo capturado ahí mismo."""

    unidad = _f(forms.ModelChoiceField(label="Local", queryset=Unidad.objects.none()))
    prospecto = _f(forms.ModelChoiceField(label="Prospecto existente", queryset=Prospecto.objects.none(), required=False))
    nombre_comercial = _f(forms.CharField(label="…o prospecto nuevo: nombre comercial", max_length=160, required=False))
    razon_social = _f(forms.CharField(label="Razón social", max_length=255, required=False))
    rfc = _f(forms.CharField(label="RFC", max_length=13, required=False))
    contacto = _f(forms.CharField(label="Contacto", max_length=160, required=False))
    email = _f(forms.EmailField(label="Correo", required=False))
    telefono = _f(forms.CharField(label="Teléfono", max_length=30, required=False))
    giro = _f(forms.ModelChoiceField(label="Giro", queryset=Giro.objects.none(), required=False))
    origen = _f(forms.ChoiceField(label="Origen", choices=Prospecto.Origen.choices, initial="DIRECTO"))

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.empresa = empresa
        self.fields["unidad"].queryset = (
            Unidad.objects.de_empresa(empresa).exclude(tipo="ESTACIONAMIENTO").select_related("inmueble")
            .order_by("inmueble__clave", "clave")
        )
        self.fields["prospecto"].queryset = Prospecto.objects.de_empresa(empresa)
        self.fields["giro"].queryset = Giro.objects.de_empresa(empresa).filter(activo=True)

    def clean(self):
        d = super().clean()
        if not d.get("prospecto") and not (d.get("nombre_comercial") or "").strip():
            raise ValidationError("Elige un prospecto existente o captura el nombre del nuevo.")
        return d

    def prospecto_resultante(self):
        d = self.cleaned_data
        if d.get("prospecto"):
            return d["prospecto"]
        return Prospecto.objects.create(
            empresa=self.empresa, nombre_comercial=d["nombre_comercial"].strip(), razon_social=d["razon_social"],
            rfc=(d["rfc"] or "").strip().upper(), contacto=d["contacto"], email=d["email"], telefono=d["telefono"],
            giro=d["giro"], origen=d["origen"],
        )


class PropuestaForm(forms.ModelForm):
    class Meta:
        model = Oportunidad
        fields = ["renta_propuesta", "mantenimiento_propuesto", "periodos_meses", "duracion", "giro",
                  "fecha_firma_estimada", "proxima_accion", "proxima_accion_fecha"]
        labels = {"periodos_meses": "Plazo (meses)", "fecha_firma_estimada": "Firma / inicio estimado",
                  "proxima_accion": "Próxima acción", "proxima_accion_fecha": "Fecha de la próxima acción"}
        widgets = {
            "fecha_firma_estimada": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "proxima_accion_fecha": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.fields["giro"].queryset = Giro.objects.de_empresa(empresa).filter(activo=True)
        for f in self.fields.values():
            _f(f)

    def clean(self):
        d = super().clean()
        for campo in ("renta_propuesta", "mantenimiento_propuesto"):
            if d.get(campo) is not None and d[campo] < 0:
                self.add_error(campo, "No puede ser negativo.")
        if d.get("periodos_meses") is not None and d["periodos_meses"] < 1:
            self.add_error("periodos_meses", "Captura al menos 1 mes.")
        return d


class ActividadForm(forms.ModelForm):
    class Meta:
        model = Actividad
        fields = ["tipo", "texto"]
        labels = {"texto": "Detalle"}
        widgets = {"texto": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["tipo"].choices = [c for c in Actividad.Tipo.choices if c[0] != "ETAPA"]
        for f in self.fields.values():
            _f(f)
