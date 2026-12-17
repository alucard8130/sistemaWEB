"""Pantallas del ERP inmobiliario (segmento 'arrendamiento').

Todas las consultas se filtran por la empresa del usuario (``.de_empresa``). Las acciones
(activar, aprobar, generar calendario) son POST, validan permisos de Django y quedan en la
bitácora de auditoría.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .access import leasing_view
from .forms import ContratoLocalForm, ConvenioForm, DocumentoForm, datos_desde_contrato_borrador, inicial_desde_datos
from .models import (
    BitacoraAuditoria,
    Contrato,
    ContratoVersion,
    Documento,
    Garantia,
    Incidencia,
    IndiceValor,
    Obligacion,
    PartidaCalendario,
)
from .services.calendario import generar_calendario, generar_calendario_contrato, mas_meses
from .services.convenios import ESTADOS_CON_CONVENIO, crear_convenio, montos_vigentes
from .services.impresion import ImpresionNoDisponible, contrato_docx, valores as _valores_impresion
from .services import importador_rentroll as rr
from .services import oracle_ar
from .services.comercializacion import cerrar_por_contrato as cerrar_oportunidades_por_contrato
from .services.contratos import (
    TRANSICIONES,
    activar_carga_inicial,
    cambiar_estado,
    cerrar_padre_al_renovar,
    copiar_contrato,
    guardar_contrato,
)

ROLES_INGRESO = ("INGRESO", "SUBARRIENDO")


def _bitacora(request, accion, entidad, entidad_id, anterior=None, nuevo=None, motivo=""):
    BitacoraAuditoria.objects.create(
        empresa=request.empresa_leasing, usuario=request.user, accion=accion, entidad=entidad,
        entidad_id=str(entidad_id), valor_anterior=anterior, valor_nuevo=nuevo, motivo=motivo,
        ip=request.META.get("REMOTE_ADDR") or None,
    )


def _volver(request, defecto):
    destino = request.POST.get("next") or ""
    if destino.startswith("/leasing/") and url_has_allowed_host_and_scheme(destino, request.get_host()):
        return redirect(destino)
    return redirect(defecto)


def _suma(qs):
    return qs.aggregate(t=Sum("monto"))["t"] or Decimal("0")


# --------------------------------------------------------------------------
# Inicio
# --------------------------------------------------------------------------
@leasing_view(("leasing.view_contrato", "leasing.view_oportunidad", "leasing.view_incidencia", "leasing.view_contratoespacio"))
def inicio(request):
    if not request.user.has_perm("leasing.view_contrato"):
        if request.user.has_perm("leasing.view_oportunidad"):
            return redirect("leasing:comercial")  # usuarios de comercialización
        if request.user.has_perm("leasing.view_contratoespacio"):
            return redirect("leasing:espacios")  # renta de espacios
        return redirect("leasing:incidencias")  # mantenimiento / reportantes
    e = request.empresa_leasing
    hoy = date.today()
    mes_ini = hoy.replace(day=1)
    mes_sig = mas_meses(mes_ini, 1)

    contratos = Contrato.objects.de_empresa(e)
    partidas = PartidaCalendario.objects.de_empresa(e).exclude(estado="CANCELADA")
    del_mes = partidas.filter(periodo__gte=mes_ini, periodo__lt=mes_sig)

    por_vencer = (
        ContratoVersion.objects.de_empresa(e)
        .filter(es_vigente=True, contrato__estado__in=["ACTIVO", "EN_RENOVACION"],
                fecha_fin__range=(hoy, hoy + timedelta(days=90)))
        .select_related("contrato").order_by("fecha_fin")
    )
    por_aprobar = (
        partidas.filter(estado="PROYECTADA", fecha_vencimiento__lte=hoy + timedelta(days=30))
        .select_related("contrato", "termino__concepto").order_by("fecha_vencimiento")
    )
    obligaciones = [
        o for o in Obligacion.objects.de_empresa(e)
        .filter(estado__in=["PENDIENTE", "VENCIDA"], fecha_limite__lte=hoy + timedelta(days=365))
        .select_related("contrato")[:200]
        if (o.fecha_limite - hoy).days <= o.dias_anticipacion_alerta
    ]
    garantias = (
        Garantia.objects.de_empresa(e)
        .filter(activa=True, vigencia_fin__isnull=False, vigencia_fin__lte=hoy + timedelta(days=60))
        .select_related("contrato").order_by("vigencia_fin")
    )
    inc = Incidencia.objects.de_empresa(e).filter(estado__in=["ABIERTA", "EN_PROCESO"])

    vigentes_activos = ContratoVersion.objects.de_empresa(e).filter(
        es_vigente=True, contrato__estado__in=["ACTIVO", "EN_RENOVACION"], fecha_fin__gte=hoy)
    vencimientos = {
        "d90": vigentes_activos.filter(fecha_fin__lte=hoy + timedelta(days=90)).count(),
        "d180": vigentes_activos.filter(fecha_fin__gt=hoy + timedelta(days=90),
                                        fecha_fin__lte=hoy + timedelta(days=180)).count(),
    }
    ocupados = (
        ContratoVersion.objects.de_empresa(e)
        .filter(es_vigente=True, contrato__estado="VENCIDO_OCUPADO")
        .select_related("contrato").order_by("fecha_fin")
    )
    ultimo_inpc = IndiceValor.objects.filter(indice="INPC").order_by("-periodo").first()
    inpc_aviso = None
    if ultimo_inpc is None:
        inpc_aviso = "No hay valores de INPC cargados."
    else:
        # El INEGI publica el INPC de un mes a mediados del siguiente: se espera el de hace 2 meses o más reciente.
        esperado = mas_meses(mes_ini, -2)
        if ultimo_inpc.periodo < esperado:
            inpc_aviso = f"El último INPC cargado es de {ultimo_inpc.periodo:%m/%Y}; ya debería estar el de {esperado:%m/%Y}."

    ctx = {
        "empresa": e,
        "kpi": {
            "activos": contratos.filter(estado="ACTIVO").count(),
            "borradores": contratos.filter(estado="BORRADOR").count(),
            "ingresos_mes": _suma(del_mes.filter(contrato__rol__in=ROLES_INGRESO)),
            "egresos_mes": _suma(del_mes.filter(contrato__rol="EGRESO")),
            "por_vencer": por_vencer.count(),
            "por_aprobar": por_aprobar.count(),
            "incidencias": inc.count(),
            "urgentes": inc.filter(prioridad="URGENTE").count(),
        },
        "mes": mes_ini,
        "vencimientos": vencimientos,
        "lista_ocupados": ocupados[:8],
        "n_ocupados": ocupados.count(),
        "inpc_aviso": inpc_aviso,
        "ultimo_inpc": ultimo_inpc,
        "lista_vencer": por_vencer[:8],
        "lista_aprobar": por_aprobar[:8],
        "lista_obligaciones": obligaciones[:8],
        "lista_garantias": garantias[:8],
        "hoy": hoy,
        "seccion": "inicio",
    }
    return render(request, "leasing/inicio.html", ctx)


# --------------------------------------------------------------------------
# Contratos
# --------------------------------------------------------------------------
@leasing_view()
def contratos_lista(request):
    e = request.empresa_leasing
    q = (request.GET.get("q") or "").strip()
    rol = request.GET.get("rol") or ""
    estado = request.GET.get("estado") or ""

    qs = Contrato.objects.de_empresa(e)
    if rol in dict(Contrato.Rol.choices):
        qs = qs.filter(rol=rol)
    if estado in dict(Contrato.Estado.choices):
        qs = qs.filter(estado=estado)
    if q:
        qs = qs.filter(
            Q(folio__icontains=q)
            | Q(partes__contraparte__razon_social__icontains=q)
            | Q(versiones__unidades__unidad__clave__icontains=q)
            | Q(versiones__unidades__unidad__inmueble__nombre__icontains=q)
        ).distinct()
    qs = qs.prefetch_related(
        "versiones__unidades__unidad__inmueble", "versiones__terminos__concepto", "partes__contraparte"
    ).order_by("folio")

    pagina = Paginator(qs, 25).get_page(request.GET.get("page"))
    filas = []
    for c in pagina:
        v = next((x for x in c.versiones.all() if x.es_vigente), None)
        unidad = next(iter(v.unidades.all()), None) if v else None
        renta = None
        if v:
            for t in v.terminos.all():
                if t.concepto.tipo == "RENTA":
                    renta = t.monto
                    break
        contraparte = next(
            (p.contraparte for p in c.partes.all()
             if p.rol_parte == ("ARRENDADOR" if c.rol == "EGRESO" else "ARRENDATARIO")),
            None,
        )
        filas.append({"c": c, "v": v, "unidad": unidad.unidad if unidad else None,
                      "renta": renta, "contraparte": contraparte})

    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "leasing/contratos.html", {
        "empresa": e, "pagina": pagina, "filas": filas, "q": q, "rol": rol, "estado": estado,
        "roles": Contrato.Rol.choices, "estados": Contrato.Estado.choices,
        "qs_filtros": params.urlencode(), "seccion": "contratos",
    })


def _faltantes_impresion(c):
    if c.tipo != "LOCAL" or not c.version_vigente:
        return []
    return _valores_impresion(c)[1]


@leasing_view()
def contrato_imprimir(request, pk):
    """Descarga el contrato en Word, armado desde el machote que corresponde."""
    c = get_object_or_404(Contrato.objects.de_empresa(request.empresa_leasing), pk=pk)
    try:
        contenido, _ = contrato_docx(c)
    except ImpresionNoDisponible as exc:
        messages.error(request, str(exc))
        return redirect("leasing:contrato", pk=c.pk)
    r = HttpResponse(contenido, content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    r["Content-Disposition"] = f'attachment; filename="contrato_{c.folio}.docx"'
    return r


@leasing_view()
def contrato_detalle(request, pk):
    e = request.empresa_leasing
    c = get_object_or_404(Contrato.objects.de_empresa(e), pk=pk)
    v = c.version_vigente
    hoy = date.today()

    terminos = (v.terminos.select_related("concepto").prefetch_related("escaladores") if v else [])
    unidades = (v.unidades.select_related("unidad__inmueble") if v else [])
    m2_total = sum((u.m2_asignados for u in unidades), Decimal("0"))

    maestro = c.maestro if c.rol == "SUBARRIENDO" else None
    relacion = getattr(c, "relacion_maestro", None) if c.rol == "SUBARRIENDO" else None
    subs = []
    m2_subs = Decimal("0")
    if c.rol == "EGRESO":
        subs = list(c.relaciones_sub.select_related("sub").all())
        m2_subs = sum((r.m2_asignados for r in subs), Decimal("0"))

    partidas = list(c.partidas.select_related("termino__concepto").order_by("periodo", "id"))
    proxima = next((p for p in partidas if p.periodo >= hoy.replace(day=1)), None)
    if v is None:
        hasta_default = hoy
    elif c.estado == "VENCIDO_OCUPADO":
        hasta_default = mas_meses(hoy, 1)  # vencido-ocupado: mes a mes, no por adelantado
    else:
        hasta_default = min(filter(None, [v.fecha_fin, mas_meses(hoy, 24)]))

    puede_activar, motivo_activar = c.puede_activarse() if c.estado == "BORRADOR" else (False, "")
    u = request.user
    return render(request, "leasing/contrato_detalle.html", {
        "empresa": e, "c": c, "v": v, "versiones": c.versiones.order_by("-numero"),
        "partes": c.partes.select_related("contraparte"), "terminos": terminos, "unidades": unidades,
        "m2_total": m2_total, "maestro": maestro, "relacion": relacion, "subs": subs, "m2_subs": m2_subs,
        "garantias": c.garantias.filter(activa=True), "obligaciones": c.obligaciones.all()[:10],
        "documentos": c.documentos.order_by("-creado_en")[:8], "partidas": partidas, "proxima": proxima,
        "hasta_default": hasta_default, "hoy": hoy,
        "puede_activar": puede_activar, "motivo_activar": motivo_activar,
        "perm_activar": u.has_perm("leasing.change_contrato"),
        "perm_documentos": u.has_perm("leasing.change_contrato") and c.estado != "TERMINADO" and v is not None,
        "form_documento": DocumentoForm(),
        "puede_convenio": (
            u.has_perm("leasing.change_contrato") and c.tipo == "LOCAL" and c.estado in ESTADOS_CON_CONVENIO
        ),
        "activable_carga": c.estado == "BORRADOR" and c.es_carga_inicial,
        "perm_generar": u.has_perm("leasing.add_partidacalendario"),
        "perm_aprobar": u.has_perm("leasing.change_partidacalendario"),
        "perm_editar": u.has_perm("leasing.change_contrato") and c.estado == "BORRADOR",
        "perm_crear": u.has_perm("leasing.add_contrato"),
        "puede_copiar": c.estado in ("ACTIVO", "VENCIDO_OCUPADO", "RETENIDO", "TERMINADO", "EN_RENOVACION"),
        "faltantes_impresion": _faltantes_impresion(c),
        "estados_posibles": (
            [(k, Contrato.Estado(k).label) for k in sorted(TRANSICIONES.get(c.estado, ()))]
            if u.has_perm("leasing.change_contrato") else []
        ),
        "seccion": "contratos",
    })


# --------------------------------------------------------------------------
# Captura de contratos de locales (pantalla única)
# --------------------------------------------------------------------------
def _pantalla_contrato(request, form, contrato=None):
    return render(request, "leasing/contrato_form.html", {
        "empresa": request.empresa_leasing, "form": form, "c": contrato, "seccion": "contratos",
        "titulo": f"Editar contrato {contrato.folio}" if contrato else "Nuevo contrato de local",
    })


@leasing_view("leasing.add_contrato")
def contrato_nuevo(request):
    e = request.empresa_leasing
    if request.method == "POST":
        form = ContratoLocalForm(request.POST, empresa=e)
        if form.is_valid():
            try:
                c = guardar_contrato(e, request.user, form.a_datos())
            except ValidationError as exc:
                form.errores_de_servicio(exc)
            else:
                messages.success(request, f"Contrato {c.folio} guardado como borrador.")
                return redirect("leasing:contrato", pk=c.pk)
    else:
        inicial = {"rol": "INGRESO", "duracion": "ANUAL", "fecha_firma": date.today().replace(day=1)}
        form = ContratoLocalForm(empresa=e, initial=inicial)
    return _pantalla_contrato(request, form)


@leasing_view("leasing.change_contrato")
def contrato_editar(request, pk):
    e = request.empresa_leasing
    c = get_object_or_404(Contrato.objects.de_empresa(e), pk=pk)
    if c.estado != "BORRADOR" or c.tipo != "LOCAL":
        messages.error(request, "Solo se editan contratos de local en borrador; los demás cambios son convenios.")
        return redirect("leasing:contrato", pk=c.pk)
    if request.method == "POST":
        form = ContratoLocalForm(request.POST, empresa=e, editando=True, rol_fijo=c.rol)
        if form.is_valid():
            try:
                guardar_contrato(e, request.user, form.a_datos(), contrato=c)
            except ValidationError as exc:
                form.errores_de_servicio(exc)
            else:
                messages.success(request, f"Contrato {c.folio} actualizado.")
                return redirect("leasing:contrato", pk=c.pk)
    else:
        form = ContratoLocalForm(
            empresa=e, editando=True, rol_fijo=c.rol, initial=inicial_desde_datos(datos_desde_contrato_borrador(c))
        )
    return _pantalla_contrato(request, form, c)


@require_POST
@leasing_view("leasing.add_contrato")
def contrato_copiar(request, pk):
    e = request.empresa_leasing
    c = get_object_or_404(Contrato.objects.de_empresa(e), pk=pk)
    modo = request.POST.get("modo", "")
    try:
        copia = copiar_contrato(c, modo, request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("leasing:contrato", pk=c.pk)
    messages.success(request, f"Copia {copia.folio} creada en borrador. Revísala antes de activarla.")
    return redirect("leasing:contrato_editar", pk=copia.pk)


@require_POST
@leasing_view("leasing.change_contrato")
def contrato_estado(request, pk):
    e = request.empresa_leasing
    c = get_object_or_404(Contrato.objects.de_empresa(e), pk=pk)
    fecha = None
    if request.POST.get("fecha_cancelacion"):
        try:
            fecha = date.fromisoformat(request.POST["fecha_cancelacion"])
        except ValueError:
            messages.error(request, "Fecha de cancelación inválida.")
            return redirect("leasing:contrato", pk=c.pk)
    try:
        cambiar_estado(c, request.POST.get("estado", ""), request.user, fecha, request.POST.get("motivo", ""))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except ValueError:
        messages.error(request, "Estado inválido.")
    else:
        messages.success(request, f"Contrato {c.folio}: {c.get_estado_display()}.")
    return redirect("leasing:contrato", pk=c.pk)


def _calendario_al_activar(request, c):
    """Al activar se generan las rentas esperadas; si falta el INPC lo avisa y no inventa nada."""
    if c.estado == "TERMINADO" or not request.user.has_perm("leasing.add_partidacalendario"):
        return
    r = generar_calendario_contrato(c, usuario=request.user)
    messages.info(request, f"Calendario: {r['creadas']} partidas generadas.")
    for p in r["pendientes"]:
        messages.warning(request, "Pendiente: " + p)


@leasing_view("leasing.change_contrato")
def contrato_convenio(request, pk):
    c = get_object_or_404(Contrato.objects.de_empresa(request.empresa_leasing), pk=pk)
    if c.tipo != "LOCAL" or c.estado not in ESTADOS_CON_CONVENIO:
        messages.error(request, "Solo los contratos de local ya activos admiten convenio; un borrador se edita directo.")
        return redirect("leasing:contrato", pk=c.pk)
    if request.method == "POST":
        form = ConvenioForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                nv = crear_convenio(c, request.user, form.a_datos(), form.cleaned_data["archivo"])
            except ValidationError as exc:
                if hasattr(exc, "error_dict"):
                    for campo, errs in exc.message_dict.items():
                        for m in errs:
                            form.add_error(campo if campo in form.fields else None, m)
                else:
                    form.add_error(None, " ".join(exc.messages))
            else:
                messages.success(request, f"Versión {nv.numero} creada ({nv.get_tipo_evento_display()}). "
                                          "Las rentas proyectadas se regeneraron desde la fecha efectiva.")
                return redirect("leasing:contrato", pk=c.pk)
    else:
        form = ConvenioForm()
    v = c.version_vigente
    return render(request, "leasing/contrato_convenio.html", {
        "empresa": request.empresa_leasing, "c": c, "v": v, "form": form,
        "vigentes": montos_vigentes(c), "versiones": c.versiones.order_by("-numero"), "seccion": "contratos",
    })


@require_POST
@leasing_view("leasing.change_contrato")
def contrato_documento_subir(request, pk):
    c = get_object_or_404(Contrato.objects.de_empresa(request.empresa_leasing), pk=pk)
    v = c.version_vigente
    if v is None or c.estado == "TERMINADO":
        messages.error(request, "Este contrato ya no admite documentos nuevos.")
        return redirect("leasing:contrato", pk=c.pk)
    form = DocumentoForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, " ".join(m for errs in form.errors.values() for m in errs))
        return redirect("leasing:contrato", pk=c.pk)
    d = form.cleaned_data
    firmado = d["firmado"] or d["categoria"] == Documento.Categoria.CONTRATO_FIRMADO
    doc = Documento.objects.create(
        empresa=request.empresa_leasing, contrato=c, version=v, categoria=d["categoria"],
        titulo=d["titulo"] or d["archivo"].name, archivo=d["archivo"], firmado=firmado,
        subido_por=request.user,
    )
    if c.activado_sin_documento and doc.categoria == Documento.Categoria.CONTRATO_FIRMADO and firmado:
        Contrato.objects.filter(pk=c.pk).update(activado_sin_documento=False)
    _bitacora(request, "SUBIR_DOCUMENTO", "Contrato", c.pk, None,
              {"documento": doc.pk, "categoria": doc.categoria, "sha256": doc.sha256})
    messages.success(request, f"Documento «{doc.titulo}» agregado al expediente.")
    return redirect("leasing:contrato", pk=c.pk)


@require_POST
@leasing_view("leasing.change_contrato")
def contrato_activar_carga(request, pk):
    c = get_object_or_404(Contrato.objects.de_empresa(request.empresa_leasing), pk=pk)
    try:
        activar_carga_inicial(c, request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, f"Contrato {c.folio}: {c.get_estado_display()} (sin documento firmado; adjúntalo cuando lo tengas).")
        _calendario_al_activar(request, c)
    return redirect("leasing:contrato", pk=c.pk)


@require_POST
@leasing_view("leasing.change_contrato")
def contrato_activar(request, pk):
    c = get_object_or_404(Contrato.objects.de_empresa(request.empresa_leasing), pk=pk)
    anterior = c.estado
    try:
        c.activar()
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        _bitacora(request, "ACTIVAR", "Contrato", c.pk, {"estado": anterior}, {"estado": c.estado})
        messages.success(request, f"Contrato {c.folio} activado.")
        try:
            padre = cerrar_padre_al_renovar(c, request.user)
        except ValidationError as exc:
            messages.warning(request, "No se pudo cerrar el contrato anterior: " + " ".join(exc.messages))
        else:
            if padre:
                messages.info(request, f"El contrato anterior {padre.folio} quedó terminado al renovarse.")
        _calendario_al_activar(request, c)
        if cerrar_oportunidades_por_contrato(c, request.user):
            messages.info(request, "La oportunidad de comercialización de este contrato quedó ganada.")
    return redirect("leasing:contrato", pk=c.pk)


@require_POST
@leasing_view("leasing.add_partidacalendario")
def contrato_generar_calendario(request, pk):
    c = get_object_or_404(Contrato.objects.de_empresa(request.empresa_leasing), pk=pk)
    v = c.version_vigente
    try:
        hasta = date.fromisoformat(request.POST.get("hasta", ""))
    except ValueError:
        messages.error(request, "Fecha inválida.")
        return redirect("leasing:contrato", pk=c.pk)
    if not v or not v.terminos.exists():
        messages.error(request, "El contrato no tiene términos financieros en su versión vigente.")
        return redirect("leasing:contrato", pk=c.pk)
    creadas = actualizadas = 0
    pendientes = []
    for t in v.terminos.select_related("version__contrato", "empresa"):
        r = generar_calendario(t, hasta, usuario=request.user)
        creadas += r.creadas
        actualizadas += r.actualizadas
        pendientes += r.pendientes
    messages.success(request, f"Calendario generado: {creadas} nuevas, {actualizadas} actualizadas.")
    for p in dict.fromkeys(pendientes):
        messages.warning(request, "Pendiente: " + p)
    return redirect("leasing:contrato", pk=c.pk)


# --------------------------------------------------------------------------
# Calendario de rentas (todos los contratos)
# --------------------------------------------------------------------------
@leasing_view()
def calendario(request):
    e = request.empresa_leasing
    hoy = date.today()
    try:
        y, m = (request.GET.get("mes") or hoy.strftime("%Y-%m")).split("-")
        mes = date(int(y), int(m), 1)
    except ValueError:
        mes = hoy.replace(day=1)
    estado = request.GET.get("estado") or ""
    sentido = request.GET.get("sentido") or ""

    qs = PartidaCalendario.objects.de_empresa(e).filter(periodo__gte=mes, periodo__lt=mas_meses(mes, 1))
    if estado in dict(PartidaCalendario.Estado.choices):
        qs = qs.filter(estado=estado)
    if sentido == "ingresos":
        qs = qs.filter(contrato__rol__in=ROLES_INGRESO)
    elif sentido == "egresos":
        qs = qs.filter(contrato__rol="EGRESO")
    qs = qs.select_related("contrato", "termino__concepto")

    base = PartidaCalendario.objects.de_empresa(e).filter(
        periodo__gte=mes, periodo__lt=mas_meses(mes, 1)).exclude(estado="CANCELADA")
    return render(request, "leasing/calendario.html", {
        "empresa": e, "partidas": qs.order_by("fecha_vencimiento", "contrato__folio")[:300],
        "mes": mes, "mes_ant": mas_meses(mes, -1), "mes_sig": mas_meses(mes, 1), "estado": estado,
        "sentido": sentido, "estados": PartidaCalendario.Estado.choices,
        "total_ingresos": _suma(base.filter(contrato__rol__in=ROLES_INGRESO)),
        "total_egresos": _suma(base.filter(contrato__rol="EGRESO")),
        "perm_aprobar": request.user.has_perm("leasing.change_partidacalendario"),
        "seccion": "calendario",
    })


@leasing_view("leasing.change_partidacalendario")
def exportar_oracle(request):
    """Descarga el CSV de rentas aprobadas del mes para que Oracle las facture."""
    e = request.empresa_leasing
    try:
        y, m = (request.GET.get("mes") or date.today().strftime("%Y-%m")).split("-")
        mes = date(int(y), int(m), 1)
    except ValueError:
        mes = date.today().replace(day=1)
    res = oracle_ar.construir(e, mes)
    oracle_ar.registrar(e, res, mes)
    _bitacora(request, "EXPORTAR_ORACLE", "PartidaCalendario", mes.strftime("%Y-%m"),
              nuevo={"partidas": len(res.filas), "total": str(res.total)})
    r = HttpResponse(oracle_ar.a_csv(res).encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    r["Content-Disposition"] = f'attachment; filename="rentas_{mes:%Y-%m}.csv"'
    return r


@require_POST
@leasing_view("leasing.change_partidacalendario")
def partida_aprobar(request, pk):
    p = get_object_or_404(PartidaCalendario.objects.de_empresa(request.empresa_leasing), pk=pk)
    anterior = p.estado
    try:
        p.aprobar(request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        _bitacora(request, "APROBAR_PARTIDA", "PartidaCalendario", p.pk,
                  {"estado": anterior}, {"estado": p.estado, "monto": str(p.monto)})
        messages.success(request, f"Renta {p.periodo:%m/%Y} del contrato {p.contrato.folio} aprobada.")
    return _volver(request, "leasing:calendario")


# --------------------------------------------------------------------------
# Incidencias / mantenimiento
# --------------------------------------------------------------------------
@leasing_view()
def incidencias(request):
    e = request.empresa_leasing
    estado = request.GET.get("estado") or "abiertas"
    prioridad = request.GET.get("prioridad") or ""
    qs = Incidencia.objects.de_empresa(e).select_related("inmueble", "unidad", "proveedor", "contrato")
    if estado == "abiertas":
        qs = qs.filter(estado__in=["ABIERTA", "EN_PROCESO"])
    elif estado in dict(Incidencia.Estado.choices):
        qs = qs.filter(estado=estado)
    if prioridad in dict(Incidencia.Prioridad.choices):
        qs = qs.filter(prioridad=prioridad)
    resumen = {
        r["naturaleza_gasto"]: r
        for r in qs.values("naturaleza_gasto").annotate(n=Count("id"), est=Sum("costo_estimado"), real=Sum("costo_real"))
    }
    return render(request, "leasing/incidencias.html", {
        "empresa": e, "incidencias": qs.order_by("-fecha_reporte")[:200], "estado": estado,
        "prioridad": prioridad, "estados": Incidencia.Estado.choices,
        "prioridades": Incidencia.Prioridad.choices, "resumen": resumen, "seccion": "incidencias",
    })


# --------------------------------------------------------------------------
# Carga inicial desde el rent roll (.xls de Oracle)
# --------------------------------------------------------------------------
@leasing_view("leasing.add_contrato")
def importar_rentroll(request):
    ctx = {"empresa": request.empresa_leasing, "seccion": "contratos"}
    if request.method == "POST":
        archivo = request.FILES.get("archivo")
        if not archivo:
            messages.error(request, "Elige el archivo .xls del rent roll.")
        elif archivo.size > 5 * 1024 * 1024:
            messages.error(request, "El archivo es demasiado grande (máximo 5 MB).")
        else:
            try:
                crudas = rr.leer_xls(archivo.read())
            except rr.ArchivoInvalido as exc:
                messages.error(request, str(exc))
            else:
                a = rr.analizar(crudas, request.empresa_leasing)
                request.session["rr_filas"] = a.filas
                ctx.update(analisis=a, nombre_archivo=archivo.name)
    return render(request, "leasing/importar_rentroll.html", ctx)


@require_POST
@leasing_view("leasing.add_contrato")
def importar_rentroll_confirmar(request):
    filas = request.session.pop("rr_filas", None)
    if not filas:
        messages.error(request, "No hay una carga pendiente. Sube el archivo de nuevo.")
        return redirect("leasing:importar_rentroll")
    r = rr.cargar(request.empresa_leasing, request.user, filas)
    messages.success(
        request,
        f"Carga terminada: {r['contratos']} contratos, {r['unidades']} locales, {r['clientes']} clientes, "
        f"{r['inmuebles']} sucursales y {r['giros']} giros nuevos; {r['omitidos']} contratos ya existían.",
    )
    return redirect("leasing:contratos")
