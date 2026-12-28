# Menu languages

Put a UTF-8 JSON file named for its language code in `~/.config/afk-bt/locales/`
or `$XDG_CONFIG_HOME/afk-bt/locales/`. For example, save this as `en.json` to
change one English label.

```json
{"texts": {"menu.off": "Stop the lock"}}
```

For a new code, add a `language` field with the language's name. Use the text keys
and brace placeholders from `share/afk-bt/locales/en.json` in the source.
Missing keys fall back to the installed language and then to English. Select a
language in the menu or run `afk language CODE`. Run `afk language` to see any
file problems on standard error. Package upgrades, removal and purges keep these
user files. See [CONTRIBUTING.md](../CONTRIBUTING.md) to add an installed language.

[Back to the README](../README.md)
