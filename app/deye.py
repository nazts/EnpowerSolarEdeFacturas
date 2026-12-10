"""Cliente del portal Deye Cloud (data center Americas / us1).

Autenticación: el portal guarda un JWT de larga duración en
`localStorage.deyeTokenKey`; ese mismo Bearer sirve para las llamadas a
`/maintain-s/...` sin cookies. Se guarda en `.env` como `DEYE_TOKEN` y se
puede regenerar haciendo login en https://us1.deyecloud.com/login
"""
from __future__ import annotations

import os
from typing import Any

import requests

from . import config

BASE = (os.environ.get("DEYE_BASE") or getattr(config, "DEYE_BASE", "")
        or "https://us1.deyecloud.com").rstrip("/")
_TIMEOUT = 30


class DeyeError(RuntimeError):
    """Falla del portal de Deye Cloud."""


def _token() -> str:
    # el .env lo carga app.config, no os.environ
    tk = (os.environ.get("DEYE_TOKEN") or getattr(config, "DEYE_TOKEN", "") or "").strip()
    if not tk:
        raise DeyeError("Falta DEYE_TOKEN en el .env")
    return tk


def _s() -> requests.Session:
    # sesion nueva por llamada: reutilizarla entre peticiones devolvia 400
    s = requests.Session()
    s.headers.update({
        "Authorization": "Bearer " + _token(),
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
        "Accept": "application/json, text/plain, */*",
        "Origin": BASE,
        "Referer": BASE + "/business/maintain/plant",
    })
    return s


def _post(path: str, body: dict[str, Any]) -> Any:
    r = _s().post(BASE + path, json=body, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise DeyeError(f"Deye {path} -> HTTP {r.status_code}: {r.text[:160]}")
    d = r.json()
    if isinstance(d, dict) and d.get("error"):
        raise DeyeError(f"Deye {path}: {d.get('error')}")
    return d


def _get(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET autenticado. Varios endpoints del portal solo aceptan GET."""
    r = _s().get(BASE + path, params=params or {}, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise DeyeError(f"Deye {path} -> HTTP {r.status_code}: {r.text[:160]}")
    return r.json()


def lista_plantas() -> list[dict]:
    """Plantas de la cuenta con sus datos del día."""
    # el endpoint EXIGE page/size tambien en la query string
    d = _post("/maintain-s/operating/station/v2/search?page=1&size=50",
              {"page": 1, "size": 50, "orderBy": "", "orderType": "",
               "stationStatus": []})
    filas = list(d.get("data") or [])
    # el portal topa en 50 por pagina: pedir las que falten
    total = int(d.get("total") or 0)
    p = 2
    while len(filas) < total and p <= 20:
        dd = _post(f"/maintain-s/operating/station/v2/search?page={p}&size=50",
                   {"page": p, "size": 50, "orderBy": "", "orderType": "",
                    "stationStatus": []})
        lote = dd.get("data") or []
        if not lote:
            break
        filas.extend(lote)
        p += 1
    salida = []
    for f in filas:
        s = f.get("station") or f
        salida.append({
            "id": s.get("id"),
            "nombre": s.get("name") or f"Planta {s.get('id')}",
            "capacidad_kwp": s.get("installedCapacity"),
            # generationPower viene en W
            "pvPower": round((s.get("generationPower") or 0) / 1000.0, 3),
            "dia_kwh": s.get("generationValue"),
            "total_mwh": (round(s.get("generationTotal") / 1000.0, 2)
                          if s.get("generationTotal") else None),
            "direccion": s.get("locationAddress"),
            "tipo": s.get("type"),
            "estado": s.get("networkStatus"),
            "en_linea": s.get("operating") is True,
            "actualizado": s.get("lastUpdateTime"),
            # consumo de la casa: el portal lo trae en el mismo listado
            "consumo_kw": (round((s.get("usePower") or 0) / 1000.0, 3)
                           if s.get("usePower") is not None else None),
            "consumo_dia_kwh": s.get("useMonth"),
            "tarifa_red": s.get("gridInterconnectionType"),
        })
    return salida


def flujo_energia(site_id: int | str) -> dict:
    """Flujo de energia en vivo de una planta.

    `/maintain-s/fast/system/{id}` entrega potencia solar, consumo, red y
    bateria (SOC incluido) en la misma respuesta. Las potencias vienen en W y
    pueden ser negativas: en bateria/red el signo indica el sentido.
    """
    d = _get(f"/maintain-s/fast/system/{int(site_id)}")
    if not isinstance(d, dict) or not d.get("systemId"):
        return {}

    def _kw(clave: str) -> float | None:
        v = d.get(clave)
        return round(float(v) / 1000.0, 3) if isinstance(v, (int, float)) else None

    def _numero(clave: str) -> float | None:
        v = d.get(clave)
        return round(float(v), 2) if isinstance(v, (int, float)) else None

    return {
        "solar_kw": _kw("generationPower"),
        "solar_kwh": _numero("generationValue"),
        "solar_total_kwh": _numero("generationUploadTotal"),
        "consumo_kw": _kw("usePower"),
        "consumo_kwh": _numero("useValue"),
        "consumo_total_kwh": _numero("useUploadTotal"),
        "red_kw": _kw("gridPower"),
        "red_kwh": _numero("gridValue"),
        "compra_kw": _kw("buyPower"),
        "compra_kwh": _numero("buyValue"),
        "compra_total_kwh": _numero("buyUploadTotal"),
        # bateria: chargePower y dischargePower llegan negativos cuando aplican
        "bateria_kw": _kw("batteryPower"),
        "carga_kw": _kw("chargePower"),
        "descarga_kw": _kw("dischargePower"),
        "carga_kwh": _numero("chargeValue"),
        "descarga_kwh": _numero("dischargeValue"),
        "carga_total_kwh": _numero("chargeUploadTotal"),
        "descarga_total_kwh": _numero("dischargeUploadTotal"),
        "soc": _numero("batterySoc"),
        "voltaje_bateria": _numero("batteryBv"),
        "estado_bateria": d.get("batteryStatus"),
        "estado_red": d.get("wireStatus"),
        "autoconsumo_pct": _numero("useRatio"),
        "ratio_solar_pct": _numero("generationRatio"),
        "actualizado": d.get("lastUpdateTime"),
        # que series trae de verdad esta planta
        "tiene_consumo": d.get("usePower") is not None or d.get("useValue") is not None,
        "tiene_red": d.get("gridPower") is not None or d.get("gridValue") is not None,
        "tiene_bateria": (d.get("batterySoc") is not None
                          or d.get("batteryPower") is not None
                          or d.get("batteryStatus") is not None),
    }


def historico_dias(site_id: int | str, anio: int, mes: int) -> list[dict]:
    """Totales energia por dia del mes indicado.

    `/history/power/{id}/stats/month` devuelve `records` (un objeto por dia) y
    `statistics` (el total del mes). Cada dia trae generacion, consumo, red,
    compra y el movimiento de bateria en kWh.
    """
    d = _get(f"/maintain-s/history/power/{int(site_id)}/stats/month",
             {"stationId": int(site_id), "year": int(anio), "month": int(mes)})
    filas = d.get("records") or []
    salida = []
    for r in filas:
        salida.append({
            "fecha": f"{int(r.get('year', anio)):04d}-{int(r.get('month', mes)):02d}-"
                     f"{int(r.get('day') or 0):02d}",
            "dia": r.get("day"),
            "solar_kwh": r.get("generationValue"),
            "consumo_kwh": r.get("useValue"),
            "red_kwh": r.get("gridValue"),
            "compra_kwh": r.get("buyValue"),
            "carga_kwh": r.get("chargeValue"),
            "descarga_kwh": r.get("dischargeValue"),
            "autoconsumo_pct": r.get("useRatio"),
            "ratio_solar_pct": r.get("generationRatio"),
        })
    return salida


def totales_mes(site_id: int | str, anio: int, mes: int) -> dict:
    """Totales agregados del mes (lo mismo que el bloque `statistics`)."""
    d = _get(f"/maintain-s/history/power/{int(site_id)}/stats/month",
             {"stationId": int(site_id), "year": int(anio), "month": int(mes)})
    s = d.get("statistics") or {}
    return {
        "solar_kwh": s.get("generationValue"),
        "consumo_kwh": s.get("useValue"),
        "red_kwh": s.get("gridValue"),
        "compra_kwh": s.get("buyValue"),
        "carga_kwh": s.get("chargeValue"),
        "descarga_kwh": s.get("dischargeValue"),
        "autoconsumo_pct": s.get("useRatio"),
        "ratio_solar_pct": s.get("generationRatio"),
    }


def serie_dia(site_id: int | str) -> list[dict]:
    """Curva de potencia solar de hoy en tramos de 5 min, en kW.

    El portal solo publica la serie de generacion en este endpoint; consumo,
    red y bateria llegan como total del dia, no como curva.
    """
    import datetime as _dt
    d = _post("/maintain-s/history/power/day/overview", {"stationIds": [int(site_id)]})
    lst = (d[0] or {}).get("generationPowerList") or [] if d else []
    porClave: dict[str, dict] = {}
    for pt in lst:
        ts = pt.get("dateTime")
        v = pt.get("generationPower")
        if ts is None or not isinstance(v, (int, float)):
            continue
        t = _dt.datetime.fromtimestamp(ts)
        t = t.replace(minute=(t.minute // 5) * 5, second=0, microsecond=0)
        k = t.strftime("%Y-%m-%d %H:%M:%S")
        kw = round(float(v) / 1000.0, 3)
        if k not in porClave or kw > porClave[k]["pvPower"]:
            porClave[k] = {"time": k, "pvPower": kw}
    return [porClave[k] for k in sorted(porClave)]


def historico_year(site_id: int | str, anio: int) -> list[dict]:
    """Totales por mes del anio indicado."""
    d = _get(f"/maintain-s/history/power/{int(site_id)}/stats/year",
             {"stationId": int(site_id), "year": int(anio)})
    filas = d.get("records") or []
    salida = []
    for r in filas:
        mes = int(r.get("month") or 0)
        if not mes:
            continue
        salida.append({
            "mes": mes,
            "clave": f"{int(r.get('year', anio)):04d}-{mes:02d}",
            "solar_kwh": r.get("generationValue"),
            "consumo_kwh": r.get("useValue"),
            "red_kwh": r.get("gridValue"),
            "compra_kwh": r.get("buyValue"),
            "carga_kwh": r.get("chargeValue"),
            "descarga_kwh": r.get("dischargeValue"),
            "autoconsumo_pct": r.get("useRatio"),
            "ratio_solar_pct": r.get("generationRatio"),
        })
    return salida


def resumen() -> dict:
    """Totales de la cuenta: potencia, capacidad y producción."""
    d = _post("/maintain-s/operating/station/generation/summary", {})
    return {
        "pvPower": round((d.get("generationPower") or 0) / 1000.0, 3),
        "capacidad_kwp": d.get("installedCapacity"),
        "dia_kwh": d.get("generationDay"),
        "mes_kwh": d.get("generationMonth"),
        "anio_kwh": d.get("generationYear"),
        "total_kwh": d.get("generationTotal"),
    }


def curva_dia(site_id: int | str) -> list[dict]:
    """Curva de potencia solar de hoy, en tramos de 5 min.

    El endpoint ignora la fecha: siempre entrega el dia en curso.
    Devuelve [{time, pvPower}] con la potencia en kW.
    """
    import datetime as _dt
    d = _post("/maintain-s/history/power/day/overview",
              {"stationIds": [int(site_id)]})
    lst = (d[0] or {}).get("generationPowerList") or [] if d else []
    porClave: dict[str, dict] = {}
    for pt in lst:
        ts = pt.get("dateTime")
        v = pt.get("generationPower")
        if ts is None or not isinstance(v, (int, float)):
            continue
        # el front agrupa en tramos de 5 min: redondear o ninguna clave coincide
        t = _dt.datetime.fromtimestamp(ts)
        t = t.replace(minute=(t.minute // 5) * 5, second=0, microsecond=0)
        k = t.strftime("%Y-%m-%d %H:%M:%S")
        kw = round(float(v) / 1000.0, 3)
        if k not in porClave or kw > porClave[k]["pvPower"]:
            porClave[k] = {"time": k, "pvPower": kw}
    return [porClave[k] for k in sorted(porClave)]
