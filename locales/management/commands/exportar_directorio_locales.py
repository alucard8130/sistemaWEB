"""Exporta a CSV los datos PUBLICOS de los locales de una empresa, para armar el
directorio de un sitio web (por ejemplo el de una plaza comercial).

Solo lectura: no modifica nada. Exporta unicamente numero de local, ubicacion,
giro, estado (ocupado/disponible), superficie y el nombre del cliente asignado
(para que lo revises y lo cambies por el nombre comercial). NO exporta cuotas,
saldos, RFC, correos, telefonos ni referencias de pago.

    python manage.py exportar_directorio_locales --empresa 12 > locales.csv
    python manage.py exportar_directorio_locales --empresa 12 --salida locales.csv
"""
import csv
import sys

from django.core.management.base import BaseCommand, CommandError

from empresas.models import Empresa
from locales.models import LocalComercial

COLUMNAS = [
    'nombre', 'giro', 'local', 'zona', 'estado', 'm2',
    'whatsapp', 'telefono', 'horario', 'descripcion', 'facebook', 'instagram', 'logo',
]


class Command(BaseCommand):
    help = 'Exporta a CSV los datos publicos de los locales de una empresa (directorio web).'

    def add_arguments(self, parser):
        parser.add_argument('--empresa', type=int, required=True, help='ID de la empresa.')
        parser.add_argument('--salida', help='Archivo CSV de salida (por defecto, pantalla).')
        parser.add_argument('--todos', action='store_true',
                            help='Incluye casas, departamentos, bodegas, etc. (por defecto solo locales y oficinas).')

    def handle(self, *args, **opts):
        try:
            empresa = Empresa.objects.get(pk=opts['empresa'])
        except Empresa.DoesNotExist as e:
            raise CommandError(f"No existe la empresa {opts['empresa']}") from e

        qs = (LocalComercial.objects
              .filter(empresa=empresa, activo=True, fecha_baja__isnull=True)
              .select_related('cliente')
              .order_by('numero'))
        if not opts['todos']:
            qs = qs.filter(tipo_propiedad__in=['local', 'oficina'])

        destino = open(opts['salida'], 'w', newline='', encoding='utf-8-sig') if opts['salida'] else sys.stdout  # noqa: SIM115
        try:
            w = csv.DictWriter(destino, fieldnames=COLUMNAS)
            w.writeheader()
            total = disponibles = 0
            for loc in qs:
                disponible = loc.status == 'disponible' or loc.cliente_id is None
                if loc.status in ('legal', 'venta', 'mantenimiento'):
                    estado = 'no_publicar'  # el administrador decide si lo muestra
                else:
                    estado = 'disponible' if disponible else 'ocupado'
                total += 1
                disponibles += estado == 'disponible'
                w.writerow({
                    'nombre': '' if estado == 'disponible' else (loc.cliente.nombre if loc.cliente_id else ''),
                    'giro': loc.giro or '',
                    'local': loc.numero,
                    'zona': loc.ubicacion or '',
                    'estado': estado,
                    'm2': loc.superficie_m2 if loc.superficie_m2 is not None else '',
                })
        finally:
            if opts['salida']:
                destino.close()
        self.stderr.write(self.style.SUCCESS(
            f'{empresa.nombre}: {total} local(es) exportado(s), {disponibles} disponible(s). '
            'Revisa la columna "nombre" (cambia por el nombre comercial) y borra las filas "no_publicar" que no quieras mostrar.'
        ))
