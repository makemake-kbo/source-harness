"""Game profiles: one Session class, several Source-1 games.

TF2H_GAME selects the profile (default "tf2"). Each profile carries the
per-game facts the harness needs: binary name, -game dir, Steam appid,
where console.log lands, how to find the X11 window, whether the renderer
is Vulkan/DXVK (TF2 64-bit) or plain OpenGL (L4D2 32-bit), and how custom
maps are staged (TF2: tf/custom auto-search path; L4D2: direct file binds).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class GameProfile:
    name: str
    appid: str
    exe: str                      # binary inside the install root
    game_dir: str                 # -game <dir>, also the content tree
    install_dir: str              # steamapps/common/<dir>
    bin_dirs: tuple[str, ...]     # LD_LIBRARY_PATH entries inside the root
    window_queries: tuple[tuple[str, str], ...]   # xdotool search pairs
    uses_vk: bool                 # renderer=cpu needs a Vulkan ICD (TF2 only)
    maps_via_custom: bool         # TF2: tf/custom/<tag>/maps auto-searched
    re_in_map: str                # console.log signal for "in a level"
    re_in_map: str                # console.log signal for "in a level"
    listenserver_cfg: tuple[str, ...]
    root_env: str                 # env var overriding install autodetect
    libs_env: str = "TF2H_GAME_LIBS"
    # files bound empty when booted without steam (see L4D2 note below)
    mask_when_nosteam: tuple[str, ...] = ()
    # HOME-relative dirs hidden (empty-dir bind) when booted without steam:
    # without this steam_api.so still finds the real steamclient and its IPC
    # fails for apps the running Steam doesn't own -> boot assert
    hide_when_nosteam: tuple[str, ...] = ()



TF2 = GameProfile(
    name="tf2", appid="440", exe="tf_linux64", game_dir="tf",
    install_dir="Team Fortress 2", bin_dirs=("bin/linux64", "bin"),
    window_queries=(("--class", "tf_linux64"), ("--name", "Team Fortress"),
                    ("--classname", "tf_linux64")),
    uses_vk=True, maps_via_custom=True,
    re_in_map=r"Redownloading all lightmaps|Client reached server_spawn",
    listenserver_cfg=("sv_cheats 1", "sv_pure 0", "sv_allow_wait_command 1",
                      "sv_allowdownload 1", "mp_tournament 0",
                      "mp_waitingforplayers_cancel 1", "mp_idledealmethod 0"),
    root_env="TF2_ROOT",
)

L4D2 = GameProfile(
    name="l4d2", appid="550", exe="hl2_linux", game_dir="left4dead2",
    install_dir="Left 4 Dead 2", bin_dirs=("bin",),
    window_queries=(("--class", "hl2_linux"), ("--name", "Left 4 Dead"),
                    ("--classname", "hl2_linux"), ("--class", "steam_app_550")),
    uses_vk=False, maps_via_custom=False,
    # refined after the first live boot; server_spawn is engine-common
    re_in_map=r"Client reached server_spawn|Redownloading all lightmaps|"
              r"^Loading game\.\.\.|CMissionSystem",
    listenserver_cfg=("sv_cheats 1", "sv_pure 0", "sv_allowdownload 1",
                      "sv_lan 1", "sb_all_bot_game 1", "allow_all_bot_survivor_team 1"),
    root_env="L4D2_ROOT",
    libs_env="TF2H_GAME_LIBS32",
    # files bound empty when booted without steam (their presence alone
    # switches the launcher into steamclient-IPC mode, which a Steam that
    # doesn't own the app will refuse -> strtools NULL assert at boot)
    mask_when_nosteam=("bin/steam_appid.txt",),
    hide_when_nosteam=(".local/share/Steam/linux32", ".local/share/Steam/linux64"),
)

PROFILES = {p.name: p for p in (TF2, L4D2)}


def active_profile() -> GameProfile:
    name = os.environ.get("TF2H_GAME", "tf2").lower()
    if name not in PROFILES:
        raise KeyError(f"unknown TF2H_GAME {name!r}; one of {sorted(PROFILES)}")
    return PROFILES[name]


def find_game_root(p: GameProfile) -> Path:
    env = os.environ.get(p.root_env) or os.environ.get("TF2H_GAME_ROOT")
    if env:
        path = Path(env).expanduser()
        if not (path / p.exe).exists():
            raise FileNotFoundError(f"{p.root_env}={path} has no {p.exe}")
        return path
    steam = Path.home() / ".local/share/Steam"
    libs = [steam]
    vdf = steam / "steamapps/libraryfolders.vdf"
    if vdf.exists():
        libs += [Path(m) for m in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text())]
    # libraries not registered in the main vdf (external drives): any
    # */SteamLibrary layout under /mnt or /media counts
    for pat in ("/mnt/*/SteamLibrary", "/media/*/SteamLibrary", "/run/media/*/*/SteamLibrary"):
        libs += [p for p in sorted(Path("/").glob(pat.lstrip("/"))) if p.is_dir()]
    for lib in libs:
        path = lib / "steamapps/common" / p.install_dir
        if (path / p.exe).exists():
            return path
    raise FileNotFoundError(f"{p.install_dir} install not found; set {p.root_env}")
