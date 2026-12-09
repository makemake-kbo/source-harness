"""tf2h command line. Every subcommand takes --tag (default: 'default')."""
from __future__ import annotations

import argparse
import json
import sys

from .session import Session, HarnessError


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tf2h", description="Drive a sandboxed TF2 client.")
    p.add_argument("--tag", default="default", help="session name (allows several instances)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start", help="boot the client")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--map", default="itemtest",
                   help="host a listen server on this map (name or path/to/custom.bsp)")
    g.add_argument("--connect", metavar="HOST[:PORT]", help="join a server instead")
    g.add_argument("--menu", action="store_true", help="boot to the main menu only")
    s.add_argument("--password")
    s.add_argument("--size", default="1280x720", help="WxH (default 1280x720)")
    s.add_argument("--no-steam", action="store_true", help="drop -steam")
    s.add_argument("--secure", action="store_true", help="don't pass -insecure (needed for VAC servers)")
    s.add_argument("--visible", action="store_true", help="use the host $DISPLAY instead of Xvfb")
    s.add_argument("--loopback-only", action="store_true",
                   help="bind 127.0.0.1 only (no remote servers / other clients can join)")
    s.add_argument("--custom", action="append", default=[],
                   help="dir to mount as tf/custom/<name> (repeatable)")
    s.add_argument("--map-file", action="append", default=[], help="extra .bsp to make available")
    s.add_argument("--probe", help="gdb python probe script (runs the game under gdb)")
    s.add_argument("--renderer", choices=["cpu", "gpu"], default="cpu",
                   help="cpu = lavapipe (safe, slow); gpu = real GPU + software present (fast)")
    s.add_argument("--timeout", type=float, default=300)
    s.add_argument("extra", nargs="*", help="extra game args after --, e.g. -- -dev +developer 1")

    sub.add_parser("stop", help="kill the client and its X server")
    sub.add_parser("status", help="JSON status")

    c = sub.add_parser("cmd", help="run console commands, print their output")
    c.add_argument("commands", nargs="+", help="each arg is one console line")
    c.add_argument("--timeout", type=float, default=15)
    c.add_argument("--via", choices=["auto", "rcon", "type"], default="auto",
                   help="rcon (default, focus-free) or type into the console UI")
    c.add_argument("--retry", type=int, default=0,
                   help="re-run up to N times if the output got lost (read-only queries only!)")

    m = sub.add_parser("map", help="load a map (stock name or path to .bsp)")
    m.add_argument("name")
    m.add_argument("--timeout", type=float, default=240)

    cn = sub.add_parser("connect", help="connect to a server")
    cn.add_argument("address")
    cn.add_argument("--password")
    cn.add_argument("--timeout", type=float, default=240)

    t = sub.add_parser("team", help="join a team: red | blue | auto | spectate")
    t.add_argument("team")
    k = sub.add_parser("class", help="pick a class: scout, soldier, pyro, demoman, heavy, ...")
    k.add_argument("cls")
    k.add_argument("--keep-menus", action="store_true", help="don't auto-close the class menu")
    j = sub.add_parser("join", help="team + class in one go, e.g. `join red soldier`")
    j.add_argument("team")
    j.add_argument("cls")
    sub.add_parser("menus", help="close MOTD/team/class panels + main menu overlay")

    sh = sub.add_parser("shot", help="screenshot; prints the PNG path")
    sh.add_argument("-o", "--out")
    sh.add_argument("--scale", type=float)
    sh.add_argument("--jpg", action="store_true", help="JPEG instead of PNG (much smaller)")

    ky = sub.add_parser("key", help="press keys (xdotool keysyms); --hold for movement")
    ky.add_argument("keys", nargs="+")
    ky.add_argument("--hold", type=float, default=0)
    cl = sub.add_parser("click", help="click at screenshot pixel coords")
    cl.add_argument("x", type=int)
    cl.add_argument("y", type=int)
    cl.add_argument("--button", type=int, default=1)
    lk = sub.add_parser("look", help="turn the view by relative mouse motion: look DX DY")
    lk.add_argument("dx", type=int)
    lk.add_argument("dy", type=int)
    ty = sub.add_parser("type", help="type text into whatever has focus")
    ty.add_argument("text")

    lg = sub.add_parser("log", help="tail the console log")
    lg.add_argument("-n", type=int, default=40)
    lg.add_argument("--game", action="store_true", help="game stdout instead of console.log")
    w = sub.add_parser("wait", help="wait for a regex in the console log")
    w.add_argument("pattern")
    w.add_argument("--timeout", type=float, default=60)
    w.add_argument("--from-start", action="store_true")

    a = p.parse_args(argv)
    sess = Session(a.tag)
    try:
        if a.cmd == "start":
            wdt, hgt = (int(v) for v in a.size.lower().split("x"))
            st = sess.start(map=None if (a.menu or a.connect) else a.map, connect=a.connect,
                            password=a.password, width=wdt, height=hgt, steam=not a.no_steam,
                            insecure=False if a.secure else None, visible=a.visible,
                            custom=a.custom, map_files=a.map_file, extra_args=a.extra,
                            probe=a.probe, renderer=a.renderer, loopback_only=a.loopback_only, timeout=a.timeout)
            print(json.dumps(st, indent=1))
        elif a.cmd == "stop":
            print(sess.stop())
        elif a.cmd == "status":
            print(json.dumps(sess.status(), indent=1))
        elif a.cmd == "cmd":
            print(sess.console(a.commands, timeout=a.timeout, via=a.via, retry=a.retry))
        elif a.cmd == "map":
            print(sess.load_map(a.name, timeout=a.timeout))
        elif a.cmd == "connect":
            print(sess.connect(a.address, a.password, timeout=a.timeout))
        elif a.cmd == "team":
            print(sess.join_team(a.team))
        elif a.cmd == "class":
            print(sess.join_class(a.cls, close_menus=not a.keep_menus))
        elif a.cmd == "join":
            print(sess.join(a.team, a.cls))
        elif a.cmd == "menus":
            print(sess.close_menus() or "menus closed")
        elif a.cmd == "shot":
            print(sess.screenshot(a.out, a.scale, fmt="jpg" if a.jpg else "png"))
        elif a.cmd == "key":
            sess.key(*a.keys, hold=a.hold)
        elif a.cmd == "click":
            sess.click(a.x, a.y, a.button)
        elif a.cmd == "look":
            sess.look(a.dx, a.dy)
        elif a.cmd == "type":
            sess.type_text(a.text)
        elif a.cmd == "log":
            print(sess.tail(sess.game_log if a.game else sess.console_log, a.n))
        elif a.cmd == "wait":
            print(sess.wait_for(a.pattern, a.timeout, from_start=a.from_start))
    except HarnessError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
