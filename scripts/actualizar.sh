#!/usr/bin/env bash
# Actualiza el panel con lo último del repositorio. Se corre desde cualquier lado:
#
#     bash ~/enpower/scripts/actualizar.sh
#
# Hace: git pull → dependencias → migración de la base → reinicio del panel → control.
# Si algo falla, se detiene ahí (set -e) y muestra el error, sin dejar el panel a medias.
set -euo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$RAIZ"

rojo()  { printf '\033[31m%s\033[0m\n' "$*"; }
verde() { printf '\033[32m%s\033[0m\n' "$*"; }
paso()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

if [ ! -x ".venv/bin/python" ]; then
    rojo "No encuentro .venv/bin/python en $RAIZ"
    echo "Instalá primero con: bash scripts/instalar_wsl.sh --red"
    exit 1
fi

paso "1/5 Bajando los cambios del repositorio"
# credential.helper=manager: en algunos equipos el helper viene vacio y el pull
# falla en silencio, dejando el panel con la version vieja
git -c credential.helper=manager pull --ff-only origin main

# el servicio lee HOST del .env: si no esta en 0.0.0.0 no responde desde la red
if ! grep -q '^HOST=0.0.0.0' .env 2>/dev/null; then
    if grep -q '^HOST=' .env 2>/dev/null; then
        sed -i 's/^HOST=.*/HOST=0.0.0.0/' .env
    else
        printf 'HOST=0.0.0.0\n' >> .env
    fi
    verde "HOST=0.0.0.0 en el .env (visible en la red)"
fi

paso "2/5 Instalando dependencias"
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
verde "dependencias al día"

paso "3/5 Actualizando la base de datos"
.venv/bin/python -m app.db --init

paso "4/5 Reiniciando el panel"
if command -v systemctl >/dev/null 2>&1; then
    sudo systemctl restart enpower-panel
    sleep 2
    if systemctl is-active --quiet enpower-panel; then
        verde "enpower-panel activo"
    else
        rojo "el panel no arrancó — revisá: journalctl -u enpower-panel -n 40 --no-pager"
        exit 1
    fi
else
    echo "no hay systemd: reiniciá el panel a mano (bash scripts/correr_panel.sh)"
fi

paso "5/5 Versión en el servidor"
echo "  codigo:  $(git log -1 --oneline)"
echo "  en red:  $(git log -1 --oneline origin/main)"
# si el codigo y el remoto no coinciden, el pull no aplico
if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
    rojo "  OJO: el servidor NO quedo en la ultima version"
    echo  "  Revisa: git status   y   git log --oneline -3"
else
    verde "  servidor en la ultima version"
fi
verde "listo"
