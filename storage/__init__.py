"""
Storage Package for Easy Price Monitor

This package provides storage handlers for saving and retrieving price data.
Supports both CSV files and MySQL database backends, plus versioned MySQL migrations.

Available handlers:
- csv: Saves to local CSV file (price_history.csv)
- mysql: Saves to MySQL database with standardized relational schema, composite indexes,
         scrape_runs audit log, and anomaly_events tracking
"""
from . import csv_storage
from . import mysql_storage
from .mysql_storage import MySQLStorage, migrate_database, get_migration_status
from utils import load_mysql_config


def mysql_handler(results):
    """
    Handler function for saving results to MySQL database.

    Loads MySQL configuration and delegates to the mysql_storage module.
    """
    db_config = load_mysql_config("mysql_config.json")
    return mysql_storage.save_price_mysql(results, db_config)


def get_changes_mysql(product_ids=None, product_keys=None):
    """Retrieves price changes from MySQL database for specified product IDs or keys."""
    db_config = load_mysql_config("mysql_config.json")
    return mysql_storage.get_price_changes(
        db_config, product_ids=product_ids, product_keys=product_keys
    )


def get_changes_csv():
    """Retrieves price changes from CSV file."""
    return csv_storage.get_price_changes_csv()


def get_all_product_ids_mysql():
    """Retrieves all product IDs from MySQL database."""
    db_config = load_mysql_config("mysql_config.json")
    return mysql_storage.get_all_product_ids(db_config)


def get_product_url_by_id_mysql(product_id, shop_id):
    """Retrieves product URL from MySQL database."""
    db_config = load_mysql_config("mysql_config.json")
    return mysql_storage.get_product_url_by_id(db_config, product_id, shop_id)


def get_shop_id_by_name_mysql(shop_name):
    """Retrieves shop ID from MySQL database by shop name."""
    db_config = load_mysql_config("mysql_config.json")
    return mysql_storage.get_shop_id_by_name(db_config, shop_name)


def get_product_id_by_name_mysql(product_name):
    """Retrieves product ID from MySQL database by product name."""
    db_config = load_mysql_config("mysql_config.json")
    return mysql_storage.get_product_id_by_name(db_config, product_name)


def migrate_mysql(dry_run=False, config_path="mysql_config.json"):
    """Applies pending MySQL schema migrations."""
    db_config = load_mysql_config(config_path)
    return migrate_database(db_config, dry_run=dry_run)


def get_mysql_migration_status(config_path="mysql_config.json"):
    """Returns MySQL schema migration status and duplicate diagnostics."""
    db_config = load_mysql_config(config_path)
    return get_migration_status(db_config)


STORAGE_HANDLERS = {
    "csv": csv_storage.save_price_csv,
    "mysql": mysql_handler,
}
