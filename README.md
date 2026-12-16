# FireflyFrp Linux Client

[English](README.md) | [简体中文](README_zh.md)

Native Linux client for FireflyFrp (萤火内网穿透), with a **CLI (command + daemon)** and a **GTK4 desktop GUI**. Feature parity with the Windows client:

- Login / registration / auto-login / remembered session / logout
- Username, remaining traffic, quota, rate limit, and concurrent tunnel limit
- Tunnel list (TCP / UDP / HTTP / HTTPS) with state (online, closed, starting, running in another client, quota exhausted, disconnected)
- Start / stop / take over / create / edit (name, local IP, port) / delete tunnels
- Quota exhaustion stops local tunnels with a clear message; a disabled account (403) logs out with a message
- HTTPS certificate validation: untrusted (e.g. self-signed) certificates prompt for confirmation and are remembered by SHA-256 fingerprint; certificates can also be pre-trusted in config
- Clicking the public address while online copies it and shows a toast
- Light / dark / follow-system theme (GUI)

## Repositories

- Server: <https://github.com/qin45/FireflyFrp-Server>
- Windows client: <https://github.com/qin45/FireflyFrp-Client>
- Android client: <https://github.com/qin45/FireflyFrp-Andriod-Client>
- Modified frp core (frps/frpc source): <https://github.com/qin45/FireflyFrp-Core>

## Architecture

Both front ends talk to a per-user daemon over a Unix socket. The daemon owns the session (restored automatically), polls `/api/v1/user`, manages one `frpc` process per tunnel, and stops tunnels on quota exhaustion.

Closing the terminal or the GUI window leaves the daemon and its tunnels running until `logout`, `stop`, or stopping the daemon.

## Installation

### Debian / Ubuntu

```bash
# GUI only (standalone package, no dependency on fireflyfrp-cli)
sudo dpkg -i fireflyfrp-gui_1.0.0_amd64.deb
sudo apt-get -f install   # if dependencies are missing

# Or CLI only
sudo dpkg -i fireflyfrp-cli_1.0.0_amd64.deb

# Installing both also works (their files do not conflict)
sudo dpkg -i fireflyfrp-cli_1.0.0_amd64.deb fireflyfrp-gui_1.0.0_amd64.deb
```

- `fireflyfrp-cli`: CLI, daemon, bundled `frpc`, systemd user unit, default `/etc/fireflyfrp/client.config.json`
- `fireflyfrp-gui`: **standalone package** with its own copy of the core modules, daemon and `frpc` under `/usr/lib/fireflyfrp-gui/`; it does not depend on `fireflyfrp-cli`. Includes the GTK4 GUI, desktop entry and icons

### Red Hat / Fedora / Rocky

```bash
# Standalone GUI package
sudo dnf install ./fireflyfrp-gui-1.0.0-1.*.x86_64.rpm
# Or the CLI package
sudo dnf install ./fireflyfrp-cli-1.0.0-1.*.x86_64.rpm
```

GUI runtime dependencies: `python3-gobject`, `gtk4`, `libadwaita`, `gobject-introspection` (Debian: `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`).

### Run from source (development)

```bash
cd FireflyFrp-Linux-Client
PYTHONPATH=src python3 -m fireflyfrp.cli version
PYTHONPATH=src python3 -m fireflyfrp.gui
```

Requires Python 3.11+; the CLI only uses the standard library, the GUI needs the PyGObject bindings for GTK4 and libadwaita.

## CLI usage `fireflyfrp-cli`

The first command automatically starts the daemon (`$XDG_RUNTIME_DIR/fireflyfrp/daemon.sock`).

```bash
# Register and log in (password is prompted when omitted)
fireflyfrp-cli register -u alice

# Log in; --server can be given when the server URL is not locked
fireflyfrp-cli login -s https://api.example.com -u alice

# Status (username, traffic, rate) and tunnel list
fireflyfrp-cli status
fireflyfrp-cli list
fireflyfrp-cli list --json

# Create a tunnel
fireflyfrp-cli create --type tcp --name ssh --local-ip 127.0.0.1 --local-port 22

# Start / stop / take over (name or ID)
fireflyfrp-cli start ssh
fireflyfrp-cli stop ssh
fireflyfrp-cli takeover ssh

# Edit (name-only keeps the running tunnel; changing local IP/port rotates the token and restarts)
fireflyfrp-cli edit ssh --name ssh2 --local-port 2222
fireflyfrp-cli edit ssh2 --local-ip 10.0.0.5

# Delete
fireflyfrp-cli delete ssh2 -y

# Change password (all sessions are invalidated)
fireflyfrp-cli password

# Pre-trust an HTTPS certificate (file path or SHA-256 fingerprint)
fireflyfrp-cli trust ./server.crt
fireflyfrp-cli trust sha256:AB:CD:...

# Logout / daemon control
fireflyfrp-cli logout
fireflyfrp-cli daemon              # ensure the daemon is running
fireflyfrp-cli daemon --stop       # stop the daemon (stops all tunnels)
fireflyfrp-cli daemon --foreground # run in the foreground for debugging
```

- When no local config exists or a tunnel runs in another client, the CLI asks whether to rotate the token; `--force` skips the confirmation.
- On an untrusted certificate the CLI prints the certificate details and asks whether to trust it.
- Every command accepts `--json`.

### systemd user service (optional)

The `fireflyfrp-cli` package installs `/usr/lib/systemd/user/fireflyfrp.service` (disabled by default):

```bash
systemctl --user enable --now fireflyfrp
systemctl --user status fireflyfrp
```

## GUI usage

Run `fireflyfrp` or open **FireflyFrp** from the application menu.

- Login page: server URL (hidden when `lockServerUrl` is true), username, password, remember login; toggle to registration.
- Main window: header with “New Tunnel / Refresh / More” and username; stats panel (remaining traffic, rate limit, concurrent limit); tunnel cards in a grid.
- Cards: start/stop switch, status, local target, public address (click to copy with a toast), traffic, edit / delete / take over.
- More menu: change password, light/dark mode, check updates, open-source licenses, log out.
- Closing the window only exits the GUI; the daemon and tunnels keep running. Use the card switch, More → Log out, or `fireflyfrp-cli daemon --stop` to stop them (with only the GUI installed, `python3 -m fireflyfrp.cli daemon --stop` from the bundled package path also works).
- If the GUI fails to start, errors are logged to `~/.local/share/fireflyfrp/logs/gui.log` (a `zenity`/`kdialog` dialog is attempted when available). Under WSLg it automatically uses the cairo software renderer to avoid blank windows.

## Configuration

User config: `${XDG_CONFIG_HOME:-~/.config}/fireflyfrp/client.config.json` (falls back to `/etc/fireflyfrp/client.config.json`).

```json
{
  "serverUrl": "",
  "lockServerUrl": false,
  "frpcPath": "",
  "pollIntervalSeconds": 3,
  "requestTimeoutSeconds": 10,
  "useSystemProxy": true,
  "trustedCertificates": []
}
```

| Field | Description |
|---|---|
| `serverUrl` | User service API URL, e.g. `https://api.example.com` |
| `lockServerUrl` | When `true` and `serverUrl` is set, hides the URL field on the login page |
| `frpcPath` | Custom `frpc` path; defaults to `/usr/lib/fireflyfrp/frpc` |
| `pollIntervalSeconds` | Daemon polling interval in seconds |
| `requestTimeoutSeconds` | API request timeout in seconds |
| `useSystemProxy` | Whether to use `http_proxy`/`https_proxy` environment variables |
| `trustedCertificates` | Pre-trusted certificate file paths (relative to the config directory) or SHA-256 fingerprints |

### Data directories (token files with 0600 permissions)

```
${XDG_DATA_HOME:-~/.local/share}/fireflyfrp/
  settings.json                    # last server/username, theme
  accounts/<accountKey>/auth.json  # login token (0600)
  tunnels/<tunnelId>.toml          # saved frpc config (0600)
  trusted-certs.json               # trusted certificates
  logs/                            # frpc logs
${XDG_RUNTIME_DIR}/fireflyfrp/
  daemon.sock                      # daemon socket (0600)
  run/<tunnelId>.toml              # runtime frpc config (removed on stop/exit)
```

### HTTPS certificate trust

Certificates are verified against the system CA store. On an untrusted certificate:

- CLI prints host, subject, issuer, SHA-256 and the error, then asks whether to trust and continue.
- GUI shows a certificate dialog with “Trust and continue”.
- Trusted certificates are stored in `trusted-certs.json` and trusted on later connections.
- Certificates can be pre-trusted via `trustedCertificates` in `client.config.json` or `fireflyfrp-cli trust`.

## Building

### Build Linux frpc

```bash
# Run in Windows Git Bash or Linux (needs Go and the FireflyFrp-Core source tree)
scripts/build-frpc.sh
# outputs vendor/frpc-linux-amd64
```

### Build Debian / RPM packages

```bash
# Stage rootfs trees under build/rootfs/{cli,gui}
packaging/stage.sh

# Debian/Ubuntu (requires dpkg-deb)
packaging/build-deb.sh
# dist/fireflyfrp-cli_1.0.0_amd64.deb, dist/fireflyfrp-gui_1.0.0_amd64.deb (standalone)

# Red Hat family (requires rpmbuild, e.g. sudo apt install rpm)
packaging/build-rpm.sh
# dist/fireflyfrp-cli-1.0.0-1.*.x86_64.rpm, dist/fireflyfrp-gui-1.0.0-1.*.x86_64.rpm (standalone)
```

## Tests

```bash
make test
# or
PYTHONPATH=src:. python3 -m unittest discover -s tests
```

Tests cover configuration, error localization, 0600 token storage, certificate trust storage, frpc config composition, daemon flows (login/create/start/edit/stop/delete, quota exhaustion, disabled account, session restore), the Unix socket protocol, and a CLI end-to-end flow against a fake backend.

## License

- Client code: MIT (see `LICENSE`)
- Bundled `frpc`: FireflyFrp-modified build based on frp 0.72.0 (source: <https://github.com/qin45/FireflyFrp-Core>), Apache License 2.0 (see `licenses/Apache-2.0.txt` and `THIRD_PARTY_NOTICES.md`)
