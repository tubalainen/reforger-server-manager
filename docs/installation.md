# Installation and operations

This guide covers Linux, public VPS, and Windows installations, plus networking, security, updates, and removal.

[Back to README](../README.md) · [Feature tour](features.md) · [Releases](https://github.com/tubalainen/reforger-server-manager/releases)

## Choose a setup

| Setup | Best for | Manager address |
|---|---|---|
| [Linux at home or on a LAN](#linux-at-home-or-on-a-lan) | A machine on your own network | `http://localhost:7780` |
| [Linux on a public VPS](#linux-on-a-public-vps) | A rented server with a domain | `https://your-domain` |
| [Windows 10 or 11](#windows-10-or-11) | Docker Desktop on a PC | `http://localhost:7780` |
| [A second manager on the same machine](#several-installs-on-one-machine) | Another team, next to an install that already runs | `http://localhost:7781` |
| [Several teams on a VPS](#several-teams-on-a-vps-the-shared-edge) | Another team on a VPS, at a domain of its own | `https://team2.your-domain` |
| [The Server Supervisor](#the-server-supervisor) | Whoever manages a machine with several installs: all of them on one read-only page | `http://localhost:7090` |
| [`rsm cli`](#the-servers-in-a-terminal-rsm-cli) | Whoever manages a Linux machine: every stack's servers in a terminal, with start, stop and restart | `sudo rsm cli` |

## Security

The manager can create and control containers, so its login should be treated like host credentials. Use a strong password, keep the GUI bound to localhost when possible, and put an authenticated HTTPS reverse proxy in front of any remote deployment. Never port-forward the GUI or RCON ports.

The supplied stack does not mount the Docker socket into the manager. Since v0.65.0 a small **Docker gate** holds it instead: its own container, with no network at all, that the manager reaches over a socket in a volume only the two of them share. The gate passes on only what the manager needs, and only for its own install:

- the manager sees and controls only the containers it created — another install's servers do not exist as far as it can tell;
- containers may only be created from the two images named in `.env`, with the install's name and label, never privileged or in the host's process or user namespaces;
- a container may mount only the install's own data and server-file volumes, never a host folder by its path. A server mounts just its own folder of the data volume as a *volume subpath*, which Docker opens with symbolic links refused, so a link planted in a folder cannot lead the mount anywhere else. This needs **Docker Engine 26 or newer** (Docker Desktop 4.29 or newer);
- exec, image builds, volumes, swarm, secrets, plugins and the rest of the Docker API are refused.

Manager-created containers also use `no-new-privileges`. The [security review](security-review.md) records every finding and what was done about it. Docker access is still powerful. Even a manager that has been taken over stays within its own containers, images and volumes, but it can still run code in its own game servers, and on Linux those share the host's network. These controls do not make a public, unencrypted GUI safe. If the GUI shows a yellow *"compose file is older than v0.65.0"* or a red *"game servers can reach the Docker API"* banner, follow [Updating setup files](#updating-setup-files).

The application also enforces safer exposed defaults:

- When bound beyond `127.0.0.1`, it refuses to start with the example password.
- Disabling built-in login requires `AUTH_DELEGATED_ACK=true` on any bind, confirming that an upstream proxy authenticates every request. Programs on the host, and game servers on host networking, still reach the GUI without that proxy. With the login off the GUI answers only to `localhost`, IP addresses, `SITE_ADDRESS` and the names in `ALLOWED_HOSTS` (against DNS rebinding).
- Session cookies are marked `Secure` behind HTTPS.
- Set `TRUSTED_PROXIES` when using a reverse proxy so rate limiting sees the real client address. Name the proxy itself (an address or a container name), not its Docker network: that network's gateway is the host. The VPS compose files do this automatically (`caddy`, or `rsm-edge` behind the edge).
- The GUI password can be changed from the GUI, under **System › Account**. It is stored hashed in that install's database and replaces `ADMIN_PASSWORD` from then on; changing it needs the current password, at least 12 characters, and logs out every other session. **Log out everywhere** on the same page ends every session, yours included.
- Optional **hoster key**: set `HOSTER_KEY` in `.env` and the GUI asks for it before it adds a new server or deletes one. Whoever can sign in still runs, sets up and restarts the existing servers, but only whoever knows the key, normally whoever runs the machine, can add or remove servers. The key is never shown or changeable in the GUI, and five wrong keys within 10 minutes lock that address out of it for 15 minutes. Leave it empty to turn it off.
- The **player history** (who joined, from which IP, with which ids) is kept `PLAYER_HISTORY_DAYS` days, 90 by default; `0` turns it off. Everyone who can sign in can read it; deleting it, or forgetting one player, needs the hoster key when `HOSTER_KEY` is set. IP addresses and Steam ids are personal data, so keep them no longer than you need.
- A forgotten GUI password is reset by whoever manages the machine: `sudo rsm reset-password` (add `--stack NAME` when there are several), or `docker exec -u app reforger-manager python manage.py reset-password`. The `ADMIN_PASSWORD` in that install's `.env` is then the password again, and everyone is logged out.

## Linux at home or on a LAN

```bash
curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/linux/install-local.sh | sudo sh
```

The installer checks for Docker (Engine 26 or newer — it offers to install or upgrade it), generates a strong GUI password, optionally configures the firewall, and starts the stack. Save the password printed at the end, then open `http://localhost:7780`.

Update later with `rsm update`. Check the [release notes](https://github.com/tubalainen/reforger-server-manager/releases) first for breaking changes or manual steps. The game servers keep running while `rsm update` replaces the manager, so players stay connected; `rsm restart`, `rsm stop` and `docker compose down` still stop them.

### Manual Linux setup

Only `docker-compose.yaml` and `.env` are required, plus Docker Engine 26 or newer (`docker version` shows it). Create the `data` and `serverfiles` folders first: the compose file hands them to Docker as volumes and expects them to exist.

```bash
mkdir reforger-server-manager && cd reforger-server-manager
mkdir -p data serverfiles/stable serverfiles/experimental
curl -fsSLO https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/docker-compose.yaml
curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/.env.example -o .env
# Edit .env and set ADMIN_PASSWORD and SESSION_SECRET.
# Double any '$' in values as '$$' because Compose consumes a single '$'.
docker compose pull
docker compose up -d
```

The application fixes the ownership of `data/` on first run before dropping to its unprivileged user. The GUI binds to `127.0.0.1` by default. For remote use, place nginx or Caddy with TLS in front of it. Setting `WEB_BIND=0.0.0.0` exposes it directly and is not recommended.

To update a manual installation, refresh the compose file before pulling the images, then recreate the stack:

```bash
cd /path/to/your/install
curl -fsSLO https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/docker-compose.yaml
mkdir -p data serverfiles/stable serverfiles/experimental
docker compose pull
docker compose down
docker compose up -d --remove-orphans
```

`down` before `up` matters when the compose file changed a network: `up -d` alone keeps the existing network as it is. Your `.env` is not overwritten. After updating from a compose file older than v0.65.0, the old Docker API network is left behind unused; remove it once with `docker network rm reforger-docker-api`. An upgrade restarts active servers; instances with auto-start return automatically.

## Linux on a public VPS

Create a DNS A record such as `reforger.example.com` pointing to the VPS before installation, then run:

```bash
curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/linux/install-vps.sh | sudo sh
```

The installer places Caddy in front of the manager and obtains a Let's Encrypt certificate. The manager publishes no port of its own and is reachable only through Caddy. Save the generated password, then open your HTTPS domain.

This setup is demonstrated in the [video walkthrough](https://youtu.be/s6ml4SacnRo). Update later with `rsm update`, after checking the release notes.

### VPS without a domain

For a short test, set `SITE_ADDRESS=:80` and open `http://<your-vps-ip>`. This has no encryption: credentials and session cookies cross the network in clear text. Do not use it as a permanent setup.

## Windows 10 or 11

Windows uses Docker Desktop with its WSL2 backend. Open a normal PowerShell window and run:

```powershell
$installer = "$env:TEMP\reforger-install.ps1"
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/windows/install.ps1 -OutFile $installer
powershell -ExecutionPolicy Bypass -File $installer
```

Optional arguments include `-InstallDir 'D:\Reforger'` and `-WebPort 8080`. Downloading the script before running it lets you inspect `%TEMP%\reforger-install.ps1`; avoid piping a remote script directly into `iex`.

The installer:

1. Installs WSL2 if required, with confirmation before the necessary restart.
2. Installs Docker Desktop if required and selects its WSL2 backend.
3. Creates `%USERPROFILE%\ReforgerServerManager` with compose, environment, start, stop, firewall, and uninstall files.
4. Generates the session secret and admin password.
5. Opens the Windows firewall for the default game and A2S UDP ranges.
6. Creates a **Reforger Server Manager** desktop shortcut.

Docker Desktop may show a sign-in screen on its first launch. Choose **Skip**; a Docker account is not required. The desktop shortcut subsequently starts Docker Desktop, starts the manager, and opens `http://localhost:7780`.

### Windows commands and updates

```powershell
cd $env:USERPROFILE\ReforgerServerManager
.\start.ps1            # Refresh helpers, pull the manager image, and start
.\start.ps1 -NoUpdate  # Start without refreshing or pulling
.\stop.ps1             # Stop the manager; leave Arma instances running
.\stop.ps1 -All        # Stop the manager and every Arma instance
```

The start script normally refreshes the Windows helper scripts and pulls the configured manager image. To pin a release, set `MANAGER_VERSION` in `.env` to a tag from the [Releases page](https://github.com/tubalainen/reforger-server-manager/releases):

```dotenv
MANAGER_VERSION=v0.31.0
```

Use `MANAGER_VERSION=latest` to follow current releases. Re-run the installer when release notes require updated compose wiring; it keeps your existing `.env`. The server runtime image and Arma server files are separate from manager updates and are managed from the GUI.

### Windows uninstall

```powershell
cd $env:USERPROFILE\ReforgerServerManager
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
```

If the install folder is missing, download the uninstaller first:

```powershell
$u = "$env:TEMP\reforger-uninstall.ps1"
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/windows/uninstall.ps1 -OutFile $u
powershell -ExecutionPolicy Bypass -File $u
```

The uninstaller lists what it found and requires typing `REMOVE`. By default it removes containers, installed helpers, credentials, shortcut, and firewall rule but keeps Docker volumes containing templates, instances, saves, and server files. `-RemoveData` deletes those volumes irreversibly; `-RemoveImages` also removes images. Docker Desktop and WSL2 are never removed.

### Windows storage and startup

Persistent data uses Docker named volumes: `reforger-data`, `reforger-serverfiles-stable`, and `reforger-serverfiles-experimental` (with `RSM_STACK` set in `.env`, they start with that name instead of `reforger`). View or back them up from **Docker Desktop → Volumes**.

Server containers have restart policies. Enable **Start Docker Desktop when you sign in** to recover them after a reboot. Docker Desktop runs in the user session, so an unattended machine must sign in before the engine can start.

Do not install Docker Engine inside a WSL distribution for this project. WSL NAT does not publish the required UDP game and A2S ports to the Windows host. Use Docker Desktop.

## Several installs on one machine

**To add another Reforger Server Manager next to one that already runs on the machine** — for a second team, say — set up a second *stack*. Each stack is a complete, independent install: its own manager, Docker gate, game servers, data, server files and GUI login. Every container, network and volume a stack creates starts with its name, `RSM_STACK` in `.env`. The first install keeps the default name, `reforger`.

Each manager sees and controls only its own stack. The other team's servers, networks and folders do not exist as far as it can tell, and it cannot start, stop or remove them. A team needs nothing but its own GUI login: it changes its password under **System › Account**.

[![Several teams on one machine](architecture/reforger-server-manager-multi-team.png)](https://tubalainen.github.io/reforger-server-manager/architecture/reforger-server-manager-multi-team.html)

*The stacks with their gates, the Server Supervisor and the shared VPS edge. Click the image for the interactive diagram.*

### Before you start

- **Every install already on the machine must run v0.65.0 or newer, with the v0.65.0 compose file.** An older manager does not know about stacks, so it would treat the new stack's servers as its own. `rsm add-stack` checks this and says which install to update first. By hand: `docker ps` lists a `reforger-docker-gate` container, and the first GUI shows no yellow *"compose file is older than v0.65.0"* banner.
- Docker Engine 26 or newer (Docker Desktop 4.29 or newer on Windows).
- About 10 GB of disk per server branch: each stack downloads its own server files.

### Linux: `rsm add-stack`

```bash
sudo rsm add-stack team2
```

The name is lower-case letters, digits and underscores, no dashes (`team2`, `milsim_eu`). `rsm` sets the stack up in `/opt/rsm-team2`, gives it the next free GUI port and UDP ranges, a generated password, and the first install's `PUBLIC_ADDRESS`, time zone and GUI binding. It offers to open the new ranges in `ufw`, starts it, and prints its address and password. Give that login to the team. Options: `--dir DIR`, `--web-port N`, `--bind local|lan`.

With more than one stack, every `rsm` command says which one it is for; `rsm` never guesses whose servers to stop:

```bash
sudo rsm stacks                      # every stack: GUI port, state, folder
sudo rsm ports                       # every stack's ports, and any overlap
sudo rsm status --stack team2
sudo rsm update --all                # start, stop, restart, status, update and check take --all
sudo rsm reset-password --stack team2
sudo rsm remove-stack team2          # asks before deleting its data
```

On a VPS, give the new stack a domain of its own: `sudo rsm add-stack team2 --domain team2.example.com`. It is then served over HTTPS by the shared edge, see [Several teams on a VPS](#several-teams-on-a-vps-the-shared-edge). Without `--domain` its GUI stays reachable only from the machine itself (an SSH tunnel); `rsm add-stack` says so and asks first.

### Several teams on a VPS: the shared edge

Only one program can hold ports 80 and 443. With one stack on a VPS that is the stack's own Caddy. With several, it is the **edge**: one shared Caddy, an install of its own in `/opt/rsm-edge`, that serves each stack's GUI at a domain of its own and gets and renews every certificate. The stacks still share nothing else. The edge reaches each manager over that stack's own proxy network, so one team's containers cannot reach another's. Each manager believes the client address the edge passes on (`TRUSTED_PROXIES=rsm-edge`) from the edge's own address only.

Point a DNS A record per team at the VPS first, then:

```bash
sudo rsm add-stack team2 --domain team2.example.com
```

The first time, this sets up the edge and moves every stack still on its own Caddy behind it, at the domain it already has (its `SITE_ADDRESS`). That stack's own Caddy is switched off; its data, servers and login stay as they are. Each team's GUI is then at its own `https://` domain. To add or change a domain later, or to serve a stack that was added without one:

```bash
sudo rsm edge                                  # what it serves, and whether each is up
sudo rsm edge add team3 team3.example.com      # serve an existing stack (or give it a new domain)
sudo rsm edge add --supervisor ops.example.com # the Server Supervisor's page too (optional)
sudo rsm edge remove team3                     # stop serving it (its GUI is then out of reach)
sudo rsm edge logs                             # e.g. to watch a certificate being issued
sudo rsm edge update                           # also done by: sudo rsm update --all
sudo rsm edge uninstall                        # only with one stack left: it gets its own Caddy back
```

`rsm edge add` takes `--email ADDRESS` for Let's Encrypt's notices. A stack set up with the plain `docker-compose.yaml` (no domain) is moved to the VPS compose file when it is first served. It keeps its containers and data; its GUI port closes, since the edge is then the only way in. Its manager restarts once, which stops its game servers; auto-start ones come back.

On disk, a stack behind the edge has `docker-compose.vps.behind-edge.yaml` next to its `docker-compose.vps.yaml`, and `rsm` uses both. By hand: `docker compose -f docker-compose.vps.yaml -f docker-compose.vps.behind-edge.yaml up -d`. The edge's sites are listed in `/opt/rsm-edge/sites`; `rsm` writes its `caddy/Caddyfile` and `docker-compose.edge.sites.yaml` from that file, so change sites with `rsm edge`, not by editing those two.

Each stack's proxy network needs a subnet no other network has. `rsm` picks a free `172.31.x.0/24` and writes it to the stack's `.env` as `PROXY_SUBNET`. The first stack keeps the default, `172.31.242.0/24`.

### Windows: `install.ps1 -Stack`

Run the installer again with a stack name:

```powershell
$installer = "$env:TEMP\reforger-install.ps1"
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/windows/install.ps1 -OutFile $installer
powershell -ExecutionPolicy Bypass -File $installer -Stack team2
```

It installs into `%USERPROFILE%\ReforgerServerManager-team2`, with the next free GUI port and UDP ranges, its own firewall rule and its own Desktop shortcut, **Reforger Server Manager (team2)**. Start, stop and uninstall it with the scripts in its own folder.

### By hand

Every step `rsm add-stack` takes can be done without it. Create the folder and files:

```bash
sudo mkdir -p /opt/rsm-team2 && cd /opt/rsm-team2
sudo mkdir -p data serverfiles/stable serverfiles/experimental
sudo curl -fsSLO https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/docker-compose.yaml
sudo curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/.env.example -o .env
```

Edit `.env` (`sudo nano .env`) and **change** these lines, which are already in the file:

```dotenv
RSM_STACK=team2
WEB_PORT=7781
GAME_PORT_RANGE=2021-2040
A2S_PORT_RANGE=17797-17816
RCON_PORT_RANGE=20019-20038
ADMIN_PASSWORD=<a long, unique password>
SESSION_SECRET=<output of: openssl rand -hex 32>
```

Then add `COMPOSE_PROJECT_NAME=team2`, so Docker Compose never mixes the two installs up. No two stacks may share a `WEB_PORT` or overlap in any port range; the first install uses the defaults `7780`, `2001-2020`, `17777-17796` and `19999-20018`. Copy any other setting you changed for the first install, such as `PUBLIC_ADDRESS` or `WEB_BIND`. As everywhere in `.env`, write a literal `$` in a password as `$$`.

Start it with `sudo docker compose pull && sudo docker compose up -d`, open its game and A2S ranges in the firewall (`sudo ufw allow 2021:2040/udp` and `sudo ufw allow 17797:17816/udp`), and forward them on your router. Run its `docker compose` commands from its own folder. To let `rsm` drive it too, register it:

```bash
echo 'RSM_DIR=/opt/rsm-team2
RSM_COMPOSE=docker-compose.yaml' | sudo tee /etc/reforger-server-manager/stacks/team2.conf
```

### Good to know

- The stacks share the machine's network. On Linux the game servers use host networking, so port ranges must not overlap, and a game server can reach whatever listens on the host, including the other stacks' GUI login pages on `localhost`. Keep every GUI password strong.
- Whoever administers the machine (shell or `sudo` access) still controls every stack; the separation is between the teams' GUIs.
- To decide yourself how many servers each team runs, set a `HOSTER_KEY` in each stack's `.env` and keep it to yourself: the team admins can then use their servers but not add or delete any.
- A browser keeps one set of cookies per host name, whatever the port. Since v0.67.0 each stack's login uses a cookie of its own, so signing in to one team's GUI no longer signs you out of another's on the same machine.

## The Server Supervisor

**One read-only page for whoever manages the machine**, showing every stack on it (v0.67.0). It is for the host administrator, not for the teams: each team keeps its own manager and never needs this page.

For each stack it shows:

- whether its manager and Docker gate are running, the manager's version and uptime;
- the ports it takes: GUI, game, A2S and RCON ranges;
- each game server with the server template it was started with, its status, players and player limit, FPS, CPU, memory, uptime and game and A2S ports.

Across the machine it shows the totals (servers running, players, CPU and memory, each with the last hour as a small graph) and a **Needs attention** list: a manager or gate that is down, a stack without a Docker gate, two stacks whose ports overlap, a port two servers share, a server outside its stack's range, a server that keeps restarting or ran out of memory, a Docker Engine too old for game servers, a machine whose CPU or memory is nearly full, and managers older than the Supervisor.

It changes nothing. There is no start, stop or edit button on the page. Each team's servers are run from its own manager. To start, stop or restart a team's server from the machine itself, use [`sudo rsm cli`](#the-servers-in-a-terminal-rsm-cli).

### How it is kept read-only

The Supervisor is its own install, with its own compose file (`docker-compose.supervisor.yaml`), `.env` and login. It is two containers, built like a stack's manager and gate:

- **`rsm-supervisor`** serves the page on port 7090. It has no access to Docker at all.
- **`rsm-supervisor-observer`** holds the Docker socket. It has no network, and the Supervisor reaches it over a socket in a volume only the two of them share. It is not a Docker proxy: it answers a few questions of its own, all read-only, and builds each answer itself. It passes on only the stacks' containers, and of each only its name, image, state, ports and the manager's own labels. It never passes on a container's environment (a manager's holds its team's password), its command line or its mounts. Of a game server's log it passes on only the figures (players, FPS, whether it is online), never the text, which names the players.

The page is bound to `127.0.0.1` by default. From another computer, use an SSH tunnel: `ssh -L 7090:localhost:7090 you@the-machine`, then open `http://localhost:7090`. `WEB_BIND=0.0.0.0` in its `.env` puts it on your network; it then refuses to start with the example password. Its password is `ADMIN_PASSWORD` in its own `.env`: change it there and restart it.

### Linux: `rsm supervisor`

```bash
sudo rsm supervisor install          # into /opt/rsm-supervisor; prints the page's address and password
sudo rsm supervisor status
sudo rsm supervisor logs             # logs observer: the observer's
sudo rsm supervisor update           # also done by: sudo rsm update --all
sudo rsm supervisor stop | start | restart
sudo rsm supervisor remove           # the stacks are not touched
```

`install` takes `--bind lan` (put the page on your network, and offer a `ufw` rule for it), `--web-port N`, `--dir DIR` and `--version vX.Y.Z` (pin the image; the default follows `latest`). `rsm ports` lists the Supervisor's port with the stacks', and `rsm add-stack` never hands it to a stack.

### Windows: `install.ps1 -Supervisor`

```powershell
$installer = "$env:TEMP\reforger-install.ps1"
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/scripts/windows/install.ps1 -OutFile $installer
powershell -ExecutionPolicy Bypass -File $installer -Supervisor
```

It installs into `%USERPROFILE%\ReforgerSupervisor` and puts a **Reforger Server Supervisor** shortcut on the Desktop, which starts it and opens the page. In that folder, `supervisor.ps1 -Action stop` stops it and `supervisor.ps1 -Action uninstall` removes it.

### By hand

```bash
sudo mkdir -p /opt/rsm-supervisor && cd /opt/rsm-supervisor
sudo curl -fsSLO https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/docker-compose.supervisor.yaml
sudo curl -fsSL https://raw.githubusercontent.com/tubalainen/reforger-server-manager/main/.env.supervisor.example -o .env
sudo nano .env        # set ADMIN_PASSWORD and SESSION_SECRET (openssl rand -hex 32)
sudo docker compose -f docker-compose.supervisor.yaml up -d
```

To let `rsm` drive it too: `echo 'RSM_DIR=/opt/rsm-supervisor' | sudo tee /etc/reforger-server-manager/supervisor.conf`.

### Good to know

- A stack is found from the labels its compose file gives its manager. Stacks older than v0.65.0 have none and do not show up. Update every stack to v0.67.0 for the full picture: an older manager shows no version, and its gate is found by its name only.
- A game server shows its name and player limit once it has been started by a v0.67.0 manager. Until then it is listed as *Server 3* and so on.
- A server that has no container, because it was never started or its manager removed it on the way down, is not listed.
- On a VPS, the shared edge can serve the Supervisor's page over HTTPS: `sudo rsm edge add --supervisor ops.example.com` (see [the shared edge](#several-teams-on-a-vps-the-shared-edge)). It then refuses to start on a weak password, like any install on the internet, and its page also stays on `127.0.0.1:7090` as before. Elsewhere, a reverse proxy in front of it is up to you.

## The servers in a terminal: `rsm cli`

`sudo rsm cli` shows every stack's game servers on one screen in the terminal, refreshed every 5 seconds (v0.80.0). Unlike the Supervisor's page it can also start, stop and restart them, and it needs no install of its own: only `rsm` and the stacks' managers.

```text
 Reforger Server Manager - rsm cli                                     21:04:12
 grayzoneserver   load 1.20 0.98 0.80   memory 12.1G of 31.3G
 ==============================================================================
   STACK      SERVER               STATE      PLAYERS  FPS    CPU    MEM     UP
 ------------------------------------------------------------------------------
 > kompaniet  Conflict Everon      online       12/64   59  12.3%   6.1G  3h12m
   kompaniet  Training             stopped          -    -      -      -      -
   team2      ! the manager is not running: sudo rsm start --stack team2
 ------------------------------------------------------------------------------
   2 stacks   2 servers   1 running   1 online   12 players online

   [Up/Down] select   [s] start   [x] stop   [r] restart   [u] refresh   [q] quit
```

- **Up/Down** (or `j`/`k`) selects a server. **s** starts it; **x** stops it and **r** restarts it, each after a `y` to confirm, which names the players still on it.
- `--stack NAME` shows one stack only. `--once` prints the table once and exits, as it also does when the output is not a terminal (`rsm cli --once | mail ...`).
- Each start, stop and restart is done by that stack's own manager (`docker exec -u app NAME-manager python manage.py stop ID`), exactly as a click in its GUI: the team sees it, and a stopped server is not taken for a crash and started again.
- A stack whose manager predates v0.80.0 is listed with *its manager predates rsm cli*: update it with `sudo rsm update --stack NAME`. `sudo rsm update --all` updates every manager and `rsm` itself in one go.
- It runs as root, or as a user in the `docker` group: the access that already reaches every stack's containers. It needs no password, because each manager signs its own session for the command, and nothing listens on a port for it.
- It differs from the Supervisor's page in two ways. It cannot be opened from another computer, except over SSH. And it shows no *Needs attention* list, no ports and no graphs.

## Networking and firewalls

| Purpose | Ports |
|---|---|
| Game | UDP `2001-2020` |
| A2S query | UDP `17777-17796` |
| RCON | `19999-20018` — do not expose publicly |
| Web GUI | TCP `7780` — do not expose publicly |

At home, allow the game and A2S ranges in the host firewall and forward them from the router to a fixed LAN address. Set `PUBLIC_ADDRESS` in `.env` to the public IP.

On a VPS, allow TCP `80` and `443` plus the game and A2S UDP ranges in both the host firewall and the provider firewall. Many providers filter traffic before it reaches the server.

On Windows, the installer creates the host firewall rule. To recreate it after changing ranges, run an elevated PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\ReforgerServerManager\firewall.ps1" -GamePorts 2001-2020 -A2sPorts 17777-17796
```

The GUI shows the exact ports assigned to each instance under **Instances → Ports & firewall**.

## First run

After signing in:

1. Open **Downloads** and pull the server runtime image.
2. Download the stable or experimental Arma Reforger server files.
3. Create a server template.
4. Create and start an instance from that template.

Multiple users can use the GUI simultaneously. Lists refresh automatically, and template editing uses temporary locks to prevent conflicting changes. Live logs and download progress use WebSockets, which standard nginx and Caddy configurations pass through.

## AI error explanations with Ollama (optional)

With an AI service set up, the red error lines in a server's **Console**, and its **Log & crash files**, get an **✨ Ask AI** button that explains what went wrong. The button shows only while the service answers. The question holds the lines around the error and the template's mod names, with IP addresses, Steam ids, BattlEye GUIDs and identity ids removed.

To keep it all on your own machine, run [Ollama](https://ollama.com). The compose files carry it as an optional service with NVIDIA GPU access (on Linux this needs the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/); Docker Desktop on Windows needs nothing extra). Add to `.env`:

```bash
COMPOSE_PROFILES=ollama
AI_ORDER_URL=http://ollama:11434
AI_ORDER_MODEL=qwen2.5:3b
```

Then start the stack again and download the model once:

```bash
docker compose up -d
docker exec reforger-ollama ollama pull qwen2.5:3b
```

**Which model:** `qwen2.5:3b` (~1.9 GB) fits a GPU with **4 GB** of memory and is the default when `AI_ORDER_MODEL` is empty. `llama3.2:3b` also fits. With 8 GB or more, a bigger model explains better. A "thinking" model works too: the manager asks Ollama 0.9 or later to switch its thinking off.

**Ollama elsewhere:** on the host, or another machine on your network, start it with `OLLAMA_HOST=0.0.0.0`, firewall port 11434 so only the manager's host can reach it (Ollama has no password), skip the profile, and set `AI_ORDER_URL` to its address: `http://host.docker.internal:11434` for the same host, or `http://<its address>:11434`. No NVIDIA GPU? Delete the `deploy:` block of the `ollama` service and it runs on the CPU, slowly. A reverse proxy in front of the manager must allow a request to take a few minutes (nginx's default `proxy_read_timeout` is 60s).

## Updating setup files

Pulling a new container image does not update `docker-compose.yaml`, `.env.example`, or local helper scripts. Check each release's **Breaking changes** section:

- Managed Linux installations: run `rsm update`. When it offers a new compose file, accept it and let it recreate the stack (or run `rsm restart` later) — a new compose file takes effect only then.
- Manual Linux installations: download the current compose file before `docker compose pull`, then `docker compose down` and `docker compose up -d`.
- Windows installations: the start script refreshes helpers; re-run the installer when the compose setup changes.

Installers and update helpers preserve `.env` unless their output explicitly says otherwise.
