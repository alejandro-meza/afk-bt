<div align="center">

<h1><img src="docs/images/logo.svg" width="360" alt="afk-bt"></h1>

**Bloqueia a sua sessão do Linux quando o seu celular sai do alcance do Bluetooth.**

[![CI](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml/badge.svg)](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/alejandro-meza/afk-bt)](https://github.com/alejandro-meza/afk-bt/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey)](#instalar)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[English](README.md) · [Español](README_es.md) · **Português (Brasil)** · [Deutsch](README_de.md) · [Français](README_fr.md)

</div>

Um pequeno serviço do systemd faz ping no celular por Bluetooth. Depois de vários pings
seguidos sem resposta, ele bloqueia todas as sessões do PC. Ele só bloqueia: nunca
desbloqueia, então um celular falsificado não consegue abrir a sua sessão.

![O menu do afk-bt: o PC está protegido, o celular responde](docs/images/menu-en.png)

Desenvolvido no Ubuntu 26.04 com GNOME 50 (Wayland).

## Instalar

Primeiro pareie o celular com o PC e deixe-o por perto. Depois use uma destas duas
formas, não as duas.

**Pacote Debian (Ubuntu, Debian).** Baixe o arquivo `.deb` da
[versão mais recente](https://github.com/alejandro-meza/afk-bt/releases/latest) e, na
pasta onde ele está:

```bash
sudo apt install ./afk-bt_0.4.1_all.deb
afk setup
```

**uv (outras distribuições).** Precisa de systemd, polkit com `pkexec`, BlueZ com
`l2ping` e `bluetoothctl`, e `notify-send`.

```bash
uv tool install git+https://github.com/alejandro-meza/afk-bt
afk setup
```

O `afk setup` lista os dispositivos pareados, testa o que você escolher, inicia o serviço
e cria o atalho Super+Shift+B no GNOME. Execute-o com o seu usuário da área de trabalho;
ele chama o `sudo` quando precisa.

## Usar

```bash
afk            # abre o menu
afk status     # diz se o PC está protegido
afk off        # para de bloquear até você ligar de novo ou reiniciar
afk on         # volta a bloquear
afk log        # eventos recentes
afk update     # instala a versão mais recente
```

No menu, mova-se com as setas, abra com Enter e volte com Esc. As letras entre colchetes
abrem uma opção diretamente. Dali você pode ligar ou desligar o bloqueio, ver os últimos
bloqueios, mudar os ajustes e o celular, e escolher o idioma.

O bloqueio se arma sozinho quando o celular responde. Enquanto ele não viu o celular,
`afk status` diz `WAITING` e nada é bloqueado. Se o Bluetooth do PC estiver desligado, o
bloqueio fica em pausa.

O menu está em inglês ou em espanhol; os comandos e as mensagens, em inglês.

## Ajustes

Mude-os no menu ou com `afk config set NOME VALOR`. Os que você mais deve mexer:

| Ajuste | Padrão | O que é |
|---|---|---|
| `FAILURES` | 5 | Pings seguidos sem resposta antes de bloquear |
| `INTERVAL` | 10 | Segundos entre pings |
| `HISTORY_DAYS` | 7 | Dias de histórico de bloqueios guardados; com 0, nenhum |

Com os valores padrão, ele bloqueia cerca de 75 segundos depois que o celular se afasta.
Um celular que está por perto perde um ping de vez em quando: se ele bloquear quando não
deve, veja `afk stats` antes de mudar `FAILURES`.

## Limites

- É uma comodidade, não uma barreira de segurança. Continue bloqueando à mão quando
  for importante.
- O alcance do Bluetooth é impreciso: o celular pode continuar respondendo do cômodo ao lado.
- Ele bloqueia todas as sessões da máquina, não só a sua.
- Qualquer programa executado como membro do grupo `sudo` ou `wheel` pode desligar o
  bloqueio ou mudar os ajustes sem senha, também por SSH. Assim o atalho, o menu e o
  `afk` funcionam sem perguntar. Ele não pode mudar o celular, instalar nada nem fazer
  outra coisa como root.

## Desinstalar

```bash
# Pacote Debian
afk setup --remove            # remove o atalho
sudo apt remove afk-bt        # ou purge, para apagar a configuração e o histórico

# uv: nesta ordem, ou o serviço continua instalado
afk setup --remove            # com --purge apaga a configuração e o histórico
uv tool uninstall afk-bt
```

Se você instalou a [skill para agentes](docs/agent-skill.md), execute antes
`afk skill remove`: desinstalar o afk-bt deixa essas cópias onde estão.

## Mais

O restante da documentação está em inglês:

- [Comandos, menu e estados](docs/usage.md)
- [Configuração](docs/configuration.md): todos os ajustes, os arquivos e a saída JSON
- [Atualizar](docs/updating.md): o que o `afk update` verifica e o que sai do PC
- [Histórico de bloqueios](docs/history.md): o que é guardado, estatísticas e bloqueios falsos
- [Skill para agentes](docs/agent-skill.md): deixe um agente explicar um bloqueio e ajustar a configuração
- [Idiomas do menu](docs/languages.md): adicionar ou mudar uma tradução
- [Como contribuir](CONTRIBUTING.md)

## Licença

[MIT](LICENSE), © 2026 Alejandro Meza.

O logo foi gerado com o [logolith](https://github.com/alejandro-meza/logolith).
