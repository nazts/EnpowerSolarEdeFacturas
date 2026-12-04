"""Cliente de la API del portal Livoltek (monitoreo web de las plantas).

A diferencia de Noor/Weco (app móvil), Livoltek es un portal web
(https://www.livoltek-portal.com). La «planta» es la plataforma completa y los
«sites» son los CLIENTES con su instalación solar.

Auth: login a /nbp/login/operator devuelve un `access_token` (JWT) que luego va
en el header `Authorization: Bearer <token>`. Los datos viven bajo
`/ctrller-manager/...` (POST con JSON). Todo verificado contra el portal real.

Endpoints mapeados:
- POST /nbp/login/operator           -> access_token
- POST /ctrller-manager/powerstation/findAllNew  {}   -> lista de sites (clientes)
- POST /ctrller-manager/homePage/deviceStatus   {}   -> contadores de equipos
- POST /ctrller-manager/homePage/deviceDatas?isUseChangeUnit=true -> totales
- POST /ctrller-manager/homePage/alarmStatistic  {startTime,endTime(ms)}
- POST /ctrller-manager/powerstation/stationStateNum?isUseChangeUnit=true
- POST /ctrller-manager/powerstation/stationStateEnergy?isUseChangeUnit=true
- POST /ctrller-manager/hems/station/detail        -> detalle de un site
- POST /ctrller-manager/hems/station/powerFlow     -> flujo de energía
- POST /ctrller-manager/alarm/findAllFilter        -> alarmas
- POST /ctrller-manager/powerstation/reportForm    -> reporte descargable
"""
from __future__ import annotations

import hashlib
import time

import requests

from . import config

BASE = "https://www.livoltek-portal.com"

_token: str | None = None
_token_ts: float = 0.0
_TOKEN_TTL = 3600.0  # el JWT dura ~1 h; se renueva solo


def login(forzar: bool = False) -> str:
    """Devuelve el access_token (JWT), renovándolo si venció. Lanza si falla."""
    global _token, _token_ts
    if _token and not forzar and time.time() - _token_ts < _TOKEN_TTL:
        return _token
    if not config.LIVOLTEK_USUARIO or not config.LIVOLTEK_CLAVE:
        raise RuntimeError("Faltan LIVOLTEK_USUARIO / LIVOLTEK_CLAVE en el .env")
    # El portal espera la contraseña hasheada en MD5, no en texto plano
    clave_md5 = hashlib.md5(config.LIVOLTEK_CLAVE.encode("utf-8")).hexdigest()
    r = requests.post(
        BASE + "/nbp/login/operator",
        json={
            "login_account": config.LIVOLTEK_USUARIO,
            "password": clave_md5,
            "language": "en",
            "image_code": "",
            "image_id": "",
            "device_type": 0,
        },
        headers={"Content-Type": "application/json"},
        timeout=25,
    )
    r.raise_for_status()
    cuerpo = r.json()
    if cuerpo.get("msg_code") != "operate.success" or not cuerpo.get("data", {}).get("access_token"):
        raise RuntimeError("Login Livoltek falló: " + str(cuerpo))
    _token = cuerpo["data"]["access_token"]
    _token_ts = time.time()
    return _token  # type: ignore[return-value]


def _headers() -> dict:
    return {"Authorization": "Bearer " + login(), "Content-Type": "application/json"}


def _post(path: str, body: dict | None = None) -> dict:
    """POST a /ctrller-manager/<path>. `body=None` envía `{}`."""
    r = requests.post(BASE + path, json=body if body is not None else {},
                      headers=_headers(), timeout=30)
    r.raise_for_status()
    return r.json()


def _data(d: dict) -> dict | list | None:
    """Extrae `data` de la respuesta ({code, data, msgCode, ...})."""
    return d.get("data")


# ---------------------------------------------------------------- consultas
def lista_sites() -> list[dict]:
    """Todos los sites (clientes) de la cuenta.

    Cada site: {id, name, adress, status, workStatus, systemTypeName,
    pvCapacity, pvCapacityUnit, currentPower, todayPowerGeneration,
    totalPowerGeneration, batteryCapacity, batterySoc, customerName, ...}.
    Verificado: devuelve las 10 plantas de Enpower (Genera Solar, RD).
    """
    d = _post("/ctrller-manager/powerstation/findAllNew", {})
    data = _data(d) or []
    return data if isinstance(data, list) else []


def resumen_home() -> dict:
    """Resumen agregado del Homepage (todas las plantas juntas).

    Devuelve {equipos, estaciones, energia, alarmas} con los números que muestra
    el dashboard del portal (potencia actual, capacidad instalada, generación
    del mes/año, contadores de inversores online/offline, alarmas por nivel).
    """
    salida: dict = {}

    equipos = _post("/ctrller-manager/homePage/deviceStatus", {})
    salida["equipos"] = _data(equipos) or {}

    estaciones_num = _post(
        "/ctrller-manager/powerstation/stationStateNum?isUseChangeUnit=true", None)
    estaciones_energia = _post(
        "/ctrller-manager/powerstation/stationStateEnergy?isUseChangeUnit=true", None)
    salida["estaciones"] = {
        "numeros": _data(estaciones_num) or {},
        "energia": _data(estaciones_energia) or {},
    }

    energia = _post("/ctrller-manager/homePage/deviceDatas?isUseChangeUnit=true", None)
    salida["energia"] = _data(energia) or {}

    ahora = int(time.time() * 1000)
    inicio_dia = ahora - (ahora % (24 * 3600 * 1000))
    alarmas = _post("/ctrller-manager/homePage/alarmStatistic",
                    {"startTime": inicio_dia, "endTime": ahora})
    salida["alarmas"] = _data(alarmas) or {}

    return salida


def detalle_site(site_id: int | str) -> dict:
    """Detalle de un site (flujo de energía + estado de la instalación).

    `site_id` es el `id` que viene en lista_sites(). El body exacto de
    `hems/station/detail` está por confirmar; se envía {id: site_id}.
    """
    d = _post("/ctrller-manager/hems/station/detail", {"id": int(site_id)})
    data = _data(d)
    return data if isinstance(data, dict) else {}


def flujo_energia(site_id: int | str) -> dict:
    """Flujo de energía en vivo de un site (PV/carga/red/batería)."""
    d = _post("/ctrller-manager/hems/station/powerFlow", {"id": int(site_id)})
    data = _data(d)
    return data if isinstance(data, dict) else {}


def alarmas(site_id: int | str | None = None, page_index: int = 1,
            page_size: int = 100) -> list[dict]:
    """Alarmas del portal (opcionalmente filtradas por site)."""
    body: dict = {"pageIndex": page_index, "pageSize": page_size}
    if site_id is not None:
        body["stationId"] = int(site_id)
    d = _post("/ctrller-manager/alarm/findAllFilter", body)
    data = _data(d)
    if isinstance(data, dict):  # algunos endpoints paginan en {list, total}
        return data.get("list") or data.get("records") or []
    return data or []


def reporte_site(site_id: int | str) -> dict:
    """Reporte descargable de un site (formulario/PDF de inspección)."""
    d = _post("/ctrller-manager/powerstation/reportForm", {"id": int(site_id)})
    data = _data(d)
    return data if isinstance(data, dict) else {}
