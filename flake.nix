{
  description = "tf2h - drive a sandboxed Team Fortress 2 client from an agent";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; config.allowUnfree = true; };

      # engine.so wants libcurl-gnutls.so.4 with CURL_GNUTLS_3 symbols.
      curlshim = pkgs.stdenv.mkDerivation {
        pname = "tf2-curlshim";
        version = "1";
        src = ./shim;
        dontConfigure = true;
        buildPhase = ''
          $CC -O2 -shared -fPIC -o libcurl-gnutls.so.4 curlshim.c -ldl \
            -Wl,--version-script=curlshim.map
        '';
        installPhase = "install -Dm755 libcurl-gnutls.so.4 $out/lib/libcurl-gnutls.so.4";
      };

      # Libraries the game needs that the steam-run FHS env lacks.
      # (openal is 32-bit: L4D2's linux build is i386.)
      gameLibPath = pkgs.lib.makeLibraryPath [
        curlshim
        pkgs.curl
        pkgs.sdl2-compat
        pkgs.bzip2
        pkgs.pkgsi686Linux.openal
      ];

      # 32-bit-only game libs (L4D2): libpng12 left nixpkgs (removed 1.2
      # ABI); the i386 copy comes from Valve's scout runtime via ./libs32.
      gameLibPath32 = pkgs.lib.makeLibraryPath [
        "${./libs32}"
        pkgs.pkgsi686Linux.openal
        pkgs.pkgsi686Linux.bzip2
        pkgs.pkgsi686Linux.fontconfig
      ];

      hostTools = [
        pkgs.xvfb            # private X server (Xvfb)
        pkgs.xdotool         # keyboard/mouse injection
        pkgs.imagemagick     # `import` screenshots
        pkgs.xset            # X readiness probe
        pkgs.bubblewrap      # per-instance cfg/custom overlays
        pkgs.steam-run       # FHS env the game binary needs on NixOS
        pkgs.gdb             # optional: PROBE_SCRIPT
      ];
    in {
      packages.${system} = {
        inherit curlshim;
        default = curlshim;
      };

      devShells.${system}.default = pkgs.mkShell {
        packages = hostTools ++ [ pkgs.uv pkgs.python312 ];
        TF2H_GAME_LIBS = gameLibPath;
        TF2H_GAME_LIBS32 = gameLibPath32;
        # DXVK must not pick the real GPU when presenting into Xvfb (no DRI3):
        # renderer=cpu pins Vulkan to lavapipe.
        TF2H_VK_ICD_CPU = "${pkgs.mesa}/share/vulkan/icd.d/lvp_icd.x86_64.json";
        UV_PYTHON = "${pkgs.python312}/bin/python3";
        UV_PYTHON_DOWNLOADS = "never";
        shellHook = ''
          echo "tf2h dev shell: run 'uv run tf2h --help'" >&2   # stderr: keeps MCP stdio clean
        '';
      };
    };
}
