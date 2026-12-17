from django import forms
from django.core.exceptions import ValidationError

from .forms import _f
from .models import Incidencia, Unidad
from .services import mantenimiento as man


def _proveedores(empresa):
    modelo = Incidencia._meta.get_field("proveedor").related_model
    qs = modelo.objects.all()
    if "empresa" in {f.name for f in modelo._meta.get_fields()}:
        qs = qs.filter(empresa=empresa)
    return qs.order_by("pk")


class ReporteForm(forms.Form):
    inmueble = _f(forms.ModelChoiceField(label="Inmueble (si no es un local)", queryset=None, required=False))
    unidad = _f(forms.ModelChoiceField(label="Local", queryset=None, required=False))
    tipo = _f(forms.ChoiceField(label="Tipo de falla", choices=Incidencia.Tipo.choices))
    prioridad = _f(forms.ChoiceField(label="Prioridad", choices=Incidencia.Prioridad.choices, initial="MEDIA"))
    origen = _f(forms.ChoiceField(label="¿Quién reporta?", choices=Incidencia.Origen.choices, initial="TIENDA"))
    reportante_nombre = _f(forms.CharField(label="Nombre de quien reporta", max_length=120, required=False))
    reportante_contacto = _f(forms.CharField(label="Teléfono o correo", max_length=120, required=False))
    descripcion = _f(forms.CharField(label="¿Qué pasó?", widget=forms.Textarea(attrs={"rows": 4})))

    def __init__(self, *a, empresa, usuario, **kw):
        super().__init__(*a, **kw)
        inm = man.inmuebles_permitidos(usuario, empresa).order_by("clave")
        self.fields["inmueble"].queryset = inm
        self.fields["unidad"].queryset = (
            Unidad.objects.de_empresa(empresa).filter(inmueble__in=inm).select_related("inmueble")
            .order_by("inmueble__clave", "clave")
        )
        self.fields["unidad"].label_from_instance = lambda u: f"{u.inmueble.nombre} · {u.clave}"

    def clean(self):
        d = super().clean()
        if not d.get("unidad") and not d.get("inmueble"):
            raise ValidationError("Elige el local o, si es un área común, el inmueble.")
        return d


class AtenderForm(forms.Form):
    prioridad = _f(forms.ChoiceField(label="Prioridad", choices=Incidencia.Prioridad.choices))
    ejecutor = _f(forms.ChoiceField(label="La atiende", choices=Incidencia.Ejecutor.choices))
    proveedor = _f(forms.ModelChoiceField(label="Proveedor", queryset=None, required=False))
    naturaleza = _f(forms.ChoiceField(label="Naturaleza del gasto", choices=Incidencia.Naturaleza.choices))
    responsable_costo = _f(forms.ChoiceField(label="¿Quién paga?", choices=Incidencia.Responsable.choices))
    costo_estimado = _f(forms.DecimalField(label="Costo estimado", min_value=0, required=False, decimal_places=2))
    fecha_compromiso = _f(forms.DateField(
        label="Fecha compromiso", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")))

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.fields["proveedor"].queryset = _proveedores(empresa)


class CerrarForm(forms.Form):
    resolucion = _f(forms.CharField(label="Qué se hizo", widget=forms.Textarea(attrs={"rows": 3})))
    costo_real = _f(forms.DecimalField(label="Costo real", min_value=0, decimal_places=2, initial=0))
    responsable_costo = _f(forms.ChoiceField(label="¿Quién paga?", choices=Incidencia.Responsable.choices))


class CobrarForm(forms.Form):
    monto = _f(forms.DecimalField(label="Monto a cobrar", min_value=0, decimal_places=2, required=False,
                                  help_text="Vacío = costo real. Para costo compartido, captura la parte del locatario."))
