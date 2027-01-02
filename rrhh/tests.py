from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import Empresa, PerfilUsuario, PermisoAccesoUsuario

from .forms import ContratoForm
from .models import (
    AFP, ConceptoVariable, Contrato, IndicadorEconomico, Liquidacion, NovedadMensual,
    SistemaSalud, Trabajador,
)
from .motor_remuneraciones import calcular_impuesto_unico, procesar_liquidacion
from .views import _procesar_liquidaciones_mes


class BaseRRHH(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(rut='11111111-1', razon_social='Empresa Uno')
        self.otra = Empresa.objects.create(rut='22222222-2', razon_social='Empresa Dos')
        self.trabajador = Trabajador.objects.create(
            empresa=self.empresa, rut='12345678-5', nombres='María José', apellido_paterno='Muñoz',
            apellido_materno='Soto', fecha_nacimiento=date(1990, 1, 1), direccion='x', comuna='x',
            telefono='1', email_personal='a@example.com', banco='BCI', tipo_cuenta='Cuenta Vista',
            numero_cuenta='1',
        )
        self.contrato = Contrato.objects.create(
            trabajador=self.trabajador, fecha_inicio=date(2025, 5, 10), sueldo_base=3200000,
            afp=AFP.objects.create(nombre='Capital', tasa_dependiente=11.44),
            sistema_salud=SistemaSalud.objects.create(nombre='CruzBlanca'),
            plan_salud_pactado='5.589', moneda_plan_salud='UF', tipo_gratificacion='LEGAL',
        )
        self.contrato.refresh_from_db()
        self.crear_indicador(11, 2026)

    def crear_indicador(self, mes, ano):
        return IndicadorEconomico.objects.create(
            mes=mes, ano=ano, uf='41439.89', utm=72440, sueldo_minimo=553553,
            tope_imponible_afp_uf=90, tope_imponible_afp_pesos=3729590,
            tope_imponible_cesantia_uf='135.2', tope_imponible_cesantia_pesos=5602673, tasa_sis='1.78',
            asig_familiar_tramo_a_monto=0, asig_familiar_tramo_a_limite=0,
            asig_familiar_tramo_b_monto=0, asig_familiar_tramo_b_limite=0,
            asig_familiar_tramo_c_monto=0, asig_familiar_tramo_c_limite=0,
        )

    def novedad(self, **datos):
        return NovedadMensual.objects.create(trabajador=self.trabajador, mes=11, ano=2026, **datos)

    def montos(self, liquidacion):
        return {i.nombre: i.monto for i in liquidacion.items.all()}


class MotorTests(BaseRRHH):
    def test_mes_completo(self):
        montos = self.montos(procesar_liquidacion(self.contrato, 11, 2026))
        self.assertEqual(montos['Sueldo Base'], 3200000)
        self.assertEqual(montos['Gratificación Legal (Art. 50)'], 219115)

    def test_licencia_reduce_gratificacion(self):
        self.novedad(dias_licencia=8, tipo_licencia='MATERNAL')
        montos = self.montos(procesar_liquidacion(self.contrato, 11, 2026))
        self.assertEqual(montos['Sueldo Base'], 2346667)
        self.assertEqual(montos['Gratificación Legal (Art. 50)'], 160684)
        self.assertEqual(montos['Salud CruzBlanca (7%)'] + montos['Adicional Isapre'], 231608)

    def test_ausencia_no_reduce_tope(self):
        self.novedad(dias_ausencia=8)
        montos = self.montos(procesar_liquidacion(self.contrato, 11, 2026))
        self.assertEqual(montos['Gratificación Legal (Art. 50)'], 219115)

    def test_licencia_reduce_gratificacion_fija(self):
        self.contrato.tipo_gratificacion = 'FIJA'
        self.contrato.monto_gratificacion_fija = 150000
        self.contrato.save()
        self.novedad(dias_licencia=10, tipo_licencia='MEDICA')
        montos = self.montos(procesar_liquidacion(self.contrato, 11, 2026))
        self.assertEqual(montos['Gratificación Fija'], 100000)

    def test_sin_indicadores_del_mes_no_calcula(self):
        self.crear_indicador(1, 2026)
        with self.assertRaisesMessage(ValueError, '01/2027'):
            procesar_liquidacion(self.contrato, 1, 2027)
        self.assertFalse(Liquidacion.objects.exists())

    def test_impuesto_segun_tabla_sii_noviembre_2026(self):
        # Factor y rebaja publicados por el SII para noviembre de 2026.
        casos = [
            (900000, 0, 0), (2000000, .04, 39117.60), (3000000, .08, 126045.60),
            (4000000, .135, 325255.60), (6000000, .23, 806981.60), (7000000, .304, 1289432.00),
            (9000000, .35, 1689300.80), (15000000, .35, 1689300.80), (25000000, .40, 2812120.80),
        ]
        for base, factor, rebaja in casos:
            with self.subTest(base=base):
                self.assertEqual(calcular_impuesto_unico(base, 72440), round(base * factor - rebaja))

    def test_nombre_archivo_lleva_periodo_y_persona(self):
        liquidacion = procesar_liquidacion(self.contrato, 11, 2026)
        self.assertEqual(liquidacion.nombre_archivo, 'Liquidacion_2026-11_Maria_Munoz')


class AccesoTests(BaseRRHH):
    def cliente(self):
        user = PerfilUsuario.objects.get(empresa=self.empresa).user
        self.client.force_login(user)
        self.client.get(reverse('core:home'))
        return user

    def test_empresa_nueva_no_deja_clave_utilizable(self):
        user = PerfilUsuario.objects.get(empresa=self.empresa).user
        self.assertFalse(user.has_usable_password())
        self.assertFalse(self.client.login(username=user.username, password=user.username))

    def test_pdf_exige_permiso(self):
        liquidacion = procesar_liquidacion(self.contrato, 11, 2026)
        user = self.cliente()
        url = reverse('rrhh:liquidacion_pdf', args=[liquidacion.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        PermisoAccesoUsuario.objects.create(
            user=user, empresa=self.empresa, modulo='rrhh', submodulo='liquidaciones', accion='ver',
        )
        self.assertContains(self.client.get(url), '<title>Liquidacion_2026-11_Maria_Munoz</title>')

    def test_conceptos_solo_administrador(self):
        self.cliente()
        for url in (reverse('rrhh:concepto_variable_list'), reverse('rrhh:concepto_variable_create')):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_administrador_sigue_entrando(self):
        admin = User.objects.create_user('admin', password='x')
        PerfilUsuario.objects.create(user=admin, rol='admin')
        self.client.force_login(admin)
        self.client.get(reverse('core:seleccionar_empresa', args=[self.empresa.pk]))
        liquidacion = procesar_liquidacion(self.contrato, 11, 2026)
        for url in (
            reverse('rrhh:concepto_variable_list'),
            reverse('rrhh:liquidacion_pdf', args=[liquidacion.pk]),
            reverse('rrhh:liquidacion_detail', args=[liquidacion.pk]),
            reverse('rrhh:contrato_create', args=[self.trabajador.pk]),
            reverse('rrhh:contrato_edit', args=[self.contrato.pk]),
        ):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_contrato_solo_ofrece_conceptos_de_la_empresa(self):
        propio = ConceptoVariable.objects.create(empresa=self.empresa, nombre='Propio')
        ConceptoVariable.objects.create(empresa=self.otra, nombre='Ajeno')
        form = ContratoForm(empresa_id=self.empresa.pk)
        self.assertEqual(list(form.fields['conceptos_variables'].queryset), [propio])


class ProcesarMesTests(BaseRRHH):
    def test_omite_trabajadores_inactivos(self):
        inactiva = Trabajador.objects.create(
            empresa=self.empresa, rut='11222333-9', nombres='Ana', apellido_paterno='Rojas',
            apellido_materno='Soto', fecha_nacimiento=date(1990, 1, 1), direccion='x', comuna='x',
            telefono='1', email_personal='b@example.com', banco='BCI', tipo_cuenta='Cuenta Vista',
            numero_cuenta='2', activo=False,
        )
        Contrato.objects.create(
            trabajador=inactiva, fecha_inicio=date(2025, 5, 10), sueldo_base=1000000,
            afp=self.contrato.afp, sistema_salud=self.contrato.sistema_salud,
        )
        self.novedad()
        resultado = _procesar_liquidaciones_mes(self.empresa, 11, 2026)
        self.assertTrue(resultado['ok'])
        self.assertEqual([l.contrato for l in Liquidacion.objects.all()], [self.contrato])
