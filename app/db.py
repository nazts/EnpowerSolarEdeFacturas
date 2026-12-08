"""Base de datos SQLite del proyecto: contratos, facturas, pendientes, envios."""
from __future__ import annotations

import json
import sqlite3
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

from . import config, pg

# quien esta haciendo la peticion (lo pone el middleware del panel)
usuario_en_curso: ContextVar[str] = ContextVar("usuario_en_curso", default="")
from .naming import normalizar_razon_social

SCHEMA = """
CREATE TABLE IF NOT EXISTS contratos (
    nic                TEXT PRIMARY KEY,
    razon_social       TEXT NOT NULL DEFAULT '',
    nombre_normalizado TEXT NOT NULL DEFAULT '',
    alias              TEXT NOT NULL DEFAULT '',
    asesor             TEXT NOT NULL DEFAULT '',
    dia_corte          INTEGER,
    activo             INTEGER NOT NULL DEFAULT 1,
    notas              TEXT NOT NULL DEFAULT '',
    estado             TEXT NOT NULL DEFAULT 'agregado',
    borrado_at         TEXT,
    titular_pago       TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS facturas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    nic           TEXT NOT NULL,
    ref_pago      TEXT NOT NULL UNIQUE,
    no_factura    TEXT,
    tipo          TEXT,
    cliente       TEXT,
    periodo_ini   TEXT,
    periodo_fin   TEXT,
    corte         TEXT,
    emision       TEXT,
    vence         TEXT,
    dias          INTEGER,
    kwh           REAL,
    sin_subsidio  REAL,
    subsidio      REAL,
    facturado     REAL,
    balance       REAL,
    pdf_path      TEXT,
    tg_file_id    TEXT,
    tg_message_id TEXT,
    estado        TEXT NOT NULL DEFAULT 'descargada',
    enviada       INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_facturas_nic ON facturas(nic);
CREATE INDEX IF NOT EXISTS idx_facturas_corte ON facturas(corte);

CREATE TABLE IF NOT EXISTS pendientes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    nic            TEXT NOT NULL,
    fecha_corte    TEXT NOT NULL,
    primer_intento TEXT NOT NULL,
    ultimo_intento TEXT NOT NULL,
    intentos       INTEGER NOT NULL DEFAULT 1,
    estado         TEXT NOT NULL DEFAULT 'pendiente',
    detalle        TEXT NOT NULL DEFAULT '',
    UNIQUE(nic, fecha_corte)
);

CREATE TABLE IF NOT EXISTS envios (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha         TEXT NOT NULL,
    chat_id       TEXT NOT NULL,
    message_id    TEXT,
    facturas      INTEGER NOT NULL DEFAULT 0,
    detalle       TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS cotizaciones (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    numero            TEXT NOT NULL,
    fecha             TEXT NOT NULL,
    cliente_nombre    TEXT NOT NULL DEFAULT '',
    cliente_rnc       TEXT NOT NULL DEFAULT '',
    cliente_doc_tipo  TEXT NOT NULL DEFAULT 'RNC',
    cliente_direccion TEXT NOT NULL DEFAULT '',
    moneda            TEXT NOT NULL DEFAULT 'Pesos Dominicanos',
    items             TEXT NOT NULL DEFAULT '[]',
    subtotal          REAL NOT NULL DEFAULT 0,
    itbis             REAL NOT NULL DEFAULT 0,
    comision_pct      REAL NOT NULL DEFAULT 4.5,
    comision          REAL NOT NULL DEFAULT 0,
    total             REAL NOT NULL DEFAULT 0,
    notas             TEXT NOT NULL DEFAULT '',
    firma             TEXT NOT NULL DEFAULT '',
    firma_id          INTEGER,
    firma_x           REAL,
    firma_y           REAL,
    firma_ancho       REAL,
    token             TEXT,
    creado_por        TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS firmas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre      TEXT NOT NULL DEFAULT '',
    cargo       TEXT NOT NULL DEFAULT '',
    archivo     TEXT NOT NULL DEFAULT '',
    ancho       REAL NOT NULL DEFAULT 160,
    x           REAL,
    y           REAL,
    activo      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS usuarios (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario       TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    nombre        TEXT NOT NULL DEFAULT '',
    rol           TEXT NOT NULL DEFAULT 'asesor',
    activo        INTEGER NOT NULL DEFAULT 1,
    modulos       TEXT NOT NULL DEFAULT '',
    modulos_editar TEXT NOT NULL DEFAULT '',
    creado_en     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ultimo_acceso TEXT
);

CREATE TABLE IF NOT EXISTS proyectos (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    nic                 TEXT NOT NULL,
    nombre              TEXT NOT NULL DEFAULT '',
    tipo                TEXT NOT NULL DEFAULT '',
    paneles             TEXT NOT NULL DEFAULT '',
    capacidad_instalada REAL,
    inversores          TEXT NOT NULL DEFAULT '',
    bateria             TEXT NOT NULL DEFAULT '',
    capacidad_bateria   REAL,
    fecha_instalacion   TEXT NOT NULL DEFAULT '',
    asesor              TEXT NOT NULL DEFAULT '',
    notas               TEXT NOT NULL DEFAULT '',
    latitud             REAL,
    longitud            REAL,
    creado_en           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_proyectos_nic ON proyectos(nic);

CREATE TABLE IF NOT EXISTS eventos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    nivel      TEXT NOT NULL,
    mensaje    TEXT NOT NULL,
    detalle    TEXT NOT NULL DEFAULT '',
    usuario    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS plantas_noor (
    serial_number TEXT PRIMARY KEY,
    nic           TEXT,
    dtc           INTEGER,
    alias         TEXT NOT NULL DEFAULT '',
    activo        INTEGER NOT NULL DEFAULT 1,
    -- ubicación que reporta Noor al instalar el equipo. Se guarda aunque la
    -- planta todavía no tenga contrato: `vinculado` dice si ya se asoció a un
    -- cliente (0 = aparece en el mapa con el pin apagado).
    plant_id      INTEGER,
    latitud       REAL,
    longitud      REAL,
    direccion     TEXT NOT NULL DEFAULT '',
    vinculado     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_plantas_noor_nic ON plantas_noor(nic);
CREATE INDEX IF NOT EXISTS idx_plantas_noor_plant ON plantas_noor(plant_id);

-- Sites del portal Livoltek. Espejo de `powerstation/findAllNew`: se refresca
-- al abrir el modulo y sirve para vincular un site a un contrato.
CREATE TABLE IF NOT EXISTS plantas_livoltek (
    site_id       INTEGER PRIMARY KEY,
    nombre        TEXT NOT NULL DEFAULT '',
    codigo        TEXT NOT NULL DEFAULT '',   -- codeName interno del portal
    direccion     TEXT NOT NULL DEFAULT '',
    capacidad_kwp REAL,
    bateria_kwh   REAL,
    sistema       TEXT NOT NULL DEFAULT '',   -- 'Residential solar only', ...
    estado        INTEGER,
    cliente       TEXT NOT NULL DEFAULT '',
    activo        INTEGER NOT NULL DEFAULT 1,
    sincronizado  TEXT,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_plantas_livoltek_nombre ON plantas_livoltek(nombre);

CREATE TABLE IF NOT EXISTS historial_potencia (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    serial_number    TEXT NOT NULL,
    timestamp        TEXT NOT NULL,
    pv_w             REAL,
    carga_w          REAL,
    eps_w            REAL,
    external_w       REAL,
    red_w            REAL,
    bateria_w        REAL,
    soc              REAL,
    bat_voltage      REAL,
    bat_current      REAL,
    charge_current   REAL,
    discharge_current REAL,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(serial_number, timestamp)
);

CREATE INDEX IF NOT EXISTS idx_historial_potencia_sn_ts ON historial_potencia(serial_number, timestamp DESC);

CREATE TABLE IF NOT EXISTS materiales (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre    TEXT NOT NULL UNIQUE,
    unidad    TEXT NOT NULL DEFAULT 'Unidad',
    activo    INTEGER NOT NULL DEFAULT 1,
    creado_en TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS material_precios (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    material_id INTEGER NOT NULL,
    precio      REAL NOT NULL DEFAULT 0,
    factor      REAL NOT NULL DEFAULT 1.18,
    creado_por  TEXT NOT NULL DEFAULT '',
    creado_en   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    suplidor_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_material_precios_mid ON material_precios(material_id);

CREATE TABLE IF NOT EXISTS solicitudes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre         TEXT NOT NULL DEFAULT '',
    numero         TEXT NOT NULL UNIQUE,
    fecha          TEXT NOT NULL DEFAULT '',
    moneda         TEXT NOT NULL DEFAULT 'RD$',
    empresa        TEXT NOT NULL DEFAULT '',
    rnc            TEXT NOT NULL DEFAULT '',
    solicitado_por TEXT NOT NULL DEFAULT '',
    correo         TEXT NOT NULL DEFAULT '',
    direccion      TEXT NOT NULL DEFAULT '',
    estado         TEXT NOT NULL DEFAULT 'borrador',
    creado_por     TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS solicitud_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    solicitud_id INTEGER NOT NULL,
    material_id  INTEGER,
    descripcion  TEXT NOT NULL DEFAULT '',
    unidad       TEXT NOT NULL DEFAULT 'Unidad',
    precio       REAL NOT NULL DEFAULT 0,
    cantidad     REAL NOT NULL DEFAULT 1,
    importe      REAL NOT NULL DEFAULT 0,
    orden        INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_solicitud_items_sid ON solicitud_items(solicitud_id);

CREATE TABLE IF NOT EXISTS suplidores (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre     TEXT NOT NULL UNIQUE,
    nota       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS proyectos_inversion (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo         TEXT NOT NULL DEFAULT '',
    cliente        TEXT NOT NULL DEFAULT '',
    estado         TEXT NOT NULL DEFAULT 'Cotizado / Por Iniciar',
    proyecto       TEXT NOT NULL DEFAULT '',
    tasa_ref       REAL NOT NULL DEFAULT 0,
    precio_venta   REAL NOT NULL DEFAULT 0,
    cobrado        REAL NOT NULL DEFAULT 0,
    creado_por     TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS proyectos_partidas (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    proyecto_id    INTEGER NOT NULL,
    fecha          TEXT NOT NULL DEFAULT '',
    rubro          TEXT NOT NULL DEFAULT '',
    descripcion    TEXT NOT NULL DEFAULT '',
    proveedor      TEXT NOT NULL DEFAULT '',
    cantidad       REAL NOT NULL DEFAULT 0,
    unidad         TEXT NOT NULL DEFAULT 'Und',
    costo_unitario REAL NOT NULL DEFAULT 0,
    moneda         TEXT NOT NULL DEFAULT 'USD',
    tasa           REAL NOT NULL DEFAULT 0,
    total_origen   REAL NOT NULL DEFAULT 0,
    costo_usd      REAL NOT NULL DEFAULT 0,
    costo_rd       REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_proyectos_partidas_pid ON proyectos_partidas(proyecto_id);

CREATE TABLE IF NOT EXISTS config_inversion (
    clave TEXT PRIMARY KEY,
    valor TEXT NOT NULL DEFAULT ''
);
"""


# columnas agregadas despues de la v1 (se crean con ALTER TABLE si faltan)
def _deshacer(conn) -> None:
    """Cierra la transacción en curso tras un error.

    En Postgres un SELECT fallido deja la transacción abortada y el ALTER
    siguiente falla en silencio: sin rollback, la columna nunca se creaba.
    """
    for metodo in ("rollback", "commit"):
        funcion = getattr(conn, metodo, None)
        if callable(funcion):
            try:
                funcion()
                return
            except Exception:  # noqa: BLE001
                continue


def _asegurar_columnas(conn, tabla: str, columnas: dict[str, str]) -> None:
    """Agrega columnas que falten sin romper en SQLite ni en Postgres.

    `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` no existe en SQLite y el
    try/except se tragaba el error, así que la columna nunca se creaba.
    """
    for columna, tipo in columnas.items():
        try:
            conn.execute(f"SELECT {columna} FROM {tabla} LIMIT 1")
            continue                      # ya existe
        except Exception:  # noqa: BLE001 - todavía no está
            _deshacer(conn)               # en Postgres la transacción queda abortada
        try:
            conn.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo}")
            conn.commit()
        except Exception:  # noqa: BLE001 - otro proceso la creó
            _deshacer(conn)
    conn.commit()


COLUMNAS_NUEVAS = {
    "proveedor": "TEXT NOT NULL DEFAULT 'edenorte'",
    "direccion": "TEXT NOT NULL DEFAULT ''",
    "telefono": "TEXT NOT NULL DEFAULT ''",
    "latitud": "REAL",
    "longitud": "REAL",
    "paneles": "TEXT NOT NULL DEFAULT ''",
    "potencia_paneles": "REAL",
    "inversores": "TEXT NOT NULL DEFAULT ''",
    "bateria": "TEXT NOT NULL DEFAULT ''",
    "capacidad_bateria": "REAL",
    "fecha_instalacion": "TEXT NOT NULL DEFAULT ''",
    # 'agregado' mientras el cliente este en el panel, 'borrado' si se elimino
    "estado": "TEXT NOT NULL DEFAULT 'agregado'",
    # cuando se mando a la papelera (para purgarla a los 30 dias)
    "borrado_at": "TEXT",
    # quien paga el proyecto fotovoltaico (no es el titular de la factura)
    "titular_pago": "TEXT NOT NULL DEFAULT ''",
    # vinculo con la planta de monitoreo Noor/Weco (null = sin vincular)
    "noor_plant_id": "INTEGER",
    # vinculo con el site del portal Livoltek (null = sin vincular)
    "livoltek_site_id": "INTEGER",
}


def migrar(conn: sqlite3.Connection) -> None:
    """Agrega columnas que falten en bases ya creadas."""
    if getattr(conn, "driver", "sqlite") == "postgres":
        # el esquema de Postgres ya trae los ALTER ... IF NOT EXISTS
        for columna, tipo in COLUMNAS_NUEVAS.items():
            try:
                conn.execute(f"ALTER TABLE contratos ADD COLUMN IF NOT EXISTS {columna} {tipo}")
            except Exception:  # noqa: BLE001
                pass
        _asegurar_columnas(conn, "usuarios", {"modulos": "TEXT NOT NULL DEFAULT ''",
                                              "modulos_editar": "TEXT NOT NULL DEFAULT ''"})
        _asegurar_columnas(conn, "proyectos", {"tipo": "TEXT NOT NULL DEFAULT ''",
                                               "latitud": "DOUBLE PRECISION",
                                               "longitud": "DOUBLE PRECISION"})
        # plantas de Noor con su ubicacion: la tabla solo existia en SQLite
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS plantas_noor (
                       serial_number TEXT PRIMARY KEY,
                       nic           TEXT,
                       dtc           INTEGER,
                       alias         TEXT NOT NULL DEFAULT '',
                       activo        INTEGER NOT NULL DEFAULT 1,
                       plant_id      INTEGER,
                       latitud       DOUBLE PRECISION,
                       longitud      DOUBLE PRECISION,
                       direccion     TEXT NOT NULL DEFAULT '',
                       vinculado     INTEGER NOT NULL DEFAULT 0,
                       created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   )""")
        except Exception:  # noqa: BLE001
            pass
        # sites del portal Livoltek (espejo de powerstation/findAllNew)
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS plantas_livoltek (
                       site_id       INTEGER PRIMARY KEY,
                       nombre        TEXT NOT NULL DEFAULT '',
                       codigo        TEXT NOT NULL DEFAULT '',
                       direccion     TEXT NOT NULL DEFAULT '',
                       capacidad_kwp DOUBLE PRECISION,
                       bateria_kwh   DOUBLE PRECISION,
                       sistema       TEXT NOT NULL DEFAULT '',
                       estado        INTEGER,
                       cliente       TEXT NOT NULL DEFAULT '',
                       activo        INTEGER NOT NULL DEFAULT 1,
                       sincronizado  TEXT,
                       created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                       updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   )""")
        except Exception:  # noqa: BLE001
            pass
        # la tabla pudo crearse antes sin estas columnas: se agregan si faltan
        _asegurar_columnas(conn, "plantas_noor", {
            "plant_id": "INTEGER", "latitud": "DOUBLE PRECISION",
            "longitud": "DOUBLE PRECISION",
            "direccion": "TEXT NOT NULL DEFAULT ''",
            "vinculado": "INTEGER NOT NULL DEFAULT 0",
            "alias": "TEXT NOT NULL DEFAULT ''",
            "activo": "INTEGER NOT NULL DEFAULT 1",
        })
        _asegurar_columnas(conn, "cotizaciones",
                           {"firma": "TEXT NOT NULL DEFAULT ''", "token": "TEXT",
                            "cliente_doc_tipo": "TEXT NOT NULL DEFAULT 'RNC'",
                            "tasa_cambio": "REAL NOT NULL DEFAULT 1",
                            "firma_id": "INTEGER", "firma_x": "REAL",
                            "firma_y": "REAL", "firma_ancho": "REAL",
                            "nota_interna": "TEXT NOT NULL DEFAULT ''"})
        try:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS cotizaciones_token"
                         " ON cotizaciones(token)")
        except Exception:  # noqa: BLE001 - se crea en la próxima inicialización
            pass
        for columna in ("tg_file_id", "tg_message_id"):
            try:
                conn.execute(f"ALTER TABLE facturas ADD COLUMN IF NOT EXISTS {columna} TEXT")
            except Exception:  # noqa: BLE001
                pass
        _asegurar_columnas(conn, "historial_potencia", {
            "eps_w": "REAL", "external_w": "REAL", "bat_voltage": "REAL",
            "bat_current": "REAL", "charge_current": "REAL", "discharge_current": "REAL",
        })
        _asegurar_columnas(conn, "material_precios", {"suplidor_id": "BIGINT"})
        conn.commit()
        return
    columnas_eventos = {r[1] for r in conn.execute("PRAGMA table_info(eventos)")}
    if "usuario" not in columnas_eventos:
        conn.execute("ALTER TABLE eventos ADD COLUMN usuario TEXT NOT NULL DEFAULT ''")
        conn.commit()
    existentes = {r[1] for r in conn.execute("PRAGMA table_info(contratos)")}
    for nombre, tipo in COLUMNAS_NUEVAS.items():
        if nombre not in existentes:
            conn.execute(f"ALTER TABLE contratos ADD COLUMN {nombre} {tipo}")
    columnas_usuarios = {r[1] for r in conn.execute("PRAGMA table_info(usuarios)")}
    if "modulos" not in columnas_usuarios:
        conn.execute("ALTER TABLE usuarios ADD COLUMN modulos TEXT NOT NULL DEFAULT ''")
    # cotizaciones: firma de quien firma y token anti-duplicado
    columnas_cot = {r[1] for r in conn.execute("PRAGMA table_info(cotizaciones)")}
    for nombre, tipo in (("firma", "TEXT NOT NULL DEFAULT ''"), ("token", "TEXT"),
                         ("cliente_doc_tipo", "TEXT NOT NULL DEFAULT 'RNC'"),
                         ("tasa_cambio", "REAL NOT NULL DEFAULT 1"),
                         ("firma_id", "INTEGER"), ("firma_x", "REAL"),
                         ("firma_y", "REAL"), ("firma_ancho", "REAL"),
                         ("nota_interna", "TEXT NOT NULL DEFAULT ''")):
        if nombre not in columnas_cot:
            conn.execute(f"ALTER TABLE cotizaciones ADD COLUMN {nombre} {tipo}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS cotizaciones_token"
                 " ON cotizaciones(token)")
    columnas_proy = {r[1] for r in conn.execute("PRAGMA table_info(proyectos)")}
    if "tipo" not in columnas_proy:
        conn.execute("ALTER TABLE proyectos ADD COLUMN tipo TEXT NOT NULL DEFAULT ''")
    # coordenadas propias del proyecto: al vincular, mandan sobre las de Noor
    if "latitud" not in columnas_proy:
        conn.execute("ALTER TABLE proyectos ADD COLUMN latitud REAL")
    if "longitud" not in columnas_proy:
        conn.execute("ALTER TABLE proyectos ADD COLUMN longitud REAL")
    # ubicación y estado de vínculo de las plantas de Noor
    columnas_pl = {r[1] for r in conn.execute("PRAGMA table_info(plantas_noor)")}
    for nombre, tipo in (("plant_id", "INTEGER"), ("latitud", "REAL"),
                         ("longitud", "REAL"),
                         ("direccion", "TEXT NOT NULL DEFAULT ''"),
                         ("vinculado", "INTEGER NOT NULL DEFAULT 0")):
        if nombre not in columnas_pl:
            conn.execute(f"ALTER TABLE plantas_noor ADD COLUMN {nombre} {tipo}")
    columnas_precios = {r[1] for r in conn.execute("PRAGMA table_info(material_precios)")}
    if "suplidor_id" not in columnas_precios:
        conn.execute("ALTER TABLE material_precios ADD COLUMN suplidor_id INTEGER")
    conn.commit()


def hoy() -> str:
    return date.today().isoformat()


def ahora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def conectar(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Devuelve la conexion segun `DATABASE_URL` (Postgres) o SQLite (defecto)."""
    url = pg.limpiar_url(config.DATABASE_URL)
    if pg.es_postgres(url) and db_path is None:
        return pg.ConexionPG(url)
    ruta = Path(db_path or config.DB_PATH)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ruta)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _retirar_tablas_viejas(conn) -> None:
    """Descarta las tablas del módulo viejo (presupuestos/inventario) al migrar.

    Se unificaron en «solicitudes» y quedaron vacías. La vieja `solicitudes` sólo
    se suelta si todavía tiene la columna del esquema anterior (`presupuesto_id`),
    para no borrar nunca la nueva.
    """
    for vieja in ("catalogo_materiales", "presupuestos", "presupuesto_items"):
        try:
            conn.execute(f"DROP TABLE IF EXISTS {vieja}")
        except Exception:  # noqa: BLE001
            pass
    try:
        if getattr(conn, "driver", "sqlite") == "postgres":
            cols = {f["column_name"] for f in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='solicitudes'")}
        else:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(solicitudes)")}
    except Exception:  # noqa: BLE001
        cols = set()
    if cols and "presupuesto_id" in cols:
        try:
            conn.execute("DROP TABLE IF EXISTS solicitudes")
        except Exception:  # noqa: BLE001
            pass


_INICIALIZADA = False


def init_db(conn: sqlite3.Connection | None = None, forzar: bool = False) -> None:
    """Crea las tablas si faltan. En Postgres se hace una sola vez por proceso."""
    global _INICIALIZADA
    es_pg = getattr(conn, "driver", "") == "postgres" if conn is not None else False
    if _INICIALIZADA and not forzar and (conn is None or es_pg):
        return
    cerrar = conn is None
    conn = conn or conectar()
    try:
        if getattr(conn, "driver", "sqlite") == "postgres":
            esquema = (Path(__file__).with_name("schema_postgres.sql")).read_text(encoding="utf-8")
            _retirar_tablas_viejas(conn)
            conn.executescript(esquema)
            conn.commit()
            migrar(conn)
        else:
            _retirar_tablas_viejas(conn)
            conn.executescript(SCHEMA)
            conn.commit()
            migrar(conn)
        _INICIALIZADA = True
    finally:
        if cerrar:
            conn.close()


@contextmanager
def sesion(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    conn = conectar(db_path)
    try:
        init_db(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------ contratos
def upsert_contrato(conn: sqlite3.Connection, nic: str, razon_social: str = "",
                    alias: str = "", asesor: str = "", dia_corte: int | None = None,
                    activo: int | None = None, notas: str = "", direccion: str = "",
                    telefono: str = "", latitud: float | None = None,
                    longitud: float | None = None, paneles: str = "",
                    potencia_paneles: float | None = None,
                    inversores: str = "", bateria: str = "",
                    capacidad_bateria: float | None = None,
                    fecha_instalacion: str = "", proveedor: str = "",
                    titular_pago: str = "") -> None:
    """Crea o actualiza un contrato. Los campos vacios no pisan lo ya guardado."""
    nic = str(nic).strip()
    norm = normalizar_razon_social(razon_social)
    fila = conn.execute("SELECT nic FROM contratos WHERE nic = ?", (nic,)).fetchone()
    if fila:
        campos, valores = [], []

        def poner(col: str, val) -> None:
            campos.append(f"{col} = ?")
            valores.append(val)

        if razon_social:
            poner("razon_social", razon_social.strip())
            poner("nombre_normalizado", norm)
        if proveedor:
            poner("proveedor", proveedor.strip().lower())
        for col, val in (("alias", alias), ("asesor", asesor), ("notas", notas),
                         ("titular_pago", titular_pago),
                         ("direccion", direccion), ("telefono", telefono),
                         ("paneles", paneles), ("inversores", inversores), ("bateria", bateria),
                         ("fecha_instalacion", fecha_instalacion)):
            if val:
                poner(col, val.strip())
        for col, val in (("dia_corte", dia_corte), ("latitud", latitud),
                         ("longitud", longitud), ("potencia_paneles", potencia_paneles),
                         ("capacidad_bateria", capacidad_bateria)):
            if val is not None:
                poner(col, val)
        if activo is not None:                    # solo si se pide explicitamente
            poner("activo", int(activo))
        # si estaba borrado y se vuelve a agregar, queda como agregado
        estado_actual = conn.execute("SELECT COALESCE(estado, 'agregado') AS e FROM contratos"
                                    " WHERE nic = ?", (nic,)).fetchone()
        if estado_actual and estado_actual["e"] == "borrado":
            poner("estado", "agregado")
            poner("borrado_at", None)
            poner("activo", 1)
        poner("updated_at", ahora())
        valores.append(nic)
        conn.execute(f"UPDATE contratos SET {', '.join(campos)} WHERE nic = ?", valores)
    else:
        conn.execute(
            """INSERT INTO contratos
               (nic, razon_social, nombre_normalizado, alias, asesor, dia_corte, activo, notas,
                direccion, telefono, latitud, longitud, paneles, potencia_paneles, inversores,
                bateria, capacidad_bateria, fecha_instalacion, proveedor, estado, titular_pago)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'agregado',?)""",
            (nic, razon_social.strip(), norm, alias.strip(), asesor.strip(),
             int(dia_corte) if dia_corte is not None else None,
             1 if activo is None else int(activo), notas,
             direccion.strip(), telefono.strip(), latitud, longitud, paneles.strip(),
             potencia_paneles, inversores.strip(), bateria.strip(), capacidad_bateria,
             fecha_instalacion.strip(), (proveedor or "edenorte").strip().lower(),
             (titular_pago or "").strip()),
        )
    conn.commit()


CAMPOS_EQUIPO = ("direccion", "telefono", "latitud", "longitud", "paneles",
                "potencia_paneles", "inversores", "bateria", "capacidad_bateria",
                "fecha_instalacion")


def actualizar_equipo(conn: sqlite3.Connection, nic: str, datos: dict) -> None:
    """Reemplaza ubicacion/equipo tal cual se envia (permite vaciar campos)."""
    campos = {k: v for k, v in datos.items() if k in CAMPOS_EQUIPO}
    if not campos:
        return
    sets = ", ".join(f"{k} = ?" for k in campos)
    conn.execute(f"UPDATE contratos SET {sets}, updated_at = ? WHERE nic = ?",
                 [*campos.values(), ahora(), str(nic)])
    conn.commit()


CAMPOS_EDITABLES = ("razon_social", "alias", "asesor", "dia_corte", "activo", "notas",
                    "titular_pago",
                    "proveedor", "direccion", "telefono", "latitud", "longitud",
                    "paneles", "potencia_paneles", "inversores", "bateria",
                    "capacidad_bateria", "fecha_instalacion")


def _a_float(valor) -> float | None:
    """Convierte a float tolerando None, '' y textos con unidades."""
    if valor is None:
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def guardar_plantas_livoltek(conn, sites: list[dict]) -> int:
    """Refresca la tabla `plantas_livoltek` con los sites del portal.

    `sites` viene de livoltek.lista_sites(). Devuelve cuantas se guardaron.
    No borra las que ya no vengan: solo marca `activo=0`, para no perder el
    vinculo con un contrato si el site desaparece un dia.
    """
    if not sites:
        return 0
    vistos = []
    for s in sites:
        try:
            sid = int(s.get("id"))
        except (TypeError, ValueError):
            continue
        vistos.append(sid)
        conn.execute(
            """INSERT INTO plantas_livoltek
                   (site_id, nombre, codigo, direccion, capacidad_kwp,
                    bateria_kwh, sistema, estado, cliente, activo, sincronizado,
                    updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
               ON CONFLICT(site_id) DO UPDATE SET
                   nombre=excluded.nombre,
                   codigo=excluded.codigo,
                   direccion=excluded.direccion,
                   capacidad_kwp=excluded.capacidad_kwp,
                   bateria_kwh=excluded.bateria_kwh,
                   sistema=excluded.sistema,
                   estado=excluded.estado,
                   cliente=excluded.cliente,
                   activo=1,
                   sincronizado=CURRENT_TIMESTAMP,
                   updated_at=CURRENT_TIMESTAMP""",
            (sid,
             str(s.get("name") or ""),
             str(s.get("codeName") or ""),
             str(s.get("adress") or ""),
             _a_float(s.get("pvCapacity")),
             _a_float(s.get("batteryCapacity")),
             str(s.get("systemTypeName") or ""),
             s.get("status"),
             str(s.get("customerName") or "")))
    # los que ya no aparecen en el portal se marcan inactivos
    if vistos:
        marcas = ",".join("?" * len(vistos))
        conn.execute(
            f"UPDATE plantas_livoltek SET activo=0 WHERE site_id NOT IN ({marcas})",
            tuple(vistos))
    return len(vistos)


def plantas_livoltek(conn) -> list[dict]:
    """Sites guardados, con el NIC del contrato al que estan vinculados."""
    filas = conn.execute(
        """SELECT pl.*, c.nic AS contrato_nic
             FROM plantas_livoltek pl
             LEFT JOIN contratos c ON c.livoltek_site_id = pl.site_id
            ORDER BY pl.activo DESC, pl.nombre"""
    ).fetchall()
    return [dict(r) for r in filas]


def vincular_livoltek(conn, site_id: int, contrato_nic: str | None) -> None:
    """Enlaza un site de Livoltek a un contrato (uno a uno).

    Con `contrato_nic` en None se desvincula.
    """
    conn.execute("UPDATE contratos SET livoltek_site_id = NULL WHERE livoltek_site_id = ?",
                 (int(site_id),))
    if contrato_nic:
        conn.execute("UPDATE contratos SET livoltek_site_id = ? WHERE nic = ?",
                     (int(site_id), contrato_nic))


def guardar_plantas_libres(conn, plantas: list[dict]) -> int:
    """Guarda en `plantas_noor` las plantas que aun no tienen contrato.

    La tabla `plantas_noor` ya existia con `latitud`, `longitud` y `vinculado`;
    se reaprovecha en vez de crear contratos fantasma. `vinculado=0` marca las
    que el mapa pinta con el pin apagado; al asociarlas a un cliente pasa a 1.

    Devuelve cuantas se guardaron o actualizaron.
    """
    if not plantas:
        return 0
    n = 0
    for p in plantas:
        pid = p.get("id")
        lat, lon = p.get("latitud"), p.get("longitud")
        if not pid or lat is None or lon is None:
            continue
        serial = p.get("serial") or f"plant-{pid}"
        fila = conn.execute("SELECT serial_number, vinculado FROM plantas_noor"
                            " WHERE serial_number = ? OR plant_id = ?",
                            (serial, pid)).fetchone()
        if fila:
            if fila["vinculado"]:      # ya vinculada de verdad: no se pisa
                continue
            conn.execute(
                """UPDATE plantas_noor SET alias = ?, plant_id = ?, latitud = ?,
                       longitud = ?, direccion = ?
                   WHERE serial_number = ?""",
                (p.get("nombre") or "", pid, lat, lon,
                 p.get("direccion") or "", fila["serial_number"]))
        else:
            conn.execute(
                """INSERT INTO plantas_noor
                   (serial_number, alias, plant_id, latitud, longitud, direccion,
                    vinculado, activo)
                   VALUES (?, ?, ?, ?, ?, ?, 0, 1)""",
                (serial, p.get("nombre") or "", pid, lat, lon,
                 p.get("direccion") or ""))
        n += 1
    conn.commit()
    return n


def actualizar_contrato(conn: sqlite3.Connection, nic: str, datos: dict) -> bool:
    """Edita la ficha completa del cliente tal cual se envia (permite vaciar campos).

    A diferencia de `upsert_contrato`, aqui un campo vacio SI se guarda vacio:
    es el formulario de edicion del administrador.
    """
    campos = {k: v for k, v in datos.items() if k in CAMPOS_EDITABLES}
    if not campos:
        return False
    if "razon_social" in campos:
        campos["nombre_normalizado"] = normalizar_razon_social(campos["razon_social"] or "")
    sets = ", ".join(f"{k} = ?" for k in campos)
    cur = conn.execute(f"UPDATE contratos SET {sets}, updated_at = ? WHERE nic = ?",
                       [*campos.values(), ahora(), str(nic)])
    conn.commit()
    return cur.rowcount > 0


DIAS_PAPELERA = 30


# --------------------------------------------------------------- cotizaciones
# Ya se hicieron 12 cotizaciones antes de este modulo: la proxima es la 13.
NUMERO_INICIAL_COTIZACION = 12


def siguiente_numero_cotizacion(conn) -> str:
    """Numero correlativo: sigue desde el mayor guardado (o desde el 12 historico)."""
    fila = conn.execute(
        "SELECT MAX(CAST(numero AS INTEGER)) AS m FROM cotizaciones").fetchone()
    ultimo = int(fila["m"]) if fila and fila["m"] else 0
    return f"{max(ultimo, NUMERO_INICIAL_COTIZACION) + 1:06d}"


MONEDAS = ("DOP", "USD")


def codigo_moneda(valor) -> str:
    """Devuelve 'DOP' o 'USD'. Acepta el código o el nombre viejo guardado."""
    texto = str(valor or "").strip().lower()
    if texto.startswith(("usd", "us$", "dolar", "dólar", "dolares", "dólares", "us")):
        return "USD"
    return "DOP"


def nombre_moneda(valor) -> str:
    return ("Dólares (USD)" if codigo_moneda(valor) == "USD"
            else "Pesos Dominicanos (DOP)")


# -------------------------------------------------- inversión y ganancia
RUBROS_INVERSION = (
    "1. Materiales y Equipos",
    "2. Procesos / Trámites (CNE, DGII, Otros)",
    "3. Viáticos y Transporte",
    "4. Horas Hombre (Equipo Interno)",
    "5. Contratistas y Subcontratos",
)

ESTADOS_PROYECTO = ("Cotizado / Por Iniciar", "En Ejecución", "Finalizado")

TASA_REFERENCIA_DEFECTO = 60.5


def estado_cobro(cobrado: float, venta: float) -> str:
    """Estado de cobro derivado del dinero: Sin cobrar / Cobro parcial / Cobrado."""
    cobrado = float(cobrado or 0)
    venta = float(venta or 0)
    if venta <= 0:
        return "Sin venta"
    if cobrado >= venta - 0.005:   # tolerancia de redondeo
        return "Cobrado"
    if cobrado > 0:
        return "Cobro parcial"
    return "Sin cobrar"


def convertir_moneda(total_origen: float, moneda, tasa: float) -> tuple[float, float]:
    """(costo_usd, costo_rd) según la moneda de la partida.

    Con tasa 0 o vacia NO se puede convertir: antes una partida en RD$ de
    6,000 con tasa 0 contaba como 6,000 USD e inflaba la inversion hasta x60.
    Se lanza ValueError y el endpoint responde 400.
    """
    total = float(total_origen or 0)
    if not total:
        return 0.0, 0.0
    try:
        tasa = float(tasa or 0)
    except (TypeError, ValueError):
        tasa = 0.0
    if tasa <= 0:
        raise ValueError("La tasa de cambio debe ser mayor que 0 para convertir montos")
    if codigo_moneda(moneda) == "USD":
        return total, total * tasa
    return total / tasa, total


def config_inversion_get(conn, clave: str, defecto: str = "") -> str:
    fila = conn.execute("SELECT valor FROM config_inversion WHERE clave=?", (clave,)).fetchone()
    return str(fila["valor"]) if fila else defecto


def config_inversion_set(conn, clave: str, valor) -> None:
    conn.execute(
        "INSERT INTO config_inversion(clave, valor) VALUES(?,?) "
        "ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
        (clave, str(valor)),
    )
    conn.commit()


def tasa_referencia(conn) -> float:
    try:
        return float(config_inversion_get(conn, "tasa_referencia") or TASA_REFERENCIA_DEFECTO)
    except (TypeError, ValueError):
        return TASA_REFERENCIA_DEFECTO


def _totales_inversion(conn, proyecto_id: int) -> tuple[float, float, dict]:
    filas = conn.execute(
        "SELECT rubro, SUM(costo_usd) usd, SUM(costo_rd) rd FROM proyectos_partidas "
        "WHERE proyecto_id=? GROUP BY rubro", (proyecto_id,)).fetchall()
    por_rubro = {f["rubro"]: ((f["usd"] or 0), (f["rd"] or 0)) for f in filas}
    return (sum(v[0] for v in por_rubro.values()),
            sum(v[1] for v in por_rubro.values()), por_rubro)


def _proyecto_con_totales(conn, fila) -> dict:
    inv_usd, inv_rd, por_rubro = _totales_inversion(conn, fila["id"])
    venta = float(fila["precio_venta"] or 0)
    cobrado = float(fila["cobrado"] or 0)
    ganancia = venta - inv_usd
    d = dict(fila)
    d.update({
        "inversion_usd": inv_usd, "inversion_rd": inv_rd, "por_rubro": por_rubro,
        "ganancia": ganancia, "margen": (ganancia / venta) if venta else 0.0,
        "por_cobrar": venta - cobrado, "flujo": cobrado - inv_usd,
        "estado_cobro": estado_cobro(cobrado, venta),
    })
    return d


def lista_proyectos_inversion(conn) -> list[dict]:
    return [_proyecto_con_totales(conn, f)
            for f in conn.execute("SELECT * FROM proyectos_inversion ORDER BY id").fetchall()]


def obtener_proyecto_inversion(conn, pid: int) -> dict | None:
    f = conn.execute("SELECT * FROM proyectos_inversion WHERE id=?", (pid,)).fetchone()
    return _proyecto_con_totales(conn, f) if f else None


def partidas_proyecto(conn, proyecto_id: int) -> list[dict]:
    return conn.execute(
        "SELECT * FROM proyectos_partidas WHERE proyecto_id=? ORDER BY id",
        (proyecto_id,)).fetchall()


def guardar_proyecto_inversion(conn, datos: dict) -> int:
    cur = conn.execute(
        "INSERT INTO proyectos_inversion "
        "(codigo, cliente, estado, proyecto, tasa_ref, precio_venta, cobrado, creado_por) "
        "VALUES (?,?,?,?,?,?,?,?) RETURNING id",
        (str(datos.get("codigo") or ""), str(datos.get("cliente") or ""),
         str(datos.get("estado") or "Cotizado / Por Iniciar"),
         str(datos.get("proyecto") or ""), float(datos.get("tasa_ref") or 0),
         float(datos.get("precio_venta") or 0), float(datos.get("cobrado") or 0),
         str(datos.get("creado_por") or "")),
    )
    fila = cur.fetchone()
    conn.commit()
    return int(fila["id"]) if fila else 0


#: columnas editables de un proyecto y su conversion. La lista es fija, asi que
#: el nombre que se interpola en el UPDATE nunca viene del usuario.
_CAMPOS_PROYECTO = (("codigo", str), ("cliente", str), ("estado", str),
                    ("proyecto", str), ("tasa_ref", float),
                    ("precio_venta", float), ("cobrado", float))


def actualizar_proyecto_inversion(conn, pid: int, datos: dict) -> None:
    """Actualiza solo los campos presentes (None = no tocar).

    Antes escribia siempre las 7 columnas, asi que un guardado incompleto ponia
    '', 0 y 0 y borraba la venta y lo cobrado que ya estaban.
    """
    sets, valores = [], []
    for columna, cast in _CAMPOS_PROYECTO:
        valor = datos.get(columna)
        if valor is None:
            continue
        sets.append(f"{columna}=?")
        valores.append(cast(valor))
    if not sets:
        return
    valores.append(int(pid))
    conn.execute("UPDATE proyectos_inversion SET " + ", ".join(sets) + " WHERE id=?",
                 valores)
    conn.commit()


def guardar_partida(conn, datos: dict) -> None:
    cantidad = float(datos.get("cantidad") or 0)
    unitario = float(datos.get("costo_unitario") or 0)
    total = cantidad * unitario
    usd, rd = convertir_moneda(total, datos.get("moneda"), datos.get("tasa"))
    conn.execute(
        "INSERT INTO proyectos_partidas "
        "(proyecto_id, fecha, rubro, descripcion, proveedor, cantidad, unidad, "
        " costo_unitario, moneda, tasa, total_origen, costo_usd, costo_rd) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (int(datos["proyecto_id"]), str(datos.get("fecha") or ""),
         str(datos.get("rubro") or ""), str(datos.get("descripcion") or ""),
         str(datos.get("proveedor") or ""), cantidad, str(datos.get("unidad") or "Und"),
         unitario, codigo_moneda(datos.get("moneda")), float(datos.get("tasa") or 0),
         total, usd, rd),
    )
    conn.commit()


def eliminar_partida(conn, partida_id: int, proyecto_id: int | None = None) -> int:
    """Borra la partida y devuelve cuantas filas elimino (0 = no era de ese proyecto).

    `proyecto_id` valida la pertenencia: sin el, cambiar el id en la URL permitia
    borrar costos de otro proyecto y alterar su ganancia.
    """
    if proyecto_id is None:
        cur = conn.execute("DELETE FROM proyectos_partidas WHERE id=?", (int(partida_id),))
    else:
        cur = conn.execute("DELETE FROM proyectos_partidas WHERE id=? AND proyecto_id=?",
                           (int(partida_id), int(proyecto_id)))
    conn.commit()
    return int(cur.rowcount or 0)


def eliminar_proyecto_inversion(conn, pid: int) -> None:
    conn.execute("DELETE FROM proyectos_partidas WHERE proyecto_id=?", (pid,))
    conn.execute("DELETE FROM proyectos_inversion WHERE id=?", (pid,))
    conn.commit()


def resumen_inversion(conn) -> dict:
    proyectos = lista_proyectos_inversion(conn)
    ventas = sum(float(p["precio_venta"] or 0) for p in proyectos)
    inversion = sum(float(p["inversion_usd"] or 0) for p in proyectos)
    ganancia = sum(float(p["ganancia"] or 0) for p in proyectos)
    return {"ventas": ventas, "inversion": inversion, "ganancia": ganancia,
            "margen": (ganancia / ventas) if ventas else 0.0, "n": len(proyectos)}


def composicion_inversion(conn) -> list[dict]:
    """Total invertido por rubro (todos los proyectos), en USD y RD$."""
    filas = conn.execute(
        "SELECT rubro, SUM(costo_usd) usd, SUM(costo_rd) rd FROM proyectos_partidas "
        "GROUP BY rubro ORDER BY rubro").fetchall()
    return [{"rubro": f["rubro"], "usd": (f["usd"] or 0), "rd": (f["rd"] or 0)}
            for f in filas]


TIPOS_DOCUMENTO = ("RNC", "Cédula")


def _tipo_documento(valor) -> str:
    """Normaliza el tipo de documento: RNC o Cédula (por defecto RNC)."""
    texto = str(valor or "").strip().lower()
    if texto.startswith(("ced", "céd", "ci")):
        return "Cédula"
    return "RNC"


def guardar_cotizacion(conn, datos: dict) -> int:
    """Inserta la cotizacion (los renglones van como JSON) y devuelve su id."""
    import json as _json

    items = _json.dumps(datos.get("items") or [], ensure_ascii=False)
    cur = conn.execute(
        """INSERT INTO cotizaciones
           (numero, fecha, cliente_nombre, cliente_rnc, cliente_doc_tipo, cliente_direccion,
            moneda, tasa_cambio, items, subtotal, itbis, comision_pct, comision, total,
            notas, nota_interna, firma, firma_id, token, creado_por, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (str(datos.get("numero") or ""), str(datos.get("fecha") or hoy()),
         str(datos.get("cliente_nombre") or ""), str(datos.get("cliente_rnc") or ""),
         _tipo_documento(datos.get("cliente_doc_tipo")),
         str(datos.get("cliente_direccion") or ""),
         codigo_moneda(datos.get("moneda")),
         float(datos.get("tasa_cambio") or 1), items,
         float(datos.get("subtotal") or 0), float(datos.get("itbis") or 0),
         float(datos.get("comision_pct") or 0), float(datos.get("comision") or 0),
         float(datos.get("total") or 0), str(datos.get("notas") or ""),
         str(datos.get("nota_interna") or ""),
         str(datos.get("firma") or ""),
         (int(datos["firma_id"]) if datos.get("firma_id") else None),
         (str(datos.get("token") or "").strip() or None),
         str(datos.get("creado_por") or ""), ahora()))
    conn.commit()
    return int(cur.lastrowid or 0)


def _cotizacion_dict(fila) -> dict:
    import json as _json

    datos = dict(fila)
    try:
        datos["items"] = _json.loads(datos.get("items") or "[]")
    except ValueError:
        datos["items"] = []
    return datos


def lista_cotizaciones(conn, limite: int = 200) -> list[dict]:
    filas = conn.execute(
        """SELECT * FROM cotizaciones ORDER BY id DESC LIMIT ?""", (limite,)).fetchall()
    return [_cotizacion_dict(f) for f in filas]


def lista_cotizaciones_de(conn, creado_por: str, limite: int = 200) -> list[dict]:
    """Solo las cotizaciones que creó un usuario (el resto ve las propias)."""
    filas = conn.execute(
        """SELECT * FROM cotizaciones WHERE creado_por = ? ORDER BY id DESC LIMIT ?""",
        (creado_por, limite)).fetchall()
    return [_cotizacion_dict(f) for f in filas]


def guardar_firma(conn, datos: dict) -> int:
    """Registra una firma o sello subido (PNG/JPG) con su posición en el PDF."""
    conn.execute(
        """INSERT INTO firmas (nombre, cargo, archivo, ancho, x, y, activo, created_at)
           VALUES (?,?,?,?,?,?,1,?)""",
        (str(datos.get("nombre") or ""), str(datos.get("cargo") or ""),
         str(datos.get("archivo") or ""), float(datos.get("ancho") or 160),
         (float(datos["x"]) if datos.get("x") is not None else None),
         (float(datos["y"]) if datos.get("y") is not None else None),
         ahora()))
    fila = conn.execute("SELECT id FROM firmas ORDER BY id DESC LIMIT 1").fetchone()
    conn.commit()
    return int(fila["id"] if isinstance(fila, dict) else fila[0])


def lista_firmas(conn) -> list[dict]:
    filas = conn.execute("SELECT * FROM firmas WHERE activo = 1 ORDER BY id").fetchall()
    return [dict(f) for f in filas]


def obtener_firma(conn, firma_id: int) -> dict | None:
    fila = conn.execute("SELECT * FROM firmas WHERE id = ?", (int(firma_id),)).fetchone()
    return dict(fila) if fila else None


def ubicar_firma(conn, firma_id: int, x: float, y: float, ancho: float) -> None:
    """Guarda dónde va la firma en la hoja (puntos PDF) para reusarla."""
    conn.execute("UPDATE firmas SET x = ?, y = ?, ancho = ? WHERE id = ?",
                 (float(x), float(y), float(ancho), int(firma_id)))
    conn.commit()


def cambiar_archivo_firma(conn, firma_id: int, archivo: str) -> None:
    """Reemplaza la imagen de una firma (por ejemplo al quitarle el fondo)."""
    conn.execute("UPDATE firmas SET archivo = ? WHERE id = ?", (str(archivo), int(firma_id)))
    conn.commit()


def eliminar_firma(conn, firma_id: int) -> None:
    conn.execute("UPDATE firmas SET activo = 0 WHERE id = ?", (int(firma_id),))
    conn.commit()


def firmar_cotizacion(conn, cotizacion_id: int, firma_id: int | None,
                      x: float | None = None, y: float | None = None,
                      ancho: float | None = None) -> None:
    """Pone (o cambia) la firma de una cotización ya guardada.

    La posición es de esa cotización: si se mueve la firma no se toca la de
    las demás. Con `firma_id=None` se quita el sello y queda sólo la línea.
    """
    conn.execute("""UPDATE cotizaciones
                    SET firma_id = ?, firma_x = ?, firma_y = ?, firma_ancho = ?
                    WHERE id = ?""",
                 (int(firma_id) if firma_id else None,
                  float(x) if x is not None else None,
                  float(y) if y is not None else None,
                  float(ancho) if ancho is not None else None,
                  int(cotizacion_id)))
    conn.commit()


def anotar_cotizacion(conn, cotizacion_id: int, nota: str) -> None:
    """Guarda (o cambia) la nota interna del sistema de una cotización."""
    conn.execute("UPDATE cotizaciones SET nota_interna = ? WHERE id = ?",
                 (str(nota or "").strip(), int(cotizacion_id)))
    conn.commit()


def cotizacion_por_token(conn, token: str) -> dict | None:
    """Busca la cotización guardada con ese envío (evita duplicados)."""
    token = (token or "").strip()
    if not token:
        return None
    fila = conn.execute("SELECT * FROM cotizaciones WHERE token = ?", (token,)).fetchone()
    return _cotizacion_dict(fila) if fila else None


def obtener_cotizacion(conn, cotizacion_id: int) -> dict | None:
    fila = conn.execute("SELECT * FROM cotizaciones WHERE id = ?",
                        (cotizacion_id,)).fetchone()
    return _cotizacion_dict(fila) if fila else None


def eliminar_cotizacion(conn, cotizacion_id: int) -> None:
    conn.execute("DELETE FROM cotizaciones WHERE id = ?", (cotizacion_id,))
    conn.commit()


def facturas_reenviables(conn) -> dict[str, list[dict]]:
    """Facturas que se pueden reenviar, agrupadas por NIC (la mas nueva primero).

    Alimenta el desplegable de «Reenviar facturas»: ahi se elige una factura
    concreta, no solo la ultima del cliente.
    """
    filas = conn.execute(
        """SELECT id, nic, corte, periodo_ini, periodo_fin, kwh, facturado,
                  COALESCE(enviada, 0) AS enviada, estado
           FROM facturas
           WHERE estado IN ('descargada', 'descartada')
           ORDER BY nic, corte DESC, id DESC""").fetchall()
    salida: dict[str, list[dict]] = {}
    for f in filas:
        datos = dict(f)
        salida.setdefault(str(datos["nic"]), []).append(datos)
    return salida


def clientes_con_ultima_factura(conn) -> list[dict]:
    """Todos los clientes con su factura mas reciente (para el modulo Reenviar)."""
    filas = conn.execute(
        """SELECT c.nic, c.razon_social, c.nombre_normalizado, c.alias, c.asesor,
                  COALESCE(c.proveedor, 'edenorte') AS proveedor,
                  f.id AS factura_id, f.corte, f.facturado, f.estado AS estado_factura,
                  f.enviada, COALESCE(f.tg_file_id, '') AS tg_file_id
             FROM contratos c
             LEFT JOIN facturas f ON f.id = (
                  SELECT id FROM facturas
                   WHERE nic = c.nic AND estado IN ('descargada', 'descartada')
                   ORDER BY corte DESC, id DESC LIMIT 1)
            WHERE COALESCE(c.estado, 'agregado') <> 'borrado' AND c.activo = 1
            ORDER BY c.nombre_normalizado, c.nic""").fetchall()
    return [dict(f) for f in filas]


def contratos_papelera(conn) -> list[dict]:
    """Clientes en la papelera, con cuantos dias les quedan."""
    filas = conn.execute(
        """SELECT nic, razon_social, proveedor, borrado_at, notas
           FROM contratos WHERE estado = 'borrado' ORDER BY borrado_at DESC""").fetchall()
    from datetime import datetime as _dt

    salida = []
    for f in filas:
        fila = dict(f)
        dias = None
        if fila.get("borrado_at"):
            try:
                cuando = _dt.fromisoformat(str(fila["borrado_at"])[:19])
                dias = max(0, DIAS_PAPELERA - (_dt.now() - cuando).days)
            except ValueError:
                dias = DIAS_PAPELERA
        fila["dias_restantes"] = dias
        salida.append(fila)
    return salida


def purgar_papelera(conn, dias: int = DIAS_PAPELERA) -> list[str]:
    """Borra DEFINITIVAMENTE lo que lleva mas de `dias` en la papelera.

    Se lleva todo lo del cliente: contrato, facturas, pendientes y proyectos.
    Devuelve los NIC purgados.
    """
    from datetime import datetime as _dt

    limite = _dt.now().timestamp() - dias * 86400
    purgados = []
    for fila in conn.execute(
            "SELECT nic, borrado_at FROM contratos WHERE estado = 'borrado'").fetchall():
        nic = str(fila["nic"])
        cuando = fila["borrado_at"]
        if not cuando:
            # sin fecha no se puede saber la antiguedad: se sella ahora y se espera.
            # (antes se purgaba de inmediato: se perdieron clientes recien eliminados)
            conn.execute("UPDATE contratos SET borrado_at = ? WHERE nic = ?", (ahora(), nic))
            continue
        try:
            viejo = _dt.fromisoformat(str(cuando)[:19]).timestamp() <= limite
        except ValueError:
            conn.execute("UPDATE contratos SET borrado_at = ? WHERE nic = ?", (ahora(), nic))
            continue
        if not viejo:
            continue
        for tabla in ("facturas", "pendientes", "proyectos"):
            conn.execute(f"DELETE FROM {tabla} WHERE nic = ?", (nic,))
        conn.execute("DELETE FROM contratos WHERE nic = ?", (nic,))
        purgados.append(nic)
    if purgados:
        log_evento(conn, "aviso",
                   f"Papelera: {len(purgados)} cliente(s) eliminados definitivamente",
                   ", ".join(purgados)[:200])
    conn.commit()
    return purgados


def listar_contratos(conn: sqlite3.Connection, solo_activos: bool = True) -> list[sqlite3.Row]:
    sql = "SELECT * FROM contratos WHERE COALESCE(estado, 'agregado') <> 'borrado'"
    if solo_activos:
        sql += " AND activo = 1"
    sql += " ORDER BY nic"
    return conn.execute(sql).fetchall()


def obtener_contrato(conn: sqlite3.Connection, nic: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM contratos WHERE nic = ?", (str(nic),)).fetchone()


def eliminar_contrato(conn, nic: str, motivo: str = "") -> None:
    """Marca el cliente como 'borrado' sin perder su historial de facturas.

    Antes se hacia DELETE: se perdia el rastro de que ese NIC existio y por que
    desaparecio. Ahora queda la fila con estado='borrado' (y activo=0) para que
    no se liste ni se procese.
    """
    nic = str(nic).strip()
    nota = (f"eliminado {ahora()}" + (f": {motivo}" if motivo else ""))[:200]
    conn.execute(
        "UPDATE contratos SET estado = 'borrado', activo = 0, borrado_at = ?, updated_at = ?, "
        "notas = CASE WHEN COALESCE(notas, '') = '' THEN ? ELSE notas END "
        "WHERE nic = ?", (ahora(), ahora(), nota, nic))
    # sin contrato no tiene sentido seguir reintentando sus pendientes
    conn.execute("DELETE FROM pendientes WHERE nic = ?", (nic,))
    conn.commit()


# ------------------------------------------------------------------- facturas
def guardar_factura(conn: sqlite3.Connection, datos: dict) -> int:
    """Inserta o actualiza la factura SIN perder su id ni el estado de envio.

    `INSERT OR REPLACE` borra y recrea la fila: cambiaba el id y dejaba
    `enviada=0`, asi que la misma factura se reenviaba a Telegram. Aqui se hace
    upsert por `ref_pago` (que es UNIQUE) conservando id/enviada/created_at.
    """
    datos = {k: v for k, v in datos.items() if k != "id"}
    campos = list(datos)
    marcas = ",".join("?" for _ in campos)
    ref = datos.get("ref_pago")
    if not ref:                       # sin referencia no hay upsert posible
        cur = conn.execute(
            f"INSERT INTO facturas ({','.join(campos)}) VALUES ({marcas})",
            list(datos.values()))
        conn.commit()
        return int(cur.lastrowid or 0)

    actualiza = ", ".join(f"{c}=excluded.{c}" for c in campos if c != "ref_pago")
    conn.execute(
        f"INSERT INTO facturas ({','.join(campos)}) VALUES ({marcas}) "
        f"ON CONFLICT(ref_pago) DO UPDATE SET {actualiza}",
        list(datos.values()),
    )
    conn.commit()
    fila = conn.execute("SELECT id FROM facturas WHERE ref_pago = ?", (ref,)).fetchone()
    return int(fila["id"]) if fila else 0


def necesita_pdf(conn, ref_pago: str) -> bool:
    """True si esa factura esta en la base pero sin archivo (hay que bajarlo)."""
    fila = conn.execute("SELECT estado, COALESCE(pdf_path, '') AS pdf FROM facturas"
                        " WHERE ref_pago = ?", (str(ref_pago),)).fetchone()
    if fila is None:
        return True
    return fila["estado"] in (None, "", "sin_pdf") or not fila["pdf"]


def estado_factura(conn, ref_pago: str) -> str | None:
    """Estado guardado de esa referencia (None si no esta en la base)."""
    fila = conn.execute("SELECT estado FROM facturas WHERE ref_pago = ?",
                        (str(ref_pago),)).fetchone()
    return fila["estado"] if fila else None


def facturas_sin_pdf(conn, nic: str) -> list:
    """Facturas que el portal lista pero cuyo PDF ya no entrega."""
    return conn.execute(
        """SELECT * FROM facturas
           WHERE nic = ? AND estado = 'sin_pdf'
           ORDER BY emision DESC, id DESC""", (str(nic),)).fetchall()


def factura_existe(conn: sqlite3.Connection, ref_pago: str) -> bool:
    return conn.execute("SELECT 1 FROM facturas WHERE ref_pago = ?",
                        (str(ref_pago),)).fetchone() is not None


def facturas_del_dia(conn: sqlite3.Connection, fecha: str | None = None) -> list[sqlite3.Row]:
    fecha = fecha or hoy()
    return conn.execute(
        "SELECT * FROM facturas WHERE corte = ? AND estado = 'descargada' ORDER BY nic", (fecha,)
    ).fetchall()


def facturas_sin_enviar(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM facturas WHERE enviada = 0 AND estado = 'descargada' ORDER BY nic"
    ).fetchall()


def marcar_enviadas(conn: sqlite3.Connection, ids: list[int], chat_id: str,
                    detalles: dict[int, dict] | None = None) -> None:
    """Marca como enviadas y guarda el file_id/message_id de Telegram.

    Con el file_id el panel puede volver a mostrar el PDF aunque el archivo ya no
    este en disco (se borra despues de enviarlo).
    """
    if not ids:
        return
    marcas = ",".join("?" for _ in ids)
    conn.execute(f"UPDATE facturas SET enviada = 1 WHERE id IN ({marcas})", ids)
    for factura_id, datos in (detalles or {}).items():
        file_id = (datos or {}).get("file_id") or ""
        message_id = (datos or {}).get("message_id")
        if file_id:
            conn.execute(
                "UPDATE facturas SET tg_file_id = ?, tg_message_id = ? WHERE id = ?",
                (file_id, str(message_id) if message_id else "", factura_id))
    conn.commit()


def asesores(conn) -> list[dict]:
    """Asesores que ya se usaron alguna vez, con cuantos clientes tiene cada uno."""
    filas = conn.execute(
        """SELECT TRIM(asesor) AS asesor, COUNT(*) AS clientes
           FROM contratos
           WHERE TRIM(COALESCE(asesor, '')) <> ''
           GROUP BY TRIM(asesor)
           ORDER BY LOWER(TRIM(asesor))""").fetchall()
    return [dict(f) for f in filas]


def factura_ya_enviada(conn: sqlite3.Connection, ref_pago: str) -> bool:
    """True si esa factura ya salio al grupo (por marca o por tener file_id)."""
    fila = conn.execute(
        "SELECT enviada, tg_file_id FROM facturas WHERE ref_pago = ?", (str(ref_pago),)
    ).fetchone()
    if not fila:
        return False
    return bool(fila["enviada"]) or bool(fila["tg_file_id"] or "")


def ultima_factura(conn: sqlite3.Connection, nic: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM facturas WHERE nic = ? ORDER BY corte DESC, emision DESC LIMIT 1",
        (str(nic),)
    ).fetchone()


def historico_facturas(conn: sqlite3.Connection, nic: str) -> list[sqlite3.Row]:
    """Todas las facturas descargadas de un contrato, la mas reciente primero."""
    # descartada / sin_consumo tambien son facturas reales del cliente: si tienen
    # PDF se muestran (antes se escondian y el historial quedaba incompleto)
    return conn.execute(
        """SELECT * FROM facturas
           WHERE nic = ? AND estado IN ('descargada', 'descartada')
           ORDER BY corte DESC, id DESC""",
        (str(nic),),
    ).fetchall()


def clientes_mapa(conn: sqlite3.Connection) -> list[dict]:
    """Clientes con ubicacion y equipo instalado, para el modulo de mapa.

    Las 4 subconsultas correlacionadas por cliente (31 × 4 = 124 escaneos de
    `facturas`) tardaban ~18 s en Postgres sin indice compuesto. Se resuelve
    con un solo agregado agrupado por NIC: una pasada sobre la tabla.
    """
    postgres = getattr(conn, "driver", "sqlite") == "postgres"
    cond = "estado = 'descargada'"
    if postgres:
        # DISTINCT ON es la via rapida en Postgres para "ultima factura por NIC"
        filas = conn.execute(
            f"""SELECT c.*,
                       COALESCE(a.total_facturas, 0) AS total_facturas,
                       u.facturado AS ultimo_monto,
                       u.kwh AS ultimo_kwh,
                       u.corte AS ultimo_corte
                FROM contratos c
                LEFT JOIN (SELECT nic, COUNT(*) AS total_facturas
                           FROM facturas WHERE {cond} GROUP BY nic) a ON a.nic = c.nic
                LEFT JOIN (SELECT DISTINCT ON (nic) nic, facturado, kwh, corte
                           FROM facturas WHERE {cond}
                           ORDER BY nic, corte DESC) u ON u.nic = c.nic
                ORDER BY c.nic"""
        ).fetchall()
    else:
        filas = conn.execute(
            f"""SELECT c.*,
                       COALESCE(a.total_facturas, 0) AS total_facturas,
                       u.facturado AS ultimo_monto,
                       u.kwh AS ultimo_kwh,
                       u.corte AS ultimo_corte
                FROM contratos c
                LEFT JOIN (SELECT nic, COUNT(*) AS total_facturas
                           FROM facturas WHERE {cond} GROUP BY nic) a ON a.nic = c.nic
                LEFT JOIN (SELECT f.nic, f.facturado, f.kwh, f.corte
                           FROM facturas f
                           JOIN (SELECT nic, MAX(corte) AS corte
                                 FROM facturas WHERE {cond} GROUP BY nic) m
                             ON m.nic = f.nic AND m.corte = f.corte
                           WHERE f.estado = 'descargada') u ON u.nic = c.nic
                ORDER BY c.nic"""
        ).fetchall()
    return [dict(f) for f in filas]


# ------------------------------------------------------------------ proyectos
def crear_proyecto(conn: sqlite3.Connection, datos: dict) -> int:
    campos = ["nic", "nombre", "tipo", "paneles", "capacidad_instalada", "inversores",
              "bateria", "capacidad_bateria", "fecha_instalacion", "asesor", "notas",
              "latitud", "longitud"]
    numericos = ("capacidad_instalada", "capacidad_bateria", "latitud", "longitud")
    valores = [datos.get(c) if datos.get(c) not in ("", None) else
               (None if c in numericos else "")
               for c in campos]
    cursor = conn.execute(
        f"INSERT INTO proyectos ({','.join(campos)}) VALUES ({','.join('?' for _ in campos)})",
        valores,
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def cambiar_tipo_proyecto(conn: sqlite3.Connection, proyecto_id: int, tipo: str) -> str:
    """Cambia el tipo de un proyecto instalado y devuelve el NIC (para volver)."""
    fila = conn.execute("SELECT nic FROM proyectos WHERE id = ?", (int(proyecto_id),)).fetchone()
    if fila is None:
        return ""
    conn.execute("UPDATE proyectos SET tipo = ? WHERE id = ?",
                 (str(tipo or "").strip()[:60], int(proyecto_id)))
    conn.commit()
    return str(fila["nic"])


def listar_proyectos(conn: sqlite3.Connection, nic: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM proyectos WHERE nic = ? ORDER BY fecha_instalacion DESC, id DESC",
        (str(nic),),
    ).fetchall()


def eliminar_proyecto(conn: sqlite3.Connection, proyecto_id: int) -> None:
    conn.execute("DELETE FROM proyectos WHERE id = ?", (int(proyecto_id),))
    conn.commit()


def resumen_dashboard(conn: sqlite3.Connection) -> dict:
    """Datos agregados para la vista grafica del panel."""
    clientes = conn.execute(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN activo = 1 THEN 1 ELSE 0 END) AS activos,
                  SUM(CASE WHEN dia_corte IS NULL OR dia_corte = 0 THEN 1 ELSE 0 END) AS sin_corte
           FROM contratos"""
    ).fetchone()
    facturas = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(facturado), 0) AS monto,
                  COALESCE(SUM(kwh), 0) AS kwh,
                  SUM(CASE WHEN enviada = 0 THEN 1 ELSE 0 END) AS sin_enviar
           FROM facturas WHERE estado = 'descargada'"""
    ).fetchone()
    por_dia: dict[int, int] = {}
    # cortes por dia del mes, calculado en Python para no depender de fechas
    for fila in conn.execute("SELECT dia_corte FROM contratos WHERE dia_corte IS NOT NULL"):
        dia = int(fila["dia_corte"])
        por_dia[dia] = por_dia.get(dia, 0) + 1
    meses = [dict(r) for r in conn.execute(
        """SELECT substr(corte, 1, 7) AS mes, COUNT(*) AS facturas,
                  COALESCE(SUM(facturado), 0) AS monto, COALESCE(SUM(kwh), 0) AS kwh
           FROM facturas WHERE estado = 'descargada' AND corte IS NOT NULL
           GROUP BY mes ORDER BY mes DESC LIMIT 12"""
    )]
    return {
        "clientes": dict(clientes),
        "facturas": dict(facturas),
        "pendientes": len(pendientes_abiertos(conn)),
        "cortes_por_dia": [{"dia": d, "clientes": por_dia.get(d, 0)} for d in range(1, 32)],
        "facturas_por_mes": list(reversed(meses)),
    }


def resumen_clientes(conn: sqlite3.Connection) -> list[dict]:
    """Contratos con conteo de facturas y datos de la ultima factura."""
    filas = conn.execute(
        """SELECT c.*,
                  (SELECT COUNT(*) FROM facturas f
                    WHERE f.nic = c.nic AND f.estado = 'descargada') AS total_facturas,
                  (SELECT f.corte FROM facturas f
                    WHERE f.nic = c.nic AND f.estado = 'descargada'
                    ORDER BY f.corte DESC LIMIT 1) AS ultimo_corte,
                  (SELECT f.facturado FROM facturas f
                    WHERE f.nic = c.nic AND f.estado = 'descargada'
                    ORDER BY f.corte DESC LIMIT 1) AS ultimo_monto,
                  (SELECT f.kwh FROM facturas f
                    WHERE f.nic = c.nic AND f.estado = 'descargada'
                    ORDER BY f.corte DESC LIMIT 1) AS ultimo_kwh
           FROM contratos c
           ORDER BY c.activo DESC, c.nic"""
    ).fetchall()
    return [dict(f) for f in filas]


# ----------------------------------------------------------------- pendientes
def registrar_pendiente(conn: sqlite3.Connection, nic: str, fecha_corte: str,
                        detalle: str = "") -> None:
    fila = conn.execute(
        "SELECT id, intentos FROM pendientes WHERE nic = ? AND fecha_corte = ?",
        (str(nic), fecha_corte),
    ).fetchone()
    if fila:
        intentos = fila["intentos"] + 1
        estado = "atrasado" if intentos >= 3 else "pendiente"
        conn.execute(
            "UPDATE pendientes SET intentos = ?, ultimo_intento = ?, estado = ?, detalle = ? WHERE id = ?",
            (intentos, ahora(), estado, detalle, fila["id"]),
        )
    else:
        conn.execute(
            """INSERT INTO pendientes (nic, fecha_corte, primer_intento, ultimo_intento, intentos, estado, detalle)
               VALUES (?,?,?,?,1,'pendiente',?)""",
            (str(nic), fecha_corte, ahora(), ahora(), detalle),
        )
    conn.commit()


def cerrar_pendiente(conn: sqlite3.Connection, nic: str, fecha_corte: str) -> None:
    conn.execute(
        "UPDATE pendientes SET estado = 'resuelto', ultimo_intento = ? WHERE nic = ? AND fecha_corte = ?",
        (ahora(), str(nic), fecha_corte),
    )
    conn.commit()


def pendientes_abiertos(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Pendientes abiertos con el nombre del cliente (el NIC solo no dice quién es).

    Se toma el nombre del contrato: la razón social y, si está vacía, el titular de
    pago que figura en la factura.
    """
    return conn.execute(
        """SELECT p.*,
                  c.razon_social    AS razon_social,
                  c.titular_pago    AS titular_pago,
                  c.alias           AS alias,
                  COALESCE(NULLIF(c.razon_social, ''), NULLIF(c.titular_pago, ''),
                           NULLIF(c.alias, ''), '') AS cliente
             FROM pendientes p
             LEFT JOIN contratos c ON c.nic = p.nic
            WHERE p.estado IN ('pendiente','atrasado')
            ORDER BY p.fecha_corte, cliente"""
    ).fetchall()


# --------------------------------------------------------------------- eventos
def log_evento(conn: sqlite3.Connection, nivel: str, mensaje: str, detalle: str = "",
               usuario: str | None = None) -> None:
    """Anota un movimiento. Sin `usuario` se usa el de la peticion en curso."""
    quien = usuario if usuario is not None else usuario_en_curso.get()
    # la fecha va explicita: el DEFAULT del motor es UTC y descuadraba 4 horas
    conn.execute("INSERT INTO eventos (nivel, mensaje, detalle, usuario, fecha)"
                 " VALUES (?,?,?,?,?)",
                 (nivel, mensaje, detalle, (quien or "")[:60], ahora()))
    conn.commit()


def eventos_pagina(conn: sqlite3.Connection, usuario: str = "", texto: str = "",
                   nivel: str = "", limite: int = 100, offset: int = 0) -> list[sqlite3.Row]:
    """Movimientos filtrados, del mas nuevo al mas viejo."""
    sql = "SELECT id, fecha, nivel, mensaje, detalle, usuario FROM eventos WHERE 1=1"
    params: list = []
    if usuario:
        sql += " AND usuario = ?"
        params.append(usuario)
    if nivel:
        sql += " AND nivel = ?"
        params.append(nivel)
    if texto:
        sql += " AND (mensaje LIKE ? OR detalle LIKE ?)"
        params += [f"%{texto}%", f"%{texto}%"]
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params += [limite, offset]
    return conn.execute(sql, params).fetchall()


def contar_eventos(conn: sqlite3.Connection, usuario: str = "", texto: str = "",
                   nivel: str = "") -> int:
    sql = "SELECT COUNT(*) AS n FROM eventos WHERE 1=1"
    params: list = []
    if usuario:
        sql += " AND usuario = ?"
        params.append(usuario)
    if nivel:
        sql += " AND nivel = ?"
        params.append(nivel)
    if texto:
        sql += " AND (mensaje LIKE ? OR detalle LIKE ?)"
        params += [f"%{texto}%", f"%{texto}%"]
    return conn.execute(sql, params).fetchone()["n"]


def usuarios_de_eventos(conn: sqlite3.Connection) -> list[str]:
    filas = conn.execute(
        "SELECT usuario, COUNT(*) AS n FROM eventos WHERE usuario <> '' "
        "GROUP BY usuario ORDER BY n DESC").fetchall()
    return [f["usuario"] for f in filas]


def ultimos_eventos(conn: sqlite3.Connection, limite: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM eventos ORDER BY id DESC LIMIT ?", (limite,)
    ).fetchall()


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Inicializa la base de datos del proyecto")
    ap.add_argument("--init", action="store_true", help="crea las tablas (SQLite o Postgres)")
    ap.add_argument("--estado", action="store_true", help="muestra el motor y los conteos")
    ap.add_argument("--importar", action="store_true",
                    help="copia los datos del SQLite local a la base configurada")
    args = ap.parse_args()

    motor = "postgres" if pg.es_postgres(pg.limpiar_url(config.DATABASE_URL)) else "sqlite"
    if args.estado:
        print(f"motor: {motor}")
        if motor == "sqlite":
            print(f"archivo: {config.DB_PATH}")
    if args.importar:
        if motor != "postgres":
            raise SystemExit("Para importar hay que configurar DATABASE_URL (Postgres)")
        init_db()
        origen = sqlite3.connect(config.DB_PATH)
        origen.row_factory = sqlite3.Row
        tablas = ("contratos", "facturas", "pendientes", "envios",
                  "usuarios", "proyectos", "eventos")
        with sesion() as destino:
            for tabla in tablas:
                filas = origen.execute(f"SELECT * FROM {tabla}").fetchall()
                if not filas:
                    continue
                destino.execute(f"DELETE FROM {tabla}")     # destino limpio
                # solo las columnas que existen en el destino (evita restos locales)
                sql_cols = destino.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = ?", (tabla,)).fetchall()
                en_destino = {f["column_name"] for f in sql_cols}
                cols = [c for c in filas[0].keys() if c in en_destino]
                sql = (f"INSERT INTO {tabla} ({','.join(cols)}) "
                       f"VALUES ({','.join('?' for _ in cols)})")
                for fila in filas:
                    destino.execute(sql, [fila[c] for c in cols])
                print(f"  {tabla:12} {len(filas)} filas copiadas")
            # al copiar ids explicitos la secuencia queda atrasada: se recoloca
            for tabla in ("facturas", "pendientes", "envios", "usuarios",
                          "proyectos", "eventos"):
                destino.execute(
                    f"SELECT setval(pg_get_serial_sequence('{tabla}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {tabla}), 1))")
            destino.commit()
        origen.close()
        print("importacion terminada")
        raise SystemExit(0)

    if args.init or not args.estado:
        init_db(forzar=True)
        print(f"base inicializada ({motor})")
    with sesion() as conn:
        for tabla in ("contratos", "facturas", "pendientes", "envios",
                      "usuarios", "proyectos", "eventos"):
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {tabla}").fetchone()["n"]
            print(f"  {tabla:12} {n}")


# ----------------------------------------------------- plantas Noor + historial
def guardar_snapshot(
    conn: sqlite3.Connection,
    serial_number: str,
    timestamp: str,
    pv_w: float | None,
    carga_w: float | None,
    red_w: float | None,
    bateria_w: float | None,
    soc: float | None,
) -> None:
    """Guarda un snapshot de potencia en historial_potencia (INSERT OR IGNORE)."""
    conn.execute(
        """INSERT OR IGNORE INTO historial_potencia
           (serial_number, timestamp, pv_w, carga_w, red_w, bateria_w, soc)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (serial_number, timestamp, pv_w, carga_w, red_w, bateria_w, soc),
    )
    conn.commit()


def historial_planta(
    conn: sqlite3.Connection,
    serial_number: str,
    inicio: str,
    fin: str,
) -> list[sqlite3.Row]:
    """Devuelve el historial de potencia de una planta entre dos timestamps ISO."""
    return conn.execute(
        """SELECT timestamp, pv_w, carga_w, eps_w, external_w, red_w, bateria_w,
                  soc, bat_voltage, bat_current, charge_current, discharge_current
           FROM historial_potencia
           WHERE serial_number = ? AND timestamp BETWEEN ? AND ?
           ORDER BY timestamp""",
        (serial_number, inicio, fin),
    ).fetchall()


# ----------------------------------------------------- solicitudes y precios




def lista_materiales(conn, solo_activos: bool = False) -> list[dict]:
    """Cada material con su precio vigente, su promedio, cuántos precios tiene y
    el histórico completo (para el submódulo de precios)."""
    sql = "SELECT * FROM materiales"
    if solo_activos:
        sql += " WHERE activo = 1"
    filas = conn.execute(sql + " ORDER BY LOWER(nombre)").fetchall()
    suplidores = {s["id"]: s["nombre"] for s in conn.execute(
        "SELECT id, nombre FROM suplidores").fetchall()}
    precios = conn.execute("SELECT * FROM material_precios ORDER BY id").fetchall()
    por_material: dict[int, list[dict]] = {}
    for p in precios:
        d = dict(p)
        d["suplidor"] = suplidores.get(p["suplidor_id"], "")
        por_material.setdefault(p["material_id"], []).append(d)
    out = []
    for f in filas:
        d = dict(f)
        hist = por_material.get(d["id"], [])
        d["historial"] = list(reversed(hist))
        vigente = hist[-1] if hist else {}
        d["precio"] = float(vigente.get("precio", 0) or 0)
        d["factor"] = float(vigente.get("factor", 1.18) or 1.18)
        d["promedio"] = round(sum(x["precio"] for x in hist) / len(hist), 4) if hist else 0.0
        d["n_precios"] = len(hist)
        out.append(d)
    return out


def historial_precios(conn, material_id: int) -> list[dict]:
    return [dict(f) for f in conn.execute(
        "SELECT mp.*, s.nombre AS suplidor FROM material_precios mp "
        "LEFT JOIN suplidores s ON s.id = mp.suplidor_id "
        "WHERE mp.material_id=? ORDER BY mp.id DESC",
        (material_id,)).fetchall()]


def guardar_material(conn, datos: dict) -> int:
    """Alta/edición del material. Si trae `precio`, agrega una entrada al
    histórico (nunca pisa la anterior)."""
    mid = datos.get("id") or 0
    nombre = (datos.get("nombre") or "").strip()
    unidad = (datos.get("unidad") or "Unidad").strip() or "Unidad"
    activo = 1 if datos.get("activo", 1) in (1, True, "1", "on") else 0
    if mid:
        conn.execute("UPDATE materiales SET nombre=?, unidad=?, activo=? WHERE id=?",
                     (nombre, unidad, activo, int(mid)))
    else:
        mid = conn.execute("INSERT INTO materiales (nombre, unidad, activo, creado_en) "
                           "VALUES (?, ?, ?, ?)",
                           (nombre, unidad, activo, ahora())).lastrowid
    if datos.get("precio") not in (None, ""):
        agregar_precio(conn, int(mid), datos.get("precio"), datos.get("factor"),
                       datos.get("creado_por"), datos.get("suplidor_id"))
    else:
        conn.commit()
    return int(mid)


def agregar_precio(conn, material_id: int, precio, factor=1.18, creado_por: str = "",
                   suplidor_id=None) -> int:
    try:
        p = round(float(precio), 4)
    except (TypeError, ValueError):
        p = 0.0
    try:
        f = float(factor) or 1.18
    except (TypeError, ValueError):
        f = 1.18
    try:
        sid = int(suplidor_id) if suplidor_id not in (None, "", "0") else None
    except (TypeError, ValueError):
        sid = None
    quien = (creado_por or usuario_en_curso.get() or "").strip()
    pid = conn.execute(
        "INSERT INTO material_precios (material_id, precio, factor, creado_por, "
        "creado_en, suplidor_id) VALUES (?, ?, ?, ?, ?, ?)",
        (material_id, p, f, quien, ahora(), sid)).lastrowid
    conn.commit()
    return int(pid)


def eliminar_material(conn, material_id: int) -> None:
    conn.execute("DELETE FROM material_precios WHERE material_id=?", (material_id,))
    conn.execute("DELETE FROM materiales WHERE id=?", (material_id,))
    conn.commit()


def _siguiente_numero_solicitud(conn) -> str:
    anio = date.today().year
    prefijo = f"RFQ-{anio}-"
    fila = conn.execute(
        "SELECT numero FROM solicitudes WHERE numero LIKE ? ORDER BY id DESC LIMIT 1",
        (prefijo + "%",)).fetchone()
    if fila:
        try:
            n = int(fila["numero"].rsplit("-", 1)[1]) + 1
        except (ValueError, IndexError):
            n = 1
    else:
        n = 1
    return f"{prefijo}{n:03d}"


def crear_solicitud(conn, datos: dict) -> int:
    nombre = (datos.get("nombre") or "").strip()
    numero = (datos.get("numero") or "").strip() or _siguiente_numero_solicitud(conn)
    creado_por = (datos.get("creado_por") or usuario_en_curso.get() or "").strip()
    sid = conn.execute(
        "INSERT INTO solicitudes (nombre, numero, fecha, moneda, empresa, rnc, "
        "solicitado_por, correo, direccion, estado, creado_por, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'borrador', ?, ?)",
        (nombre, numero, (datos.get("fecha") or hoy()).strip(),
         (datos.get("moneda") or "RD$").strip(), config.EMPRESA_NOMBRE,
         config.EMPRESA_RNC, (datos.get("solicitado_por") or "").strip(),
         (datos.get("correo") or "").strip(), (datos.get("direccion") or "").strip(),
         creado_por, ahora())).lastrowid
    conn.commit()
    return int(sid)


def lista_solicitudes(conn) -> list[dict]:
    out = []
    for f in conn.execute("SELECT * FROM solicitudes ORDER BY id DESC").fetchall():
        d = dict(f)
        d["n_items"] = conn.execute(
            "SELECT COUNT(*) AS n FROM solicitud_items WHERE solicitud_id=?",
            (d["id"],)).fetchone()["n"]
        out.append(d)
    return out


def obtener_solicitud(conn, sid: int) -> dict | None:
    f = conn.execute("SELECT * FROM solicitudes WHERE id=?", (sid,)).fetchone()
    if not f:
        return None
    d = dict(f)
    d["items"] = [dict(i) for i in conn.execute(
        "SELECT * FROM solicitud_items WHERE solicitud_id=? ORDER BY orden, id",
        (sid,)).fetchall()]
    return d


def guardar_items_solicitud(conn, sid: int, items: list[dict]) -> None:
    """Reemplaza los renglones. El importe = precio × cantidad, siempre."""
    conn.execute("DELETE FROM solicitud_items WHERE solicitud_id=?", (sid,))
    for orden, it in enumerate(items):
        descripcion = (it.get("descripcion") or "").strip()
        if not descripcion:
            continue
        try:
            precio = round(float(it.get("precio") or 0), 4)
        except (TypeError, ValueError):
            precio = 0.0
        try:
            cantidad = float(it.get("cantidad") or 0)
        except (TypeError, ValueError):
            cantidad = 0.0
        conn.execute(
            "INSERT INTO solicitud_items (solicitud_id, material_id, descripcion, "
            "unidad, precio, cantidad, importe, orden) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, it.get("material_id"), descripcion,
             (it.get("unidad") or "Unidad").strip() or "Unidad",
             precio, cantidad, round(precio * cantidad, 4), orden))
    conn.commit()


def actualizar_solicitud(conn, sid: int, datos: dict) -> None:
    conn.execute(
        "UPDATE solicitudes SET nombre=?, fecha=?, moneda=?, empresa=?, rnc=?, "
        "solicitado_por=?, correo=?, direccion=? WHERE id=?",
        ((datos.get("nombre") or "").strip(), (datos.get("fecha") or "").strip(),
         (datos.get("moneda") or "RD$").strip(), config.EMPRESA_NOMBRE,
         config.EMPRESA_RNC, (datos.get("solicitado_por") or "").strip(),
         (datos.get("correo") or "").strip(), (datos.get("direccion") or "").strip(),
         sid))
    conn.commit()


def eliminar_solicitud(conn, sid: int) -> None:
    conn.execute("DELETE FROM solicitud_items WHERE solicitud_id=?", (sid,))
    conn.execute("DELETE FROM solicitudes WHERE id=?", (sid,))
    conn.commit()


# ------------------------------------------------------------------ suplidores
def lista_suplidores(conn) -> list[dict]:
    return [dict(f) for f in conn.execute(
        "SELECT * FROM suplidores ORDER BY nombre").fetchall()]


def guardar_suplidor(conn, nombre: str, nota: str = "", sid: int | None = None) -> int:
    """Crea o actualiza un suplidor. Por nombre es upsert (no duplica)."""
    nombre = (nombre or "").strip()
    nota = (nota or "").strip()
    if sid:
        conn.execute("UPDATE suplidores SET nombre=?, nota=? WHERE id=?",
                     (nombre, nota, int(sid)))
        conn.commit()
        return int(sid)
    existente = conn.execute("SELECT id FROM suplidores WHERE nombre = ?",
                             (nombre,)).fetchone()
    if existente:
        conn.execute("UPDATE suplidores SET nota=? WHERE id=?", (nota, existente["id"]))
        conn.commit()
        return int(existente["id"])
    nuevo = conn.execute(
        "INSERT INTO suplidores (nombre, nota, created_at) VALUES (?, ?, ?)",
        (nombre, nota, ahora())).lastrowid
    conn.commit()
    return int(nuevo)


def eliminar_suplidor(conn, sid: int) -> None:
    conn.execute("UPDATE material_precios SET suplidor_id = NULL WHERE suplidor_id = ?",
                 (sid,))
    conn.execute("DELETE FROM suplidores WHERE id = ?", (sid,))
    conn.commit()


def comparacion_precios(conn, suplidor_id: int | None = None) -> list[dict]:
    """Precio más reciente por (material, suplidor) + solicitudes que lo usaron.

    El suplidor vive en el histórico de precios (material_precios), no en la
    solicitud: compara el precio que dio cada suplidor por material y muestra
    en qué solicitudes se usó ese material.
    """
    sql = (
        "SELECT mp.material_id, m.nombre AS material, m.unidad, mp.suplidor_id, "
        "       s.nombre AS suplidor, s.nota, mp.precio, mp.creado_en "
        "FROM material_precios mp "
        "JOIN materiales m ON m.id = mp.material_id "
        "LEFT JOIN suplidores s ON s.id = mp.suplidor_id "
    )
    args: list = []
    if suplidor_id:
        sql += "WHERE mp.suplidor_id = ? "
        args.append(int(suplidor_id))
    else:
        sql += "WHERE mp.suplidor_id IS NOT NULL "
    sql += "ORDER BY m.nombre, s.nombre, mp.id DESC"
    filas = [dict(f) for f in conn.execute(sql, args).fetchall()]
    # conservar solo el precio más reciente por (material, suplidor)
    vistos: set = set()
    ultimos: list[dict] = []
    for f in filas:
        clave = (f["material_id"], f["suplidor_id"])
        if clave in vistos:
            continue
        vistos.add(clave)
        ultimos.append(f)
    # solicitudes que usaron cada material
    usos = conn.execute(
        "SELECT si.material_id, sol.numero FROM solicitud_items si "
        "JOIN solicitudes sol ON sol.id = si.solicitud_id "
        "WHERE si.material_id IS NOT NULL ORDER BY sol.id DESC").fetchall()
    por_material: dict[int, list[str]] = {}
    for u in usos:
        lista = por_material.setdefault(u["material_id"], [])
        if u["numero"] not in lista:
            lista.append(u["numero"])
    for f in ultimos:
        f["solicitudes"] = por_material.get(f["material_id"], [])
    return ultimos
