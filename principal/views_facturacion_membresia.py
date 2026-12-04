"""Vistas del cliente para facturar sus pagos de membresía."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from principal import facturacion_membresia as fm
from principal.models import PagoMembresiaTransferencia, PerfilUsuario


def _pago_del_usuario(request, pago_id):
    """El pago debe ser de la misma empresa del usuario (o ser superusuario)."""
    pago = get_object_or_404(
        PagoMembresiaTransferencia.objects.select_related("perfil_usuario__empresa"),
        pk=pago_id,
    )
    if request.user.is_superuser:
        return pago
    perfil = get_object_or_404(PerfilUsuario, usuario=request.user)
    mismo_perfil = pago.perfil_usuario_id == perfil.pk
    misma_empresa = bool(perfil.empresa_id) and pago.perfil_usuario.empresa_id == perfil.empresa_id
    if not (mismo_perfil or misma_empresa):
        raise Http404
    return pago


@login_required
def mis_facturas_membresia(request):
    perfil = get_object_or_404(PerfilUsuario, usuario=request.user)
    filtro = {"perfil_usuario": perfil}
    if perfil.empresa_id:
        filtro = {"perfil_usuario__empresa_id": perfil.empresa_id}
    pagos = (
        PagoMembresiaTransferencia.objects.filter(estatus="confirmado", **filtro)
        .select_related("perfil_usuario__empresa")
        .order_by("-fecha_confirmacion")
    )
    filas = [{"pago": p, "datos": fm.datos_fiscales_iniciales(p)} for p in pagos]
    return render(request, "membresias/mis_facturas.html", {
        "filas": filas,
        "regimenes": fm.REGIMENES,
        "usos_cfdi": fm.USOS_CFDI,
    })


@login_required
@require_POST
def facturar_pago_membresia(request, pago_id):
    """Guarda los datos fiscales y emite (o reintenta) la factura del pago."""
    pago = _pago_del_usuario(request, pago_id)
    if pago.estatus != "confirmado":
        messages.error(request, "Solo puedes facturar pagos ya confirmados.")
        return redirect("mis_facturas_membresia")
    if pago.cfdi_estatus == "externa":
        messages.info(request, "Este pago ya fue facturado fuera del sistema.")
        return redirect("mis_facturas_membresia")
    if pago.cfdi_estatus == "timbrada":
        messages.info(request, "Este pago ya está facturado.")
        return redirect("mis_facturas_membresia")

    datos, errores = fm.validar_datos_fiscales(
        request.POST.get("fiscal_rfc"), request.POST.get("fiscal_razon_social"),
        request.POST.get("fiscal_regimen"), request.POST.get("fiscal_cp"),
        request.POST.get("fiscal_uso"),
    )
    if errores:
        for e in errores:
            messages.error(request, e)
        return redirect("mis_facturas_membresia")

    fm.guardar_datos_fiscales(pago, datos)
    ok, msg = fm.emitir_cfdi_membresia(pago.pk)
    (messages.success if ok else messages.error)(request, msg)
    return redirect("mis_facturas_membresia")


@login_required
def descargar_cfdi_membresia(request, pago_id, formato):
    pago = _pago_del_usuario(request, pago_id)
    try:
        contenido, tipo, nombre = fm.descargar_cfdi(pago, formato)
    except fm.FacturamaError as exc:
        messages.error(request, str(exc))
        return redirect("mis_facturas_membresia")
    resp = HttpResponse(contenido, content_type=tipo)
    resp["Content-Disposition"] = f'attachment; filename="{nombre}"'
    return resp
