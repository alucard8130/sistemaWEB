"""Pantallas de comercialización: ocupar locales vacíos y renovar los que vencen."""
from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .access import leasing_view
from .forms_comercial import (
    ActividadForm, ArchivoLocalForm, FichaLocalForm, OportunidadNuevaForm, ProspectoForm, PropuestaForm,
)
from .models import (
    ArchivoLocal, Contrato, FichaLocal, Inmueble, Oportunidad, Prospecto, Unidad,
)
from .services import comercializacion as com
from .services import renta_referencia as rr

VER = "leasing.view_oportunidad"


def _msg(request, exc):
    if hasattr(exc, "message_dict"):
        texto = " ".join(m for v in exc.message_dict.values() for m in v)
    else:
        texto = " ".join(exc.messages)
    messages.error(request, texto)


def _ctx(request, **kw):
    kw.update(empresa=request.empresa_leasing, seccion="comercial")
    return kw


@leasing_view(VER)
def disponibilidad(request):
    e = request.empresa_leasing
    r = com.disponibilidad(e)
    inm = request.GET.get("inmueble") or ""
    if inm.isdigit():
        for g in ("vacios", "vencen_90", "vencen_180", "vencidos_ocupados"):
            r[g] = [i for i in r[g] if i["unidad"].inmueble_id == int(inm)]
    return render(request, "leasing/comercial/disponibilidad.html", _ctx(
        request, r=r, inmuebles=Inmueble.objects.de_empresa(e).order_by("clave"), inmueble=inm,
        puede_abrir=request.user.has_perm("leasing.add_oportunidad"), subseccion="disponibilidad",
    ))


@leasing_view(VER)
def local(request, pk):
    e = request.empresa_leasing
    u = get_object_or_404(Unidad.objects.de_empresa(e).select_related("inmueble"), pk=pk)
    ficha = FichaLocal.objects.filter(unidad=u).first()
    puede_editar = request.user.has_perm("leasing.change_fichalocal") and request.user.has_perm("leasing.add_fichalocal")
    if request.method == "POST":
        if not puede_editar:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        form = FichaLocalForm(request.POST, instance=ficha or FichaLocal(empresa=e, unidad=u), empresa=e)
        if form.is_valid():
            form.save()
            messages.success(request, "Ficha del local guardada.")
            return redirect("leasing:comercial_local", pk=u.pk)
    else:
        form = FichaLocalForm(instance=ficha, empresa=e)
    item = next((i for g in com.disponibilidad(e).values() if isinstance(g, list) for i in g if i["unidad"].pk == u.pk), None)
    return render(request, "leasing/comercial/local.html", _ctx(
        request, u=u, ficha=ficha, form=form, puede_editar=puede_editar, item=item,
        archivos=ficha.archivos.all() if ficha else [], form_archivo=ArchivoLocalForm(),
        ref=rr.referencia(e, u, ficha.renta_pedida if ficha else None),
        oportunidades=u.oportunidades.select_related("prospecto").order_by("-actualizado_en")[:20],
        puede_abrir=request.user.has_perm("leasing.add_oportunidad"), subseccion="disponibilidad",
    ))


@require_POST
@leasing_view("leasing.add_archivolocal")
def local_archivo(request, pk):
    e = request.empresa_leasing
    u = get_object_or_404(Unidad.objects.de_empresa(e), pk=pk)
    form = ArchivoLocalForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, " ".join(m for v in form.errors.values() for m in v))
        return redirect("leasing:comercial_local", pk=u.pk)
    ficha, _ = FichaLocal.objects.get_or_create(empresa=e, unidad=u)
    ArchivoLocal.objects.create(
        empresa=e, ficha=ficha, tipo=form.cleaned_data["tipo"], titulo=form.cleaned_data["titulo"],
        archivo=form.cleaned_data["archivo"], subido_por=request.user,
    )
    messages.success(request, "Archivo agregado a la ficha.")
    return redirect("leasing:comercial_local", pk=u.pk)


@require_POST
@leasing_view("leasing.delete_archivolocal")
def local_archivo_borrar(request, pk):
    a = get_object_or_404(ArchivoLocal.objects.de_empresa(request.empresa_leasing), pk=pk)
    unidad = a.ficha.unidad_id
    a.archivo.delete(save=False)
    a.delete()
    messages.success(request, "Archivo eliminado.")
    return redirect("leasing:comercial_local", pk=unidad)


# --------------------------------------------------------------------------
# Oportunidades
# --------------------------------------------------------------------------
@leasing_view(VER)
def oportunidades(request):
    e = request.empresa_leasing
    tipo = request.GET.get("tipo") or ""
    inm = request.GET.get("inmueble") or ""
    q = (request.GET.get("q") or "").strip()
    qs = Oportunidad.objects.de_empresa(e).select_related("unidad__inmueble", "prospecto", "contrato_origen")
    if tipo in dict(Oportunidad.Tipo.choices):
        qs = qs.filter(tipo=tipo)
    if inm.isdigit():
        qs = qs.filter(unidad__inmueble_id=int(inm))
    if q:
        qs = qs.filter(Q(prospecto__nombre_comercial__icontains=q) | Q(unidad__clave__icontains=q)
                       | Q(unidad__inmueble__nombre__icontains=q) | Q(contrato_origen__folio__icontains=q))
    hoy = date.today()
    reciente = hoy - timedelta(days=90)
    columnas = []
    for et in Oportunidad.ABIERTAS:
        filas = list(qs.filter(etapa=et).order_by("proxima_accion_fecha", "-actualizado_en"))
        columnas.append({"etapa": et, "nombre": Oportunidad.Etapa(et).label, "filas": filas})
    cerradas = qs.filter(etapa__in=("GANADA", "PERDIDA"), fecha_cierre__gte=reciente).order_by("-fecha_cierre")[:30]
    return render(request, "leasing/comercial/oportunidades.html", _ctx(
        request, columnas=columnas, cerradas=cerradas, tipo=tipo, inmueble=inm, q=q, hoy=hoy,
        inmuebles=Inmueble.objects.de_empresa(e).order_by("clave"), tipos=Oportunidad.Tipo.choices,
        puede_abrir=request.user.has_perm("leasing.add_oportunidad"), subseccion="oportunidades",
    ))


@leasing_view("leasing.add_oportunidad")
def oportunidad_nueva(request):
    e = request.empresa_leasing
    if request.method == "POST":
        form = OportunidadNuevaForm(request.POST, empresa=e)
        if form.is_valid():
            try:
                p = form.prospecto_resultante()
                op = com.crear_oportunidad(e, request.user, form.cleaned_data["unidad"], p)
            except ValidationError as exc:
                _msg(request, exc)
            else:
                messages.success(request, "Oportunidad abierta.")
                return redirect("leasing:comercial_oportunidad", pk=op.pk)
    else:
        ini = {}
        if (request.GET.get("unidad") or "").isdigit():
            ini["unidad"] = request.GET["unidad"]
        form = OportunidadNuevaForm(empresa=e, initial=ini)
    return render(request, "leasing/comercial/oportunidad_nueva.html", _ctx(request, form=form, subseccion="oportunidades"))


@leasing_view(VER)
def oportunidad(request, pk):
    e = request.empresa_leasing
    op = get_object_or_404(
        Oportunidad.objects.de_empresa(e).select_related("unidad__inmueble", "prospecto", "contrato", "contrato_origen"), pk=pk
    )
    puede_editar = request.user.has_perm("leasing.change_oportunidad") and op.abierta
    if request.method == "POST":
        if not puede_editar:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        form = PropuestaForm(request.POST, instance=op, empresa=e)
        if form.is_valid():
            form.save()
            messages.success(request, "Propuesta guardada.")
            return redirect("leasing:comercial_oportunidad", pk=op.pk)
    else:
        form = PropuestaForm(instance=op, empresa=e)
    return render(request, "leasing/comercial/oportunidad.html", _ctx(
        request, op=op, form=form, puede_editar=puede_editar,
        puede_convertir=request.user.has_perm("leasing.convertir_oportunidad") and op.abierta and not op.contrato_id,
        etapas=[(k, n) for k, n in Oportunidad.Etapa.choices if k in Oportunidad.ABIERTAS and k != op.etapa],
        actividades=op.actividades.select_related("usuario")[:50], form_actividad=ActividadForm(),
        hoy=date.today(), subseccion="oportunidades",
        ref=rr.referencia(e, op.unidad, op.renta_propuesta or op.renta_pedida),
    ))


def _op(request, pk):
    return get_object_or_404(Oportunidad.objects.de_empresa(request.empresa_leasing), pk=pk)


@require_POST
@leasing_view("leasing.change_oportunidad")
def oportunidad_etapa(request, pk):
    op = _op(request, pk)
    try:
        com.mover_etapa(op, request.POST.get("etapa", ""), request.user, request.POST.get("motivo", ""))
    except ValidationError as exc:
        _msg(request, exc)
    else:
        messages.success(request, f"Oportunidad en «{op.get_etapa_display()}».")
    return redirect("leasing:comercial_oportunidad", pk=op.pk)


@require_POST
@leasing_view("leasing.change_oportunidad")
def oportunidad_actividad(request, pk):
    op = _op(request, pk)
    form = ActividadForm(request.POST)
    if op.abierta and form.is_valid():
        com.registrar_actividad(op, request.user, form.cleaned_data["tipo"], form.cleaned_data["texto"])
        messages.success(request, "Actividad registrada.")
    else:
        messages.error(request, "No se pudo registrar la actividad.")
    return redirect("leasing:comercial_oportunidad", pk=op.pk)


@require_POST
@leasing_view("leasing.convertir_oportunidad")
def oportunidad_convertir(request, pk):
    op = _op(request, pk)
    try:
        c = com.convertir_a_contrato(op, request.user) if op.tipo == "NUEVA" else com.convertir_renovacion(op, request.user)
    except ValidationError as exc:
        _msg(request, exc)
        return redirect("leasing:comercial_oportunidad", pk=op.pk)
    if request.user.has_perm("leasing.view_contrato"):
        messages.success(request, f"Contrato {c.folio} creado en borrador. Revísalo y sube el contrato firmado para activarlo.")
        return redirect("leasing:contrato", pk=c.pk)
    messages.success(request, f"Contrato {c.folio} creado en borrador; el área de arrendamientos lo revisa y lo activa.")
    return redirect("leasing:comercial_oportunidad", pk=op.pk)


# --------------------------------------------------------------------------
# Renovaciones, indicadores, prospectos
# --------------------------------------------------------------------------
@leasing_view(VER)
def renovaciones(request):
    e = request.empresa_leasing
    filas = com.renovaciones(e)
    return render(request, "leasing/comercial/renovaciones.html", _ctx(
        request, filas=filas, hoy=date.today(), sin_seguimiento=sum(1 for f in filas if not f["oportunidad"]),
        puede_abrir=request.user.has_perm("leasing.add_oportunidad"), subseccion="renovaciones",
    ))


@require_POST
@leasing_view("leasing.add_oportunidad")
def renovacion_abrir(request, pk):
    e = request.empresa_leasing
    c = get_object_or_404(Contrato.objects.de_empresa(e), pk=pk)
    cu = c.version_vigente.unidades.select_related("unidad").first() if c.version_vigente else None
    if cu is None:
        messages.error(request, "El contrato no tiene local.")
        return redirect("leasing:comercial_renovaciones")
    try:
        op = com.crear_oportunidad(e, request.user, cu.unidad, None, tipo="RENOVACION", contrato_origen=c)
    except ValidationError as exc:
        _msg(request, exc)
        return redirect("leasing:comercial_renovaciones")
    messages.success(request, f"Seguimiento de renovación abierto para {c.folio}.")
    return redirect("leasing:comercial_oportunidad", pk=op.pk)


@leasing_view(VER)
def indicadores(request):
    e = request.empresa_leasing
    return render(request, "leasing/comercial/indicadores.html", _ctx(
        request, i=com.indicadores(e), subseccion="indicadores",
        etapas=dict(Oportunidad.Etapa.choices),
    ))


@leasing_view(VER)
def prospectos(request):
    e = request.empresa_leasing
    q = (request.GET.get("q") or "").strip()
    qs = Prospecto.objects.de_empresa(e)
    if q:
        qs = qs.filter(Q(nombre_comercial__icontains=q) | Q(razon_social__icontains=q) | Q(contacto__icontains=q))
    return render(request, "leasing/comercial/prospectos.html", _ctx(
        request, prospectos=qs.order_by("nombre_comercial")[:300], q=q, subseccion="prospectos",
    ))


@leasing_view(VER)
def prospecto(request, pk):
    e = request.empresa_leasing
    p = get_object_or_404(Prospecto.objects.de_empresa(e), pk=pk)
    puede_editar = request.user.has_perm("leasing.change_prospecto")
    if request.method == "POST":
        if not puede_editar:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        form = ProspectoForm(request.POST, instance=p, empresa=e)
        if form.is_valid():
            form.save()
            messages.success(request, "Prospecto actualizado.")
            return redirect("leasing:comercial_prospecto", pk=p.pk)
    else:
        form = ProspectoForm(instance=p, empresa=e)
    return render(request, "leasing/comercial/prospecto.html", _ctx(
        request, p=p, form=form, puede_editar=puede_editar,
        oportunidades=p.oportunidades.select_related("unidad__inmueble"), subseccion="prospectos",
    ))
