"""Pruebas del cliente Livoltek (app/livoltek.py).

Sin credenciales en .env, login() debe fallar con un RuntimeError claro y las
funciones deben poder importarse. La API real se verifica aparte, con las
credenciales en el .env (no se prueban llamadas de red en la suite).
"""
from __future__ import annotations

import pytest

from app import config, livoltek


def test_config_expone_claves_livoltek():
    assert hasattr(config, "LIVOLTEK_USUARIO")
    assert hasattr(config, "LIVOLTEK_CLAVE")


def test_login_sin_credenciales_lanza_error(monkeypatch):
    monkeypatch.setattr(config, "LIVOLTEK_USUARIO", "")
    monkeypatch.setattr(config, "LIVOLTEK_CLAVE", "")
    livoltek._token = None  # evita token cacheado
    with pytest.raises(RuntimeError, match="LIVOLTEK_USUARIO"):
        livoltek.login(forzar=True)


def test_headers_incluyen_bearer(monkeypatch):
    monkeypatch.setattr(livoltek, "login", lambda: "abc123")
    h = livoltek._headers()
    assert h["Authorization"] == "Bearer abc123"


def test_data_extrae_data():
    assert livoltek._data({"code": None, "data": [1, 2], "msgCode": "ok"}) == [1, 2]
    assert livoltek._data({"code": None, "data": None}) is None


def test_lista_sites_parsea_respuesta(monkeypatch):
    fake = {"code": None, "data": [{"id": 1, "name": "Techcomm"}]}

    def _post_fake(path, body=None):
        return fake

    monkeypatch.setattr(livoltek, "_post", _post_fake)
    assert livoltek.lista_sites() == [{"id": 1, "name": "Techcomm"}]


def test_lista_sites_data_vacia_devuelve_lista(monkeypatch):
    monkeypatch.setattr(livoltek, "_post", lambda *a, **k: {"code": None, "data": []})
    assert livoltek.lista_sites() == []
