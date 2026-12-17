from django import forms
from django.core.exceptions import ValidationError

from .forms import _f
from .models import Contraparte, ContratoEspacio, Exhibicion, Inmueble

Tipo = ContratoEspacio.Tipo
TIPOS = [
    ("Espacios comerciales", [(k, Tipo(k).label) for k in ContratoEspacio.TIPOS_POR_LINEA["COMERCIAL"]]),
    ("Espacios promocionales", [(k, Tipo(k).label) for k in ContratoEspacio.TIPOS_POR_LINEA["PROMOCIONAL"]]),
]
_fecha = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


def linea_de_tipo(tipo):
    for linea, tipos in ContratoEspacio.TIPOS_POR_LINEA.items():
        if tipo in tipos:
            return linea
    return None


class ContratoEspacioForm(forms.Form):
    tipo = _f(forms.ChoiceField(label="Tipo de contrato", choices=TIPOS))
    cliente = _f(forms.ModelChoiceField(label="Cliente", queryset=None, required=False))
    razon_social = _f(forms.CharField(label="…o cliente nuevo: razón social", max_length=255, required=False))
    rfc = _f(forms.CharField(label="RFC del cliente nuevo", max_length=13, required=False))
    telefono = _f(forms.CharField(label="Teléfono", max_length=30, required=False))
    email = _f(forms.EmailField(label="Correo", required=False))
    apoderado_legal = _f(forms.CharField(label="Apoderado legal", max_length=255, required=False))
    seccion = _f(forms.CharField(label="Sección", max_length=60, required=False, initial="100 GERENCIA"))
    categoria = _f(forms.CharField(label="Categoría", max_length=80, required=False))
    subcategoria = _f(forms.CharField(label="Subcategoría", max_length=80, required=False))
    marca_giro = _f(forms.CharField(label="Marca o giro", max_length=120, required=False))
    caracteristicas = _f(forms.CharField(label="Características", required=False, widget=forms.Textarea(attrs={"rows": 3})))
    comentarios = _f(forms.CharField(label="Comentarios", required=False, widget=forms.Textarea(attrs={"rows": 2})))
    tipo_facturacion = _f(forms.ChoiceField(label="Tipo de facturación", choices=ContratoEspacio.Facturacion.choices))
    tipo_periodo = _f(forms.ChoiceField(label="Tipo de periodo", choices=ContratoEspacio.Periodo.choices))
    periodos = _f(forms.IntegerField(label="Periodos", min_value=1, max_value=999, required=False))
    fecha_firma = _f(forms.DateField(label="Fecha de firma", required=False, widget=_fecha()))
    fecha_inicio = _f(forms.DateField(label="Fecha de alta", required=False, widget=_fecha()))

    def __init__(self, *a, empresa, contrato=None, **kw):
        super().__init__(*a, **kw)
        self.empresa, self.contrato = empresa, contrato
        self.fields["cliente"].queryset = Contraparte.objects.de_empresa(empresa).filter(activo=True).order_by("razon_social")
        if contrato is not None:
            self.fields["tipo"].disabled = True  # el tipo no cambia después de crear el contrato
            self.fields["cliente"].required = True

    def clean(self):
        d = super().clean()
        if not d.get("cliente"):
            if not d.get("razon_social") or not d.get("rfc"):
                raise ValidationError("Elige un cliente o captura razón social y RFC del cliente nuevo.")
            d["rfc"] = d["rfc"].strip().upper()
            existente = Contraparte.objects.de_empresa(self.empresa).filter(rfc=d["rfc"]).first()
            if existente is not None:
                d["cliente"] = existente
        return d

    def cliente_final(self):
        d = self.cleaned_data
        if d.get("cliente"):
            return d["cliente"]
        return Contraparte.objects.create(empresa=self.empresa, tipo="PM", razon_social=d["razon_social"].strip(), rfc=d["rfc"])

    def datos(self, cliente):
        d = self.cleaned_data
        out = {k: d[k] for k in ("telefono", "email", "apoderado_legal", "seccion", "categoria", "subcategoria",
                                 "marca_giro", "caracteristicas", "comentarios", "tipo_facturacion", "tipo_periodo",
                                 "periodos", "fecha_firma", "fecha_inicio")}
        out["tipo"] = d["tipo"] if self.contrato is None else self.contrato.tipo
        out["linea_negocio"] = linea_de_tipo(out["tipo"])
        out["telefono"] = out["telefono"] or cliente.telefono
        out["email"] = out["email"] or cliente.email
        return out


class LineasForm(forms.Form):
    exhibicion = _f(forms.ModelChoiceField(label="Exhibición", queryset=None))
    sucursales = _f(forms.CharField(label="Sucursales (números separados por coma)", required=False))
    todas = forms.BooleanField(label="Todas las sucursales", required=False)
    precio = _f(forms.DecimalField(label="Precio", min_value=0, decimal_places=2))
    cantidad = _f(forms.DecimalField(label="Cantidad", min_value=0, decimal_places=2, initial=1))

    def __init__(self, *a, empresa, linea, **kw):
        super().__init__(*a, **kw)
        self.fields["exhibicion"].queryset = Exhibicion.objects.de_empresa(empresa).filter(activo=True, linea_negocio=linea)


class ExhibicionForm(forms.ModelForm):
    class Meta:
        model = Exhibicion
        fields = ["codigo", "descripcion", "linea_negocio"]

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.empresa = empresa
        for f in self.fields.values():
            _f(f)

    def clean_codigo(self):
        c = self.cleaned_data["codigo"].strip().upper()
        if Exhibicion.objects.de_empresa(self.empresa).filter(codigo=c).exists():
            raise ValidationError("Ya existe una exhibición con ese código.")
        return c


class SucursalForm(forms.ModelForm):
    class Meta:
        model = Inmueble
        fields = ["clave", "nombre", "entidad_federativa"]
        labels = {"clave": "Número de sucursal", "nombre": "Nombre"}

    def __init__(self, *a, empresa, **kw):
        super().__init__(*a, **kw)
        self.empresa = empresa
        for f in self.fields.values():
            _f(f)

    def clean_clave(self):
        c = self.cleaned_data["clave"].strip()
        if Inmueble.objects.de_empresa(self.empresa).filter(clave=c).exists():
            raise ValidationError("Ya existe una sucursal con ese número.")
        return c
