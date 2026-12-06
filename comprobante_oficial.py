"""
Comprobante oficial de D&A Candelero Agro.

Toma el comprobante de pago tal como lo da el banco (captura de pantalla,
foto o PDF) y lo coloca, SIN modificarlo, en la hoja oficial de la empresa:
A4, comprobante a todo el ancho entre márgenes y, abajo a la derecha, los
datos de la empresa y el logo. Es la misma disposición de la planilla Word.

Para cambiar los datos de la empresa o la leyenda, editar las constantes
de acá abajo. No usa Streamlit ni la base de datos.
"""

import io
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

# ----------------------------------------------------------
# DATOS DE LA EMPRESA (editar acá si cambian)
# ----------------------------------------------------------

NOMBRE_EMPRESA = "D&A Candelero Agro"

LINEAS_EMPRESA = [
    "Localidad: Porteña, Córdoba, Argentina",
    "Dirección: Intendente Pita 953",
    "Autoridades: Daniel Francisco Candelero y Agustín Francisco Candelero",
    "Empresa: D&A Candelero Agro",
]

LEYENDA = "Documento Oficial"

# ----------------------------------------------------------
# MEDIDAS (centímetros, medidas desde el borde de la hoja)
# Sacadas de la planilla Word y del comprobante terminado.
# ----------------------------------------------------------

CM = 72.0 / 2.54
ANCHO_PAG, ALTO_PAG = A4

MARGEN_IZQ = 3.0
MARGEN_DER = 3.0
ANCHO_UTIL = 21.0 - MARGEN_IZQ - MARGEN_DER          # 15 cm

IMAGEN_TOP = 3.28                                     # donde empieza el comprobante
IMAGEN_BASE_MAX = 26.70                               # hasta acá puede llegar

PIE_DER = 18.0                                        # borde derecho del texto
PIE_TAM = 8.0
PIE_TOPS = [27.09, 27.45, 27.76, 28.12]               # una línea cada una

LEYENDA_TAM = 11.0
LEYENDA_TOP = 28.50
LEYENDA_DER = 17.66

LOGO_X = 18.34
LOGO_TOP = 26.96
LOGO_ANCHO = 2.41
LOGO_ALTO = 2.28

# Ajuste entre el borde superior de la línea y su base (proporción del tamaño).
K_BASE = 0.78

CARPETA_ASSETS = Path(__file__).resolve().parent / "assets"
RUTA_LOGO = CARPETA_ASSETS / "logo_dya_candelero.jpg"
RUTA_FUENTE = CARPETA_ASSETS / "Carlito-Regular.ttf"

MAX_LADO_PX = 2600
MAX_BYTES = 25 * 1024 * 1024
EXTENSIONES = ("png", "jpg", "jpeg", "webp", "pdf")


# ----------------------------------------------------------
# Imagen del comprobante
# ----------------------------------------------------------

def _es_pdf(contenido, nombre):
    return contenido[:5] == b"%PDF-" or str(nombre).lower().endswith(".pdf")


def _imagen_desde_pdf(contenido):

    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(contenido)) as pdf:
            if not pdf.pages:
                raise ValueError("El PDF está vacío.")
            return pdf.pages[0].to_image(resolution=200).original.convert("RGB")

    except ValueError:
        raise
    except Exception:
        raise ValueError("No se pudo leer el PDF del comprobante.")


def preparar_imagen(contenido, nombre=""):
    """Devuelve una imagen PIL en RGB, derecha y de tamaño razonable."""

    if not contenido:
        raise ValueError("El archivo está vacío.")

    if len(contenido) > MAX_BYTES:
        raise ValueError("El archivo es demasiado grande (máximo 25 MB).")

    origen_jpeg = False

    if _es_pdf(contenido, nombre):
        img = _imagen_desde_pdf(contenido)
    else:
        try:
            img = Image.open(io.BytesIO(contenido))
            origen_jpeg = img.format == "JPEG"
            img.load()
        except Exception:
            raise ValueError(
                "No se pudo leer la imagen. Subí una captura PNG o JPG, o un PDF."
            )

        img = ImageOps.exif_transpose(img)

        if img.mode in ("RGBA", "LA", "P"):
            fondo = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            fondo.paste(rgba, mask=rgba.split()[-1])
            img = fondo
        else:
            img = img.convert("RGB")

    lado = max(img.size)

    if lado > MAX_LADO_PX:
        escala = MAX_LADO_PX / lado
        img = img.resize(
            (round(img.width * escala), round(img.height * escala)),
            Image.LANCZOS,
        )

    img.origen_jpeg = origen_jpeg

    return img


def _bytes_imagen(img):
    """
    Capturas (PNG) y PDF: PNG sin pérdida. Fotos y JPEG: JPEG de calidad
    muy alta, que pesa mucho menos y se ve igual.
    """

    buf = io.BytesIO()

    if getattr(img, "origen_jpeg", False):
        img.save(buf, "JPEG", quality=95, optimize=True)
    elif img.width * img.height <= 4_000_000:
        img.save(buf, "PNG", optimize=True)
    else:
        img.save(buf, "JPEG", quality=92, optimize=True)

    buf.seek(0)
    return buf


# ----------------------------------------------------------
# Hoja oficial
# ----------------------------------------------------------

_FUENTE = None


def _fuente():
    """Calibri no se puede incluir; Carlito es su equivalente con la misma medida."""

    global _FUENTE

    if _FUENTE is None:
        try:
            pdfmetrics.registerFont(TTFont("Carlito", str(RUTA_FUENTE)))
            _FUENTE = "Carlito"
        except Exception:
            _FUENTE = "Helvetica"

    return _FUENTE


def _linea_derecha(c, texto, tam, top_cm, der_cm):
    base = ALTO_PAG - (top_cm * CM + K_BASE * tam)
    c.setFont(_fuente(), tam)
    c.drawRightString(der_cm * CM, base, texto)


def generar_comprobante_oficial(contenido, nombre_origen=""):
    """
    Devuelve los bytes del PDF oficial (1 página A4).
    Lanza ValueError con un mensaje claro si el archivo no sirve.
    """

    img = preparar_imagen(contenido, nombre_origen)

    # El comprobante ocupa todo el ancho útil; si es muy alto, se achica
    # para no pisar los datos del pie.
    ancho = ANCHO_UTIL * CM
    alto = ancho * img.height / img.width
    alto_max = (IMAGEN_BASE_MAX - IMAGEN_TOP) * CM

    if alto > alto_max:
        alto = alto_max
        ancho = alto * img.width / img.height

    x = MARGEN_IZQ * CM + (ANCHO_UTIL * CM - ancho) / 2.0
    y = ALTO_PAG - IMAGEN_TOP * CM - alto

    buffer = io.BytesIO()

    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle("Comprobante de pago")
    c.setAuthor(NOMBRE_EMPRESA)
    c.setSubject(LEYENDA)

    c.drawImage(ImageReader(_bytes_imagen(img)), x, y, ancho, alto)

    for texto, top in zip(LINEAS_EMPRESA, PIE_TOPS):
        _linea_derecha(c, texto, PIE_TAM, top, PIE_DER)

    _linea_derecha(c, LEYENDA, LEYENDA_TAM, LEYENDA_TOP, LEYENDA_DER)

    if RUTA_LOGO.exists():
        c.drawImage(
            ImageReader(str(RUTA_LOGO)),
            LOGO_X * CM,
            ALTO_PAG - (LOGO_TOP + LOGO_ALTO) * CM,
            LOGO_ANCHO * CM,
            LOGO_ALTO * CM,
        )

    c.showPage()
    c.save()

    return buffer.getvalue()


def vista_previa_png(pdf_bytes, dpi=80):
    """Imagen PNG de la primera página, para mostrar antes de descargar."""

    import pdfplumber

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        img = pdf.pages[0].to_image(resolution=dpi).original.convert("RGB")

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ----------------------------------------------------------
# Nombre del archivo y datos sugeridos
# ----------------------------------------------------------

def nombre_seguro(texto, maximo=40):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = t.encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_")
    return t[:maximo].strip("_")


def nombre_archivo(destinatario="", ahora=None):
    ahora = ahora or datetime.now()
    partes = ["Comprobante", ahora.strftime("%Y-%m-%d")]
    extra = nombre_seguro(destinatario)
    if extra:
        partes.append(extra)
    return "_".join(partes) + ".pdf"


def sugerir_destinatario(contenido, nombre=""):
    """
    Si el comprobante es un PDF con texto, intenta leer el beneficiario para
    sugerir un nombre de archivo. Con capturas de pantalla no lee nada.
    """

    if not _es_pdf(contenido, nombre):
        return ""

    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(contenido)) as pdf:
            texto = pdf.pages[0].extract_text() or ""
    except Exception:
        return ""

    m = re.search(
        r"(?:Nombre\s+Beneficiario|Beneficiario|Destinatario)\s*:?\s*(.+)",
        texto, re.IGNORECASE,
    )

    return m.group(1).strip() if m else ""
