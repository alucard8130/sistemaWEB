
import csv
import io
from datetime import date, timedelta
from xml.sax.saxutils import escape

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from empresas.models import Empresa

from .forms import EmpleadoForm, IncidenciaForm, SolicitudPrestamoForm
from .models import Empleado, Incidencia, SolicitudPrestamo
from .vacaciones import fecha_fin_vacaciones, saldo_vacaciones, validar_vacaciones


@login_required
def empleado_crear(request):
    if request.method == 'POST':
        form = EmpleadoForm(request.POST, user=request.user)
        if form.is_valid():
            empleado = form.save(commit=False)
            if not request.user.is_superuser:
                empleado.empresa = request.user.perfilusuario.empresa
            empleado.save()
            return redirect('empleado_lista')
    else:
        form = EmpleadoForm(user=request.user)
    return render(request, 'empleados/crear.html', {'form': form})


def _verificar_empresa(request, empresa_id):
    """404 si el usuario no es superusuario y el registro es de otra empresa."""
    if request.user.is_superuser:
        return
    perfil = getattr(request.user, "perfilusuario", None)
    if not perfil or not perfil.empresa_id or perfil.empresa_id != empresa_id:
        raise Http404


@login_required
def empleado_editar(request, pk):
    empleado = get_object_or_404(Empleado, pk=pk)
    if not request.user.is_superuser and empleado.empresa != request.user.perfilusuario.empresa:
        return redirect('empleado_lista')
    # Guardamos los valores originales para comparar después de validar el form
    hora_entrada_original = empleado.hora_entrada_esperada
    hora_salida_original = empleado.hora_salida_esperada
    turno_original = empleado.turno_id
    modo_original = empleado.modo_horario
    dias_original = empleado.dias_laborales

    if request.method == 'POST':
        form = EmpleadoForm(request.POST, instance=empleado, user=request.user)
        if form.is_valid():
            nuevo_entrada = form.cleaned_data.get('hora_entrada_esperada')
            nuevo_salida = form.cleaned_data.get('hora_salida_esperada')

            nuevo_turno = form.cleaned_data.get('turno')
            intenta_cambiar_horario = (
                nuevo_entrada != hora_entrada_original or
                nuevo_salida != hora_salida_original or
                (nuevo_turno.pk if nuevo_turno else None) != turno_original or
                form.cleaned_data.get('modo_horario') != modo_original or
                form.cleaned_data.get('dias_laborales') != dias_original
            )

            if intenta_cambiar_horario and empleado.horario_bloqueado and not request.user.is_superuser:
                # Bloqueado: se ignora el cambio de horario, se guarda el resto normal
                form.instance.hora_entrada_esperada = hora_entrada_original
                form.instance.hora_salida_esperada = hora_salida_original
                form.instance.turno_id = turno_original
                form.instance.modo_horario = modo_original
                form.instance.dias_laborales = dias_original
                messages.warning(
                    request,
                    "El horario esperado de este empleado ya fue editado antes y está bloqueado. "
                    "Solo un superusuario puede volver a modificarlo. Se guardaron los demás cambios."
                )
                form.save()
                return redirect('empleado_lista')
            
            form.save()

            # Si de verdad cambió el horario (y se permitió el cambio), bloquear para el futuro
            if intenta_cambiar_horario:
                empleado.refresh_from_db()
                empleado.horario_bloqueado = True
                empleado.save(update_fields=['horario_bloqueado'])
                if not request.user.is_superuser:
                    messages.info(
                        request,
                        "El horario fue actualizado. A partir de ahora, solo un superusuario "
                        "podrá volver a modificarlo."
                    )

            return redirect('empleado_lista')
    else:
        form = EmpleadoForm(instance=empleado, user=request.user)
    return render(request, 'empleados/editar.html', {'form': form, 
                            'empleado': empleado,
                            'horario_bloqueado_para_usuario': empleado.horario_bloqueado and not request.user.is_superuser,})


@login_required
def empleado_lista(request):
    query = request.GET.get('q', '').strip()
    empresa_id = request.session.get("empresa_id")

    if request.user.is_superuser and empresa_id:
        empresa = Empresa.objects.filter(id=empresa_id).first()
        empleados = Empleado.objects.filter(empresa_id=empresa_id, activo=True).order_by('nombre')
    elif request.user.is_superuser:
        empresa = None
        empleados = Empleado.objects.filter(activo=True).order_by('nombre')
    else:
        empresa = request.user.perfilusuario.empresa
        empleados = Empleado.objects.filter(empresa=empresa, activo=True).order_by('nombre')

    if query:
        empleados = empleados.filter(
            Q(nombre__icontains=query) | Q(rfc__icontains=query)
        )

    paginator = Paginator(empleados, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    return render(request, 'empleados/lista.html', {
        'empleados': page_obj,
        'empresa': empresa,
        'q': query,
    })



def _avisar_saldo_vacaciones(request, incidencia):
    """Después de guardar unas vacaciones, avisa (sin bloquear) si el empleado no tiene derecho
    o se pasa de su saldo del periodo al que pertenece la fecha capturada. Solo con el módulo de nómina."""
    if incidencia.tipo != 'vacaciones':
        return
    empleado = incidencia.empleado
    if not (empleado.empresa and empleado.empresa.tiene_nomina):
        return
    s = saldo_vacaciones(empleado, incidencia.fecha)
    if s['estado'] == 'sin_fecha':
        messages.warning(request, f"Vacaciones guardadas, pero no se pudieron comparar con el saldo de {empleado.nombre}: "
                                  "falta su fecha de ingreso en su ficha.")
    elif s['estado'] == 'sin_derecho':
        messages.warning(request, f"Vacaciones guardadas, pero {empleado.nombre} aún no cumple 1 año de servicio "
                                  f"(lo cumple el {s['proximo']:%d/%m/%Y}), así que todavía no le corresponden.")
    elif s['saldo'] < 0:
        fin = s['periodo_fin'] - timedelta(days=1)
        messages.warning(request, f"Vacaciones guardadas, pero {empleado.nombre} se pasa de su saldo: le corresponden "
                                  f"{s['derecho']} días del {s['periodo_inicio']:%d/%m/%Y} al {fin:%d/%m/%Y} y con esta captura "
                                  f"lleva {s['tomados']} ({-s['saldo']} de más). Confirma que sea un adelanto autorizado.")


@login_required
def incidencia_crear(request):
 
    if request.user.is_superuser:
        empleados_qs = Empleado.objects.all()
    else:
        empleados_qs = Empleado.objects.filter(empresa=request.user.perfilusuario.empresa)
    if request.method == 'POST':
        form = IncidenciaForm(request.POST)
        form.fields['empleado'].queryset = empleados_qs
        if form.is_valid():
            incidencia = form.save()
            _avisar_saldo_vacaciones(request, incidencia)
            # NUEVO -- ya NO redirige directo al PDF (eso congelaba la
            # pantalla, porque el navegador dispara una descarga y no hay
            # HTML que renderizar). Ahora redirige a la lista normal, y le
            # pasa un query param para que el PDF se abra solo en una
            # pestana nueva via JavaScript -- la lista si se refresca.
            if incidencia.tipo in ('vacaciones', 'permiso'):
                url = reverse('incidencias_lista') + f'?imprimir={incidencia.tipo}&incidencia_id={incidencia.id}'
                return redirect(url)
            return redirect('incidencias_lista')
    else:
        form = IncidenciaForm()
        form.fields['empleado'].queryset = empleados_qs
    return render(request, 'incidencias/form.html', {'form': form})


@login_required
def incidencias_lista(request):
    fecha_inicio = _fecha_valida(request.GET.get('fecha_inicio'))
    fecha_fin = _fecha_valida(request.GET.get('fecha_fin'))
    empleado_id = request.GET.get('empleado')
    if empleado_id and not empleado_id.isdigit():
        empleado_id = None
 
    if request.user.is_superuser:
        empleados = Empleado.objects.all()
        incidencias = Incidencia.objects.select_related('empleado').order_by('-fecha')
    else:
        empleados = Empleado.objects.filter(empresa=request.user.perfilusuario.empresa)
        incidencias = Incidencia.objects.select_related('empleado').order_by('-fecha')
        incidencias = incidencias.filter(empleado__empresa=request.user.perfilusuario.empresa)
 
    if empleado_id:
        incidencias = incidencias.filter(empleado_id=empleado_id)
    if fecha_inicio:
        incidencias = incidencias.filter(fecha__gte=fecha_inicio)
    if fecha_fin:
        incidencias = incidencias.filter(fecha__lte=fecha_fin)
 
    paginator = Paginator(incidencias, 20)
    page_number = request.GET.get('page')
    incidencias_pagina = paginator.get_page(page_number)
 
    return render(request, 'incidencias/lista.html', {
        'incidencias': incidencias_pagina,
        'empleados': empleados,
        'empleado_id': empleado_id,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
    })



def _fecha_valida(valor):
    """Regresa el valor tal cual si es una fecha ISO valida
    (YYYY-MM-DD); regresa None en cualquier otro caso -- incluyendo
    el texto literal "None" que puede llegar por un link mal armado
    en algun template."""
    if not valor or valor == "None":
        return None
    try:
        date.fromisoformat(valor)
        return valor
    except (ValueError, TypeError):
        return None


@login_required
def exportar_incidencias_excel(request):
    empleado_id = request.GET.get('empleado')
    fecha_inicio = _fecha_valida(request.GET.get('fecha_inicio'))
    fecha_fin = _fecha_valida(request.GET.get('fecha_fin'))
 
    if empleado_id and not empleado_id.isdigit():
        empleado_id = None
 
    if request.user.is_superuser:
        incidencias = Incidencia.objects.select_related('empleado').order_by('-fecha')
        if empleado_id:
            incidencias = incidencias.filter(empleado_id=empleado_id)
    else:
        incidencias = Incidencia.objects.select_related('empleado').order_by('-fecha')
        incidencias = incidencias.filter(empleado__empresa=request.user.perfilusuario.empresa)
        if empleado_id:
            incidencias = incidencias.filter(empleado_id=empleado_id)
 
    if fecha_inicio:
        incidencias = incidencias.filter(fecha__gte=fecha_inicio)
    if fecha_fin:
        incidencias = incidencias.filter(fecha__lte=fecha_fin)
 
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="incidencias.csv"'
    writer = csv.writer(response)
    writer.writerow(['Empleado', 'Tipo', 'Fecha inicio', 'Fecha fin', 'Días', 'Descripción'])
    for i in incidencias:
        writer.writerow([
            i.empleado.nombre,
            i.get_tipo_display(),
            i.fecha,
            i.fecha_fin or '',
            i.dias,
            i.descripcion,
        ])
    return response




@login_required
def incidencia_editar(request, pk):
    incidencia = get_object_or_404(Incidencia, pk=pk)

    if not request.user.is_superuser and incidencia.empleado.empresa != request.user.perfilusuario.empresa:
        return redirect('incidencias_lista')

    if request.user.is_superuser:
        empleados_qs = Empleado.objects.all()
    else:
        empleados_qs = Empleado.objects.filter(empresa=request.user.perfilusuario.empresa)

    if request.method == 'POST':
        form = IncidenciaForm(request.POST, instance=incidencia)
        form.fields['empleado'].queryset = empleados_qs
        if form.is_valid():
            incidencia = form.save()
            _avisar_saldo_vacaciones(request, incidencia)
            return redirect('incidencias_lista')
        
    else:
        form = IncidenciaForm(instance=incidencia)
        form.fields['empleado'].queryset = empleados_qs
    return render(request, 'incidencias/form.html', {'form': form, 'incidencia': incidencia})


@login_required
def incidencia_cancelar(request, pk):
    # Eliminar cambia datos: solo por POST (con token CSRF), nunca por un
    # simple enlace, para que no se pueda borrar abriendo una dirección.
    if request.method != 'POST':
        messages.error(request, "Para eliminar una incidencia usa el botón de la lista.")
        return redirect('incidencias_lista')
    perfil = getattr(request.user, 'perfilusuario', None)
    if perfil and perfil.es_contador and not request.user.is_superuser:
        messages.error(request, "No tienes permiso para eliminar incidencias.")
        return redirect('incidencias_lista')
    incidencia = get_object_or_404(Incidencia, pk=pk)
    if not request.user.is_superuser and incidencia.empleado.empresa != request.user.perfilusuario.empresa:
        messages.error(request, "No tienes permiso para eliminar esta incidencia.")
        return redirect('incidencias_lista')
    incidencia.delete()
    messages.success(request, "Incidencia eliminada correctamente.")
    return redirect('incidencias_lista')





##############modulo solicitude prestamo, vacaciones y permisos########################

MESES_ES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

AZUL = colors.HexColor("#1F4E79")
GRIS = colors.HexColor("#595959")
GRIS_CLARO = colors.HexColor("#F0F4F8")


def _fecha_larga(d):
    if not d:
        return ""
    return f"{d.day} de {MESES_ES[d.month]} de {d.year}"


def _membrete(story, styles, empresa, titulo):
    """Encabezado compartido por las 3 solicitudes -- nombre de la
    empresa, titulo del documento, y una linea divisoria."""
    estilo_empresa = ParagraphStyle(
        "Empresa", parent=styles["Normal"], fontSize=14, textColor=AZUL,
        fontName="Helvetica-Bold", alignment=TA_CENTER, spaceAfter=2,
    )
    estilo_titulo = ParagraphStyle(
        "TituloDoc", parent=styles["Normal"], fontSize=16, textColor=colors.HexColor("#1A1A1A"),
        fontName="Helvetica-Bold", alignment=TA_CENTER, spaceBefore=10, spaceAfter=14,
    )
    story.append(Paragraph(empresa.nombre if empresa else "GESAC", estilo_empresa))
    story.append(HRFlowable(width="100%", thickness=1, color=AZUL, spaceBefore=4, spaceAfter=4))
    story.append(Paragraph(titulo, estilo_titulo))


def _datos_empleado_tabla(empleado):
    """Tabla de 2 columnas con los datos base del empleado, reutilizada
    en las 3 solicitudes."""
    filas = [
        ["Nombre:", empleado.nombre],
        ["Puesto:", empleado.get_puesto_display() if hasattr(empleado, "get_puesto_display") else ""],
        ["Departamento:", empleado.get_departamento_display() if hasattr(empleado, "get_departamento_display") else ""],
        ["Fecha de solicitud:", _fecha_larga(date.today())],  # noqa: DTZ011
    ]
    t = Table(filas, colWidths=[4.5 * cm, 11 * cm])
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TEXTCOLOR", (0, 0), (-1, -1), GRIS),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


def _bloque_firmas(*etiquetas):
    """Genera N lineas de firma lado a lado (ej. 'Empleado', 'Jefe directo')."""
    styles = getSampleStyleSheet()
    estilo_firma = ParagraphStyle(
        "Firma", parent=styles["Normal"], fontSize=10, alignment=TA_CENTER, textColor=GRIS,
    )
    fila_lineas = ["_________________________" for _ in etiquetas]
    fila_etiquetas = [Paragraph(e, estilo_firma) for e in etiquetas]
    ancho_col = 17 * cm / len(etiquetas)
    t = Table([fila_lineas, fila_etiquetas], colWidths=[ancho_col] * len(etiquetas))
    t.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, 0), 40),
        ("TOPPADDING", (0, 1), (-1, 1), 4),
    ]))
    return t


# ============================================================
# FORMATO COMUN DE LAS SOLICITUDES EN PDF (vacaciones, permiso y prestamo)
# ============================================================
DIAS_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
AZUL_OSCURO = colors.HexColor("#12324F")
LINEA = colors.HexColor("#C9D3DE")
ANCHO_UTIL = 17.5 * cm


def _fecha_con_dia(d):
    """'lunes 8 de diciembre de 2026'."""
    if not d:
        return "—"
    return f"{DIAS_ES[d.weekday()]} {_fecha_larga(d)}"


def _antiguedad_texto(ingreso, hoy):
    if not ingreso or ingreso > hoy:
        return "—"
    anios = hoy.year - ingreso.year
    meses = hoy.month - ingreso.month
    if hoy.day < ingreso.day:
        meses -= 1
    if meses < 0:
        anios -= 1
        meses += 12
    partes = []
    if anios:
        partes.append(f"{anios} año{'s' if anios != 1 else ''}")
    if meses or not anios:
        partes.append(f"{meses} mes{'es' if meses != 1 else ''}")
    return " ".join(partes)


def _regreso_a_laborar(empleado, ultimo_dia):
    """Primer dia despues de `ultimo_dia` en que al empleado le toca trabajar (segun su horario)."""
    from .horarios import horario_esperado

    dia = ultimo_dia + timedelta(days=1)
    for _ in range(60):
        if horario_esperado(empleado, dia) is not None:
            return dia
        dia += timedelta(days=1)
    return ultimo_dia + timedelta(days=1)


@login_required
def vacaciones_fecha_fin(request):
    """Calcula la fecha final de unas vacaciones (para el formulario de incidencias)."""
    empleado = Empleado.objects.filter(id=request.GET.get("empleado") or 0).first()
    try:
        inicio = date.fromisoformat(request.GET.get("fecha", ""))
        dias = int(request.GET.get("dias", ""))
    except ValueError:
        return JsonResponse({"ok": False})
    if not empleado or dias < 1 or dias > 365:
        return JsonResponse({"ok": False})
    _verificar_empresa(request, empleado.empresa_id)
    r = fecha_fin_vacaciones(empleado, inicio, dias)
    if not r:
        return JsonResponse({"ok": False})
    respuesta = {
        "ok": True,
        "fecha_fin": r["fin"].isoformat(),
        "fin_texto": _fecha_con_dia(r["fin"]),
        "regreso_texto": _fecha_con_dia(r["regreso"]),
        "metodo": r["metodo"],
    }
    if empleado.empresa and empleado.empresa.tiene_nomina:
        excluir = request.GET.get("incidencia_id", "")
        respuesta["validacion"] = validar_vacaciones(
            empleado, inicio, dias, excluir_id=int(excluir) if excluir.isdigit() else None)
    return JsonResponse(respuesta)


def _estilos_pdf():
    base = getSampleStyleSheet()["Normal"]
    return {
        "normal": ParagraphStyle("VNormal", parent=base, fontName="Helvetica", fontSize=9.5, leading=13, textColor=colors.HexColor("#222222")),
        "chico": ParagraphStyle("VChico", parent=base, fontName="Helvetica", fontSize=8, leading=10.5, textColor=GRIS),
        "etiqueta": ParagraphStyle("VEtiqueta", parent=base, fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=GRIS),
        "valor": ParagraphStyle("VValor", parent=base, fontName="Helvetica", fontSize=10, leading=12.5, textColor=colors.HexColor("#111111")),
        "seccion": ParagraphStyle("VSeccion", parent=base, fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=AZUL_OSCURO),
        "titulo": ParagraphStyle("VTitulo", parent=base, fontName="Helvetica-Bold", fontSize=15, leading=18, alignment=TA_CENTER, textColor=AZUL_OSCURO),
        "subtitulo": ParagraphStyle("VSub", parent=base, fontName="Helvetica", fontSize=8, leading=10.5, textColor=GRIS, alignment=TA_CENTER, spaceBefore=2),
        "gran_et": ParagraphStyle("VGranEt", parent=base, fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=GRIS, alignment=TA_CENTER),
        "gran_val": ParagraphStyle("VGranVal", parent=base, fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=AZUL_OSCURO, alignment=TA_CENTER),
        "gran_num": ParagraphStyle("VGranNum", parent=base, fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=AZUL_OSCURO, alignment=TA_CENTER),
        "gran_sub": ParagraphStyle("VGranSub", parent=base, fontName="Helvetica", fontSize=8, leading=10, textColor=GRIS, alignment=TA_CENTER),
        "emp_nombre": ParagraphStyle("VEmpNombre", parent=base, fontName="Helvetica-Bold", fontSize=15, leading=18, textColor=colors.white),
        "emp_sub": ParagraphStyle("VEmpSub", parent=base, fontName="Helvetica", fontSize=8.5, leading=11, textColor=colors.HexColor("#D6E4F0")),
        "folio_et": ParagraphStyle("VFolioEt", parent=base, fontName="Helvetica", fontSize=7.5, leading=9, textColor=colors.HexColor("#D6E4F0"), alignment=2),
        "folio": ParagraphStyle("VFolio", parent=base, fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=colors.white, alignment=2),
        "folio_fecha": ParagraphStyle("VFolioF", parent=base, fontName="Helvetica", fontSize=8, leading=10, textColor=colors.HexColor("#D6E4F0"), alignment=2),
        "firma": ParagraphStyle("VFirma", parent=base, fontName="Helvetica", fontSize=8.5, leading=11, alignment=TA_CENTER, textColor=GRIS),
        "firma_nombre": ParagraphStyle("VFirmaN", parent=base, fontName="Helvetica-Bold", fontSize=9, leading=11, alignment=TA_CENTER, textColor=colors.HexColor("#222222")),
    }


def _seccion_titulo(texto, est):
    t = Table([[Paragraph(texto.upper(), est["seccion"])]], colWidths=[ANCHO_UTIL])
    t.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.8, AZUL),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))
    return t


def _celda_dato(etiqueta, valor, est):
    return [Paragraph(etiqueta.upper(), est["etiqueta"]),
            Paragraph(escape(str(valor)) if valor not in (None, "") else "—", est["valor"])]


def _nuevo_pdf(titulo_doc):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=letter, topMargin=1.3 * cm, bottomMargin=1.7 * cm,
        leftMargin=2.05 * cm, rightMargin=2.05 * cm, title=titulo_doc, author="GESAC",
    )
    return buffer, doc


def _pdf_encabezado(story, est, empresa, folio, hoy, titulo, subtitulo):
    nombre_empresa = escape(empresa.nombre) if empresa else "GESAC"
    cabecera = Table([[
        [Paragraph(f"<b>{nombre_empresa}</b>", est["emp_nombre"]), Paragraph("Recursos Humanos", est["emp_sub"])],
        [Paragraph("FOLIO", est["folio_et"]), Paragraph(folio, est["folio"]),
         Paragraph(f"Emitido el {_fecha_larga(hoy)}", est["folio_fecha"])],
    ]], colWidths=[11.5 * cm, 6 * cm])
    cabecera.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), AZUL_OSCURO),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 14), ("RIGHTPADDING", (0, 0), (-1, -1), 14),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    story.append(cabecera)
    story.append(Spacer(1, 10))
    story.append(Paragraph(titulo, est["titulo"]))
    story.append(Paragraph(subtitulo, est["subtitulo"]))
    story.append(Spacer(1, 8))


def _pdf_datos_trabajador(story, est, empleado, hoy):
    story.append(_seccion_titulo("Datos del trabajador", est))
    story.append(Spacer(1, 5))
    puesto = empleado.get_puesto_display() if hasattr(empleado, "get_puesto_display") else ""
    depto = empleado.get_departamento_display() if hasattr(empleado, "get_departamento_display") else ""
    ingreso = empleado.fecha_ingreso
    datos = Table([
        [_celda_dato("Nombre", empleado.nombre, est), _celda_dato("RFC", getattr(empleado, "rfc", ""), est)],
        [_celda_dato("Puesto", puesto, est), _celda_dato("Departamento", depto, est)],
        [_celda_dato("Fecha de ingreso", _fecha_larga(ingreso) if ingreso else "No registrada", est),
         _celda_dato("Antigüedad", _antiguedad_texto(ingreso, hoy), est)],
    ], colWidths=[10 * cm, 7.5 * cm])
    datos.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(datos)
    story.append(Spacer(1, 7))


def _caja_fecha(titulo, d, est):
    return [Paragraph(titulo, est["gran_et"]), Spacer(1, 3),
            Paragraph(f"{d.day} de {MESES_ES[d.month]}<br/>{d.year}", est["gran_val"]),
            Paragraph(DIAS_ES[d.weekday()], est["gran_sub"])]


def _caja_numero(titulo, valor, sub, est):
    return [Paragraph(titulo, est["gran_et"]), Spacer(1, 1), Paragraph(valor, est["gran_num"]),
            Paragraph(sub, est["gran_sub"])]


def _caja_texto(titulo, valor, sub, est):
    return [Paragraph(titulo, est["gran_et"]), Spacer(1, 3), Paragraph(valor, est["gran_val"]),
            Paragraph(sub, est["gran_sub"]) if sub else Spacer(1, 1)]


def _pdf_cajas(story, cajas):
    t = Table([cajas], colWidths=[ANCHO_UTIL / len(cajas)] * len(cajas))
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), GRIS_CLARO),
        ("BOX", (0, 0), (-1, -1), 0.6, LINEA),
        ("LINEAFTER", (0, 0), (len(cajas) - 2, 0), 0.6, LINEA),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(t)


def _pdf_recuadro(story, est, titulo, texto):
    story.append(_seccion_titulo(titulo, est))
    story.append(Spacer(1, 5))
    contenido = escape(texto).replace("\n", "<br/>") if texto else "&nbsp;"
    caja = Table([[Paragraph(contenido, est["normal"])]], colWidths=[ANCHO_UTIL])
    caja.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, LINEA),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 14),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(caja)
    story.append(Spacer(1, 8))


def _pdf_cierre(story, est, empleado, declaracion, firmas_pie, extra_lineas=()):
    """Declaracion + tres firmas + fecha de autorizacion, siempre juntas en la misma hoja."""
    bloque = [Paragraph(declaracion, est["normal"]), Spacer(1, 6)]
    for linea in extra_lineas:
        bloque.append(Paragraph(linea, est["normal"]))
        bloque.append(Spacer(1, 4))
    firmas = Table([
        ["", "", "", "", ""],
        [Paragraph(escape(empleado.nombre), est["firma_nombre"]), "", "", "", ""],
        [Paragraph(firmas_pie[0], est["firma"]), "", Paragraph(firmas_pie[1], est["firma"]), "",
         Paragraph(firmas_pie[2], est["firma"])],
    ], colWidths=[5.2 * cm, 0.95 * cm, 5.2 * cm, 0.95 * cm, 5.2 * cm], rowHeights=[1.4 * cm, None, None])
    linea = colors.HexColor("#444444")
    firmas.setStyle(TableStyle([
        ("LINEABOVE", (0, 1), (0, 1), 0.8, linea),
        ("LINEABOVE", (2, 1), (2, 1), 0.8, linea),
        ("LINEABOVE", (4, 1), (4, 1), 0.8, linea),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 1), (-1, 1), 3),
    ]))
    bloque.append(firmas)
    bloque.append(Spacer(1, 6))
    bloque.append(Paragraph("Fecha de autorización: ____ / ____ / ________", est["chico"]))
    story.append(KeepTogether(bloque))


def _pdf_construir(doc, story, folio, hoy):
    def _pie(canvas, doc_):
        canvas.saveState()
        canvas.setStrokeColor(LINEA)
        canvas.line(2.05 * cm, 1.35 * cm, letter[0] - 2.05 * cm, 1.35 * cm)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(GRIS)
        canvas.drawString(2.05 * cm, 0.9 * cm, f"{folio} · Documento generado por GESAC el {_fecha_larga(hoy)}")
        canvas.drawRightString(letter[0] - 2.05 * cm, 0.9 * cm, f"Página {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_pie, onLaterPages=_pie)


def _pdf_respuesta(buffer, nombre_archivo, empleado):
    buffer.seek(0)
    response = HttpResponse(buffer, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}_{empleado.nombre.replace(" ", "_")}.pdf"'
    return response


# ============================================================
# 1. SOLICITUD DE VACACIONES
# ============================================================
@login_required
def generar_solicitud_vacaciones_pdf(request, incidencia_id):
    incidencia = get_object_or_404(Incidencia, id=incidencia_id, tipo="vacaciones")
    _verificar_empresa(request, incidencia.empleado.empresa_id)
    return pdf_vacaciones(
        incidencia.empleado, incidencia.fecha, incidencia.fecha_fin, incidencia.dias, incidencia.descripcion,
        f"VAC-{incidencia.id:05d}", contada=True)


def pdf_vacaciones(empleado, fecha, fecha_fin, dias, descripcion, folio, contada=True, pendiente=False):
    """PDF de la solicitud de vacaciones. `contada`: los dias ya estan registrados como incidencia
    (si no, es una solicitud todavia pendiente y no se restan dos veces del saldo)."""
    empresa = getattr(empleado, "empresa", None)
    hoy = date.today()  # noqa: DTZ011
    est = _estilos_pdf()

    # Periodo: la fecha final se recalcula con el horario del empleado (sin descansos ni festivos)
    fin = fecha_fin or fecha
    regreso = None
    calculo = fecha_fin_vacaciones(empleado, fecha, dias)
    if calculo:
        fin = fecha_fin or calculo["fin"]
        regreso = calculo["regreso"] if fin == calculo["fin"] else None
    if regreso is None:
        regreso = _regreso_a_laborar(empleado, fin)

    buffer, doc = _nuevo_pdf(f"Solicitud de vacaciones {folio}")
    story = []
    _pdf_encabezado(story, est, empresa, folio, hoy, "SOLICITUD Y AUTORIZACIÓN DE VACACIONES",
                    "Conforme a los artículos 76, 78, 80 y 81 de la Ley Federal del Trabajo"
                    + (" · Solicitud pendiente de autorización" if pendiente else ""))
    _pdf_datos_trabajador(story, est, empleado, hoy)

    story.append(_seccion_titulo("Periodo solicitado", est))
    story.append(Spacer(1, 7))
    _pdf_cajas(story, [
        _caja_fecha("PRIMER DÍA DE VACACIONES", fecha, est),
        _caja_fecha("ÚLTIMO DÍA DE VACACIONES", fin, est),
        _caja_fecha("REGRESO A LABORAR", regreso, est),
        _caja_numero("DÍAS DE VACACIONES", str(dias), "días de trabajo", est),
    ])
    story.append(Spacer(1, 4))
    story.append(Paragraph(
        "Los días de vacaciones se cuentan en días de trabajo: no incluyen los descansos del trabajador "
        "ni los días de descanso obligatorio (art. 74 LFT).", est["chico"]))
    story.append(Spacer(1, 7))

    story.append(_seccion_titulo("Derecho vacacional del periodo", est))
    story.append(Spacer(1, 6))
    s = saldo_vacaciones(empleado, fecha)
    if s["estado"] in ("sin_fecha", "sin_derecho"):
        texto = ("No se cuenta con la fecha de ingreso del trabajador para calcular su derecho." if s["estado"] == "sin_fecha"
                 else f"El trabajador aún no cumple 1 año de servicio (lo cumple el {_fecha_larga(s['proximo'])}).")
        story.append(Paragraph(texto, est["normal"]))
    else:
        anteriores = max(s["tomados"] - ((dias or 0) if contada else 0), 0)
        restante = s["derecho"] - anteriores - (dias or 0)
        fin_periodo = s["periodo_fin"] - timedelta(days=1)
        enc = [Paragraph(x, est["gran_et"]) for x in (
            "AÑOS DE SERVICIO", "DÍAS QUE CORRESPONDEN", "DISFRUTADOS ANTES", "ESTA SOLICITUD", "SALDO RESTANTE")]
        vals = [Paragraph(str(x), est["gran_val"]) for x in (
            s["anios"], s["derecho"], anteriores, dias, restante)]
        t = Table([enc, vals], colWidths=[3.5 * cm] * 5)
        t.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, LINEA), ("INNERGRID", (0, 0), (-1, -1), 0.4, LINEA),
            ("BACKGROUND", (0, 0), (-1, 0), GRIS_CLARO),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(t)
        story.append(Spacer(1, 4))
        nota = f"Periodo de servicio: del {_fecha_larga(s['periodo_inicio'])} al {_fecha_larga(fin_periodo)}."
        if restante < 0:
            nota += f" <b>Esta solicitud excede su saldo por {-restante} día(s); requiere autorización expresa.</b>"
        story.append(Paragraph(nota, est["chico"]))
    story.append(Spacer(1, 7))

    story.append(_seccion_titulo("Prima vacacional", est))
    story.append(Spacer(1, 5))
    story.append(Paragraph(
        "El trabajador tiene derecho a una prima vacacional no menor al 25% del salario que le corresponde "
        "durante el periodo de vacaciones (art. 80 LFT). Su cálculo y pago se registran en la nómina.", est["normal"]))
    story.append(Spacer(1, 7))

    _pdf_recuadro(story, est, "Observaciones", descripcion)
    _pdf_cierre(
        story, est, empleado,
        "El trabajador solicita disfrutar el periodo de vacaciones indicado y el patrón lo autoriza en los términos "
        "anteriores. Este documento sirve como constancia del periodo vacacional (art. 81 LFT).",
        ("Firma del trabajador<br/>Solicita", "Jefe directo<br/>Visto bueno", "Recursos Humanos / Patrón<br/>Autoriza"))
    _pdf_construir(doc, story, folio, hoy)
    return _pdf_respuesta(buffer, "solicitud_vacaciones", empleado)


# ============================================================
# 2. SOLICITUD DE PERMISO
# ============================================================
@login_required
def generar_solicitud_permiso_pdf(request, incidencia_id):
    incidencia = get_object_or_404(Incidencia, id=incidencia_id, tipo="permiso")
    _verificar_empresa(request, incidencia.empleado.empresa_id)
    return pdf_permiso(
        incidencia.empleado, incidencia.fecha, incidencia.fecha_fin, incidencia.dias, incidencia.descripcion,
        f"PER-{incidencia.id:05d}")


def pdf_permiso(empleado, fecha, fecha_fin, dias, descripcion, folio, pendiente=False):
    empresa = getattr(empleado, "empresa", None)
    hoy = date.today()  # noqa: DTZ011
    est = _estilos_pdf()
    fin = fecha_fin or fecha
    regreso = _regreso_a_laborar(empleado, fin)

    buffer, doc = _nuevo_pdf(f"Solicitud de permiso {folio}")
    story = []
    _pdf_encabezado(story, est, empresa, folio, hoy, "SOLICITUD Y AUTORIZACIÓN DE PERMISO",
                    "Permiso para ausentarse del centro de trabajo" + (" · Solicitud pendiente de autorización" if pendiente else ""))
    _pdf_datos_trabajador(story, est, empleado, hoy)

    story.append(_seccion_titulo("Periodo del permiso", est))
    story.append(Spacer(1, 7))
    _pdf_cajas(story, [
        _caja_fecha("PRIMER DÍA DEL PERMISO", fecha, est),
        _caja_fecha("ÚLTIMO DÍA DEL PERMISO", fin, est),
        _caja_fecha("REGRESO A LABORAR", regreso, est),
        _caja_numero("DÍAS DE PERMISO", str(dias), "días", est),
    ])
    story.append(Spacer(1, 10))

    _pdf_recuadro(story, est, "Motivo del permiso", descripcion)
    _pdf_cierre(
        story, est, empleado,
        "El trabajador solicita el permiso descrito y el patrón resuelve sobre él conforme a lo que se indica abajo.",
        ("Firma del trabajador<br/>Solicita", "Jefe directo<br/>Visto bueno", "Recursos Humanos / Patrón<br/>Autoriza"),
        extra_lineas=("Resolución:&nbsp;&nbsp; [&nbsp;&nbsp;&nbsp;] Autorizado&nbsp;&nbsp;&nbsp;&nbsp; [&nbsp;&nbsp;&nbsp;] No autorizado"
                      "&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Con goce de sueldo:&nbsp;&nbsp; [&nbsp;&nbsp;&nbsp;] Sí&nbsp;&nbsp;&nbsp; [&nbsp;&nbsp;&nbsp;] No",))
    _pdf_construir(doc, story, folio, hoy)
    return _pdf_respuesta(buffer, "solicitud_permiso", empleado)


# ============================================================
# 3. SOLICITUD DE PRESTAMO
# ============================================================
@login_required
def generar_solicitud_prestamo_pdf(request, solicitud_id):
    solicitud = get_object_or_404(SolicitudPrestamo, id=solicitud_id)
    _verificar_empresa(request, solicitud.empleado.empresa_id)
    return pdf_prestamo(solicitud)


def pdf_prestamo(solicitud):
    empleado = solicitud.empleado
    empresa = getattr(empleado, "empresa", None)
    hoy = date.today()  # noqa: DTZ011
    est = _estilos_pdf()
    folio = f"PRE-{solicitud.id:05d}"

    buffer, doc = _nuevo_pdf(f"Solicitud de préstamo {folio}")
    story = []
    _pdf_encabezado(story, est, empresa, folio, hoy, "SOLICITUD Y AUTORIZACIÓN DE PRÉSTAMO",
                    "Préstamo al trabajador con descuento en nómina")
    _pdf_datos_trabajador(story, est, empleado, hoy)

    story.append(_seccion_titulo("Condiciones del préstamo", est))
    story.append(Spacer(1, 7))
    parcialidad = f"${solicitud.monto_parcialidad:,.2f}" if solicitud.monto_parcialidad else "—"
    primer = (solicitud.fecha_primer_descuento
              and f"{solicitud.fecha_primer_descuento.day} de {MESES_ES[solicitud.fecha_primer_descuento.month]}<br/>{solicitud.fecha_primer_descuento.year}")
    _pdf_cajas(story, [
        _caja_texto("MONTO SOLICITADO", f"${solicitud.monto:,.2f}", "pesos mexicanos", est),
        _caja_numero("PARCIALIDADES", str(solicitud.numero_parcialidades), "descuentos", est),
        _caja_texto("MONTO POR PARCIALIDAD", parcialidad, "por descuento", est),
        _caja_texto("PRIMER DESCUENTO", primer or "—", DIAS_ES[solicitud.fecha_primer_descuento.weekday()] if solicitud.fecha_primer_descuento else "", est),
    ])
    story.append(Spacer(1, 6))
    detalle = Table([[
        _celda_dato("Fecha de solicitud", _fecha_larga(solicitud.fecha_solicitud), est),
        _celda_dato("Estatus", solicitud.get_estatus_display(), est),
    ]], colWidths=[10 * cm, 7.5 * cm])
    detalle.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 2)]))
    story.append(detalle)
    story.append(Spacer(1, 8))

    _pdf_recuadro(story, est, "Motivo del préstamo", solicitud.motivo)

    story.append(_seccion_titulo("Autorización de descuento", est))
    story.append(Spacer(1, 5))
    story.append(Paragraph(
        "Autorizo a la empresa a descontar de mi nómina el monto de la parcialidad indicada arriba, "
        "en cada uno de los periodos de pago correspondientes, hasta liquidar por completo el préstamo solicitado.",
        est["normal"]))
    story.append(Spacer(1, 10))

    _pdf_cierre(
        story, est, empleado,
        "El trabajador reconoce la deuda por el monto indicado y el patrón autoriza el préstamo en los términos anteriores.",
        ("Firma del trabajador<br/>Solicita y autoriza el descuento", "Jefe directo<br/>Visto bueno", "Recursos Humanos / Patrón<br/>Autoriza"))
    _pdf_construir(doc, story, folio, hoy)
    return _pdf_respuesta(buffer, "solicitud_prestamo", empleado)


@login_required
def solicitud_prestamo_crear(request):
    if request.user.is_superuser:
        empleados_qs = Empleado.objects.all()
    else:
        empleados_qs = Empleado.objects.filter(empresa=request.user.perfilusuario.empresa)
 
    if request.method == 'POST':
        form = SolicitudPrestamoForm(request.POST)
        form.fields['empleado'].queryset = empleados_qs
        if form.is_valid():
            solicitud = form.save()
            # No redirige directo al PDF (congelaba la pantalla): vuelve a la
            # lista de préstamos y el PDF se abre en una pestaña nueva.
            url = reverse('solicitudes_prestamo_lista') + f'?imprimir=prestamo&solicitud_id={solicitud.id}'
            return redirect(url)
    else:
        form = SolicitudPrestamoForm()
        form.fields['empleado'].queryset = empleados_qs
    return render(request, 'empleados/form_prestamo.html', {'form': form})


def _fecha_valida(valor):
    from datetime import date
    if not valor or valor == "None":
        return None
    try:
        date.fromisoformat(valor)
        return valor
    except (ValueError, TypeError):
        return None
 
 
@login_required
def solicitudes_prestamo_lista(request):
    empleado_id = request.GET.get('empleado')
    if empleado_id and not empleado_id.isdigit():
        empleado_id = None
    estatus = request.GET.get('estatus')
    fecha_inicio = _fecha_valida(request.GET.get('fecha_inicio'))
    fecha_fin = _fecha_valida(request.GET.get('fecha_fin'))
 
    if request.user.is_superuser:
        empleados = Empleado.objects.all()
        solicitudes = SolicitudPrestamo.objects.select_related('empleado').order_by('-fecha_solicitud')
    else:
        empleados = Empleado.objects.filter(empresa=request.user.perfilusuario.empresa)
        solicitudes = SolicitudPrestamo.objects.select_related('empleado').order_by('-fecha_solicitud')
        solicitudes = solicitudes.filter(empleado__empresa=request.user.perfilusuario.empresa)
 
    if empleado_id:
        solicitudes = solicitudes.filter(empleado_id=empleado_id)
    if estatus:
        solicitudes = solicitudes.filter(estatus=estatus)
    if fecha_inicio:
        solicitudes = solicitudes.filter(fecha_solicitud__gte=fecha_inicio)
    if fecha_fin:
        solicitudes = solicitudes.filter(fecha_solicitud__lte=fecha_fin)
 
    paginator = Paginator(solicitudes, 20)
    page_number = request.GET.get('page')
    solicitudes_pagina = paginator.get_page(page_number)
 
    return render(request, 'empleados/solicitudes_prestamo_lista.html', {
        'solicitudes': solicitudes_pagina,
        'empleados': empleados,
        'empleado_id': empleado_id,
        'estatus_filtro': estatus,
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'estatus_choices': SolicitudPrestamo.ESTATUS_CHOICES,
    })
 
 
@login_required
def solicitud_prestamo_cambiar_estatus(request, solicitud_id):
    solicitud = get_object_or_404(SolicitudPrestamo, id=solicitud_id)
    _verificar_empresa(request, solicitud.empleado.empresa_id)
 
    if request.method == 'POST':
        nuevo_estatus = request.POST.get('estatus')
        valores_validos = [c[0] for c in SolicitudPrestamo.ESTATUS_CHOICES]
        if nuevo_estatus in valores_validos:
            solicitud.estatus = nuevo_estatus
            solicitud.save(update_fields=['estatus'])
            messages.success(request, f"Estatus actualizado a \"{solicitud.get_estatus_display()}\".")
        else:
            messages.error(request, "Estatus no válido.")
 
    next_url = request.GET.get('next')
    if not next_url or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = None
    return redirect(next_url or 'solicitudes_prestamo_lista')

