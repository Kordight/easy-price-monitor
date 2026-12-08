"""
Anomaly Page Snapshot & Screenshot Module for Easy Price Monitor

This module captures forensic snapshots of product pages when a price anomaly is detected:
- Visual page screenshot (PNG) via headless Chromium (Playwright or system Chrome/Chromium CLI)
- Raw HTML snapshot (.html) from the scraper response (or rendered DOM fallback)
- Structured diagnostic metadata (.json) including anomaly heuristic signals

All capture operations degrade gracefully so an unavailable browser or transient network
error never blocks sending the email alert.
"""
from datetime import datetime
from html import escape as html_escape
import json
import os
import re
import shutil
import subprocess
import unicodedata
from urllib.parse import urlparse


DEFAULT_SNAPSHOT_CONFIG = {
    "bEnableSnapshots": True,
    "outputDir": "snapshots",
    "captureScreenshot": True,
    "saveHtmlSnapshot": True,
    "saveMetadata": True,
    "screenshotDelivery": "inline",  # "inline", "attachment", or "both"
    "attachHtmlSnapshot": False,
    "fullPage": False,
    "viewportWidth": 1366,
    "viewportHeight": 900,
    "timeoutMs": 20000,
    "waitAfterLoadMs": 1500,
    "maxSnapshotsToKeep": 100,
}

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_ANTIBOT_MARKERS = (
    "just a moment",
    "attention required",
    "access denied",
    "verify you are human",
    "cf-browser-verification",
    "challenge-platform",
    "g-recaptcha",
    "hcaptcha",
)

_OUT_OF_STOCK_MARKERS = (
    "produkt archiwalny",
    "produkt wycofany",
    "towar niedostępny",
    "produkt niedostępny",
    "chwilowo niedostępny",
    "brak w magazynie",
    "wyprzedany",
    "powiadom o dostępności",
    "out of stock",
)

_INSTALLMENT_MARKERS = (
    "raty",
    "rata",
    "miesięcznie",
    "/mies",
    "/mc",
    "rrso",
    "installment",
)

_COOKIE_DISMISS_SELECTORS = (
    "#onetrust-accept-btn-handler",
    "button[data-name='acceptAll']",
    "button:has-text('W porządku')",
    "button:has-text('Akceptuj wszystko')",
    "button:has-text('Akceptuję')",
    "button:has-text('Zgadzam się')",
    "button:has-text('Accept all')",
)


def _log(level, message):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {message}")


def get_snapshot_config(alerts_config=None):
    """
    Returns merged snapshot configuration using defaults for any omitted keys.
    """
    config = dict(DEFAULT_SNAPSHOT_CONFIG)
    if isinstance(alerts_config, dict):
        user_cfg = alerts_config.get("snapshot")
        if isinstance(user_cfg, dict):
            config.update(user_cfg)

    delivery = str(config.get("screenshotDelivery", "inline")).lower()
    if delivery not in ("inline", "attachment", "both"):
        delivery = "inline"
    config["screenshotDelivery"] = delivery
    return config


def sanitize_filename_part(value, max_length=50):
    """
    Converts an arbitrary string (e.g., product or shop name) into a safe filename slug.
    """
    if not value:
        return "unknown"
    normalized = unicodedata.normalize("NFKD", str(value))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")
    if not slug:
        return "item"
    return slug[:max_length].rstrip("_") or "item"


def _extract_title_from_html(html_content):
    if not html_content:
        return ""
    match = re.search(r"<title[^>]*>(.*?)</title>", html_content, re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1)).strip()


def _is_meaningful_redirect(requested_url, final_url):
    if not requested_url or not final_url:
        return False
    req = urlparse(requested_url)
    fin = urlparse(final_url)
    req_host = (req.netloc or "").lower().removeprefix("www.")
    fin_host = (fin.netloc or "").lower().removeprefix("www.")
    req_path = (req.path or "").rstrip("/")
    fin_path = (fin.path or "").rstrip("/")
    return req_host != fin_host or req_path != fin_path


def _strip_html_for_text_scan(html_content):
    if not html_content:
        return ""
    without_scripts = re.sub(
        r"<(script|style|noscript)[^>]*>.*?</\1>",
        " ",
        html_content,
        flags=re.IGNORECASE | re.DOTALL,
    )
    without_tags = re.sub(r"<[^>]+>", " ", without_scripts)
    return re.sub(r"\s+", " ", without_tags).lower()


def analyze_anomaly_signals(change, scrape_context=None):
    """
    Inspects price change metrics and scraped page context to surface diagnostic signals
    that help distinguish a real promotion from a scraping/availability artifact.

    Returns:
        Dictionary with 'signals' (list[str]), 'likely_false_positive' (bool),
        'redirected' (bool), and 'page_title' (str).
    """
    change = change or {}
    ctx = scrape_context or {}

    signals = []
    strong_false_positive = False

    price = change.get("price")
    percent_change = change.get("percent_change")

    try:
        if price is not None and float(price) <= 0:
            signals.append("Non-positive price detected (<= 0)")
            strong_false_positive = True
    except (TypeError, ValueError):
        pass

    try:
        if percent_change is not None and abs(float(percent_change)) >= 95:
            signals.append("Extreme price swing (>= 95%) — verify screenshot before acting")
    except (TypeError, ValueError):
        pass

    status_code = ctx.get("status_code")
    if status_code is not None and status_code != 200:
        signals.append(f"Unexpected HTTP status code: {status_code}")
        strong_false_positive = True

    requested_url = ctx.get("requested_url") or change.get("product_url") or ""
    final_url = ctx.get("final_url") or requested_url
    redirected = _is_meaningful_redirect(requested_url, final_url)
    if redirected:
        signals.append(f"Page redirected to a different path/domain: {final_url}")
        strong_false_positive = True

    raw_price = ctx.get("raw_price") or ""
    raw_price_lower = str(raw_price).lower()
    if any(marker in raw_price_lower for marker in _INSTALLMENT_MARKERS):
        signals.append(f"Extracted price text looks like an installment/monthly rate ({raw_price})")
        strong_false_positive = True

    html_content = ctx.get("html") or ""
    page_title = ctx.get("page_title") or _extract_title_from_html(html_content)
    title_lower = page_title.lower()
    html_lower = html_content.lower()

    if any(marker in title_lower or marker in html_lower for marker in _ANTIBOT_MARKERS):
        signals.append("Anti-bot / CAPTCHA / Cloudflare challenge markers detected on page")
        strong_false_positive = True

    visible_text = _strip_html_for_text_scan(html_content)
    matched_oos = [m for m in _OUT_OF_STOCK_MARKERS if m in visible_text]
    if matched_oos:
        signals.append(f"Out-of-stock / archived indicator found ({matched_oos[0]})")
        strong_false_positive = True

    return {
        "signals": signals,
        "likely_false_positive": strong_false_positive,
        "redirected": redirected,
        "page_title": page_title,
    }


def _inject_base_href(html_content, base_url):
    if not html_content or not base_url:
        return html_content or ""
    if re.search(r"<base\b", html_content, re.IGNORECASE):
        return html_content
    safe_base = html_escape(base_url, quote=True)
    base_tag = f'<base href="{safe_base}">'
    if re.search(r"<head[^>]*>", html_content, re.IGNORECASE):
        return re.sub(
            r"(<head[^>]*>)",
            rf"\1{base_tag}",
            html_content,
            count=1,
            flags=re.IGNORECASE,
        )
    return base_tag + html_content


def _find_system_chromium():
    for binary in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        path = shutil.which(binary)
        if path:
            return path
    return None


def _dismiss_cookie_banners(page):
    for selector in _COOKIE_DISMISS_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.is_visible(timeout=500):
                locator.click(timeout=1000)
                page.wait_for_timeout(300)
                return
        except Exception:
            continue


def _capture_with_playwright(url, html_content, screenshot_path, config):
    """
    Captures a PNG screenshot using Playwright headless Chromium.

    Tries live navigation first when URL is present; falls back to rendering the
    captured HTML snapshot if live navigation fails or hits an anti-bot block.

    Returns:
        Tuple of (capture_mode, rendered_html_or_none, error_or_none)
    """
    from playwright.sync_api import sync_playwright

    timeout_ms = int(config.get("timeoutMs", 20000))
    wait_after_ms = int(config.get("waitAfterLoadMs", 1500))
    viewport = {
        "width": int(config.get("viewportWidth", 1366)),
        "height": int(config.get("viewportHeight", 900)),
    }
    full_page = bool(config.get("fullPage", False))

    with sync_playwright() as p:
        browser = None
        launch_args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        try:
            browser = p.chromium.launch(headless=True, args=launch_args)
        except Exception as bundled_err:
            system_chrome = _find_system_chromium()
            if not system_chrome:
                raise bundled_err
            browser = p.chromium.launch(
                headless=True,
                executable_path=system_chrome,
                args=launch_args,
            )

        try:
            context = browser.new_context(
                viewport=viewport,
                locale="pl-PL",
                user_agent=DEFAULT_USER_AGENT,
            )
            page = context.new_page()
            live_error = None

            if url:
                try:
                    response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    if wait_after_ms > 0:
                        page.wait_for_timeout(wait_after_ms)
                    _dismiss_cookie_banners(page)

                    live_status = response.status if response else None
                    live_title = (page.title() or "").lower()
                    blocked = (
                        (live_status is not None and live_status in (403, 429, 503))
                        or any(marker in live_title for marker in _ANTIBOT_MARKERS)
                    )
                    if blocked and html_content:
                        live_error = f"Live capture blocked (status={live_status}, title={live_title!r})"
                    else:
                        page.screenshot(path=screenshot_path, full_page=full_page)
                        rendered_html = None
                        if not html_content:
                            try:
                                rendered_html = page.content()
                            except Exception:
                                rendered_html = None
                        return "live", rendered_html, None
                except Exception as exc:
                    live_error = str(exc)

            if html_content:
                prepared_html = _inject_base_href(html_content, url)
                page.set_content(prepared_html, wait_until="domcontentloaded", timeout=timeout_ms)
                page.wait_for_timeout(min(wait_after_ms, 500))
                page.screenshot(path=screenshot_path, full_page=full_page)
                return "html_fallback", None, None

            return "none", None, live_error or "No URL or HTML content available for screenshot"
        finally:
            browser.close()


def _capture_with_chrome_cli(url, html_path, screenshot_path, config):
    """
    Fallback screenshot capture using system Chrome/Chromium CLI when Playwright is unavailable.
    """
    chrome_bin = _find_system_chromium()
    if not chrome_bin:
        return "none", "Neither Playwright nor system Chrome/Chromium is available"

    target = url or (f"file://{os.path.abspath(html_path)}" if html_path else None)
    if not target:
        return "none", "No URL or HTML snapshot available for Chrome CLI screenshot"

    width = int(config.get("viewportWidth", 1366))
    height = int(config.get("viewportHeight", 900))
    timeout_sec = max(5, int(config.get("timeoutMs", 20000)) // 1000 + 5)

    cmd = [
        chrome_bin,
        "--headless",
        "--disable-gpu",
        "--no-sandbox",
        "--hide-scrollbars",
        f"--window-size={width},{height}",
        f"--screenshot={os.path.abspath(screenshot_path)}",
        target,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
    if result.returncode == 0 and os.path.exists(screenshot_path) and os.path.getsize(screenshot_path) > 0:
        return "chrome_cli", None
    err_detail = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()
    return "none", f"Chrome CLI screenshot failed: {err_detail[:300]}"


def _prune_old_snapshots(output_dir, max_keep):
    """
    Removes oldest snapshot artifacts when the directory exceeds max_keep snapshot bases.
    """
    if not max_keep or max_keep <= 0 or not os.path.isdir(output_dir):
        return
    try:
        groups = {}
        for name in os.listdir(output_dir):
            full_path = os.path.join(output_dir, name)
            if not os.path.isfile(full_path):
                continue
            stem, ext = os.path.splitext(name)
            if ext.lower() not in (".png", ".html", ".json"):
                continue
            mtime = os.path.getmtime(full_path)
            if stem not in groups or mtime > groups[stem][0]:
                groups[stem] = (mtime, groups.get(stem, (0, []))[1] + [full_path])
            else:
                groups[stem][1].append(full_path)

        if len(groups) <= max_keep:
            return

        sorted_stems = sorted(groups.items(), key=lambda item: item[1][0], reverse=True)
        for _, (_, paths) in sorted_stems[max_keep:]:
            for path in paths:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except Exception as exc:
        _log("WARNING", f"Snapshot retention cleanup failed: {exc}")


def capture_page_snapshot(
    url,
    product_name,
    shop_name,
    change=None,
    scrape_context=None,
    snapshot_config=None,
):
    """
    Captures a forensic anomaly snapshot (PNG screenshot, raw HTML, and JSON metadata)
    for a product page at the moment an anomaly is detected.

    Args:
        url: Product page URL
        product_name: Name of the monitored product
        shop_name: Name of the shop
        change: Optional price change dictionary
        scrape_context: Optional dictionary captured during scraping (raw HTML, status, raw_price, etc.)
        snapshot_config: Optional snapshot configuration dictionary

    Returns:
        Dictionary with snapshot paths, capture status, diagnostics, and error details if any.
    """
    config = dict(DEFAULT_SNAPSHOT_CONFIG)
    if isinstance(snapshot_config, dict):
        config.update(snapshot_config)

    captured_at = datetime.now()
    timestamp_slug = captured_at.strftime("%Y%m%d_%H%M%S_%f")
    output_dir = config.get("outputDir") or "snapshots"

    ctx = scrape_context or {}
    effective_url = url or ctx.get("final_url") or ctx.get("requested_url") or ""
    analysis = analyze_anomaly_signals(change, ctx)

    result = {
        "captured_at": captured_at.isoformat(),
        "capture_mode": "none",
        "screenshot_path": None,
        "screenshot_size_bytes": None,
        "html_path": None,
        "metadata_path": None,
        "screenshot_error": None,
        "page_title": analysis["page_title"],
        "requested_url": ctx.get("requested_url") or effective_url,
        "final_url": ctx.get("final_url") or effective_url,
        "redirected": analysis["redirected"],
        "status_code": ctx.get("status_code"),
        "raw_price": ctx.get("raw_price"),
        "selector": ctx.get("selector"),
        "signals": analysis["signals"],
        "likely_false_positive": analysis["likely_false_positive"],
    }

    if not config.get("bEnableSnapshots", True):
        return result

    try:
        os.makedirs(output_dir, exist_ok=True)
    except Exception as exc:
        result["screenshot_error"] = f"Failed to create snapshot directory '{output_dir}': {exc}"
        _log("WARNING", result["screenshot_error"])
        return result

    shop_slug = sanitize_filename_part(shop_name, max_length=25)
    product_slug = sanitize_filename_part(product_name, max_length=45)
    base_name = f"{timestamp_slug}_{shop_slug}_{product_slug}"

    html_content = ctx.get("html")
    html_path = os.path.join(output_dir, f"{base_name}.html")
    screenshot_path = os.path.join(output_dir, f"{base_name}.png")
    metadata_path = os.path.join(output_dir, f"{base_name}.json")

    # 1) Save raw HTML captured at scrape time (if available)
    if config.get("saveHtmlSnapshot", True) and html_content:
        try:
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(html_content)
            result["html_path"] = html_path
        except Exception as exc:
            _log("WARNING", f"Failed to write HTML snapshot {html_path}: {exc}")

    # 2) Capture visual screenshot
    if config.get("captureScreenshot", True):
        capture_mode = "none"
        rendered_html = None
        error_msg = None

        try:
            capture_mode, rendered_html, error_msg = _capture_with_playwright(
                effective_url, html_content, screenshot_path, config
            )
        except ImportError:
            _log("WARNING", "Playwright is not installed; attempting Chrome/Chromium CLI fallback")
            try:
                capture_mode, error_msg = _capture_with_chrome_cli(
                    effective_url, result["html_path"], screenshot_path, config
                )
            except Exception as cli_exc:
                capture_mode = "none"
                error_msg = f"Chrome CLI fallback failed: {cli_exc}"
        except Exception as pw_exc:
            _log("WARNING", f"Playwright screenshot failed ({pw_exc}); attempting Chrome/Chromium CLI fallback")
            try:
                capture_mode, cli_err = _capture_with_chrome_cli(
                    effective_url, result["html_path"], screenshot_path, config
                )
                error_msg = cli_err if capture_mode == "none" else None
            except Exception as cli_exc:
                capture_mode = "none"
                error_msg = f"Playwright failed ({pw_exc}); Chrome CLI failed ({cli_exc})"

        result["capture_mode"] = capture_mode
        if capture_mode != "none" and os.path.exists(screenshot_path) and os.path.getsize(screenshot_path) > 0:
            result["screenshot_path"] = screenshot_path
            result["screenshot_size_bytes"] = os.path.getsize(screenshot_path)
            _log(
                "INFO",
                f"Anomaly screenshot captured ({capture_mode}, {result['screenshot_size_bytes']} bytes): {screenshot_path}",
            )
        else:
            result["screenshot_error"] = error_msg or "Screenshot file was not created"
            _log("WARNING", f"Could not capture anomaly screenshot for {product_name}: {result['screenshot_error']}")

        # If we didn't have scraper HTML, save rendered DOM HTML captured by Playwright
        if config.get("saveHtmlSnapshot", True) and not result["html_path"] and rendered_html:
            try:
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(rendered_html)
                result["html_path"] = html_path
                if not result["page_title"]:
                    result["page_title"] = _extract_title_from_html(rendered_html)
            except Exception as exc:
                _log("WARNING", f"Failed to write rendered HTML snapshot {html_path}: {exc}")

    # 3) Save forensic metadata JSON
    if config.get("saveMetadata", True):
        metadata_payload = {
            "product_name": product_name,
            "shop_name": shop_name,
            "price": change.get("price") if isinstance(change, dict) else None,
            "previous_price": change.get("previous_price") if isinstance(change, dict) else None,
            "price_diff": change.get("price_diff") if isinstance(change, dict) else None,
            "percent_change": change.get("percent_change") if isinstance(change, dict) else None,
            "currency": change.get("currency", "PLN") if isinstance(change, dict) else "PLN",
            "anomaly_threshold": change.get("anomaly_threshold") if isinstance(change, dict) else None,
            "timestamp": str(change.get("timestamp")) if isinstance(change, dict) and change.get("timestamp") else None,
            "previous_timestamp": (
                str(change.get("previous_timestamp"))
                if isinstance(change, dict) and change.get("previous_timestamp")
                else None
            ),
            "snapshot": result,
        }
        try:
            with open(metadata_path, "w", encoding="utf-8") as f:
                json.dump(metadata_payload, f, indent=2, ensure_ascii=False, default=str)
            result["metadata_path"] = metadata_path
        except Exception as exc:
            _log("WARNING", f"Failed to write snapshot metadata {metadata_path}: {exc}")

    _prune_old_snapshots(output_dir, config.get("maxSnapshotsToKeep", 100))
    return result
