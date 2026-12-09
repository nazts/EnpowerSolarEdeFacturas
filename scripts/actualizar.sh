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
amar()  { printf '\033[33m%s\033[0m\n' "$*"; }
paso()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

if [ ! -x ".venv/bin/python" ]; then
    rojo "No encuentro .venv/bin/python en $RAIZ"
    echo "Instalá primero con: bash scripts/instalar_wsl.sh --red"
    exit 1
fi

# Diagnostico de red: corre solo si el pull falla, para no ensuciar la salida.
# Contesta: ¿hay internet? ¿resuelve nombres? ¿el 443 esta abierto? ¿bloquea ufw?
diagnostico_red() {
    printf '\n\033[33m--- Diagnostico de conexion ---\033[0m\n'

    # 1. salida a internet por IP (sin DNS de por medio)
    if ping -c1 -W3 8.8.8.8 >/dev/null 2>&1; then
        verde "  ping 8.8.8.8      OK  (hay salida a internet)"
    else
        # ICMP suele estar bloqueado aunque la red funcione: solo es aviso
        amar "  ping 8.8.8.8      sin respuesta (ICMP bloqueado; no es concluyente)"
    fi

    # 2. DNS
    if getent hosts github.com >/dev/null 2>&1; then
        verde "  DNS github.com    OK  ($(getent hosts github.com | awk '{print $1; exit}'))"
    else
        rojo "  DNS github.com    FALLA (no resuelve nombres)"
        if [ -r /etc/resolv.conf ]; then
            echo "                    nameserver: $(awk '/^nameserver/{print $2; exit}' /etc/resolv.conf 2>/dev/null || echo sin definir)"
        else
            echo "                    no hay /etc/resolv.conf"
        fi
        local ipdns
        ipdns=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 --dns-servers 8.8.8.8 https://github.com 2>/dev/null || true)
        if [ "$ipdns" = "200" ]; then
            amar "                    forzando 8.8.8.8 SI responde: el DNS de WSL esta roto"
        fi
    fi

    # 3. puerto 443 (github y pypi)
    local codigo
    codigo=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 https://github.com 2>/dev/null || true)
    if [ "$codigo" = "200" ] || [ "$codigo" = "301" ] || [ "$codigo" = "302" ]; then
        verde "  HTTPS github.com  OK  (HTTP $codigo)"
    else
        rojo "  HTTPS github.com  FALLA (codigo: ${codigo:-sin respuesta})"
    fi

    # 4. ¿es solo github o todo?
    local host h
    for host in pypi.org supabase.co; do
        h=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 "https://$host" 2>/dev/null || true)
        printf '  %-17s HTTP %s\n' "$host" "${h:-sin respuesta}"
    done

    # 5. firewall local
    if command -v ufw >/dev/null 2>&1; then
        local est
        est=$(sudo ufw status 2>/dev/null | head -1 || echo "no consultable")
        echo  "  ufw:              $est"
        if sudo ufw status 2>/dev/null | grep -qi '^Default: deny (outgoing)'; then
            rojo "                    ufw bloquea TODO lo saliente (deny outgoing)"
        fi
    else
        echo  "  ufw:              no instalado"
    fi

    # 6. credenciales de git
    echo  "  helper de git:    $(git config --get credential.helper || echo '(vacio)')"

    printf '\033[33m-------------------------------\033[0m\n\n'
}

paso "1/5 Bajando los cambios del repositorio"
# credential.helper=manager: en algunos equipos el helper viene vacio y el pull
# falla en silencio, dejando el panel con la version vieja
if ! git -c credential.helper=manager pull --ff-only origin main; then
    rojo "  el git pull fallo"
    diagnostico_red
    echo "  Opciones:"
    echo "    - si el diagnostico dice FALLA: revisa la red/DNS de WSL"
    echo "    - si dice OK pero sigue fallando: revisa  git status  (cambios locales)"
    exit 1
fi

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
