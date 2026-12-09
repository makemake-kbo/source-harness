"""Session: one sandboxed TF2 client on a private Xvfb display.

Architecture (everything except the game itself runs on the host):

    host:  Xvfb :N  <-- xdotool (input), import (screenshots)
             ^
             | X11 abstract socket (crosses the steam-run namespace)
    steam-run FHS env
      bwrap (overlays tf/cfg, tf/custom, tf/console.log with the run dir)
        tf_linux64 -game tf ... +map X | +connect host

Command channel: the client is started with -usercon, which makes it accept
RCON on a loopback TCP port and run the commands in its *own* console - no X
focus or menu state involved, output comes back in the reply. Fallback: write
tf2h_cmd.cfg, open the console with the grave key and type `exec tf2h_cmd`.

All state lives in runs/<tag>/state.json so separate CLI invocations (or an
MCP server) can drive the same running game.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path, PurePosixPath

from .profile import GameProfile, active_profile, find_game_root
from .rcon import Rcon, RconError

PROJECT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_RUNS = Path(os.environ.get("TF2H_RUNS", PROJECT_DIR / "runs"))

TEAMS = {"red": "red", "blu": "blue", "blue": "blue", "auto": "auto",
         "random": "auto", "spec": "spectate", "spectate": "spectate",
         "spectator": "spectate", "2": "red", "3": "blue", "1": "spectate"}
CLASSES = ["scout", "soldier", "pyro", "demoman", "heavyweapons",
           "engineer", "medic", "sniper", "spy"]
CLASS_ALIASES = {"demo": "demoman", "heavy": "heavyweapons", "engi": "engineer",
                 "engie": "engineer", "solly": "soldier", "random": "random"}

CMD_CFG = "tf2h_cmd"      # cfg the typed-console fallback executes

# console.log lines that tell us where the client is
RE_MENU = re.compile(r"Connection to game coordinator established|"
                     r"Received empty command line from steam|"
                     r"\[tf2h\] autoexec loaded")
RE_IN_MAP = re.compile(r"Redownloading all lightmaps|Client reached server_spawn")
RE_CONNECT_FAIL = re.compile(r"Connection failed after|^Disconnect(ed)?:|Server is full|"
                             r"Bad password|Map missing|couldn't find map|"
                             r"in insecure mode|banned|STEAM validation rejected|"
                             r"connection rejected|Invalid server", re.I | re.M)


class HarnessError(RuntimeError):
    pass


def _lan_ip() -> str:
    """Primary interface address (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def _free_port() -> int:
    """A port free for both TCP (rcon) and UDP (game traffic)."""
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as t:
            t.bind(("127.0.0.1", 0))
            port = t.getsockname()[1]
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                    u.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    raise HarnessError("no free port")


def _which(name: str) -> str:
    p = shutil.which(name)
    if not p:
        raise HarnessError(f"'{name}' not on PATH - run inside `nix develop` (see README)")
    return p


def find_tf2_root() -> Path:
    env = os.environ.get("TF2_ROOT")
    if env:
        p = Path(env).expanduser()
        if not (p / "tf_linux64").exists():
            raise HarnessError(f"TF2_ROOT={p} has no tf_linux64")
        return p
    steam = Path.home() / ".local/share/Steam"
    libs = [steam]
    vdf = steam / "steamapps/libraryfolders.vdf"
    if vdf.exists():
        libs += [Path(m) for m in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text())]
    for lib in libs:
        p = lib / "steamapps/common/Team Fortress 2"
        if (p / "tf_linux64").exists():
            return p
    raise HarnessError("TF2 install not found; set TF2_ROOT to the dir containing tf_linux64")


@dataclass
class State:
    tag: str
    root: str
    display: str = ""
    xvfb_pid: int = 0
    game_pid: int = 0          # session leader (steam-run); killpg target
    window: str = ""
    seq: int = 0
    rcon_port: int = 0
    rcon_password: str = ""
    loopback_only: bool = False
    applaunch: bool = False       # steam -applaunch mode: game spawned by Steam
    visible: bool = False
    width: int = 1280
    height: int = 720
    started: float = field(default_factory=time.time)


class Session:
    def __init__(self, tag: str = "default", runs_dir: Path | str = DEFAULT_RUNS):
        self.p = active_profile()
        self.re_in_map = re.compile(self.p.re_in_map)
        self.tag = tag
        self.dir = Path(runs_dir).resolve() / tag
        self.state_file = self.dir / "state.json"
        self.cfg_dir = self.dir / "cfg"
        self.custom_dir = self.dir / "custom"
        # TF2: staged maps ride the tf/custom auto-search path; other games
        # get the staged maps dir bound over <game_dir>/maps (stock maps are
        # symlinked in, so they stay visible inside the sandbox).
        self.maps_dir = ((self.custom_dir / "tf2h" / "maps")
                         if self.p.maps_via_custom else (self.dir / "maps"))
        self.files_dir = self.dir / "files"
        self._pending_game_files = []
        self.console_log = self.dir / "console.log"
        self.game_log = self.dir / "game.log"
        self.shots_dir = self.dir / "shots"

    # ------------------------------------------------------------ state
    def _load(self) -> State:
        if not self.state_file.exists():
            raise HarnessError(f"no session '{self.tag}' (run `tf2h start` first)")
        raw = json.loads(self.state_file.read_text())
        known = State.__dataclass_fields__
        return State(**{k: v for k, v in raw.items() if k in known})

    def _save(self, st: State) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(st), indent=1))
        tmp.replace(self.state_file)

    def _lock(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        f = open(self.dir / ".lock", "w")
        fcntl.flock(f, fcntl.LOCK_EX)
        return f

    @staticmethod
    def _alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        # zombie check
        try:
            return Path(f"/proc/{pid}/stat").read_text().split(")")[1].split()[0] != "Z"
        except OSError:
            return False

    def is_running(self) -> bool:
        try:
            st = self._load()
        except HarnessError:
            return False
        return self._alive(st.game_pid)

    # ------------------------------------------------------------ start/stop
    def _stage(self, root: Path, custom: list[Path], map_files: list[Path],
               staged_files: list[tuple[Path, str]] = ()) -> None:
        if self.cfg_dir.exists():
            shutil.rmtree(self.cfg_dir)
        if self.custom_dir.exists():
            shutil.rmtree(self.custom_dir)
        self.cfg_dir.mkdir(parents=True)
        self.maps_dir.mkdir(parents=True)
        if not self.p.maps_via_custom:
            # keep stock maps visible when the staged dir is bound over maps/
            stock = root / self.p.game_dir / "maps"
            for pat in ("*.bsp", "*.nav", "*.ain", "*.lst"):
                for m in stock.glob(pat):
                    dst = self.maps_dir / m.name
                    if not dst.exists():
                        dst.symlink_to(m)
        self.shots_dir.mkdir(parents=True, exist_ok=True)

        src_cfg = root / self.p.game_dir / "cfg"
        # Clean config: valve defaults, not the user's binds/HUD configs.
        default = src_cfg / "config_default.cfg"
        cfg = default.read_text(errors="replace") if default.exists() else ""
        (self.cfg_dir / "config.cfg").write_text(cfg)
        for f in src_cfg.glob("*.txt"):      # mapcycles, motd, pure lists
            shutil.copy2(f, self.cfg_dir / f.name)
        (self.cfg_dir / "autoexec.cfg").write_text("\n".join([
            "con_enable 1",
            "cl_disablehtmlmotd 1",
            "con_timestamp 0",
            "fps_max 60",
            'bind "`" "toggleconsole"',
            'echo "[tf2h] autoexec loaded"',
            "",
        ]))
        server_cfg = "\n".join([*self.p.listenserver_cfg, ""])
        # dedicated servers exec server.cfg, listen servers listenserver.cfg
        for name in ("server.cfg", "listenserver.cfg"):
            (self.cfg_dir / name).write_text(server_cfg)
        (self.cfg_dir / f"{CMD_CFG}.cfg").write_text("")
        # gameinfo override: mount the staged files dir as the FIRST search
        # path so crafted content (models/...) overrides the stock vpks
        # without touching the install (only this bind changes what the
        # sandboxed game sees)
        self.files_dir.mkdir(parents=True, exist_ok=True)
        gi = (root / self.p.game_dir / "gameinfo.txt").read_text(errors="replace")
        marker = re.search(r"SearchPaths\s*\{", gi)
        if marker:
            gi = (gi[:marker.end()] +
                  f'\n\t\t\tGame\t\t"{self.files_dir}"' +
                  gi[marker.end():])
            (self.cfg_dir / "gameinfo.txt").write_text(gi)
        for c in custom:
            dst = self.custom_dir / c.name
            dst.mkdir(parents=True, exist_ok=True)   # bind target
        for m in map_files:
            self.add_map(m)
        for f, rel in staged_files:
            self.add_game_file(f, rel)
        self.console_log.write_text("")

    def add_game_file(self, src: str | Path, rel: str) -> str:
        """Stage a file to override game content (mounted via the gameinfo
        search-path bind as <game_dir>/<rel>, beating the stock vpks)."""
        p = Path(src).expanduser().resolve()
        if not p.exists():
            raise HarnessError(f"no such file: {p}")
        rel = PurePosixPath(rel.lstrip("/"))
        if ".." in rel.parts:
            raise HarnessError(f"bad rel path {rel!r}")
        dst = self.files_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        return str(rel)
    def start(self, *, map: str | None = "itemtest", connect: str | None = None,
              password: str | None = None, width: int = 1280, height: int = 720,
              steam: bool = True, insecure: bool | None = None, visible: bool = False,
              custom: list[str] = (), map_files: list[str] = (), extra_args: list[str] = (),
              probe: str | None = None, renderer: str = "cpu", loopback_only: bool = False,
              timeout: float = 300) -> dict:
        """Boot the client. Either hosts a listen server on `map` or connects to
        `connect` (host[:port]). Returns status once the client is in-game (or
        at the main menu when map=None and connect=None)."""
        with self._lock():
            if self.is_running():
                raise HarnessError(f"session '{self.tag}' already running; `tf2h stop` first")
            self.stop()            # reap leftovers (e.g. Xvfb) from a crashed run
            root = find_game_root(self.p)
            libs = os.environ.get(self.p.libs_env)
            if not libs:
                raise HarnessError("TF2H_GAME_LIBS unset - run inside `nix develop`")
            custom_p = [Path(c).expanduser().resolve() for c in custom]
            map_p = [Path(m).expanduser().resolve() for m in map_files]
            files_p = [(Path(s).expanduser().resolve(), rel)
                       for s, rel in getattr(self, "_pending_game_files", [])]
            if map and map.endswith(".bsp"):          # --map path/to/foo.bsp
                map_p.append(Path(map).expanduser().resolve())
                map = Path(map).stem
            self._stage(root, custom_p, map_p, files_p)
            st = State(tag=self.tag, root=str(root), visible=visible, width=width, height=height)

            # ---- display
            if visible:
                st.display = os.environ.get("DISPLAY", ":0")
            else:
                r, w = os.pipe()
                xv = subprocess.Popen(
                    [_which("Xvfb"), "-displayfd", str(w), "-screen", "0", f"{width}x{height}x24",
                     "+extension", "GLX", "+render", "-noreset", "-nolisten", "tcp", "-ac"],
                    pass_fds=(w,), stdout=open(self.dir / "xvfb.log", "w"),
                    stderr=subprocess.STDOUT, start_new_session=True)
                os.close(w)
                with os.fdopen(r) as rf:
                    num = rf.readline().strip()
                if not num:
                    raise HarnessError(f"Xvfb failed; see {self.dir/'xvfb.log'}")
                st.display, st.xvfb_pid = f":{num}", xv.pid
            self._save(st)
            self._wait(lambda: subprocess.run([_which("xset"), "-display", st.display, "q"],
                                              capture_output=True).returncode == 0,
                       10, "X server not reachable")

            # ---- game command line
            if insecure is None:
                insecure = connect is None   # secure servers reject -insecure clients
            args = [str(root / self.p.exe), "-game", self.p.game_dir]
            if steam:
                args.append("-steam")
            if insecure:
                args.append("-insecure")
            # Primary command channel: the client's own console over RCON.
            st.rcon_port = _free_port()
            st.rcon_password = secrets.token_hex(12)
            # Bind all interfaces: the engine treats 127.0.0.1 as its *internal*
            # loopback, so a client bound there can't talk to any other server
            # (replies vanish) and other instances can't join us. RCON is
            # protected by the random password (and the host firewall).
            # loopback_only=True keeps everything on 127.0.0.1 (local play only).
            st.loopback_only = loopback_only
            args += ["-usercon", "+ip", "127.0.0.1" if loopback_only else "0.0.0.0",
                     "+hostport", str(st.rcon_port),
                     "+rcon_password", st.rcon_password, "+net_start"]
            args += ["-condebug", "-windowed", "-noborder", "-w", str(width), "-h", str(height),
                     "-novid", "-nojoy", "-nostartupsound", "-nobreakpad", "-nohltv",
                     "+cl_disablehtmlmotd", "1"]
            args += list(extra_args)
            if connect:
                if password:
                    args += ["+password", password]
                args += ["+connect", connect]
            elif map:
                args += ["+sv_lan", "1", "+maxplayers", "24", "+map", map]

            ldlp = ":".join(str(root / b) for b in self.p.bin_dirs) + f":{libs}"
            env = dict(os.environ, DISPLAY=st.display,
                       SDL_VIDEODRIVER="x11", SDL_AUDIODRIVER="dummy")
            if steam:
                appid = os.environ.get("TF2H_STEAM_APPID", self.p.appid)
                env.update(SteamAppId=appid, SteamGameId=appid)
            if not visible:
                env.update(LIBGL_ALWAYS_SOFTWARE="1", GALLIUM_DRIVER="llvmpipe",
                           MESA_GL_VERSION_OVERRIDE="3.3")
            env.pop("LD_PRELOAD", None)
            if renderer == "cpu":
                if self.p.uses_vk:
                    # lavapipe; DXVK otherwise grabs the real GPU, whose WSI can't
                    # present into Xvfb (no DRI3) -> VK_ERROR_OUT_OF_HOST_MEMORY.
                    icd = os.environ.get("TF2H_VK_ICD_CPU")
                    if not icd:
                        raise HarnessError("TF2H_VK_ICD_CPU unset - run inside `nix develop`")
                    env.update(VK_ICD_FILENAMES=icd, VK_DRIVER_FILES=icd)
            elif renderer == "gpu":
                # real GPU renders; Mesa's WSI copies frames with XPutImage.
                env["MESA_VK_WSI_DEBUG"] = "sw"
                if visible:
                    env.pop("MESA_VK_WSI_DEBUG")
            else:
                raise HarnessError("renderer must be cpu or gpu")
            env.setdefault("DXVK_LOG_LEVEL", "warn")

            gamedir = root / self.p.game_dir
            if os.environ.get("TF2H_APPLAUNCH"):
                # 2013-era steamclients (L4D2) fatal-assert on IClientUtils IPC
                # from processes Steam didn't launch, so Steam itself must
                # spawn the game. No sandbox: the game runs against the real
                # install; crafted content rides addons/*.vpk instead of binds.
                real_log = gamedir / "console.log"
                real_log.touch(exist_ok=True)
                self.console_log.unlink(missing_ok=True)
                self.console_log.symlink_to(real_log)   # monitor the real log
                game_args = args[1:]                    # steam adds the exe
                exitf = self.dir / "exit_status"
                exitf.unlink(missing_ok=True)
                cmd = ["sh", "-c", '"$@"; echo $? > "$TF2H_EXITF"', "tf2h-game",
                       _which("steam"), "-applaunch", self.p.appid, "--", *game_args]
                env["TF2H_EXITF"] = str(exitf)
                game = subprocess.Popen(cmd, env=env, cwd=root, stdin=subprocess.DEVNULL,
                                        stdout=open(self.game_log, "w"),
                                        stderr=subprocess.STDOUT, start_new_session=True)
                st.game_pid = game.pid
                st.applaunch = True
                self._save(st)
                # `steam -applaunch` returns immediately; adopt the real pid
                # (the sh wrapper shares our cwd, so match only pgrep hits)
                deadline = time.time() + 180
                adopted = False
                while time.time() < deadline and not adopted:
                    for p in subprocess.run(["pgrep", "-x", self.p.exe],
                                            capture_output=True,
                                            text=True).stdout.split():
                        try:
                            if os.path.realpath(f"/proc/{p}/cwd") == str(root):
                                st.game_pid = int(p)
                                adopted = True
                                break
                        except OSError:
                            pass
                    if not adopted:
                        time.sleep(1)
                self._save(st)
            else:
                inner = ["env", f"LD_LIBRARY_PATH={ldlp}"] + args
                if os.environ.get("TF2H_STDBUF"):
                    # unbuffered stdout/stderr: assert/Spew text survives traps
                    inner = ["env", f"LD_LIBRARY_PATH={ldlp}",
                             "stdbuf", "--output=0", "--error=0"] + args
                if probe:
                    gdb = _which("gdb")
                    inner = ["env", "LD_LIBRARY_PATH=", f"TF2_INFERIOR_LDLP={ldlp}",
                             f"PROBE_LOG={self.dir/'probe.jsonl'}",
                             gdb, "-nx", "-batch", "-x", str(Path(probe).resolve()), "--args"] + args
                binds = ["--bind", str(self.cfg_dir), str(gamedir / "cfg"),
                         "--bind", str(self.console_log), str(gamedir / "console.log")]
                gi_stage = self.cfg_dir / "gameinfo.txt"
                if gi_stage.exists():
                    binds += ["--bind", str(gi_stage), str(gamedir / "gameinfo.txt")]
                if self.p.maps_via_custom:
                    binds += ["--bind", str(self.custom_dir), str(root / "tf/custom")]
                    for c in custom_p:
                        binds += ["--bind", str(c), str(root / "tf/custom" / c.name)]
                else:
                    # staged maps dir bound over <game_dir>/maps (stock maps
                    # symlinked in _stage so they stay visible)
                    binds += ["--bind", str(self.maps_dir), str(gamedir / "maps")]
                appid_override = os.environ.get("TF2H_STEAM_APPID")
                if (not steam or appid_override) and self.p.mask_when_nosteam:
                    mask_dir = self.dir / "mask"
                    mask_dir.mkdir(parents=True, exist_ok=True)
                    for rel in self.p.mask_when_nosteam:
                        empty = mask_dir / rel.replace("/", "_")
                        empty.write_text("")
                        target = root / rel
                        if target.exists():
                            binds += ["--bind", str(empty), str(target)]
                if not steam and self.p.hide_when_nosteam:
                    empty_dir = mask_dir / "empty"
                    empty_dir.mkdir(parents=True, exist_ok=True)
                    for rel in self.p.hide_when_nosteam:
                        target = Path.home() / rel
                        if target.exists():
                            binds += ["--bind", str(empty_dir), str(target)]
                (gamedir / "console.log").touch(exist_ok=True)   # bind target must exist
                cmd = [_which("steam-run"), "bwrap", "--dev-bind", "/", "/", *binds,
                       "--die-with-parent", "--chdir", str(root), *inner]
                (self.dir / "cmdline.txt").write_text(" ".join(cmd) + "\n")
                # steam-run's bwrap uses --die-with-parent (PDEATHSIG). Its parent
                # must outlive this CLI process, so a plain `sh` sits in between
                # and waits (it also records the exit status).
                exitf = self.dir / "exit_status"
                exitf.unlink(missing_ok=True)
                cmd = ["sh", "-c", '"$@"; echo $? > "$TF2H_EXITF"', "tf2h-game", *cmd]
                env["TF2H_EXITF"] = str(exitf)
                game = subprocess.Popen(cmd, env=env, cwd=root, stdin=subprocess.DEVNULL,
                                        stdout=open(self.game_log, "w"), stderr=subprocess.STDOUT,
                                        start_new_session=True)
                st.game_pid = game.pid
                self._save(st)

        # ---- readiness (outside the lock so `status`/`shot` work meanwhile)
        st.window = self._find_window(st, timeout)
        self._save_field(window=st.window)
        if connect:
            self._await_connect(0, timeout, connect)
        else:
            self.wait_for(self.re_in_map if map else RE_MENU, timeout=timeout, from_start=True,
                          what="map load" if map else "main menu")
        self.wait_for(RE_MENU, timeout=60, what="autoexec", from_start=True)
        self._wait(self._rcon_ok, 60, "rcon channel never came up")
        time.sleep(8 if (map or connect) else 2)  # let the MOTD panel render
        return self.status()

    def _save_field(self, **kw) -> None:
        with self._lock():
            st = self._load()
            for k, v in kw.items():
                setattr(st, k, v)
            self._save(st)

    def _find_window(self, st: State, timeout: float) -> str:
        xdo = _which("xdotool")
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._alive(st.game_pid):
                raise HarnessError(f"game exited during boot; tail of {self.game_log}:\n"
                                   + self.tail(self.game_log, 30))
            for q in ([a, b] for a, b in self.p.window_queries):
                r = subprocess.run([xdo, "search", "--onlyvisible", *q], capture_output=True,
                                   text=True, env=dict(os.environ, DISPLAY=st.display))
                ids = r.stdout.split()
                if ids:
                    return ids[-1]
            time.sleep(1)
        raise HarnessError("game window never appeared")

    def stop(self) -> str:
        try:
            st = self._load()
        except HarnessError:
            return "not running"
        if getattr(st, "applaunch", False):
            # hl2_linux belongs to Steam's process tree: signal the pid
            # directly, never its process group
            if st.game_pid and self._alive(st.game_pid):
                try:
                    os.kill(st.game_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            t = time.time()
            while time.time() - t < 8 and self._alive(st.game_pid):
                time.sleep(0.25)
            if self._alive(st.game_pid):
                try:
                    os.kill(st.game_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self.state_file.unlink(missing_ok=True)
            return "stopped"
        for pid in (st.game_pid, st.xvfb_pid):
            if pid and self._alive(pid):
                try:
                    os.killpg(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        t = time.time()
        while time.time() - t < 8 and any(self._alive(p) for p in (st.game_pid, st.xvfb_pid)):
            time.sleep(0.25)
        for pid in (st.game_pid, st.xvfb_pid):
            if pid and self._alive(pid):
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.state_file.unlink(missing_ok=True)
        return "stopped"

    # ------------------------------------------------------------ status/logs
    def status(self) -> dict:
        st = self._load()
        alive = self._alive(st.game_pid)
        log = self.console_log.read_text(errors="replace") if self.console_log.exists() else ""
        mp = re.findall(r"^Map: (\S+)", log, re.M)
        return {
            "tag": st.tag, "alive": alive, "display": st.display, "window": st.window,
            "size": f"{st.width}x{st.height}", "map": mp[-1] if mp else None,
            "server_port": st.rcon_port,
            # what another client should `connect` to when this one hosts
            "join_address": None if st.loopback_only else f"{_lan_ip()}:{st.rcon_port}",
            "uptime_s": round(time.time() - st.started),
            "run_dir": str(self.dir), "console_log": str(self.console_log),
            "latest_screenshot": str(self.shots_dir / "latest.png"),
        }

    @staticmethod
    def tail(path: Path, n: int = 40) -> str:
        try:
            return "\n".join(Path(path).read_text(errors="replace").splitlines()[-n:])
        except OSError:
            return ""

    def _log_size(self) -> int:
        try:
            return self.console_log.stat().st_size
        except OSError:
            return 0

    def _read_from(self, off: int) -> str:
        with open(self.console_log, "rb") as f:
            f.seek(off)
            return f.read().decode(errors="replace")

    def wait_for(self, pattern, timeout: float = 60, what: str = "", from_start: bool = False,
                 offset: int | None = None) -> str:
        """Block until `pattern` (regex) shows up in console.log after `offset`
        (default: now; from_start=True: anywhere). Returns the matching line."""
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        off = 0 if from_start else (self._log_size() if offset is None else offset)
        st = self._load()
        deadline = time.time() + timeout
        while True:
            text = self._read_from(off)
            m = rx.search(text)
            if m:
                line_start = text.rfind("\n", 0, m.start()) + 1
                line_end = text.find("\n", m.end())
                return text[line_start: line_end if line_end >= 0 else None]
            if not self._alive(st.game_pid):
                raise HarnessError(f"game died while waiting for {what or rx.pattern}\n"
                                   + self.tail(self.game_log, 25))
            if time.time() > deadline:
                raise HarnessError(f"timeout ({timeout}s) waiting for {what or rx.pattern}")
            time.sleep(0.3)

    @staticmethod
    def _wait(pred, timeout, msg):
        t = time.time()
        while time.time() - t < timeout:
            if pred():
                return
            time.sleep(0.2)
        raise HarnessError(msg)

    # ------------------------------------------------------------ input
    def _xdo(self, *args: str, check: bool = True) -> str:
        st = self._load()
        r = subprocess.run([_which("xdotool"), *args], capture_output=True, text=True,
                           env=dict(os.environ, DISPLAY=st.display))
        if check and r.returncode != 0:
            raise HarnessError(f"xdotool {' '.join(args)} failed: {r.stderr.strip()}")
        return r.stdout

    def focus(self) -> None:
        st = self._load()
        if st.window:
            self._xdo("windowfocus", "--sync", st.window, check=False)
            if not st.visible:
                # no window manager on Xvfb: make sure the pointer is over us
                self._xdo("mousemove", "--window", st.window, "5", "5", check=False)

    def key(self, *keys: str, hold: float = 0.0) -> None:
        """Press keys (xdotool keysyms, e.g. 'w', 'space', 'Escape', 'ctrl+a').
        hold>0 keeps them down for that many seconds (movement)."""
        self.focus()
        if hold > 0:
            self._xdo("keydown", *keys)
            time.sleep(hold)
            self._xdo("keyup", *keys)
        else:
            self._xdo("key", "--clearmodifiers", *keys)

    def click(self, x: int, y: int, button: int = 1) -> None:
        """Click at window-relative pixel (x, y) - same coords as the screenshot."""
        st = self._load()
        self.focus()
        self._xdo("mousemove", "--window", st.window, str(x), str(y))
        time.sleep(0.15)
        self._xdo("click", str(button))

    def look(self, dx: int, dy: int, steps: int = 10) -> None:
        """Turn the in-game view by relative mouse motion (pixels; sensitivity
        dependent). Split into steps so the engine sees smooth motion."""
        self.focus()
        for i in range(steps):
            sx = dx // steps + (1 if i < dx % steps else 0) if dx >= 0 else -((-dx) // steps + (1 if i < (-dx) % steps else 0))
            sy = dy // steps + (1 if i < dy % steps else 0) if dy >= 0 else -((-dy) // steps + (1 if i < (-dy) % steps else 0))
            self._xdo("mousemove_relative", "--", str(sx), str(sy))
            time.sleep(0.02)

    def type_text(self, text: str) -> None:
        self.focus()
        self._xdo("type", "--delay", "40", "--", text)

    # ------------------------------------------------------------ console
    def _rcon(self, timeout: float = 15):
        # generous: under llvmpipe a frame hitch (map/model load) can stall
        # the client's network pump for seconds
        st = self._load()
        if not st.rcon_port:
            raise HarnessError("session has no rcon port")
        return Rcon("127.0.0.1", st.rcon_port, st.rcon_password, timeout=timeout)

    def _rcon_ok(self) -> bool:
        try:
            with self._rcon(timeout=3) as r:
                r.exec("", timeout=3)
            return True
        except (OSError, RconError, HarnessError):
            return False

    LOST = "[tf2h] output of this command was lost in transit (it DID run); re-run if it was a query"

    def console(self, commands: str | list[str], timeout: float = 15,
                via: str = "auto", retry: int = 0) -> str:
        """Run console lines in the client; return the output they produced.

        via="rcon": the client's own RCON port (-usercon). Works in menus,
          in-game and on remote servers, no X focus needed. Execution is
          reliable; the engine occasionally drops a reply's captured output,
          which is detected and flagged with LOST (or re-run `retry` times -
          only use retry for read-only queries like `status` or cvar reads).
        via="type": write a cfg, open the console with the grave key, type
          `exec tf2h_cmd`. Output is cut from console.log (lossless), but it
          needs keyboard focus and briefly shows the console.
        via="auto": rcon, falling back to type if rcon is unreachable."""
        if isinstance(commands, str):
            commands = commands.splitlines()
        commands = [c.strip() for c in commands if c.strip()]
        st = self._load()
        if not self._alive(st.game_pid):
            raise HarnessError("game is not running")
        if via in ("auto", "rcon"):
            try:
                outs = []
                with self._rcon(timeout=max(timeout, 5)) as r:
                    for c in commands:
                        for attempt in range(retry + 1):
                            text, complete = r.exec(c, timeout=timeout)
                            if complete:
                                break
                        outs.append(text if complete else (text + "\n" + self.LOST).lstrip("\n"))
                return "\n".join(o.rstrip("\n") for o in outs if o.strip()).rstrip()
            except TimeoutError as e:
                # the game is alive but busy; typing into it won't be faster
                raise HarnessError(f"rcon timed out (game busy/hung?): {e}")
            except (OSError, RconError) as e:
                if via == "rcon":
                    raise HarnessError(f"rcon failed: {e}")
        return self._console_typed(commands, timeout)

    def _console_typed(self, commands: list[str], timeout: float) -> str:
        with self._lock():
            st = self._load()
            st.seq += 1
            self._save(st)
            begin, end = f"TF2H_BEGIN_{st.seq}", f"TF2H_END_{st.seq}"
            # opening the console in-game also raises the main menu; drop both
            # (gameui_hide is a no-op when no level is loaded)
            body = [f'echo "{begin}"', *commands, f'echo "{end}"', "hideconsole", "gameui_hide"]
            (self.cfg_dir / f"{CMD_CFG}.cfg").write_text("\n".join(body) + "\n")
            off = self._log_size()
            for attempt in range(2):
                self.focus()
                self._xdo("key", "--clearmodifiers", "grave")
                time.sleep(0.5)
                self._xdo("type", "--delay", "30", "--", f"exec {CMD_CFG}")
                self._xdo("key", "Return")
                try:
                    self.wait_for(re.escape(end), timeout=5 if attempt == 0 else timeout,
                                  offset=off, what="command echo")
                    break   # the cfg's trailing `hideconsole` closed it
                except HarnessError as e:
                    if "died" in str(e) or attempt == 1:
                        raise
                    # the console was probably already open and we just closed it
            text = self._read_from(off)
            b = text.find(begin)
            e = text.find(end, b)
            chunk = text[b + len(begin): e] if b >= 0 and e >= 0 else text
            return "\n".join(l for l in chunk.splitlines()
                             if l.strip() and not l.startswith(("TF2H_", "] exec")))

    def _act(self, commands: list[str], timeout: float = 15) -> str:
        """console() for actions: output is informational, drop LOST notes."""
        out = self.console(commands, timeout=timeout)
        return "\n".join(l for l in out.splitlines() if l != self.LOST)

    # ------------------------------------------------------------ high level
    def add_map(self, bsp: str | Path) -> str:
        """Make a .bsp available to the game (copied into the run's custom dir)."""
        p = Path(bsp).expanduser().resolve()
        if p.suffix != ".bsp" or not p.exists():
            raise HarnessError(f"not a .bsp file: {p}")
        self.maps_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, self.maps_dir / p.name)
        nav = p.with_suffix(".nav")
        if nav.exists():
            shutil.copy2(nav, self.maps_dir / nav.name)
        return p.stem

    def load_map(self, map_name: str, timeout: float = 240) -> str:
        """Change level (host a listen server). Accepts a stock map name or a
        path to a custom .bsp."""
        if map_name.endswith(".bsp") or "/" in map_name:
            map_name = self.add_map(map_name)
        off = self._log_size()
        self._act([f"map {map_name}"], timeout=10)
        try:
            self.wait_for(self.re_in_map, timeout=timeout, offset=off, what=f"map {map_name}")
        except HarnessError:
            raise HarnessError(f"map {map_name} did not load:\n" + self._read_from(off)[-1500:])
        time.sleep(3)
        return f"loaded {map_name}"

    def connect(self, address: str, password: str | None = None, timeout: float = 240) -> str:
        cmds = []
        if password:
            cmds.append(f'password "{password}"')
        cmds.append(f"connect {address}")
        off = self._log_size()
        self._act(cmds, timeout=10)
        return self._await_connect(off, timeout, address)

    def _await_connect(self, off: int, timeout: float, address: str) -> str:
        st = self._load()
        deadline = time.time() + timeout
        while time.time() < deadline:
            text = self._read_from(off)
            if self.re_in_map.search(text):
                time.sleep(3)
                m = re.findall(r"^Map: (\S+)", text, re.M)
                return f"connected to {address}" + (f" (map {m[-1]})" if m else "")
            bad = RE_CONNECT_FAIL.search(text)
            if bad:
                line = text[text.rfind("\n", 0, bad.start()) + 1:].splitlines()[0]
                hint = (" (127.0.0.1 is the engine's internal loopback - use the host's "
                        "LAN IP (see `tf2h status` join_address))") if "127.0.0.1" in address else ""
                raise HarnessError(f"connect failed: {line.strip()}{hint}")
            if not self._alive(st.game_pid):
                raise HarnessError("game died while connecting\n" + self.tail(self.game_log, 20))
            time.sleep(0.5)
        raise HarnessError(f"timeout connecting to {address}")

    def join_team(self, team: str) -> str:
        t = TEAMS.get(team.lower())
        if not t:
            raise HarnessError(f"unknown team {team!r}; use red/blue/auto/spectate")
        # MOTD ("info") and team menu go away; the server then opens the class
        # menu for the new team, which join_class closes.
        out = self._act(["hidepanel info", "hidepanel mapinfo", "jointeam " + t,
                            "hidepanel team"])
        return out or f"jointeam {t} sent"

    def join_class(self, cls: str, close_menus: bool = True) -> str:
        c = cls.lower()
        c = CLASS_ALIASES.get(c, c)
        if c not in CLASSES and c != "random":
            raise HarnessError(f"unknown class {cls!r}; one of {', '.join(CLASSES)}")
        out = self._act(["joinclass " + c])
        if close_menus:
            time.sleep(0.5)       # the server may (re)open the class panel
            self.close_menus()
        return out or f"joinclass {c} sent"

    def join(self, team: str, cls: str) -> str:
        a = self.join_team(team)
        time.sleep(1.0)
        b = self.join_class(cls)
        return f"{a}\n{b}"

    def close_menus(self) -> str:
        """Hide every in-game VGUI panel (MOTD, team/class menus, scoreboard)
        and the main-menu overlay so the screenshot shows the game view."""
        return self._act([f"hidepanel {p}" for p in
                             ("info", "mapinfo", "team", "class_red", "class_blue", "scores")]
                            + ["gameui_hide"])

    def open_menu(self, name: str) -> str:
        """showpanel: info, team, class_red, class_blue, scores, mapinfo..."""
        return self._act([f"showpanel {name}"])

    # ------------------------------------------------------------ screenshots
    def screenshot(self, path: str | Path | None = None, scale: float | None = None,
                   fmt: str = "png") -> Path:
        """Capture the game window. Format follows the path's extension (or
        `fmt`: png | jpg). Returns the file path; also kept as latest.<ext>."""
        st = self._load()
        if path is None:
            stamp = f"{time.strftime('%H%M%S')}_{int(time.time()*1000)%1000:03d}"
            path = self.shots_dir / f"shot_{stamp}.{fmt}"
        path = Path(path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        target = st.window if (st.visible and st.window) else "root"
        cmd = [_which("import"), "-display", st.display, "-window", target]
        if scale:
            cmd += ["-resize", f"{int(scale*100)}%"]
        if path.suffix.lower() in (".jpg", ".jpeg"):
            cmd += ["-quality", "85"]
        cmd.append(str(path))
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not path.exists():
            raise HarnessError(f"screenshot failed: {r.stderr.strip()}")
        latest = self.shots_dir / f"latest{path.suffix}"
        if path != latest:
            shutil.copy2(path, latest)
        return path
