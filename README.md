# ca-statutes

Local California statute lookup built from the Legislature's public leginfo data (PUBINFO zips). It has two front ends over one cache:

- `ca` - a click-based command line tool
- `ca-mcp` - an MCP server over stdio, so an AI client can look up statutes

Both are provided by the Nix flake. For research only. It is not legal advice, and the text should be confirmed against the official site before you rely on it.

## How it works

1. `ca` downloads `pubinfo_<year>.zip` from `downloads.leginfo.legislature.ca.gov` into `~/.cache/pubinfo/`.
2. If the local zip was checked less than 7 days ago, it is reused. Older zips get a conditional request, so an unchanged file is not downloaded again.
3. The law tables (`LAW_SECTION_TBL.dat` plus the `.lob` text files) are read straight from the zip and converted to `laws.json`.
4. All queries and rendering come from `laws.json`. It is rebuilt only when the zip changes.

Downloads are resumable and rate-limit aware: the delay between requests is learned, saved in `state.json`, raised on 429/503/403 or a bot-challenge page, and lowered slowly after successes. `Retry-After` is honored.

## Install

Nix is the only supported install path. The flake provides Python, `click`, and `mcp`, and puts `ca` and `ca-mcp` on your PATH.

```bash
git add flake.nix ca.py ca_mcp.py    # flakes only see git-tracked files
nix develop                          # dev shell: `ca` and `ca-mcp` run the files in this folder
```

Other ways to run it:

```bash
nix run . -- query CIV:789.3     # run the CLI once
nix run .#mcp                    # run the MCP server once
nix profile install .            # install `ca` and `ca-mcp` permanently
nix profile upgrade '.*'         # pick up code changes after editing
```

In the dev shell, edits to `ca.py` and `ca_mcp.py` take effect immediately. An installed copy is frozen in the Nix store, so upgrade it after changing the code.

## CLI usage

```bash
ca fetch                          # refresh zip only if stale, rebuild cache
ca fetch --all                    # also export every code to ~/.cache/pubinfo/codes/
ca query CIV:789.3 CCP:1161       # single sections
ca query CIV:1940-1954.06         # range within one code (inclusive)
ca query CIV:789.3 -o notes.md    # write markdown instead of printing
ca query -f queries.json          # run a template
ca query CIV:789.3 -s my.json     # save the queries as a template
ca template queries.json          # write an example template
ca info                           # cache age and learned rate-limit delay
ca -v --log-file ca.log query ... # debug logging
```

Useful options: `--year` (session zip; defaults to the current session), `--max-age-days` (default 7), `--force`, `--rebuild`, `--active-only`, `--format md|json`.

### Template format

```json
{
  "name": "eviction-research",
  "output": "notes.md",
  "format": "md",
  "queries": [
    "CIV:789.3",
    "CCP:1161",
    {"code": "CIV", "sections": ["1940.2"], "ranges": ["1940-1954"]}
  ]
}
```

A bare JSON list of query strings also works.

### Environment variables

- `CA_CACHE_DIR` - cache location (default `~/.cache/pubinfo`)
- `CA_BASE_URL` - download host, mostly useful for testing
- `CA_HOME` - in the dev shell, the folder the `ca` and `ca-mcp` wrappers run from (set automatically)

## MCP server

`ca-mcp` speaks MCP over stdio. stdout carries the protocol; logs go to stderr.

Tools:

| Tool | Purpose |
|---|---|
| `lookup_statutes(queries, active_only)` | Statute text for `CODE:SECTION` or `CODE:START-END` queries, as markdown |
| `list_codes()` | Code abbreviations with section counts |
| `list_sections(code, limit)` | Section numbers in a code, in order |
| `cache_status()` | Cache directory, check times, learned delay |
| `refresh_cache(force)` | Re-check the zip and rebuild; can take minutes |

Run `ca fetch` once before first use. The first download can be large, and an MCP client may time out waiting for it.

### Client configuration

If installed with `nix profile install .`:

```json
{
  "mcpServers": {
    "ca-statutes": { "command": "ca-mcp" }
  }
}
```

Without installing:

```json
{
  "mcpServers": {
    "ca-statutes": {
      "command": "nix",
      "args": ["run", "/path/to/ca-statutes#mcp"]
    }
  }
}
```

## Known limits

- Column positions in `LAW_SECTION_TBL.dat` (code, section, effective date, active flag) are assumed from the PUBINFO layout. If effective dates or flags look wrong, check against the real file with `-v`.
- Range ordering compares section numbers as decimals. Sections such as 1947.9 and 1947.10 may sort incorrectly.
- Ranges stay within one code.
- The statute text may include several versions of one section. Check effective dates.
- Mirrors and local copies can lag behind amendments; confirm anything important on the official leginfo site.
- The `mcp` Python package must exist in your nixpkgs revision. If the build fails on it, update the `nixpkgs` input in `flake.nix`.
- Be polite to the source: the tool throttles itself, but avoid forcing repeated large downloads.

## Development

```bash
nix develop
ca --help
ca -v fetch
```

Layout: `ca.py` (cache, queries, CLI), `ca_mcp.py` (MCP server), `flake.nix`.
