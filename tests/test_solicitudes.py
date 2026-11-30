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


def _endpoint(method, path):
    """Devuelve la función de ruta que matchea (FULL) el path, o None."""
    from starlette.routing import Match

    for r in dashboard.app.routes:
        if not hasattr(r, "matches"):
            continue
        scope = {"type": "http", "method": method, "path": path,
                 "headers": [], "query_string": b"", "path_params": {},
                 "app": dashboard.app, "router": dashboard.app.router}
        try:
            match, _ = r.matches(scope)
        except Exception:  # noqa: BLE001
            continue
        if match == Match.FULL:
            return getattr(r, "endpoint", None)
    return None


def test_las_rutas_fijas_no_quedan_tapadas_por_las_dinamicas():
    # regresión: /solicitudes/precios caía en /solicitudes/{sid} y daba 422
    assert _endpoint("GET", "/solicitudes/precios") is dashboard.precios_lista
    assert _endpoint("POST", "/solicitudes/precios") is dashboard.precios_guardar
    assert _endpoint("GET", "/solicitudes/5.pdf") is dashboard.solicitud_pdf
    assert _endpoint("GET", "/solicitudes/5") is dashboard.solicitud_editar
    assert _endpoint("POST", "/solicitudes/5/items") is dashboard.solicitud_items_guardar
    assert _endpoint("POST", "/solicitudes/precios/3/precio") is dashboard.precio_nuevo


def test_empresa_y_rnc_son_fijos_y_el_correo_se_edita(db_path):
    from app import config

    with db.sesion() as conn:
        sid = db.crear_solicitud(conn, {"nombre": "X"})
        s = db.obtener_solicitud(conn, sid)
    assert s["empresa"] == config.EMPRESA_NOMBRE
    assert s["rnc"] == config.EMPRESA_RNC

    with db.sesion() as conn:
        # aunque mandes otros valores, se conservan los fijos
        db.actualizar_solicitud(conn, sid, {"nombre": "X", "empresa": "OTRA",
                                            "rnc": "999", "correo": "otro@correo.com"})
        s = db.obtener_solicitud(conn, sid)
    assert s["empresa"] == config.EMPRESA_NOMBRE
    assert s["rnc"] == config.EMPRESA_RNC
    assert s["correo"] == "otro@correo.com"      # el correo sí se puede cambiar


def test_importar_excel_siembra_precios_y_solicitudes(db_path, tmp_path):
    import openpyxl

    from app import gestion_import

    ruta = tmp_path / "gestion.xlsx"
    wb = openpyxl.Workbook()
    precios = wb.active
    precios.title = "PRECIOS"
    precios.append(["NOMBRE", "B", "C", "D", "E", "F"])
    precios.append(["PANEL BIFACIAL 590W", 45.77, 8.24, 54.01, 1.18, 54.01])
    precios.append(["TORNILLO", 8.05, 1.45, 9.5, 1.18, 9.5])
    cliente = wb.create_sheet("ALEX CARNICERIA")
    cliente.cell(2, 1, "GESTION DE COSTOS")
    for c, v in ((1, "MATERIALES"), (2, "PRECIO"), (3, "CANT"), (4, "IMPORTE"),
                 (6, "EQUIPOS"), (7, "PRECIO"), (8, "CANT"), (9, "IMPORTE")):
        cliente.cell(3, c, v)
    cliente.cell(4, 1, "TORNILLO"); cliente.cell(4, 2, 9.5); cliente.cell(4, 3, 48)
    cliente.cell(4, 6, "PANEL BIFACIAL 590W"); cliente.cell(4, 7, 54.01)
    cliente.cell(4, 8, 27)
    wb.save(ruta)

    with db.sesion() as conn:
        res = gestion_import.importar(conn, ruta)
        materiales = db.lista_materiales(conn)
        solicitudes = db.lista_solicitudes(conn)
    assert res["precios"] == 2
    assert res["solicitudes"] == 1
    assert {m["nombre"] for m in materiales} == {"PANEL BIFACIAL 590W", "TORNILLO"}
    assert solicitudes[0]["nombre"] == "ALEX CARNICERIA"
    assert solicitudes[0]["n_items"] == 2
    # los renglones quedan enlazados al material del inventario
    with db.sesion() as conn:
        s = db.obtener_solicitud(conn, solicitudes[0]["id"])
    assert s["items"][0]["material_id"] is not None


# ---------------------------------------------------------------- suplidores
def test_suplidor_se_crea_y_se_actualiza_por_nombre(db_path):
    with db.sesion() as conn:
        a = db.guardar_suplidor(conn, "SUNIX", "buen precio")
        b = db.guardar_suplidor(conn, "SUNIX", "tarda en entregar")   # mismo nombre: actualiza
        assert a == b
        sup = db.lista_suplidores(conn)
    assert len(sup) == 1 and sup[0]["nombre"] == "SUNIX"
    assert sup[0]["nota"] == "tarda en entregar"


def test_el_precio_guarda_su_suplidor_y_la_comparacion_lo_muestra(db_path):
    with db.sesion() as conn:
        sup_a = db.guardar_suplidor(conn, "SUNIX")
        sup_b = db.guardar_suplidor(conn, "WECO")
        mid = db.guardar_material(conn, {"nombre": "PANEL 590W", "precio": 50,
                                         "suplidor_id": sup_a})
        db.agregar_precio(conn, mid, 45, suplidor_id=sup_b)   # otro suplidor, más barato
        sid = db.crear_solicitud(conn, {"nombre": "PRUEBA COMPARAR"})
        db.guardar_items_solicitud(conn, sid, [
            {"descripcion": "PANEL 590W", "precio": 45, "cantidad": 10,
             "material_id": mid}])

        filas = db.comparacion_precios(conn)
        solo_sunix = db.comparacion_precios(conn, suplidor_id=sup_a)
        s = db.obtener_solicitud(conn, sid)

    assert {(f["suplidor"], f["precio"]) for f in filas} == {("SUNIX", 50.0), ("WECO", 45.0)}
    assert all(f["suplidor"] == "SUNIX" for f in solo_sunix)
    # el material aparece usado en la solicitud creada
    assert any(s["numero"] in f["solicitudes"] for f in filas)


def test_eliminar_suplidor_deja_los_precios_sin_suplidor(db_path):
    with db.sesion() as conn:
        sup = db.guardar_suplidor(conn, "TEMPORAL")
        mid = db.guardar_material(conn, {"nombre": "CABLE", "precio": 5, "suplidor_id": sup})
        db.eliminar_suplidor(conn, sup)
        hist = db.historial_precios(conn, mid)
    assert hist[0]["suplidor_id"] is None and hist[0]["suplidor"] is None
