"""Archivo de F29: guarda el PDF original, registra el pago y arma el resumen anual."""

import os
import tempfile
from datetime import date

from django.core.files.base import ContentFile
from django.db import transaction

from core.models import Empresa

from .extractor import extraer_datos_f29
from .models import CodigoF29, DeclaracionF29

MAX_PDF = 5 * 1024 * 1024
MAX_COMPROBANTE = 10 * 1024 * 1024
MESES = ['Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio', 'Julio',
         'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre']
TIPOS_COMPROBANTE = {'pdf': b'%PDF', 'png': b'\x89PNG', 'jpg': b'\xff\xd8\xff', 'jpeg': b'\xff\xd8\xff'}

# Columnas del resumen anual: (título, códigos que se suman)
COLUMNAS = [
    ('Base PPM', (563,)),
    ('Débito IVA', (538,)),
    ('Crédito IVA', (537,)),
    ('Remanente', (77,)),
    ('IVA a pagar', (89,)),
    ('PPM', (62,)),
    ('Retenciones', (48, 151)),
]
SIN_TOTAL = {'Crédito IVA', 'Remanente'}  # arrastran el mes anterior: sumarlos no significa nada


def normalizar_rut(rut):
    return (rut or '').replace('.', '').replace('-', '').replace(' ', '').upper().lstrip('0')


def leer_pdf(contenido):
    if not contenido.startswith(b'%PDF') or len(contenido) > MAX_PDF:
        return None
    ruta = ''
    try:
        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
            ruta = tmp.name
            tmp.write(contenido)
        return extraer_datos_f29(ruta)[0]
    except Exception:  # PDF dañado o con clave
        return None
    finally:
        if ruta:
            os.remove(ruta)


def reemplazar_archivo(f29, campo, contenido, nombre):
    """Guarda el archivo nuevo y borra el anterior recién cuando el cambio quedó firme."""
    archivo = getattr(f29, campo)
    anterior, storage = archivo.name, archivo.storage
    archivo.save(nombre, ContentFile(contenido), save=False)
    nuevo = archivo.name
    f29.save()
    if anterior and anterior != nuevo:
        transaction.on_commit(lambda: storage.delete(anterior))


def aplicar_presentacion(f29, datos):
    """Copia lo que el SII imprime al pie. Un F29 pagado en línea (PEL) ya trae la fecha de pago."""
    for campo in ('tipo_declaracion', 'banco', 'medio_pago'):
        setattr(f29, campo, datos.get(campo) or '')
    f29.fecha_presentacion = datos.get('fecha_presentacion')
    if f29.medio_pago == 'PEL' and f29.banco and f29.total_con_recargo > 0 and not f29.fecha_pago:
        f29.fecha_pago = f29.fecha_presentacion
        f29.monto_pagado = f29.total_con_recargo


def cargar_pdf(contenido, empresas, reemplazar=False):
    """Procesa un PDF de la carga masiva. Devuelve (estado, mensaje, declaración o None)."""
    datos = leer_pdf(contenido)
    if not datos:
        return 'error', 'No es un PDF legible de hasta 5 MB.', None
    if not (datos['rut'] and datos['folio'] and datos['mes'] and datos['ano'] and '91' in datos['codigos']):
        return 'error', 'No se reconoce como un F29 del SII. Súbelo de a uno para revisarlo.', None
    if not 1 <= datos['mes'] <= 12:
        return 'error', 'El período del F29 no es válido.', None
    empresa = empresas.get(normalizar_rut(datos['rut']))
    if not empresa:
        return 'error', f"El RUT {datos['rut']} no está entre tus empresas.", None

    with transaction.atomic():
        Empresa.objects.select_for_update().get(pk=empresa.pk)
        if DeclaracionF29.objects.filter(folio=datos['folio']).exclude(
            empresa=empresa, mes=datos['mes'], ano=datos['ano'],
        ).exists():
            return 'error', f"El folio {datos['folio']} ya está registrado en otra declaración.", None
        f29 = DeclaracionF29.objects.filter(empresa=empresa, mes=datos['mes'], ano=datos['ano']).first()
        if f29 and f29.folio == datos['folio']:
            if f29.archivo:
                return 'igual', 'Ya estaba guardado.', f29
            # Conserva los montos, que pudieron corregirse a mano, y completa el respaldo.
            aplicar_presentacion(f29, datos)
            reemplazar_archivo(f29, 'archivo', contenido, 'f29.pdf')
            return 'ok', 'Ya existía: se agregó el PDF.', f29
        if f29 and f29.asientos_generados.exists():
            return 'error', f'Ese mes tiene otro F29 (folio {f29.folio}) con asientos contables. Revísalo a mano.', f29
        if f29 and not reemplazar:
            return 'error', f'Ese mes ya tiene otro F29 (folio {f29.folio}). Marca «Reemplazar» si es una rectificatoria.', f29
        if f29 and f29.fecha_presentacion and datos['fecha_presentacion'] and (
                datos['fecha_presentacion'] < f29.fecha_presentacion):
            return 'igual', f'Se mantuvo el F29 folio {f29.folio}, que es posterior.', f29
        if f29:
            f29.fecha_pago = f29.monto_pagado = None
        else:
            f29 = DeclaracionF29(empresa=empresa, mes=datos['mes'], ano=datos['ano'])
        f29.folio = datos['folio']
        f29.datos_extraidos = datos['codigos']
        f29.total_a_pagar = datos['codigos']['91']
        for codigo, glosa in datos['glosas'].items():
            CodigoF29.objects.get_or_create(codigo=codigo, defaults={'descripcion': glosa[:255]})
        aplicar_presentacion(f29, datos)
        f29.verificar_cuadratura()
        reemplazar_archivo(f29, 'archivo', contenido, 'f29.pdf')
    if f29.estado == 'error':
        return 'aviso', 'Guardado, pero la cuadratura no coincide.', f29
    return 'ok', 'Guardado.', f29


def ultimo_mes_exigible(ano, hoy=None):
    """El F29 de un mes se declara al mes siguiente."""
    hoy = hoy or date.today()
    if ano < hoy.year:
        return 12
    return hoy.month - 1 if ano == hoy.year else 0


def resumen_anual(empresa, ano):
    por_mes = {f.mes: f for f in DeclaracionF29.objects.filter(empresa=empresa, ano=ano)}
    exigible = ultimo_mes_exigible(ano)
    filas = []
    for mes in range(1, 13):
        f29 = por_mes.get(mes)
        filas.append({
            'mes': MESES[mes - 1], 'f29': f29, 'falta': not f29 and mes <= exigible,
            'valores': [sum(f29.valor(c) for c in codigos) if f29 else None for _, codigos in COLUMNAS],
        })
    totales = [
        None if titulo in SIN_TOTAL else sum(f['valores'][i] or 0 for f in filas)
        for i, (titulo, _) in enumerate(COLUMNAS)
    ]
    return {
        'columnas': [titulo for titulo, _ in COLUMNAS], 'filas': filas, 'totales': totales,
        'total_pagar': sum(f.total_a_pagar for f in por_mes.values()),
        'faltan': [f['mes'] for f in filas if f['falta']],
    }


def tablero(ano):
    """Una fila por empresa con contabilidad y el estado de sus 12 meses."""
    exigible = ultimo_mes_exigible(ano)
    declaraciones = {}
    for f29 in DeclaracionF29.objects.filter(ano=ano):
        declaraciones[(f29.empresa_id, f29.mes)] = f29
    empresas = Empresa.objects.filter(tiene_contabilidad=True) | Empresa.objects.filter(
        pk__in={empresa_id for empresa_id, _ in declaraciones})
    return [{
        'empresa': empresa,
        'meses': [{
            'f29': declaraciones.get((empresa.pk, mes)), 'falta': mes <= exigible,
        } for mes in range(1, 13)],
    } for empresa in empresas.distinct().order_by('razon_social')]
