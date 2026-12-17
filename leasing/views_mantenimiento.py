"""Mantenimiento: reportar, bandeja del gerente central, atención, cierre y cobro al locatario."""
from datetime import date

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .access import leasing_view
from .forms_mantenimiento import AtenderForm, CerrarForm, CobrarForm, ReporteForm
from .models import EnlaceReporte, Incidencia, Unidad
from .services import mantenimiento as man
from .services import mantenimiento_analisis as ana

VER = "leasing.view_incidencia"


def _msg(request, exc):
    if hasattr(exc, "message_dict"):
        texto = " ".join(m for v in exc.message_dict.values() for m in v)
    else:
        texto = " ".join(exc.messages)
    messages.error(request, texto)


def _gestor(request):
    if not man.es_gestor(request.user):
        raise PermissionDenied


@leasing_view(VER)
def bandeja(request):
    e = request.empresa_leasing
    estado = request.GET.get("estado") or "abiertas"
    prioridad = request.GET.get("prioridad") or ""
    inmueble = request.GET.get("inmueble") or ""
    solo_vencidas = request.GET.get("vencidas") == "1"
    base = man.incidencias_visibles(request.user, e).select_related("inmueble", "unidad", "proveedor", "contrato")
    qs = base
    if estado == "abiertas":
        qs = qs.filter(estado__in=man.ABIERTAS)
    elif estado in dict(Incidencia.Estado.choices):
        qs = qs.filter(estado=estado)
    if prioridad in dict(Incidencia.Prioridad.choices):
        qs = qs.filter(prioridad=prioridad)
    if inmueble.isdigit():
        qs = qs.filter(inmueble_id=int(inmueble))
    hoy = date.today()
    filas = list(qs.order_by("-fecha_reporte", "-id")[:300])
    for i in filas:
        i.limite, i.es_vencida = man.fecha_limite(i), man.vencida(i, hoy)
    if solo_vencidas:
        filas = [i for i in filas if i.es_vencida]
    resumen = {
        r["naturaleza_gasto"]: r
        for r in qs.values("naturaleza_gasto").annotate(n=Count("id"), est=Sum("costo_estimado"), real=Sum("costo_real"))
    }
    abiertas = list(base.filter(estado__in=man.ABIERTAS))
    return render(request, "leasing/incidencias.html", {
        "empresa": e, "incidencias": filas, "estado": estado, "prioridad": prioridad, "inmueble": inmueble,
        "solo_vencidas": solo_vencidas, "estados": Incidencia.Estado.choices,
        "prioridades": Incidencia.Prioridad.choices, "resumen": resumen, "seccion": "incidencias",
        "inmuebles": man.inmuebles_permitidos(request.user, e).order_by("clave"),
        "n_abiertas": len(abiertas), "n_vencidas": sum(man.vencida(i, hoy) for i in abiertas),
        "n_urgentes": sum(i.prioridad == "URGENTE" for i in abiertas),
        "puede_reportar": request.user.has_perm("leasing.add_incidencia"),
        "recurrentes": ana.recurrentes(request.user, e),
    })


@leasing_view("leasing.add_incidencia")
def nueva(request):
    e = request.empresa_leasing
    inicial = {}
    u = request.GET.get("unidad")
    if u and u.isdigit():
        inicial["unidad"] = int(u)
    if request.method == "POST":
        form = ReporteForm(request.POST, empresa=e, usuario=request.user)
        if form.is_valid():
            d = form.cleaned_data
            try:
                inc = man.reportar(
                    e, request.user, inmueble=d["inmueble"], unidad=d["unidad"], tipo=d["tipo"],
                    prioridad=d["prioridad"], descripcion=d["descripcion"], origen=d["origen"],
                    nombre=d["reportante_nombre"], contacto=d["reportante_contacto"],
                    fotos=request.FILES.getlist("fotos"),
                )
            except ValidationError as exc:
                _msg(request, exc)
            else:
                messages.success(request, f"Reporte #{inc.pk} registrado. Mantenimiento ya lo tiene en su bandeja.")
                return redirect("leasing:incidencia", inc.pk)
    else:
        form = ReporteForm(empresa=e, usuario=request.user, initial=inicial)
    return render(request, "leasing/incidencia_nueva.html", {"empresa": e, "form": form, "seccion": "incidencias"})


def _incidencia(request, pk):
    return get_object_or_404(
        man.incidencias_visibles(request.user, request.empresa_leasing)
        .select_related("inmueble", "unidad", "proveedor", "contrato", "partida_recuperacion"), pk=pk)


@leasing_view(VER)
def detalle(request, pk):
    inc = _incidencia(request, pk)
    e = request.empresa_leasing
    gestor = man.es_gestor(request.user)
    abierta = inc.estado in man.ABIERTAS
    atender = AtenderForm(empresa=e, initial={
        "prioridad": inc.prioridad, "ejecutor": inc.ejecutor, "proveedor": inc.proveedor_id,
        "naturaleza": inc.naturaleza_gasto, "responsable_costo": inc.responsable_costo,
        "costo_estimado": inc.costo_estimado, "fecha_compromiso": inc.fecha_compromiso,
    }) if gestor and abierta else None
    cerrar = CerrarForm(initial={"responsable_costo": inc.responsable_costo, "costo_real": inc.costo_estimado}) \
        if gestor and abierta else None
    puede_cobrar = (
        request.user.has_perm("leasing.cobrar_reparacion") and inc.estado == "CERRADA"
        and inc.responsable_costo in ("ARRENDATARIO", "COMPARTIDO") and not inc.partida_recuperacion_id
    )
    sug = ana.sugerir_clasificacion(inc.descripcion) if gestor and abierta else None
    if sug and (sug["tipo"], sug["prioridad"]) == (inc.tipo, inc.prioridad):
        sug = None  # ya coincide: no hay nada que sugerir
    if sug:
        sug["tipo_nombre"] = dict(Incidencia.Tipo.choices)[sug["tipo"]]
        sug["prioridad_nombre"] = dict(Incidencia.Prioridad.choices)[sug["prioridad"]]
    return render(request, "leasing/incidencia.html", {
        "sugerencia": sug, "hist": ana.historial(inc),
        "empresa": e, "inc": inc, "seccion": "incidencias", "gestor": gestor, "abierta": abierta,
        "atender": atender, "cerrar": cerrar, "cobrar": CobrarForm(initial={"monto": inc.costo_real}) if puede_cobrar else None,
        "limite": man.fecha_limite(inc), "es_vencida": man.vencida(inc),
        "fotos_reporte": inc.fotos.filter(momento="REPORTE"), "fotos_cierre": inc.fotos.filter(momento="CIERRE"),
    })


@require_POST
@leasing_view(VER)
def atender(request, pk):
    _gestor(request)
    inc = _incidencia(request, pk)
    form = AtenderForm(request.POST, empresa=request.empresa_leasing)
    if form.is_valid():
        d = form.cleaned_data
        try:
            man.atender(inc, request.user, prioridad=d["prioridad"], ejecutor=d["ejecutor"], proveedor=d["proveedor"],
                        naturaleza=d["naturaleza"], responsable_costo=d["responsable_costo"],
                        costo_estimado=d["costo_estimado"], fecha_compromiso=d["fecha_compromiso"])
            messages.success(request, "Incidencia en proceso.")
        except ValidationError as exc:
            _msg(request, exc)
    else:
        messages.error(request, "Revisa los datos de la atención.")
    return redirect("leasing:incidencia", pk)


@require_POST
@leasing_view(VER)
def reclasificar(request, pk):
    _gestor(request)
    inc = _incidencia(request, pk)
    try:
        ana.aplicar_clasificacion(inc, request.user, request.POST.get("tipo", ""), request.POST.get("prioridad", ""))
        messages.success(request, "Clasificación actualizada.")
    except ValidationError as exc:
        _msg(request, exc)
    return redirect("leasing:incidencia", pk)


@require_POST
@leasing_view(VER)
def cerrar(request, pk):
    _gestor(request)
    inc = _incidencia(request, pk)
    form = CerrarForm(request.POST)
    if form.is_valid():
        d = form.cleaned_data
        try:
            man.cerrar(inc, request.user, resolucion=d["resolucion"], costo_real=d["costo_real"],
                       responsable_costo=d["responsable_costo"], fotos=request.FILES.getlist("fotos"))
            messages.success(request, "Incidencia cerrada.")
            if inc.responsable_costo in ("ARRENDATARIO", "COMPARTIDO"):
                messages.info(request, "Es responsabilidad del locatario: arrendamientos puede cobrarla como recuperación de reparaciones.")
        except ValidationError as exc:
            _msg(request, exc)
    else:
        messages.error(request, "Indica qué se hizo y el costo real.")
    return redirect("leasing:incidencia", pk)


@require_POST
@leasing_view(VER)
def cancelar(request, pk):
    _gestor(request)
    try:
        man.cancelar(_incidencia(request, pk), request.user, request.POST.get("motivo", ""))
        messages.success(request, "Incidencia cancelada.")
    except ValidationError as exc:
        _msg(request, exc)
    return redirect("leasing:incidencia", pk)


@require_POST
@leasing_view("leasing.cobrar_reparacion")
def cobrar(request, pk):
    inc = _incidencia(request, pk)
    form = CobrarForm(request.POST)
    if form.is_valid():
        try:
            p = man.cobrar_recuperacion(inc, request.user, form.cleaned_data["monto"])
            messages.success(request, f"Se agregó al calendario del contrato {p.contrato.folio} (${p.monto}). Falta aprobarla.")
        except ValidationError as exc:
            _msg(request, exc)
    return redirect("leasing:incidencia", pk)


@require_POST
@leasing_view(VER)
def foto(request, pk):
    inc = _incidencia(request, pk)
    if not (man.es_gestor(request.user) or request.user.has_perm("leasing.add_incidencia")):
        raise PermissionDenied
    try:
        archivos = request.FILES.getlist("fotos")
        if not archivos:
            raise ValidationError("Elige al menos una foto.")
        for f in archivos:
            man.agregar_foto(inc, f, request.user, "REPORTE")
        messages.success(request, "Foto agregada.")
    except ValidationError as exc:
        _msg(request, exc)
    return redirect("leasing:incidencia", pk)


# --------------------------------------------------------------------------
# Enlace público para el locatario (sin login)
# --------------------------------------------------------------------------
TIPOS_PUBLICOS = [(k, n) for k, n in Incidencia.Tipo.choices if k != "SEGURIDAD"]
LIMITE_IP_HORA = 5
LIMITE_ENLACE_DIA = 20


def _ip(request):
    return request.META.get("REMOTE_ADDR", "?")


def _excedido(clave, limite, segundos):
    n = cache.get(clave, 0)
    if n >= limite:
        return True
    cache.set(clave, n + 1, segundos)
    return False


def reporte_publico(request, token):
    enlace = EnlaceReporte.objects.select_related("unidad__inmueble", "empresa").filter(token=token, activo=True).first()
    if enlace is None:
        raise Http404
    u = enlace.unidad
    ctx = {"local": f"{u.inmueble.nombre} · local {u.clave}", "tipos": TIPOS_PUBLICOS, "datos": {}}
    if request.method == "POST":
        p = request.POST
        ctx["datos"] = p
        if p.get("web"):  # campo trampa para bots
            return render(request, "leasing/reporte_publico.html", {**ctx, "listo": True, "folio": "—"})
        foto_ = request.FILES.get("foto")
        if _excedido(f"rep-ip-{_ip(request)}", LIMITE_IP_HORA, 3600) or \
           _excedido(f"rep-tok-{enlace.pk}", LIMITE_ENLACE_DIA, 86400):
            ctx["error"] = "Se recibieron demasiados reportes. Intenta más tarde o llama a la administración."
        elif not p.get("nombre", "").strip() or not p.get("contacto", "").strip():
            ctx["error"] = "Escribe tu nombre y un teléfono o correo para poder contactarte."
        elif p.get("tipo") not in dict(TIPOS_PUBLICOS):
            ctx["error"] = "Elige el tipo de falla."
        else:
            try:
                inc = man.reportar(
                    enlace.empresa, None, unidad=u, tipo=p["tipo"], prioridad="MEDIA",
                    descripcion=p.get("descripcion", ""), origen="LOCATARIO",
                    nombre=p["nombre"].strip(), contacto=p["contacto"].strip(), fotos=[foto_] if foto_ else [],
                )
            except ValidationError as exc:
                ctx["error"] = " ".join(exc.messages)
            else:
                return render(request, "leasing/reporte_publico.html", {**ctx, "listo": True, "folio": inc.pk})
    return render(request, "leasing/reporte_publico.html", ctx)
