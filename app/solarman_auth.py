"""Token de la Open API de Solarman con renovacion automatica.

El token del portal web (globalpro) caduca en ~1 dia y no tiene refresh:
habia que pegar cookies nuevas cada vez. La Open API oficial resuelve eso:

    POST https://globalapi.solarmanpv.com/account/v1.0/token?appId=..&language=en
         {"appSecret": "..", "email": "..", "password": "<sha256>", "orgId": 73485}
      -> {"access_token": "..", "refresh_token": "..", "expires_in": 5183999}

    POST .../account/v1.0/token?appId=..&grant_type=refresh_token
         {"appSecret": "..", "refresh_token": ".."}
      -> token nuevo, SIN volver a mandar la contrasena

- `access_token` dura ~60 dias; `refresh_token` tambien.
- Cada renovacion extiende la vigencia otros 60 dias, asi que en la
  practica no hay que volver a tocar nada mientras el sistema corra.
- El token se guarda en `data/solarman_token.json` (fuera de git) para
  que sobreviva a reinicios y no se pida uno nuevo en cada arranque.

Notas de la API:
- Las cuentas internacionales usan `globalapi.solarmanpv.com`
  (no `api.solarmanpv.com`, que rechaza).
- La contrasena va en SHA256 y en minusculas, nunca en texto plano.
- `orgId` solo se manda en cuentas Business; si no lo es, se omite.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import requests

from . import config

API = (os.environ.get("SOLARMAN_API_BASE") or "https://globalapi.solarmanpv.com").rstrip("/")
_RUTA = Path(__file__).resolve().parent.parent / "data" / "solarman_token.json"
_TIMEOUT = 25
# se renueva un poco antes de que caduque para no fallar a mitad de una carga
_MARGEN = 3600
_lock = threading.Lock()


class TokenError(RuntimeError):
    """No se pudo obtener ni renovar el token."""


def _sha256(txt: str) -> str:
    return hashlib.sha256(txt.encode("utf-8")).hexdigest().lower()


def _leer() -> dict:
    try:
        with open(_RUTA, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001  (# archivo ausente o corrupto)
        return {}


def _guardar(d: dict) -> None:
    _RUTA.parent.mkdir(parents=True, exist_ok=True)
    tmp = _RUTA.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, _RUTA)
    try:  # que no quede legible para otros usuarios del servidor
        os.chmod(_RUTA, 0o600)
    except OSError:
        pass


def _pedir(cuerpo: dict, app_id: str, extra: dict | None = None) -> dict:
    """POST al endpoint de token. Devuelve el JSON o lanza TokenError."""
    params = {"appId": app_id, "language": "en"}
    if extra:
        params.update(extra)
    r = requests.post(f"{API}/account/v1.0/token", params=params,
                      json=cuerpo, timeout=_TIMEOUT)
    try:
        d = r.json()
    except ValueError:
        raise TokenError(f"Respuesta no JSON ({r.status_code}): {r.text[:120]}")
    if not d.get("success") or not d.get("access_token"):
        raise TokenError(f"{d.get('code')} {d.get('msg') or d.get('message')} "
                         f"(HTTP {r.status_code})")
    return d


def _credenciales(alias: str) -> dict:
    """appId / appSecret / email / password / orgId segun el alias."""
    suf = "" if alias == "cs" else "_2"
    app_id = (os.environ.get(f"SOLARMAN_APP_ID{suf}")
              or getattr(config, f"SOLARMAN_APP_ID{suf}", "") or "").strip()
    secreto = (os.environ.get(f"SOLARMAN_APP_SECRET{suf}")
               or getattr(config, f"SOLARMAN_APP_SECRET{suf}", "") or "").strip()
    correo = (os.environ.get(f"SOLARMAN_USUARIO{suf}")
              or getattr(config, f"SOLARMAN_USUARIO{suf}", "") or "").strip()
    clave = (os.environ.get(f"SOLARMAN_CLAVE{suf}")
             or getattr(config, f"SOLARMAN_CLAVE{suf}", "") or "").strip()
    org = (os.environ.get(f"SOLARMAN_ORG_ID{suf}")
           or getattr(config, f"SOLARMAN_ORG_ID{suf}", "") or "")
    return {"appId": app_id, "appSecret": secreto, "usuario": correo,
            "clave": clave, "orgId": str(org).strip()}


def disponible(alias: str = "cs") -> bool:
    """True si hay appId + appSecret configurados para ese alias."""
    c = _credenciales(alias)
    return bool(c["appId"] and c["appSecret"])


def _nuevo(alias: str, c: dict) -> dict:
    """Token nuevo con usuario y contrasena (solo la primera vez o si expira)."""
    cuerpo = {"appSecret": c["appSecret"],
              "email": c["usuario"],
              "password": _sha256(c["clave"])}
    if c["orgId"]:
        cuerpo["orgId"] = int(c["orgId"]) if c["orgId"].isdigit() else c["orgId"]
    d = _pedir(cuerpo, c["appId"])
    return {
        "access_token": d["access_token"],
        "refresh_token": d.get("refresh_token") or "",
        "expira": time.time() + float(d.get("expires_in") or 5184000),
    }


def _renovar(alias: str, c: dict, refresh: str) -> dict:
    d = _pedir({"appSecret": c["appSecret"], "refresh_token": refresh},
               c["appId"], {"grant_type": "refresh_token"})
    return {
        "access_token": d["access_token"],
        "refresh_token": d.get("refresh_token") or refresh,
        "expira": time.time() + float(d.get("expires_in") or 5184000),
    }


def token(alias: str = "cs", forzar: bool = False) -> str:
    """Token valido para el alias ('cs' u 'org2'); lo renueva si hace falta.

    Orden: cache en disco -> refresh_token -> usuario/contrasena.
    """
    with _lock:
        guardado = _leer()
        actual = guardado.get(alias) or {}
        if (not forzar and actual.get("access_token")
                and float(actual.get("expira") or 0) - _MARGEN > time.time()):
            return actual["access_token"]

        c = _credenciales(alias)
        if not (c["appId"] and c["appSecret"]):
            raise TokenError(f"Falta SOLARMAN_APP_ID/SECRET para '{alias}' en el .env")

        datos = None
        # 1) renovar sin contrasena (lo normal)
        if actual.get("refresh_token"):
            try:
                datos = _renovar(alias, c, actual["refresh_token"])
            except TokenError:
                datos = None   # el refresh vencio: se vuelve a pedir con usuario
        # 2) pedir de cero
        if datos is None:
            if not (c["usuario"] and c["clave"]):
                raise TokenError(f"Falta SOLARMAN_USUARIO/CLAVE para '{alias}' en el .env")
            datos = _nuevo(alias, c)

        guardado[alias] = datos
        _guardar(guardado)
        return datos["access_token"]


def olvidar(alias: str) -> None:
    """Borra el token guardado (util si quedo en un estado raro)."""
    with _lock:
        d = _leer()
        d.pop(alias, None)
        _guardar(d)


def estado() -> dict:
    """Resumen legible para diagnostico: sin exponer el token."""
    guardado = _leer()
    salida = {}
    for alias in ("cs", "org2"):
        d = guardado.get(alias) or {}
        exp = float(d.get("expira") or 0)
        salida[alias] = {
            "configurado": disponible(alias),
            "tiene_token": bool(d.get("access_token")),
            "vence_en_dias": round((exp - time.time()) / 86400, 1) if exp else None,
        }
    return salida
