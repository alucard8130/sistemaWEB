"""Impresión del contrato de locales a partir de los machotes autorizados.

Los machotes viven en ``leasing/machotes/*.txt`` con marcadores ``{{campo}}``. El texto legal se
conserva tal cual; solo se llenan los espacios en blanco con los datos del contrato. Todo dato que
falte queda como línea en blanco para llenarlo a mano, y ``faltantes`` lo reporta al usuario.
"""
from __future__ import annotations

import io
import re
from decimal import Decimal
from pathlib import Path

from num2words import num2words

from ..models import Contrato
from .contratos import duracion_texto

MACHOTES = Path(__file__).resolve().parent.parent / "machotes"
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre"]
LINEA = "_" * 24
HORARIO = "8:00 a las 21:00 horas"


class ImpresionNoDisponible(Exception):
    pass


def fecha_larga(d) -> str:
    return f"{d.day} de {MESES[d.month - 1]} de {d.year}" if d else ""


def monto(valor) -> str:
    return f"{Decimal(valor):,.2f}"


def importe_en_letra(valor) -> str:
    """'DIEZ MIL PESOS 00/100 M.N.' (formato del contrato impreso)."""
    v = Decimal(valor).quantize(Decimal("0.01"))
    entero, cent = int(v), int((v - int(v)) * 100)
    palabras = "UN" if entero == 1 else num2words(entero, lang="es").upper()
    unidad = "PESO" if entero == 1 else "PESOS"
    if entero and entero % 1_000_000 == 0:
        unidad = "DE PESOS"
    return f"{palabras} {unidad} {cent:02d}/100 M.N."


def nombre_machote(contrato: Contrato) -> str:
    if contrato.tipo != "LOCAL":
        raise ImpresionNoDisponible("Por ahora solo se imprimen contratos de locales.")
    base = "subarrendamiento" if contrato.rol == "SUBARRIENDO" else "arrendamiento"
    return f"{base}_{'multianual' if contrato.duracion == 'MULTIANUAL' else 'anual'}"


def valores(contrato: Contrato) -> tuple[dict, list[str]]:
    """Diccionario campo → texto y lista de datos que faltan (legibles)."""
    v = contrato.version_vigente
    cu = v.unidades.select_related("unidad__inmueble").first()
    arr = contrato.partes.filter(rol_parte="ARRENDATARIO").select_related("contraparte").first()
    fia = contrato.partes.filter(rol_parte="FIADOR").select_related("contraparte").first()
    cfg = getattr(contrato.empresa, "config_arrendamiento", None)
    terminos = {t.concepto.clave: t for t in v.terminos.select_related("concepto")}

    d: dict[str, str] = {}
    falta: list[str] = []

    def poner(clave, valor, etiqueta=None):
        valor = (str(valor).strip() if valor is not None else "")
        if valor:
            d[clave] = valor
        else:
            d[clave] = LINEA
            if etiqueta:
                falta.append(etiqueta)

    poner("arrendadora", contrato.empresa.nombre.upper())
    poner("arrendatario", arr.contraparte.razon_social.upper() if arr else "", "Arrendatario")
    poner("rep_arrendatario", arr.contraparte.representante_legal.upper() if arr else "", "Representante legal del arrendatario")
    poner("apoderado", contrato.apoderado.nombre.upper() if contrato.apoderado else "", "Apoderado de la arrendadora")
    u = cu.unidad if cu else None
    poner("local", u.clave if u else "", "Local")
    ubic = ""
    if u:
        ubic = u.inmueble.nombre + (f", {u.inmueble.direccion}" if u.inmueble.direccion else "")
    poner("ubicacion", ubic, "Ubicación de la unidad comercial")
    poner("m2", f"{u.m2_rentables:,.2f}" if u else "", "Superficie")

    renta = terminos["RENTA"].monto if "RENTA" in terminos else None
    mant = terminos["MANTENIMIENTO"].monto if "MANTENIMIENTO" in terminos else None
    dep = terminos["DEPOSITO"] if "DEPOSITO" in terminos else None
    for clave, val, et in (("renta", renta, "Renta"), ("mant", mant, "Mantenimiento")):
        if val is None:
            poner(f"{clave}_num", ""); poner(f"{clave}_letra", ""); poner(f"{clave}_ambos", "", et)
        else:
            d[f"{clave}_num"] = monto(val)
            d[f"{clave}_letra"] = importe_en_letra(val)
            d[f"{clave}_ambos"] = f"{monto(val)} ({importe_en_letra(val)})"
    if dep is not None and dep.monto:
        d["dep_num"], d["dep_letra"] = monto(dep.monto), importe_en_letra(dep.monto)
        d["dep_ambos"] = f"{monto(dep.monto)} ({importe_en_letra(dep.monto)})"
        poner("dep_fecha", fecha_larga(dep.fecha_inicio), "Fecha límite del depósito")
    else:
        poner("dep_num", ""); poner("dep_letra", ""); poner("dep_ambos", "", "Depósito en garantía")
        poner("dep_fecha", "")

    poner("cuenta", cfg.cuenta_cobranza if cfg else "", "Cuenta de cobranza (Configuración)")
    poner("banco", cfg.banco_cobranza if cfg else "", "Banco de cobranza (Configuración)")
    poner("dom_arrendadora", cfg.domicilio_notificaciones if cfg else "", "Domicilio de la arrendadora (Configuración)")
    poner("plazo", duracion_texto(v.fecha_inicio, v.fecha_fin))
    inicio_renta = v.fecha_inicio_renta or v.fecha_inicio
    poner("inicio_renta", fecha_larga(inicio_renta))
    d["gracia"] = str(max(0, (inicio_renta - v.fecha_inicio).days))
    poner("giro", v.giro.nombre if v.giro else "", "Giro autorizado")
    poner("apertura", v.plazo_apertura_dias if v.plazo_apertura_dias is not None else "", "Días para abrir al público")
    poner("horario", HORARIO)
    poner("dom_arrendatario", arr.direccion if arr else "")
    poner("fiador", fia.contraparte.razon_social.upper() if fia else "", "Fiador")
    poner("dom_fiador", fia.direccion if fia else "")
    poner("garantia", fia.inmueble_garantia if fia else "")
    poner("registro", fia.registro_publico if fia else "")
    poner("fecha_firma", fecha_larga(v.fecha_firma or v.fecha_inicio))
    return d, falta


def texto_contrato(contrato: Contrato) -> tuple[str, list[str]]:
    plantilla = (MACHOTES / f"{nombre_machote(contrato)}.txt").read_text(encoding="utf-8")
    d, falta = valores(contrato)
    texto = re.sub(r"\{\{(\w+)\}\}", lambda m: d.get(m.group(1), LINEA), plantilla)
    return texto, falta


# --------------------------------------------------------------------------
# Word
# --------------------------------------------------------------------------
_TITULOS = re.compile(r"^\s*(CONTRATO DE (SUB)?ARRENDAMIENTO|A N T E C E D E N T E S|C L A U S U L A S)\s*$")
_CLAUSULA = re.compile(r"^\s*([A-ZÁÉÍÓÚÑ]{4,}(?: [A-ZÁÉÍÓÚÑ]{3,})?\s?[-.]+)\s*(.*)$")


def contrato_docx(contrato: Contrato) -> tuple[bytes, list[str]]:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt

    texto, falta = texto_contrato(contrato)
    sub = contrato.rol == "SUBARRIENDO"
    # El bloque de firmas del machote usa tabuladores; se reconstruye como tabla.
    corte = texto.find("Leído que fue")
    cuerpo, cierre = (texto[:corte], texto[corte:]) if corte != -1 else (texto, "")

    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Cm(2.5)
    sec.top_margin = sec.bottom_margin = Cm(2.2)
    est = doc.styles["Normal"]
    est.font.name, est.font.size = "Arial", Pt(10.5)

    def parrafo(txt, negrita=False, centrado=False, justificado=True):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        if centrado:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif justificado:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        r = p.add_run(txt)
        r.bold = negrita
        return p

    for linea in cuerpo.replace("\r", "").split("\n"):
        t = linea.replace("\t", "    ").strip()
        if not t or set(t) <= {"_"}:
            continue
        if _TITULOS.match(t):
            parrafo(t, negrita=True, centrado=True)
            continue
        m = _CLAUSULA.match(linea.replace("\t", " "))
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        if m:
            p.add_run(m.group(1).strip() + " ").bold = True
            p.add_run(m.group(2).strip())
        else:
            p.add_run(t)

    if cierre:
        primera = cierre.split("\n\n", 1)[0].replace("\t", " ").strip()
        parrafo(re.sub(r"\s+", " ", primera))
        d, _ = valores(contrato)
        parte_a = "LA SUBARRENDADORA" if sub else "LA ARRENDADORA"
        parte_b = "EL SUBARRENDATARIO" if sub else "EL ARRENDATARIO"
        tabla = doc.add_table(rows=1, cols=2)
        for celda, (rol, firmante, extra) in zip(
            tabla.rows[0].cells,
            ((parte_a, d["apoderado"], "REPRESENTANTE LEGAL"), (parte_b, d["arrendatario"], d["rep_arrendatario"])),
        ):
            celda.text = ""
            p = celda.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.add_run(rol + "\n\n\n\n").bold = True
            p.add_run("_" * 32 + f"\n{firmante}\n{extra if extra != LINEA else ''}")
        doc.add_paragraph()
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run("EL FIADOR\n\n\n\n").bold = True
        p.add_run("_" * 32 + f"\n{d['fiador'] if d['fiador'] != LINEA else ''}")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), falta
