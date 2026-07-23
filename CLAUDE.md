# Proyecto: botón de mute del Corsair HS70 Pro Wireless en Pop!_OS

## Objetivo

El headset **Corsair HS70 Pro Wireless** tiene un botón físico de mute que **funciona en
Windows (vía iCUE) pero no hace nada en Linux**. Queremos que ese botón vuelva a mutear/
desmutear el micrófono en Pop!_OS.

Como no podemos comandar el mute del firmware del headset (eso lo hacía iCUE con un
protocolo propietario que no tenemos), la solución es:
1. Escuchar el HID report crudo que el botón emite en `/dev/hidrawN`.
2. Por cada pulsación, togglear el mute del **micrófono del Corsair** en PipeWire con `wpctl`.

El toggle lo llevamos nosotros del lado software (el headset solo dice "me apretaron", no
reporta estado muteado/desmuteado).

**Requisito específico:** el mute debe aplicarse **solo al micrófono del Corsair**, NO al
input por defecto del sistema. (O sea, apuntar al nodo del device por nombre, no a
`@DEFAULT_AUDIO_SOURCE@`.)

## Estado de implementación (IMPLEMENTADO y verificado end-to-end)

El proyecto está funcionando. Componentes en el repo: `corsair-mute-daemon.py`,
`99-corsair-hs70.rules`, `corsair-mute.service`, `install.sh`/`uninstall.sh`, `README.md`.
Desvíos respecto del plan original de este archivo, todos resueltos y verificados:

1. **Permisos udev:** se usó `TAG+="uaccess"` (ACL para el usuario de la sesión activa) en
   vez de `plugdev`/`usermod` — no requiere re-login. (De hecho el sistema ya daba ACL
   sobre el hidraw vía reglas genéricas; la regla propia agrega el symlink estable.)
2. **La regla udev NO puede llevar `ATTRS{bInterfaceNumber}`:** gotcha de udev — todos los
   `ATTRS{}` de una regla deben matchear el MISMO device padre, y ese atributo vive en la
   interfaz USB, distinta del device donde están `idVendor`/`idProduct`. Se matchea solo
   por VID/PID (única hidraw del Corsair, no colisiona).
3. **Patrón HID corregido:** ver sección "El report del botón" — byte2 es variable, byte1
   codifica press/release/power. El match exacto de 5 bytes NO servía.
4. **Feature extra — beep en el headset (audio cue tipo iCUE):** tono corto al togglear
   (mute agudo→grave, unmute grave→agudo) vía `pw-play`. Nivel constante independiente del
   volumen de software: el volumen del SO es CÚBICO en `wpctl`, así que se lee el gain
   lineal crudo de `pw-dump` y se escala la amplitud del WAV (tocando a `--volume 1.0`). La
   ruedita física del headset es hardware (post-DAC), invisible a PipeWire, no compensable.
5. **Mute efectivo en apps:** verificado que Teams/WebRTC (navegador Zen) captura directo
   del nodo del Corsair, así que el mute sí silencia al interlocutor; solo el botón de mute
   *de la app* no se sincroniza (cosmético).

## Entorno

- **SO:** Pop!_OS 24.04 LTS (COSMIC desktop, Wayland)
- **Audio:** PipeWire 1.5.85 + WirePlumber 1.5.85
- **`wpctl`:** en `/usr/bin/wpctl` (confirmado)
- **Python 3** disponible
- Usuario: `gaston`

## Hallazgos ya verificados empíricamente (NO re-investigar, ya está confirmado)

### El botón NO es un evento de teclado
`evtest /dev/input/event7` (el "Consumer Control" del Corsair) NO captura el botón de mute.
Ese device solo expone `KEY_VOLUMEUP/DOWN`, `KEY_NEXTSONG/PLAYPAUSE/PREVIOUSSONG`. El
botón de mute NO genera ningún `EV_KEY`. Por eso `libinput` tampoco lo ve, y no se puede
mapear como tecla.

### El botón SÍ emite un HID report vendor-specific en /dev/hidraw3
`sudo cat /dev/hidraw3 | xxd` muestra bytes **solo cuando se aprieta el botón de mute**.
Verificado:
- En reposo (1 min sin tocar nada): no sale nada.
- Tocando el volumen del headset: no sale nada.
- Apretando mute: aparece el report. Correspondencia ~1:1 con cada pulsación (a veces se
  pierde alguna, atribuido a wireless o buffering).

### El report del botón (CORREGIDO tras captura cruda con timestamps)
Frame de **5 bytes**. La primera lectura (`64 02 56 b1 01`) era engañosa: el byte 2 NO es
fijo. Estructura real verificada:

```
byte0 = 0x64                (constante — ANCLA)
byte1 = estado: 0x02 = APRETAR | 0x00 = soltar | 0x80 = botón de POWER (ignorar)
byte2 = VARIABLE entre sesiones (batería/señal: 0x52/0x55/0x56/0x4c/0x64...) -> NO es patrón
byte3 = 0xb1                (constante — ANCLA)
byte4 = VARIABLE entre sesiones (se observó 0x01 y 0x05) -> NO es patrón
```

Cada pulsación del mute emite un par **press** (`64 02 xx b1 xx`) + **release**
(`64 00 xx b1 xx`). El botón de power emite `64 80 xx b1 xx`.

**Importante:** el daemon detecta SOLO la pulsación anclando en **byte0=0x64, byte1=0x02,
byte3=0xb1** (ignorando byte2 y byte4), con lo que hace un toggle por press e ignora el
release (byte1=0x00) y el botón de power (byte1=0x80). NO hay un byte que distinga "muteado"
de "desmuteado" del mic: ese estado lo lleva PipeWire (cada press = `wpctl set-mute <id>
toggle`).

**GOTCHA verificado (2026-07-23):** el match exacto de los 5 bytes NO sirve. Además de byte2,
el **byte4 también varía entre sesiones/reboots** (era `0x01` el 21-jul, pasó a `0x05` el
23-jul, probablemente estado de carga/señal — coincidió con el cable USB conectado). El
daemon original exigía `byte4==0x01` y dejó de togglear cuando el firmware/estado lo cambió a
`0x05`: el botón emitía reports perfectos pero `is_mute_press()` nunca matcheaba. Fix: anclar
solo en byte0/byte1/byte3. Captura de diagnóstico: leer `/dev/corsair-hs70` en crudo (con el
servicio parado) y apretar el botón — si salen bytes, el HW anda y el bug está en el match.

### Identificadores del device (del `evtest` y `lsusb`)
- **VID:** `1b1c` (Corsair)
- **PID:** `0a4f` (en `evtest` salió como `product 0xa4f`; padear a 4 dígitos → `0a4f`)
- hidraw actual: `/dev/hidraw3` — **PERO el número no es estable entre reboots**, hay que
  usar un symlink por udev.

### Target de PipeWire para el mute (CONFIRMADO)
`wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle` mutea correctamente el mic (el SO lo muestra
muteado). PERO eso mutea el *default*, y queremos **solo el Corsair**.

El nodo estable del mic del Corsair, del `wpctl status` → "Default Configured Devices":
```
alsa_input.usb-Corsair_CORSAIR_HS70_Pro_Wireless_Gaming_Headset-00.mono-fallback
```
Ese nombre de nodo NO cambia entre reboots (a diferencia del ID numérico, que en la
sesión de captura era 58). **Usar ese nombre como target**, no el default ni el ID
numérico.

## Tareas a implementar

### 1. Regla udev: permiso + symlink estable
Crear `/etc/udev/rules.d/99-corsair-hs70.rules`:
```
KERNEL=="hidraw*", ATTRS{idVendor}=="1b1c", ATTRS{idProduct}=="0a4f", MODE="0660", GROUP="plugdev", SYMLINK+="corsair-hs70"
```
Luego:
```
sudo udevadm control --reload-rules && sudo udevadm trigger
groups | grep -q plugdev || sudo usermod -aG plugdev "$USER"   # requiere re-login
ls -l /dev/corsair-hs70   # verificar que el symlink apunta a hidrawN
```

**Verificar** que el PID sigue siendo `0a4f`. Si el symlink no aparece, el dongle wireless
puede enumerar distinto según estado (apagado/encendido/cargando). Diagnóstico:
```
lsusb | grep -i corsair
udevadm info -a /dev/hidraw3 | grep -E 'idVendor|idProduct'
```

### 2. Resolver el target del mic por nombre (no por default)
`wpctl set-mute` acepta un ID numérico, no el nombre de nodo directamente. Hay que resolver
el nombre estable → ID en runtime. Opciones a evaluar (elegir la más robusta):
- Parsear `wpctl status` / `wpctl inspect` buscando el node.name
  `alsa_input.usb-Corsair_CORSAIR_HS70_Pro_Wireless_Gaming_Headset-00.mono-fallback`.
- O usar `pw-dump` (JSON) y filtrar por `node.name`, que es más parseable que el output
  de `wpctl status`.
- Con el ID resuelto: `wpctl set-mute <ID> toggle`.

Manejar el caso de que el Corsair no esté presente (headset apagado): el daemon no debe
crashear, solo loguear y seguir.

**Verificación manual del target por nombre antes de codear el parseo:**
```
# obtener el ID actual del mic del Corsair vía pw-dump
pw-dump | jq -r '.[] | select(.info.props."node.name" == "alsa_input.usb-Corsair_CORSAIR_HS70_Pro_Wireless_Gaming_Headset-00.mono-fallback") | .id'
# probar el mute sobre ese ID
wpctl set-mute <ID> toggle
```
(Si `jq` no está: `sudo apt install jq`.)

### 3. Daemon en Python
`~/.local/bin/corsair-mute-daemon.py`:
- Abrir el device (preferir `/dev/corsair-hs70`, fallback `/dev/hidraw3`).
- Leer frames de 5 bytes; detectar `bytes([0x64,0x02,0x56,0xb1,0x01])` con `in data`.
- Debounce ~0.4s para que una pulsación no dispare múltiples toggles.
- Al detectar: resolver el ID del mic del Corsair (tarea 2) y `wpctl set-mute <ID> toggle`.
- Reconexión robusta: si el device desaparece (headset apagado / dongle desconectado),
  reintentar cada ~3s sin crashear.
- Loguear cada toggle a stderr (para ver en journalctl).

Base de referencia (ajustar el target según tarea 2):
```python
#!/usr/bin/env python3
import os, sys, time, subprocess

MUTE_REPORT = bytes([0x64, 0x02, 0x56, 0xb1, 0x01])
DEBOUNCE_S = 0.4
HIDRAW_PATH = "/dev/corsair-hs70"
FALLBACK_PATH = "/dev/hidraw3"
CORSAIR_NODE = "alsa_input.usb-Corsair_CORSAIR_HS70_Pro_Wireless_Gaming_Headset-00.mono-fallback"

def find_device():
    for p in (HIDRAW_PATH, FALLBACK_PATH):
        if os.path.exists(p):
            return p
    return None

def corsair_mic_id():
    # TODO: resolver el ID numérico del nodo CORSAIR_NODE vía pw-dump/wpctl.
    # devolver None si no está presente.
    ...

def toggle_mute():
    node_id = corsair_mic_id()
    if node_id is None:
        print("mic del Corsair no presente, ignoro toggle", file=sys.stderr)
        return
    subprocess.run(["wpctl", "set-mute", str(node_id), "toggle"], check=False)
    print(f"toggle mute (node {node_id})", file=sys.stderr)

def main():
    last = 0.0
    while True:
        path = find_device()
        if not path:
            time.sleep(3); continue
        try:
            with open(path, "rb", buffering=0) as f:
                print(f"escuchando {path}", file=sys.stderr)
                while True:
                    data = f.read(5)
                    if not data:
                        break
                    if MUTE_REPORT in data:
                        now = time.monotonic()
                        if now - last >= DEBOUNCE_S:
                            last = now
                            toggle_mute()
        except OSError as e:
            print(f"error {path}: {e}; reintento", file=sys.stderr)
            time.sleep(3)

if __name__ == "__main__":
    main()
```

### 4. Servicio de usuario systemd
`~/.config/systemd/user/corsair-mute.service`:
```ini
[Unit]
Description=Corsair HS70 mute button -> PipeWire mic toggle
After=graphical-session.target
PartOf=graphical-session.target

[Service]
ExecStart=%h/.local/bin/corsair-mute-daemon.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```
Activar:
```
chmod +x ~/.local/bin/corsair-mute-daemon.py
systemctl --user daemon-reload
systemctl --user enable --now corsair-mute.service
systemctl --user status corsair-mute.service
journalctl --user -u corsair-mute.service -f   # apretar mute y ver "toggle mute"
```

## Validación final
1. `journalctl --user -u corsair-mute.service -f` corriendo.
2. Apretar el botón de mute del headset varias veces.
3. Esperado: una línea "toggle mute" por pulsación, y el mic del **Corsair** alternando
   muteado/desmuteado en `pavucontrol` o `wpctl status` (buscar el `*` y el flag de mute
   en la Source del Corsair).
4. Confirmar que muteás SOLO el Corsair: cambiar el default source a otro mic (el
   `Starship/Matisse` onboard) y verificar que el botón sigue muteando el Corsair, no el
   default.
5. Probar en una llamada real (Teams web / lo que uses) que el interlocutor deja de
   escuchar al mutear.

## Puntos de atención / posibles problemas
- **Orden de arranque:** el daemon depende de que PipeWire de usuario esté vivo. Si el
  primer toggle tras login falla, agregar un `ExecStartPre` que espere a que `wpctl`
  responda (ej. loop corto chequeando `wpctl status`).
- **PID del device variable:** si el headset enumera con otro PID en algún estado, la regla
  udev no matchea. Verificar con `lsusb`/`udevadm` (ver tarea 1).
- **Pérdida de pulsaciones:** reportada en la captura. Si molesta, revisar tamaño de read
  y estrategia de detección (leer más bytes por iteración y contar ocurrencias del patrón).
- **node.name del mic:** confirmado en esta sesión, pero si Corsair/PipeWire lo cambiaran
  en una actualización, re-obtenerlo de `wpctl status` → "Default Configured Devices".

## Contexto del usuario (para calibrar respuestas)
Perfil técnico avanzado (sysadmin/SRE-DevOps, Kubernetes/OpenShift, base de electrónica).
Prefiere: explicaciones directas y precisas, el "por qué" además del "cómo", comandos con
pasos de verificación, y que se flaguee la incertidumbre en vez de afirmar sin verificar.
Comunicación en español rioplatense.
