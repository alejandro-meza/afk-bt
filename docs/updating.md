# Updating afk-bt

```bash
afk update            # show the latest version, ask, and install it
afk update --check    # only look; add --json for programs
afk update FILE.deb   # install a package you already have, without network
```

`afk update` installs in the way you installed afk-bt. It asks for your password,
waits up to 90 seconds for the phone to answer, and says whether the PC is protected
and how to go back. It says so only after the new version is the one running. It exits
with status 3 if it installed but could not confirm that the PC is protected, and with
status 1 if the installation failed or it could not tell which version ended up installed. Without a
terminal it needs `--yes`. The two latest packages it installed stay in
`~/.cache/afk-bt/packages/`.

With `FILE.deb`, apt downloads nothing and adds no recommended packages. If a
dependency is missing, nothing is installed and `afk update` shows the `sudo apt install`
command that downloads it. An older package needs `--allow-downgrade`. Versions before
0.4.0 are refused: install them by hand with
`sudo apt install --allow-downgrades ./FILE.deb`, which may turn the lock back on.

From a checkout, update the checkout and run `bin/afk setup`.

Set `UPDATE_CHECK` to `yes` to look once a day and get one notification for each new
version. It is off by default, and nothing installs by itself.

**What leaves the PC.** Of afk-bt, only `afk update` and the daily query use the network,
always as your user. Installing is done by `apt` or `uv`, which make their own connections
and may download dependencies. The query and the download ask GitHub for the latest release, so GitHub sees your IP address and a
program called `afk-bt`. They do not send your version, name, phone, settings or
history. If GitHub answers that the releases do not exist, as it does for a private
copy of the repository, the query goes through GitHub CLI (`gh`) with your GitHub
account, so GitHub knows who asks. afk-bt does not read or store the token.

**What is checked.** Before asking for the password, `afk update` compares the size and
SHA-256 of a downloaded package with the ones GitHub publishes, and checks its name and
version. That detects a damaged or replaced download. It does not protect you from
someone who controls the GitHub account, because the packages are not signed. For a
file you supply, it checks only the name, architecture and version. With uv, it
installs the tag of the release from GitHub, also when the first copy came from PyPI,
and relies on uv and git for the download.

**What is installed.** With a package, `afk update` asks for the password once and, already
as root, copies the file to a temporary folder that only root can change, compares the
SHA-256 of that copy with the one of the file that it checked, and gives that copy to apt.
If the file changed in between, nothing is installed. The temporary folder is removed
afterwards. This holds for a downloaded package and for a file you supply. The copy that
your user checks, and the packages kept in `~/.cache/afk-bt/packages/`, can be read by
your user only.

These updates keep `/etc/default/afk-bt`, `/etc/afk-bt/settings` and lock history.
An update restarts a running lock service, which locks again once the phone answers
it, and starts one that had failed. If the lock is off, it stays off. `afk update`
says that the PC is protected only after the phone answers the new version. If the
installation was interrupted or the lock did not stay off, it says so and exits with
status 3. If a setup did not finish, `afk update` asks you to run `afk setup` again.
To switch from
uv to the package, install the package and run `/usr/bin/afk setup` to remove the
copy in `/usr/local`. Then run `uv tool uninstall afk-bt` so the packaged `afk`
is the command found on your PATH.

[Back to the README](../README.md)
