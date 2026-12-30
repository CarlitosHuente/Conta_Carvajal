"""Archivo de F29: carga masiva, pago, descarga y resumen anual."""

import mimetypes
import os
from datetime import date, datetime
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.models import Empresa
from core.permissions import ensure_empresa_operativa
from core.vista import vista_es_admin_ui

from .f29_archivo import (
    MAX_COMPROBANTE, MESES, TIPOS_COMPROBANTE, cargar_pdf, normalizar_rut, reemplazar_archivo,
    resumen_anual, tablero,
)
from .models import DeclaracionF29


def _ano(request):
    try:
        ano = int(request.GET.get('ano', ''))
    except ValueError:
        return date.today().year
    return ano if 2000 <= ano <= 2100 else date.today().year


def _f29_de_la_empresa(request, pk):
    empresa_id, redirect_response = ensure_empresa_operativa(request)
    if redirect_response:
        raise Http404('Selecciona una empresa.')
    return get_object_or_404(DeclaracionF29.objects.select_related('empresa'), pk=pk, empresa_id=empresa_id)


@login_required
def f29_carga_view(request):
    """Carga de información: muchos PDF de varias empresas a la vez. Solo para el contador."""
    if not vista_es_admin_ui(request):
        return HttpResponseForbidden('Solo el administrador puede cargar información.')
    resultados = []
    if request.method == 'POST':
        archivos = request.FILES.getlist('archivos')
        if not archivos:
            messages.error(request, 'Elige al menos un PDF.')
        empresas = {normalizar_rut(e.rut): e for e in Empresa.objects.all()}
        for archivo in archivos:
            estado, mensaje, f29 = cargar_pdf(
                archivo.read(), empresas, reemplazar=request.POST.get('reemplazar') == 'on')
            resultados.append({'nombre': archivo.name, 'estado': estado, 'mensaje': mensaje, 'f29': f29})
        resultados.sort(key=lambda r: ('error', 'aviso', 'ok', 'igual').index(r['estado']))
    ano = _ano(request)
    return render(request, 'contabilidad/f29_carga.html', {
        'resultados': resultados, 'ano': ano, 'anterior': ano - 1, 'siguiente': ano + 1,
        'tablero': tablero(ano), 'meses': [m[:3] for m in MESES],
        'guardados': sum(r['estado'] in ('ok', 'aviso') for r in resultados),
        'con_error': sum(r['estado'] == 'error' for r in resultados),
    })


@login_required
def f29_abrir_view(request, pk):
    """Desde el tablero: activa la empresa del F29 y muestra su detalle."""
    if not vista_es_admin_ui(request):
        return HttpResponseForbidden('Solo el administrador puede cambiar de empresa.')
    f29 = get_object_or_404(DeclaracionF29, pk=pk)
    request.session['empresa_activa_id'] = f29.empresa_id
    return redirect('contabilidad:f29_detalle', pk=pk)


@login_required
def f29_archivo_view(request, pk, tipo):
    f29 = _f29_de_la_empresa(request, pk)
    archivo = {'pdf': f29.archivo, 'comprobante': f29.comprobante}.get(tipo)
    if not archivo or not archivo.storage.exists(archivo.name):
        raise Http404('No hay archivo guardado.')
    nombre = os.path.basename(archivo.name)
    respuesta = FileResponse(
        archivo.open('rb'), filename=nombre, content_type=mimetypes.guess_type(nombre)[0] or 'application/octet-stream')
    respuesta['X-Content-Type-Options'] = 'nosniff'
    respuesta['Cache-Control'] = 'private, no-store'
    return respuesta


@login_required
@require_POST
def f29_pago_view(request, pk):
    f29 = _f29_de_la_empresa(request, pk)
    fecha, monto = request.POST.get('fecha_pago', ''), request.POST.get('monto_pagado', '').replace('.', '').strip()
    try:
        f29.fecha_pago = datetime.strptime(fecha, '%Y-%m-%d').date() if fecha else None
        f29.monto_pagado = int(monto) if monto else None
        if not 0 <= (f29.monto_pagado or 0) <= 2147483647:
            raise ValueError
    except ValueError:
        messages.error(request, 'Revisa la fecha y el monto del pago.')
        return redirect('contabilidad:f29_detalle', pk=pk)

    comprobante = request.FILES.get('comprobante')
    with transaction.atomic():
        if comprobante:
            extension = comprobante.name.rsplit('.', 1)[-1].lower()
            contenido = comprobante.read(MAX_COMPROBANTE + 1)
            firma = TIPOS_COMPROBANTE.get(extension)
            if not firma or not contenido.startswith(firma) or len(contenido) > MAX_COMPROBANTE:
                messages.error(request, 'El comprobante debe ser PDF, JPG o PNG de hasta 10 MB.')
                return redirect('contabilidad:f29_detalle', pk=pk)
            reemplazar_archivo(f29, 'comprobante', contenido, f'comprobante.{extension}')
        else:
            f29.save(update_fields=['fecha_pago', 'monto_pagado'])
    messages.success(request, 'Pago guardado.')
    return redirect('contabilidad:f29_detalle', pk=pk)


@login_required
def f29_resumen_view(request):
    empresa_id, redirect_response = ensure_empresa_operativa(request)
    if redirect_response:
        return redirect_response
    empresa = get_object_or_404(Empresa, pk=empresa_id)
    ano = _ano(request)
    resumen = resumen_anual(empresa, ano)
    if request.GET.get('formato') == 'excel':
        return _resumen_excel(empresa, ano, resumen)
    return render(request, 'contabilidad/f29_resumen.html', {
        'empresa': empresa, 'ano': ano, 'anterior': ano - 1, 'siguiente': ano + 1, **resumen,
    })


def _resumen_excel(empresa, ano, resumen):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    libro = Workbook()
    hoja = libro.active
    hoja.title = f'F29 {ano}'
    hoja.append([f'Resumen F29 {ano}'])
    hoja.append([f'{empresa.razon_social}, RUT {empresa.rut}'])
    hoja.append([])
    hoja.append(['Mes', 'Folio', *resumen['columnas'], 'Total a pagar', 'Fecha de pago', 'Monto pagado'])
    for fila in resumen['filas']:
        f29 = fila['f29']
        if f29:
            hoja.append([fila['mes'], f29.folio, *fila['valores'], f29.total_a_pagar, f29.fecha_pago, f29.monto_pagado])
        else:
            hoja.append([fila['mes'], 'Falta' if fila['falta'] else ''])
    hoja.append(['Total', '', *resumen['totales'], resumen['total_pagar']])
    for numero in (1, 4, hoja.max_row):
        for celda in hoja[numero]:
            celda.font = Font(bold=True)
    for fila in hoja.iter_rows(min_row=5):
        for celda in fila[2:]:
            celda.number_format = 'DD-MM-YYYY' if hasattr(celda.value, 'year') else '#,##0'
    for columna in 'ABCDEFGHIJKL':
        hoja.column_dimensions[columna].width = 16
    salida = BytesIO()
    libro.save(salida)
    respuesta = HttpResponse(
        salida.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    respuesta['Content-Disposition'] = f'attachment; filename="Resumen_F29_{ano}_{empresa.rut}.xlsx"'
    return respuesta
