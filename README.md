<p align="center">
  <img src="docs/images/logo.svg" width="112" height="112" alt="Reforger Server Manager logo">
</p>

# Reforger Server Manager

A web-based manager for running one or more [Arma Reforger Dedicated Servers](https://community.bistudio.com/wiki/Arma_Reforger:Server_Hosting) with Docker. Create reusable templates, manage scenarios and Workshop mods, download server files with SteamCMD, and operate every server from one browser UI.

It runs on Linux, a public VPS, or Windows 10/11 through Docker Desktop. The project is stable and feature-complete; current work focuses on maintenance, compatibility, and fixes.

**Container image:** `ghcr.io/tubalainen/reforger-server-manager:latest`

[Installation](docs/installation.md) · [Feature tour](docs/features.md) · [Releases](https://github.com/tubalainen/reforger-server-manager/releases) · [Video tutorials](#video-tutorials)

![Servers overview](docs/images/06-servers-overview.png)

## Video tutorials

A four-part series on YouTube, recorded on a real install ([the whole playlist](https://www.youtube.com/playlist?list=PLbHMyJR6yeVw)):

1. [Install it at home](https://youtu.be/O-hlgzCplFs): hardware, Debian, the one-line installer, logging in, firewalls and port forwarding, and your first server.
2. [The Library](https://youtu.be/05tlCHJqAdc): building a server template, mods and load order, mod lists, and Test, Dev and Prod.
3. [Servers, System and the AI helpers](https://youtu.be/W5p71OkeAAQ): every server setting, saves, players, server files, and troubleshooting Ask AI.
4. [Advanced](https://youtu.be/pzvHLpP-0OM): the `rsm` command, several communities on one machine, and the Server Supervisor.

## Highlights

- Run multiple isolated stable or experimental servers.
- Build reusable templates for scenarios, mods, admins, bans, whitelist, and server settings.
- Search the Workshop, resolve dependencies, lock versions, and control mod order, with every mod kept after what it requires.
- Ask an AI what a server error means — optionally a local [Ollama](docs/installation.md#ai-error-explanations-with-ollama-optional) on a 4 GB GPU.
- Download and update server files through SteamCMD with live progress.
- Start, stop, restart, monitor, and inspect live logs from the browser.
- Keep a **player history**: who joined which server, from which IP, with Steam, Bohemia and BattlEye ids, for how long, which faction and what they did as Game Master — searchable across all your servers and exportable as CSV.
- See connected players by name, and open a **Nerd stats** panel for the server's own per-frame figures — frame time, AI, vehicles, projectiles, streaming and each connection's ping and packet loss.
- Schedule restarts and optionally update or restart servers when new builds are detected.
- Back up and restore every server template and mod list as one file.
- Back up, download and restore each server's saved world, including one written under a template the server no longer runs — or force a combination the manager would refuse.
- Import or export `config.json` while preserving settings the UI does not know about.
- Keep Docker access behind the manager's own Docker gate, which lets it see and touch only its own containers and folders; managed containers run with `no-new-privileges`.
- Run several independent installs on one machine — one per team, say — each with its own name, ports and data ([how](docs/installation.md#several-installs-on-one-machine)).
- See every install on the machine on one read-only page, the [Server Supervisor](docs/installation.md#the-server-supervisor): each team's servers, players, CPU and memory, and what needs attention.

See the [feature tour](docs/features.md) for screenshots and the complete capability list.

## Quick start

Choose the setup that matches where the manager will run. The installers generate credentials and start the stack; detailed prerequisites, networking, security, updates, and uninstall instructions are in the [installation guide](docs/installation.md).

| Platform | Install | Open |
|---|---|---|
| Linux at home or on a LAN | `curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/linux/install-local.sh \| sudo sh` | `http://localhost:7780` |
| Linux VPS with a domain | `curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/linux/install-vps.sh \| sudo sh` | `https://your-domain` |
| Windows 10/11 | Run the commands below in PowerShell | `http://localhost:7780` |

```powershell
$installer = "$env:TEMP\reforger-install.ps1"
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/windows/install.ps1 -OutFile $installer
powershell -ExecutionPolicy Bypass -File $installer
```

> [!IMPORTANT]
> The GUI can control Docker containers and should be treated like host-level access. Use a strong password, never expose port `7780` directly to the internet, and use HTTPS for remote access. The VPS installer configures HTTPS through Caddy.

Linux needs Docker Engine 26 or newer (Windows: Docker Desktop 4.29 or newer); the Linux installers check it and offer to upgrade.

**Another manager on the same machine** — for a second team, with its own login, servers and data: `sudo rsm add-stack team2` on Linux (on a VPS: `sudo rsm add-stack team2 --domain team2.example.com`, served over HTTPS by one shared Caddy), or the Windows installer with `-Stack team2`. See [Several installs on one machine](docs/installation.md#several-installs-on-one-machine). To watch all of them on one page: `sudo rsm supervisor install`, or the Windows installer with `-Supervisor` ([The Server Supervisor](docs/installation.md#the-server-supervisor)). In a terminal, `sudo rsm cli` shows every stack's servers and players and can start, stop and restart them ([`rsm cli`](docs/installation.md#the-servers-in-a-terminal-rsm-cli)).

Players connect through UDP game ports, not the web UI. The default ranges are `2001-2020` and `17777-17796`; forward only the ports assigned to your servers. Never forward the GUI or RCON ports. See [Networking and firewalls](docs/installation.md#networking-and-firewalls).

### First run

After signing in, a brand-new install opens on a setup screen with the three downloads every server needs:

1. The SteamCMD image, which downloads the game's server files.
2. The Arma Reforger server files: Stable, and Experimental if you want it.
3. The server runtime image every server runs in.

**Download everything** fetches all three. You can skip the screen; everything on it is also under **System › Server files**, and it is not shown again. Then create a template under **Library**, and create and start a server from it under **Servers**.

The default server runtime is the [ACE Mod-compatible image](https://github.com/acemod/reforger), configurable with `REFORGER_SERVER_IMAGE`.

## Architecture

[![Architectural overview](docs/architecture/reforger-server-manager-overview.png)](https://tubalainen.github.io/reforger-server-manager/architecture/reforger-server-manager-overview.html)

The browser talks to a FastAPI manager backed by SQLite. The manager reaches Docker only through its Docker gate, a small proxy with no network that passes on just the operations it needs, for its own containers only, while SteamCMD downloads and each Arma server run in separate containers. Persistent data, server files, profiles, and Workshop content live in shared volumes or bind mounts.

Click the image for the interactive, animated overview, or edit the [Archify specification](docs/architecture/reforger-server-manager-overview.architecture.json).

### Several teams on one machine

[![Several teams on one machine](docs/architecture/reforger-server-manager-multi-team.png)](https://tubalainen.github.io/reforger-server-manager/architecture/reforger-server-manager-multi-team.html)

Each team's install (a *stack*) has its own manager and Docker gate. A gate shows its manager only that stack's containers and volumes, so the teams never see each other's servers. On a VPS, one shared Caddy, the edge, serves each team's GUI at its own domain. It reaches each manager over that stack's own network only. The Server Supervisor shows every stack on one read-only page for whoever manages the machine; only its observer, which has no network, reads Docker. See [Several installs on one machine](docs/installation.md#several-installs-on-one-machine) and the [Archify specification](docs/architecture/reforger-server-manager-multi-team.architecture.json).

## Documentation

- [Installation, security, networking, and updates](docs/installation.md)
- [Features and screenshots](docs/features.md)
- [Security review](docs/security-review.md)
- [All documentation](docs/README.md)
- [Interactive architecture overview](https://tubalainen.github.io/reforger-server-manager/architecture/reforger-server-manager-overview.html), and [several teams on one machine](https://tubalainen.github.io/reforger-server-manager/architecture/reforger-server-manager-multi-team.html)
- [Release notes](https://github.com/tubalainen/reforger-server-manager/releases)

## Development

Build and run the complete stack:

```bash
docker compose up --build -d
```

Run backend tests in the image:

```bash
docker build --target test .
```

Run the frontend development server:

```bash
cd frontend
npm install
npm run dev
```

## Credits and disclaimer

Inspired by [Longbow](https://github.com/ArmaTools/longbow). The project uses [steamcmd](https://developer.valvesoftware.com/wiki/SteamCMD), Bohemia Interactive's public Workshop and server APIs, and can run community server images such as [ACE Mod's image](https://github.com/acemod/reforger) and [RouHim's image](https://github.com/RouHim/arma-reforger). See [Bohemia's server hosting documentation](https://community.bistudio.com/wiki/Arma_Reforger:Server_Hosting) for the underlying platform.

This application was fully developed using Claude AI. It is provided without warranty; review the configuration and scripts before using it on a public host. Arma Reforger is a trademark of Bohemia Interactive. This project is not affiliated with or endorsed by Bohemia Interactive.

## License

[MIT](LICENSE)
