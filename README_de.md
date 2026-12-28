<div align="center">

<h1><img src="docs/images/logo.svg" width="360" alt="afk-bt"></h1>

**Sperrt deine Linux-Sitzung, wenn dein Handy die Bluetooth-Reichweite verlässt.**

[![CI](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml/badge.svg)](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/alejandro-meza/afk-bt)](https://github.com/alejandro-meza/afk-bt/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey)](#installieren)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[English](README.md) · [Español](README_es.md) · [Português (Brasil)](README_pt-BR.md) · **Deutsch** · [Français](README_fr.md)

</div>

Ein kleiner systemd-Dienst pingt dein Handy über Bluetooth an. Nach mehreren
unbeantworteten Pings in Folge sperrt er alle Sitzungen des PCs. Er sperrt nur: Er
entsperrt nie, deshalb kann ein gefälschtes Handy deine Sitzung nicht öffnen.

![Das Menü von afk-bt: Der PC ist geschützt, das Handy antwortet](docs/images/menu-en.png)

Entwickelt unter Ubuntu 26.04 mit GNOME 50 (Wayland).

## Installieren

Kopple zuerst das Handy mit dem PC und lass es in der Nähe. Nutze dann einen dieser
beiden Wege, nicht beide.

**Debian-Paket (Ubuntu, Debian).** Lade die `.deb`-Datei der
[neuesten Version](https://github.com/alejandro-meza/afk-bt/releases/latest) herunter
und führe in dem Ordner, in dem sie liegt, Folgendes aus:

```bash
sudo apt install ./afk-bt_0.4.1_all.deb
afk setup
```

**uv (andere Distributionen).** Benötigt systemd, polkit mit `pkexec`, BlueZ mit
`l2ping` und `bluetoothctl` sowie `notify-send`.

```bash
uv tool install git+https://github.com/alejandro-meza/afk-bt
afk setup
```

`afk setup` listet die gekoppelten Geräte auf, testet das gewählte, startet den Dienst
und legt in GNOME das Tastenkürzel Super+Umschalt+B an. Führe es als dein
Desktop-Benutzer aus; es ruft `sudo` auf, wenn es nötig ist.

## Benutzen

```bash
afk            # öffnet das Menü
afk status     # sagt, ob der PC geschützt ist
afk off        # sperrt nicht mehr, bis du es wieder einschaltest oder neu startest
afk on         # sperrt wieder
afk log        # letzte Ereignisse
afk update     # installiert die neueste Version
```

Im Menü bewegst du dich mit den Pfeiltasten, öffnest mit Enter und gehst mit Esc
zurück. Die Buchstaben in eckigen Klammern öffnen einen Eintrag direkt. Dort kannst du
die Sperre ein- oder ausschalten, die letzten Sperrungen ansehen, die Einstellungen und
das Handy ändern und die Sprache wählen.

Die Sperre wird von selbst scharf, sobald das Handy antwortet. Solange der Dienst das
Handy noch nicht gesehen hat, meldet `afk status` `WAITING`, und nichts wird gesperrt.
Ist das Bluetooth des PCs ausgeschaltet, pausiert die Sperre.

Das Menü gibt es auf Englisch und Spanisch; die Befehle und Meldungen sind auf Englisch.

## Einstellungen

Ändere sie im Menü oder mit `afk config set NAME WERT`. Die wichtigsten:

| Einstellung | Standard | Bedeutung |
|---|---|---|
| `FAILURES` | 5 | Unbeantwortete Pings in Folge, bevor gesperrt wird |
| `INTERVAL` | 10 | Sekunden zwischen zwei Pings |
| `HISTORY_DAYS` | 7 | Tage, für die der Sperrverlauf aufbewahrt wird; bei 0 keiner |

Mit den Standardwerten sperrt er etwa 75 Sekunden, nachdem das Handy weg ist. Auch ein
Handy in der Nähe verpasst ab und zu einen Ping: Wenn er sperrt, obwohl er nicht soll,
sieh dir `afk stats` an, bevor du `FAILURES` änderst.

## Grenzen

- Das ist eine Bequemlichkeit, keine Sicherheitsgrenze. Sperre weiter von Hand, wenn es
  darauf ankommt.
- Die Bluetooth-Reichweite ist ungenau: Das Handy kann auch aus dem Nebenzimmer noch antworten.
- Er sperrt alle Sitzungen des Rechners, nicht nur deine.
- Jedes Programm, das als Mitglied der Gruppe `sudo` oder `wheel` läuft, kann die Sperre
  ohne Passwort ausschalten oder ihre Einstellungen ändern, auch über SSH. So
  funktionieren das Tastenkürzel, das Menü und `afk` ohne Nachfrage. Es kann weder das
  Handy ändern noch etwas installieren oder sonst etwas als root tun.

## Deinstallieren

```bash
# Debian-Paket
afk setup --remove            # entfernt das Tastenkürzel
sudo apt remove afk-bt        # oder purge, um Konfiguration und Verlauf zu löschen

# uv: in dieser Reihenfolge, sonst bleibt der Dienst installiert
afk setup --remove            # mit --purge werden Konfiguration und Verlauf gelöscht
uv tool uninstall afk-bt
```

Wenn du den [Agent-Skill](docs/agent-skill.md) installiert hast, führe vorher
`afk skill remove` aus: Beim Deinstallieren von afk-bt bleiben diese Kopien, wo sie sind.

## Mehr

Die übrige Dokumentation ist auf Englisch:

- [Befehle, Menü und Zustände](docs/usage.md)
- [Konfiguration](docs/configuration.md): alle Einstellungen, die Dateien und die JSON-Ausgabe
- [Aktualisieren](docs/updating.md): was `afk update` prüft und was den PC verlässt
- [Sperrverlauf](docs/history.md): was gespeichert wird, Statistiken und falsche Sperrungen
- [Agent-Skill](docs/agent-skill.md): Ein Coding-Agent erklärt eine Sperrung und passt die Einstellungen an
- [Menüsprachen](docs/languages.md): eine Übersetzung hinzufügen oder ändern
- [Mitwirken](CONTRIBUTING.md)

## Lizenz

[MIT](LICENSE), © 2026 Alejandro Meza.

Das Logo wurde mit [logolith](https://github.com/alejandro-meza/logolith) erzeugt.
