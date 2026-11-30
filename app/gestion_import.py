"""Importa el Excel «GESTION PROYECTOS» al módulo de presupuestos y costos.

Uso (en la PC servidor, con el venv activo):

    .venv/bin/python -m app.gestion_import "/ruta/al/GESTION PROYECTOS.xlsx"

Qué hace:

- La hoja ``PRECIOS`` pasa al catálogo ``catalogo_materiales`` (nombre + precio
  con ITBIS = columna F; la E es el factor 1.18, la D coincide con F).
- Cada hoja de cliente (todas menos ``AUXILIAR``, ``PRECIOS`` y ``NOMBRE``) pasa
  a un ``presupuestos`` con dos listas: la izquierda (MATERIALES, DOP) y la
  derecha (PANELES/INVERSORES/BATERÍAS, USD), con precio unitario, cantidad e
  importe tal cual el Excel.
- Es idempotente: si un nombre de catálogo ya existe, se actualiza el precio;
  los presupuestos importados se crean de nuevo (no pisan por id).

No borra nada: sólo agrega o actualiza.
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import config, db

HOJAS_IGNORADAS = {"AUXILIAR", "PRECIOS", "NOMBRE", "ITEMS"}


def importar(conn, ruta: Path) -> dict:
    import openpyxl

    wbv = openpyxl.load_workbook(ruta, data_only=True)
    res = {"precios": 0, "presupuestos": 0, "items": 0, "errores": []}

    # 1. catálogo de precios (PRECIOS: A nombre, F precio con ITBIS, E factor)
    if "PRECIOS" in wbv.sheetnames:
        hoja = wbv["PRECIOS"]
        for fila in range(2, hoja.max_row + 1):
            nombre = hoja.cell(fila, 1).value
            if not nombre or not str(nombre).strip():
                continue
            precio = _num(hoja.cell(fila, 6).value)
            factor = _num(hoja.cell(fila, 5).value) or 1.18
            db.guardar_catalogo_item(conn, {"nombre": str(nombre).strip(),
                                            "precio": precio, "factor": factor})
            res["precios"] += 1
    else:
        res["errores"].append("no hay hoja PRECIOS")

    # 2. presupuestos (una por hoja de cliente)
    for nombre_hoja in wbv.sheetnames:
        if nombre_hoja in HOJAS_IGNORADAS:
            continue
        hoja = wbv[nombre_hoja]
        pid = db.crear_presupuesto(conn, {"nombre": nombre_hoja.strip(),
                                          "fecha": db.hoy(), "tasa": 57.5})
        items = []
        for fila in range(4, hoja.max_row + 1):
            izq = hoja.cell(fila, 1).value
            if izq and str(izq).strip():
                items.append({"tipo": "material", "descripcion": str(izq).strip(),
                              "unidad": "Unidad",
                              "precio": _num(hoja.cell(fila, 2).value),
                              "cantidad": _num(hoja.cell(fila, 3).value) or 0,
                              "importe": _num(hoja.cell(fila, 4).value)})
            der = hoja.cell(fila, 6).value
            if der and str(der).strip():
                items.append({"tipo": "equipo", "descripcion": str(der).strip(),
                              "unidad": "Unidad",
                              "precio": _num(hoja.cell(fila, 7).value),
                              "cantidad": _num(hoja.cell(fila, 8).value) or 0,
                              "importe": _num(hoja.cell(fila, 9).value)})
        db.guardar_items_presupuesto(conn, pid, items)
        res["presupuestos"] += 1
        res["items"] += len(items)

    conn.commit()
    return res


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Uso: python -m app.gestion_import <ruta al xlsx>")
    ruta = Path(sys.argv[1])
    if not ruta.exists():
        raise SystemExit(f"No existe: {ruta}")
    with db.sesion() as conn:
        r = importar(conn, ruta)
    print(f"precios: {r['precios']} | presupuestos: {r['presupuestos']} | "
          f"items: {r['items']}")
    if r["errores"]:
        print("errores:", "; ".join(r["errores"]))
