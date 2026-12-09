"""MCP server exposing the harness as agent tools (stdio).

Register with Claude Code (from the repo root):
    claude mcp add tf2 -- nix develop --quiet -c uv run --extra mcp tf2h-mcp
"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP, Image

from .session import Session, HarnessError

mcp = FastMCP("tf2", instructions=(
    "Controls a sandboxed Team Fortress 2 client. Typical flow: tf2_start (hosts a "
    "listen server on a map, or connects to a server) -> tf2_join(team, class) -> "
    "tf2_screenshot to look -> tf2_console / tf2_key / tf2_look to act. Screenshot "
    "coordinates are what tf2_click expects. tf2_stop when done."))


def _s(tag: str) -> Session:
    return Session(tag)


def _wrap(fn):
    try:
        return fn()
    except HarnessError as e:
        return f"error: {e}"


@mcp.tool()
def tf2_start(map: str = "itemtest", connect: str = "", password: str = "",
              size: str = "1280x720", steam: bool = True, renderer: str = "cpu",
              tag: str = "default") -> str:
    """Boot the TF2 client (takes ~30-60 s). Hosts a listen server on `map` (stock
    name or absolute path to a custom .bsp) unless `connect` (host:port) is given.
    Returns JSON status incl. join_address (for other clients) once in-game."""
    w, h = (int(v) for v in size.lower().split("x"))
    return _wrap(lambda: str(_s(tag).start(
        map=None if connect else map, connect=connect or None, password=password or None,
        width=w, height=h, steam=steam, renderer=renderer)))


@mcp.tool()
def tf2_stop(tag: str = "default") -> str:
    """Kill the client and its virtual display."""
    return _wrap(lambda: _s(tag).stop())


@mcp.tool()
def tf2_status(tag: str = "default") -> str:
    """Session status: alive, current map, display, join_address, paths."""
    return _wrap(lambda: str(_s(tag).status()))


@mcp.tool()
def tf2_console(commands: list[str], retry: int = 0, tag: str = "default") -> str:
    """Run client console commands (one per list item, `;` allowed) and return their
    output. Works in menus and in-game. If a line says the output was lost, the
    command still ran; use retry>0 only for read-only queries (status, cvar reads)."""
    return _wrap(lambda: _s(tag).console(commands, retry=retry) or "(no output)")


@mcp.tool()
def tf2_load_map(map: str, tag: str = "default") -> str:
    """Change level / host a listen server on `map` (stock name or path to a .bsp)."""
    return _wrap(lambda: _s(tag).load_map(map))


@mcp.tool()
def tf2_connect(address: str, password: str = "", tag: str = "default") -> str:
    """Connect to a server (host:port). Waits until in the map or reports why it failed."""
    return _wrap(lambda: _s(tag).connect(address, password or None))


@mcp.tool()
def tf2_join(team: str, cls: str, tag: str = "default") -> str:
    """Join a team (red|blue|auto|spectate) and pick a class (scout, soldier, pyro,
    demoman, heavy, engineer, medic, sniper, spy, random); closes the menus."""
    return _wrap(lambda: _s(tag).join(team, cls))


@mcp.tool()
def tf2_join_team(team: str, tag: str = "default") -> str:
    """Join a team: red | blue | auto | spectate."""
    return _wrap(lambda: _s(tag).join_team(team))


@mcp.tool()
def tf2_join_class(cls: str, tag: str = "default") -> str:
    """Pick a class (applies on next spawn; switching mid-life kills you)."""
    return _wrap(lambda: _s(tag).join_class(cls))


@mcp.tool()
def tf2_close_menus(tag: str = "default") -> str:
    """Close MOTD/team/class/scoreboard panels and the main-menu overlay."""
    return _wrap(lambda: _s(tag).close_menus() or "closed")


@mcp.tool()
def tf2_screenshot(scale: float = 0.0, tag: str = "default"):
    """Capture the game screen as an image (scale e.g. 0.5 for a smaller image)."""
    try:
        # JPEG keeps the payload ~10x smaller than PNG; PNGs stay on disk via the CLI
        return Image(path=str(_s(tag).screenshot(scale=scale or None, fmt="jpg")))
    except HarnessError as e:
        return f"error: {e}"


@mcp.tool()
def tf2_key(keys: list[str], hold: float = 0.0, tag: str = "default") -> str:
    """Press keys (X keysyms: w a s d space ctrl Escape 1..9 Return ...). hold>0
    keeps them pressed that many seconds (movement: keys=['w'], hold=2)."""
    return _wrap(lambda: (_s(tag).key(*keys, hold=hold), "ok")[1])


@mcp.tool()
def tf2_look(dx: int, dy: int, tag: str = "default") -> str:
    """Turn the view by relative mouse motion (positive dx = right, dy = down)."""
    return _wrap(lambda: (_s(tag).look(dx, dy), "ok")[1])


@mcp.tool()
def tf2_click(x: int, y: int, button: int = 1, tag: str = "default") -> str:
    """Click at screenshot pixel coordinates (menus, buttons). button 1=left 3=right."""
    return _wrap(lambda: (_s(tag).click(x, y, button), "ok")[1])


@mcp.tool()
def tf2_log(lines: int = 40, tag: str = "default") -> str:
    """Tail the game console log (connection errors, kill feed text, etc.)."""
    return _wrap(lambda: Session.tail(_s(tag).console_log, lines))


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
