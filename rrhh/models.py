# rrhh/models.py

from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.utils.text import slugify
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator, MaxValueValidator

class AFP(models.Model):
    # ... (sin cambios) ...
    nombre = models.CharField(max_length=100)
    tasa_dependiente = models.DecimalField(max_digits=5, decimal_places=2, help_text="Ej: 11.44")

    def __str__(self):
        return self.nombre

class SistemaSalud(models.Model):
    # ... (sin cambios) ...
    nombre = models.CharField(max_length=100, verbose_name="Sistema de Salud")
    
    def __str__(self):
        return self.nombre

class Trabajador(models.Model):
    # ... (sin cambios) ...
    ESTADO_CIVIL_CHOICES = [('S', 'Soltero/a'), ('C', 'Casado/a'), ('D', 'Divorciado/a'), ('V', 'Viudo/a')]
    empresa = models.ForeignKey('core.Empresa', on_delete=models.CASCADE)
    user = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Usuario (Opcional)")
    rut = models.CharField(max_length=12, unique=True)
    nombres = models.CharField(max_length=150)
    apellido_paterno = models.CharField(max_length=100)
    apellido_materno = models.CharField(max_length=100)
    fecha_nacimiento = models.DateField()
    nacionalidad = models.CharField(max_length=100, default="Chilena")
    estado_civil = models.CharField(max_length=1, choices=ESTADO_CIVIL_CHOICES, default='S')
    direccion = models.CharField(max_length=255)
    comuna = models.CharField(max_length=100)
    telefono = models.CharField(max_length=15)
    email_personal = models.EmailField(unique=True)
    banco = models.CharField(max_length=100)
    tipo_cuenta = models.CharField(max_length=100)
    numero_cuenta = models.CharField(max_length=100)
    activo = models.BooleanField(default=True)

    @property
    def nombre_completo(self):
        return f"{self.nombres} {self.apellido_paterno} {self.apellido_materno}"

    def __str__(self):
        return self.nombre_completo

# --- Modelos Relacionados ---

class Contrato(models.Model):
    # ... (sin cambios en los campos existentes) ...
    TIPO_JORNADA_CHOICES = [('FULL', 'Jornada Completa'), ('PART', 'Jornada Parcial')]
    TIPO_GRATIFICACION_CHOICES = [('SIN', 'Sin Gratificación'), ('FIJA', 'Gratificación Fija Mensual'), ('LEGAL', 'Art. 50 (Tope 25% Sueldo Base)')]
    MONEDA_CHOICES = [('CLP', '$'), ('UF', 'UF')]
    trabajador = models.ForeignKey(Trabajador, on_delete=models.CASCADE, related_name="contratos")
    fecha_inicio = models.DateField()
    cargo = models.CharField(max_length=120, blank=True, default='', verbose_name='Cargo')
    fecha_fin = models.DateField(null=True, blank=True, help_text="Dejar en blanco si es indefinido")
    vigente = models.BooleanField(default=True)
    afp = models.ForeignKey(AFP, on_delete=models.PROTECT)
    sistema_salud = models.ForeignKey(SistemaSalud, on_delete=models.PROTECT)
    plan_salud_pactado = models.DecimalField(
        max_digits=12, decimal_places=3, default=0,
        help_text="Monto del plan (CLP o UF); hasta 3 decimales en UF (ej. 3,357)",
    )
    moneda_plan_salud = models.CharField(max_length=3, choices=MONEDA_CHOICES, default='CLP')
    sueldo_base = models.PositiveIntegerField()
    usa_sueldo_minimo = models.BooleanField(
        default=False,
        verbose_name='Usar sueldo mínimo',
        help_text='Si está activo, el sueldo base se toma del sueldo mínimo vigente en Indicadores económicos.',
    )
    colacion = models.PositiveIntegerField(default=0, help_text="Haber no imponible")
    movilizacion = models.PositiveIntegerField(default=0, help_text="Haber no imponible")
    tipo_gratificacion = models.CharField(max_length=5, choices=TIPO_GRATIFICACION_CHOICES, default='LEGAL')
    monto_gratificacion_fija = models.PositiveIntegerField(default=0, help_text="Llenar solo si el tipo de gratificación es Fija Mensual")
    tipo_jornada = models.CharField(max_length=4, choices=TIPO_JORNADA_CHOICES, default='FULL')
    horas_semanales = models.PositiveIntegerField(default=45)
    dias_semana = models.PositiveIntegerField(default=5)
    conceptos_variables = models.ManyToManyField('ConceptoVariable', blank=True, verbose_name="Conceptos Variables Aplicables")

    def sueldo_base_efectivo(self, indicador=None):
        """Sueldo base a usar en cálculos: mínimo legal del período o monto fijo del contrato."""
        if not self.usa_sueldo_minimo:
            return self.sueldo_base
        if indicador is not None:
            return indicador.sueldo_minimo
        ind = IndicadorEconomico.objects.order_by('-ano', '-mes').first()
        if ind:
            return ind.sueldo_minimo
        return self.sueldo_base

    def __str__(self):
        return f"Contrato de {self.trabajador.nombre_completo} (Inicio: {self.fecha_inicio})"

# --- ¡NUEVO MODELO PARA ITEMS RECURRENTES DEL CONTRATO! ---
class ItemContrato(models.Model):
    TIPO_ITEM_CHOICES = [('HABER', 'Haber'), ('DESCUENTO', 'Descuento')]
    
    contrato = models.ForeignKey(Contrato, related_name='items_recurrentes', on_delete=models.CASCADE)
    nombre = models.CharField(max_length=100, help_text="Ej: Bono de Producción, Descuento Farmacia")
    monto = models.PositiveIntegerField()
    tipo = models.CharField(max_length=10, choices=TIPO_ITEM_CHOICES, default='HABER')
    es_imponible = models.BooleanField(default=True, verbose_name="¿Es imponible?")

    def __str__(self):
        return f"{self.nombre} (${self.monto}) para {self.contrato}"

class ConceptoVariable(models.Model):
    """
    Define un tipo de haber o descuento cuyo monto no es fijo, sino que se calcula
    en base a una regla (ej: comisiones por venta).
    """
    TIPO_CALCULO_CHOICES = [
        ('PORCENTAJE', 'Porcentaje Fijo sobre una base'),
        ('TRAMOS', 'Porcentaje Escalonado (Por Tramos de Venta/Base)')
    ]
    
    empresa = models.ForeignKey('core.Empresa', on_delete=models.CASCADE, related_name='conceptos_variables')
    nombre = models.CharField(max_length=100, help_text="Ej: Comisión por Ventas, Bono por Cumplimiento")
    tipo_calculo = models.CharField(max_length=20, choices=TIPO_CALCULO_CHOICES, default='PORCENTAJE')
    porcentaje_calculo = models.DecimalField(max_digits=5, decimal_places=2, default=0.0, help_text="Usa solo si es Porcentaje Fijo. Ej: 2.5 para 2.5%")
    es_imponible = models.BooleanField(default=True, verbose_name="¿Es imponible?")

    def __str__(self):
        return f"{self.nombre} ({self.empresa.razon_social})"

class TramoConcepto(models.Model):
    concepto = models.ForeignKey(ConceptoVariable, on_delete=models.CASCADE, related_name='tramos')
    tramo_desde = models.PositiveIntegerField(default=0, verbose_name="Desde ($)")
    tramo_hasta = models.PositiveIntegerField(null=True, blank=True, verbose_name="Hasta ($)", help_text="Dejar en blanco si no tiene límite superior")
    porcentaje = models.DecimalField(max_digits=5, decimal_places=2, verbose_name="Tasa (%)")

    class Meta:
        ordering = ['tramo_desde']

    def __str__(self):
        return f"De {self.tramo_desde} a {self.tramo_hasta or 'Infinito'} -> {self.porcentaje}%"

class Liquidacion(models.Model):
    # ... (sin cambios) ...
    contrato = models.ForeignKey(Contrato, on_delete=models.PROTECT)
    mes = models.PositiveIntegerField()
    ano = models.PositiveIntegerField()
    fecha_emision = models.DateField(default=timezone.now)
    
    # FOTOGRAFÍA INMUTABLE (Snapshot de los datos al momento del cálculo)
    dias_trabajados = models.PositiveIntegerField(default=30)
    uf_valor = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    utm_valor = models.PositiveIntegerField(default=0)
    sueldo_minimo_valor = models.PositiveIntegerField(
        default=0,
        verbose_name='Sueldo mínimo (snapshot)',
    )
    afp_nombre = models.CharField(max_length=50, default="")
    afp_tasa = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    salud_nombre = models.CharField(max_length=50, default="")
    fecha_ingreso_contrato = models.DateField(
        null=True, blank=True,
        verbose_name='Fecha ingreso contrato (snapshot)',
        help_text='Fecha de inicio del contrato al momento de generar la liquidación.',
    )
    cargo_contrato = models.CharField(
        max_length=120, blank=True, default='',
        verbose_name='Cargo (snapshot)',
    )
    total_asignacion_familiar = models.PositiveIntegerField(default=0)
    cotizacion_sis_empleador = models.PositiveIntegerField(default=0)
    cotizacion_afc_empleador = models.PositiveIntegerField(default=0)
    
    # TOTALES AGRUPADOS
    total_haberes_imponibles = models.IntegerField(default=0)
    total_haberes_no_imponibles = models.IntegerField(default=0)
    total_descuentos_legales = models.IntegerField(default=0)
    total_descuentos_varios = models.IntegerField(default=0)
    
    sueldo_liquido = models.IntegerField(default=0)
    manual = models.BooleanField(
        default=False,
        verbose_name='Ingresada o editada a mano',
        help_text='Si está activa, el proceso masivo no reemplaza esta liquidación.',
    )

    class Meta:
        unique_together = ('contrato', 'mes', 'ano')

    def __str__(self):
        return f"Liquidación de {self.contrato.trabajador.nombre_completo} para {self.mes}/{self.ano}"

    @property
    def nombre_archivo(self):
        """Nombre sugerido al guardar el PDF, ej: Liquidacion_2026-11_Ana_Perez."""
        trabajador = self.contrato.trabajador
        primer_nombre = (trabajador.nombres.split() or [''])[0]
        persona = slugify(f'{primer_nombre} {trabajador.apellido_paterno}').replace('-', ' ').title().replace(' ', '_')
        return f'Liquidacion_{self.ano}-{self.mes:02d}_{persona}'

class ItemLiquidacion(models.Model):
    # ... (sin cambios) ...
    TIPO_ITEM_CHOICES = [('HABER', 'Haber'), ('DESCUENTO', 'Descuento')]
    liquidacion = models.ForeignKey(Liquidacion, related_name='items', on_delete=models.CASCADE)
    nombre = models.CharField(max_length=100)
    monto = models.PositiveIntegerField()
    tipo = models.CharField(max_length=10, choices=TIPO_ITEM_CHOICES)
    es_imponible = models.BooleanField(default=True, verbose_name="¿Es imponible?")
    es_legal = models.BooleanField(
        default=False,
        verbose_name='Descuento legal',
        help_text='En descuentos: legal (AFP, salud, cesantía, impuesto) u otro descuento.',
    )

    def __str__(self):
        return f"{self.nombre} (${self.monto})"

class Prestamo(models.Model):
    contrato = models.ForeignKey(Contrato, on_delete=models.CASCADE, related_name='prestamos')
    descripcion = models.CharField(max_length=200, blank=True, default='')
    monto_total = models.PositiveIntegerField()
    numero_cuotas = models.PositiveIntegerField()
    monto_cuota = models.PositiveIntegerField(editable=False, default=0)
    fecha_solicitud = models.DateField()
    activo = models.BooleanField(default=True)

    @property
    def cuotas_pagadas(self):
        return self.cuotas_liquidadas.count()

    @property
    def cuotas_pendientes(self):
        return max(0, self.numero_cuotas - self.cuotas_pagadas)

    def save(self, *args, **kwargs):
        if self.numero_cuotas > 0:
            self.monto_cuota = round(self.monto_total / self.numero_cuotas)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Préstamo de ${self.monto_total} a {self.contrato.trabajador.nombre_completo}"


class CuotaPrestamoLiquidacion(models.Model):
    prestamo = models.ForeignKey(Prestamo, on_delete=models.CASCADE, related_name='cuotas_liquidadas')
    liquidacion = models.OneToOneField('Liquidacion', on_delete=models.CASCADE, related_name='cuota_prestamo')
    monto = models.PositiveIntegerField()

    def __str__(self):
        return f"Cuota ${self.monto} — {self.prestamo}"


class CargaFamiliar(models.Model):
    TIPO_CARGA_CHOICES = [
        ('NORMAL', 'Carga normal'),
        ('INVALIDEZ', 'Carga invalidez'),
        ('MATERNAL', 'Carga maternal'),
    ]
    trabajador = models.ForeignKey(Trabajador, on_delete=models.CASCADE, related_name='cargas_familiares')
    nombre = models.CharField(max_length=150)
    rut = models.CharField(max_length=12, blank=True, default='')
    tipo_carga = models.CharField(max_length=10, choices=TIPO_CARGA_CHOICES, default='NORMAL')
    activa = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Carga familiar'
        verbose_name_plural = 'Cargas familiares'

    def __str__(self):
        return f"{self.nombre} ({self.trabajador.nombre_completo})"


class MovimientoVacaciones(models.Model):
    TIPO_CHOICES = [
        ('DEVENGADO', 'Días devengados'),
        ('GOZADO', 'Días gozados'),
        ('AJUSTE', 'Ajuste manual'),
    ]
    trabajador = models.ForeignKey(Trabajador, on_delete=models.CASCADE, related_name='movimientos_vacaciones')
    fecha = models.DateField()
    dias = models.DecimalField(max_digits=6, decimal_places=2)
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES)
    observacion = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Movimiento de vacaciones'
        verbose_name_plural = 'Movimientos de vacaciones'

    def __str__(self):
        return f"{self.get_tipo_display()} {self.dias} días — {self.trabajador.nombre_completo}"


class PlantillaDocumento(models.Model):
    codigo = models.CharField(max_length=40, unique=True)
    nombre = models.CharField(max_length=120)
    bloques = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Plantilla de documento'
        verbose_name_plural = 'Plantillas de documentos'

    def __str__(self):
        return self.nombre


class Finiquito(models.Model):
    MOTIVO_CHOICES = [
        ('RENUNCIA', 'Renuncia voluntaria'),
        ('DESPIDO', 'Despido (necesidades de la empresa)'),
        ('MUTUO_ACUERDO', 'Mutuo acuerdo'),
        ('VENCIMIENTO', 'Vencimiento de plazo'),
    ]
    contrato = models.ForeignKey(Contrato, on_delete=models.PROTECT, related_name='finiquitos')
    fecha_termino = models.DateField()
    motivo = models.CharField(max_length=20, choices=MOTIVO_CHOICES)
    dias_vacaciones_pendientes = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    monto_vacaciones = models.PositiveIntegerField(default=0)
    monto_indemnizacion = models.PositiveIntegerField(default=0)
    monto_ultimo_sueldo = models.PositiveIntegerField(default=0, help_text='Sueldo proporcional u otros haberes del cierre')
    total_bruto_finiquito = models.PositiveIntegerField(default=0)
    observaciones = models.TextField(blank=True, default='')
    conceptos = models.JSONField(
        default=list,
        blank=True,
        help_text='Líneas editables del finiquito: nombre y monto.',
    )
    fecha_emision = models.DateField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_emision', '-id']

    def __str__(self):
        return f"Finiquito {self.contrato.trabajador.nombre_completo} ({self.fecha_termino})"
    
class SolicitudLiquidacion(models.Model):
    """Mes que el cliente no pudo generar solo y espera al contador."""
    PENDIENTE = 'PENDIENTE'
    RESUELTA = 'RESUELTA'
    ESTADO_CHOICES = [(PENDIENTE, 'Pendiente'), (RESUELTA, 'Resuelta')]
    empresa = models.ForeignKey('core.Empresa', on_delete=models.CASCADE, related_name='solicitudes_liquidacion')
    creada_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    mes = models.PositiveIntegerField()
    ano = models.PositiveIntegerField()
    motivos = models.JSONField(default=list)
    comentario = models.TextField(blank=True, default='')
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=PENDIENTE)
    creada_en = models.DateTimeField(auto_now_add=True)
    resuelta_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-creada_en']
        verbose_name = 'Solicitud de liquidación'
        verbose_name_plural = 'Solicitudes de liquidación'

    def __str__(self):
        return f'{self.empresa} {self.mes:02d}/{self.ano} ({self.get_estado_display()})'


class ConceptoNoImponible(models.Model):
    nombre = models.CharField(max_length=100, unique=True)
    descripcion = models.TextField(blank=True, null=True)

    def __str__(self):
        return self.nombre
    
class IndicadorEconomico(models.Model):
    # Período
    mes = models.PositiveIntegerField()
    ano = models.PositiveIntegerField()

    # Valores base
    uf = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Valor UF ($)")
    utm = models.PositiveIntegerField(verbose_name="Valor UTM ($)")
    sueldo_minimo = models.PositiveIntegerField(verbose_name="Sueldo Mínimo ($)")

    # Topes Imponibles (editables en UF y calculados en $)
    tope_imponible_afp_uf = models.DecimalField(max_digits=5, decimal_places=1, default=81.6, verbose_name="Tope Imponible AFP (UF)")
    tope_imponible_afp_pesos = models.PositiveIntegerField(verbose_name="Tope Imponible AFP ($)")
    
    tope_imponible_cesantia_uf = models.DecimalField(max_digits=5, decimal_places=1, default=122.6, verbose_name="Tope Imponible Seguro Cesantía (UF)")
    tope_imponible_cesantia_pesos = models.PositiveIntegerField(verbose_name="Tope Imponible Seguro Cesantía ($)")

    # Tasas
    tasa_sis = models.DecimalField(max_digits=4, decimal_places=2, verbose_name="Tasa SIS (%)")

    # Tasas Históricas de AFP (para cálculo inmutable)
    tasa_afp_capital = models.DecimalField(max_digits=5, decimal_places=2, default=11.44)
    tasa_afp_cuprum = models.DecimalField(max_digits=5, decimal_places=2, default=11.44)
    tasa_afp_habitat = models.DecimalField(max_digits=5, decimal_places=2, default=11.27)
    tasa_afp_modelo = models.DecimalField(max_digits=5, decimal_places=2, default=10.58)
    tasa_afp_planvital = models.DecimalField(max_digits=5, decimal_places=2, default=11.16)
    tasa_afp_provida = models.DecimalField(max_digits=5, decimal_places=2, default=11.45)
    tasa_afp_uno = models.DecimalField(max_digits=5, decimal_places=2, default=10.69)
    # Asignación Familiar
    asig_familiar_tramo_a_monto = models.PositiveIntegerField(verbose_name="Monto Tramo A")
    asig_familiar_tramo_a_limite = models.PositiveIntegerField(verbose_name="Límite Ingreso Tramo A ($)")
    asig_familiar_tramo_b_monto = models.PositiveIntegerField(verbose_name="Monto Tramo B")
    asig_familiar_tramo_b_limite = models.PositiveIntegerField(verbose_name="Límite Ingreso Tramo B ($)")
    asig_familiar_tramo_c_monto = models.PositiveIntegerField(verbose_name="Monto Tramo C")
    asig_familiar_tramo_c_limite = models.PositiveIntegerField(verbose_name="Límite Ingreso Tramo C ($)")

    class Meta:
        # Evita que se dupliquen períodos y ordena por fecha descendente
        unique_together = ('mes', 'ano')
        ordering = ['-ano', '-mes']

    def __str__(self):
        return f"Indicadores para {self.mes}/{self.ano}"
    
# SECCION: Control de Cobranza Mensual
class RegistroCobro(models.Model):
    empresa = models.ForeignKey('core.Empresa', on_delete=models.CASCADE, related_name='cobros')
    mes = models.PositiveIntegerField()
    ano = models.PositiveIntegerField()
    
    monto_uf = models.DecimalField(max_digits=10, decimal_places=2)
    valor_uf_aplicado = models.DecimalField(max_digits=10, decimal_places=2)
    total_pesos = models.PositiveIntegerField(editable=False)

    pagado = models.BooleanField(default=False)
    nro_bh_emitida = models.CharField(max_length=50, blank=True, verbose_name="N° Boleta")
    fecha_pago = models.DateField(null=True, blank=True)

    class Meta:
        unique_together = ('empresa', 'mes', 'ano')

    def save(self, *args, **kwargs):
        self.total_pesos = round(self.monto_uf * self.valor_uf_aplicado)
        super().save(*args, **kwargs)

class NovedadMensual(models.Model):
    """
    Registra la asistencia, licencias y horas extras de un trabajador en un mes específico.
    Es el paso previo y obligatorio antes de calcular su liquidación.
    """
    TIPO_LICENCIA_CHOICES = [
        ('NINGUNA', 'Sin licencia'),
        ('COMUN', 'Licencia común'),
        ('MEDICA', 'Licencia médica'),
        ('MATERNAL', 'Licencia maternal/paternal'),
    ]
    trabajador = models.ForeignKey(Trabajador, on_delete=models.CASCADE, related_name='novedades')
    mes = models.IntegerField(validators=[MinValueValidator(1), MaxValueValidator(12)])
    ano = models.IntegerField()
    
    # Asistencia (En Chile el mes comercial siempre es de 30 días para cálculo base)
    dias_trabajados = models.IntegerField(default=30) 
    dias_licencia = models.IntegerField(default=0)
    dias_ausencia = models.IntegerField(default=0)
    tipo_licencia = models.CharField(max_length=10, choices=TIPO_LICENCIA_CHOICES, default='NINGUNA')
    folio_licencia = models.CharField(max_length=50, blank=True, default='', verbose_name='Folio licencia')
    
    # Horas Extras
    horas_extras_50 = models.IntegerField(default=0, help_text="Horas extras normales (50%)")
    horas_extras_100 = models.IntegerField(default=0, help_text="Horas extras domingos/festivos (100%)")
    
    # Bonos o Descuentos excepcionales (que NO están en el contrato regular)
    bono_esporadico = models.IntegerField(default=0, help_text="Bonos por única vez en este mes ($)")
    descuento_esporadico = models.IntegerField(default=0, help_text="Descuentos por única vez en este mes ($)")
    
    # Campo flexible para guardar las bases de cálculo de los Conceptos Variables
    datos_variables = models.JSONField(default=dict, blank=True, help_text="Almacena bases de cálculo, ej: {'1': 1000000}")

    class Meta:
        # Un trabajador solo puede tener un registro de novedades por mes y año
        unique_together = ('trabajador', 'mes', 'ano')
        verbose_name = "Novedad Mensual"
        verbose_name_plural = "Novedades Mensuales"

    def __str__(self):
        return f"Novedades {self.trabajador.nombres} {self.trabajador.apellido_paterno} - {self.mes}/{self.ano}"
    
    def save(self, *args, **kwargs):
        # Auto-cálculo: Los días trabajados siempre son 30 menos las ausencias y licencias.
        self.dias_trabajados = 30 - self.dias_ausencia - self.dias_licencia
        if self.dias_trabajados < 0:
            self.dias_trabajados = 0
        if self.dias_licencia <= 0:
            self.tipo_licencia = 'NINGUNA'
            self.folio_licencia = ''
        elif self.tipo_licencia == 'NINGUNA':
            self.tipo_licencia = 'COMUN'
        super().save(*args, **kwargs)


class ConfiguracionCentralizacionRRHH(models.Model):
    """Cuentas del plan contable para centralizar remuneraciones (guardadas por empresa)."""
    empresa = models.OneToOneField(
        'core.Empresa', on_delete=models.CASCADE, related_name='config_centralizacion_rrhh',
    )
    cuenta_gasto = models.ForeignKey(
        'contabilidad.CuentaContable', on_delete=models.PROTECT,
        related_name='+', verbose_name='Gasto remuneraciones',
    )
    cuenta_sueldos_por_pagar = models.ForeignKey(
        'contabilidad.CuentaContable', on_delete=models.PROTECT,
        related_name='+', verbose_name='Sueldos por pagar',
    )
    cuenta_previred_por_pagar = models.ForeignKey(
        'contabilidad.CuentaContable', on_delete=models.PROTECT,
        related_name='+', verbose_name='Previred por pagar',
        help_text='Todo lo que se declara y paga en Previred: AFP, salud, cesantía, SIS y AFC empleador.',
    )
    cuenta_impuesto_unico_por_pagar = models.ForeignKey(
        'contabilidad.CuentaContable', on_delete=models.PROTECT,
        related_name='+', verbose_name='Impuesto único por pagar (SII)',
    )
    cuenta_otros_descuentos = models.ForeignKey(
        'contabilidad.CuentaContable', on_delete=models.PROTECT,
        related_name='+', verbose_name='Otros descuentos al personal',
        help_text='Préstamos, sindicato y descuentos varios descontados del líquido.',
    )

    class Meta:
        verbose_name = 'Configuración centralización RR.HH.'
        verbose_name_plural = 'Configuraciones centralización RR.HH.'

    def __str__(self):
        return f'Centralización RR.HH. — {self.empresa.razon_social}'