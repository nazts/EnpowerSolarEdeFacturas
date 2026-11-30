"""PDF de presupuestos (desglose de costos) y solicitudes de cotización (RFQ).

Dos documentos, los dos con la paleta y tipografía del Manual de Marca 2026:

- ``generar_desglose(presupuesto)``: el desglose de costos con precios, en dos
  secciones (MATERIALES en DOP y EQUIPOS en USD) y el bloque de totales con el
  monto del proyecto en DOP (equipos USD × tasa).
- ``generar_solicitud(solicitud)``: la solicitud de cotización para proveedores,
  **sin precios** (ítem, descripción, unidad y cantidad), con el encabezado y los
  datos de la empresa.

Ambos son documentos limpios (no van sobre la plantilla del diseñador): se
reutiliza reportlab + las fuentes Archivo/Genos y la paleta ya registradas en
``cotizacion_pdf``.
"""
from __future__ import annotations

import io
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from .cotizacion_pdf import (CREMA, DORADO, TEXTO, TENUE, VERDE, _dinero,
                             _fecha, _registrar_fuentes)

ANCHO, ALTO = letter  # 612 x 792
MARGEN = 48

GRIS = colors.HexColor("#E7E2D8")
GRIS_FILA = colors.HexColor("#F4F0E6")


def _estilos() -> dict[str, ParagraphStyle]:
    _registrar_fuentes()
    return {
        "titulo": ParagraphStyle("t", fontName="Archivo-Semi", fontSize=17, leading=21,
                                 textColor=VERDE),
        "subtitulo": ParagraphStyle("st", fontName="Archivo", fontSize=8.5, leading=12,
                                    textColor=TENUE),
        "seccion": ParagraphStyle("sec", fontName="Archivo-Semi", fontSize=10,
                                  leading=13, textColor=VERDE, spaceBefore=6),
        "cuerpo": ParagraphStyle("c", fontName="Archivo", fontSize=9, leading=13,
                                 textColor=TEXTO),
        "celda": ParagraphStyle("cel", fontName="Archivo", fontSize=8.6, leading=11,
                                textColor=TEXTO),
        "celda-semi": ParagraphStyle("cels", fontName="Archivo-Semi", fontSize=8.6,
                                     leading=11, textColor=TEXTO),
    }


def _tabla(filas: list, anchos: list, encabezado: list[str]) -> Table:
    datos = [[Paragraph(h, _estilos()["celda-semi"]) for h in encabezado]]
    for fila in filas:
        datos.append([Paragraph(str(c), _estilos()["celda"]) for c in fila])
    t = Table(datos, colWidths=anchos, repeatRows=1)
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Archivo"),
        ("TEXTCOLOR", (0, 0), (-1, 0), VERDE),
        ("BACKGROUND", (0, 0), (-1, 0), GRIS),
        ("GRID", (0, 0), (-1, -1), 0.5, GRIS),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, GRIS_FILA]),
    ]))
    return t


def _pie(etiqueta: str):
    def dibujar(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont("Archivo", 7.5)
        canvas.setFillColor(TENUE)
        canvas.drawString(MARGEN, 24, "Enpower Solar · " + etiqueta)
        canvas.drawRightString(ANCHO - MARGEN, 24, f"Página {doc.page}")
        canvas.restoreState()
    return dibujar


def generar_desglose(presupuesto: dict) -> bytes:
    """Desglose de costos con precios, en dos secciones y con totales."""
    _registrar_fuentes()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=MARGEN, rightMargin=MARGEN,
                            topMargin=42, bottomMargin=46, title="Desglose de costos")
    e = _estilos()
    flujo: list = []

    flujo.append(Paragraph("ENPOWER SOLAR", e["subtitulo"]))
    flujo.append(Spacer(1, 2))
    flujo.append(Paragraph("Gestión de costos", e["titulo"]))
    flujo.append(Paragraph(presupuesto.get("nombre") or "—", e["subtitulo"]))
    flujo.append(Spacer(1, 10))

    info = [
        [Paragraph("<b>Cliente</b>", e["celda-semi"]),
         Paragraph("<b>Fecha</b>", e["celda-semi"]),
         Paragraph("<b>Tasa DOP/USD</b>", e["celda-semi"])],
        [Paragraph(presupuesto.get("nombre") or "—", e["celda"]),
         Paragraph(_fecha(presupuesto.get("fecha")), e["celda"]),
         Paragraph(f"RD$ {presupuesto.get('tasa', 57.5):,.2f}", e["celda"])],
    ]
    ti = Table(info, colWidths=[(ANCHO - 2 * MARGEN) / 2,
                                (ANCHO - 2 * MARGEN) / 4, (ANCHO - 2 * MARGEN) / 4])
    ti.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRIS),
        ("BACKGROUND", (0, 0), (-1, 0), GRIS),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    flujo.append(ti)
    flujo.append(Spacer(1, 14))

    items = presupuesto.get("items", [])
    materiales = [i for i in items if i.get("tipo") != "equipo"]
    equipos = [i for i in items if i.get("tipo") == "equipo"]

    ancho_desc = (ANCHO - 2 * MARGEN) - 60 - 70 - 52 - 62

    def _seccion(titulo: str, moneda: str, filas: list[dict]) -> None:
        flujo.append(Paragraph(titulo, e["seccion"]))
        flujo.append(Spacer(1, 3))
        cuerpo = []
        for it in filas:
            cuerpo.append([it.get("descripcion") or "—", it.get("unidad") or "Unidad",
                           _dinero(it.get("precio") or 0, moneda),
                           _num(it.get("cantidad")), _dinero(it.get("importe") or 0, moneda)])
        if not cuerpo:
            cuerpo = [["—", "—", "—", "—", "—"]]
        flujo.append(_tabla(cuerpo, [ancho_desc, 60, 70, 52, 62],
                            ["Descripción", "Unidad", "Precio", "Cant.", "Importe"]))
        flujo.append(Spacer(1, 12))

    _seccion("MATERIALES · DOP$", "DOP", materiales)
    _seccion("PANELES / INVERSORES / BATERÍAS · US$", "USD", equipos)

    total_materiales = sum(i.get("importe") or 0 for i in materiales)
    total_equipos = sum(i.get("importe") or 0 for i in equipos)
    monto_dop = round(total_equipos * (presupuesto.get("tasa") or 57.5), 2)

    totales = [
        ("Total materiales (DOP$)", _dinero(total_materiales, "DOP")),
        ("Total equipos (US$)", _dinero(total_equipos, "USD")),
        ("Monto del proyecto (DOP$)", _dinero(monto_dop, "DOP")),
    ]
    tt = Table([["", ""]] + [[Paragraph(a, e["celda" if i < 2 else "celda-semi"]),
                              Paragraph(b, e["celda" if i < 2 else "celda-semi"])]
                             for i, (a, b) in enumerate(totales)],
               colWidths=[(ANCHO - 2 * MARGEN) - 130, 130])
    tt.setStyle(TableStyle([
        ("ALIGN", (1, 1), (1, -1), "RIGHT"),
        ("FONTNAME", (0, 2), (1, 2), "Archivo-Semi"),
        ("TEXTCOLOR", (0, 2), (1, 2), VERDE),
        ("LINEABOVE", (0, 2), (-1, 2), 1, VERDE),
        ("LINEABOVE", (0, 1), (-1, 1), 0.5, GRIS),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    flujo.append(tt)

    if presupuesto.get("notas"):
        flujo.append(Spacer(1, 12))
        flujo.append(Paragraph("Notas", e["seccion"]))
        flujo.append(Paragraph(presupuesto["notas"], e["cuerpo"]))

    doc.build(flujo, onFirstPage=_pie("Desglose de costos"), onLaterPages=_pie("Desglose de costos"))
    return buf.getvalue()


def generar_solicitud(solicitud: dict) -> bytes:
    """Solicitud de cotización (RFQ) sin precios: ítem, descripción, unidad y cantidad."""
    _registrar_fuentes()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=MARGEN, rightMargin=MARGEN,
                            topMargin=42, bottomMargin=46, title="Solicitud de cotización")
    e = _estilos()
    flujo: list = []

    flujo.append(Paragraph("SOLICITUD DE COTIZACIÓN", e["titulo"]))
    flujo.append(Paragraph("DEPARTAMENTO DE COMPRAS", e["subtitulo"]))
    flujo.append(Spacer(1, 12))

    folio = [
        [Paragraph("<b>N.º Solicitud</b>", e["celda-semi"]),
         Paragraph("<b>Fecha</b>", e["celda-semi"]),
         Paragraph("<b>Moneda</b>", e["celda-semi"])],
        [Paragraph(solicitud.get("numero") or "—", e["celda"]),
         Paragraph(_fecha(solicitud.get("fecha")), e["celda"]),
         Paragraph(solicitud.get("moneda") or "RD$", e["celda"])],
    ]
    tf = Table(folio, colWidths=[(ANCHO - 2 * MARGEN) / 2,
                                 (ANCHO - 2 * MARGEN) / 4, (ANCHO - 2 * MARGEN) / 4])
    tf.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRIS),
        ("BACKGROUND", (0, 0), (-1, 0), GRIS),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    flujo.append(tf)
    flujo.append(Spacer(1, 16))

    flujo.append(Paragraph("DATOS DE LA EMPRESA", e["seccion"]))
    flujo.append(Spacer(1, 4))
    empresa = [
        [Paragraph("Empresa:", e["celda-semi"]), Paragraph(solicitud.get("empresa") or "—", e["celda"])],
        [Paragraph("RNC:", e["celda-semi"]), Paragraph(solicitud.get("rnc") or "—", e["celda"])],
        [Paragraph("Solicitado por:", e["celda-semi"]), Paragraph(solicitud.get("solicitado_por") or "—", e["celda"])],
        [Paragraph("Correo:", e["celda-semi"]), Paragraph(solicitud.get("correo") or "—", e["celda"])],
        [Paragraph("Dirección entrega:", e["celda-semi"]), Paragraph(solicitud.get("direccion") or "—", e["celda"])],
    ]
    te = Table(empresa, colWidths=[120, (ANCHO - 2 * MARGEN) - 120])
    te.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRIS),
        ("BACKGROUND", (0, 0), (0, -1), GRIS),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    flujo.append(te)
    flujo.append(Spacer(1, 16))

    flujo.append(Paragraph("DETALLE DE MATERIALES O EQUIPOS SOLICITADOS", e["seccion"]))
    flujo.append(Spacer(1, 4))

    items = solicitud.get("items", [])
    ancho_desc = (ANCHO - 2 * MARGEN) - 42 - 80 - 70
    cuerpo = []
    for n, it in enumerate(items, 1):
        cuerpo.append([str(n), it.get("descripcion") or "—",
                       it.get("unidad") or "Unidad", _num(it.get("cantidad"))])
    if not cuerpo:
        cuerpo = [["1", "—", "—", "—"]]
    flujo.append(_tabla(cuerpo, [42, ancho_desc, 80, 70],
                        ["Ítem", "Descripción del material o equipo", "Unidad", "Cant."]))

    doc.build(flujo, onFirstPage=_pie("Solicitud de cotización"), onLaterPages=_pie("Solicitud de cotización"))
    return buf.getvalue()


def _num(v) -> str:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{n:,.2f}".rstrip("0").rstrip(".") if n != int(n) else f"{int(n):,}"
