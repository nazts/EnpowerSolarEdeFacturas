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
