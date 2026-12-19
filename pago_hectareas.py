"""
Pago por hectárea a un empleado.

El empleado cobra un PORCENTAJE del precio que la empresa cobra por hectárea
y se le pueden descontar roturas u otros motivos:

    total facturado  = hectáreas x precio por hectárea
    le corresponde   = total facturado x porcentaje
    a pagar          = le corresponde - descuentos

Ejemplo: 352 ha x $ 135.000 = $ 47.520.000; al 4 % le corresponden
$ 1.900.800.

No usa Streamlit ni la base de datos.
"""

import io
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

try:
    from comprobante_oficial import LINEAS_EMPRESA
except Exception:
    LINEAS_EMPRESA = []

VERDE = colors.HexColor("#2E7D32")
VERDE_OSCURO = colors.HexColor("#1E4620")
VERDE_CLARO = colors.HexColor("#E8F5E9")
ROJO = colors.HexColor("#C62828")
ROJO_CLARO = colors.HexColor("#FFEBEE")
AZUL = colors.HexColor("#1565C0")
AZUL_CLARO = colors.HexColor("#E3F2FD")
GRIS = colors.HexColor("#616161")
GRIS_CLARO = colors.HexColor("#F5F5F5")
GRIS_LINEA = colors.HexColor("#BDBDBD")

ANCHO = A4[0] - 30 * mm


# ----------------------------------------------------------
# Formato
# ----------------------------------------------------------

def fmt_ars(valor, decimales=2):
    """1234567.5 -> $ 1.234.567,50"""

    try:
        v = float(valor)
    except (TypeError, ValueError):
        return "-"

    texto = f"{abs(v):,.{decimales}f}"
    texto = texto.replace(",", "X").replace(".", ",").replace("X", ".")

    return f"-$ {texto}" if v < 0 else f"$ {texto}"


def fmt_num(valor, decimales=2):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return "-"

    texto = f"{v:,.{decimales}f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


# ----------------------------------------------------------
# Cálculo
# ----------------------------------------------------------

def calcular_pago_hectareas(hectareas, precio_ha, porcentaje, descuentos=None):
    """
    descuentos: lista de {"concepto": str, "monto": float}
    Devuelve un diccionario con todos los importes redondeados a 2 decimales.
    """

    hectareas = float(hectareas or 0)
    precio_ha = float(precio_ha or 0)
    porcentaje = float(porcentaje or 0)

    total_facturado = round(hectareas * precio_ha, 2)
    parte_empleado = round(total_facturado * porcentaje / 100.0, 2)

    total_descuentos = round(
        sum(float(d.get("monto") or 0) for d in (descuentos or [])), 2
    )

    neto = round(parte_empleado - total_descuentos, 2)

    return {
        "hectareas": hectareas,
        "precio_ha": precio_ha,
        "porcentaje": porcentaje,
        "total_facturado": total_facturado,
        "parte_empleado": parte_empleado,
        "total_descuentos": total_descuentos,
        "neto": neto,
    }


def texto_descuentos(descuentos):
    """'Rotura de cuchilla $ 50.000,00; Cubierta $ 25.000,00' (para el concepto)."""

    return "; ".join(
        f"{str(d.get('concepto', '')).strip()} {fmt_ars(d.get('monto'))}"
        for d in (descuentos or [])
    )


def montos_de_pago(neto, estado, monto_pagado=0.0):
    """Devuelve (pagado, saldo pendiente) según el estado del pago."""

    neto = round(float(neto or 0), 2)

    if estado == "Pagado":
        return neto, 0.0

    if estado == "Pago parcial":
        pagado = round(min(max(float(monto_pagado or 0), 0.0), neto), 2)
        return pagado, round(neto - pagado, 2)

    return 0.0, neto


# ----------------------------------------------------------
# PDF
# ----------------------------------------------------------

def _estilos():
    return {
        "normal": ParagraphStyle(
            "normal", fontName="Helvetica", fontSize=10, leading=13),
        "chico": ParagraphStyle(
            "chico", fontName="Helvetica", fontSize=8, leading=10,
            textColor=GRIS),
        "titulo": ParagraphStyle(
            "titulo", fontName="Helvetica-Bold", fontSize=18, leading=22,
            textColor=colors.white),
        "sub": ParagraphStyle(
            "sub", fontName="Helvetica", fontSize=11, leading=14,
            textColor=colors.white),
        "seccion": ParagraphStyle(
            "seccion", fontName="Helvetica-Bold", fontSize=10.5, leading=13,
            textColor=colors.white),
        "celda": ParagraphStyle(
            "celda", fontName="Helvetica", fontSize=10, leading=12.5),
        "celda_der": ParagraphStyle(
            "celda_der", fontName="Helvetica", fontSize=10, leading=12.5,
            alignment=TA_RIGHT),
        "total_t": ParagraphStyle(
            "total_t", fontName="Helvetica-Bold", fontSize=11, leading=14,
            textColor=AZUL, alignment=TA_CENTER),
        "total_v": ParagraphStyle(
            "total_v", fontName="Helvetica-Bold", fontSize=22, leading=26,
            textColor=AZUL, alignment=TA_CENTER),
        "firma": ParagraphStyle(
            "firma", fontName="Helvetica", fontSize=9, leading=11,
            alignment=TA_CENTER, textColor=GRIS),
    }


def _seccion(texto, color, est):
    t = Table([[Paragraph(escape(texto), est["seccion"])]], colWidths=[ANCHO])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), color),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


def _pie(canvas, doc):

    canvas.saveState()

    canvas.setStrokeColor(GRIS_LINEA)
    canvas.setLineWidth(0.5)
    canvas.line(15 * mm, 14 * mm, A4[0] - 15 * mm, 14 * mm)

    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(GRIS)

    y = 10.5 * mm
    for linea in LINEAS_EMPRESA[:2]:
        canvas.drawString(15 * mm, y, linea)
        y -= 3.4 * mm

    canvas.drawRightString(A4[0] - 15 * mm, 10.5 * mm, f"Página {doc.page}")

    canvas.restoreState()


def generar_pdf_pago_hectareas(
    id_pago,
    empleado,
    campana,
    lote,
    periodo,
    calculo,
    descuentos,
    estado,
    monto_pagado,
    saldo_pendiente,
    observaciones="",
    fecha_emision=None,
    nombre_empresa="D&A CANDELERO AGRO",
):
    """Devuelve los bytes del PDF de la liquidación (A4)."""

    est = _estilos()
    fecha_emision = fecha_emision or datetime.now()

    buffer = io.BytesIO()

    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=14 * mm, bottomMargin=20 * mm,
        title=f"Liquidación por hectáreas N° {id_pago}",
        author=nombre_empresa,
    )

    story = []

    # --- Encabezado ---
    cab = Table(
        [[Paragraph(escape(nombre_empresa), est["titulo"])],
         [Paragraph(
             f"Liquidación por hectáreas N° {escape(str(id_pago))}",
             est["sub"])]],
        colWidths=[ANCHO],
    )
    cab.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), VERDE_OSCURO),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (0, 0), 11),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 11),
    ]))
    story += [cab, Spacer(1, 6 * mm)]

    # --- Datos ---
    def fila_dato(etiqueta, valor):
        return [
            Paragraph(f"<b>{escape(etiqueta)}</b>", est["celda"]),
            Paragraph(escape(str(valor or "-")), est["celda"]),
        ]

    datos = Table([
        fila_dato("Empleado", empleado),
        fila_dato("Campaña", campana),
        fila_dato("Lote", lote),
        fila_dato("Fecha del trabajo", periodo),
        fila_dato("Fecha de emisión", fecha_emision.strftime("%d/%m/%Y")),
    ], colWidths=[ANCHO * 0.30, ANCHO * 0.70])
    datos.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, GRIS_LINEA),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story += [
        _seccion("DATOS", VERDE_OSCURO, est), Spacer(1, 2 * mm),
        datos, Spacer(1, 5 * mm),
    ]

    # --- Cálculo ---
    def fila_calc(etiqueta, valor, negrita=False):
        t = f"<b>{escape(etiqueta)}</b>" if negrita else escape(etiqueta)
        v = f"<b>{escape(valor)}</b>" if negrita else escape(valor)
        return [Paragraph(t, est["celda"]), Paragraph(v, est["celda_der"])]

    calc = Table([
        fila_calc("Hectáreas trabajadas", f"{fmt_num(calculo['hectareas'])} ha"),
        fila_calc("Precio que cobra la empresa por hectárea",
                  fmt_ars(calculo["precio_ha"])),
        fila_calc("Total facturado (hectáreas x precio)",
                  fmt_ars(calculo["total_facturado"]), True),
        fila_calc("Porcentaje que le corresponde al empleado",
                  f"{fmt_num(calculo['porcentaje'])} %"),
        fila_calc("Le corresponde",
                  fmt_ars(calculo["parte_empleado"]), True),
    ], colWidths=[ANCHO * 0.68, ANCHO * 0.32])
    calc.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, GRIS_LINEA),
        ("BACKGROUND", (0, 4), (-1, 4), VERDE_CLARO),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story += [
        _seccion("CÁLCULO", VERDE, est), Spacer(1, 2 * mm),
        calc, Spacer(1, 5 * mm),
    ]

    # --- Descuentos ---
    if descuentos:
        filas = [[
            Paragraph("<b>Motivo</b>", est["celda"]),
            Paragraph("<b>Monto</b>", est["celda_der"]),
        ]]
        for d in descuentos:
            filas.append([
                Paragraph(escape(str(d.get("concepto", ""))), est["celda"]),
                Paragraph(fmt_ars(d.get("monto")), est["celda_der"]),
            ])
        filas.append([
            Paragraph("<b>Total descuentos</b>", est["celda"]),
            Paragraph(f"<b>{fmt_ars(calculo['total_descuentos'])}</b>",
                      est["celda_der"]),
        ])
        n = len(filas) - 1
        tdesc = Table(filas, colWidths=[ANCHO * 0.68, ANCHO * 0.32],
                      repeatRows=1)
        tdesc.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), ROJO_CLARO),
            ("BACKGROUND", (0, n), (-1, n), ROJO_CLARO),
            ("LINEBELOW", (0, 0), (-1, -1), 0.3, GRIS_LINEA),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        bloque = [tdesc]
    else:
        bloque = [Paragraph("Sin descuentos.", est["normal"])]

    story += [
        _seccion("DESCUENTOS", ROJO, est), Spacer(1, 2 * mm),
        *bloque, Spacer(1, 6 * mm),
    ]

    # --- Total a pagar ---
    total = Table(
        [[Paragraph("TOTAL A PAGAR", est["total_t"])],
         [Paragraph(escape(fmt_ars(calculo["neto"])), est["total_v"])]],
        colWidths=[ANCHO],
    )
    total.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), AZUL_CLARO),
        ("BOX", (0, 0), (-1, -1), 1.5, AZUL),
        ("TOPPADDING", (0, 0), (0, 0), 7),
        ("BOTTOMPADDING", (0, 1), (0, 1), 8),
    ]))
    story += [total, Spacer(1, 4 * mm)]

    # --- Estado del pago ---
    estado_tabla = Table([[
        Paragraph(f"<b>Estado:</b> {escape(str(estado))}", est["celda"]),
        Paragraph(f"<b>Pagado:</b> {fmt_ars(monto_pagado)}", est["celda"]),
        Paragraph(f"<b>Saldo pendiente:</b> {fmt_ars(saldo_pendiente)}",
                  est["celda"]),
    ]], colWidths=[ANCHO * 0.30, ANCHO * 0.34, ANCHO * 0.36])
    estado_tabla.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, GRIS_LINEA),
        ("BACKGROUND", (0, 0), (-1, -1), GRIS_CLARO),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(estado_tabla)

    if observaciones:
        story += [
            Spacer(1, 3 * mm),
            Paragraph(f"<b>Observaciones:</b> {escape(observaciones)}",
                      est["normal"]),
        ]

    # --- Firmas ---
    firmas = Table([
        ["", ""],
        [Paragraph("Firma del empleado", est["firma"]),
         Paragraph(f"Por {escape(nombre_empresa.title())}", est["firma"])],
    ], colWidths=[ANCHO * 0.5, ANCHO * 0.5], rowHeights=[22 * mm, None])
    firmas.setStyle(TableStyle([
        ("LINEABOVE", (0, 1), (0, 1), 0.6, colors.black),
        ("LINEABOVE", (1, 1), (1, 1), 0.6, colors.black),
        ("LEFTPADDING", (0, 0), (-1, -1), 18),
        ("RIGHTPADDING", (0, 0), (-1, -1), 18),
    ]))
    story += [Spacer(1, 4 * mm), KeepTogether([firmas])]

    doc.build(story, onFirstPage=_pie, onLaterPages=_pie)

    return buffer.getvalue()
