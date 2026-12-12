"""Configuracion del proyecto: lee .env y expone constantes."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env(path: Path = BASE_DIR / ".env") -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


_load_env()

EDENORTE_URL = os.environ.get("EDENORTE_URL", "https://ofv.edenorte.com.do").rstrip("/")
EDENORTE_EMAIL = os.environ.get("EDENORTE_EMAIL", "")
EDENORTE_PASSWORD = os.environ.get("EDENORTE_PASSWORD", "")

# Edesur: portal Angular + API propia
EDESUR_API = os.environ.get("EDESUR_API", "https://ovapi.edesur.com.do/ovapi").rstrip("/")
EDESUR_USER = os.environ.get("EDESUR_USER", "")
EDESUR_PASSWORD = os.environ.get("EDESUR_PASSWORD", "")
EDESUR_TOKEN = os.environ.get("EDESUR_TOKEN", "")   # solo para pruebas puntuales

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Noor / Weco (monitoreo solar de las plantas de los clientes)
NOOR_USUARIO = os.environ.get("NOOR_USUARIO", "")
NOOR_CLAVE = os.environ.get("NOOR_CLAVE", "")

# Livoltek (monitoreo web de las plantas de los clientes)
LIVOLTEK_USUARIO = os.environ.get("LIVOLTEK_USUARIO", "")
DEYE_USUARIO = os.environ.get("DEYE_USUARIO", "")
DEYE_CLAVE = os.environ.get("DEYE_CLAVE", "")
DEYE_TOKEN = os.environ.get("DEYE_TOKEN", "")
SOLARMAN_TOKEN = os.environ.get("SOLARMAN_TOKEN", "")
SOLARMAN_TOKEN2 = os.environ.get("SOLARMAN_TOKEN2", "")
SOLARMAN_BASE = os.environ.get("SOLARMAN_BASE", "https://globalpro.solarmanpv.com")

# Open API oficial (reemplaza las cookies del portal, que caducan a diario).
# Una app por organizacion: _2 corresponde al segundo token / org 53389.
SOLARMAN_API_BASE = os.environ.get("SOLARMAN_API_BASE", "https://globalapi.solarmanpv.com")
SOLARMAN_APP_ID = os.environ.get("SOLARMAN_APP_ID", "")
SOLARMAN_APP_SECRET = os.environ.get("SOLARMAN_APP_SECRET", "")
SOLARMAN_USUARIO = os.environ.get("SOLARMAN_USUARIO", "")
SOLARMAN_CLAVE = os.environ.get("SOLARMAN_CLAVE", "")
SOLARMAN_ORG_ID = os.environ.get("SOLARMAN_ORG_ID", "")
SOLARMAN_APP_ID_2 = os.environ.get("SOLARMAN_APP_ID_2", "")
SOLARMAN_APP_SECRET_2 = os.environ.get("SOLARMAN_APP_SECRET_2", "")
SOLARMAN_USUARIO_2 = os.environ.get("SOLARMAN_USUARIO_2", "")
SOLARMAN_CLAVE_2 = os.environ.get("SOLARMAN_CLAVE_2", "")
SOLARMAN_ORG_ID_2 = os.environ.get("SOLARMAN_ORG_ID_2", "")

# SolisCloud: portal -> Servicio -> Gestion de API -> Activar
SOLIS_KEY_ID = os.environ.get("SOLIS_KEY_ID", "")
SOLIS_KEY_SECRET = os.environ.get("SOLIS_KEY_SECRET", "")
SOLIS_BASE = os.environ.get("SOLIS_BASE", "https://www.soliscloud.com:13333")
# data center elegido: us1 = Americas, eu1 = Europa, in1 = India
DEYE_BASE = os.environ.get("DEYE_BASE", "https://us1.deyecloud.com")
LIVOLTEK_CLAVE = os.environ.get("LIVOLTEK_CLAVE", "")

# CSI Solar / Canadian Solar SmartEnergy (region Internacional)
CSI_USUARIO = os.environ.get("CSI_USUARIO", "")
CSI_CLAVE = os.environ.get("CSI_CLAVE", "")
# alternativa a usuario/clave: el token de localStorage del portal
CSI_TOKEN = os.environ.get("CSI_TOKEN", "")

# Base de datos: si DATABASE_URL apunta a Postgres (Supabase) se usa esa;
# si no, el SQLite local de siempre.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DB_PATH = BASE_DIR / os.environ.get("DB_PATH", "data/enpower.db")
FACTURAS_DIR = BASE_DIR / os.environ.get("FACTURAS_DIR", "facturas")
EXPORT_DIR = BASE_DIR / os.environ.get("EXPORT_DIR", "exports")

# Cotizaciones: plantilla de la empresa (PDF con logo y pie de pagina).
PLANTILLA_COTIZACION = BASE_DIR / os.environ.get(
    "COTIZACION_PLANTILLA", "app/static/plantillas/cotizacion.pdf")
# Tasa del dólar por defecto para las cotizaciones en USD (se puede cambiar en el formulario)
TASA_DOLAR = float(os.environ.get("TASA_DOLAR", "60") or 60)

# Datos fijos de la empresa para la Solicitud de Cotización (el correo sí se edita)
EMPRESA_NOMBRE = os.environ.get("EMPRESA_NOMBRE", "ENPOWER SOLAR SRL")
EMPRESA_RNC = os.environ.get("EMPRESA_RNC", "1-33-77201-9")

# --- servidor web (panel) ---
# 127.0.0.1 = solo esta PC | 0.0.0.0 = accesible en la red local
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000") or 8000)
# poner 1 cuando el panel se sirva por HTTPS (tunel/Cloudflare/Tailscale)
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0").strip() in ("1", "true", "yes", "si", "sí")

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")


def _secret_key() -> str:
    """Clave para firmar la sesion: del .env o generada y guardada una vez."""
    clave = os.environ.get("SECRET_KEY", "").strip()
    if clave:
        return clave
    ruta = BASE_DIR / ".secret_key"
    if ruta.exists():
        return ruta.read_text(encoding="utf-8").strip()
    import secrets
    clave = secrets.token_urlsafe(32)
    ruta.write_text(clave, encoding="utf-8")
    return clave


SECRET_KEY = _secret_key()


def guardar_chat_id(chat_id: str) -> None:
    """Persiste TELEGRAM_CHAT_ID en .env y lo actualiza en memoria."""
    global TELEGRAM_CHAT_ID
    chat_id = str(chat_id).strip()
    ruta = BASE_DIR / ".env"
    lineas = ruta.read_text(encoding="utf-8").splitlines() if ruta.exists() else []
    salida, encontrado = [], False
    for linea in lineas:
        if linea.strip().startswith("TELEGRAM_CHAT_ID="):
            salida.append(f"TELEGRAM_CHAT_ID={chat_id}")
            encontrado = True
        else:
            salida.append(linea)
    if not encontrado:
        salida.append(f"TELEGRAM_CHAT_ID={chat_id}")
    ruta.write_text("\n".join(salida) + "\n", encoding="utf-8")
    TELEGRAM_CHAT_ID = chat_id
    os.environ["TELEGRAM_CHAT_ID"] = chat_id
