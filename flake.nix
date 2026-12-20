{
  description = "California statute lookup: CLI + MCP stdio server";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forAllSystems = f:
        nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      mkPython = pkgs: pkgs.python3.withPackages (ps: [ ps.click ps.mcp ]);

      # installed (read-only) copy: used by `nix run` / `nix profile install`
      mkPackage = pkgs:
        let
          python = mkPython pkgs;
          srcDir = pkgs.runCommand "ca-statutes-src" { } ''
            mkdir -p $out
            cp ${./ca.py} $out/ca.py
            cp ${./ca_mcp.py} $out/ca_mcp.py
          '';
        in
        pkgs.symlinkJoin {
          name = "ca-statutes";
          paths = [
            (pkgs.writeShellScriptBin "ca" ''exec ${python}/bin/python ${srcDir}/ca.py "$@"'')
            (pkgs.writeShellScriptBin "ca-mcp" ''exec ${python}/bin/python ${srcDir}/ca_mcp.py "$@"'')
          ];
        };
    in
    {
      packages = forAllSystems (pkgs: { default = mkPackage pkgs; });

      apps = forAllSystems (pkgs:
        let pkg = self.packages.${pkgs.system}.default; in {
          default = { type = "app"; program = "${pkg}/bin/ca"; };
          mcp = { type = "app"; program = "${pkg}/bin/ca-mcp"; };
        });

      # dev shell: `ca` and `ca-mcp` run the files in your working directory,
      # so edits take effect immediately
      devShells = forAllSystems (pkgs:
        let python = mkPython pkgs; in {
          default = pkgs.mkShell {
            packages = [
              python
              (pkgs.writeShellScriptBin "ca" ''exec ${python}/bin/python "''${CA_HOME:-$PWD}/ca.py" "$@"'')
              (pkgs.writeShellScriptBin "ca-mcp" ''exec ${python}/bin/python "''${CA_HOME:-$PWD}/ca_mcp.py" "$@"'')
            ];
            shellHook = ''
              export CA_HOME="$PWD"
              echo "ca-statutes dev shell: ca, ca-mcp ready (running from $CA_HOME)"
            '';
          };
        });
    };
}
