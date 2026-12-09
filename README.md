# source-harness (`tf2h`)

This is a harness made for driving games on linux programatically and via MCP.
Its specifically made for TF2 and the source engine (also tested with CSGO, L4D2). ***Its main way of driving the game is via rcon***. It also does mouse and keyboard input.
Uses Xvfb for the virtual display, should play nice with vulkan and opengl most of the time.

The harness:
- Draws onto a virtual screen
- Can interact with the game via keyboard and mouse
- Takes screenshots
- Has a python API
- Has an MCP server

## Setup

Nix with flakes:
```sh
nix develop
uv sync
```

## MCP server

```sh
claude mcp add tf2 -- nix develop "$PWD" --quiet -c uv run --project "$PWD" --extra mcp tf2h-mcp
```

Tools: `tf2_start`, `tf2_stop`, `tf2_status`, `tf2_console`, `tf2_load_map`,
`tf2_connect`, `tf2_join`, `tf2_join_team`, `tf2_join_class`,
`tf2_close_menus`, `tf2_screenshot` (returns the image, JPEG), `tf2_key`,
`tf2_look`, `tf2_click`, `tf2_log`.

## Python

```python
from tf2h import Session
s = Session("default")
s.start(map="ctf_2fort")
s.join("red", "soldier")
print(s.console(["status"], retry=3))
png = s.screenshot()
s.stop()
```

## Gotchas

- **127.0.0.1 is the engine's internal loopback.**
- Two instances on one Steam account: start the second with `--no-steam`.
  It can join `sv_lan 1` listen servers (the default when hosting).
- `--connect` to a VAC-secured server: the client isn't started with
  `-insecure` in connect mode. Starting a listen server uses `-insecure`,
  so `connect` from such a session only works for insecure/LAN servers;
  start with `--connect` (or `--secure`) instead. Automating input on
  public VAC servers is at your own risk.
- `steam-run` gives the game a private `/tmp`, so everything shared with
  the host lives under `runs/`, not `/tmp`. Its bwrap also kills the game
  when its parent exits, so the launcher keeps a waiting `sh` as parent.
- Changing class mid-life kills you (normal TF2); `jointeam` switches do too.
- `probes/example_probe.py` + `--probe` runs the game under gdb and logs
  module loads to `runs/<tag>/probe.jsonl`.

## License

MIT, see [LICENSE](LICENSE).
