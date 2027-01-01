# vendors/gigabyte.py
# GIGABYTE BIOS scraper (latest TWO BIOS versions) – updated for new site layout (Dec 2025)
# - Handles /support, /support#dl, and legacy #support-dl-bios anchors
# - Parses BIOS cards/rows even when the href isn't a direct FileList zip
# - Keeps each version/date within its release row, sorts by date then F-number

import os, re, time, json, sys, datetime as dt
from pathlib import Path
from urllib.parse import urlsplit
from contextlib import ExitStack
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
)

def _env_flag(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")

# ---------- URL helpers ----------
def _slug(s: str) -> str:
    return (
        str(s)
        .strip()
        .replace("/", " ")
        .replace("  ", " ")
        .replace(" ", "-")
    )

def _candidates(model: str):
    slug = _slug(model)
    base = [
        f"https://www.gigabyte.com/Motherboard/{slug}/support#support-dl-bios",
        f"https://www.gigabyte.com/Motherboard/{slug}/support#dl",
        f"https://www.gigabyte.com/Motherboard/{slug}/support",
        f"https://www.gigabyte.com/Motherboard/{slug}-rev-1x/support#dl",
        f"https://www.gigabyte.com/Motherboard/{slug}-rev-1x/support",
        f"https://www.gigabyte.com/Motherboard/{slug.upper()}/support#dl",
        f"https://www.gigabyte.com/Motherboard/{slug.title()}/support#dl",
    ]
    seen = set()
    for u in base:
        if u not in seen:
            seen.add(u); yield u

def _variants(url: str):
    # try as-is; the site often redirects to /support anyway
    yield url

# ---------- Patterns ----------
_PAT_F = re.compile(r"(?<![A-Z0-9])F(?P<num>[0-9]{1,3})(?P<let>[A-Z])?(?![A-Z0-9])", re.I)

_DATE_YMD = re.compile(r"\b(?P<y>\d{4})[/-](?P<m>\d{2})[/-](?P<d>\d{2})\b")
_DATE_MON = re.compile(
    r"""\b
    (?P<mon>
        Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|
        May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|
        Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?
    )\.?
    \s+(?P<day>\d{1,2}),\s*(?P<year>\d{4})
    \b""",
    re.IGNORECASE | re.VERBOSE,
)
_MON_MAP = {
    "jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,
    "jul":7,"aug":8,"sep":9,"sept":9,"oct":10,"nov":11,"dec":12
}

def _norm_date_from_match_group(gdict) -> str | None:
    try:
        if {"y","m","d"} <= set(gdict):
            y, mo, d = int(gdict["y"]), int(gdict["m"]), int(gdict["d"])
            return dt.date(y, mo, d).isoformat()
        mon_token = gdict["mon"].lower().rstrip(".")
        if mon_token.startswith("september"): mon_token = "sep"
        if mon_token not in _MON_MAP and mon_token.startswith("sep"): mon_token = "sept"
        mo = _MON_MAP.get(mon_token[:4] if mon_token not in _MON_MAP else mon_token, _MON_MAP.get(mon_token[:3], None))
        y = int(gdict["year"]); d = int(gdict["day"])
        return dt.date(y, mo, d).isoformat() if mo else None
    except Exception:
        return None

def _nearest_date_iso(win_text: str, center_idx: int) -> str | None:
    best = None
    def consider(m):
        nonlocal best
        s = m.start()
        dist = abs(s - center_idx)
        iso = _norm_date_from_match_group(m.groupdict())
        if not iso: return
        if (best is None) or (dist < best[0]):
            best = (dist, iso)
    for m in _DATE_YMD.finditer(win_text): consider(m)
    for m in _DATE_MON.finditer(win_text): consider(m)
    return best[1] if best else None

# ---------- Heuristics ----------
_LETTER_RANK = {c:i for i,c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ", start=1)}
def _version_key(ver: str):
    m = _PAT_F.search((ver or "").upper())
    if not m: return (float("-inf"), float("-inf"))
    num = int(m.group("num"))
    let = (m.group("let") or "").upper()
    return (-num, -_LETTER_RANK.get(let, 0))

def _sort_latest(items):
    def k(e):
        d = e.get("date")
        d_ord = -dt.date.fromisoformat(d).toordinal() if (d and re.match(r"^\d{4}-\d{2}-\d{2}$", d)) else float("inf")
        return (d_ord, _version_key(e.get("version","")))
    return sorted(items, key=k)

def _num_part(ver: str) -> int | None:
    m = _PAT_F.search((ver or "").upper())
    return int(m.group("num")) if m else None

def _filter_outliers(items):
    nums = [n for n in (_num_part(x.get("version","")) for x in items) if n is not None]
    if len(nums) < 2: return items
    nums_sorted = sorted(nums)
    median = nums_sorted[len(nums_sorted)//2]
    filtered = [x for x in items if (_num_part(x.get("version","")) or 0) <= (median + 20)]
    return filtered if filtered else items

# ---------- Root detection ----------
def _bios_root(soup: BeautifulSoup):
    # site shuffled anchors; try multiple
    sel = ",".join([
        "#support-dl-bios",
        "section#support-dl-bios",
        "[id*='support-dl-bios']",
        "#dl", "section#dl", "[id='dl']",
        "[data-section='dl']",
        "[data-module='SupportDL']",
    ])
    root = soup.select_one(sel)
    return root or soup

def _window(txt: str, start: int, end: int, radius: int = 300) -> tuple[str,int]:
    a = max(0, start - radius)
    b = min(len(txt), end + radius)
    return txt[a:b], (start - a)

# ---------- Parsing ----------
def _release_block(control):
    row = control.find_parent("tr")
    if row is not None:
        return row
    block = control
    for _ in range(4):
        if block is None or block.name in {"tbody", "table", "body", "html", "[document]"}:
            break
        if block.select_one(".item-version, [data-label='Version']") is not None:
            return block
        text = block.get_text(" ", strip=True)
        versions = {match.group(0).upper() for match in _PAT_F.finditer(text)}
        if len(versions) == 1 and _nearest_date_iso(text, 0):
            return block
        block = block.parent
    return None

def _parse_versions(html: str):
    soup = BeautifulSoup(html, "html.parser")
    root = _bios_root(soup)
    explicit_bios_section = root is not soup and "bios" in str(root.get("id", "")).lower()
    results = []

    # Prefer elements that have a visible "Download" for BIOS rows/cards
    # Grab anchors/buttons that either link to zip OR are "Download" controls
    anchors = root.select(
        "a[href$='.zip'], a[href*='.zip?'], a.btn, a.button, button, a[href*='FileList']"
    )

    for a in anchors:
        txt = a.get_text(" ", strip=True) or a.get("aria-label", "") or a.get("title", "")
        href = a.get("href","")
        # Skip obvious non-download UI
        if not href and "download" not in txt.lower(): 
            continue

        # Never widen a release row to the whole table: F1 can otherwise borrow
        # F12's date, including through a plain substring search for "F1".
        block = _release_block(a)
        if block is None:
            continue
        blk_text = block.get_text(" ", strip=True)

        low = blk_text.lower()
        href_path = urlsplit(href or "").path
        href_low = href_path.lower()
        is_bios_download = (
            "/filelist/bios/" in href_low
            or "filelist/bios" in href_low
            or "_bios_" in href_low
        )
        if "/filelist/" in href_low and "/filelist/bios/" not in href_low:
            continue
        # Require a BIOS context around the control to avoid grabbing drivers/utilities
        if not explicit_bios_section and ("bios" not in low) and ("uefi" not in low) and not is_bios_download:
            continue

        # The explicit version/date fields are authoritative. Legacy cards may
        # identify the version in the archive filename or a single visible token.
        version_cell = block.select_one(".item-version, [data-label='Version']")
        version_text = version_cell.get_text(" ", strip=True) if version_cell is not None else ""
        m = _PAT_F.search(version_text)
        if not m and version_cell is not None:
            continue
        if not m:
            matches = list(_PAT_F.finditer(href_path.rsplit("/", 1)[-1]))
            m = matches[-1] if matches else None
        if not m:
            matches = list(_PAT_F.finditer(blk_text))
            if len({match.group(0).upper() for match in matches}) == 1:
                m = matches[0]
        if not m:
            continue
        ver = m.group(0).upper()

        date_cell = block.select_one(".item-date, [data-label='Date']")
        if date_cell is not None:
            date_iso = _nearest_date_iso(date_cell.get_text(" ", strip=True), 0)
        else:
            # Exact token matching keeps F1 distinct from F10/F11/F12/F13.
            token = next((match for match in _PAT_F.finditer(blk_text)
                          if match.group(0).upper() == ver), None)
            date_iso = _nearest_date_iso(blk_text, token.start() if token else 0)
        if not date_iso:
            continue

        # Mark Beta tag if it appears near the block
        beta_text = version_text.lower() if version_cell is not None else low
        if ("beta" in beta_text) and ("BETA" not in ver):
            ver = f"{ver} (Beta version)"

        results.append({"version": ver, "date": date_iso})

    # Deduplicate (first occurrence wins)
    seen, uniq = set(), []
    for it in results:
        key = (it["version"].upper(), it.get("date"))
        if key in seen: continue
        seen.add(key); uniq.append(it)

    # Prune outliers and sort date-first
    uniq = _filter_outliers(uniq)
    return _sort_latest(uniq)

def _is_block(html: str) -> bool:
    t = (html or "").lower()
    if "access denied" in t or "you have been blocked" in t:
        return True
    if "attention required" in t and "cloudflare" in t:
        return True
    if "security service" in t and ("blocked" in t or "forbidden" in t):
        return True
    if "forbidden" in t and ("403" in t or "gigabyte.com" in t):
        return True
    if "please enable javascript" in t and ("checking your browser" in t or "verify" in t):
        return True
    if "captcha" in t and any(
        phrase in t
        for phrase in (
            "complete the captcha",
            "captcha verification",
            "verify you are human",
            "are you human",
        )
    ):
        return True
    return False

# ---------- Fetch with Playwright ----------
def _http_session():
    session = requests.Session()
    session.headers.update({"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"})
    return session

def _fetch_with_http(session, url: str):
    response = session.get(url, timeout=(5, 12))
    _save_html_if_requested(url, response.text)
    response.raise_for_status()
    return response.text

def _save_html_if_requested(url: str, html: str):
    save_html = bool(os.getenv("GIGABYTE_SAVE_HTML"))
    if not save_html:
        return
    debug_dir = Path("cache/gigabyte-debug")
    debug_dir.mkdir(parents=True, exist_ok=True)
    fname = re.sub(r"[^A-Za-z0-9._-]+", "_", url)[:120] + ".html"
    (debug_dir / fname).write_text(html, encoding="utf-8")

def _open_context(playwright, headful: bool):
    if headful:
        profile_dir = os.getenv("GIGABYTE_PROFILE_DIR", "cache/gigabyte-profile")
        ctx = playwright.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            headless=False,
            viewport={"width": 1366, "height": 900},
            user_agent=_UA,
            locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
            args=["--disable-blink-features=AutomationControlled"],
        )
        _block_heavy_assets(ctx)
        return ctx, None, ctx.new_page()

    browser = playwright.chromium.launch(
        headless=True,
        args=["--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage"],
    )
    ctx = browser.new_context(
        user_agent=_UA,
        locale="en-US",
        viewport={"width": 1366, "height": 900},
        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
    )
    _block_heavy_assets(ctx)
    return ctx, browser, ctx.new_page()

def _block_heavy_assets(ctx):
    tracker_hosts = (
        "doubleclick.net",
        "google-analytics.com",
        "googleadservices.com",
        "googletagmanager.com",
    )

    def route_handler(route):
        request_url = route.request.url.lower()
        if (
            route.request.resource_type in {"image", "media", "font"}
            or any(host in request_url for host in tracker_hosts)
        ):
            route.abort()
        else:
            route.continue_()
    ctx.route("**/*", route_handler)

def _close_context(ctx, browser):
    try:
        ctx.close()
    except Exception:
        pass
    try:
        if browser:
            browser.close()
    except Exception:
        pass

def _fetch_with_page(page, url: str):
    timeout_ms = int(os.getenv("GIGABYTE_TIMEOUT_MS", "30000"))
    navigation_timed_out = False
    response = None
    try:
        response = page.goto(url, wait_until="commit", timeout=timeout_ms)
    except PlaywrightTimeoutError:
        # Gigabyte can leave third-party requests hanging after the useful page
        # content has arrived. Continue and inspect that content before failing.
        navigation_timed_out = True

    if response is not None and response.status >= 400:
        _save_html_if_requested(url, page.content())
        raise RuntimeError(f"http:{response.status} Gigabyte support request failed")

    def ready_html():
        html = page.content()
        if _is_block(html):
            _save_html_if_requested(url, html)
            raise RuntimeError("block-page")
        if len(_parse_versions(html)) >= 2:
            _save_html_if_requested(url, html)
            return html
        return None

    html = ready_html()
    if html is not None:
        return html
    try:
        page.wait_for_selector("tr.item-group .item-version", state="attached", timeout=5000)
    except PlaywrightTimeoutError:
        pass
    html = ready_html()
    if html is not None:
        return html

    # Cookies/consent (best-effort)
    for sel in ("text=Accept All", "text=I Agree", "text=Accept", "button:has-text('Accept')"):
        try:
            control = page.locator(sel).first
            if control.is_visible():
                control.click(timeout=1200)
                break
        except Exception:
            pass

    # Open Downloads/BIOS area. The site uses a generic #dl area with a BIOS filter/tab.
    tried = False
    for sel in (
        "a[href*='#support-dl-bios']",
        "a[href*='#dl']",
        "button[role='tab']:has-text('BIOS')",
        "a[role='tab']:has-text('BIOS')",
        "text=/\\bBIOS\\b/i",
    ):
        try:
            control = page.locator(sel).first
            if control.is_visible():
                control.click(timeout=1200)
                tried = True
                break
        except Exception:
            pass

    # If not clicked, at least scroll a bit to trigger lazy loads.
    if not tried:
        page.mouse.wheel(0, 1200)

    try:
        page.wait_for_selector(
            "tr.item-group .item-date, #support-dl-bios a[href*='FileList']",
            state="attached", timeout=8000,
        )
    except PlaywrightTimeoutError:
        pass
    html = page.content()
    _save_html_if_requested(url, html)
    if navigation_timed_out and len(html) < 10_000:
        raise RuntimeError("navigation timeout before usable content loaded")
    return html

def _fetch_with_fresh_page(ctx, url: str):
    page = ctx.new_page()
    try:
        return _fetch_with_page(page, url)
    finally:
        try:
            page.close()
        except Exception:
            pass

def _fetch_with_playwright(url: str, headful: bool):
    with sync_playwright() as p:
        ctx, browser, page = _open_context(p, headful)
        try:
            return _fetch_with_page(page, url)
        finally:
            _close_context(ctx, browser)

def _format_attempt_error(mode: str, err) -> str:
    msg = str(err).replace("\r", " ").replace("\n", " ").strip()
    return f"{mode}:{msg[:120]}"

def _combined_attempt_errors(errors: list[str], fallback: str) -> str:
    unique = []
    for err in errors:
        if err and err not in unique:
            unique.append(err)
    return "; ".join(unique[-4:]) or fallback

def _latest_two_with_fetchers(model: str, override_url: str = None, *, fetch_http=None, fetch_headless=None, fetch_headful=None):
    urls = [override_url] if override_url else list(_candidates(model))
    force_headful = _env_flag("GIGABYTE_FORCE_HEADFUL")
    last_err = None
    errors = []
    started = time.perf_counter()
    attempts = 0

    def success(items, url, mode):
        return {"vendor": "GIGABYTE", "model": model, "url": url,
                "versions": items[:2], "ok": True, "fetch_mode": mode,
                "fetch_seconds": round(time.perf_counter() - started, 3), "fetch_attempts": attempts}

    for base in urls:
        for url in _variants(base):
            if not force_headful and fetch_http:
                try:
                    attempts += 1
                    html = fetch_http(url)
                    if _is_block(html):
                        raise RuntimeError("block-page(http)")
                    items = _parse_versions(html)
                    if len(items) >= 2:
                        return success(items, url, "http")
                    last_err = "http:incomplete-bios-list"
                    errors.append(last_err)
                except Exception as e:
                    last_err = _format_attempt_error("http", e)
                    errors.append(last_err)
            if not force_headful and fetch_headless:
                try:
                    attempts += 1
                    html = fetch_headless(url)
                    if _is_block(html): raise RuntimeError("block-page(headless)")
                    items = _parse_versions(html)
                    if items:
                        return success(items, url, "headless")
                    last_err = "headless:parse:no-versions"
                    errors.append(last_err)
                except Exception as e:
                    last_err = _format_attempt_error("headless", e)
                    errors.append(last_err)

            headful_attempts = max(1, int(os.getenv("GIGABYTE_HEADFUL_ATTEMPTS", "2")))
            for attempt in range(1, headful_attempts + 1):
                mode = "headful" if headful_attempts == 1 else f"headful#{attempt}"
                try:
                    attempts += 1
                    html = fetch_headful(url)
                    if _is_block(html):
                        raise RuntimeError("block-page(headful)")
                    items = _parse_versions(html)
                    if items:
                        return success(items, url, "headful")
                    last_err = f"{mode}:parse:no-versions"
                    errors.append(last_err)
                except Exception as e:
                    last_err = _format_attempt_error(mode, e)
                    errors.append(last_err)

                if any(reason in (last_err or "") for reason in ("block-page", "http:403", "http:404")):
                    break
                if attempt < headful_attempts:
                    time.sleep(1.0)

    return {
        "vendor":"GIGABYTE","model":model,"url":urls[0] if urls else "",
        "versions":[], "ok":False, "error": _combined_attempt_errors(errors, last_err or "fetch/parse failed")[:240],
        "fetch_mode": "failed", "fetch_seconds": round(time.perf_counter() - started, 3), "fetch_attempts": attempts,
    }

# ---------- Public API ----------
def latest_two(model: str, override_url: str = None):
    force_headful = _env_flag("GIGABYTE_FORCE_HEADFUL")
    with _http_session() as session:
        return _latest_two_with_fetchers(
            model,
            override_url=override_url,
            fetch_http=(lambda url: _fetch_with_http(session, url)) if _env_flag("GIGABYTE_HTTP_FIRST", True) else None,
            fetch_headless=None if force_headful else (lambda url: _fetch_with_playwright(url, headful=False)),
            fetch_headful=lambda url: _fetch_with_playwright(url, headful=True),
        )

def latest_many(items):
    results = []
    try_headless = _env_flag("GIGABYTE_BATCH_TRY_HEADLESS", default=True)
    force_headful = _env_flag("GIGABYTE_FORCE_HEADFUL")

    with _http_session() as session, ExitStack() as stack:
        p = None
        headless_ctx = headless_browser = headless_page = None
        headful_ctx = headful_browser = headful_page = None

        try:
            def engine():
                nonlocal p
                if p is None:
                    p = stack.enter_context(sync_playwright())
                return p

            def fetch_headless(url: str):
                nonlocal headless_ctx, headless_browser, headless_page
                if headless_ctx is None:
                    headless_ctx, headless_browser, headless_page = _open_context(engine(), headful=False)
                    headless_page.close()
                    headless_page = None
                return _fetch_with_fresh_page(headless_ctx, url)

            def fetch_headful(url: str):
                nonlocal headful_ctx, headful_browser, headful_page
                if headful_ctx is None:
                    headful_ctx, headful_browser, headful_page = _open_context(engine(), headful=True)
                    headful_page.close()
                    headful_page = None
                return _fetch_with_fresh_page(headful_ctx, url)

            for item in items:
                model = str(item.get("model") or "").strip()
                override_url = item.get("url")
                try:
                    results.append(_latest_two_with_fetchers(
                        model,
                        override_url=override_url,
                        fetch_http=(lambda url: _fetch_with_http(session, url)) if _env_flag("GIGABYTE_HTTP_FIRST", True) else None,
                        fetch_headless=None if (force_headful or not try_headless) else fetch_headless,
                        fetch_headful=fetch_headful,
                    ))
                except Exception as e:
                    results.append({
                        "vendor":"GIGABYTE","model":model,"url":override_url or "",
                        "versions":[], "ok":False, "error": str(e)[:200]
                    })
                result = results[-1]
                print(f"[gigabyte] {model}: {'ok' if result.get('ok') else 'failed'}; "
                      f"{result.get('fetch_seconds', 0):.3f}s; {result.get('fetch_mode', 'failed')}; "
                      f"{result.get('fetch_attempts', 0)} attempts", file=sys.stderr, flush=True)
        finally:
            if headless_ctx:
                _close_context(headless_ctx, headless_browser)
            if headful_ctx:
                _close_context(headful_ctx, headful_browser)

    return results
def latest_one(model: str, override_url: str = None):
    res = latest_two(model, override_url=override_url)
    if res.get("ok") and res.get("versions"):
        res["versions"] = res["versions"][:1]
    return res

__all__ = ["latest_two", "latest_one", "latest_many"]

# ---------- CLI ----------
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="GIGABYTE BIOS scraper (prints only the 'versions' list)")
    ap.add_argument("model", help="GIGABYTE model (e.g., 'B650 AORUS ELITE AX')")
    ap.add_argument("--url", dest="url", help="Override support URL (use support or BIOS tab URL)", default=None)
    args = ap.parse_args()

    res = latest_two(args.model, override_url=args.url)
    print(json.dumps(res.get("versions", []), ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("ok") else 1)
