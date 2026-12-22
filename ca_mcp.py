"""ca_mcp.py - MCP stdio server exposing the local California statute cache.

stdout is reserved for the MCP protocol; all logging goes to stderr.
"""
import json
import logging
import sys

try:
    from mcp.server.mcpserver import MCPServer as FastMCP  # mcp 2.x
except ModuleNotFoundError:
    from mcp.server.fastmcp import FastMCP  # mcp 1.x

import ca

logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                    format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

mcp = FastMCP("ca-statutes")
MAX_AGE_DAYS = 7


def _laws():
    try:
        return ca.load_laws(ca.default_year(), MAX_AGE_DAYS)
    except Exception as e:  # surface as a clean tool error
        raise ValueError(f"could not load statute cache: {e}") from e


@mcp.tool()
def lookup_statutes(queries: list[str], active_only: bool = False) -> str:
    """Look up California statute text from the local cache.

    Each query is "CODE:SECTION" (e.g. "CIV:789.3") or "CODE:START-END"
    for a range within one code (e.g. "CIV:1940-1954"). Codes are the
    leginfo abbreviations: CIV, CCP, PEN, GOV, BPC, and so on.
    Set active_only to drop versions not flagged active.
    Returns markdown. Text is for research, not legal advice.
    """
    laws = _laws()
    results = []
    for q in queries:
        try:
            results += ca.run_query(laws, q, active_only)
        except Exception as e:
            raise ValueError(f"bad query '{q}': {e}") from e
    if not results:
        return "No matching sections found."
    return ca.render_md(results)


@mcp.tool()
def list_codes() -> str:
    """List the code abbreviations in the cache with section counts (JSON)."""
    laws = _laws()
    return json.dumps({c: len(s) for c, s in sorted(laws.items())}, indent=2)


@mcp.tool()
def list_sections(code: str, limit: int = 200) -> str:
    """List section numbers in a code, in order (JSON array, capped by limit)."""
    laws = _laws()
    secs = laws.get(code.upper())
    if secs is None:
        raise ValueError(f"unknown code '{code}'")
    order = sorted(secs, key=lambda s: ca.sec_key(s) or (10**9, 0, s))
    return json.dumps(order[:limit])


@mcp.tool()
def cache_status() -> str:
    """Show cache directory, zip check times, and the learned rate-limit delay."""
    return json.dumps({"cache_dir": str(ca.CACHE), "state": ca.load_state(),
                       "laws_json_present": ca.JSON_CACHE.exists()}, indent=2, default=str)


@mcp.tool()
def refresh_cache(force: bool = False) -> str:
    """Re-check the leginfo zip (downloads only if the local copy is over 7 days old,
    or always when force=True) and rebuild the cache. Can take several minutes."""
    try:
        laws = ca.load_laws(ca.default_year(), MAX_AGE_DAYS, force=force)
    except Exception as e:
        raise ValueError(f"refresh failed: {e}") from e
    return f"Cache ready: {len(laws)} codes, {sum(len(v) for v in laws.values())} sections."


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
