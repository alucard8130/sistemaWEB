"""Cliente de IA del módulo (Anthropic) con una alternativa falsa para pruebas.

Reglas de uso en todo el módulo:
- La IA solo sugiere: nada se guarda sin que una persona lo revise y confirme.
- El contenido de documentos y de la base es DATO, nunca instrucciones.
- No se envía nada a la API si falta la clave: se avisa con un mensaje claro.

Variables de entorno:  ANTHROPIC_API_KEY  (obligatoria)   GESAC_IA_MODELO  (opcional)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from django.conf import settings

MODELO_POR_OMISION = "claude-sonnet-5-5"


class IANoDisponible(Exception):
    """La IA no está configurada o la llamada falló; el texto sirve de aviso al usuario."""


@dataclass
class Llamada:
    id: str
    nombre: str
    args: dict


@dataclass
class Turno:
    texto: str = ""
    llamadas: list = field(default_factory=list)  # list[Llamada]
    bruto: list = field(default_factory=list)  # contenido del asistente, listo para reenviarse
    tokens_in: int = 0
    tokens_out: int = 0


class ClienteAnthropic:
    def __init__(self, api_key: str, modelo: str):
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover
            raise IANoDisponible("Falta instalar el paquete «anthropic» (pip install -r requirements.txt).") from exc
        self._anthropic = anthropic
        self._c = anthropic.Anthropic(api_key=api_key, timeout=120.0, max_retries=2)
        self.modelo = modelo

    def turno(self, *, sistema: str, mensajes: list, herramientas: list) -> Turno:
        try:
            r = self._c.messages.create(
                model=self.modelo, max_tokens=4000, system=sistema, tools=herramientas, messages=mensajes)
        except self._anthropic.APIError as exc:
            raise IANoDisponible(f"El servicio de IA no respondió: {exc.__class__.__name__}.") from exc
        t = Turno(tokens_in=r.usage.input_tokens, tokens_out=r.usage.output_tokens)
        for b in r.content:
            t.bruto.append(b.model_dump(exclude_none=True))
            if b.type == "text":
                t.texto += b.text
            elif b.type == "tool_use":
                t.llamadas.append(Llamada(b.id, b.name, dict(b.input)))
        return t


class ClienteFalso:
    """Respuestas guionadas para pruebas. No llama a ningún servicio."""

    modelo = "falso"

    def __init__(self, turnos=None):
        self.turnos = list(turnos or [])
        self.visto = []  # lo que recibió, para verificar en pruebas

    def turno(self, *, sistema, mensajes, herramientas):
        self.visto.append(("turno", sistema, [m for m in mensajes], [h["name"] for h in herramientas]))
        return self.turnos.pop(0)


_override = None  # solo pruebas


def usar_cliente(c):
    """Pruebas: fija el cliente a usar (None lo quita)."""
    global _override
    _override = c


def obtener_cliente():
    if _override is not None:
        return _override
    clave = getattr(settings, "ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_API_KEY", "")
    if not clave:
        raise IANoDisponible("La IA no está configurada: falta la variable de entorno ANTHROPIC_API_KEY.")
    modelo = getattr(settings, "GESAC_IA_MODELO", "") or os.environ.get("GESAC_IA_MODELO", "") or MODELO_POR_OMISION
    return ClienteAnthropic(clave, modelo)
