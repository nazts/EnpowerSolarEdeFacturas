"""PDF de Inversión y Ganancia sobre la plantilla de la empresa.

Reutiliza EXACTAMENTE el método de `cotizacion_pdf`: el documento se arma en
dos capas y `pypdf` las fusiona.

  capa 1 = reportlab dibuja solo el contenido (KPIs, desglose y partidas)
  capa 2 = la plantilla (logo, marca de agua y pie con los datos de contacto)
           queda de fondo

Ventajas del mismo método:

- la marca (logo, isotipo, pie) se mantiene **idéntica** al archivo del
  diseñador, sin redibujarla;
- si un proyecto tiene muchas partidas, la tabla sigue en otra hoja con la
  misma plantilla;
- el contenido nunca invade el pie porque la tabla se corta en `Y_LIMITE`.

Contenido de cada proyecto, en este orden:

  1. cabecera del proyecto (código, cliente, estado, obra, fecha)
  2. KPIs con monto: precio venta, inversión total, ganancia neta,
     margen, cobrado, por cobrar y flujo de caja
  3. desglose por rubro (solo los rubros que traen monto)
  4. detalle operativo: todas las partidas con sus montos
"""
from __future__ import annotations

import io
from datetime import date
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

from . import config

# Paleta del Manual de Marca 2026 (idéntica a cotizacion_pdf)
VERDE = colors.HexColor("#26412D")
DORADO = colors.HexColor("#BB894C")
CREMA = colors.HexColor("#FAF3E9")
BORDE = colors.HexColor("#BFC8C2")
TEXTO = colors.HexColor("#1F2922")
TENUE = colors.HexColor("#5A665E")
ROJO = colors.HexColor("#A02C2C")

RAIZ_STATIC = Path(__file__).resolve().parent / "static"
FUENTES = RAIZ_STATIC / "fonts" / "pdf"

# Mismo layout que la cotización
MARGEN = 50
Y_TITULO = 610          # debajo del logo (el logo llega hasta ~641)
Y_LIMITE = 100          # no bajar de aquí: empieza el pie de la plantilla
Y_CONTINUA = 620        # hojas 2+: empiezan bajo el logo


def _registrar_fuentes() -> None:
    """Registra Archivo y Genos para reportlab (una sola vez por proceso)."""
    nombres = pdfmetrics.getRegisteredFontNames()
    if "Archivo" not in nombres:
        pdfmetrics.registerFont(TTFont("Archivo", str(FUENTES / "Archivo-Regular.ttf")))
        pdfmetrics.registerFont(TTFont("Archivo-Semi", str(FUENTES / "Archivo-SemiBold.ttf")))
    if "Genos" not in nombres:
        pdfmetrics.registerFont(TTFont("Genos", str(FUENTES / "Genos-Light.ttf")))
        pdfmetrics.registerFont(TTFont("Genos-Semi", str(FUENTES / "Genos-SemiBold.ttf")))


def _dinero(valor, moneda: str = "USD") -> str:
    simbolo = "RD$" if str(moneda).upper() in ("RD$", "DOP") else "US$"
    try:
        return f"{simbolo} {float(valor or 0):,.2f}"
    except (TypeError, ValueError):
        return f"{simbolo} 0.00"


def _pct(valor) -> str:
    try:
        return f"{float(valor or 0) * 100:,.1f}%"
    except (TypeError, ValueError):
        return "0.0%"


def _fecha(valor: str | None) -> str:
    texto = str(valor or "")[:10]
    try:
        anio, mes, dia = texto.split("-")
        return f"{dia}/{mes}/{anio}"
    except ValueError:
        return texto or date.today().strftime("%d/%m/%Y")


def _num(valor, por_defecto: float = 0.0) -> float:
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        return por_defecto


# --------------------------------------------------------------- bloques
def _cabecera(c: canvas.Canvas, p: dict, ancho: float) -> float:
    """Código + datos del proyecto. Devuelve la Y donde empieza el contenido."""
    _registrar_fuentes()
    angosto = ancho - 2 * MARGEN

    c.setFillColor(VERDE)
    c.setFont("Archivo-Semi", 13)
    c.drawString(MARGEN, Y_TITULO, f"{p.get('codigo') or '—'}  ·  Inversión y Ganancia")

    c.setFillColor(TENUE)
    c.setFont("Archivo", 8.5)
    c.drawString(MARGEN, Y_TITULO - 14, "REPORTE FINANCIERO DEL PROYECTO")

    # línea divisoria
    c.setStrokeColor(DORADO)
    c.setLineWidth(1.2)
    c.line(MARGEN, Y_TITULO - 22, MARGEN + angosto, Y_TITULO - 22)

    y = Y_TITULO - 38
    filas = [
        ("Cliente", str(p.get("cliente") or "—")),
        ("Proyecto", str(p.get("proyecto") or "—")),
        ("Estado", str(p.get("estado") or "—")),
        ("Cobro", str(p.get("estado_cobro") or "—")),
    ]
    for etiqueta, valor in filas:
        c.setFillColor(DORADO)
        c.setFont("Archivo-Semi", 7.5)
        c.drawString(MARGEN, y, etiqueta.upper())
        c.setFillColor(TEXTO)
        c.setFont("Archivo", 9.5)
        lineas = simpleSplit(valor, "Archivo", 9.5, angosto - 90)[:1] or ["—"]
        c.drawString(MARGEN + 78, y, lineas[0])
        y -= 14
    return y - 6


def _kpis(c: canvas.Canvas, p: dict, y: float, ancho: float) -> float:
    """Tarjetas con los montos principales. Devuelve la Y siguiente."""
    _registrar_fuentes()
    angosto = ancho - 2 * MARGEN
    venta = _num(p.get("precio_venta"))
    inv = _num(p.get("inversion_usd"))
    gan = _num(p.get("ganancia"))
    cob = _num(p.get("cobrado"))
    por_cobrar = _num(p.get("por_cobrar"))
    flujo = _num(p.get("flujo"))
    margen = _num(p.get("margen"))

    tarjetas = [
        ("Precio venta", _dinero(venta), VERDE),
        ("Inversión total", _dinero(inv), DORADO),
        ("Ganancia neta", _dinero(gan), VERDE if gan >= 0 else ROJO),
        ("Margen", _pct(margen), VERDE if gan >= 0 else ROJO),
        ("Cobrado", _dinero(cob), VERDE),
        ("Por cobrar", _dinero(por_cobrar), TENUE if por_cobrar <= 0 else DORADO),
        ("Flujo de caja", _dinero(flujo), VERDE if flujo >= 0 else ROJO),
    ]

    y_titulo = y
    c.setFillColor(VERDE)
    c.setFont("Archivo-Semi", 9)
    c.drawString(MARGEN, y_titulo, "RESUMEN FINANCIERO")
    y -= 10

    alto = 40
    # 7 tarjetas en una fila si caben; si no, 4 + 3
    cols = 7 if angosto >= 7 * 68 else 4
    gap = 6
    w = (angosto - gap * (cols - 1)) / cols
    for i, (etq, val, col) in enumerate(tarjetas):
        fila = i // cols
        col_idx = i % cols
        x = MARGEN + col_idx * (w + gap)
        y_fila = y - fila * (alto + 6)

        c.setFillColor(CREMA)
        c.setStrokeColor(BORDE)
        c.setLineWidth(0.5)
        c.roundRect(x, y_fila - alto, w, alto, 3, stroke=1, fill=1)

        c.setFillColor(TENUE)
        c.setFont("Archivo", 6.5)
        c.drawString(x + 5, y_fila - 11, etq.upper())

        # el sistema pinta las cifras grandes en Genos Light (.kpi .val)
        texto = val
        tam = 11
        while c.stringWidth(texto, "Genos", tam) > w - 10 and tam > 6:
            tam -= 0.5
        c.setFillColor(col)
        c.setFont("Genos", tam)
        c.drawString(x + 5, y_fila - 27, texto)

    filas = (len(tarjetas) + cols - 1) // cols
    return y - filas * (alto + 6) - 8


def _desglose(c: canvas.Canvas, p: dict, y: float, ancho: float) -> tuple[float, int]:
    """Tabla por rubro, SOLO los rubros que traen monto. Devuelve (y, cuántos)."""
    _registrar_fuentes()
    angosto = ancho - 2 * MARGEN
    por_rubro = p.get("por_rubro") or {}

    from .db import RUBROS_INVERSION
    orden = {r: i for i, r in enumerate(RUBROS_INVERSION)}
    con_monto = [(r, usd, rd) for r, (usd, rd) in por_rubro.items() if _num(usd) != 0]
    con_monto.sort(key=lambda t: orden.get(t[0], 99))

    c.setFillColor(VERDE)
    c.setFont("Archivo-Semi", 9)
    c.drawString(MARGEN, y, "DESGLOSE DEL PROYECTO")
    y -= 6

    if not con_monto:
        c.setFillColor(TENUE)
        c.setFont("Archivo", 8.5)
        c.drawString(MARGEN, y - 10, "Sin partidas con monto registradas.")
        return y - 26, 0

    datos = [["Rubro de inversión", "Total (USD)", "Equivalente (RD$)"]]
    for rubro, usd, rd in con_monto:
        datos.append([rubro, _dinero(usd), _dinero(rd, "RD$")])
    datos.append(["TOTAL", _dinero(sum(_num(u) for _, u, _ in con_monto)),
                  _dinero(sum(_num(r) for _, _, r in con_monto), "RD$")])

    tabla = Table(datos, colWidths=[angosto - 240, 120, 120], repeatRows=1)
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), VERDE),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Archivo-Semi"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        # texto en Archivo, cifras en Genos (igual que el panel)
        ("FONTNAME", (0, 1), (0, -2), "Archivo"),
        ("FONTNAME", (1, 1), (-1, -2), "Genos"),
        ("FONTSIZE", (1, 1), (-1, -2), 8.8),
        ("FONTNAME", (0, -1), (-1, -1), "Archivo-Semi"),
        ("FONTNAME", (1, -1), (-1, -1), "Genos-Semi"),
        ("FONTSIZE", (1, -1), (-1, -1), 9.2),
        ("BACKGROUND", (0, -1), (-1, -1), CREMA),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDE),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
    ]))
    alto_tabla = tabla.wrapOn(c, angosto, 400)[1]
    tabla.drawOn(c, MARGEN, y - 4 - alto_tabla)
    return y - 4 - alto_tabla - 14, len(con_monto)


def _anchos_tabla(ancho_util: float) -> list[float]:
    """Anchos de las 6 columnas que suman EXACTAMENTE el ancho util.

    Se reparten por proporcion para que la tabla quede alineada con los
    margenes y no sobre ni falte a la derecha.
    """
    # fecha, rubro, descripcion, cantidad, costo unit., total
    pesos = [0.105, 0.245, 0.355, 0.085, 0.105, 0.105]
    total = sum(pesos)
    return [ancho_util * w / total for w in pesos]


def _partidas(p: dict, ancho_util: float, moneda: str = "USD") -> Table | None:
    """Detalle operativo: todas las partidas con sus montos."""
    # solo las partidas que mueven dinero
    partidas = [x for x in (p.get("partidas") or []) if _num(x.get("costo_usd")) != 0]
    if not partidas:
        return None
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph

    _registrar_fuentes()
    # los textos largos se ajustan a su columna en vez de invadir la siguiente
    est_txt = ParagraphStyle("celda", fontName="Archivo", fontSize=6.8, leading=8.2,
                             textColor=TEXTO, spaceBefore=0, spaceAfter=0)
    est_cif = ParagraphStyle("cifra", fontName="Genos", fontSize=7.6, leading=8.2,
                             textColor=TEXTO, alignment=2, spaceBefore=0, spaceAfter=0)

    datos = [["Fecha", "Rubro", "Descripción",
              "Cant.", "Costo und.", "Total"]]
    for x in partidas:
        datos.append([
            _fecha(x.get("fecha")),
            Paragraph(escape(str(x.get("rubro") or "")), est_txt),
            Paragraph(escape(str(x.get("descripcion") or "")), est_txt),
            Paragraph(f"{_num(x.get('cantidad')):,.2f}", est_cif),
            Paragraph(escape(_dinero(x.get("costo_unitario"), x.get("moneda") or moneda)), est_cif),
            Paragraph(escape(_dinero(x.get("total_origen"), x.get("moneda") or moneda)), est_cif),
        ])
    est_total = ParagraphStyle("tot", fontName="Genos-Semi", fontSize=8, leading=9,
                               textColor=TEXTO, alignment=2)
    datos.append(["", "", Paragraph("TOTAL USD", ParagraphStyle(
        "totl", fontName="Archivo-Semi", fontSize=8, leading=9, textColor=TEXTO)),
        "", Paragraph(escape(_dinero(sum(_num(x.get("costo_usd")) for x in partidas))),
                      est_total)])

    # anchos que suman el ancho útil de la hoja (mismo criterio que la cotización)
    anchos = _anchos_tabla(ancho_util)

    tabla = Table(datos, colWidths=anchos, repeatRows=1)
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), VERDE),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Archivo-Semi"),
        ("FONTSIZE", (0, 0), (-1, -1), 6.8),
        ("LEADING", (0, 0), (-1, -1), 8.4),
        # las celdas 1..5 son Paragraph: ya traen su propia fuente
        ("FONTNAME", (0, 1), (0, -1), "Archivo"),
        ("BACKGROUND", (0, -1), (-1, -1), CREMA),
        # cifras a la derecha, encabezados de cifras también
        ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (2, -1), "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.3, BORDE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#F3F1EC")]),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))
    return tabla


def _titulo_detalle(c: canvas.Canvas, y: float) -> float:
    _registrar_fuentes()
    c.setFillColor(VERDE)
    c.setFont("Archivo-Semi", 9)
    c.drawString(MARGEN, y, "DETALLE OPERATIVO DE INVERSIÓN")
    return y - 8


def generar(proyectos: list[dict]) -> bytes:
    """Devuelve el PDF con uno o varios proyectos, sobre la plantilla."""
    plantilla = PdfReader(str(config.PLANTILLA_COTIZACION))
    base = plantilla.pages[0]
    ancho = float(base.mediabox.width)
    alto = float(base.mediabox.height)
    ruta_plantilla = str(config.PLANTILLA_COTIZACION)
    angosto = ancho - 2 * MARGEN

    capas: list[tuple[canvas.Canvas, io.BytesIO]] = []

    def nueva_pagina() -> canvas.Canvas:
        buffer = io.BytesIO()
        capa = canvas.Canvas(buffer, pagesize=(ancho, alto))
        capas.append((capa, buffer))
        return capa

    capa = nueva_pagina()

    for p in proyectos or []:
        # cada proyecto arranca en su propia hoja, bajo el logo
        y = _cabecera(capa, p, ancho)
        y = _kpis(capa, p, y, ancho)
        y, _ = _desglose(capa, p, y, ancho)

        tabla = _partidas(p, angosto)
        if tabla is None:
            capa.setFillColor(TENUE)
            capa.setFont("Archivo", 8.5)
            y = _titulo_detalle(capa, y)
            capa.drawString(MARGEN, y - 6, "Sin partidas registradas.")
            capa.showPage()
            capa = nueva_pagina()
            continue

        y = _titulo_detalle(capa, y)
        resto = tabla
        while True:
            espacio = y - Y_LIMITE
            alto_resto = resto.wrapOn(capa, angosto, espacio)[1]
            if alto_resto <= espacio:
                resto.drawOn(capa, MARGEN, y - alto_resto)
                break
            partes = resto.split(angosto, espacio)
            if not partes:
                resto.drawOn(capa, MARGEN, y - alto_resto)
                break
            parte = partes[0]
            resto = partes[1] if len(partes) > 1 else None
            alto_parte = parte.wrapOn(capa, angosto, espacio)[1]
            parte.drawOn(capa, MARGEN, y - alto_parte)
            if resto is None:
                break
            capa.showPage()
            capa = nueva_pagina()
            y = Y_CONTINUA

        capa.showPage()
        capa = nueva_pagina()
        capas_vacias = True

    # fusionar cada capa sobre una copia de la plantilla (igual que la cotización)
    escritor = PdfWriter()
    for i, (capa, buffer) in enumerate(capas):
        capa.save()
        buffer.seek(0)
        # la capa creada al cerrar el último proyecto no tiene nada dibujado
        if i == len(capas) - 1 and proyectos:
            continue
        escritor.append(PdfReader(ruta_plantilla))
        escritor.pages[-1].merge_page(PdfReader(buffer).pages[0])

    salida = io.BytesIO()
    escritor.write(salida)
    return salida.getvalue()
