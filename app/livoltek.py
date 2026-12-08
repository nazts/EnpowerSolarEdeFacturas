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
- POST /ctrller-manager/powerstation/queryPowerFlow/<id>  -> flujo en vivo (PV/red/bat)
- POST /ctrller-manager/powerstation/sitePieGraph  -> reparto de energía del día
- POST /ctrller-manager/sample/sampleByKeyCommon   -> SERIE de 288 puntos (5 min)
- POST /ctrller-manager/powerstation/inverterSelect -> inversores del site
NOTA: `hems/station/detail` y `hems/station/powerFlow` devuelven 500
(operate.failure) — no existen en esta version del portal. Se conservan
solo como referencia historica.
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


def flujo_energia(site_id: int | str) -> dict:
    """Flujo de energía EN VIVO de un site.

    El id va en la URL, no en el body. Devuelve potencia en kW:
    pvPower, gridActivePower (negativo = exportando), loadPower,
    batteryPower, batterySOC, y updateTime.
    """
    d = _post(f"/ctrller-manager/powerstation/queryPowerFlow/{int(site_id)}", {})
    data = _data(d)
    return data if isinstance(data, dict) else {}


def reparto_dia(site_id: int | str, dia: str | None = None) -> dict:
    """Reparto de energía del día (de dónde salió y a dónde fue, en kWh).

    `dia` en formato 'YYYY-MM-DD'; por defecto hoy.
    """
    dia = dia or time.strftime("%Y-%m-%d")
    d = _post("/ctrller-manager/powerstation/sitePieGraph", {
        "id": int(site_id),
        "startTime": f"{dia} 00:00:00",
        "endTime": f"{dia} 23:59:59",
        "timeType": 1,
        "objectType": 1,
    })
    data = _data(d)
    return data if isinstance(data, dict) else {}


def serie(site_id: int | str, claves: list[str] | None = None,
          dia: str | None = None) -> dict[str, list[dict]]:
    """Serie temporal de un site, en puntos de 5 minutos (288 al día).

    A diferencia de Noor, Livoltek SÍ entrega la curva real. Devuelve
    {clave: [{datetime, value}, ...]}. Claves habituales: 'PV Power',
    'Load Power', 'Grid Power', 'Battery Power'.
    """
    dia = dia or time.strftime("%Y-%m-%d")
    claves = claves or ["PV Power"]
    d = _post("/ctrller-manager/sample/sampleByKeyCommon", {
        "id": int(site_id),
        "startTime": f"{dia} 00:00:00",
        "endTime": f"{dia} 23:59:59",
        "timeType": 0,
        "objectType": 1,
        "keys": claves,
    })
    data = _data(d) or []
    salida: dict[str, list[dict]] = {}
    for bloque in data if isinstance(data, list) else []:
        k = bloque.get("key")
        if k:
            salida[k] = bloque.get("value") or []
    return salida


def serie_rango(site_id: int | str, claves: list[str], inicio: str, fin: str,
                time_type: int = 0) -> dict[str, list[dict]]:
    """Serie de un site entre dos instantes ('YYYY-MM-DD HH:MM:SS').

    `time_type`: 0 = puntos de 5 min del día, 1 = días, 2 = meses, 3 = años.
    Devuelve {clave: [{datetime, value}, ...]}.
    """
    d = _post("/ctrller-manager/sample/sampleByKeyCommon", {
        "id": int(site_id),
        "startTime": inicio,
        "endTime": fin,
        "timeType": time_type,
        "objectType": 1,
        "keys": claves,
    })
    data = _data(d) or []
    salida: dict[str, list[dict]] = {}
    for bloque in data if isinstance(data, list) else []:
        k = bloque.get("key")
        if k:
            salida[k] = bloque.get("value") or []
    return salida


def inversores(site_id: int | str) -> list[dict]:
    """Inversores (y baterías) instalados en un site."""
    d = _post("/ctrller-manager/powerstation/inverterSelect",
              {"id": int(site_id), "seriesGroup": None})
    data = _data(d)
    return data if isinstance(data, list) else []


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
