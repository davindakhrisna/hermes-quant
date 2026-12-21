{
  description = "hermes-quant dev shell: MT5 engine, Go control plane, Python brain, Hermes agent";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";
  };

  outputs = {
    self,
    nixpkgs,
  }: let
    systems = [
      "x86_64-linux"
      "aarch64-linux"
    ];
    forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
  in {
    devShells = forAllSystems (pkgs: {
      default = pkgs.mkShell {
        packages = with pkgs; [
          # Go control plane: gateway, risk, scheduler, recorder, API.
          go
          gopls
          gotools
          golangci-lint
          delve

          # Python brain: runner, backtest, evaluator, self-improvement, news.
          python3
          uv
          ruff

          # Data plane.
          postgresql

          # The whole system is one compose stack.
          docker-client
          docker-compose

          # Hermes UI work (PnL panel, tools).
          nodejs_22
          pnpm
          biome
          playwright-driver

          # engine/ and scripts/ are shell.
          shellcheck
          shfmt
          gnumake

          # Nix hygiene.
          alejandra
          statix
          deadnix

          # Daily tools; ffmpeg provides ffplay for the handback bell.
          git
          curl
          openssl
          jq
          yq-go
          ffmpeg
        ];

        shellHook = ''
          echo hermes-quant dev shell
          echo   go      $(go version 2>/dev/null | cut -d' ' -f3-4)
          echo   python  $(python3 --version 2>/dev/null)
          echo   uv      $(uv --version 2>/dev/null)
          echo   node    $(node --version 2>/dev/null)
          echo   docker  $(docker --version 2>/dev/null | cut -d, -f1)
          echo
          echo   docker compose up -d --build
          echo '  cd src/core && go test ./...'
          echo '  cd src/brain && python -m unittest discover -s tests -t .'
        '';
      };
    });
  };
}
