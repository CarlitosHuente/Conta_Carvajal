"""Ventas de banano: la liquidación manda; la DI sale del despacho de esa semana."""
import csv
import io
import logging
import re
import unicodedata
from datetime import date, datetime
from collections import defaultdict

import pytz
import requests
from django.core.cache import cache

from invergesal.services.conexiones_saldos import url_csv
from invergesal.services.saldos_ecuador import (
    CACHE_TIMEOUT,
    _parse_di,
    get_fetch_timeout,
    parse_numero_chileno,
)

logger = logging.getLogger(__name__)

_CACHE_DATOS = 'invergesal_ventas_banano_datos'
_CACHE_INFO = 'invergesal_ventas_banano_info'
_FECHA = re.compile(r'^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$')


def _norm(texto):
    plano = unicodedata.normalize('NFD', str(texto or ''))
    plano = ''.join(c for c in plano if unicodedata.category(c) != 'Mn')
    return ' '.join(plano.lower().split())


def _clave_col(texto):
    return re.sub(r'[^A-Z0-9]', '', _norm(texto).upper())


def _entero(valor):
    numero = parse_numero_chileno(valor)
    if numero <= 0:
        return 0
    return int(round(numero))


def _parse_fecha(texto):
    crudo = str(texto or '').strip()
    match = _FECHA.match(crudo)
    if not match:
        return None
    dia, mes, anio = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if anio < 100:
        anio += 2000
    try:
        return date(anio, mes, dia)
    except ValueError:
        return None


def _semana_txt(valor):
    texto = str(valor or '').strip()
    if texto.endswith('.0') and texto[:-2].isdigit():
        return texto[:-2]
    return texto


def _anio_semana(codigo):
    texto = _semana_txt(codigo)
    if len(texto) >= 4 and texto.isdigit():
        return 2000 + int(texto[:2])
    return None


def _alerta_anio(fecha, semana, etiqueta):
    anio = _anio_semana(semana)
    if fecha and anio and fecha.year != anio:
        return (
            f'{etiqueta}: la fecha {fecha.strftime("%d/%m/%Y")} '
            f'no calza con la semana {semana}.'
        )
    return ''


def _indice(encabezado, *nombres):
    buscados = {_clave_col(nombre) for nombre in nombres}
    for i, celda in enumerate(encabezado):
        if _clave_col(celda) in buscados:
            return i
    return None


def _tabla(texto, columna_obligatoria):
    filas = list(csv.reader(io.StringIO(texto or '')))
    for i, fila in enumerate(filas):
        if _indice(fila, columna_obligatoria) is not None:
            return fila, filas[i + 1:]
    return [], []


def _celda(fila, idx):
    if idx is None or idx < 0 or idx >= len(fila):
        return ''
    return str(fila[idx] or '').strip()


def _clasificar_vendedor(nombre):
    """«Merma Frio» es merma del vendedor Frio, no un vendedor distinto."""
    clave = _norm(nombre)
    if not clave.startswith('merma'):
        return nombre, clave, False
    resto = clave[len('merma'):].strip()
    if not resto:
        return 'Merma', 'merma', True
    visible = ' '.join(parte.capitalize() for parte in resto.split())
    return visible, resto, True


def parsear_despachos(texto):
    encabezado, filas = _tabla(texto, 'ID_Despachos')
    idx = {
        'id': _indice(encabezado, 'ID_Despachos'),
        'vendedor': _indice(encabezado, 'Vendedor'),
        'fecha': _indice(encabezado, 'Fecha'),
        'semana': _indice(encabezado, 'Semana'),
        'guia': _indice(encabezado, 'Guia'),
        'obs': _indice(encabezado, 'Obs.-', 'Obs'),
    }
    salida = []
    for orden, fila in enumerate(filas):
        identificador = _celda(fila, idx['id']).lower()
        crudo = _celda(fila, idx['vendedor'])
        if not identificador or not crudo:
            continue
        vendedor, clave, es_merma = _clasificar_vendedor(crudo)
        fecha_txt = _celda(fila, idx['fecha'])
        salida.append({
            'id': identificador,
            'vendedor': vendedor,
            'vendedor_original': crudo,
            'clave': clave,
            'es_merma': es_merma,
            'fecha': _parse_fecha(fecha_txt),
            'fecha_txt': fecha_txt,
            'semana': _semana_txt(_celda(fila, idx['semana'])),
            'guia': _celda(fila, idx['guia']),
            'obs': _celda(fila, idx['obs']),
            'orden': orden,
        })
    return salida


def parsear_detalles(texto):
    encabezado, filas = _tabla(texto, 'ID_Desp')
    idx = {
        'id': _indice(encabezado, 'ID_Desp'),
        'camara': _indice(encabezado, 'Camara'),
        'nave': _indice(encabezado, 'Nave'),
        'producto': _indice(encabezado, 'Productos', 'Producto'),
        'di': _indice(encabezado, 'DI'),
        'cantidad': _indice(encabezado, 'Cantidad'),
    }
    salida = []
    for orden, fila in enumerate(filas):
        identificador = _celda(fila, idx['id']).lower()
        cantidad = _entero(_celda(fila, idx['cantidad']))
        if not identificador or cantidad <= 0:
            continue
        salida.append({
            'id': identificador,
            'camara': _celda(fila, idx['camara']),
            'nave': _celda(fila, idx['nave']),
            'producto': _celda(fila, idx['producto']),
            'di': _parse_di(_celda(fila, idx['di'])),
            'cantidad': cantidad,
            'orden': orden,
        })
    return salida


def parsear_desglose(texto):
    encabezado, filas = _tabla(texto, 'CantidadCajas')
    idx = {
        'vendedor': _indice(encabezado, 'Vendedor'),
        'semana': _indice(encabezado, 'Semana'),
        'fecha': _indice(encabezado, 'Fecha'),
        'cajas': _indice(encabezado, 'CantidadCajas'),
        'comision': _indice(encabezado, 'Comision'),
        'total': _indice(encabezado, 'Total'),
        'promedio': _indice(encabezado, 'Promedio'),
    }
    salida = []
    for orden, fila in enumerate(filas):
        vendedor = _celda(fila, idx['vendedor'])
        cajas = int(round(parse_numero_chileno(_celda(fila, idx['cajas']))))
        if not vendedor or cajas == 0:
            continue
        fecha_txt = _celda(fila, idx['fecha'])
        total = parse_numero_chileno(_celda(fila, idx['total']))
        promedio = parse_numero_chileno(_celda(fila, idx['promedio']))
        if promedio == 0 and cajas:
            promedio = total / cajas
        salida.append({
            'vendedor': vendedor,
            'clave': _norm(vendedor),
            'semana': _semana_txt(_celda(fila, idx['semana'])),
            'fecha': _parse_fecha(fecha_txt),
            'fecha_txt': fecha_txt,
            'cajas': cajas,
            'comision': parse_numero_chileno(_celda(fila, idx['comision'])),
            'total': total,
            'promedio': promedio,
            'orden': orden,
        })
    return salida


def _entregas(despachos, detalles):
    por_id = {item['id']: item for item in despachos}
    entregas = []
    alertas = []
    for detalle in detalles:
        despacho = por_id.get(detalle['id'])
        if not despacho:
            alertas.append(
                f'El detalle {detalle["id"]} no tiene despacho, así que no se puede saber el vendedor.'
            )
            continue
        fecha = despacho['fecha']
        entrega = {
            'vendedor': despacho['vendedor'],
            'clave': despacho['clave'],
            'fecha': fecha,
            'fecha_txt': despacho['fecha_txt'],
            'semana': despacho['semana'],
            'guia': despacho['guia'],
            'camara': detalle['camara'],
            'nave': detalle['nave'],
            'producto': detalle['producto'],
            'di': detalle['di'],
            'cantidad': detalle['cantidad'],
            'saldo': detalle['cantidad'],
            'liquidado': 0,
            'es_merma': bool(despacho.get('es_merma')),
            'obs': despacho.get('obs') or '',
            'despacho_id': despacho['id'],
            'detalle_orden': detalle['orden'],
            'orden': (despacho['orden'], detalle['orden']),
            'aviso_anio': _alerta_anio(
                fecha, despacho['semana'], f'{despacho["vendedor"]} guía {despacho["guia"]}'
            ) or '',
        }
        entregas.append(entrega)
    entregas.sort(key=lambda item: (item['fecha'] or date.max, item['orden']))
    return entregas, alertas


def _orden_semana(codigo):
    texto = _semana_txt(codigo)
    if texto.isdigit():
        return (0, int(texto))
    return (1, texto)


def _orden_guia(guia):
    texto = str(guia or '').strip()
    if texto.isdigit():
        return (0, int(texto))
    return (1, texto)


def _repartir(total, pesos):
    cantidad = len(pesos)
    if cantidad == 0 or total <= 0:
        return [0] * cantidad
    suma = sum(pesos)
    if suma <= 0:
        return [0] * cantidad
    base = [total * peso // suma for peso in pesos]
    resto = total - sum(base)
    orden = sorted(
        range(cantidad),
        key=lambda i: (total * pesos[i] % suma, pesos[i], -i),
        reverse=True,
    )
    for indice in orden[:resto]:
        base[indice] += 1
    return base


def _trozo(venta, entrega, cajas):
    return {
        'vendedor': venta['vendedor'],
        'clave': venta['clave'],
        'fecha': venta['fecha_txt'],
        'semana': venta['semana'],
        'semana_despacho': entrega['semana'],
        'di': entrega['di'],
        'guia': entrega.get('guia') or '',
        'camara': entrega.get('camara') or '',
        'fecha_despacho': entrega.get('fecha_txt') or '',
        'cajas': cajas,
        'total': 0,
        'comision': 0,
        'promedio': 0,
        'paso': 0,
        'queda_cajas': None,
        'queda_total': None,
        'orden': venta['orden'],
        'origen_cajas': venta.get('origen_cajas', venta.get('cajas') or 0),
        'origen_total': venta.get('origen_total', venta.get('total') or 0),
        'orden_fecha': venta['fecha'] or date.max,
        'aviso_anio': venta.get('aviso_anio') or '',
        'tardia': entrega['semana'] != venta['semana'],
        'manual': bool(venta.get('manual')),
    }


def _bloqueadas_de(venta):
    salida = set()
    una = venta.get('di_bloqueada') or ''
    if una:
        salida.add(str(una))
    for di in venta.get('di_bloqueadas') or []:
        if di:
            salida.add(str(di))
    return salida


def _sin_di(lineas, bloqueadas):
    if not bloqueadas:
        return lineas
    return [linea for linea in lineas if str(linea.get('di') or '') not in bloqueadas]


def _recortar_venta(venta, cajas):
    """Saca cajas de la liquidación y la parte proporcional del dinero."""
    if venta.get('cajas', 0) <= 0 or cajas <= 0:
        return None
    cajas = min(int(cajas), int(venta['cajas']))
    ratio = cajas / venta['cajas']
    total = int(round(venta['total'] * ratio))
    comision = int(round(venta['comision'] * ratio))
    venta['cajas'] -= cajas
    venta['total'] = int(round(venta['total'])) - total
    venta['comision'] = int(round(venta['comision'])) - comision
    recorte = dict(venta)
    recorte['cajas'] = cajas
    recorte['total'] = total
    recorte['comision'] = comision
    recorte.pop('di_bloqueada', None)
    recorte.pop('di_bloqueadas', None)
    return recorte


def _fijar_en_di(recorte, lineas, di, semana_despacho, trozos, alertas):
    """Deja las cajas fijas en la DI de destino y descuenta ese saldo."""
    propias = [
        linea for linea in lineas
        if str(linea.get('di') or '') == str(di) and linea.get('saldo', 0) > 0
    ]
    if semana_despacho:
        propias.sort(key=lambda linea: (
            0 if linea.get('semana') == semana_despacho else 1,
            linea.get('fecha') or date.max,
            linea.get('orden'),
        ))
    inicio = len(trozos)
    restante = _aplicar(recorte, propias, recorte['cajas'], trozos)
    if restante > 0:
        trozos.append(_trozo(recorte, {
            'semana': semana_despacho or recorte.get('semana') or '',
            'di': str(di),
        }, restante))
        alertas.append(
            f'{recorte["vendedor"]}: el ajuste deja {restante} cajas en la DI {di} '
            'sin despacho con saldo.'
        )
    for trozo in trozos[inicio:]:
        trozo['manual'] = True
    _cuadrar_dinero(recorte, trozos[inicio:])
    _marcar_historial(recorte, trozos[inicio:])


def _aplicar_ajustes(ventas, por_vendedor, ajustes, trozos, alertas):
    """Saca del reparto las cajas ajustadas. Mover las fija; soltar no vuelve a esa DI."""
    por_orden = {(venta['clave'], venta['orden']): venta for venta in ventas}
    sueltas = []
    for ajuste in ajustes or []:
        if ajuste.get('accion') == 'omitir':
            continue
        venta = por_orden.get((ajuste.get('clave'), ajuste.get('orden')))
        pedidas = int(ajuste.get('cajas') or 0)
        if venta is None or venta.get('cajas', 0) <= 0:
            alertas.append(
                f'No se encontró la liquidación de {ajuste.get("vendedor")} '
                f'para el ajuste de {pedidas} cajas.'
            )
            continue
        recorte = _recortar_venta(venta, pedidas)
        if recorte is None:
            continue
        if recorte['cajas'] < pedidas:
            alertas.append(
                f'{venta["vendedor"]}: el ajuste pide {pedidas} cajas y la liquidación '
                f'solo tenía {recorte["cajas"]} sin ajustar.'
            )
        if ajuste.get('accion') == 'limbo':
            continue
        if ajuste.get('accion') == 'asignar':
            recorte['manual'] = True
            _fijar_en_di(
                recorte,
                por_vendedor.get(venta['clave'], []),
                ajuste.get('di_destino'),
                ajuste.get('semana_despacho') or '',
                trozos,
                alertas,
            )
            continue
        if ajuste.get('accion') == 'soltar':
            recorte['di_bloqueada'] = str(ajuste.get('di_origen') or '')
            sueltas.append(recorte)
            continue
        origen = str(ajuste.get('di_origen') or '')
        if origen:
            bloqueadas = venta.setdefault('di_bloqueadas', [])
            if origen not in bloqueadas:
                bloqueadas.append(origen)
        recorte['manual'] = True
        _fijar_en_di(
            recorte,
            por_vendedor.get(venta['clave'], []),
            ajuste.get('di_destino'),
            ajuste.get('semana_despacho') or '',
            trozos,
            alertas,
        )
    return sueltas


def _aplicar(venta, lineas, restante, trozos):
    """Llena el despacho más antiguo y, si sobra, sigue con el siguiente."""
    if restante <= 0:
        return restante
    for linea in lineas:
        if restante <= 0:
            break
        if linea['saldo'] <= 0:
            continue
        cajas = min(restante, linea['saldo'])
        linea['saldo'] -= cajas
        trozos.append(_trozo(venta, linea, cajas))
        restante -= cajas
    return restante


def _repartir_firmado(total, pesos):
    if total < 0:
        return [-parte for parte in _repartir(-total, pesos)]
    return _repartir(total, pesos)


def _cuadrar_dinero(venta, slices):
    if not slices or not venta['cajas']:
        return
    cajas = [abs(item['cajas']) for item in slices]
    colocadas = sum(item['cajas'] for item in slices)
    ratio = colocadas / venta['cajas']
    totales = _repartir_firmado(int(round(venta['total'] * ratio)), cajas)
    comisiones = _repartir_firmado(int(round(venta['comision'] * ratio)), cajas)
    promedio = int(round(venta['promedio'])) if venta['promedio'] else 0
    for item, total, comision in zip(slices, totales, comisiones):
        item['total'] = total
        item['comision'] = comision
        item['promedio'] = promedio


def _liquidado_de(linea):
    return linea['cantidad'] - linea['saldo']


def _devolver(venta, lineas, restante, trozos):
    """Una liquidación negativa devuelve cajas al despacho liquidado más reciente."""
    if restante <= 0:
        return restante
    for linea in reversed(lineas):
        if restante <= 0:
            break
        ya = _liquidado_de(linea)
        if ya <= 0:
            continue
        cajas = min(restante, ya)
        linea['saldo'] += cajas
        trozos.append(_trozo(venta, linea, -cajas))
        restante -= cajas
    return restante


def _marcar_historial(venta, slices):
    """Cuánto del movimiento queda después de cada despacho que fue llenando."""
    if not slices:
        return
    pedido = int(venta.get('cajas') or 0)
    pedido_total = int(round(venta.get('total') or 0))
    corrido = 0
    corrido_total = 0
    for paso, item in enumerate(slices, start=1):
        corrido += item['cajas']
        corrido_total += item['total']
        item['paso'] = paso
        item['queda_cajas'] = pedido - corrido
        item['queda_total'] = pedido_total - corrido_total
        if paso < len(slices):
            siguiente = slices[paso]
            item['sigue_di'] = siguiente.get('di') or ''
            item['sigue_guia'] = siguiente.get('guia') or ''
        else:
            item['sigue_di'] = ''
            item['sigue_guia'] = ''


def asignar_ventas(despachos, detalles, ventas, ajustes=None):
    """Cruza cada liquidación con el despacho de la misma semana y le pone la DI de ese despacho.

    Los ajustes manuales se colocan primero. Después se llena el despacho más
    antiguo de la semana y el saldo pasa al siguiente. Si liquidó de más, el
    exceso va a la semana anterior que no rindió.
    """
    entregas, alertas = _entregas(despachos, detalles)
    omitidos = set()
    for ajuste in ajustes or []:
        if ajuste.get('accion') != 'omitir':
            continue
        try:
            detalle_orden = int(ajuste.get('detalle_orden'))
        except (TypeError, ValueError):
            continue
        omitidos.add((str(ajuste.get('despacho_id') or '').lower(), detalle_orden))
    for entrega in entregas:
        par = (str(entrega.get('despacho_id') or '').lower(), entrega.get('detalle_orden'))
        if par in omitidos:
            entrega['omitida'] = True
    por_vendedor = defaultdict(list)
    for entrega in entregas:
        if entrega.get('es_merma') or entrega.get('omitida'):
            continue
        por_vendedor[entrega['clave']].append(entrega)
    ventas_copia = []
    for venta in ventas:
        copia = dict(venta)
        copia['aviso_anio'] = _alerta_anio(
            copia['fecha'], copia['semana'], copia['vendedor']
        ) or ''
        copia['total'] = int(round(copia.get('total') or 0))
        copia['comision'] = int(round(copia.get('comision') or 0))
        copia['origen_cajas'] = copia['cajas']
        copia['origen_total'] = copia['total']
        ventas_copia.append(copia)
    trozos = []
    sueltas = _aplicar_ajustes(ventas_copia, por_vendedor, ajustes, trozos, alertas)
    ventas_por = defaultdict(list)
    for venta in ventas_copia + sueltas:
        if venta.get('cajas', 0) <= 0:
            continue
        ventas_por[venta['clave']].append(venta)

    for clave in set(por_vendedor) | set(ventas_por):
        por_semana = defaultdict(list)
        for linea in por_vendedor.get(clave, []):
            por_semana[linea['semana']].append(linea)
        liq_semana = defaultdict(list)
        for venta in ventas_por.get(clave, []):
            liq_semana[venta['semana']].append(venta)
        pendientes = []
        historial = []
        for semana in sorted(set(por_semana) | set(liq_semana), key=_orden_semana):
            del_semana = sorted(
                por_semana.get(semana, []),
                key=lambda linea: (linea.get('fecha') or date.max, linea.get('orden')),
            )
            ventas_sem = sorted(
                liq_semana.get(semana, []),
                key=lambda item: (item['fecha'] or date.max, item['orden']),
            )
            positivas = []
            negativas = []
            for venta in ventas_sem:
                if not venta['semana']:
                    alertas.append(
                        f'{venta["vendedor"]} tiene una liquidación de {venta["cajas"]} cajas sin semana.'
                    )
                    continue
                if venta['cajas'] < 0:
                    negativas.append(venta)
                else:
                    positivas.append(venta)
            exceso = 0
            cajas_semana = 0
            nombre = ''
            for venta in positivas:
                nombre = venta['vendedor']
                cajas_semana += venta['cajas']
                inicio = len(trozos)
                restante = venta['cajas']
                bloqueo = _bloqueadas_de(venta)
                restante = _aplicar(venta, _sin_di(del_semana, bloqueo), restante, trozos)
                if restante > 0:
                    semanas_prev = []
                    for previa in pendientes:
                        if previa['saldo'] > 0 and previa['semana'] not in semanas_prev:
                            semanas_prev.append(previa['semana'])
                    for previa in reversed(semanas_prev):
                        grupo = _sin_di([
                            linea for linea in pendientes
                            if linea['semana'] == previa and linea['saldo'] > 0
                        ], bloqueo)
                        restante = _aplicar(venta, grupo, restante, trozos)
                        if restante <= 0:
                            break
                _cuadrar_dinero(venta, trozos[inicio:])
                _marcar_historial(venta, trozos[inicio:])
                exceso += restante
            if exceso:
                alertas.append(
                    f'{nombre} liquidó {cajas_semana} cajas en la semana {semana} '
                    f'y {exceso} no tienen despacho de esa semana '
                    'ni saldo sin rendir de semanas anteriores.'
                )
            sobra = 0
            cajas_nota = 0
            for venta in negativas:
                nombre = venta['vendedor']
                cajas_nota += -venta['cajas']
                inicio = len(trozos)
                restante = -venta['cajas']
                restante = _devolver(venta, del_semana, restante, trozos)
                if restante > 0:
                    semanas_prev = []
                    for previa in reversed(historial):
                        if _liquidado_de(previa) > 0 and previa['semana'] not in semanas_prev:
                            semanas_prev.append(previa['semana'])
                    for previa in semanas_prev:
                        grupo = [
                            linea for linea in historial
                            if linea['semana'] == previa and _liquidado_de(linea) > 0
                        ]
                        restante = _devolver(venta, grupo, restante, trozos)
                        if restante <= 0:
                            break
                _cuadrar_dinero(venta, trozos[inicio:])
                _marcar_historial(venta, trozos[inicio:])
                sobra += restante
            if sobra:
                alertas.append(
                    f'{nombre} tiene una nota de {cajas_nota} cajas en la semana {semana} '
                    f'y {sobra} no se pueden descontar porque no hay liquidación previa.'
                )
            historial.extend(del_semana)
            for linea in del_semana:
                if linea['saldo'] > 0:
                    pendientes.append(linea)
    for entrega in entregas:
        entrega['liquidado'] = entrega['cantidad'] - entrega['saldo']
    return {
        'trozos': trozos,
        'entregas': entregas,
        'alertas': alertas,
    }


def _vacio():
    return {
        'vendedores': [],
        'alertas': [],
        'totales': {'cajas': 0, 'promedio': 0, 'total': 0, 'comision': 0, 'saldo': 0, 'merma': 0},
        'error': '',
        'aviso': '',
        'ajustes': [],
        'omitidos': [],
        'limbo': [],
    }


def resumir_ventas(datos, dis, ajustes=None):
    """Deja la liquidación ubicada en las DI de la semana, y lo que ese despacho no rindió."""
    if not datos:
        return _vacio()
    if ajustes is None:
        from invergesal.services.ajustes_ventas import listar_ajustes
        ajustes = listar_ajustes()
    else:
        from invergesal.services.ajustes_ventas import texto_ajuste
        ajustes = [
            {**ajuste, 'texto': ajuste.get('texto') or texto_ajuste(ajuste)}
            for ajuste in ajustes
        ]
    asignado = asignar_ventas(
        datos.get('despachos') or [],
        datos.get('detalles') or [],
        datos.get('ventas') or [],
        ajustes,
    )
    buscadas = {str(di) for di in dis if di}
    por_vendedor = {}

    def _grupo(clave, nombre):
        grupo = por_vendedor.get(clave)
        if grupo is None:
            grupo = {
                'nombre': nombre,
                'clave': clave,
                'cajas': 0,
                'total': 0,
                'comision': 0,
                'saldo': 0,
                'merma': 0,
                'despachos': [],
                'liquidaciones': [],
                'mermas': [],
                'destinos': [],
                'despachado_cajas': 0,
                'despachado_liquidado': 0,
                'despachado_saldo': 0,
            }
            por_vendedor[clave] = grupo
        return grupo

    fusion = {}
    for trozo in asignado['trozos']:
        if str(trozo['di']) not in buscadas:
            continue
        grupo = _grupo(trozo['clave'], trozo['vendedor'])
        grupo['cajas'] += trozo['cajas']
        grupo['total'] += trozo['total']
        grupo['comision'] += trozo['comision']
        clave_f = (
            trozo['clave'], trozo['orden'], str(trozo['di']), trozo['semana_despacho'],
            trozo.get('guia'), trozo.get('fecha_despacho'), trozo.get('paso'),
        )
        fila = fusion.get(clave_f)
        if fila is None:
            fila = {
                'fecha': trozo['fecha'],
                'semana': trozo['semana'],
                'semana_despacho': trozo['semana_despacho'],
                'di': trozo['di'],
                'cajas': 0,
                'total': 0,
                'comision': 0,
                'orden_fecha': trozo['orden_fecha'],
                'aviso_anio': trozo['aviso_anio'],
                'tardia': trozo['tardia'],
                'promedio': trozo['promedio'],
                'orden': trozo['orden'],
                'clave': trozo['clave'],
                'origen_cajas': trozo.get('origen_cajas', trozo['cajas']),
                'origen_total': trozo.get('origen_total', trozo['total']),
                'guia': trozo.get('guia') or '',
                'fecha_despacho': trozo.get('fecha_despacho') or '',
                'paso': trozo.get('paso') or 0,
                'queda_cajas': trozo.get('queda_cajas'),
                'queda_total': trozo.get('queda_total'),
                'sigue_di': trozo.get('sigue_di') or '',
                'sigue_guia': trozo.get('sigue_guia') or '',
                'manual': bool(trozo.get('manual')),
            }
            fusion[clave_f] = fila
            grupo['liquidaciones'].append(fila)
        fila['cajas'] += trozo['cajas']
        fila['total'] += trozo['total']
        fila['comision'] += trozo['comision']
        if trozo.get('manual'):
            fila['manual'] = True

    for entrega in asignado['entregas']:
        if str(entrega['di']) not in buscadas:
            continue
        if entrega.get('omitida'):
            continue
        grupo = _grupo(entrega['clave'], entrega['vendedor'])
        if entrega.get('es_merma'):
            grupo['merma'] += entrega['cantidad']
            grupo['mermas'].append(entrega)
            continue
        grupo['saldo'] += entrega['saldo']
        grupo['despachos'].append(entrega)

    destinos = defaultdict(dict)
    for entrega in asignado['entregas']:
        if entrega.get('es_merma') or entrega.get('omitida') or not entrega.get('di'):
            continue
        di = str(entrega['di'])
        actual = destinos[entrega['clave']].get(di)
        nave = (entrega.get('nave') or '').strip()
        if actual is None:
            destinos[entrega['clave']][di] = {'di': di, 'nave': nave}
        elif nave and nave not in actual['nave']:
            actual['nave'] = f'{actual["nave"]} · {nave}'.strip(' · ')

    alertas = list(asignado['alertas'])
    vistos = set()
    tardias = defaultdict(int)
    sin_rendir = defaultdict(int)
    vendedores = []
    for grupo in por_vendedor.values():
        grupo['promedio'] = int(round(grupo['total'] / grupo['cajas'])) if grupo['cajas'] else 0
        grupo['destinos'] = sorted(
            destinos.get(grupo['clave'], {}).values(),
            key=lambda item: int(item['di']) if str(item['di']).isdigit() else 0,
        )
        grupo['despachado_cajas'] = sum(item['cantidad'] for item in grupo['despachos'])
        grupo['despachado_liquidado'] = sum(item['liquidado'] for item in grupo['despachos'])
        grupo['despachado_saldo'] = sum(item['saldo'] for item in grupo['despachos'])
        grupo['despachos'].sort(key=lambda item: (
            item['fecha'] or date.max,
            _orden_guia(item.get('guia')),
            item['orden'],
        ))
        grupo['mermas'].sort(key=lambda item: (
            item['fecha'] or date.max,
            _orden_guia(item.get('guia')),
            item['orden'],
        ))
        grupo['liquidaciones'].sort(key=lambda item: (
            item['orden_fecha'], item.get('orden') or 0, item.get('paso') or 0,
        ))
        for despacho in grupo['despachos'] + grupo['mermas']:
            aviso = despacho.get('aviso_anio') or ''
            if aviso and aviso not in vistos:
                vistos.add(aviso)
                alertas.append(aviso)
        for despacho in grupo['despachos']:
            if despacho['saldo'] > 0:
                sin_rendir[(despacho['vendedor'], str(despacho['di']), despacho['semana'])] += despacho['saldo']
        for linea in grupo['liquidaciones']:
            aviso = linea.get('aviso_anio') or ''
            if aviso and aviso not in vistos:
                vistos.add(aviso)
                alertas.append(aviso)
            if linea['tardia']:
                tardias[(
                    grupo['nombre'], linea['semana'], linea['semana_despacho'], str(linea['di']),
                )] += linea['cajas']
        vendedores.append(grupo)
    for (nombre, semana, semana_despacho, di), cajas in sorted(tardias.items()):
        alertas.append(
            f'{nombre} liquidó {cajas} cajas en la semana {semana} que corresponden '
            f'al despacho de la semana {semana_despacho} (DI {di}), porque esa semana no rindió todo.'
        )
    for (nombre, di, semana), cajas in sorted(sin_rendir.items()):
        alertas.append(
            f'{nombre} no rindió {cajas} cajas de la DI {di} despachadas en la semana {semana}.'
        )
    vendedores.sort(key=lambda grupo: _norm(grupo['nombre']))
    cajas = sum(grupo['cajas'] for grupo in vendedores)
    total = sum(grupo['total'] for grupo in vendedores)
    return {
        'vendedores': vendedores,
        'alertas': alertas,
        'totales': {
            'cajas': cajas,
            'promedio': int(round(total / cajas)) if cajas else 0,
            'total': total,
            'comision': sum(grupo['comision'] for grupo in vendedores),
            'saldo': sum(grupo['saldo'] for grupo in vendedores),
            'merma': sum(grupo['merma'] for grupo in vendedores),
        },
        'error': '',
        'aviso': '',
        'ajustes': [
            ajuste for ajuste in (ajustes or [])
            if ajuste.get('accion') not in ('omitir', 'limbo') and (
                str(ajuste.get('di_origen') or '') in buscadas
                or str(ajuste.get('di_destino') or '') in buscadas
            )
        ],
        'limbo': [
            ajuste for ajuste in (ajustes or [])
            if ajuste.get('accion') == 'limbo' and str(ajuste.get('di_origen') or '') in buscadas
        ],
        'omitidos': [
            ajuste for ajuste in (ajustes or [])
            if ajuste.get('accion') == 'omitir' and str(ajuste.get('di_origen') or '') in buscadas
        ],
    }


def etiqueta_semana(codigo):
    texto = _semana_txt(codigo)
    if texto.isdigit() and len(texto) >= 4:
        return f'Semana {int(texto[-2:])} — {texto}'
    return texto or 'Sin semana'


def listar_semanas_vendedores(datos):
    if not datos:
        return []
    codigos = set()
    for venta in datos.get('ventas') or []:
        if venta.get('semana'):
            codigos.add(venta['semana'])
    for despacho in datos.get('despachos') or []:
        if despacho.get('es_merma') and despacho.get('semana'):
            codigos.add(despacho['semana'])
    return [
        {'codigo': codigo, 'etiqueta': etiqueta_semana(codigo)}
        for codigo in sorted(codigos, key=_orden_semana, reverse=True)
    ]


def resumir_semana_vendedores(datos, semana):
    """Liquidación de una semana de vendedores, sin cruzarla con el embarque."""
    semana = _semana_txt(semana)
    if not datos or not semana:
        return None
    por_vendedor = {}

    def _grupo(clave, nombre):
        grupo = por_vendedor.get(clave)
        if grupo is None:
            grupo = {
                'nombre': nombre,
                'cajas': 0,
                'total': 0,
                'comision': 0,
                'merma': 0,
                'lineas': [],
                'mermas': [],
            }
            por_vendedor[clave] = grupo
        return grupo

    for venta in datos.get('ventas') or []:
        if venta.get('semana') != semana:
            continue
        grupo = _grupo(venta['clave'], venta['vendedor'])
        grupo['cajas'] += venta['cajas']
        grupo['total'] += int(round(venta['total']))
        grupo['comision'] += int(round(venta['comision']))
        grupo['lineas'].append({
            'fecha': venta['fecha_txt'],
            'cajas': venta['cajas'],
            'total': int(round(venta['total'])),
            'comision': int(round(venta['comision'])),
            'promedio': int(round(venta['promedio'])) if venta['promedio'] else 0,
            'orden_fecha': venta['fecha'] or date.max,
        })
    entregas, _alertas = _entregas(datos.get('despachos') or [], datos.get('detalles') or [])
    for entrega in entregas:
        if not entrega.get('es_merma') or entrega.get('semana') != semana:
            continue
        grupo = _grupo(entrega['clave'], entrega['vendedor'])
        grupo['merma'] += entrega['cantidad']
        grupo['mermas'].append(entrega)

    vendedores = []
    for grupo in por_vendedor.values():
        grupo['promedio'] = int(round(grupo['total'] / grupo['cajas'])) if grupo['cajas'] else 0
        if grupo['cajas'] < 0:
            grupo['promedio'] = -abs(grupo['promedio'])
        grupo['lineas'].sort(key=lambda item: (item['orden_fecha'], item['cajas']))
        grupo['mermas'].sort(key=lambda item: (item['fecha'] or date.max, item['orden']))
        vendedores.append(grupo)
    vendedores.sort(key=lambda grupo: _norm(grupo['nombre']))
    cajas = sum(grupo['cajas'] for grupo in vendedores)
    total = sum(grupo['total'] for grupo in vendedores)
    return {
        'codigo': semana,
        'etiqueta': etiqueta_semana(semana),
        'vendedores': vendedores,
        'totales': {
            'cajas': cajas,
            'promedio': int(round(total / cajas)) if cajas else 0,
            'total': total,
            'comision': sum(grupo['comision'] for grupo in vendedores),
            'merma': sum(grupo['merma'] for grupo in vendedores),
        },
    }


def _descargar(url):
    timeout = get_fetch_timeout()
    headers = {
        'User-Agent': 'Mozilla/5.0 (compatible; ContaCarvajal/VentasBanano)',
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
            logger.warning('No se pudo bajar ventas de banano (intento %s): %s', intento + 1, exc)
    raise ultimo


def _ahora_local():
    return datetime.now(pytz.timezone('America/Santiago')).strftime('%d/%m/%Y %H:%M:%S')


def cargar_ventas_banano(force_refresh=False):
    if not force_refresh:
        datos = cache.get(_CACHE_DATOS)
        if datos is not None:
            return True, '', datos
    try:
        datos = {
            'despachos': parsear_despachos(_descargar(url_csv('despachos_app'))),
            'detalles': parsear_detalles(_descargar(url_csv('det_despachos_app'))),
            'ventas': parsear_desglose(_descargar(url_csv('desglose_ventas'))),
        }
    except Exception as exc:
        logger.exception('Error cargando ventas de banano')
        previos = cache.get(_CACHE_DATOS)
        if previos is not None:
            return True, f'No se pudo actualizar las ventas; se muestran datos en caché. ({exc})', previos
        return False, f'No se pudo leer las planillas de ventas: {exc}', None
    cache.set(_CACHE_DATOS, datos, CACHE_TIMEOUT)
    cache.set(_CACHE_INFO, {'modifiedTimeLocal': _ahora_local()}, CACHE_TIMEOUT)
    return True, f'Se cargaron {len(datos["ventas"])} ventas.', datos


def clear_ventas_cache():
    cache.delete(_CACHE_DATOS)
    cache.delete(_CACHE_INFO)
