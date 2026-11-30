"""Presupuestos y costos: catálogo de precios, proyectos con dos listas, PDFs.

Las rutas se prueban llamándolas directo (como el resto del panel); la base es
SQLite temporal por el fixture `db_path` de conftest.
"""
import asyncio
from types import SimpleNamespace

import pytest
from starlette.exceptions import HTTPException

from app import auth, dashboard, db, presupuesto_pdf


class Peticion:
    def __init__(self, usuario=None, json_=None):
        self.state = SimpleNamespace(usuario=usuario)
        self.cookies = {}
        self.headers = {}
        self._json = json_ or {}

    async def json(self):
        return self._json


@pytest.fixture
def dueno(db_path):
    with db.sesion() as conn:
        auth.crear_usuario(conn, "jefe", "ClaveSegura123", nombre="Jefe", rol="admin")
        return auth.autenticar(conn, "jefe", "ClaveSegura123")


@pytest.fixture
def asesor(db_path):
    with db.sesion() as conn:
        auth.crear_usuario(conn, "vendedor", "ClaveSegura123", nombre="Vendedor",
                           rol="asesor")
        return auth.autenticar(conn, "vendedor", "ClaveSegura123")


# ------------------------------------------------ catálogo
def test_catalogo_alta_edicion_y_derivados(db_path):
    with db.sesion() as conn:
        iid = db.guardar_catalogo_item(conn, {"nombre": "PANEL BIFACIAL 590W",
                                              "precio": 54.01, "unidad": "Unidad"})
        filas = db.lista_catalogo(conn)
    assert len(filas) == 1
    it = filas[0]
    assert it["id"] == iid and it["nombre"] == "PANEL BIFACIAL 590W"
    assert round(it["precio"], 2) == 54.01
    assert round(db._costo_sin_itbis(54.01, 1.18), 2) == 45.77

    with db.sesion() as conn:
        db.guardar_catalogo_item(conn, {"id": iid, "nombre": "PANEL BIFACIAL 590W",
                                        "precio": 60, "unidad": "Unidad"})
        actualizado = db.lista_catalogo(conn)[0]
    assert round(actualizado["precio"], 2) == 60


def test_buscar_catalogo_filtra_por_palabras(db_path):
    with db.sesion() as conn:
        db.guardar_catalogo_item(conn, {"nombre": "ALAMBRE TRENZADO 10 THHN NEGRO",
                                        "precio": 20.61})
        db.guardar_catalogo_item(conn, {"nombre": "PANEL BIFACIAL 590W", "precio": 54.01})
        encontrado = db.buscar_catalogo(conn, "alambre negro")
    assert len(encontrado) == 1
    assert "ALAMBRE" in encontrado[0]["nombre"]


def test_eliminar_catalogo(db_path):
    with db.sesion() as conn:
        iid = db.guardar_catalogo_item(conn, {"nombre": "X", "precio": 1})
        db.eliminar_catalogo_item(conn, iid)
        assert db.lista_catalogo(conn) == []


# ------------------------------------------------ presupuestos
def test_presupuesto_items_y_totales(db_path):
    with db.sesion() as conn:
        pid = db.crear_presupuesto(conn, {"nombre": "ALEX CARNICERIA", "tasa": 57.5})
        db.guardar_items_presupuesto(conn, pid, [
            {"tipo": "material", "descripcion": "PLATINA", "unidad": "Unidad",
             "precio": 426.76, "cantidad": 12, "importe": 5121.12},
            {"tipo": "material", "descripcion": "TORNILLO", "unidad": "Unidad",
             "precio": 9.5, "cantidad": 48, "importe": 456},
            {"tipo": "equipo", "descripcion": "PANEL 590W", "unidad": "Unidad",
             "precio": 54.01, "cantidad": 27, "importe": 1458.27},
        ])
        p = db.obtener_presupuesto(conn, pid)
        lista = db.lista_presupuestos(conn)
    assert len(p["items"]) == 3
    assert p["items"][0]["tipo"] == "material"
    assert p["items"][2]["tipo"] == "equipo"
    d = lista[0]
    assert round(d["total_materiales"], 2) == 5577.12
    assert round(d["total_equipos"], 2) == 1458.27
    assert round(d["monto_dop"], 2) == round(1458.27 * 57.5, 2)


def test_presupuesto_se_elimina_con_sus_items(db_path):
    with db.sesion() as conn:
        pid = db.crear_presupuesto(conn, {"nombre": "X"})
        db.guardar_items_presupuesto(conn, pid, [
            {"tipo": "material", "descripcion": "A", "precio": 1, "cantidad": 1}])
        db.eliminar_presupuesto(conn, pid)
        assert db.obtener_presupuesto(conn, pid) is None


# ------------------------------------------------ PDFs
def test_desglose_pdf_genera_bytes_validos(db_path):
    p = {"nombre": "ALEX CARNICERIA", "fecha": "2026-11-26", "tasa": 57.5, "notas": "",
         "items": [{"tipo": "material", "descripcion": "PLATINA", "unidad": "Unidad",
                    "precio": 426.76, "cantidad": 12, "importe": 5121.12},
                   {"tipo": "equipo", "descripcion": "PANEL 590W", "unidad": "Unidad",
                    "precio": 54.01, "cantidad": 27, "importe": 1458.27}]}
    pdf = presupuesto_pdf.generar_desglose(p)
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 5000


def test_solicitud_se_guarda_y_el_pdf_no_lleva_precios(db_path):
    with db.sesion() as conn:
        pid = db.crear_presupuesto(conn, {"nombre": "ALEX CARNICERIA"})
        db.guardar_items_presupuesto(conn, pid, [
            {"tipo": "material", "descripcion": "PLATINA", "unidad": "Unidad",
             "precio": 426.76, "cantidad": 12},
            {"tipo": "equipo", "descripcion": "PANEL 590W", "unidad": "Unidad",
             "precio": 54.01, "cantidad": 27},
        ])
        sid = db.crear_solicitud(conn, {
            "numero": "RFQ-2026-001", "fecha": "2026-11-27", "moneda": "RD$",
            "empresa": "ENPOWER SOLAR SRL", "rnc": "133-77201-9",
            "solicitado_por": "Brijitte", "correo": "a@b.com",
            "direccion": "Santiago", "presupuesto_id": pid,
        }, [{"descripcion": "PLATINA", "unidad": "Unidad", "cantidad": 12},
            {"descripcion": "PANEL 590W", "unidad": "Unidad", "cantidad": 27}])
        s = db.obtener_solicitud(conn, sid)
        siguiente = db._siguiente_numero_solicitud(conn)
    assert s["numero"] == "RFQ-2026-001"
    assert len(s["items"]) == 2
    assert "precio" not in s["items"][0]      # la RFQ va sin precios
    assert siguiente == "RFQ-2026-002"
    pdf = presupuesto_pdf.generar_solicitud(s)
    assert pdf.startswith(b"%PDF")


# ------------------------------------------------ permisos
def test_asesor_sin_modulo_no_entra(db_path, asesor):
    with pytest.raises(HTTPException) as e:
        dashboard.precios_lista(Peticion(usuario=asesor))
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        dashboard.presupuestos_lista(Peticion(usuario=asesor))
    assert e.value.status_code == 403


def test_operador_guarda_items_por_json(db_path, dueno):
    with db.sesion() as conn:
        pid = db.crear_presupuesto(conn, {"nombre": "X"})
    r = asyncio.run(dashboard.presupuesto_items_guardar(
        request=Peticion(usuario=dueno, json_={"items": [
            {"tipo": "material", "descripcion": "A", "unidad": "Unidad",
             "precio": 10, "cantidad": 2}]}), pid=pid))
    assert r.status_code == 200
    with db.sesion() as conn:
        p = db.obtener_presupuesto(conn, pid)
    assert len(p["items"]) == 1
    assert round(p["items"][0]["importe"], 2) == 20


def test_los_modulos_estan_registrados():
    claves = {m for m, _ in auth.MODULOS}
    assert {"presupuestos", "precios"} <= claves
    assert {"presupuestos", "precios"} <= auth.MODULOS_POR_ROL["soporte"]
    assert "presupuestos" not in auth.MODULOS_POR_ROL["asesor"]


# ------------------------------------------------ importación del Excel
def test_importar_excel_crea_precios_y_presupuesto(db_path, tmp_path):
    import openpyxl

    ruta = tmp_path / "gestion.xlsx"
    wb = openpyxl.Workbook()
    precios = wb.active
    precios.title = "PRECIOS"
    precios.append(["NOMBRE", "B", "C", "D", "E", "F"])
    precios.append(["PANEL BIFACIAL 590W", 45.77, 8.24, 54.01, 1.18, 54.01])
    precios.append(["TORNILLO", 8.05, 1.45, 9.5, 1.18, 9.5])
    cliente = wb.create_sheet("ALEX CARNICERIA")
    cliente.cell(2, 1, "GESTION DE COSTOS")          # fila 2: título
    for c, v in ((1, "MATERIALES"), (2, "PRECIO"), (3, "CANT"), (4, "IMPORTE"),
                 (6, "EQUIPOS"), (7, "PRECIO"), (8, "CANT"), (9, "IMPORTE")):
        cliente.cell(3, c, v)                        # fila 3: encabezados
    cliente.cell(4, 1, "TORNILLO"); cliente.cell(4, 2, 9.5); cliente.cell(4, 3, 48)
    cliente.cell(4, 4, 456)
    cliente.cell(4, 6, "PANEL BIFACIAL 590W"); cliente.cell(4, 7, 54.01)
    cliente.cell(4, 8, 27); cliente.cell(4, 9, 1458.27)
    wb.save(ruta)

    from app import gestion_import

    with db.sesion() as conn:
        res = gestion_import.importar(conn, ruta)
    assert res["precios"] == 2
    assert res["presupuestos"] == 1
    with db.sesion() as conn:
        catalogo = db.lista_catalogo(conn)
        presupuestos = db.lista_presupuestos(conn)
    assert {c["nombre"] for c in catalogo} == {"PANEL BIFACIAL 590W", "TORNILLO"}
    assert presupuestos[0]["nombre"] == "ALEX CARNICERIA"
    assert presupuestos[0]["n_items"] == 2
    assert round(presupuestos[0]["total_materiales"], 2) == 456
    assert round(presupuestos[0]["total_equipos"], 2) == 1458.27
