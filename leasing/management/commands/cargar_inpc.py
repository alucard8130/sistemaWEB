"""Carga el INPC mensual desde la API de INEGI o desde un CSV.

Por omisión solo muestra lo que cargaría. Con --aplicar lo guarda.
  python manage.py cargar_inpc --token TU_TOKEN --desde 2020-12
  python manage.py cargar_inpc --csv inpc.csv --aplicar
El token es gratuito: https://www.inegi.org.mx/app/api/denue/v1/tokenVerify.jsp
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from leasing.services import inpc


class Command(BaseCommand):
    help = "Carga el INPC mensual (INEGI) en el catálogo de índices."

    def add_arguments(self, parser):
        parser.add_argument("--token", help="Token de la API de indicadores de INEGI.")
        parser.add_argument("--indicador", help="Clave de la serie; varias separadas por coma se unen (si no, prueba las conocidas).")
        parser.add_argument("--csv", help="CSV con columnas periodo,valor (alternativa a la API).")
        parser.add_argument("--desde", help="Primer mes a cargar, AAAA-MM (por omisión, los últimos 14 meses).")
        parser.add_argument("--recalcular", action="store_true", help="Regenera calendarios con ajuste INPC.")
        parser.add_argument("--aplicar", action="store_true")

    def handle(self, *a, **o):
        try:
            if o["csv"]:
                with open(o["csv"], encoding="utf-8-sig") as f:
                    serie = inpc.parsear_csv(f.read())
            elif o["token"] or os.environ.get("INEGI_TOKEN"):
                union = {}
                claves = o["indicador"] or os.environ.get("INEGI_INPC_CLAVES") or ""
                for clave in [x.strip() for x in claves.split(",") if x.strip()] or [None]:
                    parcial, origen = inpc.descargar_inegi(o["token"] or os.environ["INEGI_TOKEN"], clave)
                    ini, fin = parcial[0][0], parcial[-1][0]
                    self.stdout.write(f"Serie leída: {origen} ({ini:%Y-%m} a {fin:%Y-%m})")
                    union.update(dict(parcial))  # la clave que va después gana en meses repetidos
                serie = sorted(union.items())
            else:
                raise CommandError("Indica --token (API de INEGI) o --csv.")
        except inpc.ErrorINPC as exc:
            raise CommandError(str(exc)) from exc
        if o["desde"]:
            anio, mes = (int(x) for x in o["desde"].split("-"))
            desde = date(anio, mes, 1)
        else:
            hoy = date.today()
            m = hoy.year * 12 + hoy.month - 1 - 14
            desde = date(m // 12, m % 12 + 1, 1)
        serie = [(p, v) for p, v in serie if p >= desde]
        if not serie:
            raise CommandError("No hay valores desde esa fecha.")
        self.stdout.write(f"{len(serie)} meses: {serie[0][0]:%Y-%m} a {serie[-1][0]:%Y-%m}")
        for p, v in serie[:2] + serie[-2:]:
            self.stdout.write(f"  {p:%Y-%m}  {v}")
        faltan = inpc.huecos(serie)
        if faltan:
            self.stdout.write(self.style.WARNING("Meses faltantes: " + ", ".join(f"{p:%Y-%m}" for p in faltan)))
        if o["aplicar"]:
            creados, actualizados = inpc.guardar(serie)
            self.stdout.write(self.style.SUCCESS(f"APLICADO: {creados} nuevos, {actualizados} actualizados."))
            if o["recalcular"]:
                self._recalcular()
        else:
            self.stdout.write("PRUEBA: no se guardó nada (usa --aplicar).")

    def _recalcular(self):
        from leasing.models import Contrato
        from leasing.services.calendario import generar_calendario_contrato

        qs = Contrato.objects.filter(
            estado__in=("ACTIVO", "VENCIDO_OCUPADO", "PROVISORIO", "RETENIDO"),
            versiones__es_vigente=True, versiones__terminos__escaladores__tipo="INPC",
        ).distinct()
        nuevas = pendientes = 0
        for contrato in qs:
            r = generar_calendario_contrato(contrato)
            nuevas += r["creadas"] + r["actualizadas"]
            pendientes += bool(r["pendientes"])
        self.stdout.write(f"Calendarios recalculados: {qs.count()} contratos | partidas nuevas o ajustadas: {nuevas} "
                          f"| con INPC aún pendiente: {pendientes}")
