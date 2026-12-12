"""Cliente del portal Solarman (Solarman Business / globalpro).

Autenticación: el portal guarda un JWT en la cookie `tokenKey`; ese mismo valor
sirve como `Authorization: bearer <token>` en `/maintain-s/...`. Se guarda en
`.env` como `SOLARMAN_TOKEN`.

IMPORTANTE: la cuenta tiene VARIAS organizaciones y cada una trae su propia
cartera de plantas (sin solapamiento). Un token solo ve la organización a la
que pertenece; para ver todas hay que guardar un token por organización:

    SOLARMAN_TOKEN   -> organización 73485 (Canadian Solar, 140 plantas)
    SOLARMAN_TOKEN2  -> organización 53389 (33 plantas)

El login del portal está detrás de Cloudflare Turnstile: no se automatiza, el
token se obtiene pasando el captcha a mano y exportando las cookies.
"""
from __future__ import annotations

import datetime

import os
from typing import Any

import requests

from . import config, solarman_auth

BASE = (os.environ.get("SOLARMAN_BASE") or getattr(config, "SOLARMAN_BASE", "")
        or "https://globalpro.solarmanpv.com").rstrip("/")
_TIMEOUT = 30


class SolarmanError(RuntimeError):
    """Falla del portal Solarman."""


def _tokens() -> list[tuple[str, str]]:
    """[(alias, token), ...] de las organizaciones configuradas.

    Prefiere la Open API (token de ~60 dias que se renueva solo). Si esa
    app no esta configurada, cae al token del portal pegado en el .env,
    que sigue sirviendo como respaldo temporal.
    """
    salida = []
    for alias in ("cs", "org2"):
        if solarman_auth.disponible(alias):
            try:
                salida.append((alias, solarman_auth.token(alias)))
                continue
            except solarman_auth.TokenError as exc:
                # no se corta el listado entero por una org: se intenta la
                # cookie de respaldo si existe
                _log_aviso(f"Open API {alias}: {exc}")

    primero = (os.environ.get("SOLARMAN_TOKEN")
               or getattr(config, "SOLARMAN_TOKEN", "") or "").strip()
    segundo = (os.environ.get("SOLARMAN_TOKEN2")
               or getattr(config, "SOLARMAN_TOKEN2", "") or "").strip()
    if primero and not any(a == "cs" for a, _ in salida):
        salida.append(("cs", primero))
    if segundo and not any(a == "org2" for a, _ in salida):
        salida.append(("org2", segundo))
    if not salida:
        raise SolarmanError(
            "Sin credenciales de Solarman: configura SOLARMAN_APP_ID/SECRET "
            "(Open API) o SOLARMAN_TOKEN en el .env")
    return salida


def _log_aviso(txt: str) -> None:
    import logging
    logging.getLogger(__name__).warning(txt)


def _s(token: str) -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "Authorization": "bearer " + token,
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
        "Accept": "application/json, text/plain, */*",
        "Origin": BASE,
        "Referer": BASE + "/station",
    })
    s.cookies.set("tokenKey", token, domain=".globalpro.solarmanpv.com")
    return s


def _get(token: str, path: str) -> Any:
    """GET contra la API de Solarman."""
    s = _s(token)
    r = s.get(f"{BASE}{path}", timeout=25)
    r.raise_for_status()
    return r.json()


def _post(token: str, path: str, body: dict[str, Any]) -> Any:
    r = _s(token).post(BASE + path, json=body, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise SolarmanError(f"Solarman {path} -> HTTP {r.status_code}: {r.text[:160]}")
    return r.json()


# Capacidades corregidas a mano. El portal las tiene con el numero de contrato
# o el consumo mensual en el campo de potencia (3300, 813.78, 1627.56, 1309.44).
# El valor se estimo con la generacion diaria real y la mediana de la cartera
# (2.64 kWh/dia por kWp sobre 150 plantas validas) y cuadra con plantas gemelas.
CAPACIDADES_CORREGIDAS = {
    3268762: 13.11,     # Luis Castillo (Colmado) - decia 3300.00
    3268775: 8.64,      # Luis Castillo (Casa)    - decia 813.78
    3269657: 13.03,     # ANTONIO ESPINAL ESPINAL - decia 1627.56
    65754326: 13.22,    # Johvanny Rodriguez      - decia 1309.44
}


def _plantas_org(token: str, alias: str) -> list[dict]:
    """Plantas de UNA organizacion, normalizadas al formato del panel."""
    filas: list[dict] = []
    page = 1
    while page <= 20:
        # el endpoint exige page/size tambien en la query string
        d = _post(token, f"/maintain-s/operating/station/v2/search?page={page}&size=50",
                  {"page": page, "size": 50, "orderBy": "", "orderType": "",
                   "stationStatus": []})
        lote = d.get("data") or []
        if not lote:
            break
        for x in lote:
            filas.append(x.get("station") or x)
        total = int(d.get("total") or 0)
        if len(filas) >= total:
            break
        page += 1

    salida = []
    for s in filas:
        sid = s.get("id")
        if sid is None:
            continue
        cap = s.get("installedCapacity")
        # Capacidad absurda (> 500 kWp): en el portal se pego el numero de
        # contrato o el consumo mensual en el campo de potencia. Se corrige con
        # las estimaciones verificadas contra la generacion diaria real.
        corregida = CAPACIDADES_CORREGIDAS.get(sid)
        if corregida is not None:
            cap = corregida
        elif isinstance(cap, (int, float)) and cap > 500:
            cap = None      # sin dato fiable: mejor "Sin dato" que inventar
        salida.append({
            "id": sid,
            "org": alias,
            "nombre": (s.get("name") or "").strip() or f"Planta {sid}",
            "capacidad_kwp": cap,
            "pvPower": round((s.get("generationPower") or 0) / 1000.0, 3),
            "dia_kwh": s.get("generationValue"),
            "total_mwh": (round(s["generationTotal"] / 1000.0, 2)
                          if s.get("generationTotal") else None),
            "direccion": s.get("locationAddress") or "",
            "tipo": s.get("type"),
            "estado": s.get("networkStatus"),
            "en_linea": s.get("networkStatus") == "NORMAL",
            "actualizado": s.get("lastUpdateTime"),
        })
    return salida


def lista_plantas() -> list[dict]:
    """Plantas de TODAS las organizaciones configuradas."""
    salida: list[dict] = []
    errores = []
    for alias, token in _tokens():
        try:
            salida.extend(_plantas_org(token, alias))
        except Exception as exc:  # noqa: BLE001 - una org caida no tumba la otra
            errores.append(f"{alias}: {type(exc).__name__}")
    if not salida and errores:
        raise SolarmanError("; ".join(errores))
    return salida


def resumen_org(token: str) -> dict:
    """Totales de una organizacion."""
    d = _post(token, "/maintain-s/operating/station/generation/summary", {})
    return {
        "pvPower": round((d.get("generationPower") or 0) / 1000.0, 3),
        "capacidad_kwp": d.get("installedCapacity"),
        "dia_kwh": d.get("generationDay"),
        "mes_kwh": d.get("generationMonth"),
        "anio_kwh": d.get("generationYear"),
        "total_kwh": d.get("generationTotal"),
    }


def curva_dia(site_id: int | str, token: str | None = None) -> list[dict]:
    """Curva de potencia solar de hoy, muestreada cada ~10 min.

    Devuelve [{time, pvPower}] con la potencia en kW. El endpoint no acepta
    fecha: siempre entrega el dia en curso.
    """
    for alias, tk in ([(None, token)] if token else _tokens()):
        try:
            d = _post(tk, "/maintain-s/history/power/day/overview",
                      {"stationIds": [int(site_id)]})
            lst = (d[0] or {}).get("generationPowerList") or [] if d else []
        except Exception:  # noqa: BLE001 - probar la siguiente organizacion
            continue
        if not lst:
            continue
        import datetime as _dt
        salida = []
        for pt in sorted(lst, key=lambda z: z.get("dateTime") or 0):
            ts = pt.get("dateTime")
            v = pt.get("generationPower")
            if ts is None or not isinstance(v, (int, float)):
                continue
            # el front agrupa en tramos de 5 min (:00, :05, :10...). Solarman
            # muestrea a los 8 min, asi que se REDONDEA al tramo mas cercano;
            # si no, ningun punto cae en una clave y la grafica sale vacia.
            t = _dt.datetime.fromtimestamp(ts)
            t = t.replace(minute=(t.minute // 5) * 5, second=0, microsecond=0)
            salida.append({
                "time": t.strftime("%Y-%m-%d %H:%M:%S"),
                "pvPower": round(float(v) / 1000.0, 3),
            })
        if salida:
            # una sola muestra por tramo de 5 min (la de mayor potencia)
            porClave: dict[str, dict] = {}
            for pt in salida:
                k = pt["time"]
                if k not in porClave or pt["pvPower"] > porClave[k]["pvPower"]:
                    porClave[k] = pt
            return [porClave[k] for k in sorted(porClave)]
    return []


def flujo_energia(site_id: int | str, token: str | None = None) -> dict:
    """Flujo de energia de la planta tal como lo reporta Solarman.

    Devuelve los campos en kW / kWh con los nombres de /fast/system. Los que el
    portal no publica llegan en None: NO se inventan ni se rellenan con la
    generacion, porque una planta sin medidor no tiene consumo ni red reales.
    """
    # cada organizacion tiene su propio token y solo ve SUS plantas: usar el
    # ajeno devuelve 403, asi que se prueba con los dos hasta que uno responda
    for alias, tk in ([(None, token)] if token else _tokens()):
        try:
            d = _get(tk, f"/maintain-s/fast/system/{int(site_id)}")
        except Exception:  # noqa: BLE001 - 403 de otra org: probar la siguiente
            continue
        if not isinstance(d, dict) or not d.get("systemId"):
            continue

        def _kw(clave):
            v = d.get(clave)
            return round(float(v) / 1000.0, 3) if isinstance(v, (int, float)) else None

        def _kwh(valor, potencia):
            # el portal da energia del dia en kWh y los totales en la misma
            # unidad; si viene la potencia pero no la energia, no se deriva
            return round(float(valor), 2) if isinstance(valor, (int, float)) else None

        return {
            "solar_kw": _kw("generationPower"),
            "solar_kwh": _kwh(d.get("generationValue"), None),
            "solar_total_kwh": _kwh(d.get("generationUploadTotal"), None),
            "consumo_kw": _kw("usePower"),
            "consumo_kwh": _kwh(d.get("useValue"), None),
            "red_kw": _kw("gridPower"),
            "red_kwh": _kwh(d.get("gridValue"), None),
            "compra_kw": _kw("buyPower"),
            "compra_kwh": _kwh(d.get("buyValue"), None),
            "bateria_kw": _kw("batteryPower"),
            "carga_kw": _kw("chargePower"),
            "descarga_kw": _kw("dischargePower"),
            "soc": d.get("batterySoc"),
            "ingreso": d.get("incomeValue"),
            "co2": None,
            "actualizado": d.get("lastUpdateTime"),
            # que series trae de verdad esta planta
            "tiene_consumo": d.get("usePower") is not None or d.get("useValue") is not None,
            "tiene_red": d.get("gridPower") is not None or d.get("gridValue") is not None,
            "tiene_bateria": d.get("batteryPower") is not None or d.get("batterySoc") is not None,
        }
    return {}


def dispositivos(site_id: int | str, tipo: str = "INVERTER") -> list[dict]:
    """Inversores de la planta. El portal los agrupa bajo su colector."""
    for alias, tk in _tokens():
        try:
            d = _get(tk, f"/maintain-s/power/deye/device/{int(site_id)}/device-list"
                         f"?deviceType={tipo}&deviceName=")
        except Exception:  # noqa: BLE001 - otra organizacion
            continue
        datos = (d or {}).get("data") or []
        salida = []
        for x in datos:
            salida.append({
                "id": x.get("deviceId"),
                "sn": x.get("deviceSn"),
                "nombre": x.get("deviceName") or x.get("deviceSn"),
                "estado": {3: "en línea", 1: "fuera de línea"}.get(x.get("deviceStatus"),
                                                                    "desconocido"),
                "generacion_kwh": x.get("generation"),
                "potencia_kw": (round(x["generationPower"] / 1000.0, 3)
                                if isinstance(x.get("generationPower"), (int, float)) else None),
                "recogido": x.get("collectionTime"),
            })
        if salida:
            return salida
    return []


def serie_dia(site_id: int | str) -> list[dict]:
    """Curva completa del dia: solar, consumo, red, bateria y SOC.

    El endpoint real (descubierto en el JS del portal) es
    GET /maintain-s/history/power/{id}/record con year, month y day SUELTOS;
    mandar 'date' devuelve 400. Los valores llegan en VATIOS.
    """
    hoy = datetime.date.today()
    for alias, tk in _tokens():
        try:
            d = _get(tk, f"/maintain-s/history/power/{int(site_id)}/record"
                         f"?year={hoy.year}&month={hoy.month}&day={hoy.day}")
        except Exception:  # noqa: BLE001 - otra organizacion
            continue
        recs = (d or {}).get("records") or []
        if not recs:
            continue
        salida = []
        for x in sorted(recs, key=lambda z: z.get("dateTime") or 0):
            ts = x.get("dateTime")
            if ts is None:
                continue

            def kw(clave):
                v = x.get(clave)
                return round(float(v) / 1000.0, 3) if isinstance(v, (int, float)) else None

            # el front agrupa en tramos de 5 min: redondear o nada coincide
            t = datetime.datetime.fromtimestamp(ts)
            t = t.replace(minute=(t.minute // 5) * 5, second=0, microsecond=0)
            salida.append({
                "time": t.strftime("%Y-%m-%d %H:%M:%S"),
                "pvPower": kw("generationPower"),
                "consumoPower": kw("usePower"),
                # gridPower positivo = vertido a la red; el portal lo da al reves
                "redPower": (-kw("gridPower")) if kw("gridPower") is not None else None,
                "bateriaPower": kw("batteryPower"),
                "soc": x.get("batterySoc"),
                "compraPower": kw("buyPower"),
                "cargaPower": kw("chargePower"),
                "descargaPower": kw("dischargePower"),
            })
        if salida:
            return salida
    return []
