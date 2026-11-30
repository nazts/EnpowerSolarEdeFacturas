"""PDF de la Solicitud de Cotización, sobre la plantilla «PIE DE PÁGINA.pdf».

Sigue el diseño de referencia: título y subtítulo alineados a la derecha (para
respetar el logo), bloque de folio a la izquierda, datos de la empresa a la
derecha, y la tabla Ítem / ID / Descripción / Unidad / Cant. con las filas pares
en un tono translúcido para que la marca de agua de la plantilla se vea debajo.
Tipografía de marca (Archivo) y verde de marca en vez de Helvetica/#223828.
"""
from __future__ import annotations

import io

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from . import config
from .cotizacion_pdf import MARGEN, TENUE, VERDE, _fecha, _registrar_fuentes

# tono translúcido de las filas pares: deja ver la marca de agua debajo
FILA_PAR = colors.Color(0.92, 0.90, 0.85, alpha=0.45)
GRIS_LINEA = colors.HexColor("#CCCCCC")
Y_PIE = 105                 # por debajo empieza el pie de la plantilla


def _encabezado(c: canvas.Canvas, s: dict, width: float, height: float) -> None:
    c.setFont("Archivo-Semi", 14)
    c.setFillColor(VERDE)
    c.drawRightString(width - 45, height - 65, "SOLICITUD DE COTIZACIÓN")
    c.setFont("Archivo", 9)
    c.setFillColor(TENUE)
    c.drawRightString(width - 45, height - 80, "DEPARTAMENTO DE COMPRAS")

    y_info = height - 175
    # folio (izquierda)
    c.setFont("Archivo-Semi", 8.5)
    c.setFillColor(TENUE)
    c.drawString(MARGEN, y_info, "N.º Solicitud:")
    c.drawString(MARGEN, y_info - 16, "Fecha:")
    c.drawString(MARGEN, y_info - 32, "Moneda:")
    c.setFont("Archivo", 8.5)
    c.setFillColor(colors.black)
    c.drawString(125, y_info, s.get("numero") or "—")
    c.drawString(125, y_info - 16, _fecha(s.get("fecha")))
    c.drawString(125, y_info - 32, s.get("moneda") or "RD$")

    # datos de la empresa (derecha)
    x_lbl, x_val = 300, 370
    datos = [("Empresa:", s.get("empresa")), ("RNC:", s.get("rnc")),
             ("Solicitado por:", s.get("solicitado_por")), ("Correo:", s.get("correo")),
             ("Dirección:", s.get("direccion"))]
    for i, (etq, val) in enumerate(datos):
        yy = y_info - 16 * i
        c.setFont("Archivo-Semi", 8.5)
        c.setFillColor(TENUE)
        c.drawString(x_lbl, yy, etq)
        c.setFont("Archivo", 8.5)
        c.setFillColor(colors.black)
        c.drawString(x_val, yy, val or "—")


def _tabla(items: list[dict], width: float) -> Table:
    from xml.sax.saxutils import escape

    estilo_desc = ParagraphStyle("sd", fontName="Archivo", fontSize=8, leading=10.5)
    filas = [["Ítem", "ID", "Descripción del material o equipo", "Unidad", "Cant."]]
    for n, it in enumerate(items, 1):
        filas.append([str(n), str(it.get("material_id") or ""),
                      Paragraph(escape(it.get("descripcion") or "—"), estilo_desc),
                      it.get("unidad") or "Unidad", _num(it.get("cantidad"))])
    col_widths = [35, 35, width - 280, 65, 45]
    tabla = Table(filas, colWidths=col_widths, repeatRows=1)
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), VERDE),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Archivo-Semi"),
        ("FONTSIZE", (0, 0), (-1, 0), 8.5),
        ("FONTNAME", (0, 1), (-1, -1), "Archivo"),
        ("FONTSIZE", (0, 1), (-1, -1), 8),
        ("ALIGN", (4, 0), (4, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, FILA_PAR]),
        ("LINEBELOW", (0, 1), (-1, -1), 0.5, GRIS_LINEA),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return tabla


def generar(s: dict) -> bytes:
    _registrar_fuentes()
    ruta = str(config.PLANTILLA_COTIZACION)
    plantilla = PdfReader(ruta)
    base = plantilla.pages[0]
    width = float(base.mediabox.width)
    height = float(base.mediabox.height)

    items = s.get("items") or []
    tabla = _tabla(items, width)
    y_tabla_titulo = height - 275
    y_tabla_fin = y_tabla_titulo - 8

    capas: list[tuple[canvas.Canvas, io.BytesIO]] = []

    def nueva() -> canvas.Canvas:
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(width, height))
        capas.append((c, buf))
        return c

    capa = nueva()
    _encabezado(capa, s, width, height)
    capa.setFont("Archivo-Semi", 9.5)
    capa.setFillColor(VERDE)
    capa.drawString(MARGEN, y_tabla_titulo, "DETALLE DE MATERIALES O EQUIPOS SOLICITADOS")

    resto = tabla
    y = y_tabla_fin
    while True:
        alto_total = resto.wrapOn(capa, width - 2 * MARGEN, y - Y_PIE)[1]
        if alto_total <= y - Y_PIE:
            resto.drawOn(capa, MARGEN, y - alto_total)
            break
        partes = resto.split(width - 2 * MARGEN, y - Y_PIE)
        if not partes:
            # ni una fila entra en esta hoja: se pasa a una página nueva
            capa.showPage()
            capa = nueva()
            y = height - 130
            continue
        parte = partes[0]
        resto = partes[1] if len(partes) > 1 else None
        alto_parte = parte.wrapOn(capa, width - 2 * MARGEN, y - Y_PIE)[1]
        parte.drawOn(capa, MARGEN, y - alto_parte)
        if resto is None:
            break
        capa.showPage()
        capa = nueva()
        y = height - 130      # debajo del logo en las hojas que continúan

    capa.showPage()
    for c, _b in capas:
        c.save()

    escritor = PdfWriter()
    for _c, buf in capas:
        buf.seek(0)
        escritor.append(plantilla)
        escritor.pages[-1].merge_page(PdfReader(buf).pages[0])
    salida = io.BytesIO()
    escritor.write(salida)
    return salida.getvalue()


def _num(v) -> str:
    import math

    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return "—"
    if not math.isfinite(n):
        return "—"
    return f"{n:,.2f}".rstrip("0").rstrip(".") if n != int(n) else f"{int(n):,}"
