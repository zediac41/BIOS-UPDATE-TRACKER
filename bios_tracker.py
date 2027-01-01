import json
import os
import yaml
import datetime
import html
import time
import sys
import re
from pathlib import Path
from zoneinfo import ZoneInfo
import lane_sharing

DEFAULT_FORM_EMBED = "https://docs.google.com/forms/d/e/1FAIpQLSeeu3yf7GYgZbPWPLX_iDzg_ulEfe7FdgiW66Co3QHUKaG7Cw/viewform?embedded=true"
DEFAULT_SHEET_ID   = "1O6A9AI0wMu5vWrtKgvwFAxJFEGu6aznUal2khv_oukI"
DEFAULT_GID        = "1502059609"

# -------------------------------------------------------------------
# Vendor scrapers (your existing modules)
# Each module must expose: latest_two(model_name, override_url=None) -> dict
# -------------------------------------------------------------------
from vendors import asus, msi, gigabyte

VENDOR_MODULES = {
    "asus": asus,
    "msi": msi,
    "gigabyte": gigabyte,
}

VENDOR_FUNCS = {
    "asus": asus.latest_two,
    "msi": msi.latest_two,
    "gigabyte": gigabyte.latest_two,
}

# -------------------------------------------------------------------
# Config
# -------------------------------------------------------------------
def load_config():
    with open("config.yml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}

# -------------------------------------------------------------------
# Helpers: Beta label, date parsing, highlight (fresh within 5 days)
# -------------------------------------------------------------------
_BETA_PARENS = re.compile(r"\(\s*beta\s+version\s*\)", re.I)
_BETA_BARE   = re.compile(r"\b(beta(?:\s+version)?)\b", re.I)

def normalize_beta(version: str | None) -> str | None:
    """Normalize any vendor's 'beta version' to '... (Beta)'."""
    if not version:
        return version
    v = _BETA_PARENS.sub("(Beta)", version)
    if "(Beta)" not in v and re.search(_BETA_BARE, v):
        v = _BETA_BARE.sub("", v).strip()
        v = re.sub(r"\s{2,}", " ", v).strip()
        v = f"{v} (Beta)"
    return v

def _parse_date(date_str: str | None) -> datetime.date | None:
    """Parse YYYY-MM-DD or YYYY/MM/DD or YYYY.MM.DD to a date()."""
    if not date_str:
        return None
    s = str(date_str).strip().replace("/", "-").replace(".", "-")
    try:
        y, m, d = (int(x) for x in s.split("-"))
        return datetime.date(y, m, d)
    except Exception:
        return None

def _is_fresh_release(date_str: str | None, today: datetime.date | None = None) -> bool:
    """Fresh means released within the last 5 days."""
    d = _parse_date(date_str)
    if not d:
        return False
    if today is None:
        today = datetime.datetime.now(ZoneInfo("America/Chicago")).date()
    delta = (today - d).days
    return 0 <= delta <= 5

# -------------------------------------------------------------------
# Card rows & rendering
# -------------------------------------------------------------------
def _row(label: str, version: str | None, date: str | None):
    """One key/value row: label, version, date right-aligned."""
    v_txt = normalize_beta(version)
    v_html = html.escape(v_txt or "-")
    d_html = html.escape(date) if date else ""
    return (
        '<div class="kv">'
        f'  <span class="k">{html.escape(label)}</span>'
        f'  <span class="v">{v_html}</span>'
        f'  <span class="date">{d_html}</span>'
        '</div>'
    )

def build_card(entry, today: datetime.date | None = None, lane_index=None, lane_record=None):
    vendor = entry.get("vendor", "")
    model = entry.get("model", "")
    url = entry.get("url", "#")
    ok = entry.get("ok", False)
    vlist = entry.get("versions", [])[:2]
    err = entry.get("error")
    is_stale = bool(entry.get("stale"))

    # Highlight classes
    current_date_str = vlist[0].get("date") if vlist else None
    is_fresh = _is_fresh_release(current_date_str, today=today)

    classes = ["card"]
    if is_stale:
        classes.append("card--stale")
    elif is_fresh:
        classes.append("card--fresh")

    parts = []
    lane_attr = f' data-lane-template="lane-{lane_index}"' if lane_index is not None else ""
    parts.append(f'<div class="{" ".join(classes)}" data-vendor="{html.escape(vendor)}"{lane_attr}>')
    title = html.escape(model)
    if lane_index is not None:
        title = (f'<button type="button" class="lane-open" aria-haspopup="dialog" '
                 f'aria-controls="lane-dialog" aria-label="{html.escape(model)}: M.2 and PCIe lane sharing">{title}</button>')
    parts.append(f'  <h3>{title} <span class="badge">{html.escape(vendor)}</span></h3>')
    if url:
        parts.append(f'  <div class="meta"><a href="{html.escape(url)}" target="_blank" rel="noreferrer">Vendor page</a></div>')

    if vlist:
        cur_v = vlist[0].get("version") if len(vlist) >= 1 else None
        cur_d = vlist[0].get("date") if len(vlist) >= 1 else None
        parts.append(_row("Current", cur_v, cur_d))
        if len(vlist) >= 2:
            prev_v = vlist[1].get("version")
            prev_d = vlist[1].get("date")
            parts.append(_row("Previous", prev_v, prev_d))
        if is_stale:
            detail = ""
            if entry.get("last_success_at"):
                detail = f' <span>Last good check: {html.escape(str(entry.get("last_success_at")))}</span>'
            parts.append(f'  <div class="warning">{html.escape(_friendly_error(err, stale=True))}{detail}</div>')
            parts.append(_error_details_html(err))
    else:
        parts.append(f'  <div class="error">{html.escape(_friendly_error(err))}</div>')
        parts.append(_error_details_html(err))

    if lane_index is not None:
        verified = lane_record and lane_record.get("status") != "pending"
        status = "M.2 / PCIe details" if verified else "M.2 / PCIe: research pending"
        status_class = " lane-status--verified" if verified else ""
        parts.append(f'<p class="lane-status{status_class}">{status}</p>')
    parts.append('</div>')
    return "\n".join(parts)
    
def _sort_results_newest_first(results: list[dict]) -> list[dict]:
    """Sort tiles by the 'Current' version release date (newest first)."""
    def key(res):
        versions = res.get("versions") or []
        cur_date_str = versions[0].get("date") if versions else None
        d = _parse_date(cur_date_str)
        return (0, -(d.toordinal())) if d else (1, 0)
    return sorted(results, key=key)

def _escape_multiline(s: str) -> str:
    if not s:
        return ""
    return "<br>".join(html.escape(s).splitlines())

def _board_key(vendor: str | None, model: str | None) -> tuple[str, str]:
    model_key = re.sub(r"\s+", " ", str(model or "").strip()).casefold()
    return str(vendor or "").strip().upper(), model_key

def _load_previous_results(data_path: Path) -> dict[tuple[str, str], dict]:
    try:
        raw = json.loads(data_path.read_text(encoding="utf-8"))
    except Exception:
        return {}

    if isinstance(raw, dict):
        entries = raw.get("results") or raw.get("boards") or []
    elif isinstance(raw, list):
        entries = raw
    else:
        entries = []

    previous: dict[tuple[str, str], dict] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("versions"):
            continue
        previous[_board_key(entry.get("vendor"), entry.get("model"))] = entry
    return previous

def _previous_success_time(entry: dict) -> str | None:
    return (
        entry.get("last_success_at")
        or entry.get("checked_at")
        or entry.get("last_updated")
        or entry.get("updated_at")
    )

def _apply_last_good_fallback(results: list[dict], previous: dict[tuple[str, str], dict], checked_at: str):
    for res in results:
        res["checked_at"] = checked_at

        if res.get("ok") and res.get("versions"):
            res["stale"] = False
            res["last_success_at"] = checked_at
            continue

        prior = previous.get(_board_key(res.get("vendor"), res.get("model")))
        if not prior or not prior.get("versions"):
            res["stale"] = False
            continue

        res["versions"] = list(prior.get("versions") or [])[:2]
        res["url"] = res.get("url") or prior.get("url") or ""
        res["ok"] = False
        res["stale"] = True
        res["last_success_at"] = _previous_success_time(prior)
        res["fallback_reason"] = "Scrape failed; showing last good result."

def _friendly_error(error: str | None, stale: bool = False) -> str:
    if stale:
        return "Scrape failed. Showing last good result."
    err = str(error or "")
    low = err.lower()
    if "403" in low or "forbidden" in low:
        return "Vendor blocked the request this run."
    if "timeout" in low:
        return "Vendor page timed out."
    if "parse:no-versions" in low or "no versions" in low or "no bios items" in low:
        return "Page loaded, but no BIOS versions were found."
    if "404" in low or "not found" in low:
        return "Vendor page was not found."
    return "Scrape failed. No previous result is available yet."

def _error_details_html(error: str | None) -> str:
    if not error:
        return ""
    return (
        '  <details class="error-details">'
        '    <summary>Details</summary>'
        f'    <pre class="meta">{html.escape(str(error))}</pre>'
        '  </details>'
    )

def _append_github_summary(results: list[dict], updated_at: str, vendor_timings=None):
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return

    stale = [r for r in results if r.get("stale")]
    failed = [r for r in results if not r.get("ok") and not r.get("stale")]
    ok = [r for r in results if r.get("ok")]

    def current_version(entry: dict) -> str:
        versions = entry.get("versions") or []
        if not versions:
            return ""
        cur = versions[0]
        version = cur.get("version") or ""
        date = cur.get("date") or ""
        return f"{version} ({date})" if date else str(version)

    def row(entry: dict) -> str:
        model = str(entry.get("model") or "").replace("|", "\\|")
        vendor = str(entry.get("vendor") or "").replace("|", "\\|")
        status = _friendly_error(entry.get("error"), stale=bool(entry.get("stale"))).replace("|", "\\|")
        return f"| {vendor} | {model} | {current_version(entry)} | {status} |"

    lines = [
        "## BIOS tracker summary",
        "",
        f"- Last updated: {updated_at}",
        f"- Boards checked: {len(results)}",
        f"- Successful: {len(ok)}",
        f"- Showing last good result: {len(stale)}",
        f"- Failed with no backup: {len(failed)}",
    ]

    if vendor_timings:
        lines.extend([
            "", "### Scraper Time", "",
            "| Vendor | Seconds |", "| --- | ---: |",
            *[f"| {vendor.upper()} | {seconds:.1f} |" for vendor, seconds in vendor_timings.items()],
        ])
    timed = [entry for entry in results if isinstance(entry.get("fetch_seconds"), (int, float))]
    if timed:
        lines.extend([
            "", "### Board Fetch Details", "",
            "| Vendor | Board | Seconds | Method | Attempts |", "| --- | --- | ---: | --- | ---: |",
        ])
        for entry in sorted(timed, key=lambda item: item["fetch_seconds"], reverse=True):
            model = str(entry.get("model") or "").replace("|", "\\|").replace("\n", " ")
            vendor = str(entry.get("vendor") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {vendor} | {model} | {entry['fetch_seconds']:.2f} | "
                         f"{entry.get('fetch_mode', '')} | {entry.get('fetch_attempts', '')} |")

    if stale:
        lines.extend([
            "",
            "### Showing Last Good Result",
            "",
            "| Vendor | Board | Last Good BIOS | Status |",
            "| --- | --- | --- | --- |",
            *[row(entry) for entry in stale],
        ])

    if failed:
        lines.extend([
            "",
            "### Failed With No Backup",
            "",
            "| Vendor | Board | Last Good BIOS | Status |",
            "| --- | --- | --- | --- |",
            *[row(entry) for entry in failed],
        ])

    try:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:
        print(f"Could not write GitHub summary: {e}", file=sys.stderr)
    
# -------------------------------------------------------------------
# Google Form / Sheet comments (Type, Website, Details)
# -------------------------------------------------------------------
def _get_google_comments_cfg(cfg: dict):
    c = (cfg.get("comments_google") or {})
    form = c.get("form_embed") or DEFAULT_FORM_EMBED
    sid  = c.get("sheet_id")   or DEFAULT_SHEET_ID
    gid  = c.get("gid")        or DEFAULT_GID
    return form, sid, gid

def _google_comments_block(cfg: dict) -> str:
    """One button opens the form; render recent submissions (Type, Website, Details) with robust fetch + errors."""
    form_embed, sheet_id, gid = _get_google_comments_cfg(cfg)

    # If placeholders still present, show setup banner
    if "REPLACE_" in form_embed or "REPLACE_" in sheet_id or "REPLACE_" in gid:
        return """
<section class="comments">
  <h2>Report a board</h2>
  <p class="hint">Owner setup required: configure the 3 constants at the top of <code>bios_tracker.py</code>: <code>DEFAULT_FORM_EMBED</code>, <code>DEFAULT_SHEET_ID</code>, <code>DEFAULT_GID</code>.</p>
</section>
"""

    from html import escape as esc
    form_plain = form_embed.replace("/viewform?embedded=true", "/viewform")
    gviz = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:json&gid={gid}"
    csv  = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"

    return f"""
<section class="comments">
  <h2>Report a board</h2>

  <div class="comments__toolbar">
    <a class="button" href="{esc(form_plain)}" target="_blank" rel="noreferrer">
      Report Problem
    </a>
  </div>

  <h3 style="margin-top:14px">Recent submissions</h3>
  <div id="comments-list" class="comment-list">Loading…</div>

  <script>
  (function() {{
    const LIST = document.getElementById('comments-list');
    const GVIZ = {gviz!r};
    const CSV  = {csv!r};

    function esc(s) {{ return String(s||'').replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;'}})[c] || c); }}
    function pick(obj, keys) {{ const o={{}}; keys.forEach(k=>o[k]=obj[k]??''); return o; }}

    async function load() {{
      try {{
        const items = await fetchGviz();
        render(items);
      }} catch (e1) {{
        console.warn('GViz failed, trying CSV…', e1);
        try {{
          const items = await fetchCsv();
          render(items);
        }} catch (e2) {{
          console.error('CSV failed', e2);
          LIST.innerHTML = '<div class="comment">Failed to load entries.<br><small>'
            + esc(String(e1).slice(0,200)) + '</small></div>';
        }}
      }}
    }}

    async function fetchGviz() {{
      const res = await fetch(GVIZ, {{ headers: {{ 'Accept':'text/plain' }} }});
      if (!res.ok) throw new Error('GViz HTTP ' + res.status);
      const text = await res.text();
      const start = text.indexOf('{{'); const end = text.lastIndexOf('}}');
      if (start < 0 || end < 0) throw new Error('GViz: unexpected response (no JSON found)');
      const json = JSON.parse(text.slice(start, end+2));
      const table = json.table || {{}}; const cols = (table.cols||[]).map(c => c.label || c.id);
      const rows = (table.rows||[]).map(r => {{
        const o = {{}}; (r.c||[]).forEach((cell,i)=>o[cols[i] || ('c'+i)] = cell ? cell.v : ''); return o;
      }});
      const name = n => cols.find(h => (h||'').toLowerCase() === n) || '';
      const H = {{
        ts:   name('timestamp') || cols[0] || 'Timestamp',
        type: name('type')      || 'Type',
        site: name('website')   || 'Website',
        det:  name('details')   || 'Details'
      }};
      const items = rows.map(r => pick(r, [H.ts,H.type,H.site,H.det])).map(r => ({{
        ts: r[H.ts], type: r[H.type], website: r[H.site], details: r[H.det]
      }})).sort((a,b)=> new Date(b.ts||0)-new Date(a.ts||0));
      return items;
    }}

    async function fetchCsv() {{
      const res = await fetch(CSV);
      if (!res.ok) throw new Error('CSV HTTP ' + res.status);
      const text = await res.text();
      const lines = text.split(/\\r?\\n/).filter(Boolean);
      if (!lines.length) return [];
      const headers = lines.shift().split(',').map(h => h.trim().replace(/^"|"$/g,''));
      const idx = (want) => headers.findIndex(h => h.toLowerCase() === want);
      const iTs = idx('timestamp'), iType = idx('type'), iSite = idx('website'), iDet = idx('details');

      function parseRow(line){{
        const cells = parseCsvLine(line);
        return {{
          ts:   cells[iTs]   ?? '',
          type: cells[iType] ?? '',
          website: cells[iSite] ?? '',
          details: cells[iDet] ?? ''
        }};
      }}

      const items = lines.map(parseRow)
        .filter(x => x.ts || x.details || x.type || x.website)
        .sort((a,b)=> new Date(b.ts||0)-new Date(a.ts||0));
      return items;
    }}

    function parseCsvLine(line){{
      const out = []; let cur = ''; let quote = false;
      for (let i=0;i<line.length;i++) {{
        const ch = line[i];
        if (quote) {{
          if (ch === '"') {{
            if (line[i+1] === '"') {{ cur += '"'; i++; }} else {{ quote = false; }}
          }} else cur += ch;
        }} else {{
          if (ch === ',') {{ out.push(cur); cur=''; }}
          else if (ch === '"') quote = true;
          else cur += ch;
        }}
      }}
      out.push(cur);
      return out.map(s => s.trim());
    }}

    function render(items){{
      if (!items.length) {{
        LIST.innerHTML = '<div class="comment">No entries yet.</div>';
        return;
      }}
      LIST.innerHTML = items.map(it => `
        <article class="comment">
          <div class="meta">
            <strong>[${{esc(it.type)}}]</strong>
            <span>${{esc(it.website)}}</span>
            <span>${{esc(it.ts)}}</span>
          </div>
          <div class="body">${{esc(it.details)}}</div>
        </article>
      `).join('');
    }}

    load();
  }})();
  </script>
</section>
"""


# -------------------------------------------------------------------
# Main
# -------------------------------------------------------------------
def main(render_only=False):
    cfg = load_config()
    vendors = (cfg.get("vendors") or {})

    docs = Path("docs")
    data_path = docs / "data.json"
    previous_results = _load_previous_results(data_path)

    if render_only:
        results = json.loads(data_path.read_text(encoding="utf-8"))
        if not isinstance(results, list) or not results:
            raise ValueError("docs/data.json must contain saved board results for --render-only")
        now = next((r.get("checked_at") for r in results if r.get("checked_at")), "Unknown")
        render_site(cfg, results, now, docs)
        print("Preview rebuilt from saved BIOS results; no vendor requests made.")
        return

    results: list[dict] = []
    vendor_timings = {}

    def record_vendor_time(vendor, started):
        seconds = time.perf_counter() - started
        vendor_timings[vendor] = seconds
        print(f"[{vendor}] finished in {seconds:.1f}s", file=sys.stderr, flush=True)

    def normalize_model(item):
        if isinstance(item, dict):
            return item.get("name") or item.get("model") or "", item.get("url")
        return str(item), None

    # Scrape vendors
    for vkey, models in vendors.items():
        vendor_key = vkey.lower()
        func = VENDOR_FUNCS.get(vendor_key)
        if not func:
            print(f"Unknown vendor key: {vkey}", file=sys.stderr)
            continue

        vendor_started = time.perf_counter()

        normalized_items = []
        for item in (models or []):
            model, override_url = normalize_model(item)
            if model:
                normalized_items.append({"model": model, "url": override_url})

        module = VENDOR_MODULES.get(vendor_key)
        batch_func = getattr(module, "latest_many", None) if module else None
        if callable(batch_func) and normalized_items:
            for item in normalized_items:
                print(f"[{vkey}] {item['model']} ...", file=sys.stderr)
            try:
                results.extend(batch_func(normalized_items))
                record_vendor_time(vkey, vendor_started)
                continue
            except Exception as e:
                print(f"[{vkey}] batch scrape failed, falling back: {e}", file=sys.stderr)

        for item in normalized_items:
            model = item["model"]
            override_url = item.get("url")
            print(f"[{vkey}] {model} ...", file=sys.stderr)
            try:
                res = func(model, override_url=override_url)
            except TypeError:
                res = func(model)
            except Exception as e:
                res = {
                    "vendor": vkey.upper(),
                    "model": model,
                    "url": override_url or "",
                    "versions": [],
                    "ok": False,
                    "error": str(e),
                }
            results.append(res)
            time.sleep(0.3)
        record_vendor_time(vkey, vendor_started)

    now = datetime.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %H:%M %Z")
    _apply_last_good_fallback(results, previous_results, now)

    render_site(cfg, results, now, docs)
    data_path.write_text(json.dumps(_sort_results_newest_first(results), indent=2), encoding="utf-8")
    _append_github_summary(results, now, vendor_timings)
    print("Done. Wrote docs/index.html and docs/data.json")


def render_site(cfg, results, now, docs):
    notes_text = (cfg.get("notes") or "").strip()
    catalog = lane_sharing.load_catalog(Path(__file__).with_name("lane_sharing.yml"), cfg)

    # Sort cards by current release date (newest first)
    results = _sort_results_newest_first(results)

    # Build cards
    today = datetime.datetime.now(ZoneInfo("America/Chicago")).date()
    cards_html = "\n".join(
        build_card(r, today=today, lane_index=index,
                   lane_record=catalog.get(lane_sharing.board_key(r.get("vendor"), r.get("model"))))
        for index, r in enumerate(results)
    )
    lane_dialog = lane_sharing.render_dialog(results, catalog)
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(lane_sharing.coverage_summary(cfg, catalog) + "\n")

    # Comments section (Google Form + Sheet)
    comments_html = _google_comments_block(cfg)

    # Write docs
    docs.mkdir(parents=True, exist_ok=True)
    idx = docs / "index.html"

    header_html = f"""
<header class="page-header">
  <h1>Motherboard BIOS Tracker</h1>
  <div class="search">
    <input type="search" id="search-input" placeholder="Search model…" aria-label="Search models" />
  </div>
  <div class="toolbar">
    <button data-filter="all" class="active">All</button>
    <button data-filter="ASUS">ASUS</button>
    <button data-filter="MSI">MSI</button>
    <button data-filter="GIGABYTE">GIGABYTE</button>
  </div>
</header>
"""

    # Status bar — timestamp left; legend centered via hidden clone
    statusbar_html = f"""
<div class="statusbar" role="note" aria-label="Legend and last updated">
  <div class="last-updated">Last updated: {html.escape(now)}</div>
  <div class="legend">
    <span class="legend-item"><span class="swatch swatch--fresh"></span>New in last 5 days</span>
    <span class="legend-item"><span class="swatch swatch--stale"></span>Showing last good result</span>
  </div>
  <div class="last-updated last-updated--clone" aria-hidden="true">Last updated: {html.escape(now)}</div>
</div>
"""

    # Optional notes
    notes_html = ""
    if notes_text:
        notes_html = f"""
<div class="notice" role="note" aria-label="Site notes">
  <strong>Notes:</strong> {_escape_multiline(notes_text)}
</div>
"""

    # Inline styles (keeps your page layout + comments)
    inline_css = """
<style>
/* wider page */
.container{max-width:1600px;margin:0 auto;padding:0 16px}

/* page header: title | search | filter */
.page-header{
  display:grid;
  grid-template-columns:auto 1fr auto;
  align-items:center;
  gap:12px;
  margin:8px 0 6px
}
.page-header h1{font-size:28px;margin:0}

/* search */
.search input{
  width:100%;
  padding:8px 10px;
  border:1px solid #39407a;
  border-radius:8px;
  background:#0f1630;
  color:#e6e9f2;
  font-size:14px;
}

/* filter bar */
.toolbar{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.toolbar button{
  background:#0f1630;border:1px solid #39407a;color:#e6e9f2;
  padding:6px 10px;border-radius:999px;font-size:13px;cursor:pointer
}
.toolbar button.active{background:#1b2247;border-color:#5a64b5}

/* Status bar with hidden clone for true centering */
.statusbar{
  display:grid;
  grid-template-columns:auto 1fr auto;
  align-items:center;
  width:100%;
  min-height:28px;
  margin:10px 0 12px
}
.statusbar .last-updated{grid-column:1;justify-self:start;align-self:center;font-size:12px;opacity:.85;line-height:1;margin:0}
.statusbar .legend{
  grid-column:2;justify-self:center;align-self:center;display:flex;gap:12px;flex-wrap:wrap;align-items:center;font-size:12px;opacity:.9;margin:0;text-align:center
}
.statusbar .last-updated--clone{grid-column:3;visibility:hidden;pointer-events:none;line-height:1}

/* legend pills & swatches */
.legend .legend-item{display:flex;align-items:center;gap:6px;background:#0f1630;border:1px solid #39407a;border-radius:999px;padding:4px 8px;line-height:1}
.legend .swatch{width:12px;height:12px;border-radius:2px;display:inline-block}
.legend .swatch--fresh{border:2px solid #22c55e;box-shadow:0 0 0 2px rgba(34,197,94,.15) inset}
.legend .swatch--stale{border:2px solid #f97316;box-shadow:0 0 0 2px rgba(249,115,22,.18) inset}

/* notes */
.notice{margin:8px 0 16px;padding:10px 12px;background:#0f1630;border:1px solid #39407a;border-radius:10px;color:#e6e9f2;font-size:14px}

/* cards */
.card{padding:22px 22px;border:0}
.card--fresh{border:3px solid #22c55e;box-shadow:0 0 0 2px rgba(34,197,94,.15)}
.card--stale{border:3px solid #f97316;box-shadow:0 0 0 2px rgba(249,115,22,.18)}
.card h3{font-size:16px;line-height:1.25;margin:0 0 6px;display:flex;align-items:baseline;gap:8px}
.card h3 .badge{margin-left:auto}
.card .meta{display:flex;align-items:center;gap:10px;margin:0 0 10px}
.card .meta a{color:#9fb4ff}
.warning{margin-top:10px;color:#fed7aa;font-size:13px;line-height:1.35}
.warning span{opacity:.85}
.error-details{margin-top:8px}
.error-details summary{cursor:pointer;color:#fed7aa;font-size:12px}
.error-details pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0 0}

/* kv rows */
.kv{display:flex;align-items:baseline;gap:8px}
.kv .k{font-weight:600}
.kv .k::after{content:"\\00a0\\00a0"} /* two NBSPs */
.kv .v{font-weight:400}
.kv .date{margin-left:auto;white-space:nowrap;opacity:.8}

/* grid: max four per row */
.grid{display:grid;gap:16px;grid-template-columns:repeat(4,minmax(0,1fr))}
@media (max-width:1200px){.grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media (max-width:900px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:620px){
  .grid{grid-template-columns:1fr}
  .page-header{grid-template-columns:1fr;gap:10px}
  .toolbar{justify-content:flex-start}
}

/* comments (Google Form button + list) */
.comments{margin:24px 0 40px}
.comments h2{margin:0 0 8px;font-size:18px}
.comments .hint{opacity:.85}
.comments__toolbar{display:flex;gap:8px;justify-content:flex-end;margin:8px 0}
.comment-list{display:grid;gap:10px;margin-top:8px}
.comment{border:1px solid #39407a;border-radius:10px;padding:10px 12px;background:#0f1630}
.comment .meta{display:flex;gap:10px;align-items:center;font-size:12px;opacity:.85;margin-bottom:6px;flex-wrap:wrap}
.comment .body{white-space:pre-wrap}

/* generic button look to match your UI */
.button{background:#1b2247;border:1px solid #5a64b5;color:#e6e9f2;padding:8px 12px;border-radius:8px;font-size:13px;cursor:pointer;text-decoration:none;display:inline-block}
.button:hover{filter:brightness(1.1)}
</style>
"""

    # Filter + search behavior
    filter_js = """
<script>
document.addEventListener('DOMContentLoaded', () => {
  const buttons = document.querySelectorAll('.toolbar [data-filter]');
  const cards = document.querySelectorAll('.grid .card');
  const search = document.getElementById('search-input');
  let activeFilter = 'all';
  function applyAll(){
    const q = (search.value || '').trim().toLowerCase();
    cards.forEach(c => {
      const v = (c.dataset.vendor || '').toLowerCase();
      const model = (c.querySelector('h3')?.textContent || '').toLowerCase();
      const matchesVendor = (activeFilter === 'all') || (v === activeFilter.toLowerCase());
      const matchesQuery  = !q || model.includes(q);
      c.style.display = (matchesVendor && matchesQuery) ? '' : 'none';
    });
  }
  buttons.forEach(btn => {
    btn.addEventListener('click', () => {
      activeFilter = btn.dataset.filter || 'all';
      buttons.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      applyAll();
    });
  });
  search.addEventListener('input', applyAll);
});
</script>
"""

    # Final page
    page_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>BIOS Tracker</title>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <link rel="stylesheet" href="assets/site.css?v=6">
  {inline_css}
  {lane_sharing.STYLES}
</head>
<body>
  <div class="container">
    {header_html}
    {statusbar_html}
    {notes_html}
    <div class="grid">
      {cards_html}
    </div>
    {_google_comments_block(cfg)}
  </div>
  {lane_dialog}
  {filter_js}
  {lane_sharing.SCRIPT}
</body>
</html>
"""

    # Write outputs
    idx.write_text("\n".join(line.rstrip() for line in page_html.splitlines()) + "\n", encoding="utf-8")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Build the BIOS tracker")
    parser.add_argument("--render-only", action="store_true", help="Rebuild HTML from saved results without scraping")
    main(render_only=parser.parse_args().render_only)
 
