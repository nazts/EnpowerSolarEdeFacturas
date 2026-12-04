"""Clima actual de una planta (Open-Meteo).

Noor NO expone el clima: su `home` solo trae potencias, batería y estado del
sistema (se verificaron `/api/plant/getWeather`, `/api/weather/getWeather`,
`/api/home/getWeather` y otras rutas candidatas → todas 404). Por eso se usa
Open-Meteo, que es gratuito, no pide API key y da el estado del cielo.

La planta ya trae `latitude`/`longitude` desde `homePlantPage`, así que no hace
falta geocodificar nada.
"""
from __future__ import annotations

import time

import requests

BASE = "https://api.open-meteo.com/v1/forecast"
_TTL = 600.0          # el clima no cambia cada minuto; 10 min basta
_cache: dict[str, tuple[float, dict]] = {}

# Códigos WMO → (texto, icono Bi, condición para la gráfica)
# https://open-meteo.com/en/docs (tabla WMO Weather interpretation codes)
_WMO: dict[int, tuple[str, str, str]] = {
    0: ("Despejado", "sun", "soleado"),
    1: ("Mayormente despejado", "sun", "soleado"),
    2: ("Parcialmente nublado", "cloud-sun", "nublado"),
    3: ("Nublado", "clouds", "nublado"),
    45: ("Niebla", "cloud-fog", "nublado"),
    48: ("Niebla con escarcha", "cloud-fog2", "nublado"),
    51: ("Llovizna ligera", "cloud-drizzle", "lluvia"),
    53: ("Llovizna moderada", "cloud-drizzle", "lluvia"),
    55: ("Llovizna densa", "cloud-drizzle", "lluvia"),
    56: ("Llovizna helada ligera", "cloud-sleet", "lluvia"),
    57: ("Llovizna helada densa", "cloud-sleet", "lluvia"),
    61: ("Lluvia ligera", "cloud-rain", "lluvia"),
    63: ("Lluvia moderada", "cloud-rain", "lluvia"),
    65: ("Lluvia fuerte", "cloud-rain-heavy", "lluvia"),
    66: ("Lluvia helada ligera", "cloud-sleet", "lluvia"),
    67: ("Lluvia helada fuerte", "cloud-sleet", "lluvia"),
    71: ("Nevada ligera", "cloud-snow", "nublado"),
    73: ("Nevada moderada", "cloud-snow", "nublado"),
    75: ("Nevada fuerte", "cloud-snow", "nublado"),
    77: ("Granos de nieve", "cloud-snow", "nublado"),
    80: ("Chubascos ligeros", "cloud-rain", "lluvia"),
    81: ("Chubascos moderados", "cloud-rain", "lluvia"),
    82: ("Chubascos violentos", "cloud-rain-heavy", "lluvia"),
    85: ("Chubascos de nieve", "cloud-snow", "nublado"),
    86: ("Chubascos de nieve fuertes", "cloud-snow", "nublado"),
    95: ("Tormenta eléctrica", "cloud-lightning-rain", "tormenta"),
    96: ("Tormenta con granizo ligero", "cloud-lightning-rain", "tormenta"),
    99: ("Tormenta con granizo fuerte", "cloud-lightning-rain", "tormenta"),
}


def clima(lat: float | None, lon: float | None) -> dict | None:
    """Clima actual en (lat, lon). Devuelve None si no hay coordenadas o falla."""
    if lat is None or lon is None:
        return None
    clave = f"{round(float(lat), 3)},{round(float(lon), 3)}"
    ahora = time.time()
    guardado = _cache.get(clave)
    if guardado and (ahora - guardado[0]) < _TTL:
        return guardado[1]

    try:
        r = requests.get(BASE, params={
            "latitude": round(float(lat), 4),
            "longitude": round(float(lon), 4),
            "current": ("temperature_2m,weather_code,cloud_cover,precipitation,"
                        "is_day,relative_humidity_2m,wind_speed_10m"),
            "timezone": "America/Santo_Domingo",
        }, timeout=12)
        if r.status_code != 200:
            return None
        c = (r.json() or {}).get("current") or {}
    except Exception:  # noqa: BLE001 - el clima nunca debe romper el panel
        return None

    codigo = c.get("weather_code")
    try:
        codigo = int(codigo) if codigo is not None else 0
    except (TypeError, ValueError):
        codigo = 0
    texto, icono, condicion = _WMO.get(codigo, ("Sin dato", "question-circle", "nublado"))
    dia = bool(c.get("is_day", 1))
    # de noche no se dice «soleado»: el cielo está despejado pero sin sol
    if not dia and condicion == "soleado":
        texto, icono = "Despejado (noche)", "moon-stars"

    dato = {
        "condicion": condicion,          # soleado | nublado | lluvia | tormenta
        "texto": texto,
        "icono": icono,                  # clase de Bootstrap Icons
        "temperatura": c.get("temperature_2m"),
        "nubosidad": c.get("cloud_cover"),
        "lluvia": c.get("precipitation"),
        "humedad": c.get("relative_humidity_2m"),
        "viento": c.get("wind_speed_10m"),
        "es_dia": dia,
        "codigo": codigo,
        "hora": c.get("time"),
        "fuente": "open-meteo",
    }
    _cache[clave] = (ahora, dato)
    return dato
