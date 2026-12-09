#!/usr/bin/env bash
# Actualiza y reinicia el panel de Enpower Solar.
#
# Uso:   bash actualizar.sh
#
# Hace, en orden:
#   1. para el servidor si esta corriendo
#   2. trae el codigo nuevo de git
#   3. comprueba las credenciales del .env
#   4. arranca uvicorn escuchando en RED (0.0.0.0) para que entren las demas PCs
#
set -u

# ---------- configuracion ----------
DIR="$(cd "$(dirname "$0")" && pwd)"
PUERTO="${PUERTO:-8000}"
RAMA="${RAMA:-main}"

cd "$DIR" || { echo "No puedo entrar en $DIR"; exit 1; }

verde()  { printf '\033[32m%s\033[0m\n' "$*"; }
rojo()   { printf '\033[31m%s\033[0m\n' "$*"; }
amar()   { printf '\033[33m%s\033[0m\n' "$*"; }

echo "=================================================="
echo " Enpower Solar · actualizacion del panel"
echo " carpeta: $DIR"
echo "=================================================="
echo

# ---------- 1. parar el servidor anterior ----------
echo "[1/5] Parando el servidor anterior..."

# procesos uvicorn de este proyecto
PIDS=$(pgrep -f "uvicorn app.dashboard:app" 2>/dev/null || true)
if [ -n "$PIDS" ]; then
    kill $PIDS 2>/dev/null || true
    sleep 2
    # si no muere, forzar
    PIDS2=$(pgrep -f "uvicorn app.dashboard:app" 2>/dev/null || true)
    [ -n "$PIDS2" ] && kill -9 $PIDS2 2>/dev/null || true
    verde "  servidor anterior detenido"
else
    echo "  no habia ninguno corriendo"
fi

# liberar el puerto si quedo algo pegado
if command -v fuser >/dev/null 2>&1; then
    fuser -k "${PUERTO}/tcp" 2>/dev/null || true
fi

# ---------- 2. traer codigo nuevo ----------
echo
echo "[2/5] Trayendo el codigo nuevo de git..."
if [ -d .git ]; then
    git -c credential.helper=manager fetch origin "$RAMA" 2>&1 | sed 's/^/  /'
    if ! git -c credential.helper=manager pull --ff-only origin "$RAMA" 2>&1 | sed 's/^/  /'; then
        rojo "  No pude actualizar (¿cambios locales?). Sigo con lo que hay."
    fi
    echo "  commit actual: $(git log --oneline -1)"
else
    amar "  esta carpeta no es un repositorio git, salto este paso"
fi

# ---------- 3. comprobar credenciales ----------
echo
echo "[3/5] Comprobando credenciales del .env..."
if [ ! -f .env ]; then
    rojo "  FALTA el archivo .env en $DIR"
    exit 1
fi

FALTAN=0
for CLAVE in SOLARMAN_TOKEN SOLARMAN_TOKEN2 DEYE_TOKEN DATABASE_URL; do
    LARGO=$(awk -F= -v k="$CLAVE" '$1==k {print length($2)}' .env | tail -1)
    LARGO=${LARGO:-0}
    if [ "$LARGO" -gt 0 ]; then
        echo "  ok    $CLAVE ($LARGO caracteres)"
    else
        rojo  "  FALTA $CLAVE (vacio)"
        FALTAN=$((FALTAN + 1))
    fi
done

if [ "$FALTAN" -gt 0 ]; then
    echo
    amar "  Hay $FALTAN credencial(es) vacias. El panel arrancara igual,"
    amar "  pero esos proveedores no apareceran en el listado."
    amar "  Rellenalas en: $DIR/.env"
fi

# ---------- 4. elegir el interprete ----------
echo
echo "[4/5] Buscando el interprete de Python..."
if [ -x ".venv/bin/python" ]; then
    PY="$DIR/.venv/bin/python"
elif [ -x ".venv/Scripts/python.exe" ]; then
    PY="$DIR/.venv/Scripts/python.exe"
else
    rojo "  No encuentro el entorno .venv"
    echo "  Crealo con:  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
    exit 1
fi
echo "  usando: $PY"

# ---------- 5. arrancar ----------
echo
echo "[5/5] Arrancando el panel en el puerto $PUERTO (accesible desde la red)..."
echo

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -z "$IP" ] && IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}')
[ -z "$IP" ] && IP="<ip-de-esta-pc>"

echo "--------------------------------------------------"
verde " Panel:    http://$IP:$PUERTO"
echo  " Local:    http://127.0.0.1:$PUERTO"
echo  " Detener:  Ctrl + C"
echo "--------------------------------------------------"
echo

# PYTHONPATH=. para que encuentre el paquete app
# --host 0.0.0.0 para que entren desde otras PCs de la red
export PYTHONPATH="$DIR"
exec "$PY" -m uvicorn app.dashboard:app --host 0.0.0.0 --port "$PUERTO"
