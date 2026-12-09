# AGENTS.md

`tf2h` drives a Source-engine game client (TF2 by default, L4D2 through a
profile) on a private virtual display: boot it, host or join a server, pick
a team and class, run console commands and get their output, send
keyboard/mouse input, take screenshots. One `Session` class backs three
front-ends: the `tf2h` CLI, the `tf2h-mcp` server and the Python API.
README.md is the short human summary; this file is the working reference.

## Environment

- Anything that touches the game needs the dev shell: `nix develop -c <cmd>`
  for one-off commands (each pays a few seconds of flake evaluation; batch
  with `nix develop -c bash -c '…'`), or an interactive `nix develop`. It
  provides Xvfb, xdotool, ImageMagick's `import`, xset, bwrap, steam-run and
  gdb, and sets `TF2H_GAME_LIBS`, `TF2H_GAME_LIBS32`, `TF2H_VK_ICD_CPU`;
  `start` refuses to run without them.
- Python only through `uv`: `uv sync` once, then `uv run tf2h …`
  (`uv sync --extra mcp` for `tf2h-mcp`). No bare `python`, no pip.
- The game install is found via Steam's `libraryfolders.vdf` and any
  `*/SteamLibrary` under `/mnt`, `/media` or `/run/media`; override with
  `TF2_ROOT`, `L4D2_ROOT` or `TF2H_GAME_ROOT`.

## Layout

```
src/tf2h/session.py     Session: staging, launch, readiness, input, console, screenshots
src/tf2h/rcon.py        minimal Source RCON client
src/tf2h/profile.py     GameProfile per game (tf2, l4d2); TF2H_GAME selects one
src/tf2h/cli.py         tf2h CLI: thin argparse wrapper over Session
src/tf2h/mcp_server.py  tf2h-mcp (FastMCP over stdio): thin wrapper over Session
probes/                 gdb Python scripts for `start --probe`
shim/                   libcurl-gnutls.so.4 shim the dev shell builds (engine.so needs it)
libs32/                 i386 libpng12 for the 32-bit L4D2 client
flake.nix               the dev shell
integration_test.sh     the one automated test
runs/<tag>/             per-session state, logs, shots
logs/                   leftovers of the retired launch.sh (only a manually run probe lands here)
```

Put new behaviour in `Session`; `cli.py` and `mcp_server.py` only expose it.
Game differences belong in a `GameProfile`, not in `if game == …` branches.

## Commands

The only automated test is `integration_test.sh`. It boots TF2 on
`itemtest`, checks the console round-trip, joins a team and class, takes a
screenshot, loads a custom `.bsp` (a renamed copy of `koth_sawmill`) and
stops; on success it prints `INTEGRATION_PASS`. It needs a TF2 install and
covers the TF2 profile only. Run it after touching `session.py`, `rcon.py`,
`cli.py` or `profile.py`.

```sh
nix develop -c ./integration_test.sh     # artifacts land in runs/integration/

# from here on, inside the dev shell:
uv run tf2h start --map ctf_2fort          # host a listen server (blocks until in-game)
uv run tf2h start --map ~/maps/my_map.bsp  # custom map from any path
uv run tf2h start --connect 1.2.3.4:27015 [--password pw]   # join a server
uv run tf2h start --menu                   # main menu only
uv run tf2h status ; uv run tf2h stop      # JSON status; kill game + X server

uv run tf2h join red soldier               # team + class, closes the menus
uv run tf2h team blue ; uv run tf2h class medic
uv run tf2h map koth_sawmill               # change level (name or .bsp path)
uv run tf2h connect 1.2.3.4:27015          # waits until in-map, or says why it failed

uv run tf2h cmd status "sv_cheats 1" "give tf_weapon_rocketlauncher"   # prints output
uv run tf2h cmd --retry 3 status           # re-ask if the output was lost (queries only)
uv run tf2h wait "Redownloading all lightmaps"   # block until a regex hits console.log

uv run tf2h shot [--scale 0.5] [--jpg]     # prints the image path (also shots/latest.*)
uv run tf2h key w --hold 2                 # move; any X keysym (space, ctrl, Escape, 1..9)
uv run tf2h look 300 0                     # turn right
uv run tf2h click 640 360                  # screenshot pixel coords
uv run tf2h type "text"                    # type into whatever has focus
uv run tf2h menus                          # close MOTD/team/class/scoreboard + main menu
uv run tf2h log -n 50 [--game]             # tail console.log (or the game's stdout)
```

Every command takes `--tag NAME` (default `default`) for independent
instances. Other `start` options: `--size WxH` (default 1280x720),
`--renderer cpu|gpu`, `--no-steam`, `--secure`, `--custom DIR` (mounted as
`tf/custom/<name>`), `--map-file X.bsp`, `--probe script.py`, `--visible`,
`--loopback-only`, `--timeout S`, and raw game arguments after `--`
(`-- -dev +developer 1`). `uv run tf2h --help` lists the rest and works
outside the dev shell.

MCP (Claude Code etc.):

```sh
claude mcp add tf2 -- nix develop "$PWD" --quiet -c uv run --project "$PWD" --extra mcp tf2h-mcp
```

Tools: `tf2_start`, `tf2_stop`, `tf2_status`, `tf2_console`, `tf2_load_map`,
`tf2_connect`, `tf2_join`, `tf2_join_team`, `tf2_join_class`,
`tf2_close_menus`, `tf2_screenshot` (returns the image, JPEG), `tf2_key`,
`tf2_look`, `tf2_click`, `tf2_log`. They expose a subset of the CLI (no
`--probe`, `--custom`, `--visible`, `--loopback-only`); use the CLI through a
shell for those.

## How it works

```
host:  Xvfb :N  <── xdotool (keys/mouse), import (screenshots)
         ▲  X11 abstract socket (crosses the sandbox below)
steam-run (FHS env the binary needs on NixOS)
  bwrap --dev-bind / /  plus per-session binds:
         runs/<tag>/cfg         -> tf/cfg
         runs/<tag>/custom      -> tf/custom
         runs/<tag>/console.log -> tf/console.log
         (the staged cfg/gameinfo.txt puts runs/<tag>/files first on the search path)
    tf_linux64 -steam -usercon +ip 0.0.0.0 +hostport P +rcon_password R … +map M
         ▲  RCON over TCP :P  <── console commands (no focus needed)
```

- **Console channel = the client's own RCON** (`-usercon`). Works in menus,
  in-game and on remote servers without X focus. Each line is sent as
  `cmd; echo <marker>`: the command reliably runs, but a few percent of
  replies lose their captured output. A missing marker is reported as
  `[tf2h] output of this command was lost …` instead of looking like empty
  output; `--retry N` re-asks (read-only queries only, it re-runs the
  command). `--via type` is the lossless fallback: writes `cfg/tf2h_cmd.cfg`,
  opens the console with the grave key, types `exec tf2h_cmd` and cuts the
  output out of `console.log` — needs focus and briefly shows the console.
  No `//` comments on a line: they run to the end of it and swallow the
  marker echo.
- **Readiness** is regex over `console.log`: `[tf2h] autoexec loaded` =
  menu, `Redownloading all lightmaps` / `Client reached server_spawn` = in a
  map (per profile); connect failures are matched against a list (bad
  password, full, VAC, …). `start` returns only once RCON answers, which
  takes tens of seconds on llvmpipe.
- **Menus.** `jointeam`/`joinclass` work from the console but leave the VGUI
  panels (MOTD → team → class) stacked on screen; `hidepanel …` +
  `gameui_hide` clear them, which `join`, `class` and `menus` do for you.
- **Isolation.** Only `cfg`, `custom`, `console.log` and `gameinfo.txt` are
  overlaid; the rest of the install is visible read-write. The game sees a
  clean `tf/cfg` (Valve defaults + our `autoexec.cfg` and
  `listenserver.cfg` with `sv_cheats 1`) and an empty `tf/custom`, so the
  user's real config, HUD and mods neither leak in nor get touched. Custom
  maps are copied into `runs/<tag>/custom/tf2h/maps/`.
  `Session.add_game_file(src, rel)` (Python only) stages a file under
  `runs/<tag>/files/`, where it overrides stock VPK content.
- **Rendering.** DXVK on lavapipe (CPU Vulkan) by default: slow, but
  reliable into Xvfb. `--renderer gpu` (real GPU, software present) is
  experimental and has failed on the dev machine (`DxvkSubmissionQueue:
  Command submission failed`). `--visible` uses the host `$DISPLAY` instead.

## Internals

Things to keep intact when editing `session.py`:

- `runs/<tag>/state.json` is the only cross-process state: written by
  tmp+rename, guarded by `flock` on `runs/<tag>/.lock`. Unknown keys are
  dropped on load, so new fields don't break a running session. Also in the
  dir: `cmdline.txt` (exact command), `game.log` (stdout+stderr),
  `console.log`, `xvfb.log`, `exit_status`, `shots/`, `probe.jsonl`.
- `game_pid` is the `sh` wrapper leading the process group, not the game:
  `sh -c '"$@"; echo $? > exit_status'` → `steam-run` → `bwrap …
  --die-with-parent` → game. The `sh` is load-bearing: steam-run's bwrap
  dies with its parent, and the game must outlive the `tf2h start` call.
  `stop` SIGTERMs then SIGKILLs the game and Xvfb groups and removes
  `state.json`; a `state.json` with a dead pid means the game exited by
  itself — see `game.log` and `exit_status`.
- Xvfb picks a free display (`-displayfd`); every xdotool/`import` call
  passes `DISPLAY=<it>`. There is no window manager, so `focus()` also parks
  the pointer inside the window.
- `tf2h-mcp` speaks JSON-RPC on stdout: nothing on that path may print to
  stdout. Diagnostics go to stderr or `game.log`.
- Failures are `HarnessError`; the CLI prints `error: …` and exits 1, MCP
  tools return that string.

Environment knobs:

| Variable | Effect |
|---|---|
| `TF2H_GAME` | profile: `tf2` (default) or `l4d2` |
| `TF2_ROOT`, `L4D2_ROOT`, `TF2H_GAME_ROOT` | install directory override |
| `TF2H_RUNS` | where session dirs go (default `<repo>/runs`) |
| `TF2H_APPLAUNCH` | let Steam spawn the game (see Other games) |
| `TF2H_STEAM_APPID` | overrides the profile's appid |
| `TF2H_STDBUF` | unbuffered game stdout/stderr (see Probes) |
| `TF2H_GAME_LIBS`, `TF2H_GAME_LIBS32`, `TF2H_VK_ICD_CPU` | set by the dev shell |

## Other games

`TF2H_GAME=l4d2` selects the L4D2 profile: 32-bit `hl2_linux`, plain OpenGL
(no Vulkan ICD), needs `TF2H_GAME_LIBS32`; in the sandbox its staged maps
dir is bound over `left4dead2/maps` (stock maps symlinked in). The sandboxed
boot never got L4D2 in-game on the dev machine; the mode that works is
`TF2H_APPLAUNCH=1`: Steam spawns the process (`steam -applaunch 550 -- …`;
the 2013-era steamclient asserts for processes Steam didn't launch), so
there is no sandbox — no cfg/custom/map overlays (content has to reach the
game through the real install, e.g. `addons/*.vpk`), `runs/<tag>/console.log`
is a symlink to the real log, and `stop` signals the pid instead of a
process group.

A new game is a new `GameProfile` in `profile.py`: exe, `-game` dir, appid,
library dirs, xdotool window queries, Vulkan or not, how maps are staged,
the in-map regex and the listen-server cfg.

## Probes

`start --probe script.py` runs the game as a gdb inferior: the launch line
becomes `gdb -nx -batch -x script.py --args <game args>`. The contract
(`probes/example_probe.py` is the template): set breakpoints, then end with
`gdb.execute('run')`; log JSON lines to `$PROBE_LOG` (set to
`runs/<tag>/probe.jsonl`). gdb is started with an empty `LD_LIBRARY_PATH`
and the real one in `TF2_INFERIOR_LDLP`; the script has to apply it to the
inferior (`set environment LD_LIBRARY_PATH=…`). With `-batch` there is no
interactive prompt: gdb exits as soon as the script ends, and `run` returns
when the inferior stops (a crash included), so read registers in a
`gdb.events.stop` handler or right after `run` returns. `TF2H_STDBUF=1`
leaves the game's stdout unbuffered so assert text survives. `probe.jsonl`
is append-only and
`start` doesn't clear it: use a fresh tag per run. A game that is already
running (no `--probe`, e.g. in applaunch mode) can be probed by attaching:
`gdb -p <pid> -nx -batch -x script.py` with `PROBE_LOG` exported and the
script ending in `continue`.

## Gotchas

- **127.0.0.1 is the engine's internal loopback.** Another client can't join
  a server through it (replies get delivered to the host's own client); use
  the LAN address from `tf2h status` → `join_address`. That is also why the
  game binds `0.0.0.0` by default; RCON is protected by a random per-session
  password (`--loopback-only` if you only play locally).
- **Two instances on one Steam account:** start the second with
  `--no-steam`. It can join `sv_lan 1` listen servers (the default when
  hosting).
- **VAC.** A listen-server session runs `-insecure`, so `connect` from it
  only reaches insecure/LAN servers. For a VAC-secured server, boot with
  `--connect` (or `--secure`). Automating input on public VAC servers is at
  your own risk.
- **steam-run gives the game a private `/tmp`**, so everything shared with
  the host lives under `runs/`.
- **Changing class mid-life kills you** (vanilla TF2); `jointeam` switches
  do too.
- **Stop your sessions.** The game outlives the `tf2h start` call; a
  forgotten one keeps an llvmpipe-rendered client running. `start` on the
  same tag reaps leftovers first.
