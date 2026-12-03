# jsonwss

Mensaje para Claude: Estoy en Lubuntu 16.04 con un python 3.10 compilado al cual ejecuto con p3. Fijate el siguiente alias que tengo en .bash_aliases: alias p3="LD_LIBRARY=/home/ns/python310/lib LD_LIBRARY_PATH=/home/ns/openssl/lib /home/ns/python310/bin/python3"


Servidor WebSocket **espejo de JSON**: cada JSON que manda un cliente rebota a
todos los clientes conectados a la misma sala. Sirve como "chat de JSON" para
que varias apps de [Runik](https://github.com/nextsigner/runik) interactúen
entre sí.

- Un solo archivo: `jsonwss.py`.
- Solo biblioteca estándar de **Python 3.10+**. No hace falta `pip install`.
- Salas por ruta: `ws://servidor:8765/` es la sala `general`,
  `ws://servidor:8765/zool` es la sala `zool`. Las salas no se ven entre sí.

## Arrancar

```bash
git clone https://github.com/nextsigner/jsonwss
cd jsonwss
python3 jsonwss.py                 # escucha en 0.0.0.0:8765
```

Opciones:

| Opción | Qué hace |
|--------|----------|
| `--port 9000` | Cambia el puerto (por defecto 8765) |
| `--host 127.0.0.1` | Escucha solo en esa dirección (por defecto todas) |
| `--solo-otros` | No devuelve el mensaje al cliente que lo mandó |
| `--debug` | Registro más detallado |
| `--revisar-cada 60` | Cada cuántos segundos busca cambios en GitHub (0 = nunca) |

Si el servidor tiene firewall, abrir el puerto: `sudo ufw allow 8765/tcp`.

## Auto-actualización

El servidor revisa GitHub cada 60 segundos. Si hay un commit nuevo en su rama,
ejecuta `jsonwss.sh actualizar`, que **detiene el servidor, hace `git pull` y
lo vuelve a arrancar** con las mismas opciones. Así, cada `git push` al repo
llega solo al servidor en un minuto.

`jsonwss.sh` también sirve para manejarlo a mano:

```bash
./jsonwss.sh iniciar --port 8765   # arranca en segundo plano
./jsonwss.sh estado
./jsonwss.sh detener
./jsonwss.sh reiniciar
./jsonwss.sh actualizar            # detiene, git pull, arranca
tail -f jsonwss.log                # ver el registro
```

El script usa el Python 3.10 compilado de `/home/ns/python310` con sus
bibliotecas (lo mismo que el alias `p3`, que dentro de un script no existe).
Otras rutas: variables `JSONWSS_PY` y `JSONWSS_LIBS`.

Para que arranque solo al prender el equipo, con `crontab -e` agregar:

```
@reboot sleep 20 && /home/ns/jsonwss/jsonwss.sh iniciar
```

(`jsonwss.service` es la alternativa con systemd, pero sin auto-actualización.)

## Protocolo

Los clientes mandan **cualquier JSON** como mensaje de texto. El servidor lo
reenvía tal cual a todos los de la sala (incluido el que lo mandó, así sabe que
llegó). El formato lo deciden las apps; una convención útil:

```json
{"tipo": "chat", "de": "Ricardo", "texto": "hola", "app": "runik-ejemplo"}
```

Mensajes que genera el propio servidor (llevan siempre la clave `"jsonwss"`):

```json
{"jsonwss": "bienvenida", "id": 3, "sala": "general", "clientes": 2}
{"jsonwss": "clientes", "sala": "general", "clientes": 3, "evento": "entra", "id": 4}
{"jsonwss": "clientes", "sala": "general", "clientes": 2, "evento": "sale", "id": 4}
{"jsonwss": "error", "detalle": "El mensaje no es JSON válido"}
```

- Texto que no sea JSON válido: no se reenvía, el que lo mandó recibe un error.
- Mensajes binarios: no se aceptan.
- Tamaño máximo por mensaje: 1 MB.
- El servidor manda un ping cada 30 s y cierra a los clientes que no dan señales
  en 90 s.

## Cliente QML (Runik)

```qml
import QtWebSockets

WebSocket {
    url: "ws://mi-servidor:8765/general"
    active: true
    onTextMessageReceived: (msg) => console.log(JSON.parse(msg))
    onStatusChanged: if (status === WebSocket.Open)
        sendTextMessage(JSON.stringify({tipo: "chat", de: "yo", texto: "hola"}))
}
```

App de ejemplo completa: [runik-ejemplo](https://github.com/nextsigner/runik-ejemplo).

## Seguridad

`ws://` no va cifrado y el servidor no pide contraseña: cualquiera que conozca
la dirección puede entrar a una sala. Para uso público, ponerlo detrás de un
proxy con TLS (nginx o Caddy) y conectarse con `wss://`.
