"""Despachos de piña: bloques de nave del CSV publicado, solo columnas A–G."""
import csv
import io
import logging
import re
import unicodedata
from datetime import datetime

import pytz
import requests
from django.conf import settings
from django.core.cache import cache

from invergesal.services.saldos_ecuador import (
    CACHE_TIMEOUT,
    _parse_di,
    get_fetch_timeout,
    parse_numero_chileno,
)

logger = logging.getLogger(__name__)

CSV_URL_DESPACHOS = (
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vTwE4fSqakYZeQIj42lo0jFcRnpn-pbFcXPdj5_9QwthIH0C9nj_nd-8SOOzsYFEA/'
    'pub?gid=1107584981&single=true&output=csv'
)
CAJAS_POR_PALLET = 54
PALLET_MIN = 0.5
PALLET_MAX = 8
PESTANA_DESPACHOS = 'despachos'

_CACHE_BLOQUES = 'invergesal_despachos_pina_bloques'
_CACHE_INFO = 'invergesal_despachos_pina_info'
_PARTE_CALIBRE = re.compile(r'^(\d+(?:[.,]\d+)?)\*(\d+)$')
_ANIO_LARGO = re.compile(r'(20\d{2})')
_FECHA_CORTA = re.compile(r'(\d{1,2})[/-](\d{1,2})[/-](\d{2})$')

# Nombre en pantalla y lo que se acepta escrito en el Excel.
VENDEDORES = (
    ('Pepe', ('pepe', 'pepe salazar')),
    ('Milena', ('milena',)),
    ('Pedro Palma', ('pedro palma', 'palma')),
    ('Francisco Galea', ('francisco galea', 'galea', 'fco galea')),
    ('Italo', ('italo',)),
    ('Edu', ('edu',)),
    ('Raul Meza', ('raul meza', 'raul mesa')),
    ('Mario Sandoval', ('mario sandoval',)),
    ('Jorge Vera', ('jorge vera',)),
    ('Nicolas', ('nicolas',)),
    ('Jodogon', ('jodogon',)),
    ('Lili', ('lili',)),
    ('Gazafruit', ('gazafruit',)),
)

_IDX = {
    'descarga': 1,
    'camara': 2,
    'cosecha': 3,
    'di': 4,
    'nave': 5,
    'marca': 7,
    'guia': 9,
    'semana': 10,
    'cajas': 11,
}


def _norm(texto):
    plano = unicodedata.normalize('NFD', str(texto or ''))
    plano = ''.join(c for c in plano if unicodedata.category(c) != 'Mn')
    return ' '.join(plano.lower().split())


def _etiqueta(texto):
    return _norm(texto).upper().replace('.', '')


def _mapa_vendedores():
    mapa = {}
    for nombre, aliases in VENDEDORES:
        mapa[_norm(nombre)] = nombre
        for alias in aliases:
            mapa[_norm(alias)] = nombre
    return mapa


_VENDEDOR = _mapa_vendedores()


def _celda(row, idx):
    if idx is None or idx < 0 or idx >= len(row):
        return ''
    return str(row[idx] or '').strip()


def _es_descarga(row):
    return any(_etiqueta(c) == 'DESCARGA' for c in row[:4])


def _es_detalle(row):
    return _etiqueta(_celda(row, 0)) == 'DI' and _etiqueta(_celda(row, 2)) == 'DESTINO'


def _es_cierre(row):
    for idx in (0, 1, 2):
        if _etiqueta(_celda(row, idx)) in ('TOTAL', 'SALDO'):
            return True
    return False


def _indice(row, nombre, default):
    buscado = _etiqueta(nombre)
    for i, celda in enumerate(row):
        if _etiqueta(celda) == buscado:
            return i
    return default


def _anio_de(texto):
    texto = str(texto or '').strip()
    if not texto:
        return None
    largo = _ANIO_LARGO.search(texto)
    if largo:
        return int(largo.group(1))
    corto = _FECHA_CORTA.search(texto)
    if corto:
        return 2000 + int(corto.group(3))
    return None


def _semana_de(texto):
    numero = parse_numero_chileno(texto)
    if numero <= 0:
        return None
    semana = int(round(numero))
    if 1 <= semana <= 53:
        return semana
    return None


def _es_contenedor(texto):
    token = str(texto or '').strip().upper().replace(' ', '')
    if len(token) < 7:
        return False
    if not re.fullmatch(r'[A-Z0-9]+', token):
        return False
    return any(c.isalpha() for c in token) and any(c.isdigit() for c in token)


def _fmt_num(numero):
    if abs(numero - round(numero)) < 1e-9:
        return str(int(round(numero)))
    return f'{numero:.1f}'.replace('.', ',')


def _clasificar_calibre(calibre, cantidad):
    """Devuelve texto de pallets si el calibre es válido, y la lista de alertas."""
    bruto = str(calibre or '').strip()
    if not bruto:
        return '', ['Esta fila no tiene calibre.']
    partes = [p.strip().replace(' ', '') for p in bruto.split('/') if p.strip()]
    parseadas = []
    malos = []
    for parte in partes:
        match = _PARTE_CALIBRE.match(parte)
        if not match:
            malos.append(parte)
            continue
        try:
            pallets = float(match.group(1).replace(',', '.'))
        except ValueError:
            malos.append(parte)
            continue
        cal = int(match.group(2))
        if pallets < PALLET_MIN or pallets > PALLET_MAX:
            malos.append(parte)
            continue
        parseadas.append((pallets, cal))
    if malos or len(parseadas) != len(partes):
        lista = ', '.join(malos) if malos else bruto
        mensaje = (
            f'El calibre "{bruto}" no es cantidad de pallets ({lista}). '
            'Un pallet son 54 cajas.'
        )
        if len(malos) == 1 and cantidad == 27 and malos[0].upper().startswith('27*'):
            cal = malos[0].split('*', 1)[-1]
            mensaje += f' Si son 27 cajas, en el Excel escríbelo como 0,5*{cal}.'
        return '', [mensaje]
    esperado = sum(pallets for pallets, _cal in parseadas) * CAJAS_POR_PALLET
    if abs(esperado - cantidad) > 0.51:
        return '', [
            f'El calibre "{bruto}" equivale a {int(round(esperado))} cajas '
            f'y la cantidad dice {int(round(cantidad))}.'
        ]
    texto = ', '.join(
        f'{_fmt_num(pallets)}×{cal}' for pallets, cal in parseadas
    )
    return texto, []


def _clasificar_destino(destino):
    clave = _norm(destino)
    if not clave:
        return '', False, []
    if clave.startswith('merma'):
        return '', True, []
    nombre = _VENDEDOR.get(clave)
    if nombre:
        return nombre, False, []
    return '', False, [f'El destino "{destino.strip()}" no calza con ningún vendedor.']


def _indices_nave(row):
    cajas = _indice(row, 'Cajas', _IDX['cajas'])
    return {
        'descarga': _indice(row, 'Descarga', _IDX['descarga']),
        'camara': _indice(row, 'Camara', _IDX['camara']),
        'cosecha': _indice(row, 'Cosecha', _IDX['cosecha']),
        'di': _indice(row, 'DI', _IDX['di']),
        'nave': _indice(row, 'Nave', _IDX['nave']),
        'marca': _indice(row, 'Marca', _IDX['marca']),
        'guia': _indice(row, 'Guia', _IDX['guia']),
        'semana': _indice(row, 'Semana', _IDX['semana']),
        'cajas': cajas,
        'contenedor': cajas + 1,
    }


def _leer_bloque(rows, inicio):
    etiquetas = rows[inicio]
    idx = _indices_nave(etiquetas)
    i = inicio + 1
    if i >= len(rows):
        return None, i
    valores = rows[i]
    i += 1
    contenedores = []
    primero = _celda(valores, idx['contenedor'])
    if _es_contenedor(primero):
        contenedores.append(primero)
    while i < len(rows):
        row = rows[i]
        if _es_descarga(row) or _es_detalle(row):
            break
        extra = _celda(row, idx['contenedor'])
        if _es_contenedor(extra):
            contenedores.append(extra)
            i += 1
            continue
        if not any(_celda(row, n) for n in range(8)):
            i += 1
            continue
        break
    if i < len(rows) and _es_detalle(rows[i]):
        i += 1
    lineas = []
    while i < len(rows):
        row = rows[i]
        if _es_descarga(row) or _es_cierre(row):
            break
        destino = _celda(row, 2)
        cantidad = parse_numero_chileno(_celda(row, 6))
        if not destino or cantidad <= 0:
            i += 1
            continue
        calibre = _celda(row, 5)
        pallets_txt, alertas_cal = _clasificar_calibre(calibre, cantidad)
        vendedor, es_merma, alertas_dest = _clasificar_destino(destino)
        if es_merma:
            alertas_cal = []
            alertas_dest = []
        alertas = alertas_dest + alertas_cal
        lineas.append({
            'fecha': _celda(row, 1),
            'destino': destino,
            'vendedor': vendedor,
            'es_merma': es_merma,
            'guia': _celda(row, 3),
            'factura': _celda(row, 4),
            'calibre': calibre,
            'pallets_txt': pallets_txt,
            'cantidad': int(round(cantidad)),
            'alertas': alertas,
            'alertas_txt': ' '.join(alertas),
            'alerta_destino': bool(alertas_dest),
            'alerta_calibre': bool(alertas_cal),
        })
        i += 1
    while i < len(rows) and not _es_descarga(rows[i]):
        if _es_cierre(rows[i]):
            i += 1
            break
        i += 1
    di = _parse_di(_celda(valores, idx['di']))
    nave = _celda(valores, idx['nave'])
    cajas = int(round(parse_numero_chileno(_celda(valores, idx['cajas']))))
    if not di and not nave and not cajas and not lineas:
        return None, max(i, inicio + 1)
    despachadas = sum(linea['cantidad'] for linea in lineas)
    anio = _anio_de(_celda(valores, idx['cosecha'])) or _anio_de(_celda(valores, idx['descarga']))
    if not anio:
        for linea in lineas:
            anio = _anio_de(linea['fecha'])
            if anio:
                break
    return {
        'di': di,
        'nave': nave,
        'marca': _celda(valores, idx['marca']),
        'semana': _semana_de(_celda(valores, idx['semana'])),
        'anio': anio,
        'cajas': cajas,
        'contenedores': contenedores,
        'contenedores_txt': ' · '.join(contenedores),
        'guia': _celda(valores, idx['guia']),
        'descarga': _celda(valores, idx['descarga']),
        'lineas': lineas,
        'despachadas': despachadas,
        'saldo': cajas - despachadas,
        'tiene_alerta': any(linea['alertas'] for linea in lineas),
    }, i


def _completar_anios(bloques):
    visto = None
    for bloque in bloques:
        if bloque.get('anio'):
            visto = bloque['anio']
        elif visto:
            bloque['anio'] = visto
    primero = next((b['anio'] for b in bloques if b.get('anio')), None)
    for bloque in bloques:
        if not bloque.get('anio') and primero:
            bloque['anio'] = primero
    return bloques


def parsear_despachos(texto):
    rows = list(csv.reader(io.StringIO(texto or '')))
    bloques = []
    i = 0
    while i < len(rows):
        if not _es_descarga(rows[i]):
            i += 1
            continue
        bloque, i = _leer_bloque(rows, i)
        if bloque:
            bloques.append(bloque)
        elif i <= 0:
            i += 1
    return _completar_anios(bloques)


def resumir_despachos(bloques, anio):
    visibles = [b for b in bloques if b.get('anio') == anio]
    visibles.sort(key=lambda b: (b.get('semana') or 0, b.get('di') or ''), reverse=True)
    alertas = []
    for bloque in visibles:
        for linea in bloque['lineas']:
            for mensaje in linea['alertas']:
                alertas.append({
                    'di': bloque['di'],
                    'semana': bloque.get('semana') or '',
                    'nave': bloque.get('nave') or '',
                    'fecha': linea['fecha'],
                    'destino': linea['destino'],
                    'mensaje': mensaje,
                })
    return {
        'bloques': visibles,
        'alertas': alertas,
        'totales': {
            'naves': len(visibles),
            'cajas': sum(b['cajas'] for b in visibles),
            'despachadas': sum(b['despachadas'] for b in visibles),
            'saldo': sum(b['saldo'] for b in visibles),
            'alertas': len(alertas),
        },
    }


def get_csv_url():
    configurada = str(getattr(settings, 'INVERGESAL_DESPACHOS_PINA_CSV_URL', '') or '').strip()
    return configurada or CSV_URL_DESPACHOS


def _descargar():
    url = get_csv_url()
    timeout = get_fetch_timeout()
    headers = {
        'User-Agent': 'Mozilla/5.0 (compatible; ContaCarvajal/DespachosPina)',
        'Accept': 'text/csv,text/plain,*/*',
    }
    ultimo = None
    sesion = requests.Session()
    sesion.trust_env = False
    for intento in range(2):
        try:
            respuesta = sesion.get(url, timeout=timeout, headers=headers)
            respuesta.raise_for_status()
            respuesta.encoding = respuesta.apparent_encoding or 'utf-8'
            texto = respuesta.text
            if not texto or not texto.strip():
                raise ValueError('El CSV publicado está vacío.')
            return texto
        except Exception as exc:
            ultimo = exc
            logger.warning('No se pudo bajar despachos de piña (intento %s): %s', intento + 1, exc)
    raise ultimo


def _ahora_local():
    return datetime.now(pytz.timezone('America/Santiago')).strftime('%d/%m/%Y %H:%M:%S')


def cargar_despachos(force_refresh=False):
    if not force_refresh:
        bloques = cache.get(_CACHE_BLOQUES)
        if bloques is not None:
            return True, '', bloques
    try:
        bloques = parsear_despachos(_descargar())
    except Exception as exc:
        logger.exception('Error cargando despachos de piña')
        previos = cache.get(_CACHE_BLOQUES)
        if previos is not None:
            return True, f'No se pudo actualizar; se muestran datos en caché. ({exc})', previos
        return False, f'No se pudo leer el CSV de despachos: {exc}', []
    cache.set(_CACHE_BLOQUES, bloques, CACHE_TIMEOUT)
    cache.set(_CACHE_INFO, {
        'modifiedTimeLocal': _ahora_local(),
        'filas': len(bloques),
        'fuente': PESTANA_DESPACHOS,
    }, CACHE_TIMEOUT)
    return True, f'Se cargaron {len(bloques)} naves de despacho.', bloques


def get_despachos_cache_info():
    return cache.get(_CACHE_INFO) or {}
