# Contributing to afk-bt

Use English for code, comments, messages, tests and documentation. Menu translations
live in the locale files.

## Tests

```bash
python3 -B -m unittest discover -s tests
uvx --from shellcheck-py shellcheck bin/* sbin/* share/afk-bt/setup share/afk-bt/set-config share/afk-bt/*.sh share/afk-bt/logo/logo.sh scripts/* debian/postinst debian/postrm
scripts/build-deb    # builds dist/*.deb in a container and runs lintian
scripts/test-deb     # installs, configures, removes and purges it in a container
```

The unit tests replace `l2ping`, `bluetoothctl`, `loginctl`, `systemctl`, `sudo` and
`gsettings` with fakes, so they need no Bluetooth and change nothing on the machine.
Neither they nor the container cover the systemd sandbox or real Bluetooth: after
changing the unit, install it and check that the session really locks.

## Menu translations

Copy `share/afk-bt/locales/en.json` to a file named for the new language code.
Set `language` to the language's own name and translate the `texts` values.
Keep the keys and the placeholders in braces. Omitted texts appear in English.

To try it for yourself, save the file in `~/.config/afk-bt/locales/` or
`$XDG_CONFIG_HOME/afk-bt/locales/`. Test it with `AFK_LANG=CODE bin/afk` and
check for diagnostics with `bin/afk language`. To contribute it for everybody,
place it in `share/afk-bt/locales/` in the checkout. Run
`python3 -B -m unittest discover -s tests` and try each screen in an
80-column, 24-row terminal. The menu uses the system Python by default.
Set `AFK_PYTHON` to try another Python with prompt_toolkit 3.0.28 or newer.

## Packaging

- The Debian package installs under `/usr`; `afk setup` from a checkout or from the
  Python package installs under `/usr/local`. Both use the same `.in` templates.
- `/etc/default/afk-bt` is written by `afk setup`, not shipped as a conffile.
- For a release, set the version in `pyproject.toml`, `debian/changelog`, `share/afk-bt/version` and the
  package name in every `README*.md`; a test compares them.
- `README.md` and its translations (`README_es.md`, `README_pt-BR.md`, `README_de.md`, `README_fr.md`) say
  the same: change them together. The guides in
  `docs/` are in English only.
- A `v*` tag publishes the Python package on PyPI through `.github/workflows/release.yml`; running that
  workflow by hand only uploads a `.devN` rehearsal to TestPyPI. The Debian package is built with
  `scripts/build-deb` and attached to the GitHub release by hand.

## Design rules

- The service only locks. It must never unlock a session.
- `afk-bt` publishes `state failures max_failures` in `/run/afk-bt/state`, and
  `afk` reads it. Do not derive state from log messages.
- Never commit a real phone address; tests use `02:00:00:00:00:01`.

## Commit messages

Conventional Commits in English: `feat: …`, `fix: …`, `chore(release): X.Y.Z`.
