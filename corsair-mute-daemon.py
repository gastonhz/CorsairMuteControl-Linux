#!/usr/bin/env python3
"""Corsair HS70 Pro Wireless — botón de mute -> toggle del mic en PipeWire.

El botón físico de mute del headset no genera un evento de teclado; emite un HID report
vendor-specific en su /dev/hidrawN. Este daemon escucha ese report y, por cada pulsación,
togglea el mute del micrófono DEL CORSAIR en PipeWire (apuntando por node.name, no al
default del sistema).

El estado muteado/desmuteado lo lleva PipeWire: usamos `wpctl set-mute <id> toggle`, que
invierte el estado real del nodo. Así el botón queda coherente aunque se mutee por otro
lado (pavucontrol, etc.).

Copyright (C) 2026 Gaston. Licencia GPLv3: este programa es software libre; podés
redistribuirlo y/o modificarlo bajo los términos de la GNU General Public License v3 (o,
a tu opción, cualquier versión posterior). Ver el archivo LICENSE. Se distribuye SIN
NINGUNA GARANTÍA.
"""
import io
import json
import math
import os
import struct
import subprocess
import sys
import time
import wave

# --- Configuración ---------------------------------------------------------------------

# Frame de 5 bytes que emite el botón (verificado empíricamente con captura cruda):
#   byte0 = 0x64                      (constante — ancla)
#   byte1 = estado: 0x02 al APRETAR, 0x00 al soltar, 0x80 = botón de POWER (a ignorar)
#   byte2 = VARIABLE entre sesiones (batería/señal: 0x52/0x55/0x56/0x4c/0x64...) -> ignorar
#   byte3 = 0xb1                      (constante — ancla)
#   byte4 = VARIABLE entre sesiones (0x01 en una sesión, 0x05 en otra) -> NO chequear
# Detectamos solo la PULSACIÓN del mute (byte1==0x02): un toggle por press, ignorando el
# release (0x00) y el botón de power (0x80). El estado muteado/desmuteado lo lleva PipeWire.
# Anclamos SOLO en byte0/byte1/byte3: byte2 y byte4 varían entre sesiones. Se verificó por
# captura cruda que byte4 pasó de 0x01 (jul 21) a 0x05 (jul 23), y el match exacto de los 5
# bytes dejaba de togglear. byte2/byte4 parecen codificar estado (batería/señal/carga).
FRAME_LEN = 5
B0, B1_PRESS, B3 = 0x64, 0x02, 0xb1


def is_mute_press(data):
    """True si el buffer contiene un frame de PULSACIÓN del botón (ancla byte0/byte1/byte3)."""
    for i in range(len(data) - (FRAME_LEN - 1)):
        if data[i] == B0 and data[i + 1] == B1_PRESS and data[i + 3] == B3:
            return True
    return False

# node.name estable del mic del Corsair (no cambia entre reboots, a diferencia del id).
CORSAIR_NODE = "alsa_input.usb-Corsair_CORSAIR_HS70_Pro_Wireless_Gaming_Headset-00.mono-fallback"
# node.name estable del sink (salida) del Corsair, para reproducir el beep en el headset.
CORSAIR_SINK = "alsa_output.usb-Corsair_CORSAIR_HS70_Pro_Wireless_Gaming_Headset-00.analog-stereo"

DEBOUNCE_S = 0.4          # una ráfaga de frames = un solo toggle
READ_SIZE = 64            # buffer grande: el device apila frames; minimiza pérdidas
DEVICE_PATHS = ("/dev/corsair-hs70", "/dev/hidraw3")  # symlink estable, luego fallback
RECONNECT_S = 3.0         # reintento si el device no está / desaparece

# Modo de notificación: auto|always|never
#   auto   -> emitir toast propio SOLO si el Corsair NO es el source default (si lo es,
#             cosmic-osd ya muestra su OSD nativo y evitamos duplicar).
#   always -> emitir siempre el toast propio.
#   never  -> nunca emitir toast propio.
NOTIFY_MODE = os.environ.get("CORSAIR_MUTE_NOTIFY", "auto").strip().lower()

# id de notificación reutilizado para que el toast se actualice in-place y no se apile.
_NOTIFY_ID = 74070  # arbitrario y estable

# --- Beep (audio cue tipo iCUE) --------------------------------------------------------
# Emite un tono corto en el headset al togglear: mute = agudo->grave ("apagado"),
# unmute = grave->agudo ("encendido"). Toggle con CORSAIR_MUTE_BEEP=on|off (default on).
#
# Independencia del volumen: el volumen de software del sink (el que cambia la UI del SO)
# usa escala CÚBICA en wpctl, pero el gain lineal real lo leemos crudo de pw-dump. Para que
# el beep suene a nivel CONSTANTE sin importar ese volumen, generamos el tono con amplitud
# = BEEP_TARGET / gain_crudo (clampeada a 1.0) y lo tocamos a `pw-play --volume 1.0`, donde
# el stream no aporta ganancia (1.0 en cualquier curva). salida ≈ BEEP_TARGET, constante.
# Límite físico: con amplitud tope 1.0, el nivel se mantiene constante hasta un volumen de
# software de ~BEEP_TARGET^(1/3) (~53% con 0.15); por debajo, el beep baja. (La ruedita
# FÍSICA del headset es hardware, invisible a PipeWire: atenúa todo por igual, no se compensa.)
BEEP_ENABLED = os.environ.get("CORSAIR_MUTE_BEEP", "on").strip().lower() not in ("off", "0", "no", "false")
BEEP_TARGET = 0.15        # nivel final deseado (0..1), constante; calibrado con el usuario
BEEP_RATE = 48000
BEEP_NOTE_MS = 95         # duración de cada nota
BEEP_GAP_MS = 15          # silencio entre notas
BEEP_LEAD_MS = 120        # silencio inicial: sobrevive el "resume" del sink dormido
BEEP_FADE_MS = 6          # fade in/out por nota (anti-click)
BEEP_MUTE_NOTES = (880, 587)    # agudo -> grave
BEEP_UNMUTE_NOTES = (587, 880)  # grave -> agudo

_beep_base = {}   # samples base (peak 1.0) por tono, generados una sola vez
_beep_procs = []  # Popen en vuelo, para reaparlos y no dejar zombies


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# --- PipeWire / wpctl ------------------------------------------------------------------

def corsair_mic_id():
    """id numérico del nodo del mic del Corsair, o None si no está presente."""
    try:
        out = subprocess.run(
            ["pw-dump"], capture_output=True, text=True, check=False
        ).stdout
        for obj in json.loads(out):
            props = (obj.get("info") or {}).get("props") or {}
            if props.get("node.name") == CORSAIR_NODE:
                return obj.get("id")
    except (json.JSONDecodeError, OSError) as e:
        log(f"no pude resolver el id del mic: {e}")
    return None


def default_source_id():
    """id numérico del @DEFAULT_AUDIO_SOURCE@, o None si no se puede resolver."""
    try:
        out = subprocess.run(
            ["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True, text=True, check=False,
        ).stdout
        # Primera línea tipo: "id 58, type PipeWire:Interface:Node"
        first = out.strip().splitlines()[0] if out.strip() else ""
        for tok in first.replace(",", " ").split():
            if tok.isdigit():
                return int(tok)
    except (OSError, IndexError):
        pass
    return None


def is_muted(node_id):
    """True si el nodo quedó muteado, False si no, None si no se pudo leer.

    `wpctl get-volume <id>` devuelve algo como: "Volume: 1.00 [MUTED]".
    """
    try:
        out = subprocess.run(
            ["wpctl", "get-volume", str(node_id)],
            capture_output=True, text=True, check=False,
        ).stdout
        return "[MUTED]" in out
    except OSError:
        return None


# --- Notificación (toast vía D-Bus, sin depender de notify-send) -----------------------

def notify(muted):
    """Emite un toast de escritorio vía org.freedesktop.Notifications (gdbus)."""
    if muted is None:
        return
    if muted:
        icon = "microphone-sensitivity-muted-symbolic"
        body = "Micrófono muteado"
    else:
        icon = "audio-input-microphone-symbolic"
        body = "Micrófono activo"
    try:
        subprocess.run(
            [
                "gdbus", "call", "--session",
                "--dest", "org.freedesktop.Notifications",
                "--object-path", "/org/freedesktop/Notifications",
                "--method", "org.freedesktop.Notifications.Notify",
                "corsair-mute",          # app_name
                str(_NOTIFY_ID),         # replaces_id (in-place, no apila)
                icon,                    # app_icon
                "Corsair HS70",          # summary
                body,                    # body
                "[]",                    # actions
                "{'urgency': <byte 0>, 'transient': <true>}",  # hints
                "2000",                  # timeout ms
            ],
            capture_output=True, check=False,
        )
    except OSError as e:
        log(f"no pude emitir la notificación: {e}")


def should_notify(node_id):
    if NOTIFY_MODE == "never":
        return False
    if NOTIFY_MODE == "always":
        return True
    # auto: solo si el Corsair NO es el default (si lo es, cosmic-osd muestra el OSD nativo)
    return default_source_id() != node_id


# --- Beep --------------------------------------------------------------------------------

def _base_samples(notes):
    """Samples float (peak 1.0) del tono: lead de silencio + notas con fade anti-click."""
    fade = int(BEEP_RATE * BEEP_FADE_MS / 1000)
    n = int(BEEP_RATE * BEEP_NOTE_MS / 1000)
    data = [0.0] * int(BEEP_RATE * BEEP_LEAD_MS / 1000)
    for k, freq in enumerate(notes):
        if k:
            data += [0.0] * int(BEEP_RATE * BEEP_GAP_MS / 1000)
        for i in range(n):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i > n - fade:
                env = max(0.0, (n - i) / fade)
            data.append(env * math.sin(2 * math.pi * freq * i / BEEP_RATE))
    return data


def _wav_bytes(muted, peak):
    """WAV mono 16-bit del tono, escalado a la amplitud `peak`."""
    key = "mute" if muted else "unmute"
    if key not in _beep_base:
        _beep_base[key] = _base_samples(BEEP_MUTE_NOTES if muted else BEEP_UNMUTE_NOTES)
    frames = b"".join(
        struct.pack("<h", int(max(-1.0, min(1.0, s * peak)) * 32767)) for s in _beep_base[key]
    )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(BEEP_RATE)
        w.writeframes(frames)
    return buf.getvalue()


def raw_sink_gain():
    """Gain lineal CRUDO del sink del Corsair (channelVolumes de pw-dump), o None."""
    try:
        out = subprocess.run(
            ["pw-dump"], capture_output=True, text=True, check=False
        ).stdout
        for obj in json.loads(out):
            props = (obj.get("info") or {}).get("props") or {}
            if props.get("node.name") == CORSAIR_SINK:
                props_param = ((obj["info"]["params"].get("Props") or [{}])[0])
                cv = props_param.get("channelVolumes")
                if cv:
                    return cv[0]
    except (json.JSONDecodeError, OSError, KeyError, IndexError):
        pass
    return None


def play_beep(muted):
    """Reproduce el tono en el headset a nivel constante ~BEEP_TARGET (no bloqueante)."""
    if not BEEP_ENABLED or muted is None:
        return
    g = raw_sink_gain()
    if g is None:
        peak = BEEP_TARGET          # sink no hallado: nivel base sin compensar
    elif g <= 0.0001:
        return                      # sink en silencio: no se escucharía
    else:
        peak = max(0.0, min(1.0, BEEP_TARGET / g))
    data = _wav_bytes(muted, peak)

    # reapar procesos previos ya terminados (evita zombies)
    _beep_procs[:] = [p for p in _beep_procs if p.poll() is None]
    try:
        p = subprocess.Popen(
            ["pw-play", "--volume", "1.0", "--target", CORSAIR_SINK, "-"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        p.stdin.write(data)
        p.stdin.close()
        _beep_procs.append(p)
    except (OSError, BrokenPipeError) as e:
        log(f"no pude reproducir el beep: {e}")


# --- Toggle ----------------------------------------------------------------------------

def toggle_mute():
    node_id = corsair_mic_id()
    if node_id is None:
        log("mic del Corsair no presente, ignoro toggle")
        return
    subprocess.run(["wpctl", "set-mute", str(node_id), "toggle"], check=False)
    muted = is_muted(node_id)
    estado = "muteado" if muted else ("desmuteado" if muted is not None else "?")
    log(f"toggle mute (node {node_id}) -> {estado}")
    play_beep(muted)
    if should_notify(node_id):
        notify(muted)


# --- Loop principal --------------------------------------------------------------------

def find_device():
    for p in DEVICE_PATHS:
        if os.path.exists(p):
            return p
    return None


def main():
    last = 0.0
    while True:
        path = find_device()
        if not path:
            time.sleep(RECONNECT_S)
            continue
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError as e:
            log(f"no pude abrir {path}: {e}; reintento en {RECONNECT_S}s")
            time.sleep(RECONNECT_S)
            continue
        log(f"escuchando {path}")
        try:
            while True:
                data = os.read(fd, READ_SIZE)  # bloqueante
                if not data:
                    break
                if is_mute_press(data):
                    now = time.monotonic()
                    if now - last >= DEBOUNCE_S:
                        last = now
                        toggle_mute()
        except OSError as e:
            log(f"error leyendo {path}: {e}; reintento en {RECONNECT_S}s")
            time.sleep(RECONNECT_S)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass


if __name__ == "__main__":
    main()
