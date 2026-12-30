"""Reglas del portal: cuándo un cliente puede generar sus liquidaciones sin ayuda del contador."""

import calendar
from datetime import date

from django.db import transaction
from django.db.models import Q

from core.models import Empresa

from .correos import avisar_contador, avisar_liquidaciones_listas
from .models import (
    Contrato, IndicadorEconomico, Liquidacion, NovedadMensual, SolicitudLiquidacion,
)
from .motor_remuneraciones import procesar_liquidacion

GENERADA = 'generada'
DERIVADA = 'derivada'
SIN_CAMBIOS = 'sin_cambios'


def mes_anterior(mes, ano):
    return (12, ano - 1) if mes == 1 else (mes - 1, ano)


def periodos_disponibles(hoy=None):
    """Mes en curso y los 11 anteriores, del más nuevo al más antiguo."""
    hoy = hoy or date.today()
    periodos = [(hoy.month, hoy.year)]
    while len(periodos) < 12:
        periodos.append(mes_anterior(*periodos[-1]))
    return periodos


def liquidaciones_del_mes(empresa, mes, ano):
    return Liquidacion.objects.filter(
        contrato__trabajador__empresa=empresa, mes=mes, ano=ano,
    ).select_related('contrato__trabajador').order_by('contrato__trabajador__apellido_paterno')


def solicitud_pendiente(empresa, mes, ano):
    return SolicitudLiquidacion.objects.filter(
        empresa=empresa, mes=mes, ano=ano, estado=SolicitudLiquidacion.PENDIENTE,
    ).first()


def _contratos_del_mes(empresa, mes, ano):
    """Contratos vigentes, más los que terminaron dentro del mes."""
    inicio = date(ano, mes, 1)
    fin = date(ano, mes, calendar.monthrange(ano, mes)[1])
    return list(
        Contrato.objects.filter(trabajador__empresa=empresa)
        .filter(Q(vigente=True) | Q(fecha_fin__range=(inicio, fin)))
        .select_related('trabajador', 'afp', 'sistema_salud')
    )


def _tiene_variacion(novedad):
    return bool(
        novedad.dias_licencia or novedad.dias_ausencia or novedad.horas_extras_50
        or novedad.horas_extras_100 or novedad.bono_esporadico or novedad.descuento_esporadico
        or novedad.datos_variables
    )


def motivos_de_derivacion(empresa, contratos, mes, ano):
    """Razones por las que el contador debe revisar el mes. Lista vacía: se puede generar solo."""
    motivos = []
    if not IndicadorEconomico.objects.filter(mes=mes, ano=ano).exists():
        motivos.append(f'Faltan los indicadores económicos de {mes:02d}/{ano}.')
    if not contratos:
        motivos.append('No hay trabajadores con contrato vigente.')

    inicio = date(ano, mes, 1)
    fin = date(ano, mes, calendar.monthrange(ano, mes)[1])
    mes_previo, ano_previo = mes_anterior(mes, ano)
    vistos = set()
    for contrato in contratos:
        trabajador = contrato.trabajador
        nombre = trabajador.nombre_completo
        if trabajador.pk in vistos:
            motivos.append(f'{nombre}: tiene más de un contrato en el mes.')
        vistos.add(trabajador.pk)
        if not trabajador.activo:
            motivos.append(f'{nombre}: figura inactivo y con contrato vigente.')
        if contrato.fecha_inicio > inicio:
            motivos.append(f'{nombre}: su contrato empieza después del día 1.')
        if contrato.fecha_fin and contrato.fecha_fin <= fin:
            motivos.append(f'{nombre}: su contrato termina en el mes o ya terminó.')
        if contrato.conceptos_variables.exists():
            motivos.append(f'{nombre}: tiene comisiones u otros conceptos variables.')
        if not Liquidacion.objects.filter(contrato=contrato).filter(
            Q(ano__lt=ano) | Q(ano=ano, mes__lt=mes)
        ).exists():
            motivos.append(f'{nombre}: es su primera liquidación en el sistema.')
        # Se calcula con la ficha de hoy, que puede ser distinta a la de un mes antiguo.
        if Liquidacion.objects.filter(contrato=contrato).filter(
            Q(ano__gt=ano) | Q(ano=ano, mes__gt=mes)
        ).exists():
            motivos.append(f'{nombre}: ya tiene liquidaciones de meses posteriores.')
        novedad = NovedadMensual.objects.filter(trabajador=trabajador, mes=mes, ano=ano).first()
        if novedad and _tiene_variacion(novedad):
            motivos.append(f'{nombre}: ya tiene novedades registradas en el mes.')
        if NovedadMensual.objects.filter(
            trabajador=trabajador, mes=mes_previo, ano=ano_previo, dias_licencia__gt=0,
        ).exists():
            motivos.append(f'{nombre}: tuvo licencia el mes anterior.')
    return motivos


def _derivar(empresa, usuario, mes, ano, motivos, comentario):
    solicitud = SolicitudLiquidacion.objects.create(
        empresa=empresa, creada_por=usuario, mes=mes, ano=ano, motivos=motivos, comentario=comentario,
    )
    transaction.on_commit(lambda: avisar_contador(solicitud))
    return DERIVADA


def resolver_mes(empresa, usuario, mes, ano, hubo_cambios, comentario=''):
    """
    Genera todas las liquidaciones del mes o deriva el mes completo al contador.
    Nunca reemplaza liquidaciones ya emitidas.
    """
    with transaction.atomic():
        # Evita que un doble clic procese el mismo mes dos veces.
        Empresa.objects.select_for_update().get(pk=empresa.pk)
        if liquidaciones_del_mes(empresa, mes, ano).exists() or solicitud_pendiente(empresa, mes, ano):
            return SIN_CAMBIOS
        if hubo_cambios:
            return _derivar(empresa, usuario, mes, ano, ['El cliente informó cambios en el mes.'], comentario)
        contratos = _contratos_del_mes(empresa, mes, ano)
        motivos = motivos_de_derivacion(empresa, contratos, mes, ano)
        if motivos:
            return _derivar(empresa, usuario, mes, ano, motivos, comentario)
        try:
            with transaction.atomic():
                for contrato in contratos:
                    NovedadMensual.objects.get_or_create(trabajador=contrato.trabajador, mes=mes, ano=ano)
                    procesar_liquidacion(contrato, mes, ano)
        except Exception as exc:  # un error en un trabajador deshace el mes completo
            return _derivar(empresa, usuario, mes, ano, [f'No se pudo calcular: {exc}'], comentario)
        transaction.on_commit(lambda: avisar_liquidaciones_listas(empresa, mes, ano))
    return GENERADA


def simular_mes(empresa, usuario, mes, ano, hubo_cambios, comentario=''):
    """Corre resolver_mes completo y lo deshace: no guarda ni envía nada. Devuelve el texto del resultado."""
    with transaction.atomic():
        resultado = resolver_mes(empresa, usuario, mes, ano, hubo_cambios, comentario)
        if resultado == GENERADA:
            lista = ', '.join(
                f'{liq.contrato.trabajador.nombre_completo} ${liq.sueldo_liquido:,}'.replace(',', '.')
                for liq in liquidaciones_del_mes(empresa, mes, ano)
            )
            texto = f'Se generarían estas liquidaciones: {lista}.'
        elif resultado == DERIVADA:
            texto = 'Te llegaría una solicitud. ' + ' '.join(solicitud_pendiente(empresa, mes, ano).motivos)
        else:
            texto = 'Ese mes ya está emitido o en revisión.'
        transaction.set_rollback(True)
    return f'Simulación, no se guardó nada. {texto}'
