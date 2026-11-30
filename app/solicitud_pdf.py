"""PDF de Solicitud de Cotización — estilo nuevo (barra bicolor, caja DATOS DE LA EMPRESA, tabla con banner).

Sustituye la versión anterior (título centrado + tabla simple) por el diseño con:
  - barra superior bicolor (verde/dorado) y línea divisoria dorada
  - mini-tabla N.º / Fecha / Moneda alineada a la derecha
  - caja "DATOS DE LA EMPRESA" con banda dorada
  - tabla de ítems con banner verde y encabezados de columna, filas pares translúcidas
  - número de página sobre el pie
Se imprime sobre la plantilla PIE DE PÁGINA.pdf (una página limpia por página generada).
"""
from __future__ import annotations

import io

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from . import config
from .cotizacion_pdf import VERDE, _fecha, _registrar_fuentes

# Colores del diseño (dorado ligeramente distinto al de cotización, como en la referencia)
DORADO = colors.HexColor("#B8874A")
BEIGE_CLARO = colors.Color(0.953, 0.922, 0.882, alpha=0.80)   # #F3EBE1 semitransparente
FILA_PAR = colors.Color(0.94, 0.95, 0.94, alpha=0.55)         # deja ver la marca de agua
BORDE_GRIS = colors.HexColor("#CCCCCC")
TEXTO_OSCURO = colors.HexColor("#1A1A1A")

MARGIN_X = 48


def _cantidad(valor) -> str:
    """Formatea la cantidad con dos decimales (p. ej. 24 -> '24.00')."""
    try:
        return f"{float(valor or 0):.2f}"
    except (TypeError, ValueError):
        return "0.00"


def generar(solicitud: dict) -> bytes:
    """Genera el PDF de la solicitud (dict con numero, fecha, items, etc.) y devuelve los bytes."""
    _registrar_fuentes()

    with open(str(config.PLANTILLA_COTIZACION), "rb") as f:
        plantilla_bytes = f.read()

    box = PdfReader(io.BytesIO(plantilla_bytes)).pages[0].mediabox
    width = float(box.width)
    height = float(box.height)
    content_w = width - 2 * MARGIN_X

    datos = {
        "solicitud": solicitud.get("numero") or "—",
        "fecha": _fecha(solicitud.get("fecha")),
        "moneda": solicitud.get("moneda") or "RD$",
        "empresa": solicitud.get("empresa") or config.EMPRESA_NOMBRE,
        "rnc": solicitud.get("rnc") or config.EMPRESA_RNC,
        "solicitado_por": solicitud.get("solicitado_por") or "—",
        "correo": solicitud.get("correo") or "—",
        "direccion": solicitud.get("direccion") or "—",
    }

    # --- Encabezado fijo en todas las páginas ---
    def dibujar_encabezado(can, doc):
        can.saveState()

        # Barra superior bicolor (78% verde, 22% dorado)
        y_bar = height - 48
        bar_h = 8
        w_verde = content_w * 0.78
        w_dorado = content_w * 0.22
        can.setFillColor(VERDE)
        can.rect(MARGIN_X, y_bar, w_verde, bar_h, stroke=0, fill=1)
        can.setFillColor(DORADO)
        can.rect(MARGIN_X + w_verde, y_bar, w_dorado, bar_h, stroke=0, fill=1)

        # Título y subtítulo a la derecha (el logo va arriba a la izquierda)
        can.setFont("Archivo-Semi", 15.5)
        can.setFillColor(VERDE)
        can.drawRightString(width - MARGIN_X, height - 70, "SOLICITUD DE COTIZACIÓN")

        can.setFont("Archivo", 10)
        can.setFillColor(DORADO)
        can.drawRightString(width - MARGIN_X, height - 86, "DEPARTAMENTO DE COMPRAS")

        # Mini-tabla N.º Solicitud / Fecha / Moneda (derecha)
        mini_data = [
            ["N.º Solicitud:", datos["solicitud"]],
            ["Fecha:", datos["fecha"]],
            ["Moneda:", datos["moneda"]],
        ]
        mini = Table(mini_data, colWidths=[72, 112], rowHeights=[18, 18, 18])
        mini.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), 'Archivo-Semi'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('TEXTCOLOR', (0, 0), (-1, -1), TEXTO_OSCURO),
            ('ALIGN', (0, 0), (0, -1), 'RIGHT'),
            ('ALIGN', (1, 0), (1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('BACKGROUND', (1, 0), (1, -1), BEIGE_CLARO),
            ('GRID', (1, 0), (1, -1), 0.5, BORDE_GRIS),
            ('RIGHTPADDING', (0, 0), (0, -1), 6),
        ]))
        mw, mh = mini.wrapOn(can, width, height)
        mini.drawOn(can, width - MARGIN_X - mw, height - 155)

        # Línea divisoria dorada
        y_line = height - 166
        can.setStrokeColor(DORADO)
        can.setLineWidth(1.5)
        can.line(MARGIN_X, y_line, width - MARGIN_X, y_line)

        # Número de página encima del pie
        can.setFont("Archivo", 8)
        can.setFillColor(colors.HexColor("#666666"))
        can.drawRightString(width - MARGIN_X, 90, f"Página {doc.page}")

        can.restoreState()

    packet = io.BytesIO()
    doc = SimpleDocTemplate(
        packet,
        pagesize=(width, height),
        leftMargin=MARGIN_X,
        rightMargin=MARGIN_X,
        topMargin=176,     # debajo de la línea dorada
        bottomMargin=105,  # encima de la onda del pie
    )

    estilo_etiqueta = ParagraphStyle(
        "EtiquetaEmpresa", fontName="Archivo-Semi", fontSize=8.5, leading=10,
        textColor=TEXTO_OSCURO, alignment=TA_LEFT)
    estilo_valor = ParagraphStyle(
        "ValorEmpresa", fontName="Archivo-Semi", fontSize=8.5, leading=10.5,
        textColor=TEXTO_OSCURO, alignment=TA_LEFT)
    estilo_desc = ParagraphStyle(
        "DescItem", fontName="Archivo", fontSize=8.5, leading=10.5,
        textColor=TEXTO_OSCURO, alignment=TA_LEFT)

    elementos = []

    # --- Caja "DATOS DE LA EMPRESA" ---
    datos_empresa_rows = [
        ["DATOS DE LA EMPRESA", ""],
        [Paragraph("Empresa:", estilo_etiqueta), Paragraph(escape(datos["empresa"]), estilo_valor)],
        [Paragraph("RNC:", estilo_etiqueta), Paragraph(escape(datos["rnc"]), estilo_valor)],
        [Paragraph("Solicitado por:", estilo_etiqueta), Paragraph(escape(datos["solicitado_por"]), estilo_valor)],
        [Paragraph("Correo:", estilo_etiqueta), Paragraph(escape(datos["correo"]), estilo_valor)],
        [Paragraph("Dirección Entrega:", estilo_etiqueta), Paragraph(escape(datos["direccion"]), estilo_valor)],
    ]
    tabla_empresa = Table(datos_empresa_rows, colWidths=[95, content_w - 95])
    tabla_empresa.setStyle(TableStyle([
        ('SPAN', (0, 0), (1, 0)),
        ('BACKGROUND', (0, 0), (1, 0), DORADO),
        ('TEXTCOLOR', (0, 0), (1, 0), colors.white),
        ('FONTNAME', (0, 0), (1, 0), 'Archivo-Semi'),
        ('FONTSIZE', (0, 0), (1, 0), 9.5),
        ('ALIGN', (0, 0), (1, 0), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BACKGROUND', (0, 1), (0, -1), BEIGE_CLARO),
        ('GRID', (0, 1), (-1, -1), 0.5, BORDE_GRIS),
        ('BOX', (0, 0), (-1, -1), 0.5, BORDE_GRIS),
        ('TOPPADDING', (0, 0), (-1, 0), 5),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 5),
        ('TOPPADDING', (0, 1), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
    ]))
    elementos.append(tabla_empresa)
    elementos.append(Spacer(1, 14))

    # --- Tabla "DETALLE DE MATERIALES O EQUIPOS SOLICITADOS" ---
    items = solicitud.get("items") or []
    tabla_items_data = [
        ["DETALLE DE MATERIALES O EQUIPOS SOLICITADOS", "", "", "", ""],
        ["Ítem", "ID", "Descripción del Material o Equipo", "Unidad", "Cant."],
    ]
    for i, it in enumerate(items, 1):
        tabla_items_data.append([
            str(i),
            str(it.get("material_id") or ""),
            Paragraph(escape(it.get("descripcion") or ""), estilo_desc),
            escape(it.get("unidad") or ""),
            _cantidad(it.get("cantidad")),
        ])

    col_widths = [32, 48, content_w - 32 - 48 - 65 - 62, 65, 62]
    tabla_items = Table(tabla_items_data, colWidths=col_widths, repeatRows=2)

    estilo_items = [
        # Fila 0: banner superior
        ('SPAN', (0, 0), (-1, 0)),
        ('BACKGROUND', (0, 0), (-1, 0), VERDE),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Archivo-Semi'),
        ('FONTSIZE', (0, 0), (-1, 0), 9.5),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('TOPPADDING', (0, 0), (-1, 0), 5),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 5),
        # Fila 1: encabezados de columna
        ('BACKGROUND', (0, 1), (-1, 1), VERDE),
        ('TEXTCOLOR', (0, 1), (-1, 1), colors.white),
        ('FONTNAME', (0, 1), (-1, 1), 'Archivo-Semi'),
        ('FONTSIZE', (0, 1), (-1, 1), 8.5),
        ('ALIGN', (0, 1), (-1, 1), 'CENTER'),
        ('LINEBEFORE', (1, 1), (-1, 1), 0.5, colors.white),
        ('TOPPADDING', (0, 1), (-1, 1), 6),
        ('BOTTOMPADDING', (0, 1), (-1, 1), 6),
        # Filas de datos
        ('FONTNAME', (0, 2), (-1, -1), 'Archivo'),
        ('FONTSIZE', (0, 2), (-1, -1), 8.5),
        ('TEXTCOLOR', (0, 2), (-1, -1), TEXTO_OSCURO),
        ('ALIGN', (0, 2), (1, -1), 'CENTER'),
        ('ALIGN', (3, 2), (3, -1), 'CENTER'),
        ('ALIGN', (4, 2), (4, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 2), (-1, -1), 0.5, BORDE_GRIS),
        ('TOPPADDING', (0, 2), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 2), (-1, -1), 5),
        ('LEFTPADDING', (0, 2), (-1, -1), 5),
        ('RIGHTPADDING', (0, 2), (-1, -1), 6),
    ]
    for idx in range(2, len(tabla_items_data)):
        if idx % 2 == 1:
            estilo_items.append(('BACKGROUND', (0, idx), (-1, idx), FILA_PAR))
    tabla_items.setStyle(TableStyle(estilo_items))
    elementos.append(tabla_items)

    # Construir contenido en memoria
    doc.build(elementos, onFirstPage=dibujar_encabezado, onLaterPages=dibujar_encabezado)
    packet.seek(0)

    # Superponer cada página sobre una instancia limpia de la plantilla.
    # pypdf 7 exige que la página pertenezca a un writer antes de merge_page.
    overlay_reader = PdfReader(packet)
    writer = PdfWriter()
    for page_overlay in overlay_reader.pages:
        writer.append(PdfReader(io.BytesIO(plantilla_bytes)))
        writer.pages[-1].merge_page(page_overlay)

    salida = io.BytesIO()
    writer.write(salida)
    return salida.getvalue()
