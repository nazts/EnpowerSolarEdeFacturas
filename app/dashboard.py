"""Dashboard web: alta de NIC, autocompletado de razón social, alias/asesor y Excel."""
from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from contextlib import asynccontextmanager
from pathlib import Path

from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, config, db, excel, naming, telegram
from .edenorte import EdenorteClient, PdfNoDisponible, PortalError

BASE = Path(__file__).resolve().parent


def _num(valor: str | None) -> float | None:
    """'3,5', '3.5' o '1,500.50' -> float; vacio -> None; invalido -> None."""
    if valor is None:
        return None
    texto = str(valor).strip().replace("$", "").replace(" ", "").replace("\u00a0", "")
    if not texto:
        return None
    # separadores de miles: "1,500.50" (anglo) y "1.500,50" (europeo)
    if "," in texto and "." in texto:
        if texto.rfind(",") > texto.rfind("."):
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", "")
    else:
        texto = texto.replace(",", ".")
    try:
        v = float(texto)
    except ValueError:
        return None
    # float() acepta 'nan' e 'inf', que rompen el INSERT y ensucian los calculos
    return v if math.isfinite(v) else None


def _coordenadas(texto: str | None) -> tuple[float | None, float | None]:
    """'19.402583, -70.727444' -> (lat, lon). Acepta coma, punto y coma o espacio."""
    if not texto:
        return None, None
    limpio = str(texto).replace("(", " ").replace(")", " ").strip()
    m = (re.search(r"(-?\d{1,3}(?:[.,]\d+)?)\s*[,;]\s*(-?\d{1,3}(?:[.,]\d+)?)", limpio)
         or re.search(r"(-?\d{1,3}(?:[.,]\d+)?)\s+(-?\d{1,3}(?:[.,]\d+)?)", limpio))
    if not m:
        return None, None
    lat = _num(m.group(1))
    lon = _num(m.group(2))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None, None
    return lat, lon


def _fmt_dinero(valor, moneda="DOP") -> str:
    """Formatea un monto con el símbolo de su moneda (RD$ o US$)."""
    from .cotizacion_pdf import _dinero

    return _dinero(valor, moneda)


templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.auto_reload = True  # recarga plantillas sin reiniciar el servidor

@asynccontextmanager
async def _ciclo(_app):
    """Al arrancar el panel enciende el reloj interno de la corrida diaria."""
    from . import agenda
    agenda.arrancar()
    _arrancar_precarga_inicial()
    yield


app = FastAPI(title="Enpower Solar — Facturas Edenorte", lifespan=_ciclo,
              docs_url=None, redoc_url=None, openapi_url=None)


PUBLICAS = ("/login", "/static", "/favicon.ico")
COOKIE = "sesion"
METODOS_SEGUROS = ("GET", "HEAD", "OPTIONS")

# limite de intentos de login (por IP y por usuario)
_INTENTOS: dict[str, list[float]] = {}
MAX_INTENTOS, VENTANA = 5, 15 * 60


def _destino_seguro(next_url: str | None) -> str:
    """Solo rutas internas: evita open redirect con '//evil.com' o '/\\evil.com'."""
    destino = (next_url or "/").strip()
    if not destino.startswith("/") or destino.startswith("//") or destino.startswith("/\\"):
        return "/"
    return destino


def _demasiados_intentos(clave: str) -> bool:
    ahora = time.time()
    marcas = [t for t in _INTENTOS.get(clave, []) if ahora - t < VENTANA]
    _INTENTOS[clave] = marcas
    return len(marcas) >= MAX_INTENTOS


def _anotar_fallo(clave: str) -> None:
    _INTENTOS.setdefault(clave, []).append(time.time())


def requiere_admin(request: Request) -> None:
    """Para acciones destructivas o de configuracion: solo administradores."""
    usuario = usuario_actual(request)
    if not usuario:
        raise HTTPException(401, "Sesión no iniciada")
    if not usuario.es_admin:
        raise HTTPException(403, "Solo un administrador puede hacer esta acción")


def _txt(valor) -> str:
    """Texto seguro: si llega un Form (llamada directa) o None, devuelve ''."""
    return valor.strip() if isinstance(valor, str) else ""


def _normalizar_busqueda(texto: str | None) -> str:
    """minusculas y sin tildes, para que 'jose' encuentre 'JOSÉ'."""
    import unicodedata

    plano = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in plano if not unicodedata.combining(c))


def _coincide(fila, terminos: list[str]) -> bool:
    """Todas las palabras tienen que aparecer en algun campo del cliente."""
    campos = ("nic", "razon_social", "nombre_normalizado", "alias", "asesor",
              "direccion", "telefono", "proveedor")
    pajar = " ".join(_normalizar_busqueda(fila.get(c)) for c in campos) \
        if hasattr(fila, "get") else " ".join(_normalizar_busqueda(fila[c]) for c in campos)
    return all(t in pajar for t in terminos)


def conviene_buscar(conn, nic: str, minutos: int = 1) -> bool:
    """True si hay que consultar el portal al abrir la ficha.

    Solo se salta si se consulto hace menos de `minutos`: eso evita que un
    par de recargas disparen dos veces la misma busqueda. La corrida diaria de
    las 07:00 ya no bloquea la busqueda de la ficha (antes esperaba 2 horas).
    """
    filas = conn.execute(
        "SELECT MAX(CAST(fecha AS TEXT)) AS u FROM eventos"
        " WHERE mensaje IN (?, ?) AND mensaje LIKE ?",
        ("Historico revisado NIC " + nic, "Revisado NIC " + nic, "%NIC " + nic)).fetchone()
    ultimo = (filas["u"] if filas else None) if hasattr(filas, "__getitem__") else None
    historico = conn.execute(
        "SELECT COUNT(*) AS n FROM facturas WHERE nic = ?", (nic,)).fetchone()
    hay = int((historico["n"] if historico else 0) or 0)
    if not hay:
        return True
    if not ultimo:
        return True
    from datetime import datetime as _dt, timedelta as _td
    try:
        cuando = _dt.fromisoformat(str(ultimo)[:19])
    except ValueError:
        return True
    pasado = (_dt.now() - cuando).total_seconds()
    if pasado < 0:
        # la corrida la escribe el servidor con su reloj (UTC): la fecha queda
        # "en el futuro" para RD y bloqueaba la busqueda para siempre
        return True
    return pasado >= max(minutos, 0) * 60


def _pdf_disponible(fila) -> bool:
    """True si el PDF se puede abrir: esta en disco o ya vive en Telegram."""
    if str(fila.get("tg_file_id") or "").strip():
        return True
    guardada = str(fila.get("pdf_path") or "").strip()
    if not guardada:
        return False
    ruta = Path(guardada)
    if ruta.exists():
        return True
    # la base es compartida: la ruta puede ser de la otra maquina
    return (Path(config.FACTURAS_DIR) / ruta.name).exists()


def _dia_corte_valido(valor: str | None) -> int | None:
    """Dia de corte 1-31; 0 o basura se guardan como NULL (sin definir)."""
    texto = (valor or "").strip()
    if not texto.isdigit():
        return None
    dia = int(texto)
    return dia if 1 <= dia <= 31 else None


def es_admin_principal(nombre_usuario: str) -> bool:
    """El admin del .env (ADMIN_USER) manda: nadie mas lo puede tocar."""
    principal = (config.ADMIN_USER or "").strip().lower()
    return bool(principal) and nombre_usuario.strip().lower() == principal


RUTA_MODULO = {
    "panel": "/", "cotizaciones": "/cotizaciones", "clientes": "/clientes",
    "nuevo_cliente": "/clientes/nuevo", "mapa": "/mapa", "reenviar": "/reenviar",
    "facturas": "/", "telegram": "/telegram",
}


def inicio_para(usuario) -> str:
    """Primera pantalla que le corresponde a ese usuario."""
    if usuario is None or usuario.es_admin:
        return "/"
    for modulo in usuario.modulos_lista:
        if modulo in RUTA_MODULO:
            return RUTA_MODULO[modulo]
    return "/clientes"


def requiere_modulo(request: Request, modulo: str) -> None:
    """Deja pasar solo si el usuario tiene ese modulo habilitado."""
    usuario = usuario_actual(request)
    if not usuario:
        raise HTTPException(401, "Sesión no iniciada")
    if not usuario.ve(modulo):
        raise HTTPException(403, f"Tu usuario no tiene acceso al módulo «{modulo}»")


def requiere_operador(request: Request) -> None:
    """Para lanzar corridas, sincronizar historico y exportar: admin o soporte."""
    usuario = usuario_actual(request)
    if not usuario:
        raise HTTPException(401, "Sesión no iniciada")
    if not usuario.puede_operar:
        raise HTTPException(403, "Hace falta rol soporte o administrador")


def requiere_editar(request: Request, modulo: str) -> None:
    """Para crear/modificar/eliminar en un módulo: admin, operador o marcado a mano."""
    usuario = usuario_actual(request)
    if not usuario:
        raise HTTPException(401, "Sesión no iniciada")
    if not usuario.puede_editar(modulo):
        raise HTTPException(403, f"Tu usuario no puede modificar el módulo «{modulo}»")


def usuario_actual(request: Request) -> auth.Usuario | None:
    if getattr(request.state, "usuario", None):
        return request.state.usuario
    uid = auth.leer_token(request.cookies.get(COOKIE))
    if uid is None:
        return None
    with db.sesion() as conn:
        usuario = auth.obtener_usuario(conn, uid)
    if usuario and usuario.activo:
        request.state.usuario = usuario
        return usuario
    return None


@app.middleware("http")
async def exigir_sesion(request: Request, call_next):
    ruta = request.url.path

    # CSRF: en peticiones que cambian datos, el Origin/Referer debe ser el propio
    if request.method not in METODOS_SEGUROS:
        origen = request.headers.get("origin") or request.headers.get("referer") or ""
        if origen:
            host = request.headers.get("host", "")
            permitidos = {f"http://{host}", f"https://{host}"}
            if not any(origen.startswith(p) for p in permitidos):
                return JSONResponse({"ok": False, "error": "Origen no permitido"},
                                    status_code=403)

    if ruta.startswith(PUBLICAS):
        respuesta = await call_next(request)
        return _con_cabeceras(respuesta)
    usuario = usuario_actual(request)
    if usuario is None:
        if ruta.startswith("/api/"):
            return JSONResponse({"ok": False, "error": "Sesión no iniciada"}, status_code=401)
        destino = quote(ruta + (("?" + request.url.query) if request.url.query else ""))
        return RedirectResponse(f"/login?next={destino}", status_code=303)

    # para que log_evento sepa quien hizo cada movimiento
    marca = db.usuario_en_curso.set(usuario.usuario)
    try:
        respuesta = await call_next(request)
    finally:
        db.usuario_en_curso.reset(marca)
    return _con_cabeceras(respuesta)


def _con_cabeceras(respuesta):
    """Cabeceras basicas de seguridad (clickjacking, sniffing, referer)."""
    respuesta.headers.setdefault("X-Frame-Options", "DENY")
    respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
    respuesta.headers.setdefault("Referrer-Policy", "same-origin")
    return respuesta


def _descarga(nombre: str, inline: bool = False) -> str:
    """Content-Disposition limpio para PDFs: nombre ASCII de respaldo + variante
    UTF-8 (RFC 5987). Sin esto, un nombre como 'MARÍA PÉREZ 123.pdf' llega al
    navegador como 'MAR%C3%8DA...' y parece un archivo basura."""
    import unicodedata
    from urllib.parse import quote

    nombre = (nombre or "documento").strip()
    ascii_n = unicodedata.normalize("NFKD", nombre)
    ascii_n = "".join(c for c in ascii_n if not unicodedata.combining(c))
    ascii_n = ascii_n.replace("Ñ", "N").replace("ñ", "n")
    ascii_n = "".join(c if (c.isascii() and c not in '"\\') else "_" for c in ascii_n)
    ascii_n = re.sub(r"\s+", " ", ascii_n).strip(" _") or "documento"
    tipo = "inline" if inline else "attachment"
    return f"{tipo}; filename=\"{ascii_n}\"; filename*=UTF-8''{quote(nombre)}"


@app.on_event("startup")
def _preparar() -> None:
    db.init_db()
    with db.sesion() as conn:
        creado = auth.asegurar_admin_inicial(conn)
        if creado:
            usuario, password = creado
            db.log_evento(conn, "info", "Usuario administrador creado", usuario)
            print(f"[usuarios] admin inicial -> usuario: {usuario} / contraseña: {password}")
        purgados = db.purgar_papelera(conn)
        if purgados:
            print(f"[papelera] eliminados definitivamente: {', '.join(purgados)}")

    # la precarga global se lanza desde el lifespan (_arrancar_precarga_inicial)


def _arrancar_precarga_inicial() -> None:
    """Lanza la precarga de todas las plantas 20 s después de arrancar.

    Se llama desde el lifespan. Se espera un poco para no competir con el
    arranque del servidor ni con las primeras peticiones del usuario.
    """
    def _run():
        # 120 s: la precarga de Noor consume el pool y competía con la primera
        # carga del mapa. Con la base dormida, el primer usuario pagaba 30-40 s
        # solo por esa competencia. Se deja pasar el primer tráfico.
        time.sleep(120)
        try:
            if _GLOBAL.get("estado") != "corriendo":
                _GLOBAL.update({"estado": "corriendo", "hechas": 0, "dias": 0,
                                "dias_hechos": 0})
                _precargar_todas()
        except Exception:  # noqa: BLE001 - nunca debe impedir que la app arranque
            pass

    try:
        from threading import Thread
        Thread(target=_run, daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


@app.get("/login")
def login_form(request: Request, next: str = "/"):
    if usuario_actual(request):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"next": next,
                                                              "sin_usuarios": False})


@app.post("/login")
def login(request: Request, usuario: str = Form(...), password: str = Form(...),
          next: str = Form(default="/")):
    clave = request.client.host if request.client else "?"
    if _demasiados_intentos(clave) or _demasiados_intentos("u:" + usuario.strip().lower()):
        with db.sesion() as conn:
            db.log_evento(conn, "aviso", "Demasiados intentos de acceso", clave,
                          usuario="(bloqueado)")
        raise HTTPException(429, "Demasiados intentos. Espera unos minutos.")
    with db.sesion() as conn:
        encontrado = auth.autenticar(conn, usuario, password)
        if encontrado:
            auth.marcar_acceso(conn, encontrado.id)
            db.log_evento(conn, "info", f"Acceso de {encontrado.usuario}",
                          usuario=encontrado.usuario)
        else:
            db.log_evento(conn, "aviso", f"Intento de acceso fallido: {usuario[:40]}",
                          usuario=usuario[:40])
            _anotar_fallo(clave)
            _anotar_fallo("u:" + usuario.strip().lower())
    if not encontrado:
        return templates.TemplateResponse(request, "login.html",
                                          {"next": next, "error": "Usuario o contraseña incorrectos",
                                           "usuario_previo": usuario}, status_code=401)
    destino = _destino_seguro(next)
    if destino == "/" and encontrado is not None and not encontrado.ve("panel"):
        destino = inicio_para(encontrado)
    respuesta = RedirectResponse(destino, status_code=303)
    # secure=True cuando el panel va por HTTPS (tunel/VPN): la cookie no viaja
    # nunca por http. En red local sin HTTPS se deja en False o no se podria entrar.
    _INTENTOS.pop(clave, None)
    _INTENTOS.pop("u:" + usuario.strip().lower(), None)
    https = config.COOKIE_SECURE or request.url.scheme == "https"
    respuesta.set_cookie(COOKIE, auth.crear_token(encontrado.id), httponly=True,
                         samesite="lax", secure=https, max_age=auth.DURACION_SESION)
    return respuesta


@app.get("/logout")
def logout(request: Request):
    usuario = usuario_actual(request)
    if usuario:
        with db.sesion() as conn:
            db.log_evento(conn, "info", f"{usuario.usuario} cerró sesión",
                          usuario=usuario.usuario)
    respuesta = RedirectResponse("/login", status_code=303)
    respuesta.delete_cookie(COOKIE)
    return respuesta


@app.get("/usuarios")
def usuarios_page(request: Request):
    usuario = usuario_actual(request)
    if not usuario:
        return RedirectResponse("/login", status_code=303)
    if not usuario.es_admin:
        return RedirectResponse("/?sinpermiso=1", status_code=303)
    with db.sesion() as conn:
        lista = [dict(u) for u in auth.listar_usuarios(conn)]
    return templates.TemplateResponse(request, "usuarios.html",
                                      {"activo": "usuarios", "usuarios": lista,
                                       "admin_principal": (config.ADMIN_USER or "").strip().lower(),
                                       "usuario": usuario,
                                       "catalogo": auth.MODULOS})


@app.get("/eventos")
def eventos_page(request: Request, usuario: str = "", texto: str = "", nivel: str = "",
                 pagina: int = 1):
    """Registro de movimientos de todos los usuarios (solo administradores)."""
    requiere_admin(request)
    por_pagina = 100
    pagina = max(1, pagina)
    with db.sesion() as conn:
        total = db.contar_eventos(conn, usuario=usuario, texto=texto, nivel=nivel)
        filas = db.eventos_pagina(conn, usuario=usuario, texto=texto, nivel=nivel,
                                  limite=por_pagina, offset=(pagina - 1) * por_pagina)
        usuarios = db.usuarios_de_eventos(conn)
    paginas = max(1, (total + por_pagina - 1) // por_pagina)
    return templates.TemplateResponse(request, "eventos.html",
                                      {"activo": "eventos", "eventos": filas,
                                       "usuarios": usuarios, "total": total,
                                       "pagina": pagina, "paginas": paginas,
                                       "f_usuario": usuario, "f_texto": texto,
                                       "f_nivel": nivel})


@app.post("/mi-clave")
def mi_clave(request: Request, actual: str = Form(...), nueva: str = Form(...),
             repetir: str = Form(...)):
    """Cada usuario cambia su propia contraseña."""
    usuario = usuario_actual(request)
    if not usuario:
        return RedirectResponse("/login", status_code=303)
    if nueva != repetir or len(nueva) < 8:
        return RedirectResponse("/usuarios?error=clave", status_code=303)
    with db.sesion() as conn:
        if not auth.autenticar(conn, usuario.usuario, actual):
            return RedirectResponse("/usuarios?error=actual", status_code=303)
        auth.cambiar_password(conn, usuario.id, nueva)
        db.log_evento(conn, "info", f"{usuario.usuario} cambió su contraseña")
    return RedirectResponse("/usuarios?clave=1", status_code=303)


@app.post("/usuarios")
def usuarios_crear(request: Request, usuario_nuevo: str = Form(...),
                   password: str = Form(...), nombre: str = Form(default=""),
                   rol: str = Form(default="asesor"),
                   modulos: list[str] = Form(default=[]),
                   modulos_editar: list[str] = Form(default=[])):
    actual = usuario_actual(request)
    if not actual or not actual.es_admin:
        raise HTTPException(403, "Solo un administrador puede crear usuarios")
    if len(password) < 8:
        raise HTTPException(400, "La contraseña debe tener al menos 8 caracteres")
    if rol not in auth.ROLES:
        raise HTTPException(400, f"Rol no válido ({', '.join(auth.ROLES)})")
    nombre_usuario = usuario_nuevo.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,32}", nombre_usuario):
        raise HTTPException(400, "El usuario debe tener 3-32 caracteres: letras, números, . _ -")
    if es_admin_principal(nombre_usuario):
        raise HTTPException(400, "Ese nombre está reservado para el administrador principal")
    with db.sesion() as conn:
        if auth.existe_usuario(conn, nombre_usuario):
            raise HTTPException(409, "Ese usuario ya existe")
        elegidos = [m for m in (modulos if isinstance(modulos, list) else []) if m]
        editables = [m for m in (modulos_editar if isinstance(modulos_editar, list) else []) if m]
        auth.crear_usuario(conn, nombre_usuario, password, nombre, rol,
                           modulos=",".join(elegidos),
                           modulos_editar=",".join(editables))
        db.log_evento(conn, "info", f"Usuario {usuario_nuevo} creado por {actual.usuario}")
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/usuarios/{usuario_id}/modulos")
def usuarios_modulos(usuario_id: int, request: Request,
                     modulos: list[str] = Form(default=[]),
                     modulos_editar: list[str] = Form(default=[])):
    """El admin elige que modulos ve cada usuario y en cuáles puede editar."""
    actual = usuario_actual(request)
    if not actual or not actual.es_admin:
        raise HTTPException(403, "Solo un administrador puede cambiar los módulos")
    with db.sesion() as conn:
        fila = auth.obtener_usuario(conn, usuario_id)
        if fila is None:
            raise HTTPException(404, "Usuario no encontrado")
        if es_admin_principal(fila.usuario) and fila.rol != "admin":
            raise HTTPException(400, "El administrador principal no se puede limitar")
        elegidos = sorted({m for m in (modulos if isinstance(modulos, list) else []) if m})
        editables = sorted({m for m in (modulos_editar if isinstance(modulos_editar, list) else []) if m})
        conn.execute("UPDATE usuarios SET modulos = ?, modulos_editar = ? WHERE id = ?",
                     (",".join(elegidos), ",".join(editables), usuario_id))
        conn.commit()
        db.log_evento(conn, "info", f"Módulos de {fila.usuario} actualizados",
                      ", ".join(elegidos) or "(por rol)")
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/usuarios/{usuario_id}/password")
def usuarios_password(request: Request, usuario_id: int, password: str = Form(...)):
    actual = usuario_actual(request)
    if not actual or not actual.es_admin:
        raise HTTPException(403, "Solo un administrador puede cambiar contraseñas")
    if len(password) < 8:
        raise HTTPException(400, "La contraseña debe tener al menos 8 caracteres")
    with db.sesion() as conn:
        objetivo = conn.execute("SELECT usuario FROM usuarios WHERE id = ?",
                                (usuario_id,)).fetchone()
        if not objetivo:
            raise HTTPException(404, "Usuario no encontrado")
        if es_admin_principal(objetivo["usuario"]):
            raise HTTPException(400, "La clave del administrador principal solo la cambia él mismo")
        auth.cambiar_password(conn, usuario_id, password)
        db.log_evento(conn, "aviso", f"Contraseña cambiada por {actual.usuario}",
                      f"usuario_id={usuario_id}")
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/usuarios/{usuario_id}/estado")
def usuarios_estado(request: Request, usuario_id: int, activo: str = Form(...)):
    actual = usuario_actual(request)
    if not actual or not actual.es_admin:
        raise HTTPException(403, "Solo un administrador puede cambiar el estado")
    if usuario_id == actual.id:
        raise HTTPException(400, "No puedes desactivar tu propio usuario")
    with db.sesion() as conn:
        objetivo = conn.execute("SELECT usuario FROM usuarios WHERE id = ?",
                                (usuario_id,)).fetchone()
        if not objetivo:
            raise HTTPException(404, "Usuario no encontrado")
        if es_admin_principal(objetivo["usuario"]):
            raise HTTPException(400, "El administrador principal no se puede desactivar")
        conn.execute("UPDATE usuarios SET activo = ? WHERE id = ?",
                     (1 if activo == "1" else 0, usuario_id))
        conn.commit()
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/clientes/{nic}/proyectos")
def proyectos_crear(request: Request, nic: str, nombre: str = Form(default=""),
                    tipo: str = Form(default=""),
                    paneles: str = Form(default=""), capacidad_instalada: str = Form(default=""),
                    inversores: str = Form(default=""), bateria: str = Form(default=""),
                    capacidad_bateria: str = Form(default=""),
                    fecha_instalacion: str = Form(default=""), asesor: str = Form(default=""),
                    notas: str = Form(default=""), latitud: str = Form(default=""),
                    longitud: str = Form(default="")):
    requiere_editar(request, "clientes")
    with db.sesion() as conn:
        if db.obtener_contrato(conn, nic) is None:
            raise HTTPException(404, "Ese NIC no está registrado")
        db.crear_proyecto(conn, {
            "nic": nic, "nombre": nombre.strip(), "tipo": tipo.strip()[:60],
            "paneles": paneles.strip(),
            "capacidad_instalada": _num(capacidad_instalada),
            "inversores": inversores.strip(), "bateria": bateria.strip(),
            "capacidad_bateria": _num(capacidad_bateria),
            "fecha_instalacion": fecha_instalacion.strip(),
            "asesor": asesor.strip(), "notas": notas.strip(),
            "latitud": _num(latitud), "longitud": _num(longitud),
        })
        db.log_evento(conn, "info", f"Proyecto instalado agregado a {nic}", nombre[:60])
    return RedirectResponse(f"/clientes/{nic}#proyectos", status_code=303)


@app.post("/proyectos/{proyecto_id}/tipo")
def proyectos_cambiar_tipo(proyecto_id: int, request: Request, tipo: str = Form(default="")):
    """Cambia el tipo de proyecto (residencial, comercial, …). Es libre, se edita acá."""
    requiere_editar(request, "clientes")
    with db.sesion() as conn:
        nic = db.cambiar_tipo_proyecto(conn, proyecto_id, tipo)
        if not nic:
            raise HTTPException(404, "Ese proyecto no existe")
        db.log_evento(conn, "info", f"Tipo de proyecto actualizado en {nic}", tipo.strip()[:60])
    return RedirectResponse(f"/clientes/{nic}#proyectos", status_code=303)


@app.post("/proyectos/{proyecto_id}/eliminar")
def proyectos_eliminar(proyecto_id: int, request: Request):
    requiere_admin(request)
    with db.sesion() as conn:
        fila = conn.execute("SELECT nic FROM proyectos WHERE id = ?",
                            (proyecto_id,)).fetchone()
        db.eliminar_proyecto(conn, proyecto_id)
        destino = f"/clientes/{fila['nic']}#proyectos" if fila else "/clientes"
    return RedirectResponse(destino, status_code=303)
@app.exception_handler(StarletteHTTPException)
async def _error_http(request: Request, exc: StarletteHTTPException):
    """Un error visto en el navegador sale como pagina, no como JSON crudo.

    Las rutas /api y las llamadas que piden JSON siguen recibiendo JSON.
    """
    acepta = (request.headers.get("accept") or "").lower()
    quiere_html = "text/html" in acepta and not request.url.path.startswith("/api/")
    if not quiere_html:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    # a donde volver: la ficha del cliente si la URL la menciona
    volver, texto = "/clientes", "Volver a clientes"
    partes = [t for t in request.url.path.split("/") if t]
    if len(partes) >= 2 and partes[0] == "clientes":
        volver, texto = f"/clientes/{partes[1]}", "Volver a la ficha"

    return templates.TemplateResponse(
        request, "error.html",
        {"codigo": exc.status_code, "mensaje": exc.detail, "activo": "",
         "volver": volver, "texto_volver": texto,
         "titulo": "Ese dato no está disponible" if exc.status_code == 404 else "No se pudo completar la acción",
         "pista": ("La página o el archivo que buscás no existe o ya no está en el servidor."
                   if exc.status_code == 404 else "Intentá de nuevo en unos segundos.")},
        status_code=exc.status_code)


def _js_version() -> str:
    """Versión del editor de firmas para que el navegador no use uno viejo."""
    try:
        ruta = Path(__file__).resolve().parent / "static" / "js" / "editor_firma.js"
        return str(int(ruta.stat().st_mtime))
    except OSError:
        return "1"


templates.env.globals["js_version"] = _js_version
templates.env.globals["dinero"] = _fmt_dinero
templates.env.globals["moneda_nombre"] = db.nombre_moneda
templates.env.globals["etiqueta_rol"] = auth.etiqueta_rol
templates.env.globals["roles"] = auth.ROLES

app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


# ------------------------------------------------------------------ API datos
# NICs que se asociaron en el portal mientras se buscaba el contrato en el alta.
# Si el usuario cancela, se desasocian (el portal no deberia quedarse con ellos).
_ASOCIADOS_POR_BUSQUEDA: dict[str, float] = {}
_MINUTOS_BUSQUEDA = 30


def _asociado_por_busqueda(nic: str) -> bool:
    cuando = _ASOCIADOS_POR_BUSQUEDA.get(str(nic))
    if cuando is None:
        return False
    if time.time() - cuando > _MINUTOS_BUSQUEDA * 60:
        _ASOCIADOS_POR_BUSQUEDA.pop(str(nic), None)
        return False
    return True


@app.get("/api/contrato/{nic}")
def api_contrato(nic: str, proveedor: str = "edenorte",
                 referencia: str | None = None) -> JSONResponse:
    """Busca el NIC en la cuenta; si no esta, lo asocia y espera la confirmacion.

    `?proveedor=edesur&referencia=2115589310` valida contra Edesur. La asociacion
    en el portal de Edenorte tarda unos segundos, asi que puede tardar ~1 minuto.
    """
    nic = str(nic).strip()
    proveedor = (proveedor or "edenorte").strip().lower()
    try:
        from .proveedores import portal_de
        cliente = portal_de(proveedor)
        cliente.login()
        contrato = next((c for c in cliente.contratos() if c.nic == nic), None)
        asociado = False
        if contrato is None:
            if proveedor == "edesur":
                contrato = cliente.asociar_contrato(nic, referencia=referencia)
            else:
                contrato = cliente.asociar_contrato(nic)
            asociado = True
        # OJO: aca NO se guarda el cliente. Asociar en el portal es necesario para
        # leer los datos, pero el alta en el panel se hace recien cuando el usuario
        # confirma el formulario (POST /clientes). Si cancela, se deshace.
        if asociado:
            _ASOCIADOS_POR_BUSQUEDA[contrato.nic] = time.time()
            with db.sesion() as conn:
                db.log_evento(conn, "info", f"Contrato {nic} asociado a la cuenta (sin guardar)",
                              "a la espera de confirmacion en el alta")
        return JSONResponse({
            "ok": True, "nic": contrato.nic, "razon_social": contrato.titular,
            "nombre_normalizado": naming.normalizar_razon_social(contrato.titular),
            "direccion": contrato.direccion, "telefono": contrato.telefono,
            "asociado": asociado, "proveedor": proveedor,
        })
    except PortalError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)
    except Exception as exc:  # noqa: BLE001 - red, timeouts, lo que sea
        return JSONResponse({"ok": False, "error": f"Fallo la consulta: {exc}"[:300]},
                            status_code=502)


@app.post("/api/contrato/{nic}/cancelar")
def api_contrato_cancelar(nic: str, request: Request) -> JSONResponse:
    """El usuario cancelo el alta: si lo asociamos nosotros, se quita del portal."""
    nic = str(nic).strip()
    if not _asociado_por_busqueda(nic):
        return JSONResponse({"ok": True, "quitado": False,
                             "detalle": "ese NIC no lo asocio esta busqueda"})
    try:
        from .proveedores import portal_de

        portal = portal_de("edenorte")
        portal.login()
        try:
            portal.quitar_contrato(nic)
        finally:
            try:
                portal.cerrar()
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "quitado": False, "error": str(exc)[:200]},
                            status_code=502)
    _ASOCIADOS_POR_BUSQUEDA.pop(nic, None)
    with db.sesion() as conn:
        # por si alguna version anterior lo dejo guardado
        db.eliminar_contrato(conn, nic, motivo="se cancelo el alta")
        db.log_evento(conn, "aviso", f"Alta cancelada: contrato {nic} quitado de Edenorte")
    return JSONResponse({"ok": True, "quitado": True})


@app.get("/api/resumen")
def api_resumen() -> JSONResponse:
    """Agregados para la vista grafica del panel (tarjetas + graficos)."""
    from .fechas import dias_para_corte, proximo_corte

    with db.sesion() as conn:
        datos = db.resumen_dashboard(conn)
        clientes = db.resumen_clientes(conn)

    proximos = []
    for c in clientes:
        prox = proximo_corte(c.get("dia_corte"))
        if not prox:
            continue
        proximos.append({
            "nic": c["nic"],
            "nombre": c.get("nombre_normalizado") or c.get("razon_social") or c["nic"],
            "alias": c.get("alias") or "",
            "asesor": c.get("asesor") or "",
            "fecha": prox.isoformat(),
            "dias": dias_para_corte(c.get("dia_corte")),
            "ultimo_monto": c.get("ultimo_monto"),
        })
    proximos.sort(key=lambda x: x["fecha"])
    datos["proximos_cortes"] = proximos[:12]
    return JSONResponse(datos)


@app.get("/mapa")
def mapa_page(request: Request):
    with db.sesion() as conn:
        clientes = db.clientes_mapa(conn)
    return templates.TemplateResponse(request, "mapa.html", {
        "activo": "mapa", "clientes": clientes,
        "con_ubicacion": [c for c in clientes if c.get("latitud") and c.get("longitud")],
    })


_LIBRES_FIRMA = None


_MAPA_EN_CURSO = 0          # peticiones de mapa activas
_MAPA_LOCK = threading.Lock()
_PRECARGA_PAUSA = threading.Event()   # puesto = la precarga cede el paso


def _entrar_mapa() -> None:
    global _MAPA_EN_CURSO
    with _MAPA_LOCK:
        _MAPA_EN_CURSO += 1
        _PRECARGA_PAUSA.set()


def _salir_mapa() -> None:
    global _MAPA_EN_CURSO
    with _MAPA_LOCK:
        _MAPA_EN_CURSO = max(0, _MAPA_EN_CURSO - 1)
        if _MAPA_EN_CURSO == 0:
            _PRECARGA_PAUSA.clear()     # vuelve la precarga


@app.get("/api/mapa")
def api_mapa(request: Request) -> JSONResponse:
    _entrar_mapa()
    try:
        return _mapa_cuerpo(request)
    finally:
        _salir_mapa()


def _reintentar(fn, intentos: int = 3, espera: float = 0.7):
    """Ejecuta `fn` reintentando SOLO errores de conexion.

    El pooler de Supabase entrega a veces una conexion ya cerrada o tarda mas
    de lo normal; sin reintento eso salia como 500 en la primera carga.
    """
    ultimo: Exception | None = None
    for i in range(intentos):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - se filtra abajo
            nombre = type(exc).__name__.lower()
            pasajero = any(k in nombre for k in (
                "operational", "interface", "connection", "timeout", "closed",
                "pool", "network", "reset"))
            if not pasajero:
                raise
            ultimo = exc
            if i < intentos - 1:
                time.sleep(espera * (i + 1))
    assert ultimo is not None
    raise ultimo


_MAPA_CACHE: dict = {"t": 0.0, "datos": None}
_MAPA_CACHE_SEG = 45          # los contratos cambian poco: 45 s es de sobra
# Copia en DISCO de los ultimos clientes buenos: sirve la respuesta al instante
# cuando Supabase esta dormido (30 s de despertar) y se refresca en 2do plano.
_MAPA_DISCO = BASE.parent / "data" / "mapa_clientes.json"


def _mapa_guardar(clientes: list[dict]) -> None:
    try:
        _MAPA_DISCO.parent.mkdir(parents=True, exist_ok=True)
        _MAPA_DISCO.write_text(
            json.dumps({"t": time.time(), "clientes": clientes},
                       ensure_ascii=False, default=str), encoding="utf-8")
    except Exception:  # noqa: BLE001 - la cache nunca debe romper el mapa
        pass


def _mapa_leer() -> tuple[list[dict] | None, float]:
    """Devuelve (clientes, antiguedad_en_segundos) o (None, inf)."""
    try:
        if not _MAPA_DISCO.exists():
            return None, float("inf")
        edad = time.time() - _MAPA_DISCO.stat().st_mtime
        d = json.loads(_MAPA_DISCO.read_text(encoding="utf-8"))
        c = d.get("clientes")
        if isinstance(c, list) and c:
            return c, edad
    except Exception:  # noqa: BLE001
        pass
    return None, float("inf")


def _mapa_cuerpo(request: Request) -> JSONResponse:
    # Cache en memoria de los CONTRATOS: es lo que el mapa necesita al abrir y
    # consultarlo cada vez costaba 5-25 s con la precarga de Noor corriendo.
    ahora_ts = time.time()
    solo_clientes = request.query_params.get("solo") == "clientes"
    cacheado = _MAPA_CACHE["datos"]
    if (cacheado is not None
            and ahora_ts - _MAPA_CACHE["t"] < _MAPA_CACHE_SEG
            and solo_clientes):
        return JSONResponse({**cacheado, "plantas_libres": []})

    # Respuesta inmediata desde disco: si Supabase esta dormido tarda ~30 s en
    # despertar, y el usuario ve el mapa vacio mientras tanto. Con una copia de
    # menos de 6 h se responde YA y se refresca la base en segundo plano.
    if solo_clientes:
        guardados, edad = _mapa_leer()
        if guardados is not None and edad < 6 * 3600:
            _MAPA_CACHE.update({"t": ahora_ts, "datos": {"clientes": guardados}})

            def _refrescar() -> None:
                try:
                    with db.conectar() as c2:
                        frescos = db.clientes_mapa(c2)
                    _MAPA_CACHE.update({"t": time.time(),
                                        "datos": {"clientes": frescos}})
                    _mapa_guardar(frescos)
                except Exception:  # noqa: BLE001
                    pass

            threading.Thread(target=_refrescar, daemon=True).start()
            return JSONResponse({"clientes": guardados, "plantas_libres": []})

    # Via rapida: `sesion()` llama a init_db (DDL) y compite con la precarga de
    # Noor por las conexiones del pool. Para el mapa basta conectar y leer.
    with db.conectar() as conn:
        clientes = db.clientes_mapa(conn)
        # coordenadas propias del último proyecto de cada cliente, para poder
        # distinguirlas de las que reporta el equipo en Noor
        proys = {}
        try:
            for r in conn.execute(
                    "SELECT nic, latitud, longitud FROM proyectos"
                    " WHERE latitud IS NOT NULL AND longitud IS NOT NULL"
                    " ORDER BY id"):
                # en Postgres las filas llegan como dict, en SQLite como tupla
                if isinstance(r, dict):
                    proys[r["nic"]] = (r["latitud"], r["longitud"])
                else:
                    proys[r[0]] = (r[1], r[2])
        except Exception:  # noqa: BLE001
            proys = {}
    for c in clientes:
        par = proys.get(c.get("nic"))
        if par:
            c["proyecto_lat"], c["proyecto_lon"] = par
            # El proyecto MANDA sobre la coordenada del contrato, haya vínculo
            # con Noor o no: si el usuario marcó el punto en el mapa, ese es el
            # bueno. El contrato solo se rellena al vincular (ver /vincular).
            c["latitud"], c["longitud"] = par
            c["ubic_origen"] = "Proyecto"
        else:
            c["ubic_origen"] = "Noor" if (c.get("latitud") is not None) else "Sin ubicación"

    # se completa con el estado de monitoreo de la planta Noor vinculada, para
    # que el mapa muestre los datos reales del sistema solar de cada cliente
    try:
        from . import cache_noor, noor
        plantas = {p.get("id"): p for p in (cache_noor.get("plantas", 300) or [])}
        if not plantas:
            lista = noor.lista_plantas()
            plantas = {p.get("id"): p for p in lista}
            cache_noor.set("plantas", lista)
        vinculos = [c for c in clientes if c.get("noor_plant_id")]
        for c in vinculos:
            pid = c.get("noor_plant_id")
            p = plantas.get(pid) or {}
            c["noor_nombre"] = p.get("plantName")
            c["noor_instalada"] = p.get("installationData")
            if p.get("latitude") is not None and p.get("longitude") is not None:
                c["noor_lat"] = p.get("latitude")
                c["noor_lon"] = p.get("longitude")
        for c in vinculos:
            pid = c.get("noor_plant_id")
            if not pid:
                continue
            try:
                e = noor.energia_planta(int(pid)) or {}
            except Exception:  # noqa: BLE001 - una planta caída no tira el mapa
                e = {}
            if e:
                c["noor_potencia"] = e.get("pvPower")
                c["noor_hoy"] = e.get("pvDayEnergy")

            # --- datos para el globo del mapa (hover) ---
            try:
                home = _noor_home(int(pid)) or {}
                vivo = _valores_vivo(home)
                c["noor_online"] = bool(home.get("online"))
                c["noor_equipos"] = home.get("equipos") or 1
                c["noor_modo"] = home.get("workModelStr")
                c["noor_sistema"] = home.get("systemStateStr")
                c["noor_actualizado"] = home.get("lastUpdateTime")
                c["noor_soc"] = (home.get("batSoc") if home.get("batSoc") is not None
                                 else home.get("soc"))
                c["noor_pv"] = vivo.get("pvPower")
                c["noor_carga"] = vivo.get("loadPower")
                c["noor_red"] = vivo.get("gridPower")
                c["noor_bat"] = vivo.get("batPower")
            except Exception:  # noqa: BLE001
                pass

            # clima del punto (caché 10 min dentro de app.clima)
            try:
                from .clima import clima as _cl
                cl = _cl(c.get("latitud"), c.get("longitud"))
                if cl:
                    c["clima"] = cl
            except Exception:  # noqa: BLE001
                pass

            # última alerta registrada (campos reales: description/openTime/closeTime/state)
            try:
                al = _noor_alarmas(int(pid))
                if al:
                    a = al[0]
                    c["alerta"] = {
                        "texto": a.get("description") or "Alerta",
                        "fecha": a.get("openTime"),
                        "cierre": a.get("closeTime"),
                        "activa": not a.get("closeTime"),
                        "tipo": a.get("type"),
                        "total": len(al),
                        "activas": sum(1 for x in al if not x.get("closeTime")),
                    }
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 - el monitoreo nunca debe tumbar el mapa
        pass

    # El mapa SOLO muestra los clientes con contrato. Las plantas de Noor sin
    # vincular no se pintan: apareceran cuando se sincronicen y se asocien a un
    # contrato. Noor solo se usa para vincular una planta a un cliente.
    _MAPA_CACHE.update({"t": ahora_ts, "datos": {"clientes": clientes}})
    _mapa_guardar(clientes)
    return JSONResponse({"clientes": clientes, "plantas_libres": []})


# ------------------------------------------------------------- Livoltek
@app.post("/api/livoltek/sincronizar")
def api_livoltek_sincronizar(request: Request) -> JSONResponse:
    """Trae los sites del portal Livoltek y refresca la tabla local."""
    requiere_modulo(request, "monitoreo")
    from . import livoltek
    try:
        sites = livoltek.lista_sites()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"Portal Livoltek: {exc}"},
                            status_code=502)
    if not sites:
        return JSONResponse({"ok": False, "error": "El portal no devolvió plantas"},
                            status_code=502)
    with db.sesion() as conn:
        n = db.guardar_plantas_livoltek(conn, sites)
    return JSONResponse({"ok": True, "sites": n})


@app.get("/api/livoltek/plantas")
def api_livoltek_plantas(request: Request) -> JSONResponse:
    """Plantas Livoltek guardadas, con el contrato al que están vinculadas."""
    requiere_modulo(request, "monitoreo")
    with db.sesion() as conn:
        filas = db.plantas_livoltek(conn)
    return JSONResponse({"plantas": filas})


@app.post("/api/livoltek/vincular")
async def api_livoltek_vincular(request: Request) -> JSONResponse:
    """Vincula (o desvincula) un site de Livoltek a un contrato."""
    requiere_modulo(request, "monitoreo")
    requiere_editar(request, "monitoreo")
    try:
        cuerpo = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "JSON inválido"}, status_code=400)
    site_id = cuerpo.get("site_id")
    contrato_nic = cuerpo.get("contrato_nic") or None
    if not isinstance(site_id, int) or isinstance(site_id, bool):
        return JSONResponse({"ok": False, "error": "site_id inválido"}, status_code=400)
    if contrato_nic is not None and not isinstance(contrato_nic, str):
        return JSONResponse({"ok": False, "error": "contrato_nic inválido"},
                            status_code=400)
    with db.sesion() as conn:
        if conn.execute("SELECT 1 FROM plantas_livoltek WHERE site_id = ?",
                        (site_id,)).fetchone() is None:
            return JSONResponse({"ok": False, "error": "Planta no encontrada"},
                                status_code=404)
        if contrato_nic:
            if conn.execute("SELECT 1 FROM contratos WHERE nic = ? AND estado = 'agregado'",
                            (contrato_nic,)).fetchone() is None:
                return JSONResponse({"ok": False, "error": "Contrato no encontrado"},
                                    status_code=404)
        db.vincular_livoltek(conn, site_id, contrato_nic)
    return JSONResponse({"ok": True})


@app.get("/api/livoltek/planta/{site_id}")
def api_livoltek_planta(request: Request, site_id: int) -> JSONResponse:
    """Datos en vivo de una planta: flujo, inversores y serie de hoy."""
    requiere_modulo(request, "monitoreo")
    from . import livoltek
    dia = request.query_params.get("dia") or None
    try:
        flujo = livoltek.flujo_energia(site_id)
        inversores = livoltek.inversores(site_id)
        series = livoltek.serie(site_id, ["PV Power", "Load Power", "Grid Power"], dia)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)
    return JSONResponse({"ok": True, "flujo": flujo, "inversores": inversores,
                         "series": series})


@app.post("/api/geocodificar")
def api_geocodificar(direccion: str = Form(...),
                     contexto: str = Form(default="Santiago, República Dominicana")) -> JSONResponse:
    from .geo import geocodificar
    resultado = geocodificar(direccion, contexto)
    return JSONResponse(resultado, status_code=200 if resultado.get("ok") else 400)


@app.post("/api/reverse")
def api_reverse(lat: str = Form(...), lon: str = Form(...)) -> JSONResponse:
    """Coordenadas -> direccion de la calle (Nominatim /reverse)."""
    from .geo import enlace_mapa, reverso
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None:
        return JSONResponse({"ok": False, "error": "Coordenadas inválidas"}, status_code=400)
    resultado = reverso(la, lo)
    if resultado.get("ok"):
        resultado["enlace"] = enlace_mapa(la, lo)
    return JSONResponse(resultado, status_code=200 if resultado.get("ok") else 400)


@app.get("/api/eventos")
def api_eventos(desde: int = 0, limite: int = 40) -> JSONResponse:
    """Actividad reciente para el panel en vivo (sin recargar la pagina).

    `desde` = ultimo id que ya tiene el navegador: solo devuelve los mas nuevos.
    """
    limite = max(1, min(int(limite or 40), 200))
    desde = int(desde or 0)
    with db.sesion() as conn:
        if desde:
            filas = conn.execute(
                "SELECT * FROM eventos WHERE id > ? ORDER BY id DESC LIMIT ?",
                (desde, limite)).fetchall()
        else:
            filas = conn.execute(
                "SELECT * FROM eventos ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
    eventos = [dict(f) for f in filas]
    ultimo = max([int(e["id"]) for e in eventos], default=desde)
    return JSONResponse({"eventos": eventos, "ultimo_id": ultimo})


@app.get("/api/estado")
def api_estado() -> JSONResponse:
    with db.sesion() as conn:
        contratos = [dict(r) for r in db.listar_contratos(conn, solo_activos=False)]
        pendientes = [dict(r) for r in db.pendientes_abiertos(conn)]
        facturas = [dict(r) for r in conn.execute(
            "SELECT * FROM facturas WHERE estado='descargada' ORDER BY corte DESC LIMIT 100")]
        eventos = [dict(r) for r in db.ultimos_eventos(conn, 30)]
    return JSONResponse({
        "contratos": contratos, "pendientes": pendientes,
        "facturas": facturas, "eventos": eventos,
        "telegram_configurado": bool(config.TELEGRAM_CHAT_ID),
    })


@app.post("/api/test-telegram")
def api_test_telegram(request: Request) -> JSONResponse:
    requiere_operador(request)
    try:
        telegram.enviar_mensaje("✅ Prueba de conexión del bot Enpower Solar.")
        return JSONResponse({"ok": True})
    except telegram.TelegramError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


# ------------------------------------------------------------------ telegram
@app.get("/telegram")
def telegram_page(request: Request):
    try:
        info = telegram.info_bot()
    except Exception as exc:
        info = {"error": str(exc)}
    try:
        pendientes = telegram.updates()
    except Exception:
        pendientes = []
    canales, vistos = [], set()
    for upd in pendientes:
        msg = upd.get("channel_post") or upd.get("message") or upd.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        cid = chat.get("id")
        if cid and cid not in vistos:
            vistos.add(cid)
            canales.append({"tipo": chat.get("type"), "id": cid,
                            "titulo": chat.get("title") or chat.get("username")})
    with db.sesion() as conn:
        envios = [dict(e) for e in conn.execute(
            "SELECT * FROM envios ORDER BY id DESC LIMIT 20")]
    return templates.TemplateResponse(request, "telegram.html", {
        "activo": "telegram",
        "bot": info, "canales": canales, "envios": envios,
        "chat_id": config.TELEGRAM_CHAT_ID,
        "token_configurado": bool(config.TELEGRAM_BOT_TOKEN),
    })


@app.post("/api/telegram/detectar")
def api_telegram_detectar(request: Request) -> JSONResponse:
    requiere_operador(request)
    """Busca el canal/grupo donde está el bot y guarda su chat_id."""
    try:
        chat_id = telegram.resolver_chat_id(config.TELEGRAM_CHAT_ID or None)
    except telegram.TelegramError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    config.guardar_chat_id(chat_id)
    with db.sesion() as conn:
        db.log_evento(conn, "info", "Canal de Telegram detectado", chat_id)
    return JSONResponse({"ok": True, "chat_id": chat_id})


@app.post("/api/telegram/chat")
def api_telegram_chat(request: Request, chat_id: str = Form(...)) -> JSONResponse:
    requiere_operador(request)
    chat_id = chat_id.strip()
    # solo IDs numéricos (con signo) o @usuarios: evita inyectar líneas en el .env
    if not chat_id or not re.fullmatch(r"-?\d+|@\w+", chat_id):
        return JSONResponse({"ok": False, "error": "chat_id inválido"}, status_code=400)
    config.guardar_chat_id(chat_id)
    return JSONResponse({"ok": True, "chat_id": chat_id})


@app.post("/api/corrida")
def api_corrida(request: Request, fecha: str | None = Form(default=None)) -> JSONResponse:
    requiere_operador(request)
    from .runner import corrida
    try:
        f = datetime.strptime(fecha, "%Y-%m-%d").date() if fecha else None
    except ValueError:
        return JSONResponse({"ok": False, "error": "Fecha inválida (use AAAA-MM-DD)"},
                            status_code=400)
    try:
        r = corrida(fecha=f, enviar=True)
        return JSONResponse({"ok": r.portal_error is None, **r.como_dict()})
    except Exception as exc:  # el dashboard nunca debe caerse
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@app.post("/api/historial")
def api_historial(request: Request, nic: str = Form(default=""),
                  enviar: str = Form(default="1")) -> JSONResponse:
    requiere_operador(request)
    """Guarda las ultimas facturas (de todos los clientes o de uno) y envia."""
    from .runner import sincronizar_historial
    try:
        r = sincronizar_historial(enviar=enviar.strip() not in ("0", "false", ""),
                                  nic=nic.strip() or None)
        return JSONResponse({"ok": True, "nuevos": len(r.get("nuevos", [])),
                             "enviados": r.get("enviados", 0),
                             "errores": r.get("errores", [])[:5], **r})
    except Exception as exc:  # el dashboard nunca debe caerse
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@app.get("/export/excel")
def exportar_excel(request: Request):
    requiere_operador(request)
    ruta = excel.exportar()
    return FileResponse(
        ruta, filename=Path(ruta).name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ------------------------------------------------------------------ clientes
@app.get("/clientes")
def clientes(request: Request, q: str = ""):
    from .fechas import dias_para_corte, proximo_corte

    with db.sesion() as conn:
        filas = db.resumen_clientes(conn)
        asesores = db.asesores(conn)
    for f in filas:
        f["proximo_corte"] = proximo_corte(f.get("dia_corte"))
        f["dias_corte"] = dias_para_corte(f.get("dia_corte"))

    total = len(filas)
    terminos = [t for t in _normalizar_busqueda(q).split() if t]
    if terminos:
        filas = [f for f in filas if _coincide(f, terminos)]

    return templates.TemplateResponse(request, "clientes.html",
                                      {"clientes": filas, "activo": "clientes",
                                       "q": q, "total": total,
                                       "asesores": asesores})


@app.get("/clientes/nuevo")
def cliente_nuevo(request: Request):
    requiere_editar(request, "nuevo_cliente")
    from .proveedores import NOMBRES
    return templates.TemplateResponse(request, "cliente_nuevo.html",
                                      {"activo": "cliente_nuevo",
                                       "proveedores": NOMBRES})


@app.post("/clientes")
def crear_cliente(request: Request, nic: str = Form(...), razon_social: str = Form(default=""),
                  proveedor: str = Form(default="edenorte"),
                  referencia: str = Form(default=""),
                  alias: str = Form(default=""), asesor: str = Form(default=""),
                  dia_corte: str = Form(default=""), notas: str = Form(default=""),
                  direccion: str = Form(default=""), telefono: str = Form(default=""),
                  latitud: str = Form(default=""), longitud: str = Form(default=""),
                  paneles: str = Form(default=""),
                  potencia_paneles: str = Form(default=""), inversores: str = Form(default=""),
                  bateria: str = Form(default=""), capacidad_bateria: str = Form(default=""),
                  fecha_instalacion: str = Form(default=""),
                  titular_pago: str = Form(default="")):
    requiere_editar(request, "nuevo_cliente")
    nic = nic.strip()
    if not nic.isdigit():
        raise HTTPException(400, "El NIC debe ser numérico")
    proveedor = (proveedor or "edenorte").strip().lower()
    if proveedor not in ("edenorte", "edesur"):
        raise HTTPException(400, "Distribuidora no válida")

    # Edesur: la referencia de pago es obligatoria y el nombre lo da el portal
    if proveedor == "edesur" and not referencia.strip():
        raise HTTPException(400, "La referencia de pago es obligatoria para Edesur")

    aviso = ""
    if proveedor == "edenorte" and not razon_social.strip():
        # no pulso "Buscar": se valida (y asocia) contra el portal para no
        # guardar un NIC inventado ni dejarlo vacio
        try:
            from .proveedores import portal_de
            portal = portal_de("edenorte")
            portal.login()
            contrato = next((c for c in portal.contratos() if c.nic == nic), None)
            if contrato is None:
                contrato = portal.asociar_contrato(nic, espera_max=15)
            razon_social = contrato.titular
            direccion = direccion or contrato.direccion
            telefono = telefono or contrato.telefono
        except Exception as exc:  # noqa: BLE001 - se guarda y se avisa
            aviso = f"No se pudo validar en Edenorte: {str(exc)[:200]}"

    if proveedor == "edesur" and referencia.strip():
        try:
            from .proveedores import EdesurPortal
            portal = EdesurPortal()
            portal.login()
            contrato = portal.asociar_contrato(nic, referencia=referencia.strip())
            razon_social = razon_social or contrato.titular
            direccion = direccion or contrato.direccion
        except Exception as exc:  # el cliente se guarda igual, con aviso
            aviso = f"No se pudo validar en Edesur: {str(exc)[:200]}"

    with db.sesion() as conn:
        db.upsert_contrato(
            conn, nic, razon_social=razon_social, alias=alias, asesor=asesor,
            proveedor=proveedor, titular_pago=_txt(titular_pago),
            notas=notas, direccion=direccion, telefono=telefono,
            latitud=_num(latitud), longitud=_num(longitud), paneles=paneles,
            potencia_paneles=_num(potencia_paneles), inversores=inversores,
            bateria=bateria, capacidad_bateria=_num(capacidad_bateria),
            fecha_instalacion=fecha_instalacion,
            dia_corte=_dia_corte_valido(dia_corte),
        )
        db.log_evento(conn, "info",
                      f"Cliente {nic} agregado desde el módulo de clientes ({proveedor})",
                      aviso)
    # traer sus facturas ya mismo (sin mandar nada a Telegram)
    if proveedor == "edenorte" or referencia.strip():
        try:
            import threading
            from .runner import sincronizar_historial
            threading.Thread(target=sincronizar_historial,
                             kwargs={"enviar": False, "nic": nic}, daemon=True).start()
        except Exception as exc:  # noqa: BLE001 - el alta ya quedo guardada
            with db.sesion() as conn:
                db.log_evento(conn, "aviso", f"No se pudo iniciar la descarga de {nic}",
                              str(exc)[:200])
    return RedirectResponse(f"/clientes/{nic}", status_code=303)


@app.post("/clientes/{nic}/equipo")
def guardar_equipo(request: Request, nic: str, direccion: str = Form(default=""),
                   telefono: str = Form(default=""), latitud: str = Form(default=""),
                   longitud: str = Form(default=""), paneles: str = Form(default=""),
                   potencia_paneles: str = Form(default=""),
                   inversores: str = Form(default=""), bateria: str = Form(default=""),
                   capacidad_bateria: str = Form(default=""),
                   fecha_instalacion: str = Form(default="")):
    """Guarda ubicacion y equipo desde la ficha del cliente (reemplaza valores)."""
    requiere_editar(request, "clientes")
    with db.sesion() as conn:
        if db.obtener_contrato(conn, nic) is None:
            raise HTTPException(404, "Ese NIC no está registrado")
        db.actualizar_equipo(conn, nic, {
            "direccion": direccion.strip(), "telefono": telefono.strip(),
            "latitud": _num(latitud), "longitud": _num(longitud),
            "paneles": paneles.strip(), "potencia_paneles": _num(potencia_paneles),
            "inversores": inversores.strip(), "bateria": bateria.strip(),
            "capacidad_bateria": _num(capacidad_bateria),
            "fecha_instalacion": fecha_instalacion.strip(),
        })
        db.log_evento(conn, "info", f"Equipo de {nic} actualizado",
                      f"paneles={potencia_paneles} inversores={inversores[:40]}")
    return RedirectResponse(f"/clientes/{nic}?guardado=1", status_code=303)


@app.get("/clientes/{nic}/editar")
def cliente_editar(request: Request, nic: str):
    """Ficha completa editable del cliente (solo administradores)."""
    requiere_editar(request, "clientes")
    with db.sesion() as conn:
        contrato = db.obtener_contrato(conn, nic)
        asesores = db.asesores(conn) if contrato is not None else []
    if contrato is None:
        raise HTTPException(404, "Ese NIC no está registrado")
    from .proveedores import NOMBRES
    return templates.TemplateResponse(request, "cliente_editar.html", {
        "activo": "clientes", "cliente": dict(contrato), "proveedores": NOMBRES,
        "asesores": asesores,
    })


@app.post("/clientes/{nic}/editar")
def cliente_editar_guardar(request: Request, nic: str,
                           razon_social: str = Form(default=""),
                           alias: str = Form(default=""),
                           asesor: str = Form(default=""),
                           dia_corte: str = Form(default=""),
                           notas: str = Form(default=""),
                           proveedor: str = Form(default="edenorte"),
                           direccion: str = Form(default=""),
                           telefono: str = Form(default=""),
                           coordenadas: str = Form(default=""),
                           latitud: str = Form(default=""),
                           longitud: str = Form(default=""),
                           paneles: str = Form(default=""),
                           potencia_paneles: str = Form(default=""),
                           inversores: str = Form(default=""),
                           bateria: str = Form(default=""),
                           capacidad_bateria: str = Form(default=""),
                           fecha_instalacion: str = Form(default=""),
                           activo: str = Form(default="1"),
                           titular_pago: str = Form(default="")):
    """Guarda la ficha completa: lo que venga vacio se guarda vacio."""
    requiere_editar(request, "clientes")
    proveedor = (proveedor or "edenorte").strip().lower()
    if proveedor not in ("edenorte", "edesur"):
        raise HTTPException(400, "Distribuidora no válida")
    dia = int(dia_corte) if dia_corte.strip().isdigit() else None
    if dia is not None and not 1 <= dia <= 31:
        raise HTTPException(400, "El día de corte debe estar entre 1 y 31")
    lat, lon = _coordenadas(coordenadas) if coordenadas.strip() else (None, None)
    if coordenadas.strip() and lat is None:
        raise HTTPException(400, "Coordenadas inválidas: pega \"latitud, longitud\" "
                                 "(ej. 19.402583, -70.727444)")
    if lat is None:                       # sin el campo unico se usan los ocultos
        lat, lon = _num(latitud), _num(longitud)

    with db.sesion() as conn:
        if db.obtener_contrato(conn, nic) is None:
            raise HTTPException(404, "Ese NIC no está registrado")
        db.actualizar_contrato(conn, nic, {
            "razon_social": razon_social.strip(), "alias": alias.strip(),
            "titular_pago": _txt(titular_pago),
            "asesor": asesor.strip(), "dia_corte": dia, "notas": notas.strip(),
            "proveedor": proveedor, "direccion": direccion.strip(),
            "telefono": telefono.strip(), "latitud": lat,
            "longitud": lon, "paneles": paneles.strip(),
            "potencia_paneles": _num(potencia_paneles), "inversores": inversores.strip(),
            "bateria": bateria.strip(), "capacidad_bateria": _num(capacidad_bateria),
            "fecha_instalacion": fecha_instalacion.strip(),
            "activo": 1 if activo in ("1", "on", "true") else 0,
        })
        db.log_evento(conn, "info", f"Ficha del cliente {nic} editada por "
                                    f"{usuario_actual(request).usuario}")
    return RedirectResponse(f"/clientes/{nic}", status_code=303)


def _planta_de_cliente(plant_id: int, contrato: dict) -> dict | None:
    """Datos de la planta Noor vinculada, para la ficha del cliente.

    Devuelve None si la planta no responde. Usa las coordenadas del contrato
    (que ya tienen en cuenta las del proyecto) y cae a las de Noor si faltan.
    """
    from . import noor
    try:
        home = _noor_home(plant_id) or {}
        vivo = _valores_vivo(home)
    except Exception:  # noqa: BLE001 - la ficha no puede romperse por el monitor
        return None

    # energía del día y total acumulado
    gen_hoy = gen_total = None
    try:
        e = noor.energia_planta(plant_id) or {}
        dia = e.get("pvDayEnergy")
        if dia is not None:
            dia = float(dia)
            # algunas plantas devuelven Wh (6006) y otras ya kWh (30.0):
            # se distingue por magnitud, no por familia
            gen_hoy = round(dia / 1000.0, 2) if dia > 500 else round(dia, 2)
        gen_total = e.get("pvTotalEnergy")
    except Exception:  # noqa: BLE001
        pass

    nombre = None
    lat_noor = lon_noor = None
    try:
        from . import cache_noor
        plantas = cache_noor.get("plantas", 300)
        if not plantas:
            from . import noor as _nr
            plantas = _nr.lista_plantas()
            cache_noor.set("plantas", plantas)
        for p in (plantas or []):
            if p.get("id") == plant_id:
                nombre = p.get("plantName")
                lat_noor, lon_noor = p.get("latitude"), p.get("longitude")
                break
    except Exception:  # noqa: BLE001
        pass

    lat = contrato.get("latitud")
    lon = contrato.get("longitud")
    if lat is None or lon is None:
        lat, lon = lat_noor, lon_noor

    clima = None
    try:
        from .clima import clima as _cl
        clima = _cl(lat, lon)
    except Exception:  # noqa: BLE001
        pass

    return {
        "id": plant_id,
        "nombre": nombre or f"Planta {plant_id}",
        "en_linea": bool(home.get("online")),
        "equipos": home.get("equipos") or 1,
        "serial": _serial_inversor(plant_id),
        "pv_potencia": vivo.get("pvPower"),
        "carga_potencia": vivo.get("loadPower"),
        "red_potencia": vivo.get("gridPower"),
        "bat_potencia": vivo.get("batPower"),
        "soc": home.get("batSoc") if home.get("batSoc") is not None else home.get("soc"),
        "voltaje": home.get("batVoltage") or home.get("batteryVoltage"),
        "actualizado": home.get("lastUpdateTime"),
        "gen_hoy": gen_hoy,
        "gen_total": gen_total,
        "latitud": lat,
        "longitud": lon,
        "clima": clima,
    }


@app.get("/clientes/{nic}")
def cliente_detalle(request: Request, nic: str):
    from .fechas import dias_para_corte, proximo_corte

    with db.sesion() as conn:
        contrato = db.obtener_contrato(conn, nic)
        if contrato is None:
            raise HTTPException(404, "Ese NIC no está registrado")
        historico = [dict(f) for f in db.historico_facturas(conn, nic)]
        for f in historico:
            f["pdf_disponible"] = _pdf_disponible(f)
        sin_pdf = [dict(f) for f in db.facturas_sin_pdf(conn, nic)]
        pendientes = [dict(p) for p in db.pendientes_abiertos(conn) if str(p["nic"]) == nic]
        proyectos = [dict(p) for p in db.listar_proyectos(conn, nic)]
        quien = usuario_actual(request)
        auto_buscar = (bool(quien and quien.puede_operar)
                       and not request.query_params.get("auto")
                       and conviene_buscar(conn, nic))
    datos = dict(contrato)
    datos["proximo_corte"] = proximo_corte(datos.get("dia_corte"))
    datos["dias_corte"] = dias_para_corte(datos.get("dia_corte"))
    total = sum(f["facturado"] or 0 for f in historico)

    # --- planta solar vinculada (reemplaza la sección de proyectos) ---
    planta = None
    _pid = datos.get("noor_plant_id")
    if _pid:
        planta = _planta_de_cliente(int(_pid), datos)

    return templates.TemplateResponse(request, "cliente_detalle.html", {
        "cliente": datos, "historico": historico, "pendientes": pendientes,
        "total_facturado": total, "activo": "clientes", "proyectos": proyectos,
        "planta": planta,
        "sin_pdf": sin_pdf, "auto_buscar": auto_buscar,
    })


# ------------------------------------------------------------------ paginas
@app.get("/")
def inicio(request: Request):
    quien = usuario_actual(request)
    if quien is not None and not quien.ve("panel"):
        return RedirectResponse(inicio_para(quien), status_code=303)
    with db.sesion() as conn:
        contratos = [dict(r) for r in db.listar_contratos(conn, solo_activos=False)]
        pendientes = [dict(r) for r in db.pendientes_abiertos(conn)]
        facturas = [dict(r) for r in conn.execute(
            """SELECT f.*, c.alias, c.asesor FROM facturas f
               LEFT JOIN contratos c ON c.nic = f.nic
               WHERE f.estado = 'descargada' ORDER BY f.corte DESC LIMIT 200""")]
        eventos = [dict(r) for r in db.ultimos_eventos(conn, 40)]
    return templates.TemplateResponse(request, "index.html", {
        "contratos": contratos, "pendientes": pendientes, "facturas": facturas,
        "eventos": eventos, "chat_configurado": bool(config.TELEGRAM_CHAT_ID),
        "activo": "panel",
    })


@app.post("/contratos")
def crear_contrato(request: Request, nic: str = Form(...), razon_social: str = Form(default=""),
                   alias: str = Form(default=""), asesor: str = Form(default=""),
                   dia_corte: str = Form(default=""), notas: str = Form(default="")):
    requiere_editar(request, "clientes")
    nic = nic.strip()
    if not nic.isdigit():
        raise HTTPException(400, "El NIC debe ser numérico")
    with db.sesion() as conn:
        db.upsert_contrato(
            conn, nic, razon_social=razon_social,
            alias=alias, asesor=asesor, notas=notas,
            dia_corte=int(dia_corte) if dia_corte.strip().isdigit() else None,
        )
        db.log_evento(conn, "info", f"Contrato {nic} guardado desde el dashboard")
    return RedirectResponse("/", status_code=303)


@app.post("/contratos/{nic}/editar")
def editar_contrato(request: Request, nic: str, razon_social: str = Form(default=""),
                    alias: str = Form(default=""), asesor: str = Form(default=""),
                    dia_corte: str = Form(default=""), notas: str = Form(default=""),
                    activo: str = Form(default="1"), direccion: str = Form(default=""),
                    telefono: str = Form(default=""), latitud: str = Form(default=""),
                    longitud: str = Form(default=""), paneles: str = Form(default=""),
                    potencia_paneles: str = Form(default=""), inversores: str = Form(default=""),
                    bateria: str = Form(default=""), capacidad_bateria: str = Form(default=""),
                    fecha_instalacion: str = Form(default="")):
    requiere_editar(request, "clientes")
    with db.sesion() as conn:
        db.actualizar_contrato(conn, nic, {
            "razon_social": razon_social.strip(), "alias": alias.strip(),
            "asesor": asesor.strip(), "notas": notas.strip(),
            "dia_corte": int(dia_corte) if dia_corte.strip().isdigit() else None,
            "activo": 1 if activo == "1" else 0,
            "direccion": direccion.strip(), "telefono": telefono.strip(),
            "latitud": _num(latitud), "longitud": _num(longitud),
            "paneles": paneles.strip(), "potencia_paneles": _num(potencia_paneles),
            "inversores": inversores.strip(), "bateria": bateria.strip(),
            "capacidad_bateria": _num(capacidad_bateria),
            "fecha_instalacion": fecha_instalacion.strip(),
        })
        db.log_evento(conn, "info", f"Contrato {nic} actualizado")
    return RedirectResponse("/", status_code=303)


# ------------------------------------------------------------- cotizaciones
@app.get("/cotizaciones")
def cotizaciones_lista(request: Request):
    requiere_modulo(request, "cotizaciones")
    usuario = usuario_actual(request)
    with db.sesion() as conn:
        if usuario and usuario.ve_todas_las_cotizaciones:
            filas = db.lista_cotizaciones(conn)
        else:
            filas = db.lista_cotizaciones_de(conn, usuario.usuario if usuario else "")
        numero = db.siguiente_numero_cotizacion(conn)
        try:
            id_guardada = int(request.query_params.get("guardada") or 0)
        except (TypeError, ValueError):
            id_guardada = 0
        guardada = db.obtener_cotizacion(conn, id_guardada) if id_guardada else None
    return templates.TemplateResponse(request, "cotizaciones.html", {
        "activo": "cotizaciones", "cotizaciones": filas, "siguiente": numero,
        "mensaje": request.query_params.get("mensaje", ""), "guardada": guardada,
    })


@app.get("/cotizaciones/nueva")
def cotizaciones_nueva(request: Request):
    requiere_modulo(request, "cotizaciones")
    with db.sesion() as conn:
        numero = db.siguiente_numero_cotizacion(conn)
        clientes = db.resumen_clientes(conn)
        firmas = db.lista_firmas(conn)
    return templates.TemplateResponse(request, "cotizacion_nueva.html", {
        "activo": "cotizaciones", "numero": numero, "hoy": db.hoy(),
        "clientes": clientes, "comision_pct": 4.5, "firmas": firmas,
        "tasa": config.TASA_DOLAR,
        # marca de este formulario: si se envía dos veces no se duplica
        "token": uuid.uuid4().hex, "firma_sugerida": "",
    })


@app.post("/cotizaciones")
async def cotizaciones_guardar(request: Request):
    """Guarda la cotización, calcula los totales y devuelve el PDF."""
    requiere_modulo(request, "cotizaciones")
    from . import cotizacion_pdf

    form = await request.form()
    usuario = usuario_actual(request)

    items = []
    descripciones = form.getlist("descripcion")
    cantidades = form.getlist("cantidad")
    precios = form.getlist("precio")
    itbis = form.getlist("itbis_item")
    for i, descripcion in enumerate(descripciones):
        if not str(descripcion).strip():
            continue
        items.append({
            "descripcion": str(descripcion).strip(),
            "cantidad": cantidades[i] if i < len(cantidades) else 0,
            "precio": precios[i] if i < len(precios) else 0,
            "itbis": itbis[i] if i < len(itbis) else 18,
        })
    if not items:
        raise HTTPException(400, "Agrega al menos un producto a la cotización")

    comision_pct = _num(form.get("comision_pct")) or 4.5
    moneda = db.codigo_moneda(form.get("moneda"))
    tasa = _num(form.get("tasa_cambio")) or (config.TASA_DOLAR if moneda == "USD" else 1)
    if moneda == "USD" and tasa <= 0:
        tasa = config.TASA_DOLAR
    if moneda == "DOP":
        tasa = 1
    datos = cotizacion_pdf.calcular(items, comision_pct)
    token = str(form.get("token") or "").strip()
    with db.sesion() as conn:
        # mismo envío repetido (doble clic o volver atrás): se devuelve la que ya existe
        previa = db.cotizacion_por_token(conn, token)
        if previa:
            return RedirectResponse(f"/cotizaciones?guardada={previa['id']}",
                                    status_code=303)
        numero = (str(form.get("numero") or "").strip()
                  or db.siguiente_numero_cotizacion(conn))
        cotizacion_id = db.guardar_cotizacion(conn, {
            "numero": numero,
            "fecha": str(form.get("fecha") or db.hoy()),
            "cliente_nombre": str(form.get("cliente_nombre") or "").strip(),
            "cliente_rnc": str(form.get("cliente_rnc") or "").strip(),
            "cliente_doc_tipo": str(form.get("cliente_doc_tipo") or "RNC").strip(),
            "cliente_direccion": str(form.get("cliente_direccion") or "").strip(),
            "moneda": moneda,
            "tasa_cambio": tasa,
            "items": datos["items"],
            "subtotal": datos["subtotal"], "itbis": datos["itbis"],
            "comision_pct": datos["comision_pct"], "comision": datos["comision"],
            "total": datos["total"],
            "notas": str(form.get("notas") or "").strip(),
            "nota_interna": str(form.get("nota_interna") or "").strip(),
            "firma": str(form.get("firma") or "").strip(),
            "firma_id": (int(form.get("firma_id")) if str(form.get("firma_id") or "").isdigit()
                         else None),
            "token": token,
            "creado_por": usuario.usuario if usuario else "",
        })
        db.log_evento(conn, "info", f"Cotización {numero} creada",
                      f"total RD${datos['total']:,.2f}")
    return RedirectResponse(f"/cotizaciones?guardada={cotizacion_id}", status_code=303)


# ------------------------------------------------- inversión y ganancia
@app.get("/inversiones")
def inversiones_lista(request: Request):
    requiere_modulo(request, "inversiones")
    with db.sesion() as conn:
        proyectos = db.lista_proyectos_inversion(conn)
        resumen = db.resumen_inversion(conn)
        tasa = db.tasa_referencia(conn)
        composicion = db.composicion_inversion(conn)
    return templates.TemplateResponse(request, "inversiones.html", {
        "activo": "inversiones", "proyectos": proyectos, "resumen": resumen,
        "tasa": tasa, "rubros": db.RUBROS_INVERSION, "composicion": composicion,
        # estados para los chips del filtro del listado
        "estados": db.ESTADOS_PROYECTO,
        "mensaje": request.query_params.get("mensaje", ""),
    })


@app.get("/inversiones/nuevo")
def inversion_nueva(request: Request):
    requiere_modulo(request, "inversiones")
    with db.sesion() as conn:
        tasa = db.tasa_referencia(conn)
        n = len(db.lista_proyectos_inversion(conn))
    return templates.TemplateResponse(request, "inversion_nueva.html", {
        "activo": "inversiones", "tasa": tasa,
        "siguiente_codigo": f"CLI-{n + 1:02d}",
        "estados": db.ESTADOS_PROYECTO,
    })


def _datos_inversion(form, edicion: bool = False) -> dict:
    """Valida y normaliza el formulario de inversion.

    Antes se aceptaba todo: se podian crear proyectos sin codigo ni cliente,
    con montos negativos y con estados inventados, y un campo vacio borraba el
    dato que ya estaba. Aqui se rechaza con 400 lo invalido y `None` significa
    "no tocar" (solo en la edicion).
    """
    codigo = str(form.get("codigo") or "").strip()
    cliente = str(form.get("cliente") or "").strip()
    if not codigo or not cliente:
        raise HTTPException(400, "El codigo y el cliente son obligatorios")
    estado = str(form.get("estado") or "").strip()
    if not estado:
        # en edicion, un estado vacio NO se resetea al primero: significa
        # "dejar el que estaba" (None = no tocar en el UPDATE)
        estado = None if edicion else db.ESTADOS_PROYECTO[0]
    elif estado not in db.ESTADOS_PROYECTO:
        estado = db.ESTADOS_PROYECTO[0]
    montos = {}
    for campo, etiqueta in (("tasa_ref", "tasa"), ("precio_venta", "precio de venta"),
                            ("cobrado", "cobrado")):
        bruto = str(form.get(campo) or "").strip()
        valor = _num(bruto)
        if bruto and valor is None:
            raise HTTPException(400, f"El valor de {etiqueta} no es un numero valido")
        if valor is not None and valor < 0:
            raise HTTPException(400, f"El valor de {etiqueta} no puede ser negativo")
        montos[campo] = valor
    proyecto = str(form.get("proyecto") or "").strip()
    return {"codigo": codigo, "cliente": cliente, "estado": estado,
            "proyecto": (proyecto or None) if edicion else proyecto, **montos}


@app.post("/inversiones")
async def inversion_guardar(request: Request):
    requiere_modulo(request, "inversiones")
    requiere_editar(request, "inversiones")
    form = await request.form()
    usuario = usuario_actual(request)
    datos = _datos_inversion(form)
    with db.sesion() as conn:
        pid = db.guardar_proyecto_inversion(conn, {
            **datos,
            "creado_por": usuario.usuario if usuario else "",
        })
        db.log_evento(conn, "info", f"Proyecto de inversión {form.get('codigo') or pid} creado",
                      str(form.get("cliente") or ""))
    return RedirectResponse(f"/inversiones/{pid}", status_code=303)


@app.get("/inversiones/{pid}")
def inversion_detalle(request: Request, pid: int):
    requiere_modulo(request, "inversiones")
    with db.sesion() as conn:
        proy = db.obtener_proyecto_inversion(conn, pid)
        if not proy:
            raise HTTPException(404, "Proyecto no encontrado")
        partidas = db.partidas_proyecto(conn, pid)
        tasa = db.tasa_referencia(conn)
    return templates.TemplateResponse(request, "inversion_detalle.html", {
        "activo": "inversiones", "p": proy, "partidas": partidas,
        "tasa": tasa, "rubros": db.RUBROS_INVERSION, "estados": db.ESTADOS_PROYECTO,
    })


def _proyecto_para_pdf(conn, pid: int) -> dict | None:
    """Proyecto con sus partidas y por_rubro listos para el PDF."""
    p = db.obtener_proyecto_inversion(conn, pid)
    if not p:
        return None
    p["partidas"] = [dict(x) for x in db.partidas_proyecto(conn, pid)]
    return p


@app.get("/inversiones.pdf")
def inversiones_pdf(request: Request):
    """Todos los proyectos en un solo PDF, uno por hoja."""
    requiere_modulo(request, "inversiones")
    from . import inversion_pdf
    with db.sesion() as conn:
        proyectos = [_proyecto_para_pdf(conn, x["id"])
                     for x in db.lista_proyectos_inversion(conn)]
    if not proyectos:
        raise HTTPException(404, "No hay proyectos de inversion")
    pdf = inversion_pdf.generar([p for p in proyectos if p])
    nombre = f"inversion_y_ganancia_{date.today():%Y-%m-%d}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nombre}"'})


@app.get("/inversiones/pdf/{pid}")
def inversion_pdf_uno(request: Request, pid: int):
    """PDF de un solo proyecto."""
    requiere_modulo(request, "inversiones")
    from . import inversion_pdf
    with db.sesion() as conn:
        p = _proyecto_para_pdf(conn, pid)
    if not p:
        raise HTTPException(404, "Proyecto no encontrado")
    pdf = inversion_pdf.generar([p])
    codigo = str(p.get("codigo") or pid).replace("/", "-")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{codigo}_inversion.pdf"'})


@app.post("/inversiones/{pid}/partidas")
async def inversion_partida_guardar(request: Request, pid: int):
    requiere_modulo(request, "inversiones")
    requiere_editar(request, "inversiones")
    form = await request.form()
    with db.sesion() as conn:
        if not db.obtener_proyecto_inversion(conn, pid):
            raise HTTPException(404, "Proyecto no encontrado")
        cantidad = str(form.get("cantidad") or "").strip()
        unitario = str(form.get("costo_unitario") or "").strip()
        n_cantidad, n_unitario = _num(cantidad), _num(unitario)
        if (cantidad and n_cantidad is None) or (unitario and n_unitario is None):
            raise HTTPException(400, "Cantidad y costo deben ser numeros validos")
        if (n_cantidad or 0) < 0 or (n_unitario or 0) < 0:
            raise HTTPException(400, "Cantidad y costo no pueden ser negativos")
        # sin tasa, se usa la del proyecto o la global (antes quedaba en 0 y
        # una partida en RD$ se contaba como si fuera USD)
        tasa = _num(form.get("tasa")) or _num(form.get("tasa_ref"))
        if not tasa:
            fila = db.obtener_proyecto_inversion(conn, pid) or {}
            tasa = _num(fila.get("tasa_ref")) or db.tasa_referencia(conn)
        try:
            db.guardar_partida(conn, {
                "proyecto_id": pid, "fecha": form.get("fecha"),
                "rubro": form.get("rubro"), "descripcion": form.get("descripcion"),
                "proveedor": form.get("proveedor"),
                "cantidad": n_cantidad, "unidad": form.get("unidad"),
                "costo_unitario": n_unitario,
                "moneda": form.get("moneda"), "tasa": tasa,
            })
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/inversiones/{pid}", status_code=303)


@app.post("/inversiones/{pid}/partida/{partida_id}/eliminar")
def inversion_partida_eliminar(request: Request, pid: int, partida_id: int):
    requiere_modulo(request, "inversiones")
    requiere_editar(request, "inversiones")
    with db.sesion() as conn:
        # el `pid` de la URL se valida contra la partida: antes se podia borrar
        # un costo de OTRO proyecto cambiando el id en la ruta
        if not db.eliminar_partida(conn, partida_id, pid):
            raise HTTPException(404, "Partida no encontrada")
    return RedirectResponse(f"/inversiones/{pid}", status_code=303)


@app.post("/inversiones/{pid}/editar")
async def inversion_editar_guardar(request: Request, pid: int):
    requiere_modulo(request, "inversiones")
    requiere_editar(request, "inversiones")
    form = await request.form()
    datos = _datos_inversion(form, edicion=True)
    with db.sesion() as conn:
        if not db.obtener_proyecto_inversion(conn, pid):
            raise HTTPException(404, "Proyecto no encontrado")
        db.actualizar_proyecto_inversion(conn, pid, datos)
        db.log_evento(conn, "info", f"Proyecto de inversión {pid} editado")
    return RedirectResponse(f"/inversiones/{pid}?mensaje=guardado", status_code=303)


@app.post("/inversiones/{pid}/eliminar")
def inversion_eliminar(request: Request, pid: int):
    requiere_modulo(request, "inversiones")
    requiere_editar(request, "inversiones")
    with db.sesion() as conn:
        if not db.obtener_proyecto_inversion(conn, pid):
            raise HTTPException(404, "Proyecto no encontrado")
        db.eliminar_proyecto_inversion(conn, pid)
    return RedirectResponse("/inversiones?mensaje=eliminado", status_code=303)


@app.post("/inversiones/config")
async def inversion_config(request: Request):
    requiere_modulo(request, "inversiones")
    requiere_editar(request, "inversiones")
    form = await request.form()
    bruto = str(form.get("tasa_referencia") or "").strip()
    tasa = _num(bruto)
    if bruto and tasa is None:
        raise HTTPException(400, "La tasa de referencia no es un numero valido")
    if not tasa or tasa <= 0:
        return RedirectResponse("/inversiones?mensaje=tasa_invalida", status_code=303)
    with db.sesion() as conn:
        db.config_inversion_set(conn, "tasa_referencia", tasa)
    return RedirectResponse("/inversiones?mensaje=tasa", status_code=303)


# --------------------------------------------------------- firmas y sellos
CARPETA_FIRMAS = Path(__file__).resolve().parent / "static" / "firmas"
_HOJA_MUESTRA: dict = {}          # caché en memoria de la vista previa
TIPOS_IMAGEN = {"image/png": ".png"}          # sólo PNG: es el único con transparencia


def _medidas_hoja() -> tuple[float, float]:
    """Ancho y alto de la hoja de cotización en puntos (para el editor)."""
    try:
        from pypdf import PdfReader

        caja = PdfReader(str(config.PLANTILLA_COTIZACION)).pages[0].mediabox
        return float(caja.width), float(caja.height)
    except Exception:  # noqa: BLE001
        return 612.0, 791.0


def _puede_editar_firmas(request: Request, accion: str = "cambiar las firmas") -> None:
    """El listado lo ve el módulo; subir, mover y borrar, sólo quien opera.

    El rechazo se anota en `eventos`: antes se perdía y parecía que el botón
    «no hacía nada».
    """
    requiere_modulo(request, "cotizaciones")
    usuario = usuario_actual(request)
    if not usuario or not usuario.puede_operar:
        try:
            with db.sesion() as conn:
                db.log_evento(conn, "aviso", f"Sin permiso para {accion}",
                              f"usuario {getattr(usuario, 'usuario', '?')} "
                              f"rol {getattr(usuario, 'rol', '?')}")
        except Exception:  # noqa: BLE001 - el aviso nunca debe tumbar la petición
            pass
        raise HTTPException(403, "Tu usuario no puede cambiar las firmas")


def _con_borde(firmas: list[dict]) -> list[dict]:
    """Agrega a cada firma dónde termina su tinta (para dibujar la línea guía)."""
    from .cotizacion_pdf import _borde_inferior_tinta

    salida = []
    for firma in firmas:
        ruta = CARPETA_FIRMAS / str(firma.get("archivo") or "")
        salida.append({**firma,
                       "borde": _borde_inferior_tinta(ruta) if ruta.exists() else 1.0,
                       "existe": ruta.exists()})
    return salida


@app.get("/firmas")
def firmas_lista(request: Request):
    requiere_modulo(request, "cotizaciones")
    with db.sesion() as conn:
        firmas = _con_borde(db.lista_firmas(conn))
        try:
            id_ubicada = int(request.query_params.get("firma") or 0)
        except (TypeError, ValueError):
            id_ubicada = 0
        ubicada = db.obtener_firma(conn, id_ubicada) if id_ubicada else None
    ancho, alto = _medidas_hoja()
    return templates.TemplateResponse(request, "firmas.html", {
        "activo": "firmas", "firmas": firmas, "ancho_hoja": round(ancho, 1),
        "alto_hoja": round(alto, 1), "mensaje": request.query_params.get("mensaje", ""),
        "nueva": request.query_params.get("nueva", ""), "ubicada": ubicada,
    })


@app.get("/firmas/hoja.png")
def firmas_hoja(request: Request):
    """Una cotización de ejemplo como imagen, para arrastrar la firma encima.

    Se dibuja una cotización real (con tabla, totales y línea de firma) y no la
    plantilla vacía: así se ve exactamente dónde cae la firma.
    """
    requiere_modulo(request, "cotizaciones")
    import time as _time

    from . import cotizacion_pdf, pdfdata

    ahora = _time.time()
    if _HOJA_MUESTRA.get("png") and ahora - _HOJA_MUESTRA.get("momento", 0) < 3600:
        return Response(_HOJA_MUESTRA["png"], media_type="image/png",
                        headers={"Cache-Control": "public, max-age=3600"})

    muestra = {
        "numero": "000000", "fecha": db.hoy(), "cliente_nombre": "Cliente de ejemplo",
        "cliente_rnc": "1-33-77201-9", "cliente_doc_tipo": "RNC",
        "cliente_direccion": "Santiago, Rep. Dom.", "moneda": "Pesos Dominicanos",
        "items": [
            {"descripcion": "Sistema fotovoltaico 3 kW\n- 6 paneles de 550W\n- Inversor híbrido",
             "cantidad": 1, "precio": 250000, "itbis": 18},
            {"descripcion": "Instalación y puesta en marcha", "cantidad": 1,
             "precio": 45000, "itbis": 18},
        ],
        "comision_pct": 4.5, "notas": "Precios válidos por 15 días.", "firma": "Ing. Luis",
    }
    pdf = cotizacion_pdf.generar(muestra)
    try:
        png = pdfdata.pdf_a_png(pdf, escala=1.5, pagina=1)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"No se pudo dibujar la hoja: {exc}")
    _HOJA_MUESTRA.update({"png": png, "momento": ahora})
    return Response(png, media_type="image/png",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.post("/firmas")
async def firmas_subir(request: Request, nombre: str = Form(""), cargo: str = Form(""),
                       archivo: UploadFile = File(None)):
    _puede_editar_firmas(request)
    if archivo is None or not archivo.filename:
        return RedirectResponse("/firmas?mensaje=sin-archivo", status_code=303)

    extension = TIPOS_IMAGEN.get((archivo.content_type or "").lower())
    if not extension:
        return RedirectResponse("/firmas?mensaje=tipo", status_code=303)
    # se lee de a 5 MB + 1: un archivo enorme no llega a llenar la memoria
    datos = await archivo.read(5 * 1024 * 1024 + 1)
    if not datos:
        return RedirectResponse("/firmas?mensaje=sin-archivo", status_code=303)
    if len(datos) > 5 * 1024 * 1024:
        return RedirectResponse("/firmas?mensaje=tamano", status_code=303)

    # se valida abriéndola: un archivo renombrado no pasa
    imagen = _io_imagen(datos)
    if imagen is None:
        return RedirectResponse("/firmas?mensaje=tipo", status_code=303)

    # se guarda siempre PNG con transparencia y recortado: así no tapa lo de atrás
    from .firmas_imagen import preparar_firma

    try:
        listo = preparar_firma(datos)
    except Exception:  # noqa: BLE001 - si no se puede procesar, se guarda tal cual
        listo = datos
    CARPETA_FIRMAS.mkdir(parents=True, exist_ok=True)
    guardado = f"{uuid.uuid4().hex}.png"
    (CARPETA_FIRMAS / guardado).write_bytes(listo)
    ancho_pt = 160.0
    try:
        proporcion = imagen.size[1] / imagen.size[0]
        ancho_pt = min(max(proporcion * 160, 80), 260) if proporcion else 160.0
    except Exception:  # noqa: BLE001
        pass

    with db.sesion() as conn:
        firma_id = db.guardar_firma(conn, {"nombre": nombre.strip() or archivo.filename,
                                           "cargo": cargo.strip(), "archivo": guardado,
                                           "ancho": 160.0})
        db.log_evento(conn, "info", f"Firma o sello agregado: {nombre.strip() or archivo.filename}",
                      f"archivo {guardado}")
    return RedirectResponse(f"/firmas?mensaje=guardada&nueva={firma_id}", status_code=303)


@app.post("/firmas/{firma_id}/posicion")
async def firmas_posicion(request: Request, firma_id: int):
    """Guarda dónde va la firma en la hoja (x, y, ancho en puntos PDF)."""
    _puede_editar_firmas(request, "ubicar una firma")
    try:
        cuerpo = await request.json()
    except Exception:  # noqa: BLE001 - cuerpo que no es JSON
        raise HTTPException(400, "Posición inválida")
    ancho, alto = _medidas_hoja()
    try:
        x = float(cuerpo.get("x"))
        y = float(cuerpo.get("y"))
        ancho_img = float(cuerpo.get("ancho") or 160)
    except (TypeError, ValueError):
        raise HTTPException(400, "Posición inválida")

    with db.sesion() as conn:
        firma = db.obtener_firma(conn, firma_id)
    if not firma:
        raise HTTPException(404, "Esa firma no existe")

    ancho_img = min(max(ancho_img, 40.0), ancho - 2 * 10)
    # la Y es la base de la imagen: se descuenta su alto para que no se salga
    from .cotizacion_pdf import _alto_imagen

    ruta = CARPETA_FIRMAS / str(firma.get("archivo") or "")
    alto_img = _alto_imagen(ruta, ancho_img) if ruta.exists() else 0.0
    x = min(max(x, 4.0), max(ancho - 20, 4.0))
    # se respeta el punto elegido; sólo se evita que se salga de la hoja
    y = min(max(y, 4.0), max(alto - alto_img - 4, 4.0))
    with db.sesion() as conn:
        db.ubicar_firma(conn, firma_id, x, y, ancho_img)
        db.log_evento(conn, "info", f"Firma ubicada: {firma.get('nombre')}",
                      f"x={x:.1f} y={y:.1f} ancho={ancho_img:.1f} pt")
    return JSONResponse({"ok": True, "x": round(x, 1), "y": round(y, 1),
                         "ancho": round(ancho_img, 1)})


@app.post("/firmas/{firma_id}/limpiar")
def firmas_limpiar(request: Request, firma_id: int):
    """Vuelve a procesar una firma subida antes: le quita el fondo y la recorta."""
    _puede_editar_firmas(request)
    from .firmas_imagen import preparar_firma

    with db.sesion() as conn:
        firma = db.obtener_firma(conn, firma_id)
    if not firma:
        raise HTTPException(404, "Esa firma no existe")
    ruta = CARPETA_FIRMAS / str(firma.get("archivo") or "")
    if not ruta.exists():
        return RedirectResponse("/firmas?mensaje=sin-archivo", status_code=303)
    try:
        limpio = preparar_firma(ruta.read_bytes(), recortar=True)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/firmas?mensaje=tipo", status_code=303)

    nuevo = f"{uuid.uuid4().hex}.png"
    (CARPETA_FIRMAS / nuevo).write_bytes(limpio)
    with db.sesion() as conn:
        db.cambiar_archivo_firma(conn, firma_id, nuevo)
        db.log_evento(conn, "info", f"Firma procesada: {firma.get('nombre')}",
                      "fondo transparente y recorte")
    return RedirectResponse("/firmas?mensaje=limpiada", status_code=303)


@app.post("/firmas/{firma_id}/eliminar")
def firmas_eliminar(request: Request, firma_id: int):
    _puede_editar_firmas(request)
    with db.sesion() as conn:
        db.eliminar_firma(conn, firma_id)
    return RedirectResponse("/firmas?mensaje=eliminada", status_code=303)


def _io_imagen(datos: bytes):
    """Abre la imagen para comprobar que es una imagen de verdad."""
    from PIL import Image

    try:
        from io import BytesIO

        return Image.open(BytesIO(datos))
    except Exception:  # noqa: BLE001
        return None


def _cotizacion_visible(usuario, cot) -> bool:
    """admin y gerente ven cualquier cotización; el resto solo la suya."""
    if not cot:
        return False
    if usuario and usuario.ve_todas_las_cotizaciones:
        return True
    return bool(usuario) and (cot.get("creado_por") or "") == usuario.usuario


@app.get("/cotizaciones/{cotizacion_id}.pdf")
def cotizaciones_pdf(cotizacion_id: int, request: Request):
    requiere_modulo(request, "cotizaciones")
    from . import cotizacion_pdf

    with db.sesion() as conn:
        cot = db.obtener_cotizacion(conn, cotizacion_id)
    if not cot:
        raise HTTPException(404, "Esa cotización no existe")
    if not _cotizacion_visible(usuario_actual(request), cot):
        raise HTTPException(403, "No tienes permiso para ver esta cotización")
    pdf = cotizacion_pdf.generar(cot)
    nombre = f"Cotizacion {cot['numero']} {cot.get('cliente_nombre') or ''}".strip()
    nombre = re.sub(r"[^A-Za-z0-9 ._-]", "", nombre)[:80] + ".pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": _descarga(nombre, inline=True),
                             # sin esto el navegador reusa el PDF viejo y parece
                             # que la firma no se movió
                             "Cache-Control": "no-store, must-revalidate"})


@app.get("/cotizaciones/{cotizacion_id}/hoja.png")
def cotizaciones_hoja(cotizacion_id: int, request: Request):
    """La última hoja de esa cotización como imagen, para ubicar la firma."""
    requiere_modulo(request, "cotizaciones")
    from . import cotizacion_pdf, pdfdata

    with db.sesion() as conn:
        cot = db.obtener_cotizacion(conn, cotizacion_id)
    if not cot:
        raise HTTPException(404, "Esa cotización no existe")
    if not _cotizacion_visible(usuario_actual(request), cot):
        raise HTTPException(403, "No tienes permiso para ver esta cotización")
    # sin firma: la hoja tal como quedaría para ubicarla encima
    pdf = cotizacion_pdf.generar({**cot, "firma_imagen": None,
                                  "firma_x": None, "firma_y": None})
    try:
        png = pdfdata.pdf_a_png(pdf, escala=1.5)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"No se pudo dibujar la hoja: {exc}")
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/cotizaciones/{cotizacion_id}/firmar")
def cotizaciones_firmar_form(request: Request, cotizacion_id: int):
    """Pantalla para poner la firma sobre esa cotización y arrastrarla."""
    requiere_modulo(request, "cotizaciones")
    with db.sesion() as conn:
        cot = db.obtener_cotizacion(conn, cotizacion_id)
        firmas = _con_borde(db.lista_firmas(conn))
    if not cot:
        raise HTTPException(404, "Esa cotización no existe")
    if not _cotizacion_visible(usuario_actual(request), cot):
        raise HTTPException(403, "No tienes permiso para ver esta cotización")
    ancho, alto = _medidas_hoja()
    return templates.TemplateResponse(request, "cotizacion_firmar.html", {
        "activo": "cotizaciones", "cotizacion": cot, "firmas": firmas,
        "ancho_hoja": round(ancho, 1), "alto_hoja": round(alto, 1),
        "mensaje": request.query_params.get("mensaje", ""),
    }, headers={"Cache-Control": "no-store"})


@app.post("/cotizaciones/{cotizacion_id}/firmar")
async def cotizaciones_firmar(request: Request, cotizacion_id: int):
    """Guarda la firma elegida y su posición para esa cotización."""
    _puede_editar_firmas(request)
    try:
        cuerpo = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "Datos de la firma inválidos")

    firma_id = cuerpo.get("firma_id")
    try:
        firma_id = int(firma_id) if firma_id else None
    except (TypeError, ValueError):
        raise HTTPException(400, "firma_id inválido")
    ancho_hoja, alto_hoja = _medidas_hoja()
    x = y = ancho_img = None
    if firma_id:
        with db.sesion() as conn:
            firma = db.obtener_firma(conn, firma_id)
        if not firma:
            raise HTTPException(404, "Esa firma no existe")
        try:
            x = float(cuerpo.get("x"))
            y = float(cuerpo.get("y"))
            ancho_img = float(cuerpo.get("ancho") or firma.get("ancho") or 160)
        except (TypeError, ValueError):
            # el navegador no mandó la posición (editor que no cargó): se usa la
            # que ya tiene la firma. Sin posición, se guarda sin ella (no hay
            # coordenadas por defecto) y el PDF no dibuja ninguna imagen.
            ancho_img = float(firma.get("ancho") or 160)
            x = float(firma["x"]) if firma.get("x") is not None else None
            y = float(firma["y"]) if firma.get("y") is not None else None
        ancho_img = min(max(ancho_img, 40.0), ancho_hoja - 20)
        from .cotizacion_pdf import _alto_imagen

        ruta = CARPETA_FIRMAS / str(firma.get("archivo") or "")
        alto_img = _alto_imagen(ruta, ancho_img) if ruta.exists() else 0.0
        if x is not None:
            x = min(max(x, 4.0), max(ancho_hoja - 20, 4.0))
        if y is not None:
            y = min(max(y, 4.0), max(alto_hoja - alto_img - 4, 4.0))

    with db.sesion() as conn:
        cot = db.obtener_cotizacion(conn, cotizacion_id)
        if not cot:
            raise HTTPException(404, "Esa cotización no existe")
        if not _cotizacion_visible(usuario_actual(request), cot):
            raise HTTPException(403, "No tienes permiso para ver esta cotización")
        db.firmar_cotizacion(conn, cotizacion_id, firma_id, x, y, ancho_img)
        if firma_id and x is not None and y is not None:
            detalle = f"No. {cotizacion_id} · x={x:.1f} y={y:.1f} ancho={ancho_img:.1f} pt"
        elif firma_id:
            detalle = f"No. {cotizacion_id} · firma sin posición"
        else:
            detalle = f"No. {cotizacion_id} (se quitó la firma)"
        db.log_evento(conn, "info",
                      "Cotización firmada" if firma_id else "Cotización sin firma",
                      detalle)
    return JSONResponse({"ok": True, "firma_id": firma_id,
                         "x": round(x, 1) if x is not None else None,
                         "y": round(y, 1) if y is not None else None,
                         "ancho": round(ancho_img, 1) if ancho_img else None})


@app.post("/cotizaciones/{cotizacion_id}/nota")
async def cotizaciones_nota(cotizacion_id: int, request: Request):
    """Guarda o cambia la nota interna (solo sistema) de una cotización."""
    requiere_modulo(request, "cotizaciones")
    form = await request.form()
    nota = str(form.get("nota_interna") or "").strip()
    with db.sesion() as conn:
        cot = db.obtener_cotizacion(conn, cotizacion_id)
        if cot is None:
            raise HTTPException(404, "Esa cotización no existe")
        if not _cotizacion_visible(usuario_actual(request), cot):
            raise HTTPException(403, "No tienes permiso para ver esta cotización")
        db.anotar_cotizacion(conn, cotizacion_id, nota)
        db.log_evento(conn, "info", f"Cotización {cot['numero']} anotada",
                      nota[:200] if nota else "sin nota")
    return RedirectResponse("/cotizaciones", status_code=303)


@app.post("/cotizaciones/{cotizacion_id}/eliminar")
def cotizaciones_eliminar(cotizacion_id: int, request: Request):
    requiere_modulo(request, "cotizaciones")
    with db.sesion() as conn:
        cot = db.obtener_cotizacion(conn, cotizacion_id)
        if cot is None:
            raise HTTPException(404, "Esa cotización no existe")
        if not _cotizacion_visible(usuario_actual(request), cot):
            raise HTTPException(403, "No tienes permiso para ver esta cotización")
        db.eliminar_cotizacion(conn, cotizacion_id)
        db.log_evento(conn, "aviso", f"Cotización {cot['numero']} eliminada")
    return RedirectResponse("/cotizaciones?mensaje=eliminada", status_code=303)


def _contexto_reenviar(conn) -> dict:
    """Clientes + sus facturas anteriores para el despliegue del modulo."""
    return {"clientes": db.clientes_con_ultima_factura(conn),
            "historial": db.facturas_reenviables(conn)}


@app.get("/reenviar")
def reenviar_form(request: Request):
    """Modulo Reenviar: elegir clientes y volver a mandar su ultima factura."""
    requiere_editar(request, "reenviar")
    with db.sesion() as conn:
        contexto = _contexto_reenviar(conn)
    return templates.TemplateResponse(request, "reenviar.html", {
        "activo": "reenviar", "resultado": None,
        "chat_configurado": bool(config.TELEGRAM_CHAT_ID), **contexto,
    })


@app.post("/reenviar")
async def reenviar_accion(request: Request,
                          nics: list[str] = Form(default=[]),
                          ids: list[str] = Form(default=[]),
                          todos: str = Form(default="")):
    """Manda otra vez la ultima factura de los clientes elegidos (aunque ya se envio)."""
    requiere_editar(request, "reenviar")
    from . import runner

    if todos == "1" and not ids:
        with db.sesion() as conn:
            nics = [f["nic"] for f in db.clientes_con_ultima_factura(conn) if f["factura_id"]]
    nics = [str(n).strip() for n in nics if str(n).strip()]
    ids = [str(i).strip() for i in ids if str(i).strip()]
    if not nics and not ids:
        with db.sesion() as conn:
            contexto = _contexto_reenviar(conn)
        return templates.TemplateResponse(request, "reenviar.html", {
            "activo": "reenviar", **contexto,
            "resultado": {"enviados": [], "errores": [], "aviso": "No elegiste ningún cliente"},
            "chat_configurado": bool(config.TELEGRAM_CHAT_ID),
        }, status_code=400)

    resultado = runner.reenviar_facturas(nics, ids=ids)
    with db.sesion() as conn:
        contexto = _contexto_reenviar(conn)
    return templates.TemplateResponse(request, "reenviar.html", {
        "activo": "reenviar", "resultado": resultado,
        "chat_configurado": bool(config.TELEGRAM_CHAT_ID), **contexto,
    })


@app.post("/reenviar/correr")
def reenviar_correr(request: Request):
    """La corrida de siempre, lanzada desde el modulo (aparte del reenvio manual)."""
    requiere_editar(request, "reenviar")
    from . import runner

    resultado = runner.corrida(enviar=True)
    with db.sesion() as conn:
        contexto = _contexto_reenviar(conn)
    return templates.TemplateResponse(request, "reenviar.html", {
        "activo": "reenviar",
        "resultado": {"corrida": resultado.como_dict(), "enviados": [], "errores": []},
        "chat_configurado": bool(config.TELEGRAM_CHAT_ID), **contexto,
    })


@app.get("/papelera")
def papelera(request: Request):
    """Clientes eliminados: se guardan 30 dias y despues se borran del todo."""
    requiere_admin(request)
    with db.sesion() as conn:
        db.purgar_papelera(conn)
        filas = db.contratos_papelera(conn)
    return templates.TemplateResponse(request, "papelera.html", {
        "activo": "papelera", "clientes": filas, "dias": db.DIAS_PAPELERA,
        "mensaje": request.query_params.get("mensaje", ""),
    })


@app.post("/clientes/{nic}/restaurar")
def restaurar_cliente(nic: str, request: Request):
    """Saca al cliente de la papelera y lo deja como agregado."""
    requiere_admin(request)
    with db.sesion() as conn:
        fila = conn.execute("SELECT razon_social FROM contratos WHERE nic = ?",
                            (str(nic),)).fetchone()
        if fila is None:
            raise HTTPException(404, "Ese NIC no está en el panel")
        conn.execute("UPDATE contratos SET estado = 'agregado', activo = 1, borrado_at = NULL,"
                     " updated_at = ? WHERE nic = ?", (db.ahora(), str(nic)))
        conn.commit()
        db.log_evento(conn, "info", f"Cliente {nic} restaurado desde la papelera",
                      fila["razon_social"])
    return RedirectResponse("/clientes?restaurado=1", status_code=303)


@app.post("/clientes/{nic}/purgar")
def purgar_cliente(nic: str, request: Request):
    """Borra el cliente para siempre (sin esperar los 30 dias)."""
    requiere_admin(request)
    nic = str(nic).strip()
    with db.sesion() as conn:
        fila = conn.execute("SELECT estado FROM contratos WHERE nic = ?", (nic,)).fetchone()
        if not fila or fila["estado"] != "borrado":
            # un cliente activo no se purga: su historial no debe borrarse
            return RedirectResponse("/papelera?mensaje=no_borrado", status_code=303)
        for tabla in ("facturas", "pendientes", "proyectos"):
            conn.execute(f"DELETE FROM {tabla} WHERE nic = ?", (nic,))
        conn.execute("DELETE FROM contratos WHERE nic = ? AND estado = 'borrado'", (nic,))
        conn.commit()
        db.log_evento(conn, "aviso", f"Cliente {nic} eliminado definitivamente (papelera)")
    return RedirectResponse("/papelera?mensaje=eliminado", status_code=303)


@app.post("/contratos/{nic}/eliminar")
def borrar_contrato(nic: str, request: Request):
    """Elimina el cliente: lo quita de la cuenta del portal y lo marca 'borrado'."""
    requiere_admin(request)
    nic = str(nic).strip()
    with db.sesion() as conn:
        fila = conn.execute("SELECT COALESCE(proveedor, 'edenorte') AS p FROM contratos"
                            " WHERE nic = ?", (nic,)).fetchone()
    proveedor = (fila["p"] if fila else "edenorte") or "edenorte"

    quitado, detalle = False, ""
    if proveedor == "edenorte":
        try:
            from .proveedores import portal_de

            portal = portal_de("edenorte")
            portal.login()
            try:
                quitado = portal.quitar_contrato(nic)
            finally:
                try:
                    portal.cerrar()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001 - el panel igual lo borra
            detalle = str(exc)[:200]

    with db.sesion() as conn:
        db.eliminar_contrato(conn, nic, motivo="eliminado desde el panel")
        _ASOCIADOS_POR_BUSQUEDA.pop(nic, None)
        if quitado:
            db.log_evento(conn, "aviso", f"Contrato {nic} eliminado del panel y de Edenorte")
        elif proveedor != "edenorte":
            db.log_evento(conn, "aviso", f"Contrato {nic} marcado como borrado",
                          f"{proveedor} no permite quitarlo desde el panel")
        else:
            db.log_evento(conn, "error", f"Contrato {nic} marcado como borrado, "
                                         "pero Edenorte no confirmo la eliminacion", detalle)
    volver = "/clientes" if (request and request.query_params.get("volver") == "clientes") else "/"
    return RedirectResponse(volver, status_code=303)


@app.get("/facturas/{factura_id}/pdf")
def ver_pdf(factura_id: int):
    """Sirve el PDF: desde disco o, si ya se borro tras enviarlo, desde Telegram."""
    with db.sesion() as conn:
        fila = conn.execute(
            "SELECT pdf_path, tg_file_id, nic, ref_pago FROM facturas WHERE id = ?",
            (factura_id,)).fetchone()
    if not fila:
        raise HTTPException(404, "Esa factura no está registrada en el panel")

    guardada = fila["pdf_path"] or ""
    if guardada:
        ruta = Path(guardada).resolve()
        # solo se sirven PDFs de la carpeta del proyecto (nada de rutas de fuera)
        if ruta.is_relative_to(config.FACTURAS_DIR.resolve()) and ruta.exists():
            return FileResponse(str(ruta), media_type="application/pdf",
                                headers={"Content-Disposition": _descarga(ruta.name)})

    if fila["tg_file_id"]:
        try:
            contenido = telegram.descargar_archivo(fila["tg_file_id"])
        except telegram.TelegramError as exc:
            raise HTTPException(502, f"No se pudo recuperar el PDF de Telegram: {exc}") from None
        nombre = Path(guardada).name if guardada else f"{fila['nic']} {fila['ref_pago']}.pdf"
        return Response(contenido, media_type="application/pdf",
                        headers={"Content-Disposition": _descarga(nombre, inline=True)})

    # 3) no quedo copia: se intenta bajar del portal en este momento y se sirve
    #    directo al navegador SIN guardarlo (no ocupa espacio en el servidor)
    if fila["ref_pago"]:
        try:
            from .proveedores import portal_de

            with db.sesion() as conn:
                contrato = conn.execute("SELECT proveedor FROM contratos WHERE nic = ?",
                                        (fila["nic"],)).fetchone()
            prov = (contrato["proveedor"] if contrato and contrato["proveedor"] else "edenorte")
            portal = portal_de(prov)
            portal.login()
            try:
                contenido = portal.descargar_pdf(fila["ref_pago"])
            finally:
                try:
                    portal.cerrar()
                except Exception:  # noqa: BLE001 - cerrar nunca debe tapar el error real
                    pass
        except PdfNoDisponible as exc:
            # el portal ya no publica esa factura: no es una caída del sitio
            raise HTTPException(
                404, f"Esa factura todavía no está publicada: {str(exc)[:160]}") from None
        except Exception as exc:  # noqa: BLE001 - portal caido, factura sin archivo, etc.
            raise HTTPException(
                502, f"El portal no entregó el PDF de la factura {fila['ref_pago']} "
                     f"(NIC {fila['nic']}): {str(exc)[:160]}") from None
        nombre = Path(guardada).name if guardada else f"{fila['nic']} {fila['ref_pago']}.pdf"
        return Response(contenido, media_type="application/pdf",
                        headers={"Content-Disposition": _descarga(nombre, inline=True),
                                 "Cache-Control": "no-store"})

    raise HTTPException(
        404, f"El PDF de la factura {fila['ref_pago']} (NIC {fila['nic']}) no está "
             "disponible: no quedó copia en el servidor ni en Telegram.")


# ============================================================ Monitoreo Noor/Weco
# Plantas solares de los clientes, en vivo desde noor.olpess-api.com (app/noor.py).

def _noor_plantas() -> list[dict]:
    """Plantas Noor con caché persistente de 5 min (no re-consultar en cada poll)."""
    from . import cache_noor, noor
    val = cache_noor.get("plantas", 300)
    if val is not None:
        return val
    val = noor.lista_plantas()
    cache_noor.set("plantas", val)
    return val


def _noor_energia(plant_id: int) -> dict:
    """Energía en vivo de una planta (caché persistente 60s).

    `AggPlantEnergy` (el agregado de Noor) devuelve `pvPower: 0` en las familias
    WEXTS aunque el inversor sí esté generando. Cuando llega 0 se cae al `home`
    de los inversores —que suma master + esclavos— para no mostrar 0.00 kW
    mientras la planta produce 6-8 kW.
    """
    from . import cache_noor, noor
    clave = f"energia_{plant_id}"
    val = cache_noor.get(clave, 60)
    if val is not None:
        return val

    val = noor.energia_planta(plant_id)

    # el agregado viene en 0: se pregunta al inversor. Se prueban los kWh de hoy
    # también porque hay equipos que solo reportan potencia en el `home`.
    def _cero(x):
        try:
            return abs(float(x)) < 0.001
        except (TypeError, ValueError):
            return True

    if _cero((val or {}).get("pvPower")):
        try:
            home = _noor_home(plant_id) or {}
            pv = home.get("pvPower")
            if not _cero(pv):
                val = dict(val or {})
                val["pvPower"] = pv
                # los totales del home (Wh) sirven si el agregado no los trae
                if _cero(val.get("pvDayEnergy")) and home.get("pvDayEnergy") is not None:
                    val["pvDayEnergy"] = home.get("pvDayEnergy")
                if _cero(val.get("pvTotalEnergy")) and home.get("pvTotalEnergy") is not None:
                    val["pvTotalEnergy"] = home.get("pvTotalEnergy")
                val["fuente"] = "home"
        except Exception:  # noqa: BLE001 - si falla, se devuelve el agregado
            pass

    cache_noor.set(clave, val)
    return val


def _noor_periodo(serial, query_type: int, fecha: str) -> dict:
    """Resumen de energía de un periodo (caché persistente 5 min).

    `serial` puede ser un serial o una lista de seriales (se suman entre ellos).
    """
    from . import cache_noor, noor
    seriales = [serial] if isinstance(serial, str) else list(serial)
    clave = "periodo_" + "+".join(sorted(seriales)) + f"_{query_type}_{fecha}"
    val = cache_noor.get(clave, 300)
    if val is not None:
        return val
    val = noor.energia_inversor(seriales, query_type, fecha)
    cache_noor.set(clave, val)
    return val


def _noor_diario(serial: str) -> dict:
    hoy = datetime.now().strftime("%Y-%m-%d")
    return _noor_periodo(serial, 1, f"{hoy}/{hoy}")


def _fecha_periodo(periodo: str) -> tuple[int, str]:
    """(queryType, fecha) para today/week/month/year."""
    import calendar
    hoy = datetime.now()
    if periodo == "week":
        inicio = hoy - timedelta(days=6)
        return 2, f"{inicio:%Y-%m-%d}/{hoy:%Y-%m-%d}"
    if periodo == "month":
        ultimo = calendar.monthrange(hoy.year, hoy.month)[1]
        return 3, f"{hoy:%Y-%m}-01/{hoy:%Y-%m}-{ultimo:02d}"
    if periodo == "year":
        return 4, f"{hoy:%Y}-01-01/{hoy:%Y}-12-31"
    return 1, f"{hoy:%Y-%m-%d}/{hoy:%Y-%m-%d}"


def _valores_vivo(home: dict) -> dict:
    """Extrae las potencias en kW homogeneizadas.

    La app Noor pinta `originValueMap` (lectura instantánea del medidor), NO los
    campos `pvPower`/`gridPower`/`batPower`, que son promedios del periodo y en
    los `WEXTS` vienen desfasados (medido: pvPower 1.74 vs PV 2.23; y de paso
    incluye los paneles que el inversor no ve). Además `originValueMap` trae el
    signo contrario en GRID y BATTERY:
      GRID     + importa de red   /  - exporta   (gridPower es al revés)
      BATTERY  + descarga         /  - carga     (batPower es al revés)
    Si el equipo no publica `originValueMap` (WK), se usan los campos normales.
    """
    ov = home.get("originValueMap") or {}

    def _n(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    if ov:
        pv = _n(ov.get("PV"))
        red = _n(ov.get("GRID"))
        bat = _n(ov.get("BATTERY"))
        # se invierte el signo para mantener la convención del panel:
        # red + exporta / -, batería + carga / -
        return {
            "pvPower": pv,
            "loadPower": _n(ov.get("LOAD")),
            "gridPower": (-red if red is not None else None),
            "batPower": (-bat if bat is not None else None),
            "origen": "originValueMap",
        }
    return {
        "pvPower": _n(home.get("pvPower")),
        "loadPower": _n(home.get("loadPower")),
        "gridPower": _n(home.get("gridPower")),
        "batPower": _n(home.get("batPower")),
        "origen": "campos",
    }


def _clima_planta(pinfo: dict) -> dict | None:
    """Clima actual de la planta, usando sus coordenadas (caché 10 min)."""
    from . import cache_noor, clima as _clima
    lat = pinfo.get("latitude")
    lon = pinfo.get("longitude")
    if lat is None or lon is None:
        return None
    try:
        clave = f"clima_{round(float(lat), 3)}_{round(float(lon), 3)}"
    except (TypeError, ValueError):
        return None
    guardado = cache_noor.get(clave, 600)
    if guardado is not None:
        return guardado
    dato = _clima.clima(lat, lon)
    if dato:
        cache_noor.set(clave, dato)
    return dato


def _noor_home(plant_id: int) -> dict:
    """Pantalla de inicio consolidada de la planta, con caché corto.

    Una planta puede tener VARIOS inversores (master + slave 1, 2, 3) o varios
    medidores. La potencia del cliente es la SUMA de todos: leer solo el primero
    deja el flujo a la mitad (medido en una planta de 2 medidores: 1.64 kW
    cuando el total real era 2.80 kW).

    Se consulta cada equipo y se suma `originValueMap` (o los campos normales si
    el equipo no lo publica). El resultado se devuelve con la MISMA forma que la
    respuesta de un equipo individual, para que el resto del panel no cambie.
    """
    from . import cache_noor, noor
    from concurrent.futures import ThreadPoolExecutor
    clave = f"home_{plant_id}"
    # 15 s: la app Noor refresca cada ~15 s; con 60 s el panel iba un minuto
    # por detrás y los valores "no concordaban" con lo que veía el usuario
    val = cache_noor.get(clave, 15)
    if val is not None:
        return val

    # Al caducar se BORRA la entrada antes de volver a pedir a Noor: si la
    # consulta falla a medias, no se queda un valor viejo indefinidamente.
    cache_noor.eliminar(clave)

    disp = noor.dispositivos_planta(plant_id)
    candidatos: list[tuple[str, object]] = []
    for d in disp:
        sn = d.get("deviceSn") or d.get("dataLoggerSn") or ""
        if not sn:
            continue
        candidatos.append((sn, d.get("dtc") or ""))
    # WK primero (inversores Mgrn), luego el resto
    candidatos.sort(key=lambda x: (0 if str(x[0]).upper().startswith("WK") else 1))

    def _uno(item):
        sn, dtc = item
        try:
            return noor.home_planta(sn, dtc) or {}
        except Exception:  # noqa: BLE001 - un equipo caído no tira la planta
            return {}

    # consulta en paralelo: con 3-4 inversores en serie el detalle tardaba segundos
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(candidatos) or 1))) as ex:
        homes = list(ex.map(_uno, candidatos)) if candidatos else []

    # sólo cuentan los equipos que reportan algún dato de flujo
    utiles = [h for h in homes
              if h and (h.get("originValueMap")
                        or any(isinstance(h.get(k), (int, float))
                               for k in ("pvPower", "loadPower", "gridPower", "batPower")))]

    # --- señal PV: más de una medición de generación = más de un equipo ---
    # Un inversor reporta UNA sola lectura PV en su `originDeviceDataList`. Si en
    # la planta aparecen varias lecturas PV distintas, hay varios equipos
    # midiendo (master + esclavos), aunque el árbol de dispositivos los liste mal
    # o no los liste. VERIFICADO en las 51 plantas de la cuenta: las 7 con más de
    # un equipo devuelven varias lecturas PV y las 44 restantes solo una.
    def _num_pv(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    mediciones_pv: list[float] = []
    for h in homes:
        for d in (h.get("originDeviceDataList") or []):
            v = _num_pv((d.get("data") or {}).get("PV"))
            if v is not None:
                mediciones_pv.append(v)

    # --- respaldo por paralelo declarado ---
    # `parallelTotal` dice cuántos equipos tiene el sistema en paralelo según el
    # propio equipo. Puede venir 0 aunque HAYA esclavos (verificado en una planta
    # con maestro + 1 esclavo), y puede venir >0 si el árbol de dispositivos no
    # listó algún esclavo. Se usa como señal ADICIONAL, nunca como única fuente.
    try:
        parallel = max(int(h.get("parallelTotal") or 0) for h in homes) if homes else 0
    except (TypeError, ValueError):
        parallel = 0
    equipos_pv = len(mediciones_pv) if mediciones_pv else 1
    esperados = max(len(utiles), parallel, equipos_pv)
    if esperados > len(utiles):
        # hay equipos declarados o midiendo PV que no aparecieron en el árbol:
        # se avisa en la respuesta en vez de sumar a ciegas
        faltan = esperados - len(utiles)

    if not utiles:
        val = next((h for h in homes if h), {})
        cache_noor.set(clave, val)
        return val

    base = dict(utiles[0])          # modo, sistema, estado y totales del primero
    if len(utiles) == 1:
        base["equipos"] = 1
        try:
            base["equiposDeclarados"] = max(
                int(h.get("parallelTotal") or 0) for h in homes) or 1
        except (TypeError, ValueError):
            base["equiposDeclarados"] = 1
        cache_noor.set(clave, base)
        return base

    # --- suma de potencias de todos los equipos ---
    def _n(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    suma = {"PV": 0.0, "LOAD": 0.0, "GRID": 0.0, "BATTERY": 0.0, "GENERATOR": 0.0, "EV": 0.0}
    suma_campos = {"pvPower": 0.0, "loadPower": 0.0, "gridPower": 0.0, "batPower": 0.0}
    alguna = {k: False for k in suma}
    alguna_campo = {k: False for k in suma_campos}
    soc, voltaje = None, None

    for h in utiles:
        ov = h.get("originValueMap") or {}
        for k in suma:
            v = _n(ov.get(k))
            if v is not None:
                suma[k] += v
                alguna[k] = True
        for k in suma_campos:
            v = _n(h.get(k))
            if v is not None:
                suma_campos[k] += v
                alguna_campo[k] = True
        # SOC/voltaje: el más bajo de las baterías es el más representativo
        s = _n(h.get("batSoc") if h.get("batSoc") is not None else h.get("soc"))
        if s is not None:
            soc = s if soc is None else min(soc, s)
        vt = _n(h.get("batVoltage") or h.get("batteryVoltage"))
        if vt is not None:
            voltaje = vt if voltaje is None else min(voltaje, vt)

    if any(alguna.values()):
        base["originValueMap"] = {k: (round(v, 3) if alguna[k] else None)
                                  for k, v in suma.items()}
    for k in suma_campos:
        if alguna_campo[k]:
            base[k] = round(suma_campos[k], 3)
    if soc is not None:
        base["batSoc"] = soc
    if voltaje is not None:
        base["batVoltage"] = voltaje
    base["equipos"] = len(utiles)     # nº de equipos sumados (para mostrarlo)
    base["equiposDeclarados"] = esperados   # lo que dice parallelTotal
    if esperados > len(utiles):
        base["equiposFaltan"] = esperados - len(utiles)
    cache_noor.set(clave, base)
    return base


def _noor_dispositivos(plant_id: int) -> list[dict]:
    """Dispositivos de una planta (caché persistente 5 min)."""
    from . import cache_noor, noor
    clave = f"dispositivos_{plant_id}"
    val = cache_noor.get(clave, 300)
    if val is not None:
        return val
    val = noor.dispositivos_planta(plant_id)
    cache_noor.set(clave, val)
    return val


def _noor_alarmas(plant_id: int) -> list[dict]:
    """Alarmas de una planta (caché persistente 5 min)."""
    from . import cache_noor, noor
    clave = f"alarmas_{plant_id}"
    val = cache_noor.get(clave, 300)
    if val is not None:
        return val
    val = noor.alarmas_planta(plant_id)
    cache_noor.set(clave, val)
    return val


def _noor_firmware(plant_id: int, sn: str) -> list[dict]:
    """Logs de firmware de un equipo (caché persistente 5 min)."""
    from . import cache_noor, noor
    clave = f"firmware_{plant_id}_{sn}"
    val = cache_noor.get(clave, 300)
    if val is not None:
        return val
    val = noor.logs_firmware(plant_id, sn)[:3]
    cache_noor.set(clave, val)
    return val


def _noor_firmware_completo(plant_id: int, sn: str) -> list[dict]:
    """Historial completo de firmware de un serial (caché 5 min).

    Cada registro de Noor es {serialNumber, module, version, status, time}:
    `status` 1 = actualización completada, 0 = fallida. Se consulta por el
    serial del inversor (módulos DSP/ARM/CSB/SDSP/MDSP/BMS) y por el del
    datalogger (módulo DataLogger): son registros distintos.
    """
    from . import cache_noor, noor
    clave = f"firmware_full_{plant_id}_{sn}"
    val = cache_noor.get(clave, 300)
    if val is not None:
        return val
    val = noor.logs_firmware(plant_id, sn)
    cache_noor.set(clave, val)
    return val


def _resumen_firmware(logs: list[dict]) -> dict:
    """Separa lo INSTALADO de lo que quedó SIN COMPLETAR, a partir de los logs.

    - instaladas: por módulo, la versión del último log con status 1.
    - fallidas: por módulo, un intento con status 0 POSTERIOR al último éxito
      (o sin ningún éxito) de ese módulo. Es el único «pendiente» que Noor
      permite saber: la API no expone versiones disponibles para instalar.
    """
    por_modulo: dict[str, list[dict]] = {}
    for r in logs or []:
        por_modulo.setdefault(str(r.get("module") or "—"), []).append(r)
    instaladas, fallidas = [], []
    for modulo, regs in por_modulo.items():
        regs = sorted(regs, key=lambda r: str(r.get("time") or ""), reverse=True)
        ok = next((r for r in regs if r.get("status") == 1), None)
        if ok:
            instaladas.append({"modulo": modulo, "version": ok.get("version"),
                               "fecha": ok.get("time")})
        corte = ok.get("time") if ok else ""
        for r in regs:
            if r.get("status") == 0 and str(r.get("time") or "") > str(corte or ""):
                fallidas.append({"modulo": modulo, "version": r.get("version"),
                                 "fecha": r.get("time")})
                break
    orden = {"DataLogger": 9}
    instaladas.sort(key=lambda m: (orden.get(m["modulo"], 0), m["modulo"]))
    return {"instaladas": instaladas, "fallidas": fallidas}


def _historial_planta(serial: str, inicio: str, fin: str):
    """Historial de potencia: SQLite local (rápido, la captura lo guarda SIEMPRE)
    con fallback a Postgres (espejo compartido)."""
    import sqlite3
    from pathlib import Path
    local = Path(__file__).resolve().parent.parent / "data" / "historial_local.db"
    try:
        con = sqlite3.connect(str(local))
        con.row_factory = sqlite3.Row
        filas = db.historial_planta(con, serial, inicio, fin)
        con.close()
        if filas:
            return filas
    except Exception:  # noqa: BLE001
        pass
    try:
        with db.sesion() as conn:
            return db.historial_planta(conn, serial, inicio, fin)
    except Exception:  # noqa: BLE001
        return []


def _vinculos(conn) -> dict:
    """{noor_plant_id: (nic, nombre)} para saber qué plantas ya están vinculadas."""
    filas = conn.execute(
        "SELECT nic, razon_social, nombre_normalizado, noor_plant_id "
        "FROM contratos WHERE noor_plant_id IS NOT NULL").fetchall()
    salida = {}
    for f in filas:
        nombre = f["nombre_normalizado"] or f["razon_social"] or f["nic"]
        salida[f["noor_plant_id"]] = (f["nic"], nombre)
    return salida


@app.get("/monitoreo")
def monitoreo_page(request: Request):
    requiere_modulo(request, "monitoreo")
    # sin esta cabecera el navegador guarda el HTML y sigue mostrando la
    # version anterior aunque el servidor ya este actualizado
    return templates.TemplateResponse(request, "monitoreo.html", {"activo": "monitoreo"},
                                      headers={"Cache-Control": "no-store, must-revalidate"})


def _deye_listado(vinculos: dict) -> list[dict]:
    """Plantas de Deye Cloud con el mismo formato que las de Noor/Livoltek."""
    try:
        from . import deye
        plantas = deye.lista_plantas()
    except Exception:  # noqa: BLE001 - portal caido: el listado sigue
        return []
    salida = []
    for p in plantas:
        sid = p.get("id")
        if sid is None:          # sin id no se puede abrir el detalle
            continue
        vin = vinculos.get(f"dy{sid}") or (None, None)
        # consumo y SOC salen del flujo en vivo; si el portal no responde
        # para esta planta se deja en None y la tarjeta muestra "sin dato"
        try:
            flujo = deye.flujo_energia(sid) or {}
        except Exception:  # noqa: BLE001
            flujo = {}
        consumo_kwh = flujo.get("consumo_kwh")
        if consumo_kwh is None:
            consumo_kwh = p.get("consumo_dia_kwh")
        salida.append({
            "id": f"dy{sid}",
            "site_id": sid,
            "nombre": p["nombre"],
            "capacidad": p["capacidad_kwp"],
            "direccion": p.get("direccion") or "",
            "sistema": p.get("tipo"),
            "estado_txt": p.get("estado"),
            "pvPower": flujo.get("solar_kw") or p.get("pvPower") or 0.0,
            "consumoDia": consumo_kwh,
            # el front divide entre 1000 (Noor da Wh): se entrega en Wh
            "pvDayEnergy": (round(p["dia_kwh"] * 1000, 1)
                            if p.get("dia_kwh") is not None else None),
            "pvTotalEnergy": (round(p["total_mwh"] * 1000, 1)
                              if p.get("total_mwh") is not None else None),
            "latitud": None, "longitud": None,
            "vinculado": vin[0] is not None,
            "nic": vin[0],
            "contrato_nombre": vin[1],
            "soc": flujo.get("soc"),
            "bateria_kw": flujo.get("bateria_kw"),
            "autoconsumo_pct": flujo.get("autoconsumo_pct"),
            "clima": None,
            "proveedor": "deye",
            "origen": "deye",
        })
    return salida


def _solarman_listado(vinculos: dict) -> list[dict]:
    """Plantas de Solarman (las dos organizaciones) en el formato del panel."""
    try:
        from . import solarman
        plantas = solarman.lista_plantas()
    except Exception:  # noqa: BLE001 - portal caido: el listado sigue
        return []
    salida = []
    for p in plantas:
        sid = p.get("id")
        if sid is None:
            continue
        vin = vinculos.get(f"sl{sid}") or (None, None)
        dia = p.get("dia_kwh")
        salida.append({
            "id": f"sl{sid}",
            "site_id": sid,
            "org": p.get("org"),
            # Solarman tiene dos carteras: se etiquetan por separado
            "proveedor": ("canadian" if p.get("org") == "cs" else "deyepv"),
            "nombre": p.get("nombre"),
            "capacidad": p.get("capacidad_kwp"),
            "direccion": p.get("direccion") or "",
            "sistema": p.get("tipo"),
            "estado_txt": p.get("estado"),
            "pvPower": p.get("pvPower") or 0.0,
            "consumoDia": None,     # Solarman no reporta consumo
            # el front divide entre 1000: se entrega en Wh como Noor
            "pvDayEnergy": round(dia * 1000, 1) if dia is not None else None,
            "pvTotalEnergy": (round(p["total_mwh"] * 1000, 1)
                              if p.get("total_mwh") is not None else None),
            "latitud": None, "longitud": None,
            "vinculado": vin[0] is not None,
            "nic": vin[0],
            "contrato_nombre": vin[1],
            "soc": None,
            "clima": None,
            "origen": "solarman",
        })
    return salida


def _livoltek_listado(vinculos: dict) -> list[dict]:
    """Plantas de Livoltek con el MISMO formato que las de Noor.

    Se mezclan en el listado del monitoreo y se distinguen por `proveedor`.
    Los datos en vivo salen de `queryPowerFlow`; si el portal no responde la
    planta igual aparece (con los valores en None) para no perder el vinculo.
    """
    from . import livoltek
    try:
        with db.sesion() as conn:
            filas = db.plantas_livoltek(conn)
    except Exception:  # noqa: BLE001 - sin tabla todavia
        return []
    # UNA sola llamada al portal para los acumulados de todas las plantas
    try:
        sitios = {int(s.get("id", -1)): s for s in livoltek.lista_sites()}
    except Exception:  # noqa: BLE001 - portal caido: se sigue sin acumulados
        sitios = {}

    salida = []
    for f in filas:
        if not f.get("activo"):
            continue
        sid = int(f["site_id"])
        flujo, soc = {}, None
        try:
            flujo = livoltek.flujo_energia(sid)
            soc = _num(flujo.get("batterySOC"))
        except Exception:  # noqa: BLE001 - una planta caida no tira el listado
            flujo = {}
        # el listado del portal (findAllNew) ya trae los acumulados del site
        site = sitios.get(sid) or {}
        nic = f.get("contrato_nic")
        salida.append({
            "id": f"lv{sid}",              # prefijo: no colisiona con los ids de Noor
            "site_id": sid,
            "nombre": f.get("nombre") or f"Planta {sid}",
            "pvPower": _num(flujo.get("pvPower")),
            "loadPower": _num(flujo.get("loadPower")),
            "consumoDia": None,            # se calcula en el detalle
            "tipoInversor": None,
            # el front divide entre 1000 -> se entrega en Wh como Noor
            "pvDayEnergy": (round(float(site["todayPowerGeneration"]) * 1000, 1)
                            if site.get("todayPowerGeneration") is not None else None),
            # pvTotalEnergy va en kWh (la vista NO lo divide); pvDayEnergy en Wh
            "pvTotalEnergy": (round(float(site["totalPowerGeneration"]), 2)
                              if site.get("totalPowerGeneration") is not None else None),
            "latitud": None, "longitud": None,
            "direccion": f.get("direccion") or "",
            "instalacion": "",
            "vinculado": nic is not None,
            "nic": nic,
            "contrato_nombre": f.get("cliente") or None,
            "soc": soc,
            "clima": None,
            "capacidad": f.get("capacidad_kwp"),
            "proveedor": "livoltek",       # etiqueta del listado
            "origen": "livoltek",
        })
    return salida


@app.get("/api/monitoreo/plantas")
def api_monitoreo_plantas(request: Request, refrescar: int = 0) -> JSONResponse:
    """Todas las plantas Noor (aunque no estén vinculadas a un contrato).

    La respuesta completa se guarda en `cache_noor` para que volver al módulo
    muestre el listado al instante en vez de quedarse en «Conectando…». El
    cliente recibe primero lo cacheado y luego pide `?refrescar=1` para
    actualizar en segundo plano.
    """
    requiere_modulo(request, "monitoreo")

    from . import cache_noor
    CLAVE_LISTA = "plantas_lista"
    # el listado se considera bueno 10 min (las potencias del listado ya se
    # refrescan con el sondeo en vivo de cada planta)
    if not refrescar:
        guardado = cache_noor.get(CLAVE_LISTA, 600)
        if guardado is not None:
            return JSONResponse({"plantas": guardado, "cache": True}, headers={"Cache-Control": "no-store"})

    try:
        with db.sesion() as conn:
            vinculos = _vinculos(conn)
        plantas = _noor_plantas()
        def _energia_segura(pid):
            try:
                return _noor_energia(pid)
            except Exception:  # noqa: BLE001 - una planta caída no tira la lista
                return {}

        def _tipo_y_consumo(p):
            """('nuevo' si hay WK, 'viejo' si no; consumo del día en kWh; SOC %)."""
            pid = p.get("id")
            try:
                disp = _noor_dispositivos(pid)
                seriales = [d.get("deviceSn") or d.get("dataLoggerSn") or "" for d in disp]
                seriales = [s for s in seriales if s]
                tipo = "nuevo" if any(s.upper().startswith("WK") for s in seriales) else "viejo"
                if not seriales:
                    return tipo, None, None
                # SOC de la batería: se lee del `home` de cada equipo y se toma
                # el mayor de los que reporten (el master suele traerlo)
                soc = None
                try:
                    from . import noor as _noor
                    for d in disp[:3]:
                        try:
                            _sn = d.get("deviceSn")
                            if not _sn:
                                continue
                            h = _noor.home_planta(str(_sn), d.get("dtc")) or {}
                            v = h.get("batterySoc")
                            if v is None:
                                v = h.get("batSoc")
                            if v is not None:
                                v = float(v)
                                if soc is None or v > soc:
                                    soc = v
                        except Exception:  # noqa: BLE001
                            pass
                except Exception:  # noqa: BLE001
                    pass
                hoy = datetime.now().strftime("%Y-%m-%d")
                data = _noor_periodo(seriales, 1, f"{hoy}/{hoy}")
                v = data.get("loadElectrical")
                return tipo, (round(v, 2) if isinstance(v, (int, float)) else None), soc
            except Exception:  # noqa: BLE001
                return None, None, None

        def _clima_seguro(p):
            """Clima actual en las coordenadas de la planta (None si no hay)."""
            try:
                from .clima import clima
                return clima(_num(p.get("latitude")), _num(p.get("longitude")))
            except Exception:  # noqa: BLE001
                return None

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=12) as ex:
            energias = list(ex.map(_energia_segura, [p.get("id") for p in plantas]))
        with ThreadPoolExecutor(max_workers=8) as ex:
            tipos = list(ex.map(_tipo_y_consumo, plantas))
        with ThreadPoolExecutor(max_workers=10) as ex:
            climas = list(ex.map(_clima_seguro, plantas))
        salida = []
        for p, e, tc, cl in zip(plantas, energias, tipos, climas):
            pid = p.get("id")
            nic, cnombre = vinculos.get(pid, (None, None))
            tipo, consumo_dia, soc = tc
            salida.append({
                "id": pid,
                "nombre": p.get("plantName") or f"Planta {pid}",
                "pvPower": e.get("pvPower"),
                "loadPower": e.get("loadPower"),
                "consumoDia": consumo_dia,
                "tipoInversor": tipo,
                "pvDayEnergy": e.get("pvDayEnergy"),
                "pvTotalEnergy": e.get("pvTotalEnergy"),
                "latitud": _num(p.get("latitude")), "longitud": _num(p.get("longitude")),
                "direccion": p.get("address") or "",
                "instalacion": p.get("installationData") or "",
                "vinculado": nic is not None,
                "nic": nic,
                "contrato_nombre": cnombre,
                "soc": soc,
                "clima": cl,
                "proveedor": "weco",      # etiqueta del listado
                "origen": "noor",
            })
        salida.extend(_livoltek_listado(vinculos))
        salida.extend(_deye_listado(vinculos))
        salida.extend(_solarman_listado(vinculos))
        salida.extend(_csi_listado())
        salida.extend(_solis_listado())
        cache_noor.set(CLAVE_LISTA, salida)
        return JSONResponse({"plantas": salida, "cache": False}, headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001 - API Noor caída
        # si Noor falla pero hay caché, se sirve lo último bueno
        viejo = cache_noor.get(CLAVE_LISTA, 86400)
        if viejo is not None:
            return JSONResponse({"plantas": viejo, "cache": True, "aviso": str(exc)}, headers={"Cache-Control": "no-store"})
        return JSONResponse({"error": str(exc)}, status_code=502)


def _solis_listado() -> list[dict]:
    """Anexa las plantas de SolisCloud. Sin credenciales devuelve []."""
    try:
        from . import solis
        return solis.lista_plantas() if solis.disponible() else []
    except Exception:  # noqa: BLE001 - API caida: el listado sigue
        return []


def _csi_listado() -> list[dict]:
    """Anexa las plantas de CSI Solar (Canadian Solar SmartEnergy)."""
    try:
        from . import csisolar
        return csisolar.lista_plantas()
    except Exception:  # noqa: BLE001 - portal caido: el listado sigue
        return []


def _detalle_solis(plant_ref: str) -> JSONResponse:
    """Ficha de una planta SolisCloud con la forma anidada del resto."""
    from . import solis
    try:
        plantas = solis.lista_plantas()
    except solis.SolisError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    p = next((x for x in plantas if x["id"] == plant_ref), None)
    if p is None:
        return JSONResponse({"error": "Planta no encontrada"}, status_code=404)

    try:
        serie = solis.serie_dia(plant_ref)
    except Exception:  # noqa: BLE001
        serie = []
    try:
        extra = solis.detalle_planta(plant_ref) or {}
    except Exception:  # noqa: BLE001
        extra = {}

    ultimo = serie[-1] if serie else {}

    # misma integracion que CSI: los puntos vienen en kW cada 5 min
    def _kwh(clave):
        vals = [x[clave] for x in serie if x.get(clave) is not None]
        if len(vals) < 2:
            return None
        return round(sum(vals) / 12.0, 2)

    kwh_solar = _kwh("pvPower")
    kwh_consumo = _kwh("consumoPower")

    # solo se ofrecen las series que de verdad traen datos
    campos = []
    for clave, nombre, color in (
        ("pvPower", "Generación solar", "#EA580C"),
        ("consumoPower", "Consumo", "#2563EB"),
        ("redPower", "Red", "#7C3AED"),
        ("bateriaPower", "Batería", "#059669"),
    ):
        if any(x.get(clave) is not None for x in serie):
            campos.append({"campo": clave, "nombre": nombre,
                           "unidad": "kW", "color": color})

    soc = ultimo.get("soc")
    if soc is None:
        soc = next((x.get("soc") for x in reversed(serie) if x.get("soc") is not None), None)

    return JSONResponse({
        "planta": {
            "id": p["id"],
            "nombre": p["nombre"],
            "proveedor": "solis",
            "capacidad": p["capacidad"],
            "direccion": extra.get("address") or p["direccion"],
            "latitud": _num_o(extra.get("latitude"), p.get("lat")),
            "longitud": _num_o(extra.get("longitude"), p.get("lon")),
            "vinculado": False,
            "nic": None,
            "contrato_nombre": None,
            "sin_medidor": not any(x.get("redPower") is not None for x in serie),
            "soc": round(float(soc), 1) if soc is not None else None,
        },
        "home": {
            "modo": str(extra.get("gridType") or "On-Grid"),
            "sistema": "Solis",
            "estado": "en línea" if p.get("estado") == "en_linea" else "desconectado",
            "equipos": int(_num_o(extra.get("inverterNum"), 1) or 1),
            "potencia_red": ultimo.get("redPower"),
            "potencia_bateria": ultimo.get("bateriaPower"),
            "soc": round(float(soc), 1) if soc is not None else None,
        },
        # el front divide pvDayEnergy entre 1000 -> se manda en Wh
        "energia": {
            "pvPower": ultimo.get("pvPower"),
            "loadPower": ultimo.get("consumoPower"),
            "pvDayEnergy": float(p.get("energia_hoy") or 0) * 1000,
            "pvTotalEnergy": p.get("energia_total"),
        },
        "alarmas": [],
        "dispositivos": [],
        "flujo": {
            "solar": {"w": ultimo.get("pvPower"),
                      "kwh": p.get("energia_hoy") or kwh_solar},
            "consumo": {"w": ultimo.get("consumoPower"), "kwh": kwh_consumo},
            "red": ({"w": ultimo.get("redPower"), "kwh": _kwh("redPower")}
                    if ultimo.get("redPower") is not None else None),
            "bateria": ({"w": ultimo.get("bateriaPower"),
                         "kwh": _kwh("bateriaPower"), "soc": soc}
                        if ultimo.get("bateriaPower") is not None else None),
        },
        "campos_curva": campos,
        "es_solo_generacion": bool(campos) and len(campos) == 1,
    })


def _num_o(*vals):
    """Primer valor convertible a numero (recorre en orden)."""
    for v in vals:
        try:
            if v is None or v == "":
                continue
            f = float(v)
            if f == f:
                return f
        except (TypeError, ValueError):
            continue
    return None


def _detalle_csi(plant_ref: str) -> JSONResponse:
    """Ficha de una planta CSI con la MISMA forma anidada que las demas.

    El front lee `d.planta.nombre` y `d.home`, no campos planos. Esta
    cartera son inversores sin medidor: solo solar y consumo.
    """
    from . import csisolar
    try:
        plantas = csisolar.lista_plantas()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)
    p = next((x for x in plantas if x["id"] == plant_ref), None)
    if p is None:
        return JSONResponse({"error": "Planta no encontrada"}, status_code=404)

    try:
        serie = csisolar.serie_dia(plant_ref)
    except Exception:  # noqa: BLE001
        serie = []
    try:
        extra = csisolar.detalle_planta(plant_ref)
    except Exception:  # noqa: BLE001
        extra = {}

    ultimo = serie[-1] if serie else {}
    en_linea = p.get("estado") == "en_linea"

    # El portal no expone el kWh de consumo: se integra la curva.
    # OJO: la API de CSI entrega las potencias ya en kW (no en W como
    # Solarman), y cada punto es a 5 min -> 1 punto = 1/12 de hora.
    def _kwh(clave):
        vals = [x[clave] for x in serie if x.get(clave) is not None]
        if len(vals) < 2:
            return None
        return round(sum(vals) / 12.0, 2)

    kwh_solar = _kwh("pvPower")
    kwh_consumo = _kwh("consumoPower")
    campos = []
    if any(x.get("pvPower") is not None for x in serie):
        campos.append({"campo": "pvPower", "nombre": "Generación solar",
                       "unidad": "kW", "color": "#EA580C"})
    if any(x.get("consumoPower") is not None for x in serie):
        campos.append({"campo": "consumoPower", "nombre": "Consumo",
                       "unidad": "kW", "color": "#2563EB"})

    return JSONResponse({
        "planta": {
            "id": p["id"],
            "nombre": p["nombre"],
            "proveedor": "csi",
            "capacidad": p["capacidad"],
            "direccion": extra.get("direccion") or p["direccion"],
            "latitud": extra.get("lat", p.get("lat")),
            "longitud": extra.get("lon", p.get("lon")),
            "vinculado": False,
            "nic": None,
            "contrato_nombre": None,
            "sin_medidor": True,
            # CSI no expone SOC en su API
            "soc": None,
        },
        # el front lee potencia_red / potencia_bateria / soc de `home`
        # (pintarFlujo), no del bloque flujo: sin esto el diagrama sale vacio
        "home": {
            "modo": "On-Grid",
            "sistema": "CSI Solar",
            "estado": "en línea" if en_linea else "desconectado",
            "equipos": 1,
            "potencia_red": ultimo.get("redPower"),
            "potencia_bateria": ultimo.get("bateriaPower"),
            "soc": None,   # CSI no expone SOC en su API
        },
        # el front divide pvDayEnergy entre 1000 -> se manda en Wh
        "energia": {
            "pvPower": ultimo.get("pvPower"),
            "loadPower": ultimo.get("consumoPower"),
            "pvDayEnergy": (float(p.get("energia_hoy") or 0) * 1000),
            "pvTotalEnergy": p.get("energia_total"),
        },
        "alarmas": [],
        "dispositivos": [],
        "flujo": {
            # el solar usa el acumulado oficial del portal; el consumo se
            # integra porque CSI no lo publica como total del dia
            "solar": {"w": ultimo.get("pvPower"), "kwh": p.get("energia_hoy") or kwh_solar},
            "consumo": {"w": ultimo.get("consumoPower"), "kwh": kwh_consumo},
            "red": None,
            "bateria": None,
        },
        "campos_curva": campos,
        "es_solo_generacion": bool(campos) and len(campos) == 1,
    })


def _detalle_livoltek(site_id_txt: str, request: Request) -> JSONResponse:
    """Detalle de una planta Livoltek, con el MISMO formato que las de Noor.

    Livoltek entrega la curva real en puntos de 5 min, así que `series` viene
    completa (Noor no la daba y había que estimarla).
    """
    from . import livoltek
    try:
        site_id = int(site_id_txt)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    try:
        with db.sesion() as conn:
            fila = next((f for f in db.plantas_livoltek(conn)
                         if int(f["site_id"]) == site_id), None)
        if fila is None:
            return JSONResponse({"error": "Planta no encontrada"}, status_code=404)
        flujo = livoltek.flujo_energia(site_id)
        inversores = livoltek.inversores(site_id)
        series = livoltek.serie(site_id, ["PV Power", "Load Power", "Grid Power"])
        reparto = livoltek.reparto_dia(site_id)
        try:
            site = next((s for s in livoltek.lista_sites()
                         if int(s.get("id", -1)) == site_id), {})
        except Exception:  # noqa: BLE001 - sin acumulados, el detalle sigue
            site = {}
    except Exception as exc:  # noqa: BLE001 - portal caído
        return JSONResponse({"error": str(exc)}, status_code=502)

    def _f(clave):
        return _num(flujo.get(clave))

    return JSONResponse({
        "planta": {"id": f"lv{site_id}", "site_id": site_id,
                   "nombre": fila.get("nombre") or f"Planta {site_id}",
                   "direccion": fila.get("direccion") or "",
                   "latitud": None, "longitud": None,
                   "capacidad": fila.get("capacidad_kwp"),
                   "sistema": fila.get("sistema"),
                   "proveedor": "livoltek",
                   "vinculado": fila.get("contrato_nic") is not None,
                   "nic": fila.get("contrato_nic"),
                   "contrato_nombre": fila.get("cliente")},
        "energia": {"pvPower": _f("pvPower"),
                    "loadPower": _f("loadPower"),
                    "gridPower": _f("gridActivePower"),
                    "batPower": _f("batteryPower"),
                    # el listado del portal YA trae los acumulados; antes el
                    # detalle los dejaba en None y la ficha mostraba "—"
                    "pvDayEnergy": (round(float(site["todayPowerGeneration"]) * 1000, 1)
                                    if site.get("todayPowerGeneration") is not None else None),
                    "pvTotalEnergy": (round(float(site["totalPowerGeneration"]), 2)
                                      if site.get("totalPowerGeneration") is not None else None)},
        "home": {"modo": None,
                 "sistema": fila.get("sistema"),
                 "equipos": len(inversores),
                 "clima": None,
                 "estado": "en línea" if fila.get("estado") == 1 else "fuera de línea",
                 "soc": _f("batterySOC"),
                 "potencia_bateria": _f("batteryPower"),
                 "voltaje_bateria": _f("batteryVoltage"),
                 "potencia_red": _f("gridActivePower"),
                 "actualizado": flujo.get("updateTimeZone"),
                 "modelo": (inversores[0].get("inverterSn") if inversores else None)},
        "resumen": {k: _num(v) for k, v in reparto.items() if not k.endswith("Unit")},
        "flujo": None,
        "dispositivos": [{"alias": i.get("name") or i.get("alias"),
                          "deviceSn": i.get("inverterSn"),
                          "dataLoggerSn": None, "dtc": None, "firmware": None}
                         for i in inversores],
        "series": series,
        "proveedor": "livoltek",
        "alarmas": [],
    }, headers={"Cache-Control": "no-store, must-revalidate"})


def _detalle_deye(site_txt: str, request: Request) -> JSONResponse:
    """Detalle de una planta Deye, en el formato del monitoreo.

    El flujo en vivo (consumo, red, bateria y SOC) sale de
    `/maintain-s/fast/system/{id}`, el mismo endpoint que usa el portal.
    """
    from . import deye
    try:
        site_id = int(site_txt)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    try:
        plantas = deye.lista_plantas()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)
    p = next((x for x in plantas if int(x["id"]) == site_id), None)
    if p is None:
        return JSONResponse({"error": "Planta no encontrada"}, status_code=404)

    # flujo real: consumo, red, bateria y SOC. Si la planta no tiene bateria
    # o medidor esos campos llegan en None y la vista lo indica.
    try:
        flujo = deye.flujo_energia(site_id) or {}
    except Exception:  # noqa: BLE001 - el detalle sigue con la generacion
        flujo = {}

    # curva de hoy y totales del mes (dias anteriores)
    try:
        serie = deye.serie_dia(site_id)
    except Exception:  # noqa: BLE001
        serie = []
    hoy = date.today()
    try:
        dias = deye.historico_dias(site_id, hoy.year, hoy.month)
    except Exception:  # noqa: BLE001
        dias = []
    try:
        mes = deye.totales_mes(site_id, hoy.year, hoy.month)
    except Exception:  # noqa: BLE001
        mes = {}

    bat_kw = flujo.get("bateria_kw")
    soc = flujo.get("soc")
    tiene_bat = flujo.get("tiene_bateria")
    consumo_kw = flujo.get("consumo_kw")
    if consumo_kw is None:
        consumo_kw = p.get("consumo_kw")

    return JSONResponse({
        "planta": {"id": f"dy{site_id}", "site_id": site_id,
                   "nombre": p["nombre"], "direccion": p.get("direccion") or "",
                   "latitud": None, "longitud": None,
                   "capacidad": p.get("capacidad_kwp"),
                   "sistema": p.get("tipo"), "proveedor": "deye",
                   "vinculado": False, "nic": None, "contrato_nombre": None},
        "energia": {"pvPower": flujo.get("solar_kw", p.get("pvPower")),
                    "pvDayEnergy": (round(p["dia_kwh"] * 1000, 1)
                                    if p.get("dia_kwh") is not None else None),
                    "pvTotalEnergy": (round(p["total_mwh"] * 1000, 1)
                                      if p.get("total_mwh") is not None else None),
                    "loadPower": consumo_kw,
                    "gridPower": flujo.get("red_kw"),
                    "batPower": bat_kw},
        "home": {"modo": flujo.get("estado_bateria"),
                 "sistema": p.get("tipo"), "equipos": None,
                 "clima": None,
                 "estado": "en línea" if p.get("en_linea") else "fuera de línea",
                 "soc": soc,
                 "potencia_bateria": bat_kw,
                 "voltaje_bateria": flujo.get("voltaje_bateria"),
                 "potencia_red": flujo.get("red_kw"),
                 "actualizado": flujo.get("actualizado") or p.get("actualizado"),
                 "modelo": None,
                 "tiene_bateria": tiene_bat,
                 "consumo_kw": consumo_kw,
                 "autoconsumo_pct": flujo.get("autoconsumo_pct"),
                 "carga_kwh": flujo.get("carga_kwh"),
                 "descarga_kwh": flujo.get("descarga_kwh")},
        "resumen": {"pvElectrical": p.get("dia_kwh"),
                    "mes_solar_kwh": mes.get("solar_kwh"),
                    "mes_consumo_kwh": mes.get("consumo_kwh"),
                    "mes_compra_kwh": mes.get("compra_kwh"),
                    "mes_carga_kwh": mes.get("carga_kwh"),
                    "mes_descarga_kwh": mes.get("descarga_kwh"),
                    "mes_autoconsumo_pct": mes.get("autoconsumo_pct")},
        "flujo": flujo or None, "dispositivos": [], "alarmas": [],
        "series": {"hoy": serie},
        "historico": dias,
        "historico_mes": mes,
        "proveedor": "deye",
    }, headers={"Cache-Control": "no-store, must-revalidate"})


def _detalle_solarman(site_txt: str, request: Request) -> JSONResponse:
    """Detalle de una planta Solarman, en el formato del monitoreo."""
    try:
        site_id = int(site_txt)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    try:
        from . import solarman
        plantas = solarman.lista_plantas()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)
    p = next((x for x in plantas if int(x["id"]) == site_id), None)
    if p is None:
        return JSONResponse({"error": "Planta no encontrada"}, status_code=404)
    dia = p.get("dia_kwh")

    # flujo real del portal: consumo, red, bateria y SOC cuando la planta tiene
    # medidor. Si no lo tiene vienen en None: se muestra "sin medidor" en vez de
    # repetir la generacion como si fuera consumo.
    try:
        flujo = solarman.flujo_energia(site_id) or {}
    except Exception:  # noqa: BLE001 - el detalle sigue con la generacion
        flujo = {}

    solar_kw = flujo.get("solar_kw")
    if solar_kw is None:
        solar_kw = p.get("pvPower")
    solar_kwh = flujo.get("solar_kwh")
    if solar_kwh is None:
        solar_kwh = dia

    return JSONResponse({
        "planta": {"id": f"sl{site_id}", "site_id": site_id,
                   "nombre": p["nombre"], "direccion": p.get("direccion") or "",
                   "latitud": None, "longitud": None,
                   "capacidad": p.get("capacidad_kwp"),
                   "sistema": p.get("tipo"), "proveedor": "solarman",
                   "vinculado": False, "nic": None, "contrato_nombre": None},
        "energia": {"pvPower": solar_kw,
                    "pvDayEnergy": round(solar_kwh * 1000, 1) if solar_kwh is not None else None,
                    "pvTotalEnergy": (round(p["total_mwh"] * 1000, 1)
                                      if p.get("total_mwh") is not None else None),
                    "loadPower": flujo.get("consumo_kw"),
                    "gridPower": flujo.get("red_kw"),
                    "batPower": flujo.get("bateria_kw")},
        "home": {"modo": None, "sistema": p.get("tipo"), "equipos": None,
                 "clima": None,
                 "estado": "en línea" if p.get("en_linea") else "fuera de línea",
                 "soc": flujo.get("soc"),
                 "potencia_bateria": flujo.get("bateria_kw"),
                 "voltaje_bateria": None,
                 "potencia_red": flujo.get("red_kw"),
                 "actualizado": p.get("actualizado"),
                 "modelo": None},
        "resumen": {"pvElectrical": dia},
        "flujo": flujo or None,
        # que no se pueda mostrar porque el portal no lo publica
        "sin_medidor": bool(flujo) and not (flujo.get("tiene_consumo")
                                            or flujo.get("tiene_red")
                                            or flujo.get("tiene_bateria")),
        "dispositivos": (lambda: (solarman.dispositivos(site_id)
                                  if hasattr(solarman, "dispositivos") else []))(),
        "series": {}, "alarmas": [],
        "proveedor": "solarman",
    }, headers={"Cache-Control": "no-store, must-revalidate"})


@app.get("/api/monitoreo/planta/{plant_ref}")
def api_monitoreo_planta(plant_ref: str, request: Request) -> JSONResponse:
    """Detalle de una planta: energía en vivo, flujo del día, alarmas, equipo y firmware.

    `plant_ref` es el id numerico de Noor o `lv<site_id>` para Livoltek.
    """
    requiere_modulo(request, "monitoreo")
    if plant_ref.startswith("lv"):
        return _detalle_livoltek(plant_ref[2:], request)
    if plant_ref.startswith("dy"):
        return _detalle_deye(plant_ref[2:], request)
    if plant_ref.startswith("cs"):
        return _detalle_csi(plant_ref)
    if plant_ref.startswith("so"):
        return _detalle_solis(plant_ref)
    if plant_ref.startswith("sl"):
        return _detalle_solarman(plant_ref[2:], request)
    try:
        plant_id = int(plant_ref)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    try:
        from . import noor
        with db.sesion() as conn:
            vinculos = _vinculos(conn)
            fila = conn.execute(
                "SELECT nic, razon_social, nombre_normalizado, direccion, latitud, longitud "
                "FROM contratos WHERE noor_plant_id = ?", (plant_id,)).fetchone()
        nic, cnombre = vinculos.get(plant_id, (None, None))
        direccion = latitud = longitud = None
        if fila:
            nic = fila["nic"]
            cnombre = fila["nombre_normalizado"] or fila["razon_social"] or fila["nic"]
            direccion = fila["direccion"] or None
            latitud = fila["latitud"]
            longitud = fila["longitud"]
        pinfo = next((p for p in _noor_plantas() if p.get("id") == plant_id), {})
        nombre = pinfo.get("plantName") or f"Planta {plant_id}"
        e = _noor_energia(plant_id)
        disp = _noor_dispositivos(plant_id)
        seriales = [d.get("deviceSn") or d.get("dataLoggerSn") or "" for d in disp]
        seriales = [s for s in seriales if s]
        diario = _noor_periodo(seriales, 1, f"{datetime.now():%Y-%m-%d}/{datetime.now():%Y-%m-%d}") if seriales else {}
        home = _noor_home(plant_id)
        alarmas = [{
            "descripcion": noor.traducir_alarma(str(a.get("description") or "")) or "Alarma",
            "estado": "activa" if a.get("state") == 1 else "recuperada",
            "abierta": a.get("openTime"),
            "cerrada": a.get("closeTime"),
        } for a in _noor_alarmas(plant_id)]
        # Firmware por equipo: instalado (último log OK por módulo) vs intentos
        # fallidos posteriores. Se consulta por deviceSn (módulos del inversor)
        # y por dataLoggerSn (módulo DataLogger). Si Noor falla para un equipo,
        # ese equipo queda con "disponible": False — no se inventa nada.
        fw_por_equipo: dict[str, dict] = {}
        for d in disp[:6]:
            clave_eq = d.get("deviceSn") or d.get("dataLoggerSn")
            if not clave_eq:
                continue
            logs: list[dict] = []
            ok_consulta = True
            for sn in dict.fromkeys([d.get("deviceSn"), d.get("dataLoggerSn")]):
                if not sn:
                    continue
                try:
                    logs += _noor_firmware_completo(plant_id, sn)
                except Exception:  # noqa: BLE001
                    ok_consulta = False
            resumen = _resumen_firmware(logs)
            resumen["disponible"] = ok_consulta
            fw_por_equipo[clave_eq] = resumen
        return JSONResponse({
            "planta": {"id": plant_id, "nombre": nombre,
                       "direccion": direccion or pinfo.get("address") or "",
                       "latitud": latitud if latitud is not None else _num(pinfo.get("latitude")),
                       "longitud": longitud if longitud is not None else _num(pinfo.get("longitude")),
                       "vinculado": nic is not None, "nic": nic, "contrato_nombre": cnombre},
            "energia": (lambda v: {
                # valores instantáneos, mismos que pinta la app Noor
                "pvPower": v["pvPower"],
                "loadPower": v["loadPower"],
                "pvDayEnergy": e.get("pvDayEnergy"),
                "pvTotalEnergy": e.get("pvTotalEnergy"),
                "batPower": v["batPower"],
                "gridPower": v["gridPower"],
            })(_valores_vivo(home)),
            "home": {"modo": home.get("workModelStr"),
                     "sistema": home.get("systemStateStr"),
                     "equipos": home.get("equipos"),
                     "clima": _clima_planta(pinfo),
                     "equiposDeclarados": home.get("equiposDeclarados"),
                     "equiposFaltan": home.get("equiposFaltan"),
                     "estado": "en línea" if home.get("online") else "fuera de línea",
                     # distintas familias exponen el SOC con nombres distintos
                     "soc": home.get("batSoc") if home.get("batSoc") is not None else home.get("soc"),
                     "potencia_bateria": home.get("batPower"),
                     "voltaje_bateria": home.get("batteryVoltage") or home.get("batVoltage"),
                     "potencia_red": home.get("gridPower"),
                     "actualizado": home.get("lastUpdateTime"),
                     "modelo": home.get("deviceDesc") or home.get("inverterType")},
            "resumen": {"pvElectrical": diario.get("pvElectrical"),
                        "loadElectrical": diario.get("loadElectrical"),
                        "gridTotalEnergy": diario.get("gridTotalEnergy"),
                        "purchasingTotalEnergy": diario.get("purchasingTotalEnergy"),
                        "batCharge": diario.get("batCharge"),
                        "batDischarge": diario.get("batDischarge"),
                        "gridIndependenceRate": diario.get("gridIndependenceRate"),
                        "co2Awolided": diario.get("co2Awolided")},
            "flujo": diario.get("sankey"),
            "dispositivos": [{"alias": d.get("alias"), "deviceSn": d.get("deviceSn"),
                              "dataLoggerSn": d.get("dataLoggerSn"),
                              "dtc": d.get("dtc"),
                              "firmware": fw_por_equipo.get(
                                  d.get("deviceSn") or d.get("dataLoggerSn") or "")}
                             for d in disp],
            "alarmas": alarmas,
        }, headers={"Cache-Control": "no-store, must-revalidate"})
    except Exception as exc:  # noqa: BLE001 - API Noor caída
        return JSONResponse({"error": str(exc)}, status_code=502)


@app.post("/api/monitoreo/planta/{plant_id}/refrescar")
def api_monitoreo_refrescar(plant_id: str, request: Request) -> JSONResponse:
    if str(plant_id).startswith(("lv", "dy", "sl")):
        # estas plantas se refrescan solas al pedir el detalle
        return JSONResponse({"ok": True, "sin_historial": True})
    """Invalida el caché de una planta para que la próxima lectura vaya a Noor.

    El panel lo llama en cada refresco automático (cada 10 s): así los valores
    que se pintan son siempre nuevos, no los de la caché de 15 s.
    """
    requiere_modulo(request, "monitoreo")
    from . import cache_noor
    cache_noor.eliminar(f"home_{plant_id}")
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


@app.post("/api/monitoreo/cache/limpiar")
def api_monitoreo_cache_limpiar(request: Request) -> JSONResponse:
    """Vacía el caché de Noor (home y series) para forzar datos frescos.

    Útil cuando la app muestra un valor y el panel otro: garantiza que la
    siguiente lectura va contra la nube y no contra SQLite.
    """
    requiere_modulo(request, "monitoreo")
    from . import cache_noor
    n_home = cache_noor.limpiar_prefijo("home_")
    n_chart = cache_noor.limpiar_prefijo("chart1001:")
    n_plantas = cache_noor.limpiar_prefijo("plantas")
    return JSONResponse({"ok": True, "borradas": n_home + n_chart + n_plantas},
                        headers={"Cache-Control": "no-store"})


def _livoltek_energia(site_id_txt: str, periodo: str) -> JSONResponse:
    """Generación solar de una planta Livoltek en el periodo pedido.

    Solo se devuelve `pvElectrical` (lo único que reporta el portal); el resto
    de claves va a None para que el front no pinte bloques vacíos.
    """
    from . import livoltek
    try:
        site_id = int(site_id_txt)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    hoy = datetime.now()
    if periodo == "today":
        ini = hoy
    elif periodo == "week":
        ini = hoy - timedelta(days=6)
    elif periodo == "month":
        ini = hoy.replace(day=1)
    else:
        ini = hoy - timedelta(days=90)
    try:
        serie = livoltek.serie_rango(
            site_id, ["PV Power"],
            ini.strftime("%Y-%m-%d 00:00:00"), hoy.strftime("%Y-%m-%d 23:59:59"))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)
    # energia = integral de la potencia (puntos de 5 min) en kWh
    kwh = 0.0
    for pt in serie.get("PV Power") or []:
        v = pt.get("value")
        if isinstance(v, (int, float)):
            kwh += float(v) * (5 / 60)
    resumen = {"pvElectrical": round(kwh, 2), "loadElectrical": None,
               "gridTotalEnergy": None, "purchasingTotalEnergy": None,
               "batCharge": None, "batDischarge": None,
               "gridIndependenceRate": None, "co2Awolided": None,
               "totalRevenue": None}
    return JSONResponse({"resumen": resumen, "periodo": periodo,
                         "proveedor": "livoltek"})


@app.get("/api/monitoreo/planta/{plant_id}/energia")
def api_monitoreo_energia(plant_id: str, request: Request,
                          periodo: str = "today") -> JSONResponse:
    if str(plant_id).startswith("lv"):
        return _livoltek_energia(str(plant_id)[2:],
                                 request.query_params.get("periodo", "today"))
    if str(plant_id).startswith("cs"):
        try:
            from . import csisolar
            pl = next((x for x in csisolar.lista_plantas()
                       if x["id"] == str(plant_id)), None)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)
        if pl is None:
            return JSONResponse({"error": "Planta no encontrada"}, status_code=404)
        return JSONResponse({"energia": {"dia": pl.get("energia_hoy"),
                                         "total": pl.get("energia_total")},
                             "proveedor": "csi"})
    if str(plant_id).startswith("so"):
        try:
            from . import solis
            pl = next((x for x in solis.lista_plantas()
                       if x["id"] == str(plant_id)), None)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)
        if pl is None:
            return JSONResponse({"error": "Planta no encontrada"}, status_code=404)
        return JSONResponse({"energia": {"dia": pl.get("energia_hoy"),
                                         "total": pl.get("energia_total")},
                             "proveedor": "solis"})
    if str(plant_id).startswith("sl"):
        ref = str(plant_id)[2:]
        try:
            from . import solarman
            pl = next((x for x in solarman.lista_plantas()
                       if int(x["id"]) == int(ref)), None)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)
        if pl is None:
            return JSONResponse({"error": "Planta no encontrada"}, status_code=404)
        return JSONResponse({"resumen": {"pvElectrical": pl.get("dia_kwh")},
                             "periodo": request.query_params.get("periodo", "today"),
                             "proveedor": "solarman"})
    if str(plant_id).startswith("dy"):
        ref = str(plant_id)[2:]
        try:
            from . import deye
            pl = next((x for x in deye.lista_plantas()
                       if int(x["id"]) == int(ref)), None)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)
        if pl is None:
            return JSONResponse({"error": "Planta no encontrada"}, status_code=404)
        return JSONResponse({"resumen": {"pvElectrical": pl.get("dia_kwh")},
                             "periodo": request.query_params.get("periodo", "today"),
                             "proveedor": "deye"})
    try:
        plant_id = int(plant_id)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    """Resumen de energía por periodo (today/week/month/year/total).

    Clasifica la planta por familia de inversor:
      - "nuevo" → serial empieza por WK (inversor híbrido Mgrn)
      - "viejo" → cualquier otro serial (medidor WEXTS, EV, F0…)
    Si hay varios dispositivos, suma los valores de todos.
    """
    requiere_modulo(request, "monitoreo")
    try:
        from . import noor
        disp = _noor_dispositivos(plant_id)
        seriales = [d.get("deviceSn") or d.get("dataLoggerSn") or "" for d in disp]
        seriales = [s for s in seriales if s]
        if not seriales:
            return JSONResponse({"periodo": periodo, "resumen": {}, "tipo": None})
        wk = [s for s in seriales if str(s).upper().startswith("WK")]
        tipo = "nuevo" if wk else "viejo"
        # se consultan TODOS los seriales: el agregado suma los dispositivos
        serial = seriales
        if periodo == "total":
            home = _noor_home(plant_id)

            def _kwh(v):
                return round(v / 1000, 1) if isinstance(v, (int, float)) else None
            resumen = {
                "pvElectrical": _kwh(home.get("pvTotalEnergy")),
                "loadElectrical": _kwh(home.get("loadTotalEnergy")),
                "purchasingTotalEnergy": _kwh(home.get("gridChargeTotalEnergy")),
                "pvTrade": _kwh(home.get("gridDisChargeTotalEnergy")),
                "batCharge": _kwh(home.get("batteryChargeTotalEnergy")),
                "batDischarge": _kwh(home.get("batteryDisChargeTotalEnergy")),
            }
        else:
            qt, fecha = _fecha_periodo(periodo)
            data = _noor_periodo(serial, qt, fecha)
            resumen = {
                "pvElectrical": data.get("pvElectrical"),
                "loadElectrical": data.get("loadElectrical"),
                "purchasingTotalEnergy": data.get("purchasingTotalEnergy"),
                "pvTrade": data.get("pvTrade"),
                "batCharge": data.get("batCharge"),
                "batDischarge": data.get("batDischarge"),
                "gridIndependenceRate": data.get("gridIndependenceRate"),
                "co2Awolided": data.get("co2Awolided"),
                "totalRevenue": data.get("totalRevenue"),
            }
        # "sin dato": la API respondió, pero sin ninguna cifra de consumo
        sin_dato = resumen.get("loadElectrical") is None
        return JSONResponse({"periodo": periodo, "resumen": resumen, "tipo": tipo,
                             "serial": seriales, "sin_dato": sin_dato})
    except Exception as exc:  # noqa: BLE001 - API Noor caída
        return JSONResponse({"error": str(exc)}, status_code=502)


# ---- curva de potencia desde Noor (type=1001) ----
CAMPOS_NOOR = [
    ("pvPower", "pvPower", 111915, "Potencia PV", "kW", "#E8A33D"),
    ("loadPower", "allLoadPower", 112870, "Potencia de carga", "kW", "#2F9E44"),
    ("epsLoadPower", "loadPower", 111910, "Potencia carga EPS", "kW", "#3E7CB1"),
    ("externalLoadPower", "totalExternalLoadPower", 111945, "Potencia carga externa", "kW", "#8B5CF6"),
    ("gridPower", "gridPower", 111929, "Potencia de red", "kW", "#C0392B"),
    ("batteryPower", "batPower", 111934, "Potencia de batería", "kW", "#06B6D4"),
    ("batteryVoltage", "batVoltage", 111935, "Voltaje de batería", "V", "#8B5E3C"),
    ("batteryCurrent", "batCurrent", 111936, "Corriente de batería", "A", "#6B7D3F"),
    ("soc", "batSoc", 111937, "Estado de carga (SOC)", "%", "#7CCB5E"),
    ("requestChargeCurrent", "batChargeCurrentLimit", 111939, "Corriente de carga solicitada", "A", "#1E4E8C"),
    ("requestDisChargeCurrent", "batDisChargeCurrentLimit", 111940, "Corriente de descarga solicitada", "A", "#E8C33D"),
    # --- campos que la API ya devuelve y el panel no mostraba ---
    ("batSoh", "batterySoh", 11488, "Salud de batería (SOH)", "%", "#9B7EDE"),
    # --- strings de PV: van como UNA sola serie agregada, no por string ---
    # El equipo reporta cada entrada por separado (PV1/PV2/PV3) pero al cliente le
    # interesa el total del sistema: se suman voltajes y corrientes en una sola
    # curva. Mostrar 6 series de strings solo llenaba la leyenda.
    ("pvVoltage", "pvVoltage", 11468, "Voltaje PV", "V", "#F2C94C"),
    ("pvCurrent", "pvCurrent", 11471, "Corriente PV", "A", "#56CCF2"),
    # fases de red y de carga: también agregadas (mismo criterio que PV)
    ("gridVoltage", "aPhaseGridVoltage", 11480, "Voltaje red", "V", "#BB6BD9"),
    ("gridCurrent", "aPhaseGridCurrent", 11482, "Corriente red", "A", "#27AE60"),
    ("loadVoltage", "aPhaseLoadVoltage", 11463, "Voltaje carga", "V", "#F2994A"),
    ("loadCurrent", "aPhaseLoadCurrent", 11465, "Corriente carga", "A", "#2D9CDB"),
    # Energía fotovoltaica ACUMULADA del periodo, en kWh (type=2). No es
    # potencia: se dibuja con su propia escala y responde a "cuánto generó".
    ("pvEnergy", "pvEnergyGenerated", 111948, "Energía FV generada", "kWh", "#D97706"),
]
# Noor rechaza rangos > 10 días: "Querying data beyond ten days is not allowed"
LIMITE_DIAS_NOOR = 10

# Los mismos campos llegan con NOMBRES DISTINTOS según la familia de equipo.
# Los inversores WK usan `batSoc`/`batPower`; los medidores WEXTS usan
# `batterySoc`/`batteryPower`. Si solo se busca el primer nombre, el SOC y toda
# la batería salen vacíos en el histórico de esas plantas.
_ALIAS_CAMPO = {
    "batSoc": "batterySoc",
    "batPower": "batteryPower",
    "batVoltage": "batteryVoltage",
    "batCurrent": "batteryCurrent",
    "batChargeCurrentLimit": "batteryChargeCurrentLimit",
    "batDisChargeCurrentLimit": "batteryDisChargeCurrentLimit",
}


def _serial_inversor(plant_id: int) -> str:
    """Serial del INVERSOR (Mgrn) de la planta; medidores/EV no sirven para la curva.

    No basta con "el que empiece por WK": existen otras familias (WEXTS, WE5K0T,
    WE16KL...). Se prefiere WK y, si no hay, el primer serial disponible.
    """
    disp = _noor_dispositivos(plant_id)
    seriales = []
    for d in disp:
        sn = d.get("deviceSn") or d.get("dataLoggerSn") or ""
        if sn:
            seriales.append((sn, str(d.get("dtc") or "")))
    if not seriales:
        return ""
    # 1) series WK son siempre inversores híbridos Mgrn
    for sn, _dtc in seriales:
        if sn.upper().startswith("WK"):
            return sn
    return seriales[0][0]


def _clave_dia(serial: str, dia) -> str:
    return f"chart1001:{serial}:{dia:%Y-%m-%d}"


_PLANTAS_POR_SERIAL: dict = {}


def _noor_dispositivos_por_serial(serial: str) -> list[str]:
    """Seriale(s) de la misma planta que `serial`, WK primero.

    Se llena una caché inversa la primera vez, recorriendo las plantas.
    """
    if serial in _PLANTAS_POR_SERIAL:
        return _PLANTAS_POR_SERIAL[serial]
    try:
        plantas = _noor_plantas()
    except Exception:  # noqa: BLE001
        return []
    encontrados: list[str] = []
    from concurrent.futures import ThreadPoolExecutor

    def _sers(p):
        try:
            disp = _noor_dispositivos(p.get("id"))
        except Exception:  # noqa: BLE001
            return None
        return [d.get("deviceSn") or d.get("dataLoggerSn") or "" for d in disp]

    with ThreadPoolExecutor(max_workers=10) as ex:
        for grupo in ex.map(_sers, plantas):
            if not grupo:
                continue
            lista = [s for s in grupo if s]
            if serial in lista:
                lista.sort(key=lambda s: (0 if s.upper().startswith("WK") else 1))
                encontrados = lista
                break
    _PLANTAS_POR_SERIAL[serial] = encontrados
    return encontrados


def _normalizar_punto(p: dict) -> dict:
    """Normaliza un punto de la API a las claves internas.

    Algunas familias (medidores WEXTS) no traen `pvPower` pero sí `allLoadPower`;
    se conservan los campos propios del equipo además de los normalizados.

    Los strings de PV se devuelven AGREGADOS: `pvVoltage` = suma de PV1+PV2+PV3.
    Al cliente le sirve el total del sistema, no cada entrada por separado.
    """
    fila = {"time": p.get("time")}
    agregadas = {"pvVoltage", "pvCurrent", "gridVoltage", "gridCurrent",
                 "loadVoltage", "loadCurrent"}
    for clave, campo_noor, _i, _n, _u, _c in CAMPOS_NOOR:
        if clave in agregadas:
            continue          # se calculan agregados más abajo
        v = p.get(campo_noor)
        if v is None:
            # Los medidores WEXTS usan otro nombre para lo mismo: `batterySoc`
            # en vez de `batSoc`, `batteryPower` en vez de `batPower`, etc.
            # Con un solo nombre el SOC y la batería salían vacíos en el histórico.
            v = p.get(_ALIAS_CAMPO.get(campo_noor, ""), None)
        try:
            fila[clave] = round(float(v), 3) if v is not None else None
        except (TypeError, ValueError):
            fila[clave] = None

    # suma de las entradas de cada magnitud en UNA sola serie
    grupos = (
        ("pvVoltage", ("pv1Voltage", "pv2Voltage", "pv3Voltage")),
        ("pvCurrent", ("pv1Current", "pv2Current", "pv3Current")),
        ("gridVoltage", ("aPhaseGridVoltage", "bPhaseGridVoltage", "cPhaseGridVoltage")),
        ("gridCurrent", ("aPhaseGridCurrent", "bPhaseGridCurrent", "cPhaseGridCurrent")),
        ("loadVoltage", ("aPhaseLoadVoltage", "bPhaseLoadVoltage", "cPhaseLoadVoltage")),
        ("loadCurrent", ("aPhaseLoadCurrent", "bPhaseLoadCurrent", "cPhaseLoadCurrent")),
    )
    for clave, campos in grupos:
        total, hay = 0.0, False
        for c in campos:
            raw = p.get(c)
            if raw is None:
                continue
            try:
                total += float(raw)
            except (TypeError, ValueError):
                continue
            hay = True
        fila[clave] = round(total, 3) if hay else None
    return fila


def _punto_util(p: dict) -> bool:
    """¿El punto trae algún valor numérico aparte de la hora?"""
    for k, v in p.items():
        if k == "time" or v is None:
            continue
        try:
            float(v)
            return True
        except (TypeError, ValueError):
            continue
    return False


def _noor_rango(serial: str, desde: datetime, hasta: datetime) -> list[dict]:
    """Pide el rango en bloques de máximo 10 días (límite duro de la API).

    Si el serial no devuelve series (algunas familias como WEXTS no exponen
    `getChartData`), prueba con los demás dispositivos de la planta.
    """
    from . import noor
    ids = [c[2] for c in CAMPOS_NOOR]

    def _pedir(sn: str) -> list[dict]:
        salida: list[dict] = []
        cursor = desde
        while cursor.date() <= hasta.date():
            fin_bloque = min(cursor + timedelta(days=LIMITE_DIAS_NOOR - 1), hasta)
            try:
                campos = noor.chart_campos(sn, 1001)
                ids_sn = [c["id"] for c in campos] or ids
            except Exception:  # noqa: BLE001
                ids_sn = ids
            try:
                puntos = noor.chart_datos(
                    sn, 1001, ids_sn,
                    f"{cursor:%Y-%m-%d} 00:00:00", f"{fin_bloque:%Y-%m-%d} 23:59:59")
            except Exception:  # noqa: BLE001 - un bloque caído no tira todo
                puntos = []

            # La energía FV (kWh) vive en OTRO tipo de serie (type=2), con sus
            # propios ids. Se pide aparte y se pega por marca de tiempo para que
            # "Energía FV generada" salga en la misma gráfica que las potencias.
            energia_por_hora: dict = {}
            try:
                campos_e = noor.chart_campos(sn, 2)
                id_pv_e = next((c["id"] for c in campos_e
                                if c.get("campo") == "pvEnergyGenerated"), None)
                if id_pv_e:
                    pts_e = noor.chart_datos(
                        sn, 2, [id_pv_e],
                        f"{cursor:%Y-%m-%d} 00:00:00", f"{fin_bloque:%Y-%m-%d} 23:59:59")
                    for pe in pts_e:
                        t = str(pe.get("time") or "")
                        v = pe.get("pvEnergyGenerated")
                        if t and v is not None:
                            energia_por_hora[t] = v
            except Exception:  # noqa: BLE001 - sin energía, la potencia sigue sirviendo
                energia_por_hora = {}

            for p in puntos:
                if _punto_util(p):
                    fila = _normalizar_punto(p)
                    t = str(fila.get("time") or "")
                    if t in energia_por_hora:
                        fila["pvEnergy"] = energia_por_hora[t]
                    salida.append(fila)
            cursor = fin_bloque + timedelta(days=1)
        return salida

    filas = _pedir(serial)
    if filas:
        return filas
    # 2) familias sin serie de POTENCIA pero con serie de ENERGÍA (WE5K0T, WE16KL…)
    try:
        campos_e = noor.chart_campos(serial, 2)
    except Exception:  # noqa: BLE001
        campos_e = []
    if campos_e:
        ids_e = [c["id"] for c in campos_e]
        salida_e: list[dict] = []
        cursor = desde
        while cursor.date() <= hasta.date():
            fin_bloque = min(cursor + timedelta(days=LIMITE_DIAS_NOOR - 1), hasta)
            try:
                puntos = noor.chart_datos(
                    serial, 2, ids_e,
                    f"{cursor:%Y-%m-%d} 00:00:00", f"{fin_bloque:%Y-%m-%d} 23:59:59")
            except Exception:  # noqa: BLE001
                puntos = []
            for p in puntos:
                if not _punto_util(p):
                    continue
                # se mapea la energía a los mismos nombres que usa el panel.
                # `pvEnergyGenerated` (kWh) va en su PROPIO campo: antes se
                # volcaba en `pvPower`, así que la energía se dibujaba como si
                # fuera potencia y no se podía ver la generación acumulada.
                salida_e.append({
                    "time": p.get("time"),
                    "loadPower": p.get("loadConsumption"),
                    "pvPower": p.get("pvEnergyGenerated"),
                    "pvEnergy": p.get("pvEnergyGenerated"),
                    "gridPower": p.get("gridImportedEnergy"),
                    "batteryPower": p.get("batteryInputEnergy"),
                })
            cursor = fin_bloque + timedelta(days=1)
        if salida_e:
            return salida_e
    # 3) probar los otros equipos de la planta (medidores que sí tengan serie)
    try:
        disp = _noor_dispositivos_por_serial(serial)
    except Exception:  # noqa: BLE001
        disp = []
    for sn in disp:
        if sn == serial:
            continue
        filas = _pedir(sn)
        if filas:
            return filas
    return []


def _serie_cacheada(serial: str, desde: datetime, hasta: datetime) -> list[dict]:
    """Serie del rango usando el caché por día (hoy caduca a los 90 s)."""
    from . import cache_noor
    hoy = datetime.now().date()
    dias = []
    dia = desde.date()
    while dia <= hasta.date():
        dias.append(dia)
        dia += timedelta(days=1)
    salida: list[dict] = []
    pendientes: list = []
    for d in dias:
        viejo = cache_noor.get(_clave_dia(serial, d),
                               max_edad_seg=90 if d == hoy else 10**9)
        if viejo is None:
            pendientes.append(d)
        else:
            salida.extend(viejo)
    if pendientes:
        obtenido = _noor_rango(
            serial,
            datetime.combine(pendientes[0], datetime.min.time()),
            datetime.combine(pendientes[-1], datetime.min.time()))
        por_dia: dict = {}
        for pt in obtenido:
            por_dia.setdefault(str(pt["time"])[:10], []).append(pt)
        for d in pendientes:
            trozo = por_dia.get(f"{d:%Y-%m-%d}", [])
            cache_noor.set(_clave_dia(serial, d), trozo)
            salida.extend(trozo)
    salida.sort(key=lambda x: str(x.get("time") or ""))
    return salida


def _dias_faltantes(serial: str, desde: datetime, hasta: datetime) -> list:
    """Días del rango que todavía no están en el caché."""
    from . import cache_noor
    hoy = datetime.now().date()
    faltan = []
    dia = desde.date()
    while dia <= hasta.date():
        if cache_noor.get(_clave_dia(serial, dia),
                          max_edad_seg=90 if dia == hoy else 10**9) is None:
            faltan.append(dia)
        dia += timedelta(days=1)
    return faltan


def _anexar_energia_fv(serie: list[dict], serial: str, hoy: datetime) -> list[dict]:
    """Añade `pvEnergy` (kWh ACUMULADOS del día) a cada punto de la serie.

    Noor no expone la curva horaria de energía FV (`pvEnergyGenerated` viene en
    0 en todos los equipos probados). Sí expone el TOTAL del día en
    `pvElectrical`. Se reparte ese total entre los puntos en proporción a la
    potencia PV de cada instante y se acumula: la curva arranca en 0 y cierra
    en el total real del día. Es una estimación a partir de datos reales, no
    una invención: si no hay potencia PV o el total es 0, no se añade nada.
    """
    from . import cache_noor

    if not serie:
        return serie

    # totales por fecha, cacheados 10 min (el día en curso cambia despacio)
    def _total_dia(fecha: str) -> float | None:
        clave = f"pvenergy_{serial}_{fecha}"
        guardado = cache_noor.get(clave, 600)
        if guardado is not None:
            try:
                return float(guardado)
            except (TypeError, ValueError):
                return None
        try:
            d = _noor_periodo([serial], 1, f"{fecha}/{fecha}")
            v = d.get("pvElectrical")
            total = float(v) if v is not None else 0.0
        except Exception:  # noqa: BLE001
            return None
        cache_noor.set(clave, total)
        return total

    # agrupar índices por día
    por_dia: dict[str, list[int]] = {}
    for i, p in enumerate(serie):
        t = str(p.get("time") or "")
        if t:
            por_dia.setdefault(t[:10], []).append(i)

    for fecha, idxs in por_dia.items():
        total = _total_dia(fecha)
        if not total:
            for i in idxs:
                serie[i]["pvEnergy"] = 0.0
            continue
        # peso de cada punto = potencia PV; si no hay, reparto uniforme
        pesos = []
        for i in idxs:
            try:
                v = serie[i].get("pvPower")
                pesos.append(float(v) if v is not None and float(v) > 0 else 0.0)
            except (TypeError, ValueError):
                pesos.append(0.0)
        suma = sum(pesos)
        if suma <= 0:
            pesos = [1.0] * len(idxs)
            suma = float(len(idxs))
        acumulado = 0.0
        for i, w in zip(idxs, pesos):
            acumulado += total * (w / suma)
            serie[i]["pvEnergy"] = round(acumulado, 3)
    return serie


# Livoltek reporta la generacion; solo se pide y dibuja esa serie.
CAMPOS_LIVOLTEK = [
    # (clave del portal, nombre visible, unidad, color, campo de salida)
    ("PV Power", "Solar", "kW", "#E8A33D", "pvPower"),
    ("Load Power", "Consumo", "kW", "#2563EB", "loadPower"),
    ("Grid Power", "Red", "kW", "#2CA089", "gridPower"),
]

# periodos de Livoltek -> (timeType del portal, agrupacion)
_LV_PERIODOS = {"today": 0, "week": 1, "month": 2, "year": 3}


def _lv_medidores(site_id: int) -> tuple[bool, bool]:
    """(hay_medidor_carga, hay_medidor_red) según `queryPowerFlow`.

    Muchas plantas Livoltek son inversores sin medidor: el portal devuelve
    `loadPower = 0` en TODO el histórico. Sin esta comprobación la gráfica
    dibujaría una línea en cero como si el consumo fuera nulo de verdad.
    """
    from . import livoltek
    try:
        flujo = livoltek.flujo_energia(site_id) or {}
    except Exception:  # noqa: BLE001 - sin flujo, se asume que no hay medidor
        return False, False
    hay_carga = flujo.get("loadMeterStatus") not in (None, "", 0)
    hay_red = flujo.get("gridMeterStatus") not in (None, "", 0)
    # el portal deja los dos a null cuando la planta no mide; si al menos uno
    # reporta, se respeta lo que traiga la serie
    return bool(hay_carga), bool(hay_red)



def _livoltek_chart(site_id_txt: str, periodo: str, request: Request,
                    paso: int = 0) -> JSONResponse:
    """Curva de potencia de una planta Livoltek, en el formato del monitoreo.

    Livoltek SÍ entrega la serie real (288 puntos de 5 min). Las baterías casi
    nunca existen en estas plantas, así que no se piden ni se dibujan.
    """
    from . import livoltek
    try:
        site_id = int(site_id_txt)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    if periodo not in _LV_PERIODOS:
        periodo = "today"
    # OJO: los timeType 1/2/3 del portal devuelven ceros; el 0 (puntos de 5 min)
    # sí trae datos reales. Se pide SIEMPRE timeType=0 y se agrupa aquí.
    time_type = 0
    hay_carga, hay_red = _lv_medidores(site_id)
    claves_pedir = [c[0] for c in CAMPOS_LIVOLTEK]
    if not hay_carga:
        claves_pedir = [c for c in claves_pedir if c != "Load Power"]
    if not hay_red:
        claves_pedir = [c for c in claves_pedir if c != "Grid Power"]
    hoy = datetime.now()
    if periodo == "today":
        # DIA RETRASADO: con las flechas de navegacion hay que pedir ESA fecha,
        # no hoy. Antes `paso` se ignoraba y ayer/anteayer devolvian el dia en
        # curso con la misma pinta, asi que parecia que no habia cambiado nada.
        dia = hoy - timedelta(days=abs(paso))
        ini, fin = dia, dia
    elif periodo == "week":
        fin = hoy - timedelta(days=7 * abs(paso))
        ini = fin - timedelta(days=6)
    elif periodo == "month":
        ref = hoy
        if paso:
            m, a = hoy.month - abs(paso), hoy.year
            while m < 1:
                m += 12
                a -= 1
            ref = datetime(a, m, 1)
        ini = ref.replace(day=1)
        ultimo = (ref.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        fin = min(ultimo, hoy) if not paso else ultimo
    else:
        # AÑO REAL: desde el 1 de enero, no los últimos 90 días. Antes se pedía
        # un rango de 90 días y se agrupaba por mes, así que la vista "Año"
        # mostraba 4 barras (sep, oct, nov, dic) con dos de ellas partidas y un
        # total que no cuadraba con el del portal.
        anio = hoy.year - abs(int(paso or 0))
        ini = datetime(anio, 1, 1)
        fin = min(datetime(anio, 12, 31), hoy)

    try:
        # El portal NO acepta un rango arbitrario de 5 min: por encima de 153
        # días devuelve una lista VACÍA sin error (medido: 153 -> 44.064 puntos,
        # 154 -> 0). Por eso "Año" se pide en bloques de como mucho 150 días,
        # para no depender de ese tope y no dibujar 12 meses en blanco.
        series: dict[str, list[dict]] = {}
        cursor = ini
        while cursor.date() <= fin.date():
            fin_bloque = min(cursor + timedelta(days=149), fin)
            trozo = livoltek.serie_rango(
                site_id, claves_pedir,
                cursor.strftime("%Y-%m-%d 00:00:00"),
                fin_bloque.strftime("%Y-%m-%d 23:59:59"),
                time_type=time_type)
            for k, v in trozo.items():
                series.setdefault(k, []).extend(v or [])
            cursor = fin_bloque + timedelta(days=1)
    except Exception as exc:  # noqa: BLE001 - portal caído
        return JSONResponse({"error": str(exc)}, status_code=502)

    # unir las claves en filas por instante
    filas: dict[str, dict] = {}
    for clave, _nom, _u, _col, salida in CAMPOS_LIVOLTEK:
        if clave not in claves_pedir:
            continue
        for pt in series.get(clave) or []:
            t = str(pt.get("datetime") or "")
            if not t:
                continue
            fila = filas.setdefault(t, {"time": t})
            v = pt.get("value")
            if isinstance(v, (int, float)):
                fila[salida] = round(float(v), 3)

    salidas_finales = [c[4] for c in CAMPOS_LIVOLTEK if c[0] in claves_pedir]
    etiquetas = {c[4]: (c[1], c[3]) for c in CAMPOS_LIVOLTEK}

    # En semana/mes/año lo util no es la potencia pico (saldria plana) sino la
    # ENERGIA del dia/mes: cada punto de 5 min es una potencia, y la energia es
    # su integral (kW * 5/60 h). Asi la curva muestra lo que produjo cada dia.
    if periodo != "today":
        if periodo == "week":
            clave_t = lambda t: t[:10]          # un cubo por DÍA
        elif periodo == "month":
            clave_t = lambda t: t[:10]          # un cubo por DÍA
        else:
            clave_t = lambda t: t[:7]           # un cubo por MES
        agg: dict[str, dict] = {}
        # todos los cubos del rango, aunque no tengan datos: si un día no
        # reportó, la gráfica debe mostrar el hueco en vez de saltárselo
        if periodo == "year":
            for m in range(1, 13):
                k = f"{ini.year}-{m:02d}"
                if k <= f"{fin.year}-{fin.month:02d}":
                    agg[k] = {"time": k}
        else:
            d = ini.date()
            while d <= fin.date():
                k = f"{d:%Y-%m-%d}"
                agg[k] = {"time": k}
                d += timedelta(days=1)
        for t in sorted(filas):
            destino = agg.setdefault(clave_t(t), {"time": clave_t(t)})
            for salida in salidas_finales:
                v = filas[t].get(salida)
                if v is None:
                    continue
                destino[salida] = round((destino.get(salida) or 0) + v * (5 / 60), 3)
        serie = [agg[k] for k in sorted(agg)]
        campos = [{"campo": s, "nombre": etiquetas[s][0], "unidad": "kWh",
                   "color": etiquetas[s][1]} for s in salidas_finales]
        return JSONResponse({"serie": serie, "campos": campos, "proveedor": "livoltek"})
    else:
        serie = [filas[t] for t in sorted(filas)]

    campos = [{"campo": c[4], "nombre": c[1], "unidad": c[2], "color": c[3]}
              for c in CAMPOS_LIVOLTEK if c[0] in claves_pedir]
    return JSONResponse({"serie": serie, "campos": campos, "proveedor": "livoltek",
                         "sin_medidor": not hay_carga})


@app.get("/api/monitoreo/planta/{plant_id}/chart")
def api_monitoreo_chart(plant_id: str, request: Request, periodo: str = "today",
                        fuente: str = "noor", anio: int | None = None,
                        paso: int = 0) -> JSONResponse:
    if str(plant_id).startswith("lv"):
        return _livoltek_chart(str(plant_id)[2:],
                               request.query_params.get("periodo", "today"), request,
                               paso=int(paso or 0))
    if str(plant_id).startswith("cs"):
        try:
            from . import csisolar
            serie = csisolar.serie_dia(str(plant_id))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)

        def _hay_cs(campo):
            return any(x.get(campo) is not None for x in serie)
        campos_cs = []
        if _hay_cs("pvPower"):
            campos_cs.append({"campo": "pvPower", "nombre": "Generación solar",
                              "unidad": "kW", "color": "#EA580C"})
        if _hay_cs("consumoPower"):
            campos_cs.append({"campo": "consumoPower", "nombre": "Consumo",
                              "unidad": "kW", "color": "#2563EB"})
        if _hay_cs("redPower"):
            campos_cs.append({"campo": "redPower", "nombre": "Red",
                              "unidad": "kW", "color": "#2CA089"})
        if _hay_cs("bateriaPower"):
            campos_cs.append({"campo": "bateriaPower", "nombre": "Batería",
                              "unidad": "kW", "color": "#7C3AED"})
        return JSONResponse({"serie": serie, "campos": campos_cs,
                             "proveedor": "csi"})
    if str(plant_id).startswith("so"):
        try:
            from . import solis
            serie = solis.serie_dia(str(plant_id))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)

        def _hay_so(campo):
            return any(x.get(campo) is not None for x in serie)
        campos_so = []
        for clave, nombre, color in (
            ("pvPower", "Generación solar", "#EA580C"),
            ("consumoPower", "Consumo", "#2563EB"),
            ("redPower", "Red", "#7C3AED"),
            ("bateriaPower", "Batería", "#059669"),
        ):
            if _hay_so(clave):
                campos_so.append({"campo": clave, "nombre": nombre,
                                  "unidad": "kW", "color": color})
        return JSONResponse({"serie": serie, "campos": campos_so,
                             "proveedor": "solis"})
    if str(plant_id).startswith("sl"):
        try:
            from . import solarman
            # record/ {year,month,day} trae las 5 series; curva_dia es el respaldo
            serie = solarman.serie_dia(int(str(plant_id)[2:]))
            if not serie:
                serie = solarman.curva_dia(int(str(plant_id)[2:]))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)
        # solo se dibuja la serie que trae datos reales: las que el portal
        # deja en null (planta sin medidor) no se pintan como cero
        def _hay(campo):
            return any(x.get(campo) is not None for x in serie)
        campos = []
        if _hay("pvPower"):
            campos.append({"campo": "pvPower", "nombre": "Generación solar",
                           "unidad": "kW", "color": "#EA580C"})
        if _hay("consumoPower"):
            campos.append({"campo": "consumoPower", "nombre": "Consumo",
                           "unidad": "kW", "color": "#2563EB"})
        if _hay("redPower"):
            campos.append({"campo": "redPower", "nombre": "Red",
                           "unidad": "kW", "color": "#2CA089"})
        if _hay("bateriaPower"):
            campos.append({"campo": "bateriaPower", "nombre": "Batería",
                           "unidad": "kW", "color": "#7C3AED"})
        if _hay("soc"):
            campos.append({"campo": "soc", "nombre": "SOC",
                           "unidad": "%", "color": "#64748B"})
        return JSONResponse({"serie": serie, "campos": campos,
                             "proveedor": "solarman"})
    if str(plant_id).startswith("dy"):
        try:
            from . import deye
            sid = int(str(plant_id)[2:])
            serie: list[dict] = []
            hoy = date.today()
            paso_n = int(paso or 0)
            # `ref_txt` y `curva_5min` describen qué se está mostrando, para que
            # el panel pueda avisar cuando la vista no es de 5 min.
            ref_txt = None
            curva_5min = True
            nota = None
            if periodo in ("today", "week"):
                # el portal solo guarda la curva de 5 min del dia en curso;
                # para dias pasados se usan los totales del mes
                if periodo == "today" and paso_n == 0:
                    serie = deye.serie_dia(sid)
                    ref_txt = f"{hoy:%Y-%m-%d}"
                elif periodo == "today":
                    # DIA PASADO: el portal ignora cualquier fecha en
                    # `day/overview` (siempre devuelve hoy) y `/record` responde
                    # 500, asi que la curva de 5 min de dias anteriores NO existe
                    # por API. Lo que si hay es el total del dia en
                    # `power/{sid}/stats/month`. Se devuelve un punto por dia
                    # alrededor de la fecha elegida, sin recortar el eje.
                    ref_dia = hoy - timedelta(days=abs(paso_n))
                    ref_txt = f"{ref_dia:%Y-%m-%d}"
                    curva_5min = False
                    nota = ("Deye no publica la curva de 5 min de días pasados; "
                            "se muestra el total del día")
                    for x in deye.historico_dias(sid, ref_dia.year, ref_dia.month):
                        # solo los dias que caen en la semana que termina en la
                        # fecha elegida (la flecha mueve de a UN dia)
                        desde = f"{ref_dia - timedelta(days=6):%Y-%m-%d}"
                        if not (desde <= x["fecha"] <= f"{ref_dia:%Y-%m-%d}"):
                            continue
                        serie.append({
                            "time": x["fecha"],
                            "pvEnergy": x.get("solar_kwh"),
                            "consumoEnergy": x.get("consumo_kwh"),
                            "bateriaCharge": x.get("carga_kwh"),
                            "bateriaDischarge": x.get("descarga_kwh"),
                        })
                elif periodo == "week":
                    # SEMANA REAL: los ultimos 7 dias, un punto por dia.
                    # Antes con paso=0 caia en la rama de "today" y la vista
                    # Semana dibujaba la MISMA curva del dia en curso.
                    ref = hoy - timedelta(days=7 * abs(paso_n))
                    vistos: dict[str, dict] = {}
                    for dias, desde in ((7, ref - timedelta(days=6)),
                                        (7, ref - timedelta(days=13))):
                        for x in deye.historico_dias(sid, desde.year, desde.month):
                            vistos[x["fecha"]] = x
                        if len(vistos) >= dias:
                            break
                    for x in sorted(vistos.values(), key=lambda y: y["fecha"]):
                        if x["fecha"] < f"{ref - timedelta(days=6):%Y-%m-%d}":
                            continue
                        serie.append({
                            "time": x["fecha"],
                            "pvEnergy": x.get("solar_kwh"),
                            "consumoEnergy": x.get("consumo_kwh"),
                            "bateriaCharge": x.get("carga_kwh"),
                            "bateriaDischarge": x.get("descarga_kwh"),
                        })
            elif periodo == "month":
                # un punto por dia del mes desplazado
                ref = hoy
                if paso_n:
                    m = hoy.month - abs(paso_n)
                    a = hoy.year
                    while m < 1:
                        m += 12
                        a -= 1
                    ref = date(a, m, 1)
                for x in deye.historico_dias(sid, ref.year, ref.month):
                    serie.append({
                        "time": x["fecha"],
                        "pvEnergy": x.get("solar_kwh"),
                        "consumoEnergy": x.get("consumo_kwh"),
                        "bateriaCharge": x.get("carga_kwh"),
                        "bateriaDischarge": x.get("descarga_kwh"),
                    })
            elif periodo == "year":
                anio_sel = (anio - abs(paso_n)) if anio else (hoy.year - abs(paso_n))
                for x in deye.historico_year(sid, anio_sel):
                    serie.append({
                        "time": x["clave"],
                        "pvEnergy": x.get("solar_kwh"),
                        "consumoEnergy": x.get("consumo_kwh"),
                        "bateriaCharge": x.get("carga_kwh"),
                        "bateriaDischarge": x.get("descarga_kwh"),
                    })
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)

        def _hay_dy(campo):
            return any(x.get(campo) is not None for x in serie)
        campos = []
        if _hay_dy("pvPower"):
            campos.append({"campo": "pvPower", "nombre": "Generación solar",
                           "unidad": "kW", "color": "#9333EA"})
        if _hay_dy("consumoPower"):
            campos.append({"campo": "consumoPower", "nombre": "Consumo",
                           "unidad": "kW", "color": "#2563EB"})
        if _hay_dy("redPower"):
            campos.append({"campo": "redPower", "nombre": "Red",
                           "unidad": "kW", "color": "#2CA089"})
        if _hay_dy("bateriaPower"):
            campos.append({"campo": "bateriaPower", "nombre": "Batería",
                           "unidad": "kW", "color": "#7C3AED"})
        # vistas agregadas: energia del dia/mes en kWh
        if _hay_dy("pvEnergy"):
            campos.append({"campo": "pvEnergy", "nombre": "Generación",
                           "unidad": "kWh", "color": "#9333EA"})
        if _hay_dy("consumoEnergy"):
            campos.append({"campo": "consumoEnergy", "nombre": "Consumo",
                           "unidad": "kWh", "color": "#2563EB"})
        if _hay_dy("bateriaCharge"):
            campos.append({"campo": "bateriaCharge", "nombre": "Carga batería",
                           "unidad": "kWh", "color": "#059669"})
        # vista agregada: energia del dia/mes en kWh
        if _hay_dy("pvEnergy"):
            campos.append({"campo": "pvEnergy", "nombre": "Generación",
                           "unidad": "kWh", "color": "#9333EA"})
        if _hay_dy("consumoEnergy"):
            campos.append({"campo": "consumoEnergy", "nombre": "Consumo",
                           "unidad": "kWh", "color": "#2563EB"})
        if _hay_dy("bateriaCharge"):
            campos.append({"campo": "bateriaCharge", "nombre": "Carga batería",
                           "unidad": "kWh", "color": "#059669"})
        if _hay_dy("bateriaDischarge"):
            campos.append({"campo": "bateriaDischarge", "nombre": "Descarga batería",
                           "unidad": "kWh", "color": "#7C3AED"})
        if not campos:
            campos.append({"campo": "pvPower", "nombre": "Generación solar",
                           "unidad": "kW", "color": "#9333EA"})
        atras = {"hasta": ref_txt, "curva_5min": curva_5min, "nota": nota}
        return JSONResponse({"serie": serie, "campos": campos,
                             "proveedor": "deye", "atras": atras})
    try:
        plant_id = int(plant_id)
    except ValueError:
        return JSONResponse({"error": "Planta inválida"}, status_code=400)
    """Serie temporal de potencia (producción/consumo/red/batería).

    Fuente `noor` (por defecto): histórico real cada 5 min desde la nube
    (`data/chart/getChartData` con type=1001, 288 puntos/día).
    Fuente `local`: snapshots propios guardados en `historial_local.db`.
    `anio`: año concreto para la vista anual (por defecto, el año en curso).
    """
    requiere_modulo(request, "monitoreo")
    try:
        from . import noor
        serial = _serial_inversor(plant_id)
        if not serial:
            return JSONResponse({"serie": [], "campos": []})

        # TODOS los equipos de la planta: si hay master + esclavos, la curva del
        # cliente es la SUMA de las series, no la del primero. Leer un solo
        # serial dibujaba una casa de 3 inversores con un tercio de su potencia.
        seriales_planta: list[str] = []
        try:
            for d in _noor_dispositivos(plant_id):
                _sn = d.get("deviceSn") or d.get("dataLoggerSn") or ""
                if _sn and _sn not in seriales_planta:
                    seriales_planta.append(_sn)
        except Exception:  # noqa: BLE001
            seriales_planta = []
        if serial not in seriales_planta:
            seriales_planta.insert(0, serial)

        def _serie_multi(desde: datetime, hasta: datetime) -> list[dict]:
            """Suma en el tiempo las series de todos los equipos de la planta.

            Solo se SUMAN las magnitudes de potencia/energía (PV, carga, red,
            batería…). Los campos de ESTADO —SOC, voltaje, SOH— NO se suman: el
            SOC es un porcentaje de cada batería, y sumarlo daba 200% (3
            inversores × ~67%). Para esos se toma el MÍNIMO del banco, que es el
            valor más conservador y el que ve el usuario en la app.
            """
            # campos que NUNCA se suman
            NO_SUMAR = ("soc", "soh", "voltage", "current", "temp", "porcentaje")
            acumulado: dict[str, dict] = {}
            # para los campos de estado se guarda el mínimo aparte
            minimos: dict[str, dict] = {}
            for _sn in seriales_planta:
                try:
                    serie_sn = _serie_cacheada(_sn, desde, hasta)
                except Exception:  # noqa: BLE001 - un equipo caído no tira la serie
                    serie_sn = []
                for pt in serie_sn:
                    t = str(pt.get("time") or "")
                    if not t:
                        continue
                    fila = acumulado.setdefault(t, {"time": pt.get("time")})
                    mins = minimos.setdefault(t, {})
                    for k, v in pt.items():
                        if k == "time" or v is None:
                            continue
                        try:
                            val = float(v)
                        except (TypeError, ValueError):
                            continue
                        if any(s in k.lower() for s in NO_SUMAR):
                            # mínimo del banco, no suma
                            mins[k] = val if k not in mins else min(mins[k], val)
                            continue
                        fila[k] = round((fila.get(k) or 0.0) + val, 3)
            # volcar los mínimos en su fila
            for t, mins in minimos.items():
                fila = acumulado.get(t)
                if not fila:
                    continue
                for k, v in mins.items():
                    fila[k] = round(v, 3)
            salida = list(acumulado.values())
            salida.sort(key=lambda x: str(x.get("time") or ""))
            return salida

        hoy = datetime.now()
        # desplazamiento hacia atras elegido con las flechas
        paso_n = abs(int(paso or 0))
        ref = hoy
        if paso_n:
            if periodo == "week":
                ref = hoy - timedelta(days=7 * paso_n)
            elif periodo == "month":
                m = hoy.month - paso_n
                a = hoy.year
                while m < 1:
                    m += 12
                    a -= 1
                ref = hoy.replace(year=a, month=m, day=1)
            elif periodo == "year":
                ref = hoy.replace(year=max(2000, hoy.year - paso_n), month=1, day=1)
            else:  # today
                ref = hoy - timedelta(days=paso_n)

        def _rango(desde: datetime, hasta: datetime):
            return (f"{desde:%Y-%m-%d} 00:00:00", f"{hasta:%Y-%m-%d} 23:59:59")

        serie_salida: list[dict] = []
        if fuente != "local":
            if periodo == "week":
                serie_salida = _serie_multi(ref - timedelta(days=6), ref)
            elif periodo == "month":
                ultimo = (ref.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
                serie_salida = _serie_multi(ref.replace(day=1), min(ultimo, hoy if paso_n == 0 else ultimo))
            elif periodo == "year":
                # año concreto (por defecto el actual); nunca más allá de hoy
                anio_ref = anio if anio else ref.year
                ini_anio = datetime(anio_ref, 1, 1)
                fin_anio = min(datetime(anio_ref, 12, 31), hoy)
                if ini_anio > hoy:
                    serie_salida = []
                else:
                    serie_salida = _serie_multi(ini_anio, fin_anio)
            else:
                serie_salida = _serie_multi(ref, ref)

        # Si Noor no trajo nada, caer al historial propio
        if not serie_salida:
            ref_final = ref if ref is not None else hoy
            if periodo == "week":
                ini = ref_final - timedelta(days=6)
            elif periodo in ("month", "year"):
                ini = ref_final.replace(day=1)
            else:
                ini = ref_final
            filas = _historial_planta(serial, *_rango(ini, ref_final))

            def kw(v):
                return round(v / 1000, 3) if v is not None else None

            serie_salida = [
                {
                    "time": f["timestamp"],
                    "loadPower": kw(f["carga_w"]),
                    "epsLoadPower": kw(f["eps_w"]),
                    "externalLoadPower": kw(f["external_w"]),
                    "pvPower": kw(f["pv_w"]),
                    "gridPower": kw(f["red_w"]),
                    "batteryPower": kw(f["bateria_w"]),
                    "batteryVoltage": f["bat_voltage"],
                    "batteryCurrent": f["bat_current"],
                    "soc": f["soc"],
                    "requestChargeCurrent": f["charge_current"],
                    "requestDisChargeCurrent": f["discharge_current"],
                }
                for f in filas
            ]

        campos = [{"campo": c[0], "nombre": c[3], "unidad": c[4], "color": c[5]}
                  for c in CAMPOS_NOOR]
        # --- Energía FV generada (kWh) ---
        # Noor NO entrega la serie horaria de `pvEnergyGenerated` (siempre 0 en
        # todos los equipos probados). Lo que sí da es el ACUMULADO del día en
        # `pvElectrical` (queryType=1). Se reparte ese total entre los puntos
        # del día en proporción a la potencia PV de cada instante, y se va
        # acumulando: así la curva empieza en 0 y termina en el total real.
        try:
            serie_salida = _anexar_energia_fv(serie_salida, serial, datetime.now())
        except Exception:  # noqa: BLE001 - sin energía, la gráfica sigue igual
            pass
        return JSONResponse({"serie": serie_salida, "campos": campos, "serial": serial})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)


@app.get("/api/monitoreo/planta/{plant_id}/precarga")
def api_monitoreo_precarga_estado(plant_id: int, request: Request) -> JSONResponse:
    """Estado de la precarga del año en curso para esta planta."""
    requiere_modulo(request, "monitoreo")
    try:
        serial = _serial_inversor(plant_id)
        if not serial:
            return JSONResponse({"serial": "", "total": 0, "listos": 0, "pendientes": 0})
        hoy = datetime.now()
        desde = hoy.replace(month=1, day=1)
        faltan = _dias_faltantes(serial, desde, hoy)
        total = (hoy.date() - desde.date()).days + 1
        return JSONResponse({
            "serial": serial,
            "total": total,
            "listos": total - len(faltan),
            "pendientes": len(faltan),
            "completo": not faltan,
        })
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)


@app.get("/api/monitoreo/planta/{plant_id}/anios")
def api_monitoreo_anios(plant_id: str, request: Request) -> JSONResponse:
    if str(plant_id).startswith(("lv", "dy", "sl")):
        return JSONResponse({"anios": [], "sin_historial": True})
    """Años con histórico disponible en Noor, del más reciente al más viejo.

    Se cachea 1 día: la detección son varias llamadas a la API y tardaba 14 s.
    """
    requiere_modulo(request, "monitoreo")
    from . import cache_noor
    try:
        serial = _serial_inversor(plant_id)
        if not serial:
            return JSONResponse({"anios": []})
        clave = f"anios_{serial}"
        guardado = cache_noor.get(clave, 24 * 3600)
        if guardado is not None:
            return JSONResponse({"anios": guardado})
        hoy = datetime.now()
        anios = [hoy.year]     # el año en curso siempre existe
        # Noor no guarda histórico anterior a 2026: se comprueba un día de cada
        # año y sólo se ofrece si trae valores reales (no ceros ni filas vacías)
        for anio in range(hoy.year - 1, hoy.year - 5, -1):
            try:
                puntos = _noor_rango(serial, datetime(anio, 10, 15), datetime(anio, 10, 15))
            except Exception:  # noqa: BLE001
                puntos = []
            if any((p.get("pvPower") or 0) > 0.05 or (p.get("loadPower") or 0) > 0.05
                   for p in puntos):
                anios.append(anio)
        cache_noor.set(clave, anios)
        return JSONResponse({"anios": anios})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"anios": [datetime.now().year], "error": str(exc)})


# una precarga por serial: {serial: {estado, hechos, total}}
_PRECARGAS: dict = {}


def _precargar_anio(serial: str) -> None:
    """Llena el caché del año en curso, de lo más reciente a lo más viejo."""
    estado = _PRECARGAS.setdefault(serial, {})
    try:
        hoy = datetime.now()
        desde = hoy.replace(month=1, day=1)
        faltan = _dias_faltantes(serial, desde, hoy)
        estado.update({"total": len(faltan), "hechos": 0, "estado": "corriendo"})
        # de lo más reciente hacia atrás: lo útil queda primero
        faltan.sort(reverse=True)
        while faltan:
            bloque = faltan[:LIMITE_DIAS_NOOR]
            inicio = datetime.combine(min(bloque), datetime.min.time())
            fin = datetime.combine(max(bloque), datetime.min.time())
            obtenido = _noor_rango(serial, inicio, fin)
            por_dia: dict = {}
            for pt in obtenido:
                por_dia.setdefault(str(pt["time"])[:10], []).append(pt)
            from . import cache_noor
            for d in bloque:
                cache_noor.set(_clave_dia(serial, d), por_dia.get(f"{d:%Y-%m-%d}", []))
            faltan = faltan[len(bloque):]
            estado["hechos"] = estado.get("total", 0) - len(faltan)
        estado["estado"] = "listo"
    except Exception as exc:  # noqa: BLE001 - la precarga nunca debe romper nada
        estado["estado"] = f"error: {exc}"


# ------------------------------------------------- precarga global (todas)
_GLOBAL = {"estado": "idle", "plantas": 0, "hechas": 0, "serial": "", "dias": 0,
           "dias_hechos": 0, "iniciada": None}


def _seriales_de_todas() -> list[tuple[str, str]]:
    """[(serial, nombre)] de todas las plantas, una por planta."""
    from . import noor
    salida: list[tuple[str, str]] = []
    try:
        for p in noor.lista_plantas():
            pid = p.get("id")
            if not pid:
                continue
            try:
                sn = _serial_inversor(int(pid))
            except Exception:  # noqa: BLE001
                sn = ""
            if sn:
                salida.append((sn, p.get("plantName") or str(pid)))
    except Exception:  # noqa: BLE001
        pass
    return salida


def _precargar_todas() -> None:
    """Llena el caché de TODAS las plantas, de la más reciente hacia atrás.

    Se ejecuta en un hilo de fondo al arrancar el servidor y bajo demanda. Con el
    caché lleno, entrar a una planta muestra la gráfica al instante en vez de
    esperar ~95 s de consultas a Noor.
    """
    from . import cache_noor
    hoy = datetime.now()
    desde = hoy.replace(month=1, day=1)
    _GLOBAL.update({"estado": "corriendo", "hechas": 0, "dias": 0,
                    "dias_hechos": 0, "iniciada": datetime.now().isoformat(timespec="seconds")})
    seriales = _seriales_de_todas()
    _GLOBAL["plantas"] = len(seriales)
    for serial, nombre in seriales:
        if _GLOBAL.get("estado") == "cancelado":
            return
        # Si el usuario está abriendo el mapa, la precarga cede el paso: sus
        # llamadas a Noor ocupan conexiones y el mapa tardaba 10-25 s.
        while _PRECARGA_PAUSA.is_set() and _GLOBAL.get("estado") != "cancelado":
            time.sleep(0.3)
        _GLOBAL["serial"] = nombre
        try:
            # primero el día de hoy y la semana: es lo que se mira al entrar.
            # Se usa _serie_cacheada (no _noor_rango) porque es la que GUARDA
            # cada día en el caché; _noor_rango solo devuelve los puntos.
            for rango_ini in (hoy, hoy - timedelta(days=6)):
                try:
                    _serie_cacheada(serial, rango_ini, hoy)
                except Exception:  # noqa: BLE001
                    pass
            faltan = _dias_faltantes(serial, desde, hoy)
            _GLOBAL["dias"] += len(faltan)
            faltan.sort(reverse=True)          # lo reciente primero
            while faltan:
                bloque = faltan[:LIMITE_DIAS_NOOR]
                inicio = datetime.combine(min(bloque), datetime.min.time())
                fin = datetime.combine(max(bloque), datetime.min.time())
                # _serie_cacheada guarda cada día en caché_noor.db
                try:
                    _serie_cacheada(serial, inicio, fin)
                except Exception:  # noqa: BLE001 - un bloque caído no tira el resto
                    pass
                faltan = faltan[len(bloque):]
                _GLOBAL["dias_hechos"] += len(bloque)
                # pausa corta para no saturar la API de Noor
                time.sleep(0.25)
        except Exception:  # noqa: BLE001 - una planta caída no detiene el resto
            _GLOBAL["errores"] = int(_GLOBAL.get("errores") or 0) + 1
        _GLOBAL["hechas"] += 1
    # si fallaron todas, se marca error; si fallaron algunas, queda listo igual
    if _GLOBAL.get("errores") and _GLOBAL["errores"] >= max(1, _GLOBAL.get("plantas", 0)):
        _GLOBAL.update({"estado": "error", "serial": ""})
    else:
        _GLOBAL.update({"estado": "listo", "serial": ""})


@app.post("/api/monitoreo/precarga-todas")
def api_precarga_todas(request: Request) -> JSONResponse:
    """Lanza la precarga de todas las plantas (en segundo plano)."""
    requiere_modulo(request, "monitoreo")
    requiere_editar(request, "monitoreo")
    from threading import Thread
    if _GLOBAL.get("estado") == "corriendo":
        return JSONResponse({"ok": True, "ya_corria": True, **_GLOBAL})
    _GLOBAL.update({"estado": "corriendo", "hechas": 0, "dias": 0, "dias_hechos": 0})
    Thread(target=_precargar_todas, daemon=True).start()
    return JSONResponse({"ok": True})


@app.get("/api/monitoreo/precarga-todas")
def api_precarga_todas_estado() -> JSONResponse:
    """Progreso de la precarga global."""
    return JSONResponse(dict(_GLOBAL))


@app.post("/api/monitoreo/precarga-todas/cancelar")
def api_precarga_todas_cancelar(request: Request) -> JSONResponse:
    requiere_modulo(request, "monitoreo")
    requiere_editar(request, "monitoreo")
    if _GLOBAL.get("estado") == "corriendo":
        _GLOBAL["estado"] = "cancelado"
    return JSONResponse({"ok": True})


@app.post("/api/monitoreo/planta/{plant_id}/precarga")
def api_monitoreo_precarga(plant_id: str, request: Request) -> JSONResponse:
    """Lanza (en segundo plano) la precarga del año para esta planta."""
    if str(plant_id).startswith(("lv", "dy", "sl")):
        return JSONResponse({"ok": True, "sin_historial": True})
    requiere_modulo(request, "monitoreo")
    from threading import Thread
    try:
        serial = _serial_inversor(plant_id)
        if not serial:
            return JSONResponse({"ok": False, "error": "sin inversor"}, status_code=404)
        actual = _PRECARGAS.get(serial) or {}
        if actual.get("estado") == "corriendo":
            return JSONResponse({"ok": True, "ya_corria": True})
        hoy = datetime.now()
        pendientes = len(_dias_faltantes(serial, hoy.replace(month=1, day=1), hoy))
        if pendientes == 0:
            return JSONResponse({"ok": True, "completo": True, "pendientes": 0})
        _PRECARGAS[serial] = {"estado": "corriendo", "total": pendientes, "hechos": 0}
        Thread(target=_precargar_anio, args=(serial,), daemon=True).start()
        return JSONResponse({"ok": True, "pendientes": pendientes})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)


@app.get("/api/monitoreo/planta/{plant_id}/precarga/progreso")
def api_monitoreo_precarga_progreso(plant_id: str, request: Request) -> JSONResponse:
    """Progreso de la precarga en curso."""
    if str(plant_id).startswith(("lv", "dy", "sl")):
        return JSONResponse({"activo": False, "pct": 0, "sin_historial": True})
    requiere_modulo(request, "monitoreo")
    try:
        serial = _serial_inversor(plant_id)
        est = _PRECARGAS.get(serial) or {}
        return JSONResponse({
            "estado": est.get("estado", "sin_iniciar"),
            "hechos": est.get("hechos", 0),
            "total": est.get("total", 0),
        })
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)


@app.get("/api/monitoreo/contratos")
def api_monitoreo_contratos(request: Request) -> JSONResponse:
    """Contratos activos de la BD, para el selector de vinculación."""
    requiere_modulo(request, "monitoreo")
    with db.sesion() as conn:
        filas = conn.execute(
            "SELECT nic, razon_social, nombre_normalizado FROM contratos "
            "WHERE estado = 'agregado' ORDER BY nombre_normalizado").fetchall()
    return JSONResponse({"contratos": [
        {"nic": f["nic"],
         "nombre": f["nombre_normalizado"] or f["razon_social"] or f["nic"]}
        for f in filas]})


@app.post("/api/monitoreo/vincular")
async def api_monitoreo_vincular(request: Request) -> JSONResponse:
    """Vincula una planta Noor a un contrato (una planta = un único contrato)."""
    requiere_modulo(request, "monitoreo")
    requiere_editar(request, "monitoreo")
    try:
        cuerpo = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "JSON inválido"}, status_code=400)
    plant_id = cuerpo.get("noor_plant_id")
    contrato_nic = cuerpo.get("contrato_nic")
    if (not isinstance(plant_id, int) or isinstance(plant_id, bool)
            or not isinstance(contrato_nic, str) or not contrato_nic):
        return JSONResponse({"ok": False, "error": "Faltan noor_plant_id o contrato_nic"},
                            status_code=400)
    with db.sesion() as conn:
        existe = conn.execute(
            "SELECT 1 FROM contratos WHERE nic = ? AND estado = 'agregado'",
            (contrato_nic,)).fetchone()
        if not existe:
            return JSONResponse({"ok": False, "error": "Contrato no encontrado"},
                                status_code=404)
        conn.execute("UPDATE contratos SET noor_plant_id = NULL WHERE noor_plant_id = ?",
                     (plant_id,))
        conn.execute("UPDATE contratos SET noor_plant_id = ? WHERE nic = ?",
                     (plant_id, contrato_nic))

        # Coordenadas al vincular: manda la del PROYECTO elegido. Si el contrato
        # aún no tiene ubicación, se copia la del proyecto vinculado; si el
        # proyecto no la tiene, se conserva la que ya traía el contrato (de Noor).
        coord = conn.execute(
            "SELECT latitud, longitud FROM proyectos WHERE nic = ?"
            " AND latitud IS NOT NULL AND longitud IS NOT NULL"
            " ORDER BY id DESC LIMIT 1", (contrato_nic,)).fetchone()
        if coord and coord[0] is not None and coord[1] is not None:
            conn.execute("UPDATE contratos SET latitud = ?, longitud = ? WHERE nic = ?",
                         (coord[0], coord[1], contrato_nic))
            db.log_evento(conn, "info",
                          f"Coordenadas del proyecto aplicadas al contrato {contrato_nic}")

        # marcar la planta como vinculada en `plantas_noor`: si no, sigue
        # apareciendo en el mapa con el pin de "sin vincular" y en la próxima
        # carga se guarda otra vez como libre, duplicando el marcador.
        try:
            conn.execute(
                "UPDATE plantas_noor SET vinculado = 1, nic = ? WHERE plant_id = ?",
                (contrato_nic, plant_id))
        except Exception:  # noqa: BLE001 - la tabla puede no tener la fila
            pass

        db.log_evento(conn, "info", f"Planta Noor {plant_id} vinculada al contrato {contrato_nic}")
        conn.commit()
    return JSONResponse({"ok": True})


# ----------------------------------------------------- solicitudes de cotización
@app.get("/solicitudes")
def solicitudes_lista(request: Request):
    requiere_modulo(request, "solicitudes")
    with db.sesion() as conn:
        lista = db.lista_solicitudes(conn)
    return templates.TemplateResponse(request, "solicitudes.html", {
        "activo": "solicitudes", "solicitudes": lista,
        "mensaje": request.query_params.get("mensaje", ""),
    })


@app.get("/solicitudes/nueva")
def solicitud_nueva(request: Request):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        numero = db._siguiente_numero_solicitud(conn)
    return templates.TemplateResponse(request, "solicitud_editar.html", {
        "activo": "solicitudes", "solicitud": None, "nuevo": True, "numero": numero,
    })


@app.post("/solicitudes")
def solicitud_crear(request: Request, nombre: str = Form(""), fecha: str = Form("")):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    if not nombre.strip():
        return RedirectResponse("/solicitudes/nueva?mensaje=nombre", status_code=303)
    with db.sesion() as conn:
        sid = db.crear_solicitud(conn, {"nombre": nombre, "fecha": fecha})
        db.log_evento(conn, "info", f"Solicitud de cotización creada: {nombre.strip()}")
    return RedirectResponse(f"/solicitudes/{sid}", status_code=303)


@app.get("/solicitudes/{sid:int}")
def solicitud_editar(request: Request, sid: int):
    requiere_modulo(request, "solicitudes")
    with db.sesion() as conn:
        s = db.obtener_solicitud(conn, sid)
        if not s:
            raise HTTPException(404, "Solicitud no encontrada")
        materiales = db.lista_materiales(conn, solo_activos=True)
    return templates.TemplateResponse(request, "solicitud_editar.html", {
        "activo": "solicitudes", "solicitud": s, "materiales": materiales,
        "mensaje": request.query_params.get("mensaje", ""),
    })


@app.post("/solicitudes/{sid:int}")
def solicitud_actualizar(request: Request, sid: int, nombre: str = Form(""),
                         fecha: str = Form(""), moneda: str = Form("RD$"),
                         solicitado_por: str = Form(""), correo: str = Form(""),
                         direccion: str = Form("")):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        db.actualizar_solicitud(conn, sid, {
            "nombre": nombre, "fecha": fecha, "moneda": moneda,
            "solicitado_por": solicitado_por, "correo": correo,
            "direccion": direccion})
        db.log_evento(conn, "info", f"Solicitud {sid} actualizada")
    return RedirectResponse(f"/solicitudes/{sid}?mensaje=guardado", status_code=303)


@app.post("/solicitudes/{sid:int}/items")
async def solicitud_items_guardar(request: Request, sid: int):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    try:
        cuerpo = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "JSON inválido"}, status_code=400)
    with db.sesion() as conn:
        if not db.obtener_solicitud(conn, sid):
            return JSONResponse({"ok": False, "error": "Solicitud no encontrada"},
                                status_code=404)
        db.guardar_items_solicitud(conn, sid, cuerpo.get("items") or [])
        db.log_evento(conn, "info", f"Solicitud {sid} actualizada",
                      f"{len(cuerpo.get('items') or [])} renglones")
    return JSONResponse({"ok": True})


@app.post("/solicitudes/{sid:int}/eliminar")
def solicitud_eliminar(request: Request, sid: int):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        db.eliminar_solicitud(conn, sid)
        db.log_evento(conn, "info", f"Solicitud {sid} eliminada")
    return RedirectResponse("/solicitudes?mensaje=eliminado", status_code=303)


@app.get("/solicitudes/{sid:int}.pdf")
def solicitud_pdf(request: Request, sid: int):
    requiere_modulo(request, "solicitudes")
    from . import solicitud_pdf as spdf

    with db.sesion() as conn:
        s = db.obtener_solicitud(conn, sid)
        if not s:
            raise HTTPException(404, "Solicitud no encontrada")
    pdf = spdf.generar(s)
    nombre = (s.get("numero") or "solicitud").replace("/", "-")
    return Response(pdf, media_type="application/pdf", headers={
        "Cache-Control": "no-store",
        "Content-Disposition": _descarga(f"{nombre}.pdf", inline=True),
    })


# ------------------------------------------------ suplidores (comparación de precios)
@app.get("/solicitudes/suplidores")
def suplidores_lista(request: Request):
    requiere_modulo(request, "solicitudes")
    with db.sesion() as conn:
        suplidores = db.lista_suplidores(conn)
    return templates.TemplateResponse(request, "suplidores.html", {
        "activo": "suplidores", "suplidores": suplidores,
        "mensaje": request.query_params.get("mensaje", ""),
    })


@app.post("/solicitudes/suplidores")
def suplidores_guardar(request: Request, nombre: str = Form(""), nota: str = Form(""),
                       sid: int = Form(0)):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    nombre = (nombre or "").strip()
    if not nombre:
        return RedirectResponse("/solicitudes/suplidores?mensaje=nombre", status_code=303)
    with db.sesion() as conn:
        db.guardar_suplidor(conn, nombre, nota, sid=sid or None)
        db.log_evento(conn, "info",
                      f"Suplidor {'actualizado' if sid else 'creado'}: {nombre}")
    return RedirectResponse("/solicitudes/suplidores?mensaje=guardado", status_code=303)


@app.post("/solicitudes/suplidores/{sup_id:int}/eliminar")
def suplidores_eliminar(request: Request, sup_id: int):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        db.eliminar_suplidor(conn, sup_id)
        db.log_evento(conn, "info", f"Suplidor {sup_id} eliminado")
    return RedirectResponse("/solicitudes/suplidores?mensaje=eliminado", status_code=303)


@app.get("/solicitudes/comparar")
def comparar_lista(request: Request, suplidor_id: int = 0):
    """Compara precios por material: qué dio cada suplidor y en qué solicitudes se usó."""
    requiere_modulo(request, "solicitudes")
    with db.sesion() as conn:
        suplidores = db.lista_suplidores(conn)
        filas = db.comparacion_precios(conn, suplidor_id or None)
    # agrupar por material
    grupos = []
    posicion = {}
    for f in filas:
        mid = f["material_id"]
        if mid not in posicion:
            posicion[mid] = len(grupos)
            grupos.append({"material": f["material"], "unidad": f["unidad"],
                           "precios": [], "solicitudes": f["solicitudes"]})
        grupos[posicion[mid]]["precios"].append(f)
    return templates.TemplateResponse(request, "comparar.html", {
        "activo": "comparar", "suplidores": suplidores, "grupos": grupos,
        "suplidor_id": suplidor_id or 0,
    })


# ------------------------------------------------ precios (submódulo)
@app.get("/solicitudes/precios")
def precios_lista(request: Request):
    requiere_modulo(request, "solicitudes")
    with db.sesion() as conn:
        materiales = db.lista_materiales(conn)
        suplidores = db.lista_suplidores(conn)
    return templates.TemplateResponse(request, "precios.html", {
        "activo": "precios", "materiales": materiales, "suplidores": suplidores,
        "mensaje": request.query_params.get("mensaje", ""),
    })


@app.get("/api/solicitudes/materiales")
def api_materiales(request: Request, q: str = ""):
    requiere_modulo(request, "solicitudes")
    with db.sesion() as conn:
        filas = db.lista_materiales(conn, solo_activos=True)
    if q.strip():
        palabras = [p for p in q.lower().split() if p]
        filas = [f for f in filas if all(p in f["nombre"].lower() for p in palabras)]
    return JSONResponse({"items": [
        {"id": f["id"], "nombre": f["nombre"], "precio": f["precio"],
         "promedio": f["promedio"], "unidad": f["unidad"]} for f in filas]})


@app.post("/solicitudes/precios")
def precios_guardar(request: Request, nombre: str = Form(""), precio: str = Form(""),
                    unidad: str = Form("Unidad"), factor: str = Form("1.18"),
                    suplidor_id: int = Form(0)):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    if not nombre.strip():
        return RedirectResponse("/solicitudes/precios?mensaje=nombre", status_code=303)
    with db.sesion() as conn:
        if any(m["nombre"] == nombre.strip() for m in db.lista_materiales(conn)):
            return RedirectResponse("/solicitudes/precios?mensaje=duplicado", status_code=303)
        db.guardar_material(conn, {"nombre": nombre, "precio": precio,
                                   "unidad": unidad, "factor": factor,
                                   "suplidor_id": suplidor_id or None})
        db.log_evento(conn, "info", f"Material agregado: {nombre.strip()}")
    return RedirectResponse("/solicitudes/precios?mensaje=guardado", status_code=303)


@app.post("/solicitudes/precios/{mid:int}/precio")
def precio_nuevo(request: Request, mid: int, precio: str = Form(""),
                 factor: str = Form("1.18"), suplidor_id: int = Form(0)):
    """Agrega una entrada nueva al histórico (no pisa la anterior)."""
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        db.agregar_precio(conn, mid, precio, factor, suplidor_id=suplidor_id or None)
        db.log_evento(conn, "info", f"Precio actualizado (material {mid})", f"RD$ {precio}")
    return RedirectResponse("/solicitudes/precios?mensaje=guardado", status_code=303)


@app.post("/solicitudes/precios/{mid:int}/promediar")
def precio_promediar(request: Request, mid: int):
    """Fija como precio vigente el promedio del histórico (como una entrada más)."""
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        fila = conn.execute("SELECT AVG(precio) AS p FROM material_precios WHERE material_id=?",
                            (mid,)).fetchone()
        if not fila or fila["p"] is None:
            return RedirectResponse("/solicitudes/precios?mensaje=sin-precios", status_code=303)
        prom = float(fila["p"])
        db.agregar_precio(conn, mid, prom)
        db.log_evento(conn, "info", f"Precio promediado (material {mid})", f"RD$ {prom:.2f}")
    return RedirectResponse("/solicitudes/precios?mensaje=promedio", status_code=303)


@app.post("/solicitudes/precios/{mid:int}/eliminar")
def precio_eliminar(request: Request, mid: int):
    requiere_modulo(request, "solicitudes")
    requiere_editar(request, "solicitudes")
    with db.sesion() as conn:
        db.eliminar_material(conn, mid)
        db.log_evento(conn, "info", f"Material eliminado (id {mid})")
    return RedirectResponse("/solicitudes/precios?mensaje=eliminado", status_code=303)
