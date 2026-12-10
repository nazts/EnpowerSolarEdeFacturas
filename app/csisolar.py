"""Portal CSI Solar (Canadian Solar SmartEnergy) - region Internacional.

API descubierta leyendo los JS del propio portal (dist/js/chunk-*.js),
no adivinando parametros:

  base     https://sep-api.csisolar.com/api
  auth     Authorization: Bearer <localStorage.token>
  listado  POST /bps/plant/page          {currentPage, pageSize, data:{}}
  series   POST /bps/plant/searchItem    {itemTypeSearch:"PLANT"}
  curva    POST /bps/data/search         {plantId, period:1, itemKeys, time}

Claves de serie DIA: plant_apo (solar W), load_p (consumo W),
meter_p (red) y storage_p (bateria). El portal NO expone SOC.
Las plantas de esta cartera son inversores sin medidor: meter_p y
storage_p llegan siempre en null, asi que no se dibujan.
"""

from __future__ import annotations

import datetime
import time

import requests

from . import config

BASE = "https://sep-api.csisolar.com/api"
ORIGEN = "https://smartenergy-gl.csisolar.com"
APP_VERSION = "2.3.3"

# el token dura poco: se refresca solo cuando la API contesta 401
_cache: dict[str, object] = {"token": None, "ts": 0.0, "plantas": [], "plantas_ts": 0.0}
_TOKEN_VIDA = 1800  # 30 min


class SinCredenciales(RuntimeError):
    """Faltan CSI_USUARIO / CSI_CLAVE en el .env."""


def _cabeceras(token: str) -> dict:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "Accept-Language": "es",
        "appVersion": APP_VERSION,
        "Origin": ORIGEN,
        "Referer": ORIGEN + "/dist/index.html",
    }


def login() -> str:
    """Autentica y devuelve el token.

    OJO: el portal cifra la clave en el navegador (funcion JS del front),
    asi que esto solo funciona si el portal acepta la clave en claro.
    Si falla, usar CSI_TOKEN en el .env (se saca de localStorage.token).
    """
    usuario = getattr(config, "CSI_USUARIO", "") or ""
    clave = getattr(config, "CSI_CLAVE", "") or ""
    directo = getattr(config, "CSI_TOKEN", "") or ""
    if directo:
        return directo
    if not usuario or not clave:
        raise SinCredenciales("faltan CSI_USUARIO / CSI_CLAVE en .env")
    r = requests.post(
        f"{BASE}/ups/user/login",
        json={"username": usuario, "password": clave, "region": "GLOBAL"},
        headers={"Content-Type": "application/json", "Origin": ORIGEN,
                 "Accept-Language": "es", "appVersion": APP_VERSION},
        timeout=30,
    )
    d = r.json()
    if d.get("code") != 200:
        raise RuntimeError(f"login CSI rechazado: {d.get('msg') or d.get('code')}")
    datos = d.get("data") or {}
    tk = datos.get("token") or datos.get("accessToken") or ""
    if not tk:
        raise RuntimeError("login CSI sin token en la respuesta")
    _cache["token"] = tk
    _cache["ts"] = time.time()
    return tk


def _token() -> str:
    tk = _cache.get("token")
    if tk and (time.time() - float(_cache.get("ts") or 0)) < _TOKEN_VIDA:
        return str(tk)
    return login()


def _post(ruta: str, cuerpo: dict) -> dict:
    """POST con refresco automatico de token si la API dice 401."""
    for intento in (0, 1):
        tk = _token()
        r = requests.post(f"{BASE}{ruta}", json=cuerpo, headers=_cabeceras(tk), timeout=45)
        d = r.json()
        if d.get("code") == 401 and intento == 0:
            _cache["token"] = None
            continue
        return d
    return {"code": 401, "data": None}


def _get(ruta: str) -> dict:
    """GET con refresco de token igual que `_post`."""
    for intento in (0, 1):
        tk = _token()
        r = requests.get(f"{BASE}{ruta}", headers=_cabeceras(tk), timeout=45)
        d = r.json()
        if d.get("code") == 401 and intento == 0:
            _cache["token"] = None
            continue
        return d
    return {"code": 401, "data": None}


def detalle_planta(plant_id: str | int) -> dict:
    """Ficha completa; este endpoint SI trae direccion limpia y coordenadas."""
    pid = str(plant_id).replace("cs", "")
    d = _get(f"/bps/plant/detail?plantId={pid}")
    if d.get("code") != 200:
        return {}
    x = d.get("data") or {}
    return {
        "direccion": str(x.get("address") or "").strip(),
        "lat": x.get("latitude"),
        "lon": x.get("longitude"),
    }


def lista_plantas() -> list[dict]:
    """Las 33 plantas, con la forma que espera el listado unificado."""
    hace = time.time() - float(_cache.get("plantas_ts") or 0)
    if _cache.get("plantas") and hace < 300:
        return list(_cache["plantas"])  # type: ignore[arg-type]  # noqa: E501

    d = _post("/bps/plant/page", {"currentPage": 1, "pageSize": 200, "data": {}})
    if d.get("code") != 200:
        return []
    regs = ((d.get("data") or {}).get("records")) or []

    salida = []
    for x in regs:
        cap = x.get("capacity")
        salida.append({
            "id": f"cs{x.get('plantId')}",
            "nombre": str(x.get("plantName") or "").strip() or "Sin nombre",
            "capacidad": round(float(cap), 2) if isinstance(cap, (int, float)) else 0.0,
            "estado": "en_linea" if x.get("allDeviceOnLine") else "fuera",
            "potencia": x.get("realTimePower") or 0.0,
            "energia_hoy": x.get("dayElectric") or 0.0,
            "energia_total": x.get("totalElectric") or 0.0,
            # el campo address suele traer un link de Google Maps, no una direccion
            "direccion": str(x.get("address") or "").strip(),
            "ultima": x.get("lastReportTime"),
            "proveedor": "csi",
            "sin_medidor": True,   # esta cartera no tiene medidor fisico
            "lat": x.get("latitude"),
            "lon": x.get("longitude"),
        })
    _cache["plantas"] = salida
    _cache["plantas_ts"] = time.time()
    return salida


def serie_dia(plant_id: str | int) -> list[dict]:
    """Curva del dia: solar y consumo (red y bateria si la planta los tuviera).

    period=1 es el dia; time va como YYYYMMDD.
    """
    pid = str(plant_id).replace("cs", "")
    hoy = datetime.date.today().strftime("%Y%m%d")
    claves = "plant_apo,load_p,meter_p,storage_p"
    d = _post("/bps/data/search",
              {"plantId": pid, "period": 1, "itemKeys": claves, "time": hoy})
    if d.get("code") != 200:
        return []
    pts = ((d.get("data") or {}).get("plant") or {}).get("data") or []

    salida = []
    for x in pts:
        hora = x.get("device_time") or ""
        if not hora:
            continue

        def num(clave):
            v = x.get(clave)
            return round(float(v), 3) if isinstance(v, (int, float)) else None

        salida.append({
            "time": hora,
            "pvPower": num("plant_apo"),
            "consumoPower": num("load_p"),
            # el portal da la red al reves que Solarman: se unifica
            "redPower": (-num("meter_p")) if num("meter_p") is not None else None,
            "bateriaPower": num("storage_p"),
        })
    return salida
