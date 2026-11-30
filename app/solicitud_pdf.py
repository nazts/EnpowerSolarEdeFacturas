"""PDF de la Solicitud de Cotización, sobre la plantilla de la empresa.

Reutiliza la plantilla del módulo de cotizaciones (logo, marca de agua y pie) y
dibuja encima el contenido con reportlab: encabezado (título, folio, datos de la
empresa) y la tabla de ítems del formato del Excel — Ítem / ID / Descripción /
Unidad / Cant., **sin precios** (es una RFQ para proveedores).
"""
from __future__ import annotations

import io

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

from . import config
from .cotizacion_pdf import (MARGEN, TEXTO, TENUE, VERDE, _fecha,
                             _registrar_fuentes)

Y_LIMITE = 100              # por debajo empieza el pie de la plantilla
Y_TITULO = 706
Y_SUB = 690
Y_FOLIO = 656
Y_TABLA_TITULO = 540

GRIS = colors.HexColor("#BFC8C2")
GRIS_FILA = colors.HexColor("#F4F0E6")


def _encabezado(c: canvas.Canvas, s: dict, ancho: float) -> None:
    centro = ancho / 2
    c.setFont("Archivo-Semi", 17)
    c.setFillColor(VERDE)
    c.drawCentredString(centro, Y_TITULO, "SOLICITUD DE COTIZACIÓN")
    c.setFont("Archivo", 8.5)
    c.drawCentredString(centro, Y_SUB, "DEPARTAMENTO DE COMPRAS")

    c.setFillColor(TENUE)
    c.setFont("Archivo-Semi", 8.5)
    c.drawString(MARGEN, Y_FOLIO, "N.º Solicitud:")
    c.drawString(MARGEN, Y_FOLIO - 16, "Fecha:")
    c.drawString(MARGEN, Y_FOLIO - 32, "Moneda:")
    c.setFillColor(TEXTO)
    c.setFont("Archivo", 9)
    c.drawString(MARGEN + 74, Y_FOLIO, s.get("numero") or "—")
    c.drawString(MARGEN + 74, Y_FOLIO - 16, _fecha(s.get("fecha")))
    c.drawString(MARGEN + 74, Y_FOLIO - 32, s.get("moneda") or "RD$")

    x = MARGEN + 220
    etiquetas = [("Empresa:", s.get("empresa")), ("RNC:", s.get("rnc")),
                 ("Solicitado por:", s.get("solicitado_por")),
                 ("Correo:", s.get("correo")), ("Dirección:", s.get("direccion"))]
    for i, (etq, val) in enumerate(etiquetas):
        yy = Y_FOLIO - 16 * i
        c.setFont("Archivo-Semi", 8.5)
        c.setFillColor(TENUE)
        c.drawString(x, yy, etq)
        c.setFont("Archivo", 9)
        c.setFillColor(TEXTO)
        c.drawString(x + 66, yy, val or "—")


def _dibujar_tabla(c: canvas.Canvas, items: list[dict], ancho: float,
                   y: float) -> list[dict]:
    """Dibuja el encabezado y tantas filas como quepan; devuelve lo que sobra."""
    c.setFont("Archivo-Semi", 9.5)
    c.setFillColor(VERDE)
    c.drawString(MARGEN, y, "DETALLE DE MATERIALES O EQUIPOS SOLICITADOS")
    y -= 16

    ancho_tabla = ancho - 2 * MARGEN
    col_item, col_id, col_unidad, col_cant = 34, 44, 78, 58
    col_desc = ancho_tabla - col_item - col_id - col_unidad - col_cant
    x_desc = MARGEN + col_item + col_id

    def fila_header():
        c.setFillColor(VERDE)
        c.rect(MARGEN, y, ancho_tabla, 16, stroke=0, fill=1)
        c.setFont("Archivo-Semi", 8.5)
        c.setFillColor(colors.white)
        c.drawString(MARGEN + 4, y + 4, "Ítem")
        c.drawString(MARGEN + col_item + 4, y + 4, "ID")
        c.drawString(x_desc + 4, y + 4, "Descripción del material o equipo")
        c.drawString(MARGEN + col_item + col_id + col_desc + 4, y + 4, "Unidad")
        c.drawRightString(MARGEN + ancho_tabla - 4, y + 4, "Cant.")

    fila_header()
    y -= 18

    c.setFont("Archivo", 8.5)
    c.setFillColor(TEXTO)
    sobrante: list[dict] = []
    for n, it in enumerate(items, 1):
        desc = it.get("descripcion") or "—"
        trozos = simpleSplit(desc, "Archivo", 8.5, col_desc - 8)
        alto_fila = max(15, 12 * len(trozos) + 4)
        if y - alto_fila < Y_LIMITE:
            sobrante.extend(items[n - 1:])
            break
        if n % 2 == 0:
            c.setFillColor(GRIS_FILA)
            c.rect(MARGEN, y - alto_fila + 4, ancho_tabla, alto_fila, stroke=0, fill=1)
            c.setFillColor(TEXTO)
        c.drawString(MARGEN + 4, y - 9, str(n))
        c.drawString(MARGEN + col_item + 4, y - 9, str(it.get("material_id") or ""))
        for i, linea in enumerate(trozos):
            c.drawString(x_desc + 4, y - 9 - 12 * i, linea)
        c.drawString(MARGEN + col_item + col_id + col_desc + 4, y - 9,
                     it.get("unidad") or "Unidad")
        c.drawRightString(MARGEN + ancho_tabla - 4, y - 9, _num(it.get("cantidad")))
        c.setStrokeColor(GRIS)
        c.setLineWidth(0.4)
        c.line(MARGEN, y - alto_fila + 4, MARGEN + ancho_tabla, y - alto_fila + 4)
        y -= alto_fila
    return sobrante


def generar(s: dict) -> bytes:
    _registrar_fuentes()
    ruta = str(config.PLANTILLA_COTIZACION)
    base = PdfReader(ruta).pages[0]
    ancho = float(base.mediabox.width)
    alto = float(base.mediabox.height)

    items = s.get("items") or []
    capas: list[io.BytesIO] = []

    def nueva() -> canvas.Canvas:
        buf = io.BytesIO()
        capas.append(buf)
        return canvas.Canvas(buf, pagesize=(ancho, alto))

    capa = nueva()
    _encabezado(capa, s, ancho)
    resto = items
    y = Y_TABLA_TITULO
    while True:
        resto = _dibujar_tabla(capa, resto, ancho, y)
        if not resto:
            break
        capa.showPage()
        capa = nueva()
        y = Y_TABLA_TITULO
    capa.showPage()
    capa.save()

    escritor = PdfWriter()
    for buf in capas:
        buf.seek(0)
        escritor.append(PdfReader(ruta))
        escritor.pages[-1].merge_page(PdfReader(buf).pages[0])
    salida = io.BytesIO()
    escritor.write(salida)
    return salida.getvalue()


def _num(v) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{n:,.2f}".rstrip("0").rstrip(".") if n != int(n) else f"{int(n):,}"
