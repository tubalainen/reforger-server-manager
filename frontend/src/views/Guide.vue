<script setup>
// User guide + FAQ (issue #63). Pure static content — everything here should
// describe what the app actually does; update it when behaviour changes.
const links = [
  {
    href: 'https://community.bistudio.com/wiki/Arma_Reforger:Server_Config',
    title: 'Bohemia Interactive — Server Config reference',
    desc: 'The official config.json schema that templates render to.',
  },
  {
    href: 'https://community.bistudio.com/wiki/Arma_Reforger:Server_Hosting',
    title: 'Bohemia Interactive — Server Hosting guide',
    desc: 'Official hosting guidance, hardware requirements and Steam app ids.',
  },
  {
    href: 'https://reforger.armaplatform.com/workshop',
    title: 'Arma Reforger Workshop',
    desc: 'Browse scenarios and mods — the same catalogue the wizard searches.',
  },
  {
    href: 'https://github.com/tubalainen/reforger-server-manager',
    title: 'Reforger Server Manager on GitHub',
    desc: 'Source code, README, changelog and issue tracker for this app.',
  },
  {
    href: 'https://github.com/acemod/docker-reforger',
    title: 'ACE Mod docker-reforger',
    desc: 'The default Docker image every server runs from.',
  },
]

const faq = [
  {
    q: 'Can a server (or template) run more than one scenario?',
    a: `No — this is a game limit, not an app limit. A Reforger server config holds exactly
       one scenarioId and the game has no built-in scenario rotation. To offer several
       scenarios, save one template per scenario and either run multiple servers or
       switch a single server between templates (restart required).`,
  },
  {
    q: 'Can I start from a terrain (map) instead of a scenario?',
    a: `Yes — search terrains as well as scenarios on the wizard's first step; each search
       result is tagged so you can tell them apart. A terrain usually publishes playable
       scenarios of its own, and often several: the Visingsö map ships both a Conflict and a
       Game Master scenario. Pick the terrain and the wizard lists what it provides, so you
       choose which one this server runs (its mod and dependencies come along automatically).
       To run another of that terrain's scenarios, save a second template.`,
  },
  {
    q: 'Why does my server say "starting…" for several minutes?',
    a: `Because it is. Starting the container is instant, but the Arma server then downloads
       its mods and loads the world before anyone can join — on a heavy modset that is
       minutes, not seconds. The status stays amber ("Starting server…") until the server's
       own log says it is up (it registers with the Reforger backend and enters the online
       game state), and only then turns green ("Started and online"). The server logs
       nothing while it downloads, so the Overview and Console tabs show a progress bar
       instead: how much is on disk out of what the Workshop says the mods and their
       dependencies weigh. A first start downloads everything; later starts reuse it.
       When the download stops growing, the bar turns green and says the server is
       loading the world. If it never goes
       green, read the server's Console tab — a missing mod or a bad config
       shows up there, and error lines are highlighted in red.`,
  },
  {
    q: "Players can't find or join my server. What should I check?",
    a: `Three usual suspects: (1) UDP ports — the game port and A2S port of each running
       server must be forwarded through your router/firewall to the Docker host
       (defaults: game 2001–2020, A2S 17777–17796); (2) PUBLIC_ADDRESS in .env should be
       your public IP so the server advertises correctly; (3) the template's "Public
       (server browser)" switch must be on for the server to be listed.`,
  },
  {
    q: 'Why did Max players change when I picked a scenario?',
    a: `Because the scenario says how many players it is built for, and the wizard now
       matches it — a 12-player co-op scenario would otherwise be hosted with 64 slots.
       You are told when it happens, and Max players stays fully editable on the Settings
       step: type whatever you want and it is kept. The scenario's own number is shown
       underneath, one click away if you want it back.`,
  },
  {
    q: 'Can I run this on Windows?',
    a: `Yes — on Windows 10/11 with Docker Desktop (WSL2 backend). The README's "Running on
       Windows" section has a short PowerShell block that downloads an installer script and
       runs it. It installs WSL2 (rebooting and resuming by itself if it has to) and Docker
       Desktop, writes the config, opens the firewall for the game and A2S ports, and puts a
       shortcut on your Desktop. The one manual step: the first time Docker Desktop opens it
       shows a Sign in screen — click Skip, you do not need a Docker account, and its engine
       will not start until that screen is dismissed. Read the downloaded script before
       running it — it is downloaded to a file on purpose rather than piped into the shell,
       because that pipe-into-shell pattern is what malware uses and Defender blocks it. Do
       not install Docker Engine inside a WSL distro instead: its NAT only forwards TCP, so
       the UDP game ports never reach the Windows host and players cannot join.`,
  },
  {
    q: 'How do I uninstall it on Windows (or start over after a failed install)?',
    a: `Run uninstall.ps1 from the install folder (%USERPROFILE%\\ReforgerServerManager) — or
       download it from the repo and run it from anywhere if that folder is gone. It shows
       exactly what it found and only proceeds when you type REMOVE. It takes away the
       containers, the install folder, the Desktop shortcut, the firewall rule and the
       installer's leftovers. Your data — templates, servers, saved games and the ~10 GB of
       server files — is KEPT by default, in Docker volumes, so a reinstall picks it up again;
       pass -RemoveData to wipe it for good. Docker Desktop and WSL2 are never touched, since
       other things on your machine may use them.`,
  },
  {
    q: 'Which exact firewall command do I need?',
    a: `Open System › Ports & firewall — it prints the ready-to-run
       PowerShell (Windows) or ufw (Linux) command for the port ranges this install
       actually uses, so you can copy it straight into a terminal. Your router needs the
       same UDP ranges forwarded to this machine's LAN IP.`,
  },
  {
    q: 'Where is the "Ask AI" button on Console errors?',
    a: `It shows on the red error lines of a server's Console, and on its log files, once an
       AI service is set up in .env (AI_ORDER_URL) and answering — for a local Ollama, also
       with its model downloaded. The manager checks
       that every few minutes. It sends the lines before the error and the template's mod
       names, with IP addresses, Steam ids, BattlEye GUIDs and identity ids removed; the
       answer dialog shows exactly what was sent. An AI can be wrong: take its answer as a
       lead.`,
  },
  {
    q: 'How do my server’s mods get updated?',
    a: `Every start keeps the mod versions the server already downloaded, so a crash restart
       never changes mods under your players. They move to the newest Workshop release only
       when you say so: tick Update mods on the daily restart on the server's Settings tab (it
       needs a daily restart time), or press Force update under Settings › Mods, which restarts
       the server now. The Mods card lists each of the template's mods with the version on the
       server and the Workshop's newest, and says when updates are available. A version locked
       in the template never changes.`,
  },
  {
    q: 'I changed the template’s mods, restarted — and the server still runs the old ones.',
    a: `The server downloads and "bakes" its addons once and then reuses that copy. On the
       server's Settings tab, under Mods, use Redownload and bake: it stops the server, deletes
       the template's mods and starts it so they download and bake from scratch (give it a few
       minutes). Choose Delete all mods in its dialog to also remove the mods of templates the
       server used before, which frees their disk space. Maintenance, below it, clears old logs
       too. Clearing the saved game — which resets
       the world, so take a backup first and only do that when you want a clean slate — is on
       the Saves tab. Changing a
       template's launch parameters no longer needs any of this: the server rebuilds its
       container by itself on the next start.`,
  },
  {
    q: 'Why is my new template called "Arma Reforger Server Hidden Ridge"?',
    a: `Because every server used to be called "Arma Reforger Server", and the in-game
       browser filled up with identical entries — one prefilled field nobody edited,
       multiplied by everyone. A new template's in-game server name now starts with the
       same searchable prefix plus two words of its own, and the template is named after
       it. Type over the server name on the Settings step, or press 🎲 for another
       suggestion, and the template name follows; type a template name of your own on the
       Save step and it stops following ("Use in-game name" puts it back). Editing an
       existing template never changes either name.`,
  },
  {
    q: 'Do mods update automatically?',
    a: `Yes, by default. Mods follow the latest Workshop release: the server checks and
       downloads mod updates when it starts. If an update breaks things, edit the
       template and lock the mod to a known-good version on the Mods step — only locked
       versions are written into config.json.`,
  },
  {
    q: 'Does the order of the mods matter?',
    a: `The list on the Mods step is written to config.json in exactly the order you see:
       drag a row, use its ↑ ↓, or pick Sort › Dependencies first (or the yellow Fix order
       button). That sort rebuilds the whole list from the dependencies alone, never from
       the order a scenario's author listed the mods in: every mod after the mods it
       requires, the frameworks other mods build on first, the rest by name, and the
       scenario last. Undo, in the note it leaves, puts the previous order back. What the engine then does with
       that order is shown on each server's Settings tab, under Mods › Load order the engine
       used: read from the server's own log at its last start. In the logs checked so far
       the engine mounted the list in reverse and moved each mod ahead of the mods it
       depends on by itself — so it appears to settle dependency order on its own, and the
       order you choose decides only between mods that do not depend on each other.`,
  },
  {
    q: 'A server will not start after a Reforger update. Which mod is it?',
    a: `When a server's last start failed because of a mod, a red box on top of the server's
       page names it and says why, read from the server's own console.log. For example: "WCS_Scopes
       needs WCS_NATO and WCS_RU, which aren't installed". Mods that fail only because
       another one did are marked knock-on: fix that one first. A failing mod your template
       does not list (the server fetched it as a dependency) names the template mods that
       bring it in. Remove in template opens the
       template on the Mods step with the failing mods marked; a Prod template has to be
       copied to Test first, as usual. The same mods carry a red badge under Settings › Mods.
       Only a start that failed counts: a mod that logs errors on a server that still comes
       online is not flagged, since that server is playable.`,
  },
  {
    q: 'Can I check that my mods still start, without restarting the server?',
    a: `Yes: Settings › Mod check › Test mods. It starts the server's mods on a hidden
       throwaway server beside it, with a random password, the server files and mods
       read-only and a low CPU priority, so the real server and its players are not
       affected. It takes a minute or two and says whether the server would come online
       with the mods as they are on disk; if not, it names the mods that stop it. One test
       runs at a time. The manager also checks by itself: after the daily restart with mod
       updates, a mod update that stops the server is rolled back (the mod is held back at
       the version that worked, until the Workshop has a newer release; Release lets it
       follow the Workshop again). After an automatic game update, a server that no
       longer starts is tried once more with every mod at its newest release.`,
  },
  {
    q: 'What is the difference between Stable and Experimental?',
    a: `They are two separate builds of the dedicated server with separate ~10 GB
       downloads (Steam app 1874900 vs 1890870). Experimental servers only accept
       Experimental game clients. You can run both side by side; each server is bound
       to one branch when you create it.`,
  },
  {
    q: 'How many servers can I run?',
    a: `Each running server leases one game port and one A2S port from the ranges in
       .env — 20 each by default. In practice CPU and RAM run out first: plan roughly two
       to four cores and 6–12 GB of RAM per populated server depending on scenario, mods
       and player count.`,
  },
  {
    q: 'Will I lose my save game if I switch a server to another template?',
    a: `Persistent saves are tied to the template's persistence settings (the hive id).
       When you swap a server to a template that writes to a different save — or has
       persistence off — the app warns you before applying. Keeping the same hive id
       keeps the same save. Since 0.54.0 the swap form also offers to back the current
       world up first, ticked by default whenever there is one, so the old scenario's data
       is on the shelf before the new template starts writing its own.`,
  },
  {
    q: 'Can a server stay on an older version of a Prod template?',
    a: `Yes. When a server uses a Prod template, its Settings tab shows a version
       picker under the template: "Latest" (the default) follows every new release on
       the server's next restart, and v1, v2, … keep the server on exactly that release
       until you change it. The same picker is in the New server dialog. A pinned server
       never shows "template changed", because what it runs never changes. Stop the
       server to change the version, like any template change.`,
  },
  {
    q: 'How do I back up my save game, and put it back?',
    a: `A server's Saves tab has its saved game backups. "Back up now" writes one .tar.gz
       of this server's world on the host — the save points and everything the scenario and
       its mods keep beside them (a Freedom Fighters server's shop prices, loot and mod
       databases are all in there, not just .save). Each backup lists what it holds, which
       template and scenario wrote it, and offers Restore, Download and Delete. Restore
       needs the server stopped: it deletes the current world and unpacks the backup in its
       place, and offers to back up the world it is about to replace first. Download gives
       you a file to keep off the box, and "Upload a backup file" puts one back on the
       shelf — on a rebuilt host, or on another server. The newest ten are kept per
       server; older ones are removed as new ones are made.`,
  },
  {
    q: 'One server, several templates over time — which backups can I actually restore?',
    a: `Every row says so. A world is read by the scenario that wrote it, out of the hive id
       its template names, so each backup is badged against what the server is set to right
       now: "matches this server", "different scenario", or "different save (hive id)" —
       the last one catches two templates running the same scenario on different hive ids,
       where the files look right and the server still starts an empty world. When a backup
       does not match, the row names the template that does ("loads under template X") and
       the restore dialog offers "Switch template & restore", which repoints the server
       and puts the world back in one action. If no template on this manager targets that
       save, it says that instead of pretending — restore the files anyway if you like,
       then build a template with that scenario. Backups belong to the server, not to a
       template: swapping a template never moves, copies or deletes one.`,
  },
  {
    q: 'The manager says a backup will not load, but I know better. Can I restore it anyway?',
    a: `Yes. The restore dialog lets you pick the template the world is restored under —
       every template is offered, each labelled with how it fits that backup — and picking
       one that does not fit turns the button into "Force restore": you get the reason in
       red, tick "I know why this combination is right", and it goes ahead. Use it when the
       rule is wrong rather than you: a scenario id that changed upstream, a mod that moved
       its data, or a world you are deliberately transplanting onto a new template. Two
       things are not negotiable on that path — the world being replaced is always backed
       up first, and the forced restore is written to the manager log with the reason it
       did not fit. Afterwards, start the server and check the world actually loaded: the
       manager can put the files in place, but only the game can tell you it read them.`,
  },
  {
    q: 'What is NOT in a backup?',
    a: `Logs and crash reports, the downloaded and baked mods (they are re-fetched from the
       template on the next start), and the server's own ownerToken.bin — that is the
       server's identity with the Reforger backend rather than world state, it is reissued
       by itself if lost, and copying it onto a second server would give two servers one
       identity. A restore leaves all three alone. Backups live with the server on the
       host, so deleting the server and its data deletes them too: download the ones you
       care about.`,
  },
  {
    q: 'Where does the save game actually live?',
    a: `On the host, not in the container: "Saved game on disk", on the server's Saves tab,
       prints the exact directory and lists what it found. If it says empty, nothing has
       been saved yet: a save point appears only once the scenario writes one, and not every
       scenario does (Game Master, for one, keeps no persistent world). It names the
       template whose persistence settings produced it, and its hive id when one is
       configured.`,
  },
  {
    q: 'What do the persistence settings do?',
    a: `The Settings step writes the server's full persistence block: auto-save interval
       (0 turns automatic saves off), how many save points to keep per mission (1–128),
       whether the latest save is loaded on startup, whether save points survive the end
       of the mission, and the hive id that separates saves when several servers share a
       database. Leaving "Configure persistence" unticked does not switch saving off — the
       server saves on its own by default, and only a scenario's
       missionHeader.m_eSaveTypes set to 0 stops it entirely — add that under
       Mission header on the same step.`,
  },
  {
    q: 'What is the mission header, and how do I change it?',
    a: `It overrides the scenario's own settings — player count, XP multiplier, time of
       day, campaign supplies — without you having to build a custom scenario. Open
       Mission header at the bottom of the Settings step. Search for a setting by name
       and it arrives with the engine's own default filled in, or type any name at all:
       which settings a scenario accepts is up to the scenario, and mods add their own.`,
  },
  {
    q: 'I was given a mission header from a forum or another control panel. Now what?',
    a: `Use "Paste from AMP or a config…" and paste it exactly as you got it. It takes
       AMP's brace-less "m_iPlayerCount":"64" format, a whole config.json, or a snippet
       with ragged indentation, comments, trailing commas, curly quotes or a tail that
       got cut off mid-copy. It repairs those, lists what it changed, shows how many
       settings would be added or changed, and inserts nothing until you confirm. Values
       are never reinterpreted — a quoted "64" stays quoted unless you ask for it to be
       converted.`,
  },
  {
    q: 'How do I become admin in-game?',
    a: `Set an Admin password on the template's Settings step, then in the in-game chat
       type #login followed by that password. To skip the password entirely, add your
       Steam64 or Bohemia identity id to the Server admins list in the same step —
       listed admins are recognised the moment they join.`,
  },
  {
    q: 'Where do I find a player’s Bohemia identity id?',
    a: `In the Arma Reforger launcher, in the player's Bohemia account profile, or in the
       server log when they connect. It is not the same as a Steam id: the whitelist and
       ban list match on the identity id only, while the admins list takes either.`,
  },
  {
    q: 'How do I update the server files when the game updates?',
    a: `The manager checks Steam every hour by itself and, when a new release is out, puts a
       prompt at the top of the Servers page and a count on System in the menu; one click
       on the prompt downloads it. You can still do it by hand under System › Server files,
       and under Automatic updates there you can let the manager download new server files on its own
       — and, if you want, restart that branch's servers onto the new build once the
       download finishes. Until a server restarts it keeps running the build it started
       with.`,
  },
  {
    q: 'How do I update this manager itself?',
    a: `If you used a Linux installer, run: rsm update. Installed by hand, from the folder
       with your docker-compose.yaml: docker compose pull, then docker compose up -d. On
       Windows just launch it from the Desktop shortcut — start.ps1 pulls the newest image
       on every start unless you pinned MANAGER_VERSION in .env. Templates, servers and
       downloaded server files survive updates — they live in ./data and ./serverfiles next
       to the compose file (Docker named volumes on Windows).`,
  },
  {
    q: 'Do I ever have to update my .env or docker-compose.yaml by hand?',
    a: `Sometimes, and the release notes will say so under a heading called "Updating your
       setup files". An update pulls a new IMAGE; it cannot change the two files on your
       own disk — .env is yours (it holds your password) and is never overwritten, and the
       compose file was downloaded once by the installer. So a release that adds a setting
       or rewires the stack needs you to apply that part. rsm update checks both against
       the release, tells you exactly what differs, and offers to recreate the stack when
       it replaced the compose file (a new compose file only takes effect after that); the
       Windows start script reports new settings on launch; by-hand installs should diff
       their .env against .env.example in the repository. When the notes have no such
       section, there is nothing to do.`,
  },
  {
    q: 'What does the red "game servers can reach the Docker API" banner mean?',
    a: `On Linux the game servers use host networking, and on a compose file older than
       v0.64.1 (or Docker Engine older than 28) that lets them — and any Workshop mod in
       them — reach the Docker proxy, which can create containers on the host. The banner
       names the exact cause. The fix is on the machine, not in the GUI: whoever manages it
       runs sudo rsm update and accepts the new compose file and the restart it offers; by
       hand, download the new compose file, then docker compose down and docker compose
       up -d. Since v0.65.0 the compose file gives Docker access no network at all. The
       banner goes away on its own once the stack is fixed.`,
  },
  {
    q: 'What does the yellow "compose file is older than v0.65.0" banner mean?',
    a: `Since v0.65.0 every install reaches Docker through its own Docker gate: a small
       container with no network that lets this manager see and touch only its own servers,
       images and folders. It is what lets several installs share one machine safely. The
       manager has been updated, but the compose file that wires the gate in has not — an
       update only replaces the image, never that file. Whoever manages the machine applies
       it the same way as any compose change: sudo rsm update (accept the new compose file
       and the restart), or by hand docker compose down and docker compose up -d with the
       new file; on Windows, re-run the installer. The banner clears once it is done.`,
  },
  {
    q: 'What does the red "Docker Engine … is too old" banner mean?',
    a: `Since v0.65.0 each server mounts only its own folder of this install's data volume —
       a volume subpath, which Docker opens with symbolic links refused, so nothing can
       steer a server's mount into the rest of the machine. Docker Engine 26 (Docker
       Desktop 4.29) is the first that can do that; an older one would mount the whole
       volume, so the manager's Docker gate refuses and servers, downloads and clean-ups
       fail until Docker is updated. Whoever manages the machine updates it: on Linux
       curl -fsSL https://get.docker.com | sudo sh upgrades an existing install; on
       Windows, update Docker Desktop.`,
  },
  {
    q: 'How do I change the login password?',
    a: `Under System › Account: give the current password and the new one (at least 12
       characters). It takes effect at once and logs out everyone else signed in with the
       old one; you stay signed in. From then on the password set there is the one, and the
       ADMIN_PASSWORD in the install's .env no longer works. Log out everywhere, on the same
       page, ends every session — yours too.`,
  },
  {
    q: 'I forgot the password I set. Now what?',
    a: `Ask whoever manages this machine. They run sudo rsm reset-password (with
       --stack NAME when the machine has several installs), or by hand docker exec -u app
       <stack>-manager python manage.py reset-password. That forgets the password set in the
       GUI: the ADMIN_PASSWORD from the install's .env works again, and everyone is logged
       out. Sign in with it and set a new one under System › Account.`,
  },
  {
    q: 'Can two teams run their own manager on one machine?',
    a: `Yes, since v0.65.0 — each as its own install (a "stack") with its own login, servers,
       ports and data, and neither can see or touch the other's servers. Whoever manages the
       machine adds one with sudo rsm add-stack NAME on Linux, or with the Windows installer's
       -Stack NAME. Each manager's ports must stay inside its own ranges, which is why a port
       outside them is refused (System › Ports & firewall lists any that were set before).
       On a VPS each team gets a domain of its own since v0.75.0: sudo rsm add-stack NAME
       --domain DOMAIN, and one shared Caddy (the edge) serves every team's GUI over HTTPS.`,
  },
  {
    q: 'Why is the web GUI only reachable on localhost?',
    a: `By default the GUI binds to 127.0.0.1 on port 7780 as a safety measure — it
       controls the Docker socket, which is root-equivalent on the host. Reach it through
       an SSH tunnel, or put a TLS reverse proxy (nginx, Caddy, …) in front of it for
       remote use. Never forward port 7780 or the RCON ports to the internet.`,
  },
  {
    q: 'Where is everything stored?',
    a: `Next to your docker-compose.yaml: ./data holds the manager database (templates,
       servers) and per-server configs, profiles and logs; ./serverfiles holds the
       downloaded game server per branch. A server's persistent save lives with its profile,
       under ./data/instances/<id>/profile — on the host, never inside a container image, so
       it survives rebuilds and updates; the backups you make on a server's Saves tab sit
       beside it in ./data/instances/<id>/backups. Deleting a server without ticking
       "also delete stored data" leaves that folder behind, and if a later server is
       given the same id the folder is moved to ./data/orphaned-instances/<id>-<date>/
       rather than handed to the new server — so nothing is lost and nothing is inherited.
       Back up the data folder to keep your setup. On
       Windows the same content lives in Docker named volumes (reforger-data,
       reforger-serverfiles-*, or <stack>-… when RSM_STACK is set) — browse them in Docker
       Desktop → Volumes — because the
       Linux-owned server files are far faster and permission-clean there than in an
       Explorer folder.`,
  },
]
</script>

<template>
  <div class="container">
    <h1 class="h3 mb-1">User Guide</h1>
    <p class="text-secondary">
      How to go from a fresh install to a running Arma Reforger server — plus answers to
      common questions.
    </p>

    <!-- mini table of contents -->
    <div class="d-flex flex-wrap gap-2 mb-4">
      <a class="btn btn-sm btn-outline-secondary" href="#getting-started">Getting started</a>
      <a class="btn btn-sm btn-outline-secondary" href="#templates">Server Templates</a>
      <a class="btn btn-sm btn-outline-secondary" href="#mod-templates">Mod lists</a>
      <a class="btn btn-sm btn-outline-secondary" href="#instances">Servers</a>
      <a class="btn btn-sm btn-outline-secondary" href="#backup">Export &amp; import</a>
      <a class="btn btn-sm btn-outline-secondary" href="#faq">FAQ</a>
      <a class="btn btn-sm btn-outline-secondary" href="#links">External references</a>
    </div>

    <!-- GETTING STARTED -->
    <div id="getting-started" class="card mb-4">
      <div class="card-body">
        <h2 class="h5">Getting started</h2>
        <p class="text-secondary small mb-3">
          One-time setup, in order. Steps 1–2 download the pieces every server needs;
          steps 3–4 create and start your first server. On a brand-new install the GUI
          opens on a setup screen that does steps 1–2 with one
          <strong>Download everything</strong> button; it shows once.
        </p>
        <ol class="mb-2">
          <li class="mb-2">
            <strong>Pull the two Docker images.</strong> Go to
            <router-link :to="{ name: 'server-files' }">System › Server files</router-link>
            and pull the SteamCMD image, which downloads the server files, and the
            server runtime image every server runs in. This happens once.
          </li>
          <li class="mb-2">
            <strong>Download the server files</strong> for the branch you want (Stable for
            normal play) in the same section — roughly 10 GB via SteamCMD, shared by every
            server on that branch.
          </li>
          <li class="mb-2">
            <strong>Create a Server Template.</strong> Under
            <router-link :to="{ name: 'templates' }">Library › Server templates</router-link> click "New template": pick a
            scenario from the Workshop (its mod and all dependencies are added
            automatically), add extra mods if you like, tune the settings and save. The
            live preview shows the exact <code>config.json</code> the server will run.
          </li>
          <li class="mb-2">
            <strong>Create and start a server.</strong> On
            <router-link :to="{ name: 'instances' }">Servers</router-link> click "New
            server", pick your template and branch, and start it. Ports are leased
            automatically; live logs and status stream to the server's page.
          </li>
          <li>
            <strong>Open the ports.</strong> For internet players, forward each running
            server's UDP game port (default range 2001–2020) and A2S port (17777–17796)
            through your router and host firewall, and set <code>PUBLIC_ADDRESS</code> in
            <code>.env</code> to your public IP. The
            <router-link :to="{ name: 'network' }">System › Ports &amp; firewall</router-link>
            page prints the exact firewall command for this host. Keep RCON
            (19999–20018) and the web GUI (7780) private.
          </li>
        </ol>
      </div>
    </div>

    <!-- TEMPLATES -->
    <div id="templates" class="card mb-4">
      <div class="card-body">
        <h2 class="h5">Server Templates</h2>
        <p class="text-secondary small mb-3">
          A template is a reusable server definition — scenario, mods and settings — that
          renders to the exact <code>config.json</code> the dedicated server reads. Many
          servers can share one template.
        </p>
        <ul class="mb-0">
          <li class="mb-2">
            <strong>Scenario:</strong> search the Workshop and pick one — each server runs
            exactly one scenario. The wizard shows the current pick and asks for
            confirmation before replacing or removing it (the mods it brought in leave
            with it; your own mods are kept).
          </li>
          <li class="mb-2">
            <strong>Mods:</strong> add mods by search or by pasting Workshop ids/URLs —
            several at once, comma-separated, if you like.
            Dependencies (and their dependencies) come along automatically and are removed
            again when nothing needs them. Mods follow the latest Workshop release unless
            you lock a version. The list is in load order — the order the mods are written
            to <code>config.json</code> — and you can drag any row to change it. The
            <em>Sort</em> menu orders them by name, by when you added them, or by their
            dependencies (<em>Dependencies first</em>, also offered as <em>Fix order</em>
            above the list whenever it isn't in that order — in yellow when a mod is listed
            too early, in grey when it is only unsorted): every mod after what it requires,
            frameworks first, the rest by name, the scenario last — whatever order the
            list was in before. <em>From a mod list…</em>, beside the search box, adds every
            mod of a saved mod list at once (see <a href="#mod-templates">Mod lists</a>). The
            <em>⋯</em> menu unlocks every version and exports/imports the list as JSON to
            share between templates or friends. Badges show each mod's role:
            <em>scenario</em> (provides the scenario), <em>scenario dependency</em>
            (needed for the scenario to work), <em>addon</em> (an extra you chose),
            <em>dependency</em> (pulled in by an addon) and <em>scenario mod</em> (an addon
            that carries its own scenario — only the scenario picked on step 1 actually
            runs, since a server hosts one scenario at a time).
          </li>
          <li class="mb-2">
            <strong>Settings:</strong> server name, passwords, player limit and view
            distances up front; VON, persistence (save games), RCON and engine launch
            parameters under "advanced". Max players is seeded from the player count the
            chosen scenario declares on the Workshop — override it freely, it is yours.
          </li>
          <li class="mb-2">
            <strong>Save:</strong> the template's name, category and description. A new
            template is named after its in-game server name until you type a name of your
            own, and its category is guessed from the server name, the scenario and its
            Workshop mod (COE, HQC, Game Master and the rest are recognised, as are your own
            category names); pick one yourself and the guess stops.
          </li>
          <li class="mb-2">
            <strong>Player access:</strong> further down the same Settings step, in the
            <em>Player access</em> section, you can name the server's
            <strong>admins</strong>, a <strong>whitelist</strong> and a
            <strong>ban list</strong>. The section is collapsed by default and
            summarises what is set beside its heading, so an active whitelist stays
            visible without opening it. Admins may <code>#login</code> without the admin
            password and skip the join queue — a Steam64 id (17 digits) or a Bohemia
            identity id works, and the game applies at most 20. The whitelist and ban
            list match on <em>Bohemia identity ids only</em>: a Steam id will not work
            there. Leave the whitelist empty and everybody may join; put one player on it
            and the server turns whitelist-only, so make sure you are on it yourself.
            The lists belong to the template, so every server built from it shares them.
          </li>
          <li class="mb-2">
            <strong>Import/export:</strong> upload an existing <code>config.json</code> to
            pre-fill the whole wizard, or download the rendered one from the Save step —
            handy for moving from a hand-managed server or another tool.
          </li>
          <li class="mb-2">
            <strong>Test, Dev and Prod:</strong> every template is in one of three stages,
            and the list groups them that way. A new template starts in
            <strong>Test</strong>, where it is free to change. <em>To Dev</em> moves it on
            to <strong>Dev</strong>, for testing on real servers: still editable, but every
            save asks for a short comment for the change log. <em>Release…</em> puts it in
            <strong>Prod</strong>, the golden copy: locked, so it can be viewed, copied and
            deleted (deleting asks twice), never changed. Nothing ever goes back a stage.
            Each release to Prod is a version: v1, v2 and so on. Servers can run a template
            of any stage, and show its stage beside the template's name.
          </li>
          <li class="mb-2">
            <strong>Changing a Prod template:</strong> copy it (<em>Copy to Test</em> in its
            <em>⋯</em> menu or on its page). The copy lands in Test, named after the version
            it will become (copying <em>Escapist Arland</em> at v1 gives <em>Escapist Arland
            V2</em>), and remembers where it came from. Take it through Dev, then <em>Release…</em> it as the
            <em>next version of</em> the original. The original keeps its name and becomes
            v2, the copy is used up, and its change log moves over. Servers on the original
            pick the new version up on their next restart, unless they are pinned to an
            older version in their Settings. <em>+ New template › Based on a Prod
            template…</em> starts the same way, from the latest version or an older one.
          </li>
          <li class="mb-2">
            <strong>Categories:</strong> file a template under a game mode (Game Master,
            HQC, Conflict, COE, Escapist, Freedom Fighters, or your own) on the Save step, or
            with <em>Change category…</em> in its <em>⋯</em> menu, which works for a Prod
            template too because a category is only a label. The Server templates page can
            show one category at a time. Add, rename and delete categories under
            <router-link :to="{ name: 'categories' }">System › Category management</router-link>;
            deleting one leaves its templates Uncategorised.
          </li>
          <li class="mb-2">
            <strong>Copy:</strong> <em>Copy to Test</em> in a template's <em>⋯</em> menu
            duplicates it into Test and opens it for editing. A copy of a Prod template is
            named after its next version (" V2"), any other copy gets a number (" (2)") — start
            a variant (a different scenario, an extra mod, tighter settings) from a known-good
            base instead of rebuilding it from scratch. Editing or deleting the copy never
            touches the original.
          </li>
          <li class="mb-2">
            <strong>Deleting a template servers use:</strong> <em>Delete</em> in its
            <em>⋯</em> menu first names every server on it and says which are running. Once
            you confirm, those servers are left with <strong>No template selected</strong>,
            and any that is running is shut down. They keep their saves, backups, ports and
            settings, and cannot start until you choose a template in their
            <em>Settings</em>; the Servers page lists each under <em>Needs attention</em>
            with a <em>Choose a template</em> button.
          </li>
          <li>
            <strong>Change log:</strong> every template keeps a searchable history of what
            changed and when — mods added or removed, the scenario, and each setting
            (old&nbsp;→&nbsp;new), with the comment given on each Dev save and each release —
            opened from <strong>Change log</strong> in the template's <em>⋯</em> menu, newest
            first. It is read-only (it can't be edited or deleted) and is removed only when the
            template is; times are shown in the server's timezone.
          </li>
        </ul>
      </div>
    </div>

    <!-- MOD TEMPLATES -->
    <div id="mod-templates" class="card mb-4">
      <div class="card-body">
        <h2 class="h5">Mod lists</h2>
        <p class="text-secondary small mb-3">
          A mod list is a saved set of mods and nothing else — no scenario, no server
          settings. Build a set once ("our milsim pack", "training night"), then load it
          into the Mods step of any server template.
        </p>
        <ul class="mb-0">
          <li class="mb-2">
            <strong>Build it:</strong> on
            <router-link :to="{ name: 'mod-templates' }">Library › Mod lists</router-link>, create one and add
            mods the same way as in the wizard — search the Workshop, or paste ids/URLs,
            several at once, comma-separated. Lock a version per mod, or leave it on
            <em>latest</em>, and give it a comment of your own ("needed for the AI",
            "test before Friday"). The list keeps mods in the order you added them; set the
            load order in the server template's Mods step. Comments stay on the list — they
            are not copied into a server template.
          </li>
          <li class="mb-2">
            <strong>Or take it from a server template:</strong> happy with a template's mods?
            Choose <em>To mod list</em> in its <em>⋯</em> menu under
            <router-link :to="{ name: 'templates' }">Library › Server templates</router-link>. You get a
            new mod list named "&lt;template&gt; mods" with the same mods in the same order — minus
            the scenario's own mod, any other mod that carries scenarios, and the dependencies
            only those needed. It opens in the editor so you can rename or trim it; the template
            itself is not changed.
          </li>
          <li class="mb-2">
            <strong>Test, Dev and Prod:</strong> mod lists move through the same three
            stages as server templates. A Prod mod list is locked; copy it to change it,
            and release the copy as its next version. <em>From a mod list…</em> in a
            template's Mods step lists them by stage, and for a Prod list you can load an
            older version instead of the latest.
          </li>
          <li class="mb-2">
            <strong>Load it into a server template:</strong> open a template's
            <strong>Mods</strong> step and press <em>From a mod list…</em> beside the
            search box. Choose a list: <em>Add to this template</em> appends its mods to
            the ones already there, and <em>Replace the mod list</em> leaves this template with exactly
            that mod list (the scenario's own mods always stay). Either way you see how many mods
            would be added, removed or re-locked before anything moves, and nothing is
            written until you save the template.
          </li>
          <li class="mb-2">
            <strong>It is a copy, not a link:</strong> a server template keeps its own mods.
            Editing or deleting a mod list later never changes a server you already
            built — load it again when you want the newer set.
          </li>
          <li>
            <strong>Change log:</strong> like server templates, each mod list keeps a
            searchable, read-only history — mods added and removed, version locks, comments
            and renames — from the <strong>Change log</strong> button on the list.
          </li>
        </ul>
      </div>
    </div>

    <!-- INSTANCES -->
    <div id="instances" class="card mb-4">
      <div class="card-body">
        <h2 class="h5">Servers</h2>
        <p class="text-secondary small mb-3">
          A server is a template bound to a game version, a set of ports and a Docker
          container that the manager creates and supervises.
        </p>
        <ul class="mb-0">
          <li class="mb-2">
            <strong>Lifecycle:</strong> start, stop and restart from the UI. The header of a
            server's page shows its state and the address players join on — auto-detected
            from the server log unless <code>PUBLIC_ADDRESS</code> is set — with a Copy button.
          </li>
          <li class="mb-2">
            <strong>A server's page:</strong> every server stays listed down the left, so
            switching is one click and keeps you on the same tab. The page has five tabs:
            <em>Overview</em> (players, FPS, CPU — a real 0–100% of the whole machine — and
            memory, each with a line for the last hour; the latest console lines; restart
            schedule and last backup; and a fold-out <em>Nerd stats</em> panel with the
            server's own per-frame figures — frame-time spread, AI, vehicles, projectiles,
            streaming and each connection's ping and packet loss — every value explained on
            hover), <em>Console</em> (the live log with an errors-only
            filter, and the log and crash files to download), <em>Players</em>,
            <em>Saves</em> (backups and the saved game on disk) and <em>Settings</em> (name,
            game version, template, ports, restart behaviour and schedule, clearing mods and
            logs, and deleting the server). Anything the server needs from you — a restart
            after a template edit, missing server files, a template to choose after its own
            was deleted — sits under the header with its button.
          </li>
          <li class="mb-2">
            <strong>Changing settings:</strong> the Settings tab is one form. Edit as much as
            you like — each changed field is marked, and the bar at the bottom lists what is
            unsaved — then <em>Save changes</em> once, or <em>Discard</em>. The game version,
            template and ports rebuild the server's container, so they are locked while it
            runs and the tab says so; the name, restart behaviour and daily restarts can change
            any time. Changing the template asks first and offers to back up the saved game.
            If one part cannot be saved (a port another server already uses, say), the rest
            is saved, the message says which part failed, and it stays in the form to fix.
            Leaving the tab with unsaved changes asks before throwing them away.
          </li>
          <li class="mb-2">
            <strong>The Servers page:</strong> the whole host at a glance — how many
            servers are online, players, and CPU and memory across all of them, each with
            a line for the last hour. Below that, one <em>Needs attention</em> list gathers
            what is waiting for you (a template edited since a server started, server
            files not downloaded, a new server release), each with the button that fixes
            it. Every server has a row with its players, FPS, CPU, memory, uptime and next
            restart, and Start, Stop, Restart and Delete right there. <em>Restart all
            running</em> asks before it disconnects everyone.
          </li>
          <li class="mb-2">
            <strong>Who's online:</strong> the Players tab lists the connected players,
            read from the server's own join/leave log lines: name, how long they've been
            on, PC or console, IP address (hidden until you tick <em>Show IP
            addresses</em>), and their identity id, Steam id and BattlEye GUID. The
            identity id has a <em>Copy</em> button — it is what a template's whitelist and
            ban list match on — and players listed under the template's Server admins get
            an <em>Admin</em> badge. The player count stays the source of truth for how
            many are on; the named list depends on the server build actually logging
            names, so on builds that don't, you still get the count.
          </li>
          <li class="mb-2">
            <strong>Who has played:</strong> <em>Players</em> in the left rail shows
            who is <em>Online now</em> on which server, and a <em>History</em> with one
            row per session — name (and earlier names), IP
            address, identity, Steam and BattlEye ids, when they joined and left and how
            it ended, the faction they joined, what they did as Game Master, and kicks
            and bans made here. Search it, filter by server and dates, click a player for
            all of it, and <em>Download CSV</em>. A server's Players tab shows that
            server's part. It is kept 90 days (<code>PLAYER_HISTORY_DAYS</code> in .env;
            0 turns it off), and deleting it asks for the hoster key when one is set.
          </li>
          <li class="mb-2">
            <strong>Reliability:</strong> on a server's Settings tab you can toggle
            <em>auto-restart on crash</em> (brings the server back only if its process
            exits, not after a planned reboot), <em>auto-start on host/Docker restart</em>
            (the one that brings it back after a reboot), and scheduled daily restarts at
            fixed times (server local time). A daily restart can also update the template's
            mods to their newest Workshop release (<em>Update mods on the daily restart</em>);
            every other start keeps the mod versions already downloaded. It can be kept to
            certain weekdays, wait up to 45 minutes for the last player to leave, and back
            up the saved game while the server is stopped. When the clocks go forward, a
            restart set inside the skipped hour does not happen that day; when they go
            back, a restart inside the repeated hour happens once.
          </li>
          <li class="mb-2">
            <strong>A server that fails or freezes:</strong> a server that goes down three
            times in a row without coming online is stopped and listed under
            <em>Needs attention</em>, instead of being restarted for ever. An online server
            that prints no status line for five minutes is listed as not responding;
            <em>Restart when it stops responding</em> restarts it after ten. Under
            <em>Limits</em> a server can be given a memory limit and a set of CPUs, so one
            server cannot take the whole machine.
          </li>
          <li class="mb-2">
            <strong>Saved game backups:</strong> one archive of a server's world — the save
            points and the data the scenario and its mods keep beside them — made on demand,
            or automatically before you switch the server to another template. Restore
            one (server stopped), download it to keep off the box, or upload one back. The
            newest ten per server are kept.
          </li>
          <li class="mb-2">
            <strong>Template changes:</strong> editing a template does not touch running
            servers — the server flags <strong>“Template changed — restart to apply”</strong>
            once its template was edited after the server started, and one click restarts it.
            Swapping a server to a different template warns you if the persistent-save
            target (hive id) would change, and offers to back the current world up before
            it does. The first Start after a swap asks what of the old template's data to
            clear first — its downloaded mods, its saved game (backed up first unless you
            untick it) and its logs — or to keep it all.
          </li>
          <li class="mb-2">
            <strong>Server files:</strong> the shared per-branch install lives under
            System › Server files — download, check for updates against
            Steam, or delete it there.
          </li>
          <li>
            <strong>Automatic updates:</strong> every hour the manager asks Steam whether
            a newer server release exists for the branches you have installed, and says so
            at the top of the Servers page and with a count on System in the menu. Nothing
            is downloaded unless you tick
            <em>Download new server files automatically</em>, and no server is restarted
            unless you also tick <em>Restart my servers onto the new build</em> — which
            disconnects whoever is playing, so it is off by default.
          </li>
        </ul>
      </div>
    </div>

    <!-- BACKUP -->
    <div id="backup" class="card mb-4">
      <div class="card-body">
        <h2 class="h5">Export &amp; import</h2>
        <p class="text-secondary small mb-3">
          <router-link :to="{ name: 'backup' }">System › Export &amp; import</router-link> saves everything you built — every
          server template and every mod list — into one file, and puts it back later.
          Servers are not included: a running server is a container, a port lease
          and a folder of saved games belonging to this machine.
        </p>
        <ul class="mb-0">
          <li class="mb-2">
            <strong>Export:</strong> one click downloads the whole lot as a single
            <code>.json</code> file, with each template's scenario, mods and load order,
            all settings, the engine launch parameters and any custom config keys you added
            by hand. <strong>It holds the server, admin and RCON passwords in clear
            text</strong> — that is what makes it a restore and not a sketch, so keep the
            file where you would keep the passwords themselves.
          </li>
          <li class="mb-2">
            <strong>Import:</strong> pick a file and you get a list of everything in it
            before anything is written — each template marked <em>New</em>,
            <em>Already here</em>, or <em>Differs</em>, and for a differing one the exact
            list of what differs, in the same words as the change log.
          </li>
          <li class="mb-2">
            <strong>Same name, different template:</strong> you decide per template —
            <em>Keep what I have</em>, <em>Overwrite with the file</em>, or
            <em>Import as a copy</em> (it lands as "name (imported)" so you can compare the
            two and delete one later). <em>Restore everything</em> and
            <em>Only what's missing</em> set every row at once, and each row can still be
            changed afterwards.
          </li>
          <li>
            <strong>What an import does to your servers:</strong> overwriting keeps the
            template in place, so servers built from it stay pointed at it and pick up
            the restored settings when they next start — the Servers page flags a running
            server whose template has changed. An import is all or nothing, is written to
            each template's change log, and never touches a template someone else has open
            in the wizard.
          </li>
        </ul>
      </div>
    </div>

    <!-- FAQ -->
    <div id="faq" class="card mb-4">
      <div class="card-body">
        <h2 class="h5 mb-3">FAQ</h2>
        <details v-for="item in faq" :key="item.q" class="rsm-faq border-bottom py-2">
          <summary class="fw-semibold">{{ item.q }}</summary>
          <p class="text-secondary small mt-2 mb-1">{{ item.a }}</p>
        </details>
      </div>
    </div>

    <!-- EXTERNAL LINKS -->
    <div id="links" class="card mb-4">
      <div class="card-body">
        <h2 class="h5 mb-3">External references</h2>
        <ul class="list-unstyled mb-0">
          <li v-for="l in links" :key="l.href" class="mb-2">
            <a :href="l.href" target="_blank" rel="noopener">{{ l.title }} ↗</a>
            <div class="text-secondary small">{{ l.desc }}</div>
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>

<style scoped>
.rsm-faq summary {
  cursor: pointer;
  list-style-position: outside;
}
.rsm-faq:last-child {
  border-bottom: 0 !important;
}
</style>
