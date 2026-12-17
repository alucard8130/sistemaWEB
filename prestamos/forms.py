from django import forms

from .models import SolicitudPrestamo


class SolicitudPrestamoForm(forms.ModelForm):
    class Meta:
        model = SolicitudPrestamo
        fields = ["proyecto", "descripcion", "monto_solicitado", "plazo_meses",
                  "ahorro_mensual_estimado", "acta_asamblea", "acepta_uso_datos"]
        labels = {
            "proyecto": "¿Qué se va a hacer?",
            "descripcion": "Describe el proyecto y cómo genera ahorro o ingreso",
            "monto_solicitado": "Monto que necesitan ($)",
            "plazo_meses": "Plazo en meses",
            "ahorro_mensual_estimado": "Ahorro o ingreso mensual que generará el proyecto ($)",
            "acta_asamblea": "Acta de asamblea que autoriza el crédito (PDF o imagen)",
            "acepta_uso_datos": "Autorizo usar los datos financieros de este condominio en GESAC para evaluar la solicitud",
        }
        widgets = {"descripcion": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, parametros=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.parametros = parametros
        for nombre, campo in self.fields.items():
            if nombre != "acepta_uso_datos":
                campo.widget.attrs.setdefault("class", "form-control")
        self.fields["acepta_uso_datos"].widget.attrs["class"] = "form-check-input"
        self.fields["acepta_uso_datos"].required = True
        self.fields["acta_asamblea"].required = False

    def clean_monto_solicitado(self):
        monto = self.cleaned_data["monto_solicitado"]
        if monto <= 0:
            raise forms.ValidationError("El monto debe ser mayor a cero.")
        return monto

    def clean_plazo_meses(self):
        plazo = self.cleaned_data["plazo_meses"]
        maximo = self.parametros.plazo_max_meses if self.parametros else 36
        if plazo < 1 or plazo > maximo:
            raise forms.ValidationError(f"El plazo debe estar entre 1 y {maximo} meses.")
        return plazo

    def clean_ahorro_mensual_estimado(self):
        ahorro = self.cleaned_data.get("ahorro_mensual_estimado")
        if ahorro is not None and ahorro < 0:
            raise forms.ValidationError("No puede ser negativo.")
        return ahorro or 0
