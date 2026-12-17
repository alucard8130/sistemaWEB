"""Análisis de mantenimiento sin IA: fallas recurrentes y sugerencia de clasificación.

Todo se calcula con los datos del propio sistema y con reglas de palabras: no consume tokens.
La sugerencia solo ayuda; la persona que atiende decide el tipo y la prioridad.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Count, DecimalField, F, Max, Sum, When

from ..models import Incidencia
from . import mantenimiento as man

D = Decimal
MINIMO_RECURRENTE = 3
DIAS_VENTANA = 365


# --------------------------------------------------------------------------
# Fallas recurrentes
# --------------------------------------------------------------------------
def _costo():
    """Costo real si ya se cerró; estimado si sigue abierta."""
    return Sum(Case(When(estado="CERRADA", then=F("costo_real")), default=F("costo_estimado"),
                    output_field=DecimalField(max_digits=14, decimal_places=2)))


def recurrentes(usuario, empresa, dias=DIAS_VENTANA, minimo=MINIMO_RECURRENTE, hoy=None, limite=20):
    """Mismo tipo de falla repetida en el mismo local (o inmueble, si no se indicó local) en `dias` días."""
    hoy = hoy or date.today()
    qs = (
        man.incidencias_visibles(usuario, empresa)
        .filter(fecha_reporte__gte=hoy - timedelta(days=dias)).exclude(estado="CANCELADA").exclude(tipo="OTRO")
    )
    filas = (
        qs.values("inmueble_id", "unidad_id", "tipo")
        .annotate(n=Count("id"), costo=_costo(), ultima=Max("fecha_reporte"))
        .filter(n__gte=minimo).order_by("-n", "-ultima")[:limite]
    )
    filas = list(filas)
    if not filas:
        return []
    from ..models import Inmueble, Unidad
    inm = {i.pk: i for i in Inmueble.objects.filter(pk__in={f["inmueble_id"] for f in filas})}
    uni = {u.pk: u for u in Unidad.objects.filter(pk__in={f["unidad_id"] for f in filas if f["unidad_id"]})}
    tipos = dict(Incidencia.Tipo.choices)
    for f in filas:
        f["inmueble"] = inm[f["inmueble_id"]]
        f["unidad"] = uni.get(f["unidad_id"])
        f["tipo_nombre"] = tipos.get(f["tipo"], f["tipo"])
        f["costo"] = f["costo"] or D("0")
        f["lugar"] = f["inmueble"].nombre + (f" · local {f['unidad'].clave}" if f["unidad"] else "")
    return filas


def historial(inc, dias=DIAS_VENTANA):
    """Cuántas veces se ha reportado este mismo tipo de falla en el mismo lugar (incluida esta).

    Devuelve None si es la primera o si el tipo es «Otro» (no se puede comparar).
    """
    if inc.tipo == "OTRO":
        return None
    qs = (
        Incidencia.objects.de_empresa(inc.empresa).filter(tipo=inc.tipo, inmueble_id=inc.inmueble_id)
        .exclude(estado="CANCELADA")
        .filter(fecha_reporte__lte=inc.fecha_reporte, fecha_reporte__gte=inc.fecha_reporte - timedelta(days=dias))
    )
    qs = qs.filter(unidad_id=inc.unidad_id) if inc.unidad_id else qs.filter(unidad__isnull=True)
    r = qs.aggregate(n=Count("id"), costo=_costo())
    if r["n"] < 2:
        return None
    anteriores = list(qs.exclude(pk=inc.pk).order_by("-fecha_reporte", "-id")[:5])
    return {"n": r["n"], "costo": r["costo"] or D("0"), "anteriores": anteriores, "dias": dias,
            "sugiere_fondo": r["n"] >= MINIMO_RECURRENTE}


# --------------------------------------------------------------------------
# Sugerencia de clasificación (reglas)
# --------------------------------------------------------------------------
def _norm(t: str) -> str:
    t = unicodedata.normalize("NFD", (t or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


TIPOS = {  # el orden desempata
    "FILTRACION": ("gotera", "filtra", "humedad", "techo", "azotea", "lamina", "impermeab", "escurre", "gotea"),
    "ELECTRICO": ("luz", "electric", "apagon", "corto", "contacto", "apagador", "lampara", "cableado", "energia",
                  "interruptor", "centro de carga", "transformador", "chispa", "foco"),
    "HIDRAULICO": ("fuga", "tuberia", "drenaje", "coladera", "sanitario", "inodoro", "wc", "llave", "bomba",
                   "cisterna", "azolv", "atasc", "sin agua", "tinaco", "lavabo"),
    "AIRE": ("aire acondicionado", "clima", "minisplit", "mini split", "enfriamiento", "climatiz", "compresor",
             "ventilacion", "extractor"),
    "ESTRUCTURA": ("grieta", "fisura", "muro", "piso", "losa", "columna", "cortina", "puerta", "vidrio", "cristal",
                   "herreria", "escalera", "pared", "derrumbe", "colapso"),
    "LIMPIEZA": ("limpieza", "basura", "plaga", "fumig", "cucaracha", "rata", "sucio", "mosca"),
    "SEGURIDAD": ("robo", "alarma", "camara", "cctv", "cerradura", "vandal", "incendio", "extintor", "asalto",
                  "seguridad", "intrus"),
}
URGENTE = ("incendio", "humo", "corto", "chispa", "inundacion", "peligro", "riesgo", "derrumbe", "colapso", "gas",
           "descarga", "electrocut", "asalto", "sin energia", "apagon general")
ALTA = ("fuga", "sin agua", "gotera", "filtra", "gotea", "plaga", "atasc", "azolv", "apagon", "robo", "no cierra",
        "no abre", "cortina", "cerradura", "sin aire", "se cae", "se inunda")
BAJA = ("foco", "pintura", "estetic", "cosmetic", "rayon", "mancha", "limpieza", "sucio", "decoracion")


def _hay(texto, claves):
    """Claves cortas (≤4 letras, p. ej. «gas», «luz») solo cuentan como palabra completa; las largas, por raíz."""
    palabras = set(re.findall(r"[a-z0-9]+", texto))
    salida = []
    for k in claves:
        corta = len(k) <= 4 and " " not in k
        if (corta and (k in palabras or k + "s" in palabras)) or (not corta and k in texto):
            salida.append(k)
    return salida


def sugerir_clasificacion(descripcion: str) -> dict:
    """{'tipo', 'prioridad', 'motivos'}. Sin coincidencias: tipo OTRO y prioridad MEDIA."""
    t = _norm(descripcion)
    puntos = {tipo: _hay(t, claves) for tipo, claves in TIPOS.items()}
    mejor = max(puntos.items(), key=lambda kv: len(kv[1]))
    tipo = mejor[0] if mejor[1] else "OTRO"
    motivos = list(mejor[1]) if mejor[1] else []
    if (u := _hay(t, URGENTE)):
        prioridad, motivos = "URGENTE", motivos + [f"urgente: {', '.join(u)}"]
    elif (a := _hay(t, ALTA)):
        prioridad, motivos = "ALTA", motivos + [f"alta: {', '.join(a)}"]
    elif (b := _hay(t, BAJA)):
        prioridad, motivos = "BAJA", motivos + [f"baja: {', '.join(b)}"]
    else:
        prioridad = "MEDIA"
    return {"tipo": tipo, "prioridad": prioridad, "motivos": motivos}


@transaction.atomic
def aplicar_clasificacion(inc, usuario, tipo, prioridad):
    """Cambia tipo y prioridad de una incidencia abierta (queda en bitácora)."""
    if inc.estado not in man.ABIERTAS:
        raise ValidationError("Solo se reclasifican incidencias abiertas o en proceso.")
    if tipo not in Incidencia.Tipo.values or prioridad not in Incidencia.Prioridad.values:
        raise ValidationError("Tipo o prioridad inválidos.")
    anterior = {"tipo": inc.tipo, "prioridad": inc.prioridad}
    inc.tipo, inc.prioridad = tipo, prioridad
    inc.save(update_fields=["tipo", "prioridad", "actualizado_en"])
    man._bitacora(inc, usuario, "RECLASIFICAR_INCIDENCIA", anterior, {"tipo": tipo, "prioridad": prioridad},
                  "Sugerencia aplicada")
    return inc
