"""Pantallas de renta de espacios comerciales y promocionales."""
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .access import leasing_view
from .forms_espacios import ContratoEspacioForm, ExhibicionForm, LineasForm, SucursalForm
from .models import BitacoraAuditoria, ContratoEspacio, Exhibicion, Inmueble, LineaEspacio
from .services import espacios as es

VER = "leasing.view_contratoespacio"
E = ContratoEspacio.Estatus


def _msg(request, exc):
    if hasattr(exc, "message_dict"):
        textos = [m for v in exc.message_dict.values() for m in v]
    else:
        textos = exc.messages
    for t in textos:
        messages.error(request, t)


def _ctx(request, **kw):
    kw.update(empresa=request.empresa_leasing, seccion="espacios")
    return kw


def _contrato(request, pk):
    return get_object_or_404(
        ContratoEspacio.objects.de_empresa(request.empresa_leasing).select_related("cliente"), pk=pk)


def _puede(request, perm):
    return request.user.has_perm(f"leasing.{perm}")


# --------------------------------------------------------------------------
@leasing_view(VER)
def lista(request):
    e = request.empresa_leasing
    q = (request.GET.get("q") or "").strip()
    estatus = request.GET.get("estatus") or ""
    linea = request.GET.get("linea") or ""
    suc = request.GET.get("sucursal") or ""
    desde, hasta = request.GET.get("termino_desde") or "", request.GET.get("termino_hasta") or ""
    qs = ContratoEspacio.objects.de_empresa(e).select_related("cliente")
    if q:
        qs = qs.filter(Q(folio__icontains=q) | Q(cliente__razon_social__icontains=q) | Q(marca_giro__icontains=q))
    if estatus == "VENCIDO":
        qs = qs.filter(Q(estatus="VENCIDO") | Q(estatus="AUTORIZADO", fecha_termino__lte=date.today()))
    elif estatus == "AUTORIZADO":
        qs = qs.filter(estatus="AUTORIZADO").exclude(fecha_termino__lte=date.today())
    elif estatus in dict(E.choices):
        qs = qs.filter(estatus=estatus)
    if linea in dict(ContratoEspacio.Linea.choices):
        qs = qs.filter(linea_negocio=linea)
    if suc.isdigit():
        qs = qs.filter(lineas__sucursal_id=int(suc)).distinct()
    try:
        if desde:
            qs = qs.filter(fecha_termino__gte=date.fromisoformat(desde))
        if hasta:
            qs = qs.filter(fecha_termino__lte=date.fromisoformat(hasta))
    except ValueError:
        messages.error(request, "Fecha de filtro inválida.")
    total = qs.count()
    filas = list(qs.prefetch_related("lineas")[:300])
    for c in filas:
        c.estatus_ef = es.estatus_efectivo(c)
    return render(request, "leasing/espacios/lista.html", _ctx(
        request, filas=filas, total=total, q=q, estatus=estatus, linea=linea, suc=suc, desde=desde, hasta=hasta,
        estatuses=E.choices, lineas=ContratoEspacio.Linea.choices,
        sucursales=Inmueble.objects.de_empresa(e).order_by("clave"),
        puede_crear=_puede(request, "add_contratoespacio"), mes=date.today().strftime("%Y-%m"),
    ))


def _form_inicial(c):
    return {k: getattr(c, k) for k in ("tipo", "telefono", "email", "apoderado_legal", "seccion", "categoria",
                                       "subcategoria", "marca_giro", "caracteristicas", "comentarios",
                                       "tipo_facturacion", "tipo_periodo", "periodos", "fecha_firma", "fecha_inicio")} | {"cliente": c.cliente_id}


@leasing_view("leasing.add_contratoespacio")
def nuevo(request):
    e = request.empresa_leasing
    if request.method == "POST":
        form = ContratoEspacioForm(request.POST, empresa=e)
        if form.is_valid():
            try:
                cliente = form.cliente_final()
                c = es.guardar(e, request.user, form.datos(cliente), cliente)
            except ValidationError as exc:
                _msg(request, exc)
            else:
                messages.success(request, f"Contrato {c.folio} guardado como incompleto. Ahora agrega las líneas.")
                return redirect("leasing:espacio", c.pk)
    else:
        linea = request.GET.get("linea")
        tipo = ContratoEspacio.TIPOS_POR_LINEA.get(linea, ("ESPACIOS_COMERCIALES",))[0]
        form = ContratoEspacioForm(empresa=e, initial={
            "tipo": tipo, "fecha_firma": date.today(), "fecha_inicio": date.today(), "tipo_periodo": "MES",
            "tipo_facturacion": "MES", "seccion": "100 GERENCIA"})
    return render(request, "leasing/espacios/contrato.html", _ctx(request, form=form, c=None, folio_nuevo=es.siguiente_folio(e)))


@leasing_view(VER)
def contrato(request, pk):
    e = request.empresa_leasing
    c = _contrato(request, pk)
    puede_editar = _puede(request, "change_contratoespacio") and c.editable
    if request.method == "POST":
        if not puede_editar:
            raise PermissionDenied
        form = ContratoEspacioForm(request.POST, empresa=e, contrato=c)
        if form.is_valid():
            try:
                es.guardar(e, request.user, form.datos(form.cleaned_data["cliente"]), form.cleaned_data["cliente"], contrato=c)
            except ValidationError as exc:
                _msg(request, exc)
            else:
                messages.success(request, "Contrato actualizado.")
                return redirect("leasing:espacio", c.pk)
    else:
        form = ContratoEspacioForm(empresa=e, contrato=c, initial=_form_inicial(c))
    lineas = list(c.lineas.select_related("sucursal", "exhibicion"))
    return render(request, "leasing/espacios/contrato.html", _ctx(
        request, form=form, c=c, lineas=lineas, estatus_ef=es.estatus_efectivo(c), puede_editar=puede_editar,
        puede_autorizar=_puede(request, "autorizar_contratoespacio"), puede_crear=_puede(request, "add_contratoespacio"),
        form_lineas=LineasForm(empresa=e, linea=c.linea_negocio) if puede_editar else None,
        cobros=es.cobros(c), historial=BitacoraAuditoria.objects.filter(
            empresa=e, entidad="ContratoEspacio", entidad_id=str(c.pk)).order_by("-id")[:15],
    ))


@require_POST
@leasing_view("leasing.change_contratoespacio")
def lineas_crear(request, pk):
    c = _contrato(request, pk)
    form = LineasForm(request.POST, empresa=request.empresa_leasing, linea=c.linea_negocio)
    if form.is_valid():
        d = form.cleaned_data
        try:
            n = es.crear_lineas(c, request.user, sucursales_texto=d["sucursales"], todas=d["todas"],
                                exhibicion=d["exhibicion"], precio=d["precio"], cantidad=d["cantidad"])
            messages.success(request, f"{n} línea{'s' if n != 1 else ''} creada{'s' if n != 1 else ''}.")
        except ValidationError as exc:
            _msg(request, exc)
    else:
        messages.error(request, "Elige la exhibición y captura precio y cantidad.")
    return redirect("leasing:espacio", pk)


@require_POST
@leasing_view("leasing.change_contratoespacio")
def linea_actualizar(request, pk, lpk):
    ln = get_object_or_404(LineaEspacio.objects.de_empresa(request.empresa_leasing).select_related("sucursal", "contrato"),
                           pk=lpk, contrato_id=pk)
    try:
        es.actualizar_linea(ln, request.user, Decimal(request.POST.get("precio", "x")), Decimal(request.POST.get("cantidad", "x")))
        messages.success(request, "Línea actualizada.")
    except ArithmeticError:
        messages.error(request, "Captura un precio y una cantidad válidos.")
    except ValidationError as exc:
        _msg(request, exc)
    return redirect("leasing:espacio", pk)


@require_POST
@leasing_view("leasing.change_contratoespacio")
def linea_borrar(request, pk, lpk):
    ln = get_object_or_404(LineaEspacio.objects.de_empresa(request.empresa_leasing).select_related("sucursal", "contrato", "exhibicion"),
                           pk=lpk, contrato_id=pk)
    try:
        es.borrar_linea(ln, request.user)
        messages.success(request, "Línea eliminada.")
    except ValidationError as exc:
        _msg(request, exc)
    return redirect("leasing:espacio", pk)


@require_POST
@leasing_view("leasing.autorizar_contratoespacio")
def accion(request, pk, que):
    c = _contrato(request, pk)
    try:
        if que == "autorizar":
            es.autorizar(c, request.user)
            messages.success(request, "Contrato autorizado: ya sale en el archivo para Oracle AR.")
        elif que == "reabrir":
            es.regresar_a_incompleto(c, request.user)
            messages.success(request, "El contrato regresó a incompleto.")
        elif que == "cancelar":
            try:
                fecha = date.fromisoformat(request.POST.get("fecha") or date.today().isoformat())
            except ValueError:
                raise ValidationError("Fecha de cancelación inválida.") from None
            es.cancelar(c, request.user, fecha, request.POST.get("motivo", ""))
            messages.success(request, "Contrato cancelado.")
        else:
            raise PermissionDenied
    except ValidationError as exc:
        _msg(request, exc)
    return redirect("leasing:espacio", pk)


@require_POST
@leasing_view("leasing.add_contratoespacio")
def copiar(request, pk):
    try:
        n = es.copiar(_contrato(request, pk), request.user)
    except ValidationError as exc:
        _msg(request, exc)
        return redirect("leasing:espacio", pk)
    messages.success(request, f"Copia creada con el folio {n.folio}. Captura periodos y confirma las fechas.")
    return redirect("leasing:espacio", n.pk)


@leasing_view(VER)
def imprimir(request, pk):
    c = _contrato(request, pk)
    return render(request, "leasing/espacios/imprimir.html", {
        "c": c, "empresa": request.empresa_leasing, "lineas": c.lineas.select_related("sucursal", "exhibicion"),
        "borrador": c.estatus != E.AUTORIZADO,
    })


@leasing_view(VER)
def pagos(request, pk):
    c = _contrato(request, pk)
    return render(request, "leasing/espacios/pagos.html", {"c": c, "empresa": request.empresa_leasing, "cobros": es.cobros(c)})


@leasing_view("leasing.autorizar_contratoespacio")
def oracle(request):
    e = request.empresa_leasing
    try:
        y, m = (request.GET.get("mes") or date.today().strftime("%Y-%m")).split("-")
        periodo = date(int(y), int(m), 1)
    except ValueError:
        messages.error(request, "Mes inválido (usa AAAA-MM).")
        return redirect("leasing:espacios")
    filas, avisos = es.filas_para_oracle(e, periodo)
    BitacoraAuditoria.objects.create(
        empresa=e, usuario=request.user, accion="EXPORTAR_ESPACIOS_ORACLE", entidad="ContratoEspacio", entidad_id="",
        valor_nuevo={"periodo": f"{periodo:%Y-%m}", "filas": len(filas), "avisos": len(avisos)}, motivo="Archivo para Oracle AR")
    resp = HttpResponse("﻿" + es.a_csv(filas), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="espacios_{periodo:%Y-%m}.csv"'
    return resp


# --------------------------------------------------------------------------
# Catálogos
# --------------------------------------------------------------------------
@leasing_view(VER)
def exhibiciones(request):
    e = request.empresa_leasing
    puede = _puede(request, "add_exhibicion")
    if request.method == "POST":
        if not puede:
            raise PermissionDenied
        form = ExhibicionForm(request.POST, empresa=e)
        if form.is_valid():
            x = form.save(commit=False)
            x.empresa = e
            x.save()
            messages.success(request, "Exhibición agregada.")
            return redirect("leasing:espacios_exhibiciones")
    else:
        form = ExhibicionForm(empresa=e)
    return render(request, "leasing/espacios/exhibiciones.html", _ctx(
        request, form=form, items=Exhibicion.objects.de_empresa(e), puede=puede, subseccion="exhibiciones"))


@require_POST
@leasing_view("leasing.change_exhibicion")
def exhibicion_toggle(request, pk):
    x = get_object_or_404(Exhibicion.objects.de_empresa(request.empresa_leasing), pk=pk)
    x.activo = not x.activo
    x.save(update_fields=["activo", "actualizado_en"])
    return redirect("leasing:espacios_exhibiciones")


@leasing_view(VER)
def sucursales(request):
    e = request.empresa_leasing
    puede = _puede(request, "add_inmueble")
    if request.method == "POST":
        if not puede:
            raise PermissionDenied
        form = SucursalForm(request.POST, empresa=e)
        if form.is_valid():
            s = form.save(commit=False)
            s.empresa = e
            s.save()
            messages.success(request, "Sucursal agregada.")
            return redirect("leasing:espacios_sucursales")
    else:
        form = SucursalForm(empresa=e)
    return render(request, "leasing/espacios/sucursales.html", _ctx(
        request, form=form, items=Inmueble.objects.de_empresa(e).order_by("clave"), puede=puede,
        puede_editar=_puede(request, "change_inmueble"), subseccion="sucursales"))


@require_POST
@leasing_view("leasing.change_inmueble")
def sucursal_toggle(request, pk):
    s = get_object_or_404(Inmueble.objects.de_empresa(request.empresa_leasing), pk=pk)
    s.activo = not s.activo
    s.save(update_fields=["activo", "actualizado_en"])
    return redirect("leasing:espacios_sucursales")
