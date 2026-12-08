"""
Easy Price Monitor - Main Application Script

This script monitors product prices from various online stores and saves the data
to CSV files and/or MySQL database. It supports email alerts for significant price
changes and price anomalies (with page snapshots and screenshots), automatic
database migrations, and can be scheduled to run automatically.

The script uses a plugin-based architecture for supporting different online stores,
making it easy to add new retailers. Currently supports Polish tech stores like
X-Kom and MediaExpert.

Usage:
    python easyPriceMonitor.py --handlers [csv,mysql]
    python easyPriceMonitor.py --migrate-db

Example:
    python easyPriceMonitor.py --handlers csv mysql --notify
"""
from datetime import datetime, timedelta, timezone
import argparse
import random
from time import sleep

from pricephraser.core import get_price_with_context
from storage import (
    STORAGE_HANDLERS,
    MySQLStorage,
    get_changes_csv,
    get_mysql_migration_status,
    migrate_mysql,
)
from visualization import PLOT_HANDLERS
from utils import (
    generate_product_key,
    load_mysql_config,
    load_normalized_app_config,
    load_products,
    normalize_shop_key,
)
from notifier import send_email_alert
from snapshot import analyze_anomaly_signals, capture_page_snapshot, get_snapshot_config

PRODUCTS_FILE = "products.json"
DATABASE_CONFIG_FILE = "mysql_config.json"
DEFAULT_APP_CONFIG = "easyPrice_monitor_config.json"


def sleep_with_log(delay_cfg):
    """
    Implements a random sleep delay between product scraping to avoid overwhelming the server.

    Args:
        delay_cfg: Dictionary with 'min_seconds'/'max_seconds' (or legacy 'minIntervalSeconds'/'maxInterval')
    """
    min_sec = delay_cfg.get("min_seconds", delay_cfg.get("minIntervalSeconds", 5))
    max_sec = delay_cfg.get("max_seconds", delay_cfg.get("maxInterval", 20))
    time_to_wait = random.randint(min_sec, max_sec)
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
        notify_products: Set of product names/keys with notify_on_change enabled
        anomaly_products: Set of product names/keys with notify_on_anomaly enabled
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
        product_name = change.get("product_name")
        product_key = change.get("product_key")
        in_anomaly_set = (product_name in anomaly_products) or (product_key in anomaly_products)
        in_notify_set = (product_name in notify_products) or (product_key in notify_products)

        is_anomaly = absolute_percent >= anomaly_threshold and in_anomaly_set

        if not is_anomaly and absolute_percent < percent_threshold:
            print(
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Below threshold: "
                f"{absolute_percent:.2f}% < {percent_threshold}%"
            )
            continue

        if is_anomaly or in_notify_set:
            alert_item = dict(change)
            alert_item["is_anomaly"] = is_anomaly
            alert_item["percent_threshold"] = percent_threshold
            alert_item["detected_at"] = datetime.now(timezone.utc).isoformat()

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

    Parses command line arguments, loads normalized product & application configs,
    scrapes prices from configured shops, saves data using a single MySQL session
    and/or CSV handler, records anomalies in MySQL + captures page snapshots,
    and sends email alerts.
    """
    parser = argparse.ArgumentParser(description="Easy Price Monitor")
    parser.add_argument("--handlers", nargs="+", help="List of handlers to run (csv, mysql, default)")
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Enable email notifications for this run; per-product notify_on_change settings still apply",
    )
    parser.add_argument(
        "--migrate-db",
        action="store_true",
        help="Run pending MySQL database schema migrations and exit",
    )
    parser.add_argument(
        "--db-status",
        action="store_true",
        help="Show MySQL database migration status and exit",
    )
    args = parser.parse_args()

    if args.db_status:
        status = get_mysql_migration_status(DATABASE_CONFIG_FILE)
        print(f"Up to date: {status['up_to_date']}")
        print("Applied:", [m["version"] for m in status["applied"]])
        print("Pending:", [m["version"] for m in status["pending"]])
        print("Tables:", status["table_counts"])
        return

    if args.migrate_db:
        result = migrate_mysql(dry_run=False, config_path=DATABASE_CONFIG_FILE)
        print("Applied migrations:", result["applied_now"] or "none (already up to date)")
        return

    config = load_normalized_app_config(DEFAULT_APP_CONFIG)
    delay_cfg = config["delay"] if config["delay"]["enabled"] else None

    products = load_products(PRODUCTS_FILE)
    notify_products = set()
    anomaly_products = set()
    for product in products:
        p_name = product.get("name")
        p_key = product.get("key")
        if p_name and product.get("notify_on_change", False):
            notify_products.add(p_name)
            if p_key:
                notify_products.add(p_key)
        if p_name and product.get("notify_on_anomaly", False):
            anomaly_products.add(p_name)
            if p_key:
                anomaly_products.add(p_key)

    product_names = []
    product_keys = []
    results = []
    scrape_contexts = {}
    scrape_errors = set()
    scrape_error_records = []

    for idx, product in enumerate(products):
        product_name = product.get("name")
        if not product_name:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] Product at index {idx} has no name. Skipping.")
            continue
        if product.get("monitor", True) is False:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Product at index {idx} is disabled. Skipping.")
            continue

        product_key = product.get("key") or generate_product_key(product_name)
        product_names.append(product_name)
        product_keys.append(product_key)
        print(f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Monitoring product: {product_name} ({product_key})")

        for shop in product.get("shops", []):
            try:
                scrape_ctx = get_price_with_context(shop)
                price = scrape_ctx["price"]
                scrape_contexts[(product_name, shop["name"])] = scrape_ctx
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] {product_name} - {shop['name']}: {price} PLN")
                results.append({
                    "product": product_name,
                    "product_key": product_key,
                    "shop": shop["name"],
                    "shop_key": shop.get("key") or normalize_shop_key(shop["name"]),
                    "price": price,
                    "date": datetime.now(timezone.utc).isoformat(),
                    "product_url": shop["url"],
                    "http_status": scrape_ctx.get("status_code"),
                    "raw_price": scrape_ctx.get("raw_price"),
                })
            except Exception as e:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] {product_name} - {shop['name']}: {e}")
                scrape_errors.add((product_name, shop["name"]))
                scrape_error_records.append({
                    "product": product_name,
                    "product_key": product_key,
                    "shop": shop["name"],
                    "url": shop.get("url"),
                    "error": str(e),
                })

        if delay_cfg and idx < len(products) - 1:
            sleep_with_log(delay_cfg)

    requested_handlers = [h.lower() for h in (args.handlers or [])]
    use_mysql = "mysql" in requested_handlers

    mysql_db = None
    run_id = None
    saved_price_ids = {}
    anomalies_detected_count = 0

    try:
        # Open a single MySQL session for the entire run if mysql handler is requested
        if use_mysql:
            try:
                db_config = load_mysql_config(DATABASE_CONFIG_FILE)
                mysql_db = MySQLStorage(db_config, auto_migrate=True).connect()
                mysql_db.sync_products_from_config(products)
                run_id = mysql_db.start_run()
            except Exception as db_err:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] MySQL initialization error: {db_err}")
                mysql_db = None

        # Dynamic handlers execution
        for handler_name in requested_handlers:
            if handler_name == "mysql":
                if mysql_db is not None:
                    saved_price_ids = mysql_db.save_prices(results, run_id=run_id)
                    if scrape_error_records:
                        mysql_db.record_scrape_errors(scrape_error_records)
            elif handler_name in STORAGE_HANDLERS:
                STORAGE_HANDLERS[handler_name](results)
            elif handler_name in PLOT_HANDLERS:
                PLOT_HANDLERS[handler_name](results)
            else:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] Invalid handler: {handler_name}")

        alerts_cfg = config["alerts"]
        if not args.notify:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Email notifications are disabled for this run. Use --notify to enable them.")
            return
        if not alerts_cfg["enabled"]:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Alerts are disabled in config.")
            return

        percent_threshold = alerts_cfg["change_threshold_percent"]
        anomaly_threshold = alerts_cfg["anomaly_threshold_percent"]
        snapshot_config = get_snapshot_config({"snapshot": alerts_cfg["snapshot"]})

        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Alert threshold set to {percent_threshold}%")
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Anomaly threshold set to {anomaly_threshold}%")
        print(
            f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Anomaly snapshots: "
            f"{'enabled' if snapshot_config['bEnableSnapshots'] else 'disabled'} "
            f"(delivery: {snapshot_config['screenshotDelivery']})"
        )

        smtp_config = {
            "server": config["email"]["server"],
            "port": config["email"]["port"],
            "user": config["email"]["user"],
            "password": config["email"]["password"],
        }
        email_from = config["email"]["from"]
        email_to = config["email"]["to"]

        # Collect changes from storage handlers (consolidate to send only one email)
        all_changes = []
        handlers_used = []

        for handler_name in requested_handlers:
            if handler_name == "mysql" and mysql_db is not None:
                handlers_used.append("MySQL")
                configured_keys = list(alerts_cfg["product_keys"])
                configured_legacy_ids = list(alerts_cfg["legacy_product_ids"])

                if configured_keys or configured_legacy_ids:
                    changes = mysql_db.get_price_changes(
                        product_ids=configured_legacy_ids or None,
                        product_keys=configured_keys or None,
                    )
                else:
                    changes = mysql_db.get_price_changes(product_keys=product_keys)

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

        # Exclude product-shop pairs that failed during scraping in this run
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

        # Filter out changes for products not included in the current run
        if all_changes:
            before_count = len(all_changes)
            all_changes = [
                c for c in all_changes
                if c.get("product_name") in product_names or c.get("product_key") in product_keys
            ]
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

            anomalies_detected_count = sum(1 for a in alerts if a.get("is_anomaly"))
            if mysql_db is not None and anomalies_detected_count > 0:
                try:
                    mysql_db.record_anomaly_alerts(alerts, saved_price_ids=saved_price_ids)
                except Exception as anom_err:
                    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] Failed to persist anomaly events in MySQL: {anom_err}")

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
    finally:
        if mysql_db is not None:
            try:
                if run_id is not None:
                    run_status = "partial_error" if scrape_errors else "completed"
                    mysql_db.finish_run(
                        run_id=run_id,
                        status=run_status,
                        products_checked=len(product_names),
                        prices_saved=len(saved_price_ids),
                        errors_count=len(scrape_errors),
                        anomalies_count=anomalies_detected_count,
                    )
            except Exception as fin_err:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [WARNING] Failed to finalize scrape_run record: {fin_err}")
            finally:
                mysql_db.close()


if __name__ == "__main__":
    main()
