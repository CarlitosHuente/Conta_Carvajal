from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from core.models import PerfilUsuario, PermisoAccesoUsuario

from . import portal
from .models import Contrato, Liquidacion, NovedadMensual, SolicitudLiquidacion, Trabajador
from .motor_remuneraciones import procesar_liquidacion
from .tests import BaseRRHH

URL = '/rrhh/portal/'
SIN_CAMBIOS = {'mes': 11, 'ano': 2026, 'mes_completo': 'si', 'cambios': 'no'}


class PortalBase(BaseRRHH):
    def setUp(self):
        super().setUp()
        parche = patch('rrhh.views_portal.periodos_disponibles', return_value=[(11, 2026), (10, 2026)])
        parche.start()
        self.addCleanup(parche.stop)
        self.crear_indicador(10, 2026)
        procesar_liquidacion(self.contrato, 10, 2026)
        self.user = self.dar_acceso(self.empresa)
        self.client.force_login(self.user)

    def dar_acceso(self, empresa):
        user = PerfilUsuario.objects.get(empresa=empresa).user
        PermisoAccesoUsuario.objects.create(
            user=user, empresa=empresa, modulo='rrhh', submodulo='portal', accion='ver')
        return user

    def enviar(self, **cambios):
        return self.client.post(URL, {**SIN_CAMBIOS, **cambios}, follow=True)

    def noviembre(self):
        return Liquidacion.objects.filter(mes=11, ano=2026)

    def assertDerivada(self, texto):
        self.assertFalse(self.noviembre().exists())
        self.assertIn(texto, ' '.join(SolicitudLiquidacion.objects.get().motivos))


class PortalTests(PortalBase):
    def test_inicio_lleva_al_portal(self):
        self.assertRedirects(self.client.get('/'), URL)

    def test_sin_cambios_genera_y_descarga(self):
        respuesta = self.enviar()
        liquidacion = self.noviembre().get()
        self.assertEqual(liquidacion.dias_trabajados, 30)
        self.assertFalse(SolicitudLiquidacion.objects.exists())
        url = reverse('rrhh:portal_pdf', args=[liquidacion.pk])
        self.assertContains(respuesta, url)
        self.assertContains(self.client.get(url), 'Liquidacion_2026-11_Maria_Munoz')

    def test_repetir_no_reemplaza_lo_emitido(self):
        self.enviar()
        pk = self.noviembre().get().pk
        self.enviar()
        self.enviar(cambios='si', comentario='x')
        self.assertEqual(self.noviembre().get().pk, pk)
        self.assertFalse(SolicitudLiquidacion.objects.exists())

    def test_con_cambios_deriva_con_el_mensaje(self):
        self.enviar(cambios='si', comentario='Bono de 50.000')
        self.assertDerivada('informó cambios')
        self.assertEqual(SolicitudLiquidacion.objects.get().comentario, 'Bono de 50.000')
        self.enviar()  # con una solicitud pendiente no puede generar por su cuenta
        self.assertFalse(self.noviembre().exists())

    def test_mes_incompleto_deriva(self):
        self.enviar(mes_completo='no', **self.dias(22, 'licencia'))
        self.assertDerivada('trabajó 22 días y tuvo licencia')

    def dias(self, cantidad, motivo='ausencia'):
        pk = self.trabajador.pk
        return {f'dias_{pk}': cantidad, f'motivo_{pk}': motivo}

    def test_ausencia_genera_con_los_dias_descontados(self):
        self.assertContains(self.enviar(mes_completo='no', **self.dias(28)), 'Liquidación generada')
        liquidacion = self.noviembre().get()
        self.assertEqual(liquidacion.dias_trabajados, 28)
        self.assertEqual(self.montos(liquidacion)['Sueldo Base'], round(3200000 / 30 * 28))
        self.assertFalse(SolicitudLiquidacion.objects.exists())

    def test_ausencia_con_otro_cambio_llega_completa_al_contador(self):
        respuesta = self.enviar(mes_completo='no', cambios='si', comentario='Bono', **self.dias(28))
        self.assertContains(respuesta, 'Se envió a tu contador')
        self.assertDerivada('trabajó 28 días por ausencia')

    def test_sin_dias_trabajados_deriva(self):
        self.enviar(mes_completo='no', **self.dias(0))
        self.assertDerivada('no trabajó ningún día')

    def test_dias_invalidos_muestran_error_y_conservan_respuestas(self):
        for cantidad in ('30', '31', '-1', '', '2.5', 'x'):
            respuesta = self.enviar(mes_completo='no', **self.dias(cantidad))
            self.assertContains(respuesta, 'id="error_portal"')
            self.assertContains(respuesta, 'value="no" checked')
        self.assertContains(self.enviar(mes_completo='no'), 'id="error_portal"')
        self.assertFalse(self.noviembre().exists())
        self.assertFalse(SolicitudLiquidacion.objects.exists())

    def test_respuestas_incompletas_no_hacen_nada(self):
        self.client.post(URL, {'mes': 11, 'ano': 2026, 'mes_completo': 'si'})
        self.enviar(cambios='si')
        self.assertFalse(self.noviembre().exists())
        self.assertFalse(SolicitudLiquidacion.objects.exists())

    def test_deriva_sin_indicadores(self):
        from .models import IndicadorEconomico
        IndicadorEconomico.objects.filter(mes=11).delete()
        self.enviar()
        self.assertDerivada('indicadores')

    def test_deriva_con_comisiones(self):
        from .models import ConceptoVariable
        self.contrato.conceptos_variables.add(ConceptoVariable.objects.create(empresa=self.empresa, nombre='C'))
        self.enviar()
        self.assertDerivada('comisiones')

    def test_deriva_con_licencia_el_mes_anterior(self):
        NovedadMensual.objects.create(trabajador=self.trabajador, mes=10, ano=2026, dias_licencia=5)
        self.enviar()
        self.assertDerivada('licencia el mes anterior')

    def test_deriva_con_novedades_ya_ingresadas(self):
        self.novedad(horas_extras_50=3)
        self.enviar()
        self.assertDerivada('novedades registradas')

    def test_deriva_si_el_contrato_termina_en_el_mes(self):
        Contrato.objects.filter(pk=self.contrato.pk).update(fecha_fin=date(2026, 11, 15), vigente=False)
        self.enviar()
        self.assertDerivada('termina en el mes')

    def test_trabajador_nuevo_deriva_a_toda_la_empresa(self):
        otro = Trabajador.objects.get(pk=self.trabajador.pk)
        otro.pk, otro.rut, otro.email_personal = None, '9-9', 'b@example.com'
        otro.save()
        nuevo = Contrato.objects.get(pk=self.contrato.pk)
        nuevo.pk, nuevo.trabajador = None, otro
        nuevo.save()
        self.enviar()
        self.assertDerivada('primera liquidación')

    def test_error_de_calculo_deshace_todo(self):
        with patch.object(portal, 'procesar_liquidacion', side_effect=ValueError('falla')):
            self.enviar()
        self.assertDerivada('falla')
        self.assertFalse(NovedadMensual.objects.filter(mes=11).exists())

    def test_no_ve_ni_genera_otra_empresa(self):
        self.enviar()
        liquidacion = self.noviembre().get()
        self.client.force_login(self.dar_acceso(self.otra))
        self.assertEqual(self.client.get(reverse('rrhh:portal_pdf', args=[liquidacion.pk])).status_code, 404)
        self.assertNotContains(self.client.get(URL), 'Muñoz')

    def test_periodo_fuera_de_rango_usa_el_actual(self):
        self.enviar(mes=1, ano=2020)
        self.assertEqual(set(Liquidacion.objects.values_list('mes', flat=True)), {10, 11})

    def test_sin_permiso_no_entra(self):
        PermisoAccesoUsuario.objects.all().delete()
        self.assertEqual(self.client.get(URL).status_code, 302)
        self.assertEqual(self.client.post(URL, SIN_CAMBIOS).url, '/empresa/dashboard/')
        self.assertFalse(self.noviembre().exists())

    def test_cliente_no_entra_a_paginas_del_contador(self):
        for nombre in ('solicitudes', 'accesos_portal'):
            self.assertEqual(self.client.get(reverse(f'rrhh:{nombre}')).status_code, 403)

    @override_settings(AVISOS_EMAIL='contador@example.com', CORREO_ACTIVO=True)
    def test_aviso_al_contador(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.enviar(cambios='si', comentario='secreto')
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn('secreto', mail.outbox[0].body)


    @override_settings(CORREO_ACTIVO=True)
    def test_correo_al_cliente_cuando_estan_listas(self):
        User.objects.filter(pk=self.user.pk).update(email='cliente@example.com')
        otro = self.dar_acceso(self.otra)
        User.objects.filter(pk=otro.pk).update(email='otro@example.com')
        with self.captureOnCommitCallbacks(execute=True):
            self.enviar()
        self.assertEqual([m.to for m in mail.outbox], [['cliente@example.com']])
        self.assertNotIn('Muñoz', mail.outbox[0].body)

    def test_sin_correo_configurado_no_envia(self):
        User.objects.filter(pk=self.user.pk).update(email='cliente@example.com')
        with self.captureOnCommitCallbacks(execute=True):
            self.enviar()
        self.assertTrue(self.noviembre().exists())
        self.assertEqual(mail.outbox, [])

    def test_mes_antiguo_con_liquidaciones_posteriores_deriva(self):
        self.crear_indicador(12, 2026)
        procesar_liquidacion(self.contrato, 12, 2026)
        self.enviar()
        self.assertDerivada('meses posteriores')

    def test_elegir_mes(self):
        respuesta = self.client.get(URL, {'periodo': '2026-10'})
        self.assertEqual((respuesta.context['mes'], respuesta.context['ano']), (10, 2026))
        self.assertEqual(self.client.get(URL, {'periodo': 'x'}).context['mes'], 11)

    def test_doce_meses_disponibles(self):
        periodos = portal.periodos_disponibles(date(2026, 3, 5))
        self.assertEqual((len(periodos), periodos[0], periodos[-1]), (12, (3, 2026), (4, 2025)))


class ContadorTests(PortalBase):
    """Flujo completo: derivar, revisar, resolver y dar acceso."""

    def entrar_admin(self):
        admin = User.objects.create_user('admin', password='x')
        PerfilUsuario.objects.create(user=admin, rol='admin')
        self.client.force_login(admin)
        self.client.get(reverse('core:seleccionar_empresa', args=[self.empresa.pk]))

    def test_resolver_libera_las_liquidaciones(self):
        self.enviar(cambios='si', comentario='Faltó un día')
        solicitud = SolicitudLiquidacion.objects.get()
        self.entrar_admin()
        self.assertContains(self.client.get('/rrhh/solicitudes/'), 'Faltó un día')
        resolver = reverse('rrhh:solicitud_resolver', args=[solicitud.pk])
        self.client.post(resolver)
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, 'PENDIENTE')  # aún no hay liquidación
        self.assertRedirects(
            self.client.post(reverse('rrhh:solicitud_abrir', args=[solicitud.pk])),
            '/rrhh/novedades/?mes=11&ano=2026')
        liquidacion = procesar_liquidacion(self.contrato, 11, 2026)
        pdf = reverse('rrhh:portal_pdf', args=[liquidacion.pk])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(pdf).status_code, 404)  # en revisión
        self.entrar_admin_de_nuevo()
        self.client.post(resolver)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(pdf).status_code, 200)

    def entrar_admin_de_nuevo(self):
        self.client.force_login(User.objects.get(username='admin'))
        self.client.get(reverse('core:seleccionar_empresa', args=[self.empresa.pk]))

    @override_settings(CORREO_ACTIVO=True, AVISOS_EMAIL='contador@example.com')
    def test_vista_cliente_simula_sin_guardar(self):
        User.objects.filter(pk=self.user.pk).update(email='cliente@example.com')
        self.entrar_admin()
        self.client.post(reverse('core:toggle_vista_cliente'), {'modo': 'cliente'})
        with self.captureOnCommitCallbacks(execute=True):
            self.assertContains(self.enviar(), 'Se generarían estas liquidaciones: María José Muñoz Soto $')
            self.assertContains(self.enviar(cambios='si', comentario='x'), 'Te llegaría una solicitud')
        self.assertFalse(self.noviembre().exists())
        self.assertFalse(SolicitudLiquidacion.objects.exists())
        self.assertFalse(NovedadMensual.objects.filter(mes=11).exists())
        self.assertEqual(mail.outbox, [])

    def test_vista_cliente_genera_en_la_empresa_de_prueba(self):
        self.empresa.rut = portal.RUT_EMPRESA_PRUEBA
        self.empresa.save()
        self.entrar_admin()
        self.client.post(reverse('core:toggle_vista_cliente'), {'modo': 'cliente'})
        self.assertContains(self.enviar(), 'Liquidación generada')
        self.assertTrue(self.noviembre().exists())

    def test_contador_llega_al_portal_desde_rrhh(self):
        self.entrar_admin()
        self.assertContains(self.client.get('/rrhh/'), f'href="{URL}"')
        self.enviar()
        self.assertTrue(self.noviembre().exists())

    @override_settings(CORREO_ACTIVO=True)
    def test_acceso_se_envia_por_correo(self):
        self.entrar_admin()
        url = reverse('rrhh:accesos_portal')
        datos = {'user_id': self.user.pk, 'accion': 'dar'}
        self.client.post(url, {**datos, 'email': 'malo'})
        self.assertEqual(mail.outbox, [])
        respuesta = self.client.post(url, {**datos, 'email': 'cliente@example.com'})
        self.assertIn(respuesta.context['enlace'], mail.outbox[0].body)
        self.assertContains(respuesta, 'por correo')

    def test_enlace_de_acceso_crea_clave_una_vez(self):
        PermisoAccesoUsuario.objects.all().delete()
        self.entrar_admin()
        url = reverse('rrhh:accesos_portal')
        enlace = self.client.post(url, {'user_id': self.user.pk, 'accion': 'dar'}).context['enlace']
        self.client.logout()
        formulario = self.client.get(enlace, follow=True)
        clave = 'una-clave-larga-81'
        self.client.post(formulario.redirect_chain[-1][0], {'new_password1': clave, 'new_password2': clave})
        self.assertTrue(self.client.login(username=self.user.username, password=clave))
        self.assertEqual(self.client.get(URL, follow=True).status_code, 200)
        self.client.logout()
        self.assertContains(self.client.get(enlace, follow=True), 'ya no sirve')
        self.entrar_admin_de_nuevo()
        self.client.post(url, {'user_id': self.user.pk, 'accion': 'quitar'})
        self.assertFalse(PermisoAccesoUsuario.objects.exists())
