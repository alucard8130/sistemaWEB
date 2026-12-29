"""Eliminar un deposito por identificar registrado por error.

Solo se pueden eliminar depositos que siguen sin identificar (sin factura).
Pide un motivo y deja constancia en la auditoria (AuditoriaCambio, modelo "pago").
"""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from conciliaciones.models import SaldoCuentaPeriodo
from conciliaciones.utils import validar_periodo_abierto
from principal.models import AuditoriaCambio

from .models import Pago

MOTIVOS = [
    ("Registrado por error", "Registrado por error"),
    ("Depósito duplicado", "Depósito duplicado"),
    ("Monto, fecha o cuenta equivocados", "Monto, fecha o cuenta equivocados"),
    ("Otro", "Otro"),
]


class EliminarDepositoForm(forms.Form):
    motivo = forms.ChoiceField(choices=MOTIVOS, label="Motivo")
    comentario = forms.CharField(
        label="Comentario (opcional)", required=False, max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )


def _bloqueo(pago, user):
    """Devuelve un texto de error si el deposito no se puede eliminar, o None."""
    if pago.fecha_pago and pago.cuenta_bancaria:
        ok, error = validar_periodo_abierto(pago.cuenta_bancaria, pago.fecha_pago, user)
        if not ok:
            return error
        cerrado = SaldoCuentaPeriodo.objects.filter(
            cuenta=pago.cuenta_bancaria, anio=pago.fecha_pago.year,
            mes=pago.fecha_pago.month, cerrado=True,
        ).first()
        if cerrado:
            return (
                f"El período {cerrado.nombre_mes()} {cerrado.anio} de esa cuenta ya está "
                "cerrado; no se pueden eliminar depósitos de períodos cerrados."
            )
    return None


@login_required
def eliminar_deposito_por_identificar(request, pago_id):
    perfil = getattr(request.user, "perfilusuario", None)
    if perfil and perfil.es_contador:
        raise Http404

    pago = get_object_or_404(
        Pago.objects.select_related("cuenta_bancaria"),
        id=pago_id, factura__isnull=True, identificado=False,
    )
    if not request.user.is_superuser and (not perfil or perfil.empresa_id != pago.empresa_id):
        raise Http404

    error = _bloqueo(pago, request.user)
    if request.method == "POST" and not error:
        form = EliminarDepositoForm(request.POST)
        if form.is_valid():
            motivo = form.cleaned_data["motivo"]
            comentario = form.cleaned_data["comentario"].strip()
            cuenta = (
                f"{pago.cuenta_bancaria.banco} {pago.cuenta_bancaria.numero_cuenta}"
                if pago.cuenta_bancaria else "sin cuenta"
            )
            detalle = (
                f"Depósito por identificar ${pago.monto} del {pago.fecha_pago:%d/%m/%Y}, "
                f"cuenta {cuenta}, {pago.get_forma_pago_display()}. "
                f"Observaciones: {pago.observaciones or '-'}"
            )
            with transaction.atomic():
                AuditoriaCambio.objects.create(
                    modelo="pago", objeto_id=pago.pk, campo="deposito_por_identificar_eliminado",
                    valor_anterior=detalle,
                    valor_nuevo=f"Eliminado. Motivo: {motivo}" + (f" - {comentario}" if comentario else ""),
                    usuario=request.user,
                )
                pago.delete()
            messages.success(request, "Depósito eliminado correctamente.")
            return redirect("lista_depositos_por_identificar")
    else:
        form = EliminarDepositoForm()

    return render(request, "facturacion/eliminar_deposito_por_identificar.html", {
        "pago": pago, "form": form, "error": error,
    })
