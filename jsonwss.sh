#!/bin/bash
# jsonwss.sh - Arranca, detiene y actualiza el servidor jsonwss.
#
# Uso:
#   ./jsonwss.sh iniciar [opciones]     arranca en segundo plano (ej: --port 9000)
#   ./jsonwss.sh detener                detiene el servidor
#   ./jsonwss.sh reiniciar [opciones]   detiene y vuelve a arrancar
#   ./jsonwss.sh actualizar [opciones]  detiene, hace git pull y vuelve a arrancar
#   ./jsonwss.sh estado                 dice si está corriendo
#
# El propio servidor llama a "actualizar" cuando detecta commits nuevos en GitHub.
#
# Python: el alias p3 de ~/.bash_aliases NO existe dentro de un script, por eso
# acá se usan directamente la ruta y las bibliotecas del Python 3.10 compilado.
# Se pueden cambiar con las variables de entorno JSONWSS_PY y JSONWSS_LIBS.

PY="${JSONWSS_PY:-/home/ns/python310/bin/python3}"
LIBS="${JSONWSS_LIBS:-/home/ns/python310/lib:/home/ns/openssl/lib}"
OPCIONES_POR_DEFECTO="--port 8765"

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDFILE="$DIR/jsonwss.pid"
LOG="$DIR/jsonwss.log"
ARGSFILE="$DIR/jsonwss.args"

msg() { echo "$(date '+%Y-%m-%d %H:%M:%S') [jsonwss.sh] $*" | tee -a "$LOG"; }

# ¿Es este PID un python ejecutando jsonwss.py? (no un editor, ni una terminal)
es_servidor() {
    [ -r "/proc/$1/cmdline" ] || return 1
    local a0 a1
    a0="$(tr '\0' '\n' < "/proc/$1/cmdline" 2>/dev/null | sed -n 1p)"
    a1="$(tr '\0' '\n' < "/proc/$1/cmdline" 2>/dev/null | sed -n 2p)"
    case "$(basename "$a0")" in python*) ;; *) return 1 ;; esac
    [ "$(basename "$a1")" = "jsonwss.py" ]
}

# PID del servidor: primero el del archivo, si no, lo busca (ej: arrancado a mano con p3).
pid_servidor() {
    local p
    if [ -f "$PIDFILE" ]; then
        p="$(cat "$PIDFILE")"
        if [ -n "$p" ] && es_servidor "$p"; then
            echo "$p"
            return
        fi
    fi
    for p in $(pgrep -u "$(id -u)" -f "jsonwss\.py"); do
        if es_servidor "$p"; then
            echo "$p"
            return
        fi
    done
}

iniciar() {
    if [ -n "$(pid_servidor)" ]; then
        msg "Ya está corriendo (PID $(pid_servidor))."
        return 0
    fi
    # Opciones: las que se pasan, o las de la última vez, o las por defecto.
    if [ "$#" -gt 0 ]; then
        printf '%s\n' "$@" > "$ARGSFILE"
    fi
    local opciones=()
    if [ -f "$ARGSFILE" ]; then
        mapfile -t opciones < "$ARGSFILE"
    else
        read -r -a opciones <<< "$OPCIONES_POR_DEFECTO"
    fi
    if [ ! -x "$PY" ]; then
        msg "ERROR: no encuentro Python en $PY (cambiar JSONWSS_PY)."
        return 1
    fi
    cd "$DIR" || return 1
    LD_LIBRARY=/home/ns/python310/lib LD_LIBRARY_PATH="$LIBS" \
        nohup "$PY" "$DIR/jsonwss.py" "${opciones[@]}" >> "$LOG" 2>&1 < /dev/null &
    echo $! > "$PIDFILE"
    sleep 1
    if kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
        msg "Servidor arrancado (PID $(cat "$PIDFILE")) con: ${opciones[*]}"
    else
        msg "ERROR: el servidor no arrancó. Ver $LOG"
        rm -f "$PIDFILE"
        return 1
    fi
}

detener() {
    local p
    p="$(pid_servidor)"
    if [ -z "$p" ]; then
        msg "No estaba corriendo."
        rm -f "$PIDFILE"
        return 0
    fi
    msg "Deteniendo servidor (PID $p)..."
    kill -TERM "$p" 2>/dev/null
    for _ in $(seq 1 20); do
        kill -0 "$p" 2>/dev/null || break
        sleep 0.5
    done
    if kill -0 "$p" 2>/dev/null; then
        msg "No se detuvo a tiempo, se fuerza."
        kill -KILL "$p" 2>/dev/null
    fi
    rm -f "$PIDFILE"
    msg "Servidor detenido."
}

actualizar() {
    # Evita que dos actualizaciones corran a la vez.
    exec 9> "$DIR/.jsonwss.lock"
    if ! flock -n 9; then
        msg "Ya hay una actualización en curso."
        return 0
    fi
    detener
    cd "$DIR" || return 1
    msg "git pull..."
    # Sin LD_LIBRARY_PATH: git usa las bibliotecas del sistema, no las del Python compilado.
    if env -u LD_LIBRARY_PATH -u LD_LIBRARY git pull --ff-only >> "$LOG" 2>&1; then
        msg "Código actualizado a $(env -u LD_LIBRARY_PATH git rev-parse --short HEAD)."
    else
        msg "ERROR: git pull falló (¿cambios locales?). Se reinicia con el código anterior."
    fi
    iniciar "$@"
}

case "$1" in
    iniciar)    shift; iniciar "$@" ;;
    detener)    detener ;;
    reiniciar)  shift; detener; iniciar "$@" ;;
    actualizar) shift; actualizar "$@" ;;
    estado)
        p="$(pid_servidor)"
        if [ -n "$p" ]; then echo "Corriendo (PID $p)"; else echo "Detenido"; fi ;;
    *)
        echo "Uso: $0 {iniciar|detener|reiniciar|actualizar|estado} [opciones de jsonwss.py]"
        exit 1 ;;
esac
