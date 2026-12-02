"""Captura snapshots de potencia de todas las plantas Noor y los guarda en BD.

Se ejecuta periódicamente (cada 5-10 min) vía cron/tarea programada.
Uso: python -m app.capturar_historial
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from . import db, noor

# SQLite local de respaldo (acumula el historial en la laptop sin depender de la red)
LOCAL_DB = Path(__file__).resolve().parent.parent / "data" / "historial_local.db"


def _guardar_local(serial: str, timestamp: str, snap: dict) -> bool:
    """Guarda el snapshot en el SQLite local. Devuelve True si se guardó."""
    try:
        LOCAL_DB.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(LOCAL_DB))
        con.execute("""CREATE TABLE IF NOT EXISTS historial_potencia (
            serial_number   TEXT NOT NULL,
            timestamp       TEXT NOT NULL,
            pv_w            REAL, carga_w REAL, eps_w REAL, external_w REAL,
            red_w           REAL, bateria_w REAL, soc REAL,
            bat_voltage     REAL, bat_current REAL,
            charge_current  REAL, discharge_current REAL,
            UNIQUE(serial_number, timestamp)
        )""")
        con.execute(
            """INSERT OR IGNORE INTO historial_potencia
               (serial_number, timestamp, pv_w, carga_w, eps_w, external_w,
                red_w, bateria_w, soc, bat_voltage, bat_current,
                charge_current, discharge_current)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (serial, timestamp,
             snap.get("pv_w"), snap.get("carga_w"), snap.get("eps_w"),
             snap.get("external_w"), snap.get("red_w"), snap.get("bateria_w"),
             snap.get("soc"), snap.get("bat_voltage"), snap.get("bat_current"),
             snap.get("charge_current"), snap.get("discharge_current")),
        )
        con.commit()
        con.close()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  (local) Error guardando {serial}: {exc}")
        return False


def _guardar_remoto(serial: str, timestamp: str, snap: dict) -> bool:
    """Guarda el snapshot en la BD Postgres. Devuelve True si se guardó."""
    try:
        with db.sesion() as conn:
            conn.execute(
                """INSERT INTO historial_potencia
                   (serial_number, timestamp, pv_w, carga_w, eps_w, external_w,
                    red_w, bateria_w, soc, bat_voltage, bat_current,
                    charge_current, discharge_current)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(serial_number, timestamp) DO NOTHING""",
                (serial, timestamp,
                 snap.get("pv_w"), snap.get("carga_w"), snap.get("eps_w"),
                 snap.get("external_w"), snap.get("red_w"), snap.get("bateria_w"),
                 snap.get("soc"), snap.get("bat_voltage"), snap.get("bat_current"),
                 snap.get("charge_current"), snap.get("discharge_current")),
            )
            conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  (remoto) Error guardando {serial}: {exc}")
        return False


def _seriales_plantas() -> list[dict]:
    """[{serial_number, alias, dtc}] de TODAS las plantas Noor, con caché 1 h.

    No depende de la tabla `plantas_noor`: descubre las plantas directo de la
    nube (`homePlantPage` + `getDeviceList`), así captura las ~52 plantas aunque
    aún no estén registradas/vinculadas en el panel.
    """
    from . import cache_noor
    clave = "seriales_plantas_v1"
    val = cache_noor.get(clave, 3600)  # 1 hora: el árbol de dispositivos casi no cambia
    if val is not None:
        return val
    plantas = noor.lista_plantas()
    salida = []
    for p in plantas:
        pid = p.get("id")
        if pid is None:
            continue
        try:
            disp = noor.dispositivos_planta(pid)
        except Exception:  # noqa: BLE001 — una planta sin respuesta no frena el resto
            continue
        serial = dtc = ""
        for d in disp:
            serial = d.get("deviceSn") or d.get("dataLoggerSn") or ""
            dtc = d.get("dtc") or ""
            if serial:
                break
        if serial:
            salida.append({
                "serial_number": serial,
                "alias": p.get("plantName") or serial,
                "dtc": dtc,
            })
    cache_noor.set(clave, salida)
    return salida


def _sincronizar_planta(serial: str, alias: str, dtc) -> None:
    """Registra el serial en plantas_noor (para mapeo/vinculación), sin tocar activo."""
    try:
        with db.sesion() as conn:
            conn.execute(
                """INSERT INTO plantas_noor (serial_number, alias, dtc, activo)
                   VALUES (?, ?, ?, 1)
                   ON CONFLICT(serial_number) DO UPDATE
                     SET alias = excluded.alias,
                         dtc = excluded.dtc,
                         updated_at = CURRENT_TIMESTAMP""",
                (serial, alias, dtc),
            )
            conn.commit()
    except Exception:  # noqa: BLE001 — el mapeo no es crítico para guardar el historial
        pass


def capturar_todas() -> None:
    """Captura snapshots de TODAS las plantas Noor activas y los guarda."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    plantas = []
    try:
        plantas = _seriales_plantas()
    except Exception as exc:  # noqa: BLE001 — nube caída: fallback a plantas ya conocidas
        print(f"(listado nube) {exc}; usando plantas_noor local")
        try:
            with db.sesion() as conn:
                plantas = conn.execute(
                    "SELECT serial_number, alias, dtc FROM plantas_noor WHERE activo = 1"
                ).fetchall()
        except Exception:  # noqa: BLE001
            plantas = []

    if not plantas:
        print(f"{timestamp} | Sin plantas (ni nube ni plantas_noor)")
        return

    capturados = 0
    errores = 0
    for p in plantas:
        serial = p["serial_number"]
        alias = p.get("alias") or serial
        dtc = p.get("dtc")
        try:
            snap = noor.capturar_snapshot(serial)
            _guardar_local(serial, timestamp, snap)
            _guardar_remoto(serial, timestamp, snap)
            _sincronizar_planta(serial, alias, dtc)
            capturados += 1
        except Exception as exc:  # noqa: BLE001
            print(f"Error {serial}: {exc}")
            errores += 1

    print(f"{timestamp} | {capturados} snapshots, {errores} errores")


if __name__ == "__main__":
    capturar_todas()
