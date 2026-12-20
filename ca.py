#!/usr/bin/env python3
"""ca.py - local California statute lookup built from leginfo PUBINFO zips."""
import json, logging, os, re, sys, time, urllib.error, urllib.request, zipfile
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path

import click

BASE_URL = os.environ.get("CA_BASE_URL", "https://downloads.leginfo.legislature.ca.gov").rstrip("/")
CACHE = Path(os.environ.get("CA_CACHE_DIR", Path.home() / ".cache" / "pubinfo"))
STATE_FILE = CACHE / "state.json"
JSON_CACHE = CACHE / "laws.json"
LOB_RE = re.compile(r"LAW_SECTION_TBL_\d+\.lob")
UA = "ca.py-statute-lookup/1.0 (personal use; polite client)"
log = logging.getLogger("ca")


# ---------- state, throttle ----------
def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(st):
    CACHE.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, indent=2))


class Throttle:
    """Adaptive politeness: learned delay between requests, persisted across runs.
    Success -> shrink delay slowly. 429/503/challenge -> grow fast and honor Retry-After."""
    MIN, MAX = 0.5, 300.0

    def __init__(self, st):
        self.st, self.last = st, 0.0
        self.delay = float(st.get("rate_delay", 1.0))

    def wait(self):
        gap = self.last + self.delay - time.monotonic()
        if gap > 0:
            log.debug("throttle: sleeping %.1fs (learned delay %.1fs)", gap, self.delay)
            time.sleep(gap)
        self.last = time.monotonic()

    def ok(self):
        self.delay = max(self.MIN, self.delay * 0.8)
        self.st["rate_delay"] = self.delay

    def backoff(self, retry_after=None):
        new = max(self.delay * 2, retry_after or 0, 2.0)
        self.delay = min(self.MAX, new)
        self.st["rate_delay"] = self.delay
        log.warning("rate limit signal: learned delay raised to %.1fs", self.delay)
        return self.delay


def default_year():
    t = date.today()
    y = t.year if t.year % 2 else t.year - 1
    if t.year % 2 == 0 and (t.month, t.day) >= (12, 7):
        y = t.year + 1
    return y


# ---------- download ----------
def http_fetch(url, dest, st, throttle, if_modified_since=None, retries=5):
    """Download url to dest (resumable). Returns 'downloaded' or 'not-modified'."""
    part = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        throttle.wait()
        headers = {"User-Agent": UA}
        resume = part.stat().st_size if part.exists() else 0
        if resume:
            headers["Range"] = f"bytes={resume}-"
        elif if_modified_since:
            headers["If-Modified-Since"] = time.strftime(
                "%a, %d %b %Y %H:%M:%S GMT", time.gmtime(if_modified_since))
        log.info("GET %s (attempt %d/%d%s)", url, attempt, retries, f", resuming at {resume}" if resume else "")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                ctype = r.headers.get("Content-Type", "")
                if "text/html" in ctype:
                    log.warning("got HTML instead of a zip (bot challenge?) - backing off")
                    throttle.backoff()
                    time.sleep(throttle.delay)
                    continue
                mode = "ab" if (resume and r.status == 206) else "wb"
                total = r.headers.get("Content-Length")
                got, t0, lastlog = 0, time.monotonic(), 0
                with open(part, mode) as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        got += len(chunk)
                        if time.monotonic() - lastlog > 5:
                            lastlog = time.monotonic()
                            log.info("  ...%.0f MB (%.1f MB/s)", (resume + got) / 1e6, got / 1e6 / max(1e-6, lastlog - t0))
                part.rename(dest)
                throttle.ok()
                log.info("saved %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
                return "downloaded"
        except urllib.error.HTTPError as e:
            if e.code == 304:
                throttle.ok()
                log.info("server says not modified (304)")
                return "not-modified"
            if e.code == 416 and part.exists():
                part.rename(dest)
                return "downloaded"
            if e.code in (403, 429, 503):
                ra = e.headers.get("Retry-After")
                ra = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
                log.warning("HTTP %s from server (Retry-After=%s)", e.code, ra)
                time.sleep(throttle.backoff(ra))
                continue
            raise click.ClickException(f"HTTP {e.code} for {url}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            log.warning("network error: %s", e)
            time.sleep(throttle.backoff())
    raise click.ClickException(f"gave up on {url} after {retries} attempts")


def ensure_zip(year, max_age_days, force):
    CACHE.mkdir(parents=True, exist_ok=True)
    st = load_state()
    zp = CACHE / f"pubinfo_{year}.zip"
    key = f"zip_{year}_checked_at"
    age = (time.time() - st[key]) / 86400 if key in st else None
    if zp.exists() and not force and age is not None and age < max_age_days:
        log.info("local zip %s is %.1f days old (< %d) - using it", zp.name, age, max_age_days)
        return zp
    if zp.exists() and not force:
        log.info("local zip %s is %s days old - checking for a fresh copy",
                 zp.name, f"{age:.1f}" if age is not None else "unknown")
    th = Throttle(st)
    result = http_fetch(f"{BASE_URL}/{zp.name}", zp, st, th,
                        if_modified_since=zp.stat().st_mtime if zp.exists() and not force else None)
    st[key] = time.time()
    if result == "downloaded":
        st[f"zip_{year}_downloaded_at"] = time.time()
    save_state(st)
    return zp


# ---------- build JSON cache ----------
def clean(s):
    return s.replace("`", "").strip()


def xml_to_text(x):
    x = re.sub(r"<[^>]+>", " ", x)
    x = x.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"[ \t]+", " ", re.sub(r"\s*\n\s*", "\n", x)).strip()


def build_cache(zp, year):
    log.info("building JSON cache from %s (reading the zip directly, no extraction)", zp.name)
    laws, rows, nolob, missing = {}, 0, 0, 0
    with zipfile.ZipFile(zp) as z:
        names = {Path(n).name: n for n in z.namelist()}
        if "LAW_SECTION_TBL.dat" not in names:
            raise click.ClickException(f"{zp.name} has no LAW_SECTION_TBL.dat; try --year with another session")
        with z.open(names["LAW_SECTION_TBL.dat"]) as raw:
            for bline in raw:
                rows += 1
                line = bline.decode("utf-8", "replace").rstrip("\n")
                p = line.split("\t")
                if len(p) < 3:
                    continue
                code, sec = clean(p[1]).upper(), clean(p[2]).rstrip(".")
                m = LOB_RE.search(line)
                if not m:
                    nolob += 1
                    log.debug("row %d (%s %s): no lob reference", rows, code, sec)
                    continue
                if m.group(0) not in names:
                    missing += 1
                    log.debug("row %d: %s not in zip", rows, m.group(0))
                    continue
                text = xml_to_text(z.read(names[m.group(0)]).decode("utf-8", "replace"))
                laws.setdefault(code, {}).setdefault(sec, []).append({
                    "effective": clean(p[6]) if len(p) > 6 else "",
                    "active": clean(p[15]) if len(p) > 15 else "",
                    "source": m.group(0), "text": text})
                if rows % 20000 == 0:
                    log.info("  processed %d rows", rows)
    JSON_CACHE.write_text(json.dumps({"year": year, "built_at": time.time(), "laws": laws}))
    st = load_state()
    st["built_from"] = {"year": year, "zip_mtime": zp.stat().st_mtime}
    save_state(st)
    log.info("cache written: %d rows, %d codes (%d no lob ref, %d lob missing)", rows, len(laws), nolob, missing)
    return laws


def load_laws(year, max_age_days, force=False, rebuild=False):
    zp = ensure_zip(year, max_age_days, force)
    st = load_state()
    stale = (rebuild or force or not JSON_CACHE.exists()
             or st.get("built_from") != {"year": year, "zip_mtime": zp.stat().st_mtime})
    if stale:
        return build_cache(zp, year)
    log.info("JSON cache is current for %s - loading", zp.name)
    return json.loads(JSON_CACHE.read_text())["laws"]


# ---------- queries ----------
def sec_key(s):
    m = re.match(r"^(\d+)(?:\.(\d+))?(.*)$", s)
    if not m:
        return None
    whole, frac, tail = m.groups()
    return (int(whole), Fraction(int("0" + (frac or "")), 10 ** len(frac or "")), tail)


def parse_query(q):
    code, _, rest = q.partition(":")
    code, rest = code.strip().upper(), rest.strip().rstrip(".")
    if not rest:
        raise click.BadParameter(f"'{q}': use CODE:SECTION or CODE:START-END")
    if "-" in rest:
        a, b = [x.strip().rstrip(".") for x in rest.split("-", 1)]
        return code, a, b
    return code, rest, None


def normalize_template(data):
    """Template -> (meta, [query strings]). Accepts a bare list or an object."""
    meta = {} if isinstance(data, list) else {k: v for k, v in data.items() if k != "queries"}
    items = data if isinstance(data, list) else data.get("queries", [])
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, dict) and "code" in it:
            c = it["code"]
            out += [f"{c}:{s}" for s in it.get("sections", [])]
            out += [f"{c}:{r}" for r in it.get("ranges", [])]
        else:
            raise click.ClickException(f"unrecognized template entry: {it!r}")
    return meta, out


def run_query(laws, q, active_only):
    code, a, b = parse_query(q)
    secs = laws.get(code)
    if secs is None:
        log.warning("%s: unknown code '%s' (have: %s)", q, code, ", ".join(sorted(laws)))
        return []
    if b is None:
        hits = [(a, secs[a])] if a in secs else []
    else:
        ka, kb = sec_key(a), sec_key(b)
        if ka is None or kb is None:
            raise click.BadParameter(f"bad range in '{q}'")
        hits = sorted(((s, v) for s, v in secs.items() if (k := sec_key(s)) is not None and ka <= k <= kb),
                      key=lambda t: sec_key(t[0]))
    res = []
    for s, v in hits:
        if active_only and any(x["active"] == "Y" for x in v):
            v = [x for x in v if x["active"] == "Y"]
        res.append((code, s, v))
    log.info("%s -> %d section(s)", q, len(res))
    return res


def render_md(results):
    out = []
    for code, sec, versions in results:
        out.append(f"## {code} §{sec}\n")
        for v in versions:
            meta = ", ".join(x for x in (f"effective {v['effective']}" if v["effective"] else "",
                                         f"active={v['active']}" if v["active"] else "", v["source"]) if x)
            out.append(f"_{meta}_\n\n{v['text']}\n")
    return "\n".join(out)


def render_json(results):
    return json.dumps([{"code": c, "section": s, "versions": v} for c, s, v in results], indent=2)


# ---------- CLI ----------
@click.group()
@click.option("-v", "--verbose", is_flag=True, help="Debug logging.")
@click.option("--log-file", type=click.Path(), help="Also write logs to this file.")
def cli(verbose, log_file):
    """California statute lookup from local leginfo PUBINFO data."""
    handlers = [logging.StreamHandler(sys.stderr)]
    if log_file:
        handlers.append(logging.FileHandler(log_file))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")


year_opt = click.option("--year", type=int, default=default_year, show_default="auto (current session)",
                        help="PUBINFO session zip to use.")
age_opt = click.option("--max-age-days", type=int, default=7, show_default=True,
                       help="Only check for a fresh zip when the local one is older than this.")


@cli.command()
@click.argument("queries", nargs=-1)
@click.option("-f", "--file", "tmpl", type=click.Path(exists=True, dir_okay=False),
              help="JSON template of queries to run.")
@click.option("-o", "--output", type=click.Path(), help="Write results here instead of the terminal.")
@click.option("--format", "fmt", type=click.Choice(["md", "json"]), default=None, help="Output format.")
@click.option("--active-only", is_flag=True, help="Drop versions not flagged active (when an active one exists).")
@click.option("-s", "--save-template", type=click.Path(), help="Save these queries as a reusable JSON template.")
@click.option("--rebuild", is_flag=True, help="Rebuild the JSON cache.")
@year_opt
@age_opt
def query(queries, tmpl, output, fmt, active_only, save_template, rebuild, year, max_age_days):
    """Look up statutes. QUERIES like CIV:789.3 or CIV:1940-1954 (combine with -f)."""
    meta, qs = {}, list(queries)
    if tmpl:
        meta, tq = normalize_template(json.loads(Path(tmpl).read_text()))
        log.info("template %s: %d quer%s", tmpl, len(tq), "y" if len(tq) == 1 else "ies")
        qs = tq + qs
    if not qs:
        raise click.UsageError("give at least one query or -f template.json")
    output = output or meta.get("output")
    fmt = fmt or meta.get("format") or ("json" if output and output.endswith(".json") else "md")
    if save_template:
        Path(save_template).write_text(json.dumps({"name": meta.get("name", "my-queries"),
                                                   "output": output, "format": fmt, "queries": qs}, indent=2))
        log.info("saved template to %s", save_template)
    laws = load_laws(year, max_age_days, rebuild=rebuild)
    results = [r for q in qs for r in run_query(laws, q, active_only)]
    if not results:
        log.error("nothing matched")
        sys.exit(1)
    text = render_json(results) if fmt == "json" else render_md(results)
    if output:
        Path(output).write_text(text)
        log.info("wrote %d section(s) to %s", len(results), output)
    else:
        click.echo(text)


@cli.command()
@click.option("--all", "all_", is_flag=True, help="Download everything and export every code to its own file.")
@click.option("--force", is_flag=True, help="Ignore zip age; re-download.")
@click.option("--export-dir", type=click.Path(), help="Where --all writes per-code files (default: cache/codes).")
@click.option("--export-format", type=click.Choice(["md", "json"]), default="json", show_default=True)
@year_opt
@age_opt
def fetch(all_, force, export_dir, export_format, year, max_age_days):
    """Refresh the local zip (only if stale) and cache. --all exports every code."""
    laws = load_laws(year, max_age_days, force=force)
    log.info("cache holds %d codes, %d sections", len(laws), sum(len(v) for v in laws.values()))
    if all_:
        d = Path(export_dir) if export_dir else CACHE / "codes"
        d.mkdir(parents=True, exist_ok=True)
        for code, secs in sorted(laws.items()):
            res = [(code, s, secs[s]) for s in sorted(secs, key=lambda s: (sec_key(s) or (10**9, 0, s)))]
            (d / f"{code}.{export_format}").write_text(render_json(res) if export_format == "json" else render_md(res))
            log.info("exported %s: %d sections", code, len(res))
        log.info("all codes exported to %s", d)


@cli.command()
def info():
    """Show cache status and learned rate-limit delay."""
    st = load_state()
    click.echo(f"cache dir: {CACHE}")
    for k, v in sorted(st.items()):
        if k.endswith("_at"):
            v = f"{datetime.fromtimestamp(v):%Y-%m-%d %H:%M} ({(time.time() - v) / 86400:.1f} days ago)"
        click.echo(f"{k}: {v}")
    click.echo(f"laws.json: {'present' if JSON_CACHE.exists() else 'missing'}")


@cli.command()
@click.argument("path", type=click.Path(), default="queries.json")
def template(path):
    """Write an example query template to PATH."""
    ex = {"name": "eviction-research", "output": "notes.md", "format": "md",
          "queries": ["CIV:789.3", "CIV:1946.1", "CCP:1161",
                      {"code": "CIV", "sections": ["1940.2"], "ranges": ["1940-1954"]}]}
    Path(path).write_text(json.dumps(ex, indent=2))
    log.info("wrote example template %s", path)


if __name__ == "__main__":
    cli()
