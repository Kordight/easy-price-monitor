#!/usr/bin/env python3
"""
Database Migration & Configuration Standardization CLI for Easy Price Monitor

Safely upgrades an existing legacy MySQL database (or initializes a new one) to the
standardized schema with canonical product/shop keys, composite indexes, UTC audit
tables (`scrape_runs`, `anomaly_events`), and Grafana views (`v_clean_prices`,
`v_latest_prices`).

Usage examples:
    python migrate_db.py --status
    python migrate_db.py --dry-run
    python migrate_db.py
    python migrate_db.py --sync-products
    python migrate_db.py --standardize-config
"""
import argparse
import os
import sys

from storage.mysql_storage import MySQLStorage
from utils import (
    load_mysql_config,
    load_products,
    standardize_app_config_file,
    standardize_products_file,
)


def _print_status(status):
    print("\n=== Easy Price Monitor: Database Migration Status ===")
    print(f"Up to date: {'YES' if status['up_to_date'] else 'NO'}")

    print("\nApplied migrations:")
    if status["applied"]:
        for m in status["applied"]:
            print(f"  [x] {m['version']} ({m['applied_at']}) - {m['description']}")
    else:
        print("  (none)")

    print("\nPending migrations:")
    if status["pending"]:
        for m in status["pending"]:
            print(f"  [ ] {m['version']} - {m['description']}")
    else:
        print("  (none)")

    print("\nTable row counts:")
    for table, count in status["table_counts"].items():
        val = "missing" if count is None else str(count)
        print(f"  - {table}: {val}")

    if status["duplicate_products"] or status["duplicate_shops"]:
        print("\nLegacy duplicates detected (will be safely merged during migration without losing price history):")
        print(f"  - duplicate products: {status['duplicate_products']}")
        print(f"  - duplicate shops:    {status['duplicate_shops']}")
    print()


def main():
    parser = argparse.ArgumentParser(
        description="Migrate Easy Price Monitor MySQL database and optionally standardize config files"
    )
    parser.add_argument(
        "--mysql-config",
        default="mysql_config.json",
        help="Path to mysql_config.json (default: mysql_config.json)",
    )
    parser.add_argument(
        "--products-file",
        default="products.json",
        help="Path to products.json (default: products.json)",
    )
    parser.add_argument(
        "--app-config",
        default="easyPrice_monitor_config.json",
        help="Path to easyPrice_monitor_config.json (default: easyPrice_monitor_config.json)",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Only show current migration status and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview pending migrations without modifying the database",
    )
    parser.add_argument(
        "--sync-products",
        action="store_true",
        help="Synchronize products.json entries with MySQL after migrating",
    )
    parser.add_argument(
        "--standardize-config",
        action="store_true",
        help="Upgrade products.json and easyPrice_monitor_config.json to clean v2 format (creates .bak backups)",
    )
    args = parser.parse_args()

    db_config = load_mysql_config(args.mysql_config)

    with MySQLStorage(db_config, auto_migrate=False) as db:
        if args.status:
            _print_status(db.get_migration_status())
            return 0

        result = db.migrate(dry_run=args.dry_run)
        if args.dry_run:
            _print_status(result["status"])
            if result["would_apply"]:
                print("Dry run: would apply ->", ", ".join(result["would_apply"]))
            else:
                print("Dry run: database is already up to date.")
            return 0

        if result["applied_now"]:
            print("Successfully applied migrations:", ", ".join(result["applied_now"]))
        else:
            print("Database schema is already up to date.")
        _print_status(result["status"])

        id_to_key_map = db.get_id_to_key_map()

        if args.sync_products and os.path.exists(args.products_file):
            products = load_products(args.products_file)
            sync_info = db.sync_products_from_config(products)
            id_to_key_map = sync_info["id_to_key"]
            print(f"Synchronized {len(sync_info['key_to_id'])} product(s) from {args.products_file} with MySQL.")

    if args.standardize_config:
        if os.path.exists(args.products_file):
            bak, clean_products = standardize_products_file(args.products_file, backup=True)
            print(f"Standardized {args.products_file} ({len(clean_products)} products). Backup: {bak}")
        else:
            print(f"Skipped {args.products_file} (file not found).")

        if os.path.exists(args.app_config):
            bak, _ = standardize_app_config_file(
                args.app_config, backup=True, id_to_key_map=id_to_key_map
            )
            print(f"Standardized {args.app_config} to v2 schema. Backup: {bak}")
        else:
            print(f"Skipped {args.app_config} (file not found).")

    return 0


if __name__ == "__main__":
    sys.exit(main())
