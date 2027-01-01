from __future__ import annotations
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional, List, Dict, Any
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# ---------- patterns ----------
# Dates like: 2025-08-18 / 2025/08/18 / 2025.08.18
DATE_RX = re.compile(r"\b(\d{4})[./-](\d{2})[./-](\d{2})\b")

# Capture the base BIOS version at the start, ignoring any trailing " (Beta ...)" text.
# Examples matched (group 1 returned):
#   "7E06vAI"                      -> 7E06vAI
#   "7D75v1P3(Beta version)"       -> 7D75v1P3
#   "7E25vAA1 (Beta)"              -> 7E25vAA1
#   "7E25vAA1  (Beta test build)"  -> 7E25vAA1
VERSION_BASE_RX = re.compile(r"\b([A-Za-z0-9]+v[A-Za-z0-9.]+)\b", re.I)

def _norm_date(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    m = DATE_RX.search(str(s))
    if not m:
        return None
    y, mo, d = m.groups()
    return f"{y}-{mo}-{d}"

def _extract_base_version(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    m = VERSION_BASE_RX.search(str(text))
    return m.group(1) if m else None

def _force_https(url: str) -> str:
    pr = urlparse(url)
    if pr.scheme != "https":
        pr = pr._replace(scheme="https")
    return urlunparse(pr)

def _with_host(url: str, host: str) -> str:
    pr = urlparse(url)
    return urlunparse(pr._replace(netloc=host))

def _host_candidates(url: str) -> List[str]:
    original = urlparse(url).netloc.lower()
    hosts = []
    for host in (original, "www.msi.com", "us.msi.com"):
        if host and host not in hosts:
            hosts.append(host)
    return hosts

def _ensure_bios_anchor(url: str) -> str:
    pr = urlparse(url)
    frag = pr.fragment or "bios"
    return urlunparse(pr._replace(fragment=frag))

def _guess_url_from_model(model: str) -> Optional[str]:
    slug = (model or "").strip().replace(" ", "-").replace("--", "-")
    return f"https://www.msi.com/Motherboard/{slug}/support#bios" if slug else None

def _slugify_name(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", (model or "msi-board")).strip("-_") or "msi-board"

def _page_error(html_text: str) -> Optional[str]:
    soup = BeautifulSoup(html_text or "", "html.parser")
    headings = " ".join(node.get_text(" ", strip=True) for node in soup.select("title, h1")).lower()
    text = soup.get_text(" ", strip=True).lower()
    if "access denied" in headings or "403 forbidden" in headings:
        return "http:403 MSI access denied"
    if "404 not found" in text or "the page you requested no longer exists" in text:
        return "http:404 MSI support page not found"
    return None

def _is_unusable_page(html_text: str) -> bool:
    return _page_error(html_text) is not None

def _save_debug_html(name: str, html_text: str):
    try:
        folder = Path("cache/msi-debug")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{_slugify_name(name)}.html").write_text(html_text, encoding="utf-8")
    except Exception:
        pass

# ---------- fetch with Playwright (local-friendly) ----------
def _headful_enabled() -> bool:
    # Default headful for local debugging; MSIOLD_HEADFUL=0 to force headless
    headful_env = os.getenv("MSIOLD_HEADFUL")
    return True if headful_env is None else headful_env.lower() in ("1", "true", "yes")

def _new_context(playwright, headful: bool):
    browser = playwright.chromium.launch(
        headless=not headful,
        args=["--disable-blink-features=AutomationControlled"],
    )
    ctx = browser.new_context(
        user_agent=_UA,
        locale="en-US",
        timezone_id="America/Chicago",
        viewport={"width": 1400, "height": 1250},
        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
    )
    ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
    _block_heavy_assets(ctx)
    return browser, ctx

def _block_heavy_assets(ctx):
    tracker_hosts = ("doubleclick.net", "google-analytics.com", "googleadservices.com", "googletagmanager.com")

    def route_handler(route):
        if (route.request.resource_type in {"image", "media", "font"}
                or any(host in route.request.url.lower() for host in tracker_hosts)):
            route.abort()
        else:
            route.continue_()
    ctx.route("**/*", route_handler)

def _load_once(page, u: str):
    response = page.goto(_ensure_bios_anchor(u), wait_until="commit")
    if response is not None and response.status >= 400:
        raise RuntimeError(f"http:{response.status} MSI support page request failed")

    def ready():
        html = page.content()
        error = _page_error(html)
        if error:
            raise RuntimeError(error)
        return len(_parse_bios_rows(html)) >= 2

    if ready():
        return
    # Wait for the support UI, not unrelated scripts or an absent cookie banner.
    page.wait_for_selector(
        "#support-sub-tab-bios, a[href*='#bios'], table.specTable tbody td, "
        "section.spec span:has-text('BIOS'), .spec span:has-text('BIOS')",
        state="attached", timeout=20000,
    )
    if ready():
        return

    # Cookie banner
    try:
        control = page.locator("#onetrust-accept-btn-handler")
        if control.is_visible():
            control.click(timeout=1000)
    except Exception:
        pass

    # New pages expose the selected tab; do not reload an already active panel.
    for control in (
        page.get_by_role("tab", name="BIOS", exact=True).first,
        page.get_by_text("BIOS", exact=True).first,
        page.locator("a[href*='#bios']").first,
    ):
        try:
            if control.is_visible():
                if control.get_attribute("aria-selected") != "true":
                    control.click(timeout=1000)
                break
        except Exception:
            pass

    # MSI replaced its span grid with accessible tables in December 2026.
    page.wait_for_selector(
        "table.specTable:has(caption:has-text('BIOS')) tbody td, "
        "section.spec span:has-text('BIOS'), .spec span:has-text('BIOS')",
        state="attached", timeout=20000,
    )
    if not ready():
        # A single genuine release is supported, but allow a second table to
        # arrive before treating the first rendered row as the complete list.
        try:
            page.locator("table.specTable:not(.specTable--mobile):has(caption:has-text('BIOS'))").nth(1).wait_for(
                state="attached", timeout=3000,
            )
        except PlaywrightTimeoutError:
            pass

def _request_pacer():
    interval = max(0.0, float(os.getenv("MSI_REQUEST_INTERVAL_SECONDS", "2")))
    next_allowed = 0.0

    def wait():
        nonlocal next_allowed
        delay = next_allowed - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        next_allowed = time.monotonic() + interval

    return wait


def _fetch_html_with_page(page, url: str, stats=None, wait_for_request=None) -> str:
    url_https = _force_https(url)
    candidates = [
        _ensure_bios_anchor(_with_host(url_https, host))
        for host in _host_candidates(url_https)
    ]
    errors = []
    for index, cand in enumerate(candidates):
        if wait_for_request is not None:
            wait_for_request()
        if stats is not None:
            stats["fetch_attempts"] = stats.get("fetch_attempts", 0) + 1
        try:
            _load_once(page, cand)
            html = page.content()
            error = _page_error(html)
            if error:
                raise RuntimeError(error)
            if not _parse_bios_rows(html):
                raise RuntimeError("parse:no-versions")
            if stats is not None:
                stats["fetch_host"] = urlparse(cand).netloc
            return html
        except Exception as exc:
            detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            errors.append(f"{urlparse(cand).netloc}: {detail[:180]}")
            try:
                slug = urlparse(cand).path.rstrip("/").split("/")[-2]
                _save_debug_html(f"{slug}--{urlparse(cand).netloc}", page.content())
            except Exception:
                pass
            if index + 1 < len(candidates) and any(code in str(exc) for code in ("http:403", "http:429")):
                print("[msi] Support request denied or rate limited; cooling down before alternate host",
                      file=sys.stderr, flush=True)
                time.sleep(10)
            continue
    raise RuntimeError("msi:fetch-failed; " + "; ".join(errors))

def _fetch_html(url: str, timeout_ms: int = 50000, stats=None) -> str:
    with sync_playwright() as p:
        browser, ctx = _new_context(p, _headful_enabled())
        page = ctx.new_page()
        page.set_default_timeout(timeout_ms)
        try:
            return _fetch_html_with_page(page, url, stats=stats, wait_for_request=_request_pacer())
        finally:
            ctx.close()
            browser.close()

# ---------- parsing ----------
def _parse_spec_tables(soup: BeautifulSoup) -> List[Dict[str, Optional[str]]]:
    out: List[Dict[str, Optional[str]]] = []
    seen = set()

    def add(title, version, date):
        version = _extract_base_version(version)
        date = _norm_date(date)
        if "bios" not in title.lower() or not version or not date:
            return
        key = (version, date)
        if key not in seen:
            seen.add(key)
            out.append({"title": title, "version": version, "date": date})

    for table in soup.select("table.specTable"):
        fields = {}
        for row in table.select("tbody > tr"):
            cells = row.find_all(["th", "td"], recursive=False)
            values = [cell.get_text(" ", strip=True) for cell in cells]
            if len(cells) == 2 and cells[0].name == "th":
                fields[" ".join(values[0].lower().split())] = values[1]
            elif len(cells) >= 3 and all(cell.name == "td" for cell in cells):
                add(values[0], values[1], values[2])
        if fields:
            add(fields.get("title", ""), fields.get("version"), fields.get("release date"))
    return out

def _parse_span_lookahead(soup: BeautifulSoup) -> List[Dict[str, Optional[str]]]:
    """
    Primary: within each section.spec, find a '...BIOS' title span and scan forward for
    the next Version (base extracted) and Date. We keep Beta rows but only print base version.
    """
    out: List[Dict[str, Optional[str]]] = []
    for sec in soup.select("section.spec, .spec"):
        spans = sec.find_all("span")
        if not spans:
            continue
        texts = [s.get_text(strip=True) for s in spans]

        bios_idxs = [i for i, t in enumerate(texts) if "bios" in t.lower()]
        for i in bios_idxs:
            ver = None
            dt  = None
            for j in range(i + 1, min(i + 12, len(spans))):
                tj = texts[j]
                if ver is None:
                    base = _extract_base_version(tj)
                    if base:
                        ver = base
                if dt is None and DATE_RX.search(tj):
                    dt = _norm_date(tj)
                if ver and dt:
                    break

            if ver and dt:
                out.append({"title": texts[i], "version": ver, "date": dt})

    # de-dup by (version, date)
    uniq: List[Dict[str, Optional[str]]] = []
    seen = set()
    for r in out:
        key = (r.get("version"), r.get("date"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    return uniq

def _parse_grid_sections(soup: BeautifulSoup) -> List[Dict[str, Optional[str]]]:
    """
    Secondary: strict grid (Title|Version|Release Date|File Size) for clean pages,
    extracting the base version from the Version cell.
    """
    out: List[Dict[str, Optional[str]]] = []
    for sec in soup.select("section.spec, .spec"):
        spans = sec.find_all("span")
        if not spans:
            continue
        texts = [s.get_text(strip=True) for s in spans]

        # find a proper header row
        start = -1
        for i in range(0, len(texts) - 3):
            block = [t.lower() for t in texts[i:i+4]]
            if block == ["title", "version", "release date", "file size"]:
                start = i + 4
                break
        if start < 0:
            continue

        data = texts[start:]
        for i in range(0, len(data), 4):
            chunk = data[i:i+4]
            if len(chunk) < 3:
                continue
            title, ver_raw, date_raw = chunk[0], chunk[1], chunk[2]
            if "bios" not in title.lower():
                continue
            ver = _extract_base_version(ver_raw)
            dt  = _norm_date(date_raw)
            if ver and dt:
                out.append({"title": title, "version": ver, "date": dt})
    return out

def _parse_bios_rows(html_text: str) -> List[Dict[str, Optional[str]]]:
    soup = BeautifulSoup(html_text or "", "html.parser")
    rows = _parse_spec_tables(soup)
    if rows:
        return rows
    # Prefer robust span lookahead (better on busy pages)
    rows = _parse_span_lookahead(soup)
    if rows:
        return rows
    # Fall back to strict grid
    return _parse_grid_sections(soup)

def _result_from_html(model_name: str, final_url: str, html_text: str) -> Dict[str, Any]:
    _save_debug_html(model_name, html_text)

    rows = _parse_bios_rows(html_text)
    if not rows:
        return {
            "vendor": "MSI",
            "model": model_name,
            "url": final_url,
            "ok": False,
            "versions": [],
            "error": _page_error(html_text) or "parse:no-versions",
        }

    # Newest first by date if present; otherwise keep order
    def key(r):
        d = r.get("date")
        return (0, d) if d else (1, "")
    rows_sorted = sorted(rows, key=key, reverse=True)

    versions = [{"version": r.get("version") or "", "date": r.get("date")} for r in rows_sorted[:2]]

    return {
        "vendor": "MSI",   # keep MSI so tiles show under the MSI filter
        "model": model_name,
        "url": final_url,
        "ok": True,
        "versions": versions,
        "error": None,
    }

# ---------- public API ----------
def _with_fetch_stats(result, started, stats):
    result.update(stats)
    result["fetch_seconds"] = round(time.perf_counter() - started, 3)
    result["fetch_mode"] = ("headful" if _headful_enabled() else "headless") if result.get("ok") else "failed"
    result.setdefault("fetch_attempts", 0)
    print(f"[msi] {result['model']}: {'ok' if result.get('ok') else 'failed'}; "
          f"{result['fetch_seconds']:.3f}s; {result['fetch_mode']}; "
          f"{result['fetch_attempts']} attempts", file=sys.stderr, flush=True)
    return result


def latest_two(model_name: str, override_url: Optional[str] = None) -> Dict:
    """
    Returns latest two BIOS entries (Beta allowed, but version printed without Beta tag).
    """
    url0 = override_url or _guess_url_from_model(model_name)
    if not url0:
        return {
            "vendor": "MSI",
            "model": model_name,
            "url": "",
            "ok": False,
            "versions": [],
            "error": "msi: override_url required",
        }

    final_url = _ensure_bios_anchor(_force_https(url0))
    started, stats = time.perf_counter(), {}
    try:
        html_text = _fetch_html(final_url, stats=stats)
    except Exception as exc:
        return _with_fetch_stats({
            "vendor": "MSI", "model": model_name, "url": final_url,
            "ok": False, "versions": [], "error": str(exc)[:500],
        }, started, stats)
    return _with_fetch_stats(_result_from_html(model_name, final_url, html_text), started, stats)

def latest_many(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    with sync_playwright() as p:
        browser, ctx = _new_context(p, _headful_enabled())
        wait_for_request = _request_pacer()
        try:
            for item in items:
                model_name = str(item.get("model") or "").strip()
                override_url = item.get("url")
                url0 = override_url or _guess_url_from_model(model_name)
                if not url0:
                    results.append({
                        "vendor": "MSI",
                        "model": model_name,
                        "url": "",
                        "ok": False,
                        "versions": [],
                        "error": "msi: override_url required",
                    })
                    continue

                final_url = _ensure_bios_anchor(_force_https(str(url0)))
                started, stats = time.perf_counter(), {}
                page = None
                try:
                    page = ctx.new_page()
                    page.set_default_timeout(50000)
                    html_text = _fetch_html_with_page(page, final_url, stats=stats, wait_for_request=wait_for_request)
                    result = _result_from_html(model_name, final_url, html_text)
                except Exception as e:
                    result = {
                        "vendor": "MSI",
                        "model": model_name,
                        "url": final_url,
                        "ok": False,
                        "versions": [],
                        "error": str(e)[:500],
                    }
                finally:
                    if page is not None:
                        try:
                            page.close()
                        except Exception:
                            pass
                results.append(_with_fetch_stats(result, started, stats))
        finally:
            ctx.close()
            browser.close()
    return results

# quick local test:
if __name__ == "__main__":
    import sys as _sys
    mdl = " ".join(_sys.argv[1:]) or "MAG Z790 TOMAHAWK MAX WIFI"
    print(latest_two(mdl, override_url=_guess_url_from_model(mdl)))
