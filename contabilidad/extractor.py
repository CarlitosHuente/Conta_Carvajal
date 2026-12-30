import fitz  # PyMuPDF
import re
from datetime import datetime

PIE_F29 = {
    '91': 'Total a pagar dentro del plazo legal',
    '92': 'Más IPC',
    '93': 'Más intereses y multas',
    '795': 'Condonación',
    '94': 'Total a pagar con recargo',
}


def _datos_presentacion(pie):
    """Tipo de declaración, banco, medio de pago y fecha que el SII imprime al final."""
    datos = {'tipo_declaracion': '', 'banco': '', 'medio_pago': '', 'fecha_presentacion': None}
    bloque = re.search(r'Fecha de Presentaci[oó]n\s*\n(.*?)(\d{2}/\d{2}/\d{4})', pie, re.DOTALL)
    if not bloque:
        return datos
    try:
        datos['fecha_presentacion'] = datetime.strptime(bloque.group(2), '%d/%m/%Y').date()
    except ValueError:
        return datos
    # Los números sueltos son folios corregidos, no el banco.
    lineas = [l.strip() for l in bloque.group(1).splitlines() if re.search(r'[^\W\d]', l)]
    if lineas:
        datos['tipo_declaracion'] = lineas[0][:40]
    if len(lineas) == 3:
        datos['banco'], datos['medio_pago'] = lineas[1][:60], lineas[2][:30]
    return datos


def extraer_datos_f29(ruta_pdf):
    """
    Abre un PDF del SII, extrae su texto y busca el RUT, Folio y Códigos.
    Retorna un diccionario con los datos listos para comparar.
    """
    # 1. Abrimos el documento PDF
    doc = fitz.open(ruta_pdf)
    texto_completo = ""
    
    # Leemos todas las páginas (el F29 suele ser 1, pero por si acaso)
    for pagina in doc:
        texto_completo += pagina.get_text("text") + "\n"
        
    doc.close()

    datos = {
        "rut": None,
        "folio": None,
        "mes": None,
        "ano": None,
        "codigos": {},
        "glosas": {}  # Guardaremos los nombres de los códigos para autocompletar
    }

    # 2. Rescatar el RUT (Regla: después de [03])
    # Usamos (?:\[03\]|03) por si PyMuPDF omite los corchetes al leer
    match_rut = re.search(r'(?:\[03\]|03)\s*([\d\.]+-[0-9Kk])', texto_completo)
    if match_rut:
        datos["rut"] = match_rut.group(1).replace(".", "").upper()

    # 3. Rescatar el Folio (Regla: después de [07])
    match_folio = re.search(r'(?:\[07\]|07)\s*(\d+)', texto_completo)
    if match_folio:
        datos["folio"] = match_folio.group(1)

    # 4. Rescatar el Período (Regla: después de [15])
    match_periodo = re.search(r'(?:\[15\]|15)\s*(\d{4})(\d{2})', texto_completo)
    if match_periodo:
        datos["ano"] = int(match_periodo.group(1))
        datos["mes"] = int(match_periodo.group(2))

    # 5. Delimitar la zona útil (Regla: Empezar a capturar después de "Glosa" o "Valor")
    match_inicio = re.search(r'\b(?:Glosa|Valor)\b', texto_completo, re.IGNORECASE)
    if match_inicio:
        texto_util = texto_completo[match_inicio.end():]
    else:
        texto_util = texto_completo

    # El pie del formulario se lee aparte: ahí hay números que no son montos
    # (% de condonación, número de resolución).
    texto_util, _, pie = texto_util.partition('TOTAL A PAGAR DENTRO DEL PLAZO')

    # 6. Rescatar Códigos, Glosas y Valores
    # Al anclar la expresión al final de la línea ($) y quitar el ".*", obligamos a que 
    # el valor sea el ÚLTIMO dato. Así ignorará los números que estén dentro de la glosa.
    patron_codigos = re.finditer(r'^(\d{2,4})\s+(.+?)\s+((?:\d{1,3}(?:\.\d{3})*|\d+))(?:\s*\+)?\s*$', texto_util, re.MULTILINE)
    
    for match in patron_codigos:
        codigo = match.group(1)
        glosa = match.group(2).strip()
        valor_str = match.group(3).replace(".", "")
        
        try:
            valor_int = int(valor_str)
            
            # Regla de Término y Excepción: El Código 91 SIEMPRE se guarda (incluso si es 0)
            if codigo == "91" or codigo == "091":
                datos["codigos"]["91"] = valor_int
                datos["glosas"]["91"] = glosa
                break

            # Regla: Si el monto es 0 o menor, no lo incluimos
            if valor_int <= 0:
                continue
                
            datos["codigos"][codigo] = valor_int
            datos["glosas"][codigo] = glosa
        except ValueError:
            continue # Si no es un número válido, lo saltamos
            
    # 7. Totales del pie. Un casillero vacío no trae monto y se omite.
    if pie:
        for codigo, glosa in PIE_F29.items():
            monto = re.search(rf'^\s*{codigo}\s*\n\s*(\d{{1,3}}(?:\.\d{{3}})*|\d+)\s*\n\s*[+=-]', pie, re.MULTILINE)
            valor = int(monto.group(1).replace('.', '')) if monto else 0
            if valor or codigo == '91':
                datos['codigos'][codigo] = valor
                datos['glosas'][codigo] = glosa
        datos.update(_datos_presentacion(pie))
    elif '91' not in datos['codigos']:
        # Formato antiguo o desconocido: última aparición del 91 seguida de un monto.
        matches_91 = re.findall(r'\b(?:91|091)\b[^\d]{0,30}?((?:\d{1,3}(?:\.\d{3})*|\d+))', texto_completo)
        if matches_91:
            datos['codigos']['91'] = int(matches_91[-1].replace('.', ''))
            datos['glosas']['91'] = 'Total a Pagar'

    return datos, texto_completo