"""
Lector de «Informe de la capa» (PDF del monitor de rendimiento, New Holland).

Saca del PDF: capa, cliente / campo / lote, cultivo, fechas, superficie,
rendimiento medio, total, equipo, duración, centroide, la leyenda por clases
(con sus colores y hectáreas) y la imagen del mapa.

No usa Streamlit ni la base de datos.
"""

import hashlib
import io
import re
from collections import Counter
from datetime import datetime

# Paleta del informe (de menor a mayor rendimiento), por si el PDF no trae
# los colores de la leyenda en un formato que se pueda leer.
PALETA_RESPALDO = [
    "#990000", "#E61950", "#FF0000", "#FF9933", "#FFD7B4", "#FFFF19",
    "#D2F53C", "#51EE5D", "#1A9A29", "#46F0F0", "#0082C8", "#000080",
]

RE_CLASE = re.compile(
    r"([\d.,]+)\s*-\s*([\d.,]+)\s*\(\s*([\d.,]+)\s*ha\s*\)", re.IGNORECASE
)


def numero(texto):
    """'2.63' -> 2.63 | '1.234,5' -> 1234.5 | '1,234.5' -> 1234.5 | None si no sirve."""

    if texto is None:
        return None

    t = str(texto).strip().replace(" ", "")

    if not t:
        return None

    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")
        else:
            t = t.replace(",", "")
    else:
        t = t.replace(",", ".")

    try:
        return float(t)
    except ValueError:
        return None


def _fecha_hora(fecha, hora):
    try:
        return datetime.strptime(f"{fecha} {hora}", "%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return None


def _buscar(lineas, patron):
    rx = re.compile(patron, re.IGNORECASE)
    for linea in lineas:
        m = rx.match(linea)
        if m:
            return m
    return None


def _texto_de(lineas, etiqueta):
    m = _buscar(lineas, rf"^{etiqueta}\s+(.+)$")
    if not m:
        return ""
    valor = m.group(1).strip()
    return "" if valor in ("--", "-") else valor


def _parsear_texto(lineas):

    datos = {}

    # Capa, cliente / campo / lote y fecha del informe
    capa = ""
    for i, l in enumerate(lineas):
        if l.lower() == "informe de la capa" and i + 1 < len(lineas):
            capa = lineas[i + 1]
            break
    datos["capa"] = capa

    cliente = campo = lote = ""
    fecha_informe = None

    m = _buscar(lineas, r"^(.*\|.*?)\s+(\d{2}/\d{2}/\d{4})$")
    if m:
        partes = [p.strip() for p in m.group(1).split("|")]
        fecha_informe = m.group(2)
        if len(partes) >= 3:
            cliente, campo, lote = partes[0], partes[1], " | ".join(partes[2:])
        elif len(partes) == 2:
            campo, lote = partes
        else:
            lote = partes[0]

    datos.update(cliente=cliente, campo=campo, lote=lote,
                 fecha_informe=fecha_informe)

    datos["actividad"] = _texto_de(lineas, "Actividad")
    datos["cultivo"] = _texto_de(lineas, "Cultivo")
    datos["variedad"] = _texto_de(lineas, "Variedad")

    m_ini = _buscar(lineas, r"^Inicio?ar\s+(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2})")
    m_fin = _buscar(lineas, r"^Fin\s+(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2})")
    datos["inicio"] = _fecha_hora(*m_ini.groups()) if m_ini else None
    datos["fin"] = _fecha_hora(*m_fin.groups()) if m_fin else None

    m = _buscar(lineas, r"^[ÁA]rea\s+([\d.,]+)\s*ha")
    datos["area_ha"] = numero(m.group(1)) if m else None

    m = _buscar(lineas, r"^(?:media|promedio)\s+([\d.,]+)\s*(\S+)?")
    datos["media"] = numero(m.group(1)) if m else None
    datos["unidad"] = (m.group(2) or "") if m else ""

    m = _buscar(lineas, r"^Total(?:\s+Rend\.?)?\s+([\d.,]+)\s*(\S+)?")
    datos["total"] = numero(m.group(1)) if m else None

    datos["equipo"] = _texto_de(lineas, "Equipo")
    datos["operario"] = _texto_de(lineas, "Operario")

    m = _buscar(lineas, r"^Duraci[oó]n\s*\(h\)\s+([\d.,]+)")
    datos["duracion_h"] = numero(m.group(1)) if m else None

    m = _buscar(
        lineas, r"^Centroide.*?:\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)"
    )
    datos["lat"] = float(m.group(1)) if m else None
    datos["lon"] = float(m.group(2)) if m else None

    if not datos["unidad"]:
        m = _buscar(lineas, r"^Unids\s+(\S+)")
        datos["unidad"] = m.group(1) if m else ""

    # Leyenda: clases "desde - hasta (x ha)"
    clases = []
    for l in lineas:
        for desde, hasta, ha in RE_CLASE.findall(l):
            d, h, a = numero(desde), numero(hasta), numero(ha)
            if None not in (d, h, a):
                clases.append({"desde": d, "hasta": h, "ha": a})

    clases.sort(key=lambda c: c["desde"])
    datos["leyenda"] = clases

    return datos


def _hex(color):
    if not isinstance(color, (tuple, list)) or len(color) != 3:
        return None
    try:
        return "#%02X%02X%02X" % tuple(
            max(0, min(255, round(float(c) * 255))) for c in color
        )
    except (TypeError, ValueError):
        return None


def _colores_leyenda(pagina, cantidad):
    """Colores reales de las barras de la leyenda, de menor a mayor."""

    if cantidad == 0:
        return []

    barras = []

    for r in pagina.rects:
        if not r.get("fill"):
            continue
        h = _hex(r.get("non_stroking_color"))
        alto = r["bottom"] - r["top"]
        ancho = r["x1"] - r["x0"]
        if h and 11 <= alto <= 17 and ancho >= 1:
            barras.append((round(r["x0"]), r["top"], h))

    if barras:
        columna = Counter(b[0] for b in barras).most_common(1)[0][0]
        barras = [b for b in barras if abs(b[0] - columna) <= 2]

    # Arriba de todo está el rango más alto, abajo el más bajo.
    barras.sort(key=lambda b: -b[1])

    if len(barras) == cantidad:
        return [b[2] for b in barras]

    # Respaldo: paleta estándar repartida entre las clases.
    if cantidad == 1:
        return [PALETA_RESPALDO[0]]

    return [
        PALETA_RESPALDO[round(i * (len(PALETA_RESPALDO) - 1) / (cantidad - 1))]
        for i in range(cantidad)
    ]


def _extraer_mapa(pagina):
    """Devuelve la imagen del mapa (JPEG) o None."""

    candidatas = [
        i for i in pagina.images if i["width"] >= 100 and i["height"] >= 100
    ]

    if not candidatas:
        return None

    mejor = max(candidatas, key=lambda i: i["width"] * i["height"])

    caja = (
        max(mejor["x0"], 0),
        max(mejor["top"], 0),
        min(mejor["x1"], pagina.width),
        min(mejor["bottom"], pagina.height),
    )

    imagen = pagina.crop(caja).to_image(resolution=150).original.convert("RGB")

    buffer = io.BytesIO()
    imagen.save(buffer, "JPEG", quality=88, optimize=True)

    return buffer.getvalue()


def huella_informe(d):
    base = "|".join(str(d.get(k) or "") for k in (
        "capa", "cliente", "campo", "lote", "inicio", "fin", "area_ha", "total",
    )).lower()
    return hashlib.sha1(base.encode("utf-8")).hexdigest()


def leer_informe_capa(contenido):
    """
    Lee un «Informe de la capa» en PDF y devuelve un diccionario.
    Lanza ValueError con un mensaje claro si el PDF no sirve.
    """

    try:
        import pdfplumber

        pdf = pdfplumber.open(io.BytesIO(contenido))
    except Exception:
        raise ValueError("No se pudo abrir el archivo. ¿Es un PDF válido?")

    with pdf:

        if not pdf.pages:
            raise ValueError("El PDF está vacío.")

        pagina = pdf.pages[0]

        texto = pagina.extract_text() or ""
        lineas = [l.strip() for l in texto.splitlines() if l.strip()]

        datos = _parsear_texto(lineas)

        if not datos["leyenda"] and datos["area_ha"] is None:
            raise ValueError(
                "Este PDF no parece un «Informe de la capa» del monitor "
                "de rendimiento."
            )

        colores = _colores_leyenda(pagina, len(datos["leyenda"]))

        for clase, color in zip(datos["leyenda"], colores):
            clase["color"] = color

        try:
            datos["imagen"] = _extraer_mapa(pagina)
        except Exception:
            datos["imagen"] = None

    datos["huella"] = huella_informe(datos)

    return datos


# ----------------------------------------------------------
# Cálculos sobre un informe
# ----------------------------------------------------------

def campana_de(fecha):
    """Campaña agrícola (julio a junio): 26/11/2026 -> '2026/27'."""

    if fecha is None:
        return ""

    if fecha.month >= 7:
        return f"{fecha.year}/{(fecha.year + 1) % 100:02d}"

    return f"{fecha.year - 1}/{fecha.year % 100:02d}"


def productividad(area_ha, total, duracion_h):
    """(ha por hora, toneladas por hora) o None donde no se pueda calcular."""

    if not duracion_h or duracion_h <= 0:
        return None, None

    ha_h = (area_ha / duracion_h) if area_ha else None
    t_h = (total / duracion_h) if total else None

    return ha_h, t_h


def zona_baja(leyenda, media, umbral=0.75):
    """
    Hectáreas cuyo rendimiento (punto medio de la clase) está por debajo
    de `umbral` x la media. Devuelve (ha, porcentaje del lote).
    """

    if not leyenda or not media:
        return 0.0, 0.0

    total = sum(c["ha"] for c in leyenda)
    baja = sum(
        c["ha"] for c in leyenda
        if (c["desde"] + c["hasta"]) / 2.0 < umbral * media
    )

    return baja, (baja / total * 100.0 if total else 0.0)
