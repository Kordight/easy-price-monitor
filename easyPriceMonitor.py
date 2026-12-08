"""
Easy Price Monitor - Main Application Script

This script monitors product prices from various online stores and saves the data
to CSV files and/or MySQL database. It supports email alerts for significant price
changes and price anomalies (with page snapshots and screenshots), and can be
scheduled to run automatically.

The script uses a plugin-based architecture for supporting different online stores,
making it easy to add new retailers. Currently supports Polish tech stores like
X-Kom and MediaExpert.

Usage:
    python easyPriceMonitor.py --handlers [csv,mysql]
    
Example:
    python easyPriceMonitor.py --handlers csv mysql --notify
"""
from datetime import datetime, timedelta
import argparse
import random
from time import sleep

from pricephraser.core import get_price_with_context
from storage import (
    STORAGE_HANDLERS,
    get_changes_mysql,
    get_changes_csv,
    get_product_id_by_name_mysql,
)
from visualization import PLOT_HANDLERS
from utils import load_products, load_app_config
from notifier import send_email_alert
from snapshot import analyze_anomaly_signals, capture_page_snapshot, get_snapshot_config

PRODUCTS_FILE = "products.json"
DATABASE_CONFIG_FILE = "mysql_config.json"
DEFAULT_APP_CONFIG = "easyPrice_monitor_config.json"


def sleep_with_log(interval):
    """
    Implements a random sleep delay between product scraping to avoid overwhelming the server.
    
    Args:
        interval: Dictionary containing 'minIntervalSeconds' and 'maxInterval' keys
    """
    time_to_wait = random.randint(interval["minIntervalSeconds"], interval["maxInterval"])
    wait_until = datetime.now() + timedelta(seconds=time_to_wait)
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Waiting {time_to_wait}s until {wait_until.strftime('%Y-%m-%d %H:%M:%S')}")
    sleep(time_to_wait)


def evaluate_alerts(
    all_changes,
    percent_threshold,
    anomaly_threshold,
    notify_products,
    anomaly_products,
    scrape_contexts=None,
    snapshot_config=None,
):
    """
    Filters price changes against regular and anomaly thresholds, enriches anomaly
    alerts with diagnostic metadata, and captures page snapshots/screenshots for anomalies.

    Args:
        all_changes: List of unique price change dictionaries
        percent_threshold: Minimum absolute percentage change for normal alerts
        anomaly_threshold: Minimum absolute percentage change for anomaly alerts
        notify_products: Set of product names with notify_on_change enabled
        anomaly_products: Set of product names with notify_on_anomaly enabled
        scrape_contexts: Optional dict mapping (product_name, shop_name) -> scrape context
        snapshot_config: Optional merged snapshot configuration dictionary

    Returns:
        List of alert dictionaries ready to be passed to send_email_alert
    """
    alerts = []
    scrape_contexts = scrape_contexts or {}
    snap_cfg = snapshot_config if snapshot_config is not None else get_snapshot_config(None)

    for change in all_changes:
        percent = change.get("percent_change")
        price_diff = change.get("price_diff")
        if percent is None:
            continue

        percent_float = float(percent)
        diff_float = float(price_diff) if price_diff is not None else 0.0
        direction = "↑" if diff_float > 0 else "↓" if diff_float < 0 else "→"
        print(
            f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Price change detected: "
            f"{change['product_name']} at {change['shop_name']}: "
            f"{diff_float:+.2f} PLN ({percent_float:+.2f}%) {direction} "
            f"Current: {change['price']} PLN"
        )

        absolute_percent = abs(percent_float)
        is_anomaly = (
            absolute_percent >= anomaly_threshold
            and change.get("product_name") in anomaly_products
        )

        if not is_anomaly and absolute_percent < percent_threshold:
            print(
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Below threshold: "
                f"{absolute_percent:.2f}% < {percent_threshold}%"
            )
            continue

        if is_anomaly or change.get("product_name") in notify_products:
            alert_item = dict(change)
            alert_item["is_anomaly"] = is_anomaly
            alert_item["percent_threshold"] = percent_threshold
            alert_item["detected_at"] = datetime.now().isoformat()

            if alert_item.get("previous_price") is None:
                try:
                    alert_item["previous_price"] = round(float(alert_item["price"]) - diff_float, 2)
                except (KeyError, TypeError, ValueError):
                    pass

            if is_anomaly:
                alert_item["anomaly_threshold"] = anomaly_threshold
                print(
                    f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ALERT] Anomaly detected for {change['product_name']}: "
                    f"{absolute_percent:.2f}% >= {anomaly_threshold}%"
                )

                ctx = scrape_contexts.get((change["product_name"], change["shop_name"]))
                target_url = (
                    alert_item.get("product_url")
                    or (ctx.get("final_url") if ctx else "")
                    or (ctx.get("requested_url") if ctx else "")
                )

                if snap_cfg.get("bEnableSnapshots", True):
                    print(
                        f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Capturing anomaly page snapshot for "
                        f"{change['product_name']} at {change['shop_name']}"
                    )
                    alert_item["snapshot"] = capture_page_snapshot(
                        url=target_url,
                        product_name=change["product_name"],
                        shop_name=change["shop_name"],
                        change=alert_item,
                        scrape_context=ctx,
                        snapshot_config=snap_cfg,
                    )
                else:
                    analysis = analyze_anomaly_signals(alert_item, ctx)
                    alert_item["snapshot"] = {
                        "captured_at": alert_item["detected_at"],
                        "capture_mode": "disabled",
                        "screenshot_path": None,
                        "html_path": None,
                        "metadata_path": None,
                        "screenshot_error": None,
                        "page_title": analysis["page_title"],
                        "requested_url": (ctx.get("requested_url") if ctx else target_url),
                        "final_url": (ctx.get("final_url") if ctx else target_url),
                        "redirected": analysis["redirected"],
                        "status_code": ctx.get("status_code") if ctx else None,
                        "raw_price": ctx.get("raw_price") if ctx else None,
                        "selector": ctx.get("selector") if ctx else None,
                        "signals": analysis["signals"],
                        "likely_false_positive": analysis["likely_false_positive"],
                    }
            else:
                print(
                    f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ALERT] Threshold exceeded for {change['product_name']}: "
                    f"{absolute_percent:.2f}% >= {percent_threshold}%"
                )

            alerts.append(alert_item)
        else:
            print(
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Notification skipped for {change['product_name']}; "
                "set notify_on_change to true"
            )

    return alerts


def main():
    """
    Main entry point for the Easy Price Monitor application.
    
    Parses command line arguments, loads product configurations, scrapes prices from
    configured shops, saves the data using specified handlers, captures page snapshots
    on price anomalies, and sends email alerts for significant price changes.
    """
    parser = argparse.ArgumentParser(description="Easy Price Monitor")
    parser.add_argument("--handlers", nargs="+", help="List of handlers to run  (csv, mysql, default)")
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Enable email notifications for this run; per-product notify_on_change settings still apply"
    )
    args = parser.parse_args()

    settings = load_app_config(DEFAULT_APP_CONFIG)
    interval = settings[0]["interval"][0] if settings[0].get("bUseDelayInterval") else None
    product_names = []

    products = load_products(PRODUCTS_FILE)
    notify_products = {
        product.get("name")
        for product in products
        if product.get("name") and product.get("notify_on_change", False)
    }
    anomaly_products = {
        product.get("name")
        for product in products
        if product.get("name") and product.get("notify_on_anomaly", False)
    }

    results = []
    # Keep per-run scrape context (raw HTML, HTTP status, raw price text) for anomaly snapshots
    scrape_contexts = {}
    # Keep track of product-shop pairs that failed during this run
    scrape_errors = set()

    for idx, product in enumerate(products):
        product_name = product.get("name")
        if not product_name:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] Product at index {idx} has no name. Skipping.")
            continue
        monitor = product.get("monitor", True)
        if monitor is False:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Product at index {idx} is disabled. Skipping.")
            continue
        product_names.append(product_name)
        print(f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Monitoring product: {product_name}")

        for shop in product.get("shops", []):
            try:
                scrape_ctx = get_price_with_context(shop)
                price = scrape_ctx["price"]
                scrape_contexts[(product_name, shop["name"])] = scrape_ctx
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] {product_name} - {shop['name']}: {price} PLN")
                results.append({
                    "product": product_name,
                    "shop": shop["name"],
                    "price": price,
                    "date": datetime.now().isoformat(),
                    "product_url": shop["url"]
                })
            except Exception as e:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] {product_name} - {shop['name']}: {e}")
                # Mark this product-shop as errored to ignore in alerts
                scrape_errors.add((product_name, shop["name"]))

        # Random delay between products (not after the last product)
        if interval and idx < len(products) - 1:
            sleep_with_log(interval)

    # Dynamic handlers execution
    if args.handlers:
        for handler_name in args.handlers:
            handler_name = handler_name.lower()
            if handler_name in STORAGE_HANDLERS:
                STORAGE_HANDLERS[handler_name](results)
            elif handler_name in PLOT_HANDLERS:
                PLOT_HANDLERS[handler_name](results)
            else:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] Invalid handler: {handler_name}")

    alerts_config = settings[0].get("alerts", {})
    if not args.notify:
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Email notifications are disabled for this run. Use --notify to enable them.")
        return
    if not alerts_config.get("bEnableAlerts", True):
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Alerts are disabled in config.")
        return

    percent_threshold = float(alerts_config["percentDropThreshold"])
    anomaly_threshold = float(alerts_config.get("anomalyThresholdPercent", 90))
    snapshot_config = get_snapshot_config(alerts_config)

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Alert threshold set to {percent_threshold}%")
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Anomaly threshold set to {anomaly_threshold}%")
    print(
        f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Anomaly snapshots: "
        f"{'enabled' if snapshot_config['bEnableSnapshots'] else 'disabled'} "
        f"(delivery: {snapshot_config['screenshotDelivery']})"
    )

    smtp_config = {
        "server": settings[0]["email"]["smtpServer"],
        "port": settings[0]["email"]["smtpPort"],
        "user": settings[0]["email"]["user"],
        "password": settings[0]["email"]["password"]
    }
    email_from = settings[0]["email"]["from"]
    email_to = settings[0]["email"]["to"]

    # Collect changes from all storage handlers (consolidate to send only one email)
    all_changes = []
    handlers_used = []

    for handler_name in args.handlers or []:
        handler_name = handler_name.lower()
        if handler_name in STORAGE_HANDLERS:
            if handler_name == "mysql":
                handlers_used.append("MySQL")
                product_ids = list(alerts_config.get("ProductIDs", []))
                if not product_ids:
                    # If no specific product IDs are set, monitor all products from the products list
                    # Products are identified by name (refactored from URL-based lookup)
                    for name in product_names:
                        product_id = get_product_id_by_name_mysql(name)
                        if product_id:
                            product_ids.append(product_id)
                changes = get_changes_mysql(product_ids)
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Checking {len(product_ids)} product(s) for price changes in MySQL")
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Found {len(changes)} price record(s) in MySQL")
                all_changes.extend(changes)
            elif handler_name == "csv":
                handlers_used.append("CSV")
                changes = get_changes_csv()
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Checking for price changes in CSV")
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Found {len(changes)} price record(s) in CSV")
                all_changes.extend(changes)

    # Remove duplicate changes (same product_name and shop_name)
    if all_changes:
        seen = set()
        unique_changes = []
        for change in all_changes:
            key = (change["product_name"], change["shop_name"])
            if key not in seen:
                seen.add(key)
                unique_changes.append(change)
        all_changes = unique_changes

        if len(handlers_used) > 1:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Consolidated {len(all_changes)} unique price change(s) from {' and '.join(handlers_used)}")

    # If any product-shop combination failed during scraping in this run,
    # exclude them from alerts to avoid false alerts based on stale data
    if all_changes and scrape_errors:
        before = len(all_changes)
        filtered = []
        skipped_pairs = set()
        for c in all_changes:
            key = (c["product_name"], c["shop_name"])
            if key in scrape_errors:
                skipped_pairs.add(key)
            else:
                filtered.append(c)
        all_changes = filtered
        if skipped_pairs:
            skipped_count = before - len(all_changes)
            pairs_str = ", ".join([f"{p} - {s}" for p, s in sorted(skipped_pairs)])
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Skipping {skipped_count} change(s) due to scrape errors: {pairs_str}")

    # Filter out changes for products not included in the current run (e.g., legacy CSV entries)
    if all_changes:
        before_count = len(all_changes)
        all_changes = [c for c in all_changes if c.get("product_name") in product_names]
        if len(all_changes) != before_count:
            removed = before_count - len(all_changes)
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Ignored {removed} change(s) for products not in current watchlist")

    if all_changes:
        alerts = evaluate_alerts(
            all_changes=all_changes,
            percent_threshold=percent_threshold,
            anomaly_threshold=anomaly_threshold,
            notify_products=notify_products,
            anomaly_products=anomaly_products,
            scrape_contexts=scrape_contexts,
            snapshot_config=snapshot_config,
        )

        if alerts:
            try:
                preview = {
                    key: alerts[0].get(key)
                    for key in (
                        "product_name",
                        "shop_name",
                        "price",
                        "previous_price",
                        "price_diff",
                        "percent_change",
                        "is_anomaly",
                        "product_url",
                        "product_id",
                    )
                }
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Email alert preview: {preview}")
            except Exception:
                pass
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Sending {len(alerts)} alert(s) via email")
            send_email_alert(
                alerts,
                smtp_config,
                email_from,
                email_to,
                snapshot_config=snapshot_config,
            )
        else:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] No price changes exceeded the alert threshold or enabled notification filters")
    else:
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] No price changes detected")


if __name__ == "__main__":
    main()
