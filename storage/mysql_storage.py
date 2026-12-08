"""
MySQL Storage Module for Easy Price Monitor

Provides a connection-reusing `MySQLStorage` context manager built on top of the
versioned migration engine (`storage.migrations`) with:
- Automatic schema migration & InnoDB/utf8mb4 standardization
- Canonical business keys (`product_key`, `shop_key`) decoupled from DB auto-increment IDs
- In-memory lookup caching to eliminate N+1 connection/query overhead
- UTC-normalized timestamps and composite indexes for Grafana and window queries
- Anomaly-safe price change detection (compares against the latest non-anomaly baseline)
- Full audit trail via `scrape_runs` and `anomaly_events`

All legacy module-level helper functions are preserved for backward compatibility.
"""
from datetime import datetime, timezone
import json

from storage.migrations import (
    apply_migrations_with_conn,
    get_migration_status_with_conn,
)
from utils import generate_product_key, normalize_shop_key

try:
    import mysql.connector
    from mysql.connector import Error
except ImportError:  # pragma: no cover - optional when only CSV storage is used
    mysql = None
    Error = Exception


def _log(level, message):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {message}")


def _utc_now_naive():
    """Returns current UTC datetime as naive datetime suitable for MySQL DATETIME."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalize_timestamp_utc(value):
    """Converts an ISO string or datetime object to naive UTC datetime for MySQL DATETIME."""
    if value is None:
        return _utc_now_naive()
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt
        except ValueError:
            return _utc_now_naive()
    return _utc_now_naive()


def _connect_mysql(db_config):
    if mysql is None:
        raise ImportError(
            "mysql-connector-python is required for MySQL storage. "
            "Install it with: pip install mysql-connector-python"
        )
    params = dict(db_config)
    params.setdefault("charset", "utf8mb4")
    return mysql.connector.connect(**params)


class MySQLStorage:
    """
    Context-managed MySQL storage session that reuses a single connection across
    migrations, product synchronization, scrape run logging, price inserts,
    change detection, and anomaly event recording.
    """

    def __init__(self, db_config, auto_migrate=True):
        self.db_config = dict(db_config)
        self.auto_migrate = auto_migrate
        self.conn = None
        self._shop_key_to_id = {}
        self._shop_name_to_id = {}
        self._product_key_to_id = {}
        self._product_name_to_id = {}
        self._caches_loaded = False

    def connect(self):
        if self.conn is None or not self.conn.is_connected():
            self.conn = _connect_mysql(self.db_config)
            if self.auto_migrate:
                self.migrate()
        return self

    def close(self):
        if self.conn is not None and self.conn.is_connected():
            self.conn.close()
        self.conn = None
        self._caches_loaded = False

    def __enter__(self):
        return self.connect()

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None and self.conn is not None and self.conn.is_connected():
            try:
                self.conn.rollback()
            except Exception:
                pass
        self.close()
        return False

    def migrate(self, dry_run=False):
        """Runs all pending schema migrations on the active connection."""
        return apply_migrations_with_conn(self.conn, dry_run=dry_run)

    def get_migration_status(self):
        """Returns applied/pending migrations, row counts, and duplicate diagnostics."""
        return get_migration_status_with_conn(self.conn)

    def _warm_caches(self, force=False):
        if self._caches_loaded and not force:
            return
        cursor = self.conn.cursor()
        try:
            self._shop_key_to_id.clear()
            self._shop_name_to_id.clear()
            cursor.execute("SELECT id, shop_key, name FROM shops")
            for shop_id, shop_key, name in cursor.fetchall():
                self._shop_key_to_id[shop_key] = shop_id
                self._shop_name_to_id[name.lower()] = shop_id

            self._product_key_to_id.clear()
            self._product_name_to_id.clear()
            cursor.execute("SELECT id, product_key, name FROM products")
            for prod_id, prod_key, name in cursor.fetchall():
                self._product_key_to_id[prod_key] = prod_id
                self._product_name_to_id[name] = prod_id

            self._caches_loaded = True
        finally:
            cursor.close()

    def ensure_shop(self, cursor, shop_name, shop_key=None):
        """Returns shop_id, inserting the shop if missing (using in-memory cache)."""
        self._warm_caches()
        clean_name = (shop_name or "").strip()
        key = normalize_shop_key(shop_key or clean_name)

        if key in self._shop_key_to_id:
            return self._shop_key_to_id[key]
        if clean_name.lower() in self._shop_name_to_id:
            shop_id = self._shop_name_to_id[clean_name.lower()]
            self._shop_key_to_id[key] = shop_id
            return shop_id

        cursor.execute(
            """
            INSERT INTO shops (shop_key, name)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)
            """,
            (key, clean_name),
        )
        shop_id = cursor.lastrowid
        self._shop_key_to_id[key] = shop_id
        self._shop_name_to_id[clean_name.lower()] = shop_id
        return shop_id

    def ensure_product(
        self,
        cursor,
        product_name,
        product_key=None,
        monitor=None,
        notify_on_change=None,
        notify_on_anomaly=None,
    ):
        """
        Returns product_id matched by canonical product_key first, then display name.
        Inserts the product if missing and optionally synchronizes metadata flags.
        """
        self._warm_caches()
        clean_name = (product_name or "").strip()
        key = generate_product_key(product_key or clean_name)

        prod_id = self._product_key_to_id.get(key)
        if prod_id is None:
            prod_id = self._product_name_to_id.get(clean_name)

        if prod_id is not None:
            updates = []
            params = []
            if clean_name and self._product_name_to_id.get(clean_name) != prod_id:
                updates.append("name = %s")
                params.append(clean_name)
            if monitor is not None:
                updates.append("monitor = %s")
                params.append(1 if monitor else 0)
            if notify_on_change is not None:
                updates.append("notify_on_change = %s")
                params.append(1 if notify_on_change else 0)
            if notify_on_anomaly is not None:
                updates.append("notify_on_anomaly = %s")
                params.append(1 if notify_on_anomaly else 0)
            if updates:
                params.append(prod_id)
                cursor.execute(
                    f"UPDATE products SET {', '.join(updates)} WHERE id = %s",
                    tuple(params),
                )
            self._product_key_to_id[key] = prod_id
            if clean_name:
                self._product_name_to_id[clean_name] = prod_id
            return prod_id

        cursor.execute(
            """
            INSERT INTO products (product_key, name, monitor, notify_on_change, notify_on_anomaly)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                id = LAST_INSERT_ID(id),
                name = VALUES(name)
            """,
            (
                key,
                clean_name,
                1 if (monitor is None or monitor) else 0,
                1 if notify_on_change else 0,
                1 if (notify_on_anomaly is None or notify_on_anomaly) else 0,
            ),
        )
        prod_id = cursor.lastrowid
        self._product_key_to_id[key] = prod_id
        self._product_name_to_id[clean_name] = prod_id
        return prod_id

    def sync_products_from_config(self, products):
        """
        Synchronizes normalized products from products.json with MySQL (`products`,
        `shops`, and `product_urls`) in a single transaction.

        Returns:
            Dictionary with 'key_to_id' and 'id_to_key' mappings.
        """
        self._warm_caches(force=True)
        cursor = self.conn.cursor()
        key_to_id = {}
        try:
            for p in products:
                name = (p.get("name") or "").strip()
                if not name:
                    continue
                prod_key = p.get("key") or generate_product_key(name)
                prod_id = self.ensure_product(
                    cursor,
                    product_name=name,
                    product_key=prod_key,
                    monitor=p.get("monitor", True),
                    notify_on_change=p.get("notify_on_change", False),
                    notify_on_anomaly=p.get("notify_on_anomaly", False),
                )
                key_to_id[prod_key] = prod_id

                for shop in p.get("shops", []) or []:
                    shop_name = (shop.get("name") or "").strip()
                    shop_url = (shop.get("url") or "").strip()
                    if not shop_name or not shop_url:
                        continue
                    shop_id = self.ensure_shop(cursor, shop_name, shop_key=shop.get("key"))
                    cursor.execute(
                        """
                        INSERT INTO product_urls (product_id, shop_id, product_url, is_active)
                        VALUES (%s, %s, %s, 1)
                        ON DUPLICATE KEY UPDATE
                            product_url = VALUES(product_url),
                            is_active = 1
                        """,
                        (prod_id, shop_id, shop_url),
                    )
            self.conn.commit()
        finally:
            cursor.close()

        return {
            "key_to_id": key_to_id,
            "id_to_key": self.get_id_to_key_map(),
        }

    def get_id_to_key_map(self):
        """Returns {product_id: product_key} for all products in the database."""
        cursor = self.conn.cursor()
        try:
            cursor.execute("SELECT id, product_key FROM products")
            return {row[0]: row[1] for row in cursor.fetchall()}
        finally:
            cursor.close()

    def start_run(self):
        """Creates a new `scrape_runs` audit entry and returns its run_id."""
        cursor = self.conn.cursor()
        try:
            cursor.execute(
                "INSERT INTO scrape_runs (started_at, status) VALUES (%s, 'running')",
                (_utc_now_naive(),),
            )
            run_id = cursor.lastrowid
            self.conn.commit()
            return run_id
        finally:
            cursor.close()

    def finish_run(
        self,
        run_id,
        status="completed",
        products_checked=0,
        prices_saved=0,
        errors_count=0,
        anomalies_count=0,
        notes=None,
    ):
        """Updates a `scrape_runs` entry upon completion."""
        if not run_id:
            return
        cursor = self.conn.cursor()
        try:
            cursor.execute(
                """
                UPDATE scrape_runs
                SET finished_at = %s,
                    status = %s,
                    products_checked = %s,
                    prices_saved = %s,
                    errors_count = %s,
                    anomalies_count = %s,
                    notes = %s
                WHERE id = %s
                """,
                (
                    _utc_now_naive(),
                    status,
                    int(products_checked),
                    int(prices_saved),
                    int(errors_count),
                    int(anomalies_count),
                    str(notes)[:512] if notes else None,
                    run_id,
                ),
            )
            self.conn.commit()
        finally:
            cursor.close()

    def save_prices(self, results, run_id=None, commit_every=500):
        """
        Saves scraped price records using cached entity lookups and a single connection.

        Returns:
            Dictionary mapping (product_name, shop_name) -> inserted price_id.
        """
        self._warm_caches()
        cursor = self.conn.cursor()
        saved_price_ids = {}
        count = 0

        try:
            for row in results:
                try:
                    product_name = row["product"]
                    product_key = row.get("product_key") or generate_product_key(product_name)
                    shop_name = row["shop"]
                    shop_key = row.get("shop_key") or normalize_shop_key(shop_name)
                    price = row["price"]
                    timestamp = _normalize_timestamp_utc(row.get("date"))
                    currency = (row.get("currency") or "PLN").strip().upper()[:3] or "PLN"
                    product_url = row.get("product_url")
                    http_status = row.get("http_status")
                    raw_price = row.get("raw_price")
                    if raw_price is not None:
                        raw_price = str(raw_price)[:255]

                    shop_id = self.ensure_shop(cursor, shop_name, shop_key=shop_key)
                    product_id = self.ensure_product(
                        cursor,
                        product_name=product_name,
                        product_key=product_key,
                    )

                    if product_url and str(product_url).strip():
                        clean_url = str(product_url).strip()
                        cursor.execute(
                            """
                            INSERT INTO product_urls (
                                product_id, shop_id, product_url, is_active,
                                last_checked_at, last_status_code, last_error
                            )
                            VALUES (%s, %s, %s, 1, %s, %s, NULL)
                            ON DUPLICATE KEY UPDATE
                                product_url = VALUES(product_url),
                                is_active = 1,
                                last_checked_at = VALUES(last_checked_at),
                                last_status_code = VALUES(last_status_code),
                                last_error = NULL
                            """,
                            (product_id, shop_id, clean_url, timestamp, http_status),
                        )
                    else:
                        _log(
                            "WARNING",
                            f"No product_url found for product '{product_name}' at shop '{shop_name}'",
                        )

                    cursor.execute(
                        """
                        INSERT INTO prices (
                            product_id, shop_id, run_id, price, currency,
                            timestamp, is_anomaly, status, http_status, raw_price
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 0, 'ok', %s, %s)
                        """,
                        (
                            product_id,
                            shop_id,
                            run_id,
                            price,
                            currency,
                            timestamp,
                            http_status,
                            raw_price,
                        ),
                    )
                    price_id = cursor.lastrowid
                    saved_price_ids[(product_name, shop_name)] = price_id
                    count += 1

                    if commit_every and count % commit_every == 0:
                        self.conn.commit()
                except Exception as inner_err:
                    _log("ERROR", f"MySQL error saving row {row!r}: {inner_err}")
                    continue

            self.conn.commit()
            _log("INFO", f"MySQL: Saved {count} price record(s) to database")
            return saved_price_ids
        finally:
            cursor.close()

    def record_scrape_errors(self, error_records):
        """
        Updates `product_urls` health metadata (`last_checked_at`, `last_error`) for
        failed scrapes so broken links/selectors are visible directly in the database.

        Args:
            error_records: Iterable of dicts with product, product_key, shop, url, error
        """
        if not error_records:
            return
        self._warm_caches()
        cursor = self.conn.cursor()
        now_utc = _utc_now_naive()
        try:
            for err in error_records:
                try:
                    prod_name = err.get("product")
                    prod_key = err.get("product_key") or generate_product_key(prod_name)
                    shop_name = err.get("shop")
                    shop_url = (err.get("url") or "").strip()
                    err_msg = str(err.get("error", "Scrape error"))[:512]
                    if not prod_name or not shop_name or not shop_url:
                        continue
                    shop_id = self.ensure_shop(cursor, shop_name)
                    product_id = self.ensure_product(cursor, prod_name, product_key=prod_key)
                    cursor.execute(
                        """
                        INSERT INTO product_urls (product_id, shop_id, product_url, last_checked_at, last_error)
                        VALUES (%s, %s, %s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            last_checked_at = VALUES(last_checked_at),
                            last_error = VALUES(last_error)
                        """,
                        (product_id, shop_id, shop_url, now_utc, err_msg),
                    )
                except Exception:
                    continue
            self.conn.commit()
        finally:
            cursor.close()

    def get_product_ids_by_names(self, product_names):
        """Resolves product IDs in a single batch query instead of N separate connections."""
        names = [n for n in product_names if n]
        if not names:
            return []
        cursor = self.conn.cursor()
        try:
            placeholders = ",".join(["%s"] * len(names))
            cursor.execute(f"SELECT id FROM products WHERE name IN ({placeholders})", tuple(names))
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_product_ids_by_keys(self, product_keys):
        """Resolves product IDs by canonical product_key in a single batch query."""
        keys = [generate_product_key(k) for k in product_keys if k]
        if not keys:
            return []
        cursor = self.conn.cursor()
        try:
            placeholders = ",".join(["%s"] * len(keys))
            cursor.execute(
                f"SELECT id FROM products WHERE product_key IN ({placeholders})",
                tuple(keys),
            )
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_price_changes(self, product_ids=None, product_keys=None):
        """
        Retrieves the latest price change for each (product, shop) pair by comparing
        the latest measurement against the most recent VALID (non-anomaly) previous
        measurement.

        This prevents a false-positive anomaly from poisoning the baseline and causing
        a second bogus bounceback alert on the next normal run.
        """
        resolved_ids = list(product_ids) if product_ids else []
        if product_keys:
            for pid in self.get_product_ids_by_keys(product_keys):
                if pid not in resolved_ids:
                    resolved_ids.append(pid)

        if product_ids is not None or product_keys is not None:
            if not resolved_ids:
                return []

        cursor = self.conn.cursor(dictionary=True)
        try:
            where_clause = ""
            params = ()
            if resolved_ids:
                placeholders = ",".join(["%s"] * len(resolved_ids))
                where_clause = f"WHERE pr.product_id IN ({placeholders})"
                params = tuple(resolved_ids)

            query = f"""
                WITH latest_prices AS (
                    SELECT
                        pr.id AS price_id,
                        pr.product_id,
                        pr.shop_id,
                        pr.price,
                        pr.currency,
                        pr.timestamp,
                        pr.is_anomaly,
                        ROW_NUMBER() OVER (
                            PARTITION BY pr.product_id, pr.shop_id
                            ORDER BY pr.timestamp DESC, pr.id DESC
                        ) AS rn
                    FROM prices pr
                    {where_clause}
                ),
                latest AS (
                    SELECT * FROM latest_prices WHERE rn = 1
                ),
                prev_valid AS (
                    SELECT
                        l.product_id,
                        l.shop_id,
                        p2.price AS previous_price,
                        p2.timestamp AS previous_timestamp,
                        ROW_NUMBER() OVER (
                            PARTITION BY l.product_id, l.shop_id
                            ORDER BY p2.timestamp DESC, p2.id DESC
                        ) AS prev_rn
                    FROM latest l
                    JOIN prices p2
                      ON p2.product_id = l.product_id
                     AND p2.shop_id = l.shop_id
                     AND p2.is_anomaly = 0
                     AND (
                         p2.timestamp < l.timestamp
                         OR (p2.timestamp = l.timestamp AND p2.id < l.price_id)
                     )
                )
                SELECT
                    l.price_id,
                    l.product_id,
                    p.product_key,
                    p.name AS product_name,
                    l.shop_id,
                    s.shop_key,
                    s.name AS shop_name,
                    pu.product_url,
                    l.price,
                    pv.previous_price,
                    l.currency,
                    l.timestamp,
                    pv.previous_timestamp,
                    CASE
                        WHEN pv.previous_price IS NOT NULL
                        THEN l.price - pv.previous_price
                        ELSE NULL
                    END AS price_diff,
                    CASE
                        WHEN pv.previous_price IS NOT NULL AND pv.previous_price != 0
                        THEN ROUND((l.price - pv.previous_price) / pv.previous_price * 100, 2)
                        ELSE NULL
                    END AS percent_change
                FROM latest l
                JOIN products p ON p.id = l.product_id
                JOIN shops s ON s.id = l.shop_id
                LEFT JOIN product_urls pu
                  ON pu.product_id = l.product_id AND pu.shop_id = l.shop_id
                LEFT JOIN prev_valid pv
                  ON pv.product_id = l.product_id AND pv.shop_id = l.shop_id AND pv.prev_rn = 1
                ORDER BY l.timestamp DESC
            """
            cursor.execute(query, params)
            return cursor.fetchall()
        finally:
            cursor.close()

    def record_anomaly_alerts(self, alerts, saved_price_ids=None):
        """
        Marks anomalous rows in `prices` (`is_anomaly = 1`) so they don't pollute
        Grafana clean views or subsequent change baselines, and inserts forensic
        records into `anomaly_events`.
        """
        anomalies = [a for a in (alerts or []) if a.get("is_anomaly")]
        if not anomalies:
            return 0

        self._warm_caches()
        saved_price_ids = saved_price_ids or {}
        cursor = self.conn.cursor()
        recorded = 0

        try:
            for item in anomalies:
                product_name = item.get("product_name")
                product_key = item.get("product_key") or generate_product_key(product_name)
                shop_name = item.get("shop_name")
                shop_key = item.get("shop_key") or normalize_shop_key(shop_name)

                product_id = item.get("product_id") or self._product_key_to_id.get(product_key) or self._product_name_to_id.get(product_name)
                shop_id = item.get("shop_id") or self._shop_key_to_id.get(shop_key) or self._shop_name_to_id.get((shop_name or "").lower())
                if not product_id or not shop_id:
                    continue

                price_id = item.get("price_id") or saved_price_ids.get((product_name, shop_name))
                snapshot = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
                likely_fp = bool(snapshot.get("likely_false_positive", False))
                price_status = "suspect" if likely_fp else "anomaly"

                if price_id:
                    cursor.execute(
                        "UPDATE prices SET is_anomaly = 1, status = %s WHERE id = %s",
                        (price_status, price_id),
                    )

                signals_json = json.dumps(snapshot.get("signals") or [], ensure_ascii=False)
                cursor.execute(
                    """
                    INSERT INTO anomaly_events (
                        price_id, product_id, shop_id,
                        previous_price, current_price, price_diff, percent_change,
                        threshold_percent, likely_false_positive, signals_json,
                        capture_mode, screenshot_path, html_path, metadata_path,
                        page_title, raw_price, http_status, detected_at
                    )
                    VALUES (
                        %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    """,
                    (
                        price_id,
                        product_id,
                        shop_id,
                        item.get("previous_price"),
                        item.get("price"),
                        item.get("price_diff"),
                        item.get("percent_change", 0.0),
                        item.get("anomaly_threshold", 90.0),
                        1 if likely_fp else 0,
                        signals_json,
                        (snapshot.get("capture_mode") or "none")[:32],
                        (snapshot.get("screenshot_path") or None),
                        (snapshot.get("html_path") or None),
                        (snapshot.get("metadata_path") or None),
                        (snapshot.get("page_title") or None)[:512] if snapshot.get("page_title") else None,
                        (snapshot.get("raw_price") or None)[:255] if snapshot.get("raw_price") else None,
                        snapshot.get("status_code"),
                        _normalize_timestamp_utc(item.get("detected_at")),
                    ),
                )
                recorded += 1

            self.conn.commit()
            _log("INFO", f"MySQL: Recorded {recorded} anomaly event(s) and flagged price record(s)")
            return recorded
        finally:
            cursor.close()

    def get_all_product_ids(self):
        cursor = self.conn.cursor()
        try:
            cursor.execute("SELECT id FROM products ORDER BY id ASC")
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_shop_id_by_name(self, shop_name):
        self._warm_caches()
        key = normalize_shop_key(shop_name)
        return self._shop_key_to_id.get(key) or self._shop_name_to_id.get((shop_name or "").lower())

    def get_product_url_by_id(self, product_id, shop_id):
        cursor = self.conn.cursor()
        try:
            cursor.execute(
                "SELECT product_url FROM product_urls WHERE product_id = %s AND shop_id = %s",
                (product_id, shop_id),
            )
            row = cursor.fetchone()
            return row[0] if row else None
        finally:
            cursor.close()

    def get_product_id_by_name(self, product_name):
        self._warm_caches()
        return self._product_name_to_id.get((product_name or "").strip())


# =============================================================================
# Backward-compatible module-level helper functions
# =============================================================================

def ensure_tables_exist(cursor):
    """
    Legacy compatibility helper. Prefer MySQLStorage.migrate() or migrate_database().
    """
    from storage.migrations import _migration_0001_baseline_schema
    _migration_0001_baseline_schema(cursor)


def migrate_database(db_config, dry_run=False):
    """Runs all pending schema migrations against the configured MySQL database."""
    with MySQLStorage(db_config, auto_migrate=False) as db:
        return db.migrate(dry_run=dry_run)


def get_migration_status(db_config):
    """Returns schema migration status and duplicate diagnostics for the database."""
    with MySQLStorage(db_config, auto_migrate=False) as db:
        return db.get_migration_status()


def save_price_mysql(results, db_config, commit_every=500):
    """Saves price records to MySQL (with automatic schema migration)."""
    try:
        with MySQLStorage(db_config, auto_migrate=True) as db:
            return db.save_prices(results, commit_every=commit_every)
    except Error as e:
        _log("ERROR", f"MySQL connection error: {e}")
        return {}


def get_price_changes(db_config, product_ids=None, product_keys=None):
    """Retrieves latest price changes using anomaly-safe baseline comparison."""
    if product_ids is not None and not product_ids and not product_keys:
        return []
    with MySQLStorage(db_config, auto_migrate=True) as db:
        return db.get_price_changes(product_ids=product_ids, product_keys=product_keys)


def get_all_product_ids(db_config):
    with MySQLStorage(db_config, auto_migrate=True) as db:
        return db.get_all_product_ids()


def get_shop_id_by_name(db_config, shop_name):
    with MySQLStorage(db_config, auto_migrate=True) as db:
        return db.get_shop_id_by_name(shop_name)


def get_product_url_by_id(db_config, product_id, shop_id):
    with MySQLStorage(db_config, auto_migrate=True) as db:
        return db.get_product_url_by_id(product_id, shop_id)


def get_product_id_by_name(db_config, product_name):
    with MySQLStorage(db_config, auto_migrate=True) as db:
        return db.get_product_id_by_name(product_name)