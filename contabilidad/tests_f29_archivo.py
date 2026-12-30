import os
import tempfile
from datetime import date
from io import BytesIO

import fitz
from django.contrib.auth.models import User
from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from openpyxl import load_workbook

from core.models import Empresa, PerfilUsuario, PermisoAccesoUsuario

from .f29_archivo import resumen_anual, ultimo_mes_exigible
from .models import AsientoContable, DeclaracionF29


def pdf_f29(rut='11.111.111-1', folio='1000001', periodo='202505', total='85.000', fecha='18/06/2025', tipo='Primitiva'):
    """F29 ficticio con el mismo orden de texto que entrega el PDF del SII."""
    lineas = [
        'FOLIO', f'[07] {folio}', f'RUT [03] {rut}', f'PERIODO [15] {periodo}', 'Código Glosa Valor',
        '538 TOTAL DÉBITOS 300.000 +', '537 TOTAL CRÉDITOS 400.000 -', '077 REMANENTE DE CRÉDITO FISC. 100.000',
        '563 BASE IMPONIBLE 1.500.000', '062 PPM NETO DETERMINADO 80.000', '151 RETENCION TASA LEY 21.133 5.000',
        'TOTAL A PAGAR DENTRO DEL PLAZO LEGAL', '91', total, '=',
        '% Condonación', '922', 'Número de la Resolución', '915', '60', '94', '=',
        'Tipo de Declaración', 'Corrige a Folio(s)', 'Banco', 'Medio de Pago', 'Fecha de Presentación',
        tipo, 'BANCO UNO', 'PEL', fecha,
    ]
    documento = fitz.open()
    pagina = documento.new_page()
    for i, linea in enumerate(lineas):
        pagina.insert_text((40, 40 + i * 18), linea)
    return documento.tobytes()


class ArchivoF29Tests(TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.media = carpeta.name
        ajustes = override_settings(MEDIA_ROOT=self.media)
        ajustes.enable()
        self.addCleanup(ajustes.disable)
        self.uno = Empresa.objects.create(rut='11111111-1', razon_social='Uno', tiene_contabilidad=True)
        self.dos = Empresa.objects.create(rut='22.222.222-2', razon_social='Dos', tiene_contabilidad=True)
        self.admin = User.objects.create_user('admin')
        PerfilUsuario.objects.create(user=self.admin, rol='admin')
        self.client.force_login(self.admin)

    def cargar(self, *pdfs, **extra):
        archivos = [SimpleUploadedFile(f'{i}.pdf', p) for i, p in enumerate(pdfs)]
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/contabilidad/f29/carga/', {'archivos': archivos, **extra})

    def activar(self, empresa):
        sesion = self.client.session
        sesion['empresa_activa_id'] = empresa.pk
        sesion.save()

    def guardados(self):
        return sorted(n for _, _, nombres in os.walk(self.media) for n in nombres)

    def test_carga_masiva_reparte_por_rut_y_guarda_pdf_y_pago(self):
        respuesta = self.cargar(
            pdf_f29(), pdf_f29(rut='22.222.222-2', folio='2'), pdf_f29(rut='33.333.333-3', folio='3'), b'no es pdf')
        self.assertContains(respuesta, 'no está entre tus empresas')
        self.assertContains(respuesta, 'No es un PDF legible')
        self.assertEqual(DeclaracionF29.objects.count(), 2)
        f29 = DeclaracionF29.objects.get(empresa=self.uno)
        self.assertEqual((f29.mes, f29.ano, f29.folio, f29.total_a_pagar), (5, 2025, '1000001', 85000))
        self.assertEqual((f29.tipo_declaracion, f29.banco, f29.medio_pago), ('Primitiva', 'BANCO UNO', 'PEL'))
        self.assertEqual((f29.fecha_pago, f29.monto_pagado, f29.estado_pago), (date(2025, 6, 18), 85000, 'pagado'))
        self.assertNotIn('94', f29.datos_extraidos)
        self.assertNotIn('922', f29.datos_extraidos)
        self.activar(self.uno)
        descarga = self.client.get(f'/contabilidad/f29/{f29.pk}/archivo/pdf/')
        self.assertTrue(b''.join(descarga.streaming_content).startswith(b'%PDF'))

    def test_repetir_no_duplica_y_rectificatoria_pide_confirmar(self):
        self.cargar(pdf_f29())
        self.assertContains(self.cargar(pdf_f29()), 'Ya estaba guardado')
        nueva = pdf_f29(folio='9', total='90.000', fecha='10/07/2025', tipo='Rectificatoria')
        self.assertContains(self.cargar(nueva), 'ya tiene otro F29')
        self.cargar(nueva, reemplazar='on')
        f29 = DeclaracionF29.objects.get()
        self.assertEqual((f29.folio, f29.total_a_pagar), ('9', 90000))
        self.assertEqual(self.guardados(), ['F29_2025-05_9.pdf'])
        self.assertContains(self.cargar(pdf_f29(), reemplazar='on'), 'que es posterior')
        self.assertEqual(DeclaracionF29.objects.get().folio, '9')

    def test_no_reemplaza_un_f29_con_asientos(self):
        self.cargar(pdf_f29())
        AsientoContable.objects.create(
            empresa=self.uno, fecha=date(2025, 5, 31), glosa='F29', origen_f29=DeclaracionF29.objects.get())
        self.assertContains(self.cargar(pdf_f29(folio='9'), reemplazar='on'), 'con asientos contables')
        self.assertEqual(DeclaracionF29.objects.get().folio, '1000001')

    def test_agrega_el_pdf_sin_cambiar_montos_corregidos(self):
        DeclaracionF29.objects.create(
            empresa=self.uno, mes=5, ano=2025, folio='1000001', total_a_pagar=84000, datos_extraidos={'062': 79000})
        self.assertContains(self.cargar(pdf_f29()), 'se agregó el PDF')
        f29 = DeclaracionF29.objects.get()
        self.assertEqual((f29.total_a_pagar, f29.valor(62)), (84000, 79000))
        self.assertTrue(f29.archivo)

    def test_subida_individual_conserva_el_pdf(self):
        os.makedirs(os.path.join(self.media, 'tmp'))
        with open(os.path.join(self.media, 'tmp', 'a.pdf'), 'wb') as archivo:
            archivo.write(pdf_f29())
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post('/contabilidad/f29/guardar/', {
                'empresa_id': self.uno.pk, 'mes': 5, 'ano': 2025, 'folio': '1000001', 'codigo_91': '85000',
                'token_pdf': signing.dumps({'f': 'a.pdf'})})
        self.assertEqual(self.guardados(), ['F29_2025-05_1000001.pdf'])
        self.assertEqual(DeclaracionF29.objects.get().banco, 'BANCO UNO')

    def test_comprobante_valida_reemplaza_y_se_borra_con_el_f29(self):
        self.cargar(pdf_f29())
        f29 = DeclaracionF29.objects.get()
        self.activar(self.uno)
        url = f'/contabilidad/f29/{f29.pk}/pago/'
        datos = {'fecha_pago': '2025-06-20', 'monto_pagado': '85.000'}
        self.client.post(url, {**datos, 'comprobante': SimpleUploadedFile('x.png', b'<html>')})
        self.assertFalse(DeclaracionF29.objects.get().comprobante)
        for nombre, contenido in (('pago.png', b'\x89PNG 1'), ('otro nombre.pdf', b'%PDF 2')):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(url, {**datos, 'comprobante': SimpleUploadedFile(nombre, contenido)})
        f29.refresh_from_db()
        self.assertEqual(f29.fecha_pago, date(2025, 6, 20))
        self.assertEqual(self.guardados(), ['F29_2025-05_1000001.pdf', 'Pago_F29_2025-05.pdf'])
        self.assertContains(self.client.get(f'/contabilidad/f29/{f29.pk}/'), 'Ver comprobante de pago')
        with self.captureOnCommitCallbacks(execute=True):
            f29.delete()
        self.assertEqual(self.guardados(), [])

    def test_archivos_y_carga_cerrados_para_otra_empresa(self):
        self.cargar(pdf_f29())
        f29 = DeclaracionF29.objects.get()
        cliente = PerfilUsuario.objects.get(empresa=self.dos).user
        for accion in ('ver', 'crear', 'editar'):
            PermisoAccesoUsuario.objects.create(
                user=cliente, empresa=self.dos, modulo='contabilidad', submodulo='f29', accion=accion)
        self.client.force_login(cliente)
        self.client.get('/')
        self.assertEqual(self.client.get(f'/contabilidad/f29/{f29.pk}/archivo/pdf/').status_code, 404)
        self.assertEqual(self.client.post(f'/contabilidad/f29/{f29.pk}/pago/').status_code, 404)
        self.assertEqual(self.client.get('/contabilidad/f29/carga/').status_code, 403)
        self.assertEqual(self.client.get(f'/contabilidad/f29/{f29.pk}/abrir/').status_code, 403)

    def test_resumen_anual_totales_faltantes_y_excel(self):
        self.cargar(pdf_f29(), pdf_f29(folio='2', periodo='202506', total='85.000'))
        resumen = resumen_anual(self.uno, 2025)
        self.assertEqual(resumen['total_pagar'], 170000)
        totales = dict(zip(resumen['columnas'], resumen['totales']))
        self.assertEqual((totales['PPM'], totales['Retenciones'], totales['Remanente']), (160000, 10000, None))
        self.assertEqual(len(resumen['faltan']), 10)
        self.activar(self.uno)
        self.assertContains(self.client.get('/contabilidad/f29/resumen/?ano=2025'), 'Faltan los F29 de: enero')
        excel = self.client.get('/contabilidad/f29/resumen/?ano=2025&formato=excel')
        hoja = load_workbook(BytesIO(excel.content)).active
        self.assertEqual((hoja['A17'].value, hoja['J17'].value), ('Total', 170000))

    def test_ultimo_mes_exigible(self):
        self.assertEqual(ultimo_mes_exigible(2026, date(2026, 12, 30)), 11)
        self.assertEqual(ultimo_mes_exigible(2025, date(2026, 1, 5)), 12)
        self.assertEqual(ultimo_mes_exigible(2027, date(2026, 12, 30)), 0)
