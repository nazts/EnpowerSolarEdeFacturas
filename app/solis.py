"""Cliente de SolisCloud (inversores Solis) para el monitoreo unificado.

Autenticacion: HMAC-SHA1 de nivel usuario (dueno/instalador), NO OAuth.

    Sign = base64(HmacSHA1(KeySecret,
               "POST\n" + Content-MD5 + "\n" + Content-Type + "\n" + Date + "\n" + Resource))
    Authorization: "API " + KeyID + ":" + Sign

Cabeceras obligatorias en cada peticion:
    Content-MD5     MD5 del body en binario, luego base64 (no hex)
    Content-Type    application/json;charset=UTF-8
    Date            GMT, formato "EEE, d MMM yyyy HH:mm:ss 'GMT'" (±15 min)
    Authorization   API {KeyID}:{Sign}

Credenciales: portal -> Servicio -> Gestion de API -> Activar.
En el .env van como SOLIS_KEY_ID y SOLIS_KEY_SECRET.

Endpoints usados (base https://www.soliscloud.com:13333):
    POST /v1/api/userStationList    plantas del usuario (paginado)
    POST /v1/api/stationDetail      detalle de una planta
    POST /v1/api/stationDay         curva de potencia del dia
    POST /v1/api/stationMonth       curva del mes
    POST /v1/api/stationYear        curva del anio
    POST /v1/api/inverterList       inversores de la cuenta

Notas:
- La pagina arranca en 1; el maximo practico por pagina es 100.
- Los datos de potencia vienen como texto en kW ("pac" en la lista,
  "dataList" con "pac" por punto en las curvas).
- El codigo 0 con `success: true` es OK; cualquier otra cosa es error.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import requests

from . import config

BASE = (getattr(config, "SOLIS_BASE", "") or "https://www.soliscloud.com:13333").rstrip("/")
RUTA_LISTA = "/v1/api/userStationList"
RUTA_DETALLE = "/v1/api/stationDetail"
RUTA_DIA = "/v1/api/stationDay"
RUTA_MES = "/v1/api/stationMonth"
RUTA_ANIO = "/v1/api/stationYear"
RUTA_INVERSORES = "/v1/api/inverterList"
_CT = "application/json;charset=UTF-8"
_TIMEOUT = 30
_cache: dict[str, Any] = {}
_TTL = 300


class SolisError(RuntimeError):
    """Falla de la API de SolisCloud."""


def disponible() -> bool:
    return bool((getattr(config, "SOLIS_KEY_ID", "") or "").strip()
                and (getattr(config, "SOLIS_KEY_SECRET", "") or "").strip())


def _post(ruta: str, cuerpo: dict) -> dict:
    if not disponible():
        raise SolisError("Falta SOLIS_KEY_ID / SOLIS_KEY_SECRET en el .env")
    texto = json.dumps(cuerpo, separators=(",", ":"))
    md5 = base64.b64encode(hashlib.md5(texto.encode("utf-8")).digest()).decode()
    fecha = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    cadena = f"POST\n{md5}\n{_CT}\n{fecha}\n{ruta}"
    firma = base64.b64encode(
        hmac.new(config.SOLIS_KEY_SECRET.strip().encode(), cadena.encode(),
                 hashlib.sha1).digest()).decode()
    cab = {
        "Content-MD5": md5,
        "Content-Type": _CT,
        "Date": fecha,
        "Authorization": f"API {config.SOLIS_KEY_ID.strip()}:{firma}",
    }
    try:
        r = requests.post(BASE + ruta, data=texto.encode("utf-8"),
                          headers=cab, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        raise SolisError(f"Sin conexión con SolisCloud: {exc}") from exc
    try:
        d = r.json()
    except ValueError:
        raise SolisError(f"Respuesta no JSON ({r.status_code}): {r.text[:120]}")
    if r.status_code == 403:
        raise SolisError(f"Credenciales rechazadas: {d.get('message') or d.get('error')}")
    if not d.get("success"):
        raise SolisError(f"{d.get('code')} {d.get('msg') or d.get('message')}")
    return d


def _num(v: Any) -> float | None:
    try:
        f = float(v)
        return f if f == f else None   # descarta NaN
    except (TypeError, ValueError):
        return None


def lista_plantas() -> list[dict]:
    """Las plantas de la cuenta, con la forma del listado unificado."""
    hace = time.time() - float(_cache.get("ts") or 0)
    if _cache.get("plantas") and hace < _TTL:
        return list(_cache["plantas"])

    salida: list[dict] = []
    pagina = 1
    while True:
        d = _post(RUTA_LISTA, {"pageNo": pagina, "pageSize": 100})
        datos = d.get("data") or {}
        regs = datos.get("records") or datos.get("page") or []
        if not regs:
            break
        for x in regs:
            # "pac" y "eday" llegan como texto en kW / kWh
            pac = _num(x.get("pac"))
            eday = _num(x.get("eday"))
            data = _num(x.get("dataTimestamp"))
            salida.append({
                "id": f"so{x.get('id')}",
                "nombre": str(x.get("stationName") or "").strip() or "Sin nombre",
                "capacidad": round(_num(x.get("capacity")) or 0.0, 2),
                "estado": "en_linea" if _num(x.get("state")) == 1 else "fuera",
                "potencia": pac or 0.0,
                "energia_hoy": eday or 0.0,
                "energia_total": _num(x.get("etotal")) or 0.0,
                "direccion": str(x.get("address") or "").strip(),
                "ultima": (datetime.fromtimestamp(data / 1000).isoformat(" ", "seconds")
                           if data else None),
                "proveedor": "solis",
                # Solis si reporta medidor de red en el modelo, pero no se
                # asume: se decide planta por planta con los campos de la curva
                "sin_medidor": True,
                "lat": _num(x.get("latitude")),
                "lon": _num(x.get("longitude")),
            })
        if len(regs) < 100:
            break
        pagina += 1
        if pagina > 20:      # tope de seguridad
            break

    _cache["plantas"] = salida
    _cache["ts"] = time.time()
    return salida


def _puntos(d: dict) -> list[dict]:
    """Normaliza la lista de puntos de una curva (viene como texto)."""
    cuerpo = d.get("data") or {}
    serie = cuerpo.get("dataList") or cuerpo.get("records") or []
    salida = []
    for x in serie:
        hora = x.get("dataTimestamp") or x.get("timeStr") or x.get("time") or ""
        if isinstance(hora, (int, float)) or str(hora).isdigit():
            hora = datetime.fromtimestamp(float(hora) / 1000).strftime("%Y-%m-%d %H:%M:%S")
        salida.append({
            "time": str(hora),
            "pvPower": _num(x.get("pac")),
            "consumoPower": _num(x.get("familyLoadPower")),
            "redPower": _num(x.get("psum")),
            "bateriaPower": _num(x.get("pbattery")),
            "soc": _num(x.get("batteryPercent")),
        })
    return salida


def serie_dia(plant_id: str | int) -> list[dict]:
    pid = str(plant_id).replace("so", "")
    hoy = date.today()
    d = _post(RUTA_DIA, {"id": pid, "time": hoy.isoformat(),
                         "timeZone": -4})   # RD, UTC-4
    return _puntos(d)


def serie_mes(plant_id: str | int) -> list[dict]:
    pid = str(plant_id).replace("so", "")
    hoy = date.today()
    d = _post(RUTA_MES, {"id": pid, "month": f"{hoy.year:04d}{hoy.month:02d}",
                         "timeZone": -4})
    return _puntos(d)


def serie_anio(plant_id: str | int, anio: int | None = None) -> list[dict]:
    pid = str(plant_id).replace("so", "")
    a = anio or date.today().year
    d = _post(RUTA_ANIO, {"id": pid, "year": f"{a:04d}", "timeZone": -4})
    return _puntos(d)


def detalle_planta(plant_id: str | int) -> dict:
    pid = str(plant_id).replace("so", "")
    d = _post(RUTA_DETALLE, {"id": pid})
    return d.get("data") or {}


def dispositivos(plant_id: str | int) -> list[dict]:
    pid = str(plant_id).replace("so", "")
    d = _post(RUTA_INVERSORES, {"stationId": pid, "pageNo": 1, "pageSize": 100})
    datos = d.get("data") or {}
    return datos.get("records") or datos.get("page") or []
