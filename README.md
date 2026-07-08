# CorsairMuteControl

Hace que el **botón físico de mute** del headset **Corsair HS70 Pro Wireless** vuelva a
mutear/desmutear el micrófono en Linux (Pop!_OS 24.04, COSMIC/Wayland, PipeWire).

En Windows ese botón lo maneja iCUE con un protocolo propietario. En Linux el botón no
genera un evento de teclado: emite un HID report vendor-specific en `/dev/hidrawN`. Este
proyecto escucha ese report y, por cada pulsación, togglea el mute **solo del micrófono
del Corsair** en PipeWire (apuntando por `node.name`, no al input default del sistema).

Además, imita el *audio cue* de iCUE: reproduce un tono corto en el propio headset al
togglear (agudo→grave al mutear, grave→agudo al desmutear), para saber el estado sin mirar
la pantalla.

## Componentes

| Archivo | Destino | Qué hace |
|---|---|---|
| `corsair-mute-daemon.py` | `~/.local/bin/` | Escucha el HID report y togglea el mute del mic del Corsair. |
| `99-corsair-hs70.rules` | `/etc/udev/rules.d/` | ACL de acceso (`uaccess`) + symlink estable `/dev/corsair-hs70`. |
| `corsair-mute.service` | `~/.config/systemd/user/` | Corre el daemon como servicio de usuario. |
| `install.sh` / `uninstall.sh` | — | Despliegan / revierten todo. |

## Instalación

```bash
./install.sh
```

Pide sudo una vez (para la regla udev). Al final muestra el estado del symlink, la ACL y
el servicio.

Para ver los toggles en vivo:

```bash
journalctl --user -u corsair-mute.service -f
```

Apretá el botón de mute del headset: debería aparecer una línea `toggle mute (node N) ->
muteado/desmuteado` por pulsación.

## Notificación en pantalla

Por defecto (`CORSAIR_MUTE_NOTIFY=auto`) el daemon emite un toast propio **solo cuando el
Corsair no es el micrófono default**. Cuando el Corsair *es* el default, deja que aparezca
el OSD nativo de COSMIC (`cosmic-osd`), evitando duplicar.

Modos (variable de entorno en el `.service`, sección `[Service]` con `Environment=`):

- `auto` (default): toast propio solo si el Corsair no es el default.
- `always`: siempre toast propio.
- `never`: nunca toast propio (solo log).

## Beep en el headset (audio cue)

Al togglear, el daemon reproduce un tono corto **en el headset del Corsair**: mute =
agudo→grave ("apagado"), unmute = grave→agudo ("encendido"). Se genera en memoria (sin
archivos ni dependencias) y se toca con `pw-play`.

- **Activar/desactivar:** variable `CORSAIR_MUTE_BEEP=on|off` (default `on`).
- **Nivel:** constante `BEEP_TARGET` (0..1, default `0.15`) en el daemon.
- **Independencia del volumen:** el volumen de software del SO usa escala **cúbica** en
  `wpctl`; el daemon lee el gain lineal crudo de `pw-dump` y escala la amplitud del WAV a
  `BEEP_TARGET / gain`, tocando a `--volume 1.0`. Así el beep suena al **mismo nivel**
  aunque cambies el volumen del sistema. Límite: con amplitud tope 1.0, se mantiene
  constante hasta un volumen de software de ~`BEEP_TARGET^(1/3)` (~53% con 0.15); por
  debajo, baja.

  > La **ruedita física** del headset es volumen de *hardware* (post-DAC), invisible a
  > PipeWire: atenúa el beep junto con todo lo demás y no se puede compensar por software.

## Verificación de que mutea SOLO el Corsair

```bash
# 1. ver los dos micrófonos y cuál es el default (*)
wpctl status | grep -A4 Sources:

# 2. poner el mic onboard como default y comprobar que el botón sigue muteando el Corsair
wpctl set-default <id_onboard>
#   -> apretar el botón; en `wpctl status` debe mutearse la Source del Corsair, no el default

# 3. volver el default al Corsair
wpctl set-default <id_corsair>
```

## Troubleshooting

- **`/dev/corsair-hs70` no existe:** el headset está apagado, o enumeró con otro PID.
  ```bash
  lsusb | grep -i corsair
  udevadm info -a -n /dev/hidraw3 | grep -E 'idVendor|idProduct|bInterfaceNumber'
  ```
  Si el PID cambió respecto de `0a4f`, ajustar `99-corsair-hs70.rules`.

- **Sin permiso sobre el device:** la ACL de `uaccess` se otorga al usuario de la sesión
  gráfica *activa*. Verificar:
  ```bash
  getfacl -p /dev/corsair-hs70          # debe listar user:<usuario>:rw-
  loginctl show-session "$XDG_SESSION_ID" -p Active   # Active=yes
  ```

- **El primer toggle tras login falla:** el `ExecStartPre` del service espera hasta 30s a
  que PipeWire responda. Si aun así falla, revisar `systemctl --user status corsair-mute`.

- **Se pierden pulsaciones:** reportado a nivel wireless. El daemon lee en buffers de 64
  bytes y aplica debounce de 0.4s (una ráfaga = un toggle).

- **El `node.name` del mic cambió** (tras una actualización de Corsair/PipeWire):
  reobtenerlo y actualizar `CORSAIR_NODE` en el daemon:
  ```bash
  wpctl status                          # sección Sources, o:
  pw-dump | jq -r '.[] | select(.info.props."media.class"=="Audio/Source") | .info.props."node.name"'
  ```

## Limitaciones conocidas

- **El indicador de mute propio de la app no se sincroniza (cosmético).** El mute *sí es
  efectivo*: el daemon mutea el nodo source del Corsair (id 58) y PipeWire entrega
  silencio a quien capture de ese nodo. Verificado con `wpctl status` durante una llamada
  en Teams (navegador Zen): el cliente captura directo del nodo 58
  (`input_MONO < CORSAIR HS70 ...:capture_MONO`), sin source virtual intermedio, así que
  al mutear el 58 el interlocutor deja de escucharte. Lo único que NO ocurre es que el
  botón de mute *de la app* (Teams, Meet, etc.) se prenda: la app no tiene forma de
  enterarse de un mute externo hecho a nivel de PipeWire. Es solo visual.

  > Salvedad: esto vale mientras la app capture del nodo del Corsair. Si alguna app
  > capturara de otro nodo (otro source, o un `echo-cancel-source` virtual), el mute del
  > 58 no la afectaría. Diagnóstico: `wpctl status` en llamada → ver de qué source cuelga
  > el stream `input_*`.

## Desinstalar

```bash
./uninstall.sh
```

## Licencia

[GPLv3](LICENSE) © Gaston.
