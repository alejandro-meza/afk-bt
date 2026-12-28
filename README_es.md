<div align="center">

<h1><img src="docs/images/logo.svg" width="360" alt="afk-bt"></h1>

**Bloquea tu sesión de Linux cuando tu celular sale del alcance del Bluetooth.**

[![CI](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml/badge.svg)](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/alejandro-meza/afk-bt)](https://github.com/alejandro-meza/afk-bt/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey)](#instalar)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[English](README.md) · **Español** · [Português (Brasil)](README_pt-BR.md) · [Deutsch](README_de.md) · [Français](README_fr.md)

</div>

Un servicio chico de systemd le hace ping al celular por Bluetooth. Después de varios
pings seguidos sin respuesta, bloquea todas las sesiones de la PC. Solo bloquea: nunca
desbloquea, así que un celular falsificado no puede abrir tu sesión.

![El menú de afk-bt: la PC está protegida, el celular responde](docs/images/menu-es.png)

Desarrollado en Ubuntu 26.04 con GNOME 50 (Wayland).

## Instalar

Primero emparejá el celular con la PC y dejalo cerca. Después usá una de estas dos
formas, no las dos.

**Paquete Debian (Ubuntu, Debian).** Bajá el archivo `.deb` de la
[última versión](https://github.com/alejandro-meza/afk-bt/releases/latest) y, en la
carpeta donde quedó:

```bash
sudo apt install ./afk-bt_0.4.1_all.deb
afk setup
```

**uv (otras distribuciones).** Necesita systemd, polkit con `pkexec`, BlueZ con `l2ping`
y `bluetoothctl`, y `notify-send`.

```bash
uv tool install git+https://github.com/alejandro-meza/afk-bt
afk setup
```

`afk setup` lista los dispositivos emparejados, prueba el que elijas, arranca el
servicio y crea el atajo Super+Shift+B en GNOME. Correlo con tu usuario de escritorio;
llama a `sudo` cuando hace falta.

## Usar

```bash
afk            # abre el menú
afk status     # dice si la PC está protegida
afk off        # deja de bloquear hasta que lo prendas de nuevo o reinicies
afk on         # vuelve a bloquear
afk log        # eventos recientes
afk update     # instala la última versión
```

El menú se abre en inglés. Para pasarlo a español, corré `afk language es` o elegilo en
Idioma. Movete con las flechas, abrí con Enter y volvé con Esc. Las letras entre
corchetes abren una opción directamente. Desde ahí podés prender o apagar el bloqueo,
ver los últimos bloqueos, cambiar los ajustes y el celular, y elegir el idioma.

El bloqueo se arma solo cuando el celular responde. Mientras no lo vio, `afk status`
dice `WAITING` y nada se bloquea. Si el Bluetooth de la PC está apagado, el bloqueo
queda en pausa.

Los comandos y sus mensajes están en inglés; el menú, en inglés o en español.

## Ajustes

Se cambian en el menú o con `afk config set NOMBRE VALOR`. Los que más vas a tocar:

| Ajuste | Por defecto | Qué es |
|---|---|---|
| `FAILURES` | 5 | Pings seguidos sin respuesta antes de bloquear |
| `INTERVAL` | 10 | Segundos entre pings |
| `HISTORY_DAYS` | 7 | Días de historial de bloqueos que se guardan; con 0, ninguno |

Con los valores por defecto bloquea unos 75 segundos después de que el celular se va.
Un celular que está cerca pierde algún ping cada tanto: si bloquea cuando no debe, mirá
`afk stats` antes de cambiar `FAILURES`.

## Límites

- Es una comodidad, no una barrera de seguridad. Seguí bloqueando a mano cuando importa.
- El alcance del Bluetooth es impreciso: el celular puede seguir respondiendo desde la
  habitación de al lado.
- Bloquea todas las sesiones de la máquina, no solo la tuya.
- Cualquier programa que corra como miembro del grupo `sudo` o `wheel` puede apagar el
  bloqueo o cambiar sus ajustes sin contraseña, también por SSH. Así el atajo, el menú
  y `afk` funcionan sin preguntar. No puede cambiar el celular, instalar nada ni hacer
  otra cosa como root.

## Desinstalar

```bash
# Paquete Debian
afk setup --remove            # quita el atajo
sudo apt remove afk-bt        # o purge, para borrar la configuración y el historial

# uv: en este orden, o el servicio queda instalado
afk setup --remove            # con --purge borra la configuración y el historial
uv tool uninstall afk-bt
```

Si instalaste la [skill para agentes](docs/agent-skill.md), corré antes `afk skill remove`:
desinstalar afk-bt deja esas copias donde están.

## Más

El resto de la documentación está en inglés:

- [Comandos, menú y estados](docs/usage.md)
- [Configuración](docs/configuration.md): todos los ajustes, los archivos y la salida JSON
- [Actualizar](docs/updating.md): qué comprueba `afk update` y qué sale de la PC
- [Historial de bloqueos](docs/history.md): qué se guarda, estadísticas y bloqueos falsos
- [Skill para agentes](docs/agent-skill.md): que un agente explique un bloqueo y ajuste la configuración
- [Idiomas del menú](docs/languages.md): sumar o cambiar una traducción
- [Cómo contribuir](CONTRIBUTING.md)

## Licencia

[MIT](LICENSE), © 2026 Alejandro Meza.

El logo se generó con [logolith](https://github.com/alejandro-meza/logolith).
