"""Siembra el módulo Solicitud de Cotización con el Excel «GESTION PROYECTOS».

Uso (en la PC servidor, con el venv activo):

    .venv/bin/python -m app.gestion_import "/ruta/al/GESTION PROYECTOS F 2026 (1).xlsx"

Qué hace, de forma idempotente:

- La hoja ``PRECIOS`` pasa al inventario: cada material entra en ``materiales``
  con su primer precio en ``material_precios`` (columna F = precio, E = factor).
- Cada hoja de cliente (todas menos ``AUXILIAR``, ``PRECIOS``, ``NOMBRE`` y
  ``ITEMS``) pasa a una ``solicitudes`` con ese nombre y sus renglones: la
  columna izquierda (materiales) y la derecha (paneles/inversores/baterías),
  con precio unitario, cantidad e importe, enlazados al material del inventario
  por nombre (si el nombre no está en el catálogo, se crea ahí mismo).

No borra nada: si un material o una solicitud con el mismo nombre ya existe, se
salta. Pensado para correrlo una vez tras desplegar.
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import db

HOJAS_IGNORADAS = {"AUXILIAR", "PRECIOS", "NOMBRE", "ITEMS"}


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _materiales_existentes(conn) -> dict[str, int]:
    return {f["nombre"]: f["id"] for f in db.lista_materiales(conn)}


def _material_por_nombre(conn, nombre: str, mapa: dict[str, int], precio=0.0,
                         factor=1.18) -> int:
    """Devuelve el id del material (lo crea con su primer precio si no existe)."""
    clave = nombre.strip()
    if clave in mapa:
        return mapa[clave]
    mid = db.guardar_material(conn, {"nombre": clave, "precio": precio,
                                     "factor": factor, "unidad": "Unidad"})
    mapa[clave] = mid
    return mid


def _num_csv(v) -> float | None:
    """'$1,546.61 ' -> 1546.61; '-', '$-' o vacío -> None."""
    if v is None:
        return None
    t = str(v).replace("$", "").replace(",", "").strip()
    if not t or t in ("-", "—", "–"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def importar_precios_csv(conn, ruta: Path) -> dict:
    """Siembra los materiales desde el CSV exportado de la hoja PRECIOS.

    Columnas: A nombre, D precio con ITBIS, E factor, F precio (el editable).
    Se usa F si trae número, si no D. Es idempotente: los nombres que ya existen
    se saltan (no se pisa el histórico). Los materiales sin precio se crean igual,
    pero sin entrada de precio.
    """
    import csv

    mapa = _materiales_existentes(conn)
    res = {"precios": 0, "errores": []}
    with open(ruta, encoding="cp1252", newline="") as fh:
        for fila in csv.reader(fh):
            if not fila or not fila[0].strip():
                continue
            clave = fila[0].strip()
            if clave in mapa:
                continue
            precio = _num_csv(fila[5]) if len(fila) > 5 else None
            if precio is None and len(fila) > 3:
                precio = _num_csv(fila[3])
            factor = _num_csv(fila[4]) if len(fila) > 4 else None
            factor = factor if (factor and factor > 0) else 1.18
            datos = {"nombre": clave, "unidad": "Unidad", "factor": factor}
            if precio is not None:
                datos["precio"] = precio
            mid = db.guardar_material(conn, datos)
            mapa[clave] = mid
            res["precios"] += 1
    conn.commit()
    return res


def importar(conn, ruta: Path) -> dict:
    import openpyxl

    wbv = openpyxl.load_workbook(ruta, data_only=True)
    res = {"precios": 0, "solicitudes": 0, "items": 0, "errores": []}

    # 1. inventario de precios (PRECIOS: A nombre, F precio, E factor)
    mapa = _materiales_existentes(conn)
    if "PRECIOS" in wbv.sheetnames:
        hoja = wbv["PRECIOS"]
        for fila in range(2, hoja.max_row + 1):
            nombre = hoja.cell(fila, 1).value
            if not nombre or not str(nombre).strip():
                continue
            clave = str(nombre).strip()
            if clave in mapa:
                continue          # ya existe: no se duplica ni se pisa el histórico
            precio = _num(hoja.cell(fila, 6).value)
            factor = _num(hoja.cell(fila, 5).value) or 1.18
            mid = db.guardar_material(conn, {"nombre": clave, "precio": precio,
                                             "factor": factor, "unidad": "Unidad"})
            mapa[clave] = mid
            res["precios"] += 1
    else:
        res["errores"].append("no hay hoja PRECIOS")

    # 2. solicitudes desde las hojas de cliente
    solicitudes_ya = {s["nombre"] for s in db.lista_solicitudes(conn)}
    for nombre_hoja in wbv.sheetnames:
        if nombre_hoja in HOJAS_IGNORADAS or nombre_hoja.strip() in solicitudes_ya:
            continue
        hoja = wbv[nombre_hoja]
        sid = db.crear_solicitud(conn, {"nombre": nombre_hoja.strip()})
        items = []
        for fila in range(4, hoja.max_row + 1):
            izq = hoja.cell(fila, 1).value
            if izq and str(izq).strip():
                nombre = str(izq).strip()
                precio = _num(hoja.cell(fila, 2).value)
                mid = _material_por_nombre(conn, nombre, mapa, precio)
                items.append({"material_id": mid, "descripcion": nombre,
                              "unidad": "Unidad", "precio": precio,
                              "cantidad": _num(hoja.cell(fila, 3).value) or 0})
            der = hoja.cell(fila, 6).value
            if der and str(der).strip():
                nombre = str(der).strip()
                precio = _num(hoja.cell(fila, 7).value)
                mid = _material_por_nombre(conn, nombre, mapa, precio)
                items.append({"material_id": mid, "descripcion": nombre,
                              "unidad": "Unidad", "precio": precio,
                              "cantidad": _num(hoja.cell(fila, 8).value) or 0})
        db.guardar_items_solicitud(conn, sid, items)
        solicitudes_ya.add(nombre_hoja.strip())
        res["solicitudes"] += 1
        res["items"] += len(items)

    conn.commit()
    return res


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Uso: python -m app.gestion_import <ruta al .xlsx o .csv>")
    ruta = Path(sys.argv[1])
    if not ruta.exists():
        raise SystemExit(f"No existe: {ruta}")
    with db.sesion() as conn:
        if ruta.suffix.lower() == ".csv":
            r = importar_precios_csv(conn, ruta)
            print(f"precios: {r['precios']}")
        else:
            r = importar(conn, ruta)
            print(f"precios: {r['precios']} | solicitudes: {r['solicitudes']} | "
                  f"items: {r['items']}")
    if r["errores"]:
        print("errores:", "; ".join(r["errores"]))
