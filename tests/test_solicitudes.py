"""Módulo Solicitud de Cotización: precios con histórico + promedio, solicitudes y PDF."""
import asyncio
from types import SimpleNamespace

import pytest
from starlette.exceptions import HTTPException

from app import auth, dashboard, db, solicitud_pdf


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
        auth.crear_usuario(conn, "vendedor", "ClaveSegura123", nombre="Vendedor", rol="asesor")
        return auth.autenticar(conn, "vendedor", "ClaveSegura123")


# ------------------------------------------------ precios con histórico
def test_el_precio_queda_en_historial_y_se_calcula_el_promedio(db_path):
    with db.sesion() as conn:
        mid = db.guardar_material(conn, {"nombre": "PANEL BIFACIAL 590W", "precio": 50,
                                         "unidad": "Unidad"})
        db.agregar_precio(conn, mid, 60)
        materiales = db.lista_materiales(conn)
    m = materiales[0]
    assert m["n_precios"] == 2
    assert round(m["precio"], 2) == 60          # el vigente es el último
    assert round(m["promedio"], 2) == 55        # (50 + 60) / 2
    assert [h["precio"] for h in m["historial"]] == [60, 50]  # más nuevo primero


def test_guardar_material_con_precio_no_pisa_el_anterior(db_path):
    with db.sesion() as conn:
        mid = db.guardar_material(conn, {"nombre": "TORNILLO", "precio": 9.5})
        db.guardar_material(conn, {"id": mid, "nombre": "TORNILLO", "precio": 11})
        hist = db.historial_precios(conn, mid)
    assert len(hist) == 2
    assert hist[0]["precio"] == 11
    assert hist[1]["precio"] == 9.5


def test_promediar_fija_el_precio_al_promedio(db_path):
    with db.sesion() as conn:
        mid = db.guardar_material(conn, {"nombre": "ALAMBRE", "precio": 100})
        db.agregar_precio(conn, mid, 200)
        prom = conn.execute("SELECT AVG(precio) AS p FROM material_precios "
                            "WHERE material_id=?", (mid,)).fetchone()["p"]
        db.agregar_precio(conn, mid, prom)
        m = db.lista_materiales(conn)[0]
    assert round(m["precio"], 2) == 150
    assert m["n_precios"] == 3


def test_eliminar_material_borra_su_historial(db_path):
    with db.sesion() as conn:
        mid = db.guardar_material(conn, {"nombre": "X", "precio": 1})
        db.eliminar_material(conn, mid)
        assert db.lista_materiales(conn) == []


# ------------------------------------------------ solicitudes
def test_solicitud_flujo_y_totales(db_path):
    with db.sesion() as conn:
        mid = db.guardar_material(conn, {"nombre": "PANEL", "precio": 54.01})
        sid = db.crear_solicitud(conn, {"nombre": "ALEX CARNICERIA"})
        db.guardar_items_solicitud(conn, sid, [
            {"material_id": mid, "descripcion": "PANEL", "unidad": "Unidad",
             "precio": 54.01, "cantidad": 27},
            {"material_id": None, "descripcion": "INVERSOR", "unidad": "Unidad",
             "precio": 2100, "cantidad": 1},
        ])
        s = db.obtener_solicitud(conn, sid)
        lista = db.lista_solicitudes(conn)
    assert s["numero"].startswith("RFQ-")
    assert len(s["items"]) == 2
    assert round(s["items"][0]["importe"], 2) == round(54.01 * 27, 2)
    assert lista[0]["n_items"] == 2

    with db.sesion() as conn:
        sid2 = db.crear_solicitud(conn, {"nombre": "OTRO"})
        s2 = db.obtener_solicitud(conn, sid2)
    assert s2["numero"].endswith("002")


def test_solicitud_pdf_sobre_la_plantilla(db_path):
    s = {"nombre": "X", "numero": "RFQ-2026-001", "fecha": "2026-11-27", "moneda": "RD$",
         "empresa": "ENPOWER SOLAR SRL", "rnc": "133-77201-9", "solicitado_por": "B",
         "correo": "a@b.com", "direccion": "Santiago",
         "items": [{"descripcion": "PANEL BIFACIAL 590W", "unidad": "Unidad", "cantidad": 27},
                   {"descripcion": "INVERSOR 12KW", "unidad": "Unidad", "cantidad": 1}]}
    pdf = solicitud_pdf.generar(s)
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 20000      # lleva la plantilla de fondo, no es una hoja vacía


# ------------------------------------------------ permisos
def test_asesor_sin_modulo_no_entra(db_path, asesor):
    with pytest.raises(HTTPException) as e:
        dashboard.solicitudes_lista(Peticion(usuario=asesor))
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        dashboard.precios_lista(Peticion(usuario=asesor))
    assert e.value.status_code == 403


def test_operador_guarda_items_por_json(db_path, dueno):
    with db.sesion() as conn:
        sid = db.crear_solicitud(conn, {"nombre": "X"})
    r = asyncio.run(dashboard.solicitud_items_guardar(
        request=Peticion(usuario=dueno, json_={"items": [
            {"descripcion": "A", "unidad": "Unidad", "precio": 10, "cantidad": 2}]}),
        sid=sid))
    assert r.status_code == 200
    with db.sesion() as conn:
        s = db.obtener_solicitud(conn, sid)
    assert len(s["items"]) == 1
    assert round(s["items"][0]["importe"], 2) == 20


def test_los_modulos_estan_registrados():
    claves = {m for m, _ in auth.MODULOS}
    assert "solicitudes" in claves
    assert "presupuestos" not in claves and "precios" not in claves
    assert "solicitudes" in auth.MODULOS_POR_ROL["soporte"]
    assert "solicitudes" not in auth.MODULOS_POR_ROL["asesor"]
