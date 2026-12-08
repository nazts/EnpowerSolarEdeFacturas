"""Pruebas del cliente Deye Cloud (app/deye.py).

Sin red: se parchea `requests.Session.post` con respuestas falsas.
"""
from __future__ import annotations

from unittest import mock

import pytest

from app import config, deye


class _Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code = status
        self._data = data
        self.text = text

    def json(self):
        return self._data


@pytest.fixture(autouse=True)
def _token_falso(monkeypatch):
    monkeypatch.delenv("DEYE_TOKEN", raising=False)
    monkeypatch.setattr(config, "DEYE_TOKEN", "tok-de-prueba")


def _planta(**kw):
    base = {"id": 7, "name": "Planta Uno", "installedCapacity": 10.5,
            "generationPower": 4532, "generationValue": 22.1,
            "generationTotal": 1000, "locationAddress": "Calle 1",
            "type": "RESIDENTIAL", "networkStatus": "NORMAL",
            "operating": True, "lastUpdateTime": 1700000000}
    base.update(kw)
    return base


def test_token_vacio_lanza_deyeerror(monkeypatch):
    monkeypatch.setattr(config, "DEYE_TOKEN", "")
    with pytest.raises(deye.DeyeError, match="DEYE_TOKEN"):
        deye._token()


def test_token_se_lee_de_config():
    assert deye._token() == "tok-de-prueba"


def test_sesion_lleva_bearer_origin_y_referer():
    s = deye._s()
    assert s.headers["Authorization"] == "Bearer tok-de-prueba"
    assert s.headers["Origin"] == deye.BASE
    assert s.headers["Referer"].startswith(deye.BASE)


def test_lista_plantas_normaliza_unidades():
    d = {"total": 1, "data": [{"station": _planta()}]}
    with mock.patch("requests.Session.post", return_value=_Resp(data=d)) as p:
        out = deye.lista_plantas()
    assert len(out) == 1
    pl = out[0]
    assert pl["pvPower"] == 4.532          # W -> kW
    assert pl["total_mwh"] == 1.0          # kWh -> MWh
    assert pl["id"] == 7
    assert pl["nombre"] == "Planta Uno"
    assert pl["capacidad_kwp"] == 10.5
    assert pl["dia_kwh"] == 22.1
    assert pl["en_linea"] is True
    # page y size también van en la query string
    url = p.call_args.args[0]
    assert "page=1" in url and "size=50" in url
    assert p.call_args.kwargs["json"]["page"] == 1


def test_lista_plantas_data_vacio_devuelve_lista_vacia():
    with mock.patch("requests.Session.post",
                    return_value=_Resp(data={"total": 0, "data": []})):
        assert deye.lista_plantas() == []


def test_lista_plantas_maneja_none():
    d = {"total": 1, "data": [{"station": _planta(generationPower=None,
                                                  generationTotal=None)}]}
    with mock.patch("requests.Session.post", return_value=_Resp(data=d)):
        pl = deye.lista_plantas()[0]
    assert pl["pvPower"] == 0.0
    assert pl["total_mwh"] is None


def test_lista_plantas_pagina_si_total_supera_50():
    p1 = {"total": 51, "data": [{"station": _planta(id=i)} for i in range(50)]}
    p2 = {"total": 51, "data": [{"station": _planta(id=99)}]}
    with mock.patch("requests.Session.post",
                    side_effect=[_Resp(data=p1), _Resp(data=p2)]) as p:
        out = deye.lista_plantas()
    assert len(out) == 51
    assert p.call_count == 2
    assert "page=2" in p.call_args_list[1].args[0]


def test_post_status_distinto_de_200_lanza_error():
    with mock.patch("requests.Session.post",
                    return_value=_Resp(status=400, text="bad request")):
        with pytest.raises(deye.DeyeError, match="HTTP 400"):
            deye._post("/x", {})


def test_post_respuesta_con_error_lanza_deyeerror():
    with mock.patch("requests.Session.post",
                    return_value=_Resp(data={"error": "token expirado"})):
        with pytest.raises(deye.DeyeError, match="token expirado"):
            deye._post("/x", {})


def test_resumen_convierte_watios_a_kw():
    d = {"generationPower": 56673, "installedCapacity": 120.0,
         "generationDay": 300.5, "generationMonth": 9000,
         "generationYear": 90000, "generationTotal": 250000}
    with mock.patch("requests.Session.post", return_value=_Resp(data=d)):
        r = deye.resumen()
    assert r["pvPower"] == 56.673
    assert r["capacidad_kwp"] == 120.0
    assert r["dia_kwh"] == 300.5
    assert r["mes_kwh"] == 9000
    assert r["anio_kwh"] == 90000
    assert r["total_kwh"] == 250000
