"""Sistema de usuarios: hash de contrasenas, sesiones firmadas y permisos."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass

from . import config

ITERACIONES = 200_000
DURACION_SESION = 60 * 60 * 10  # 10 horas


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    sal = secrets.token_bytes(16)
    clave = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), sal, ITERACIONES)
    return "pbkdf2${}${}${}".format(
        ITERACIONES,
        base64.b64encode(sal).decode(),
        base64.b64encode(clave).decode(),
    )


def verificar_password(password: str, guardado: str) -> bool:
    try:
        _, iteraciones, sal_b64, clave_b64 = guardado.split("$")
        sal = base64.b64decode(sal_b64)
        esperado = base64.b64decode(clave_b64)
        calculado = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                        sal, int(iteraciones))
        return hmac.compare_digest(esperado, calculado)
    except Exception:
        return False


# --------------------------------------------------------------------- tokens
def _clave() -> bytes:
    return config.SECRET_KEY.encode("utf-8")


def crear_token(usuario_id: int) -> str:
    expira = int(time.time()) + DURACION_SESION
    carga = f"{usuario_id}:{expira}"
    firma = hmac.new(_clave(), carga.encode(), hashlib.sha256).hexdigest()[:32]
    return base64.urlsafe_b64encode(f"{carga}:{firma}".encode()).decode()


def leer_token(token: str | None) -> int | None:
    if not token:
        return None
    try:
        crudo = base64.urlsafe_b64decode(token.encode()).decode()
        usuario_id, expira, firma = crudo.split(":")
        carga = f"{usuario_id}:{expira}"
        esperado = hmac.new(_clave(), carga.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(firma, esperado):
            return None
        if int(expira) < int(time.time()):
            return None
        return int(usuario_id)
    except Exception:
        return None


# -------------------------------------------------------------------- usuarios
ROLES = ("admin", "gerente", "soporte", "asesor", "almacen", "contabilidad", "presupuesto", "recepcion")
ROLES_OPERADOR = ("admin", "gerente", "soporte")   # pueden correr descargas / exportar

# Nombre visible de cada rol en el panel (menú y lista de usuarios)
ETIQUETAS_ROL = {
    "admin": "Administrador",
    "gerente": "Gerente",
    "soporte": "Soporte",
    "asesor": "Asesor",
    "almacen": "Almacén",
    "contabilidad": "Contabilidad",
    "presupuesto": "Presupuesto",
    "recepcion": "Recepción",
}


def etiqueta_rol(rol: str) -> str:
    """Nombre visible del rol (para el menú y la lista de usuarios)."""
    return ETIQUETAS_ROL.get(rol, rol or "")


# Modulos del panel que se pueden habilitar por usuario (el admin los ve todos)
MODULOS = (
    ("panel", "Panel"),
    ("facturas", "Facturas"),
    ("clientes", "Clientes agregados"),
    ("nuevo_cliente", "Nuevo cliente"),
    ("mapa", "Mapa"),
    ("monitoreo", "Monitoreo"),
    ("reenviar", "Reenviar facturas"),
    ("cotizaciones", "Cotizaciones"),
    ("solicitudes", "Solicitud de Cotización"),
    ("inversiones", "Inversión y Ganancia"),
    ("telegram", "Conexión Telegram"),
    ("usuarios", "Usuarios"),
    ("eventos", "Actividad"),
    ("papelera", "Papelera"),
)
MODULOS_POR_ROL = {
    "admin": {m for m, _ in MODULOS},
    "soporte": {"panel", "facturas", "clientes", "nuevo_cliente", "mapa", "monitoreo", "reenviar",
                "cotizaciones", "solicitudes", "telegram"},
    "asesor": {"panel", "clientes", "mapa", "monitoreo"},
    "gerente": {m for m, _ in MODULOS} - {"usuarios", "eventos", "papelera"},
    "almacen": {"panel", "solicitudes", "clientes", "mapa", "monitoreo"},
    "contabilidad": {"panel", "facturas", "clientes", "reenviar", "cotizaciones", "mapa", "monitoreo"},
    "presupuesto": {"panel", "solicitudes", "cotizaciones", "clientes", "mapa", "monitoreo"},
    "recepcion": {"panel", "clientes", "nuevo_cliente", "cotizaciones", "mapa", "monitoreo"},
}


@dataclass
class Usuario:
    id: int
    usuario: str
    nombre: str
    rol: str
    activo: int
    modulos: str = ""
    modulos_editar: str = ""

    @property
    def modulos_lista(self) -> list[str]:
        """Modulos habilitados: los propios o los del rol si no se eligio ninguno."""
        elegidos = [m.strip() for m in str(self.modulos or "").split(",") if m.strip()]
        if not elegidos:
            elegidos = MODULOS_POR_ROL.get(self.rol, set())
        orden = {clave: i for i, (clave, _) in enumerate(MODULOS)}
        return sorted((m for m in elegidos if m in orden), key=lambda m: orden[m])

    @property
    def modulos_editar_lista(self) -> list[str]:
        """Modulos donde el usuario puede crear/modificar/eliminar."""
        return [m.strip() for m in str(self.modulos_editar or "").split(",") if m.strip()]

    def ve(self, modulo: str) -> bool:
        """El admin ve todo; el resto solo lo que tenga habilitado."""
        if self.es_admin:
            return True
        return modulo in self.modulos_lista

    def puede_editar(self, modulo: str) -> bool:
        """Puede crear/modificar/eliminar en un módulo: admin, operador o marcado a mano."""
        if self.es_admin:
            return True
        return modulo in self.modulos_editar_lista or self.puede_operar

    @property
    def es_admin(self) -> bool:
        return self.rol == "admin"

    @property
    def es_soporte(self) -> bool:
        return self.rol == "soporte"

    @property
    def es_gerente(self) -> bool:
        return self.rol == "gerente"

    @property
    def ve_todas_las_cotizaciones(self) -> bool:
        """admin y gerente ven todas las cotizaciones; el resto solo las suyas."""
        return self.es_admin or self.es_gerente

    @property
    def puede_operar(self) -> bool:
        """admin, gerente y soporte pueden lanzar corridas y exportar."""
        return self.rol in ROLES_OPERADOR


def crear_usuario(conn: sqlite3.Connection, usuario: str, password: str,
                  nombre: str = "", rol: str = "asesor", modulos: str = "",
                  modulos_editar: str = "") -> int:
    cursor = conn.execute(
        """INSERT INTO usuarios (usuario, password_hash, nombre, rol, modulos, modulos_editar)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(usuario) DO UPDATE SET password_hash = excluded.password_hash,
                                              nombre = excluded.nombre,
                                              rol = excluded.rol,
                                              modulos = excluded.modulos,
                                              modulos_editar = excluded.modulos_editar,
                                              activo = 1""",
        (usuario.strip().lower(), hash_password(password), nombre.strip(), rol,
         ",".join(sorted({m.strip() for m in str(modulos or "").split(",") if m.strip()})),
         ",".join(sorted({m.strip() for m in str(modulos_editar or "").split(",") if m.strip()}))),
    )
    conn.commit()
    return int(cursor.lastrowid or 0)


def existe_usuario(conn: sqlite3.Connection, nombre: str) -> bool:
    fila = conn.execute("SELECT 1 FROM usuarios WHERE usuario = ?",
                        (nombre.strip().lower(),)).fetchone()
    return fila is not None


def obtener_usuario(conn: sqlite3.Connection, usuario_id: int) -> Usuario | None:
    fila = conn.execute(
        "SELECT id, usuario, nombre, rol, activo, COALESCE(modulos, '') AS modulos, "
        "COALESCE(modulos_editar, '') AS modulos_editar FROM usuarios WHERE id = ?",
        (usuario_id,),
    ).fetchone()
    return Usuario(**dict(fila)) if fila else None


# hash de relleno: si el usuario no existe se verifica igual (mismo tiempo de
# respuesta) para que no se puedan enumerar usuarios midiendo el reloj
_HASH_FICTICIO = hash_password("relleno-para-tiempo-constante")


def autenticar(conn: sqlite3.Connection, usuario: str, password: str) -> Usuario | None:
    fila = conn.execute(
        "SELECT id, usuario, password_hash, nombre, rol, activo, COALESCE(modulos, '') AS modulos, "
        "COALESCE(modulos_editar, '') AS modulos_editar FROM usuarios WHERE usuario = ?",
        (usuario.strip().lower(),),
    ).fetchone()
    if not fila:
        verificar_password(password, _HASH_FICTICIO)
        return None
    if not fila["activo"]:
        return None
    if not verificar_password(password, fila["password_hash"]):
        return None
    return Usuario(id=fila["id"], usuario=fila["usuario"], nombre=fila["nombre"],
                   rol=fila["rol"], activo=fila["activo"],
                   modulos=fila["modulos"] or "",
                   modulos_editar=fila["modulos_editar"] or "")


def listar_usuarios(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT id, usuario, nombre, rol, activo, creado_en, ultimo_acceso,
                  COALESCE(modulos, '') AS modulos,
                  COALESCE(modulos_editar, '') AS modulos_editar
           FROM usuarios ORDER BY rol, usuario"""
    ).fetchall()


def cambiar_password(conn: sqlite3.Connection, usuario_id: int, password: str) -> None:
    conn.execute("UPDATE usuarios SET password_hash = ? WHERE id = ?",
                 (hash_password(password), usuario_id))
    conn.commit()


def marcar_acceso(conn: sqlite3.Connection, usuario_id: int) -> None:
    from datetime import datetime as _dt

    conn.execute("UPDATE usuarios SET ultimo_acceso = ? WHERE id = ?",
                 (_dt.now().strftime("%Y-%m-%d %H:%M:%S"), usuario_id))
    conn.commit()


def asegurar_admin_inicial(conn: sqlite3.Connection) -> tuple[str, str] | None:
    """Crea el primer administrador si no existe ningun usuario.

    Devuelve (usuario, password) cuando lo crea, para poder informarlo una vez.
    """
    total = conn.execute("SELECT COUNT(*) AS n FROM usuarios").fetchone()["n"]
    if total:
        return None
    usuario = config.ADMIN_USER or "admin"
    password = config.ADMIN_PASSWORD or secrets.token_urlsafe(9)
    crear_usuario(conn, usuario, password, nombre="Administrador", rol="admin")
    return usuario, password
