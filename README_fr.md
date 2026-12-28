<div align="center">

<h1><img src="docs/images/logo.svg" width="360" alt="afk-bt"></h1>

**Verrouille votre session Linux quand votre téléphone sort de la portée du Bluetooth.**

[![CI](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml/badge.svg)](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/alejandro-meza/afk-bt)](https://github.com/alejandro-meza/afk-bt/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey)](#installer)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[English](README.md) · [Español](README_es.md) · [Português (Brasil)](README_pt-BR.md) · [Deutsch](README_de.md) · **Français**

</div>

Un petit service systemd envoie des pings à votre téléphone par Bluetooth. Après
plusieurs pings consécutifs sans réponse, il verrouille toutes les sessions du PC. Il ne
fait que verrouiller : il ne déverrouille jamais, donc un téléphone usurpé ne peut pas
ouvrir votre session.

![Le menu d'afk-bt : le PC est protégé, le téléphone répond](docs/images/menu-en.png)

Développé sous Ubuntu 26.04 avec GNOME 50 (Wayland).

## Installer

Appairez d'abord le téléphone avec le PC et gardez-le à proximité. Utilisez ensuite
l'une de ces deux méthodes, pas les deux.

**Paquet Debian (Ubuntu, Debian).** Téléchargez le fichier `.deb` de la
[dernière version](https://github.com/alejandro-meza/afk-bt/releases/latest) puis, dans
le dossier où il se trouve :

```bash
sudo apt install ./afk-bt_0.4.1_all.deb
afk setup
```

**uv (autres distributions).** Nécessite systemd, polkit avec `pkexec`, BlueZ avec
`l2ping` et `bluetoothctl`, et `notify-send`.

```bash
uv tool install git+https://github.com/alejandro-meza/afk-bt
afk setup
```

`afk setup` liste les appareils appairés, teste celui que vous choisissez, démarre le
service et crée le raccourci Super+Maj+B dans GNOME. Lancez-le avec votre utilisateur de
bureau ; il appelle `sudo` quand c'est nécessaire.

## Utiliser

```bash
afk            # ouvre le menu
afk status     # dit si le PC est protégé
afk off        # cesse de verrouiller jusqu'à ce que vous le réactiviez ou redémarriez
afk on         # verrouille à nouveau
afk log        # événements récents
afk update     # installe la dernière version
```

Dans le menu, déplacez-vous avec les flèches, ouvrez avec Entrée et revenez avec Échap.
Les lettres entre crochets ouvrent directement une option. De là, vous pouvez activer ou
désactiver le verrouillage, voir les derniers verrouillages, modifier les réglages et le
téléphone, et choisir la langue.

Le verrouillage s'arme tout seul quand le téléphone répond. Tant qu'il n'a pas vu le
téléphone, `afk status` indique `WAITING` et rien n'est verrouillé. Si le Bluetooth du
PC est éteint, le verrouillage est en pause.

Le menu est en anglais ou en espagnol ; les commandes et leurs messages sont en anglais.

## Réglages

Modifiez-les dans le menu ou avec `afk config set NOM VALEUR`. Ceux que vous toucherez
le plus souvent :

| Réglage | Par défaut | Signification |
|---|---|---|
| `FAILURES` | 5 | Pings consécutifs sans réponse avant de verrouiller |
| `INTERVAL` | 10 | Secondes entre deux pings |
| `HISTORY_DAYS` | 7 | Jours d'historique des verrouillages conservés ; avec 0, aucun |

Avec les valeurs par défaut, il verrouille environ 75 secondes après le départ du
téléphone. Un téléphone à proximité manque un ping de temps en temps : s'il verrouille
alors qu'il ne devrait pas, consultez `afk stats` avant de modifier `FAILURES`.

## Limites

- C'est une commodité, pas une barrière de sécurité. Continuez à verrouiller à la main
  quand c'est important.
- La portée du Bluetooth est imprécise : le téléphone peut encore répondre depuis la
  pièce voisine.
- Il verrouille toutes les sessions de la machine, pas seulement la vôtre.
- Tout programme exécuté en tant que membre du groupe `sudo` ou `wheel` peut désactiver
  le verrouillage ou modifier ses réglages sans mot de passe, y compris par SSH. Ainsi
  le raccourci, le menu et `afk` fonctionnent sans rien demander. Il ne peut pas changer
  le téléphone, installer quoi que ce soit ni faire autre chose en tant que root.

## Désinstaller

```bash
# Paquet Debian
afk setup --remove            # supprime le raccourci
sudo apt remove afk-bt        # ou purge, pour effacer la configuration et l'historique

# uv : dans cet ordre, sinon le service reste installé
afk setup --remove            # avec --purge, efface la configuration et l'historique
uv tool uninstall afk-bt
```

Si vous avez installé la [skill pour agents](docs/agent-skill.md), lancez d'abord
`afk skill remove` : désinstaller afk-bt laisse ces copies là où elles sont.

## En savoir plus

Le reste de la documentation est en anglais :

- [Commandes, menu et états](docs/usage.md)
- [Configuration](docs/configuration.md) : tous les réglages, les fichiers et la sortie JSON
- [Mise à jour](docs/updating.md) : ce que `afk update` vérifie et ce qui sort du PC
- [Historique des verrouillages](docs/history.md) : ce qui est conservé, statistiques et faux verrouillages
- [Skill pour agents](docs/agent-skill.md) : laissez un agent expliquer un verrouillage et ajuster les réglages
- [Langues du menu](docs/languages.md) : ajouter ou modifier une traduction
- [Contribuer](CONTRIBUTING.md)

## Licence

[MIT](LICENSE), © 2026 Alejandro Meza.

Le logo a été généré avec [logolith](https://github.com/alejandro-meza/logolith).
