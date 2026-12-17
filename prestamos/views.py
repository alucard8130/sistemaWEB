from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from empresas.models import Empresa

from . import services
from .forms import SolicitudPrestamoForm
from .models import ParametrosPrestamo, SolicitudPrestamo

SEGMENTOS_CON_PRESTAMO = ("comercial", "habitacional")


def _empresa(request):
    """Misma regla que el resto de GESAC: el superusuario usa la empresa activa
    de su sesión; los demás, la de su perfil."""
    if request.user.is_superuser:
        empresa_id = request.session.get("empresa_id")
        if empresa_id:
            empresa = Empresa.objects.filter(id=empresa_id).first()
            if empresa:
                return empresa
    perfil = getattr(request.user, "perfilusuario", None)
    return perfil.empresa if perfil else None


def _snapshot_parametros(p):
    return {
        "tasa_anual": str(p.tasa_anual), "comision_apertura_pct": str(p.comision_apertura_pct),
        "iva_pct": str(p.iva_pct), "cobertura_minima": str(p.cobertura_minima),
        "morosidad_maxima_pct": str(p.morosidad_maxima_pct),
        "plazo_max_meses": p.plazo_max_meses,
        "monto_max_pct_ingreso_anual": str(p.monto_max_pct_ingreso_anual),
    }


def _bloqueo_acceso(request, empresa, parametros):
    if empresa is None:
        messages.error(request, "Tu usuario no tiene una empresa asignada.")
        return redirect("dashboard_inicio")
    if empresa.segmento not in SEGMENTOS_CON_PRESTAMO:
        messages.error(request, "El programa de préstamos no está disponible para este tipo de empresa.")
        return redirect("dashboard_inicio")
    if not parametros.activo and not request.user.is_superuser:
        messages.info(request, "El programa de préstamos aún no está disponible.")
        return redirect("dashboard_inicio")
    return None


@login_required
def solicitar_prestamo(request):
    empresa = _empresa(request)
    parametros = ParametrosPrestamo.obtener()
    bloqueo = _bloqueo_acceso(request, empresa, parametros)
    if bloqueo:
        return bloqueo

    perfil = services.perfil_financiero(empresa)
    resultado = None
    form = SolicitudPrestamoForm(request.POST or None, request.FILES or None, parametros=parametros)

    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        tiene_acta = bool(d.get("acta_asamblea"))
        resultado = services.evaluar(perfil, parametros, d["monto_solicitado"], d["plazo_meses"],
                                     d["ahorro_mensual_estimado"], tiene_acta)
        if request.POST.get("accion") == "enviar":
            solicitud = form.save(commit=False)
            solicitud.empresa = empresa
            solicitud.solicitante = request.user
            solicitud.perfil_financiero = perfil
            solicitud.parametros_usados = _snapshot_parametros(parametros)
            solicitud.pago_mensual = resultado["pago_mensual"]
            solicitud.cobertura_proyecto = resultado["cobertura_proyecto"]
            solicitud.cobertura_total = resultado["cobertura_total"]
            solicitud.recomendacion = resultado["recomendacion"]
            solicitud.motivos = resultado["motivos"]
            solicitud.save()
            messages.success(request, "Solicitud enviada. Te avisaremos cuando se revise.")
            return redirect("detalle_solicitud_prestamo", pk=solicitud.pk)

    return render(request, "prestamos/solicitar.html", {
        "form": form, "perfil": perfil, "resultado": resultado, "parametros": parametros, "empresa": empresa,
    })


@login_required
def mis_solicitudes_prestamo(request):
    empresa = _empresa(request)
    parametros = ParametrosPrestamo.obtener()
    bloqueo = _bloqueo_acceso(request, empresa, parametros)
    if bloqueo:
        return bloqueo
    solicitudes = SolicitudPrestamo.objects.filter(empresa=empresa)
    return render(request, "prestamos/mis_solicitudes.html", {"solicitudes": solicitudes, "empresa": empresa})


@login_required
def detalle_solicitud_prestamo(request, pk):
    solicitud = get_object_or_404(SolicitudPrestamo.objects.select_related("empresa"), pk=pk)
    es_prestamista = request.user.is_superuser
    if not es_prestamista and solicitud.empresa_id != getattr(_empresa(request), "id", None):
        messages.error(request, "No tienes permiso para ver esta solicitud.")
        return redirect("dashboard_inicio")

    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion == "cancelar" and not es_prestamista and solicitud.estatus == "enviada":
            solicitud.estatus = "cancelada"
            solicitud.save(update_fields=["estatus"])
            messages.success(request, "Solicitud cancelada.")
        elif es_prestamista and solicitud.estatus == "enviada" and accion in ("aprobar", "rechazar"):
            solicitud.notas_decision = request.POST.get("notas_decision", "").strip()
            solicitud.decidido_por = request.user
            solicitud.fecha_decision = timezone.now()
            if accion == "aprobar":
                try:
                    monto = Decimal(request.POST.get("monto_aprobado", ""))
                    tasa = Decimal(request.POST.get("tasa_aprobada", ""))
                    plazo = int(request.POST.get("plazo_aprobado", ""))
                    if monto <= 0 or plazo < 1 or tasa < 0:
                        raise ValueError
                except (InvalidOperation, ValueError):
                    messages.error(request, "Captura monto, tasa y plazo válidos para aprobar.")
                    return redirect("detalle_solicitud_prestamo", pk=pk)
                solicitud.estatus = "aprobada"
                solicitud.monto_aprobado, solicitud.tasa_aprobada, solicitud.plazo_aprobado = monto, tasa, plazo
            else:
                solicitud.estatus = "rechazada"
            solicitud.save()
            messages.success(request, f"Solicitud {solicitud.get_estatus_display().lower()}.")
        return redirect("detalle_solicitud_prestamo", pk=pk)

    calendario = None
    if solicitud.estatus == "aprobada":
        p = solicitud.parametros_usados or {}
        calendario = services.calendario(solicitud.monto_aprobado, solicitud.tasa_aprobada,
                                         solicitud.plazo_aprobado, p.get("iva_pct", "16"))
    return render(request, "prestamos/detalle.html", {
        "s": solicitud, "es_prestamista": es_prestamista, "calendario": calendario,
        "parametros": ParametrosPrestamo.obtener(),
    })


@login_required
def solicitudes_prestamo_admin(request):
    if not request.user.is_superuser:
        messages.error(request, "No tienes permiso para ver esta pantalla.")
        return redirect("dashboard_inicio")
    estatus = request.GET.get("estatus", "enviada")
    solicitudes = SolicitudPrestamo.objects.select_related("empresa")
    if estatus:
        solicitudes = solicitudes.filter(estatus=estatus)
    return render(request, "prestamos/admin_solicitudes.html", {
        "solicitudes": solicitudes, "estatus": estatus, "estatus_choices": SolicitudPrestamo.ESTATUS_CHOICES,
    })


@login_required
def parametros_prestamo(request):
    if not request.user.is_superuser:
        messages.error(request, "No tienes permiso para ver esta pantalla.")
        return redirect("dashboard_inicio")
    p = ParametrosPrestamo.obtener()
    campos = ["tasa_anual", "comision_apertura_pct", "iva_pct", "cobertura_minima",
              "morosidad_maxima_pct", "plazo_max_meses", "monto_max_pct_ingreso_anual", "capital_disponible"]
    if request.method == "POST":
        try:
            for c in campos:
                valor = request.POST.get(c, "").strip()
                setattr(p, c, int(valor) if c == "plazo_max_meses" else Decimal(valor))
            p.activo = request.POST.get("activo") == "on"
            p.full_clean()
            p.save()
            messages.success(request, "Parámetros guardados.")
        except Exception as exc:  # noqa: BLE001
            messages.error(request, f"Revisa los valores capturados: {exc}")
        return redirect("parametros_prestamo")
    return render(request, "prestamos/parametros.html", {"p": p})
