"""
Versioned Database Migration Engine for Easy Price Monitor (MySQL)

Provides safe, idempotent, zero-data-loss schema migrations capable of upgrading
legacy Easy Price Monitor databases (including deduplicating repeated product/shop
names, preserving existing product_id/shop_id values for Grafana compatibility,
adding composite indexes, UTC-ready audit tables, anomaly_events, and SQL views)
as well as initializing fresh databases cleanly.
"""
from datetime import datetime, timezone
import hashlib

from utils import generate_product_key, normalize_shop_key


def _log(level, message):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {message}")


def _checksum(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _table_exists(cursor, table_name):
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.tables
        WHERE table_schema = DATABASE() AND table_name = %s
        """,
        (table_name,),
    )
    return cursor.fetchone()[0] > 0


def _column_info(cursor, table_name, column_name):
    cursor.execute(
        """
        SELECT DATA_TYPE, COLUMN_TYPE, IS_NULLABLE
        FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = %s AND column_name = %s
        """,
        (table_name, column_name),
    )
    return cursor.fetchone()


def _column_exists(cursor, table_name, column_name):
    return _column_info(cursor, table_name, column_name) is not None


def _index_exists(cursor, table_name, index_name):
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.statistics
        WHERE table_schema = DATABASE() AND table_name = %s AND index_name = %s
        """,
        (table_name, index_name),
    )
    return cursor.fetchone()[0] > 0


def _unique_exists_on_columns(cursor, table_name, expected_columns):
    cursor.execute(
        """
        SELECT index_name, column_name
        FROM information_schema.statistics
        WHERE table_schema = DATABASE()
          AND table_name = %s
          AND non_unique = 0
        ORDER BY index_name, seq_in_index
        """,
        (table_name,),
    )
    by_index = {}
    for idx_name, col_name in cursor.fetchall():
        by_index.setdefault(idx_name, []).append(col_name.lower())
    target = [c.lower() for c in expected_columns]
    return any(cols == target for cols in by_index.values())


def _fk_exists(cursor, table_name, constraint_name):
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.table_constraints
        WHERE table_schema = DATABASE()
          AND table_name = %s
          AND constraint_name = %s
          AND constraint_type = 'FOREIGN KEY'
        """,
        (table_name, constraint_name),
    )
    return cursor.fetchone()[0] > 0


def _has_referencing_fks(cursor, ref_table, ref_column):
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.key_column_usage
        WHERE table_schema = DATABASE()
          AND referenced_table_name = %s
          AND referenced_column_name = %s
        """,
        (ref_table, ref_column),
    )
    return cursor.fetchone()[0] > 0


def _ensure_migrations_table(cursor):
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version VARCHAR(64) PRIMARY KEY,
            description VARCHAR(255) NOT NULL,
            checksum VARCHAR(64) NOT NULL,
            applied_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )


def _merge_duplicate_shops(cursor):
    """
    Safely merges duplicate rows in `shops` sharing the same case-insensitive trimmed name.
    Preserves canonical MIN(id) and repoints all `prices` and `product_urls` without data loss.
    """
    cursor.execute("UPDATE shops SET name = TRIM(name) WHERE name != TRIM(name)")
    cursor.execute(
        """
        SELECT LOWER(TRIM(name)) AS norm_name, GROUP_CONCAT(id ORDER BY id ASC) AS ids
        FROM shops
        GROUP BY LOWER(TRIM(name))
        HAVING COUNT(*) > 1
        """
    )
    dup_groups = cursor.fetchall()
    merged_count = 0

    for norm_name, ids_csv in dup_groups:
        ids = [int(x) for x in str(ids_csv).split(",")]
        keep_id = ids[0]
        dup_ids = ids[1:]
        _log("INFO", f"Migration: Merging duplicate shop '{norm_name}' ids {dup_ids} -> {keep_id}")

        for dup_id in dup_ids:
            cursor.execute("UPDATE prices SET shop_id = %s WHERE shop_id = %s", (keep_id, dup_id))

            # Merge product_urls carefully to avoid UNIQUE(product_id, shop_id) collisions
            cursor.execute(
                "SELECT id, product_id, product_url FROM product_urls WHERE shop_id = %s",
                (dup_id,),
            )
            for url_row_id, product_id, product_url in cursor.fetchall():
                cursor.execute(
                    "SELECT id FROM product_urls WHERE product_id = %s AND shop_id = %s",
                    (product_id, keep_id),
                )
                existing = cursor.fetchone()
                if existing:
                    cursor.execute("DELETE FROM product_urls WHERE id = %s", (url_row_id,))
                else:
                    cursor.execute(
                        "UPDATE product_urls SET shop_id = %s WHERE id = %s",
                        (keep_id, url_row_id),
                    )

            cursor.execute("DELETE FROM shops WHERE id = %s", (dup_id,))
            merged_count += 1

    return merged_count


def _merge_duplicate_products(cursor):
    """
    Safely merges duplicate rows in `products` sharing the same trimmed name.
    Preserves canonical MIN(id) and repoints all `prices` and `product_urls` without data loss.
    """
    cursor.execute("UPDATE products SET name = TRIM(name) WHERE name != TRIM(name)")
    cursor.execute(
        """
        SELECT TRIM(name) AS norm_name, GROUP_CONCAT(id ORDER BY id ASC) AS ids
        FROM products
        GROUP BY TRIM(name)
        HAVING COUNT(*) > 1
        """
    )
    dup_groups = cursor.fetchall()
    merged_count = 0

    for norm_name, ids_csv in dup_groups:
        ids = [int(x) for x in str(ids_csv).split(",")]
        keep_id = ids[0]
        dup_ids = ids[1:]
        _log("INFO", f"Migration: Merging duplicate product '{norm_name}' ids {dup_ids} -> {keep_id}")

        for dup_id in dup_ids:
            cursor.execute("UPDATE prices SET product_id = %s WHERE product_id = %s", (keep_id, dup_id))

            cursor.execute(
                "SELECT id, shop_id, product_url FROM product_urls WHERE product_id = %s",
                (dup_id,),
            )
            for url_row_id, shop_id, product_url in cursor.fetchall():
                cursor.execute(
                    "SELECT id FROM product_urls WHERE product_id = %s AND shop_id = %s",
                    (keep_id, shop_id),
                )
                existing = cursor.fetchone()
                if existing:
                    cursor.execute("DELETE FROM product_urls WHERE id = %s", (url_row_id,))
                else:
                    cursor.execute(
                        "UPDATE product_urls SET product_id = %s WHERE id = %s",
                        (keep_id, url_row_id),
                    )

            cursor.execute("DELETE FROM products WHERE id = %s", (dup_id,))
            merged_count += 1

    return merged_count


def _migration_0001_baseline_schema(cursor):
    """Ensures baseline tables exist with InnoDB and utf8mb4."""
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS products (
            id INT AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(255) NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS shops (
            id INT AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            url_pattern TEXT
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS prices (
            id INT AUTO_INCREMENT PRIMARY KEY,
            product_id INT NOT NULL,
            shop_id INT NOT NULL,
            price DECIMAL(10,2) NOT NULL,
            currency VARCHAR(10) DEFAULT 'PLN',
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products(id),
            FOREIGN KEY (shop_id) REFERENCES shops(id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS product_urls (
            id INT AUTO_INCREMENT PRIMARY KEY,
            product_id INT NOT NULL,
            product_url TEXT NOT NULL,
            shop_id INT NOT NULL,
            UNIQUE KEY unique_product_shop (product_id, shop_id),
            FOREIGN KEY (product_id) REFERENCES products(id),
            FOREIGN KEY (shop_id) REFERENCES shops(id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )


def _migration_0002_deduplicate_and_standardize(cursor):
    """
    Standardizes engine/charset, safely deduplicates legacy products/shops, adds canonical
    business keys (product_key, shop_key), metadata columns, anomaly flags on prices,
    and high-performance composite indexes for Grafana & window functions.
    """
    # 1) Normalize engine and charset on all core tables
    for table in ("products", "shops", "product_urls", "prices"):
        cursor.execute(
            f"ALTER TABLE {table} ENGINE=InnoDB, CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )

    # 2) Safely merge any legacy duplicates before adding UNIQUE constraints
    _merge_duplicate_shops(cursor)
    _merge_duplicate_products(cursor)

    # 3) Standardize `products`
    if not _column_exists(cursor, "products", "product_key"):
        cursor.execute("ALTER TABLE products ADD COLUMN product_key VARCHAR(191) NULL AFTER id")
    if not _column_exists(cursor, "products", "monitor"):
        cursor.execute("ALTER TABLE products ADD COLUMN monitor TINYINT(1) NOT NULL DEFAULT 1")
    if not _column_exists(cursor, "products", "notify_on_change"):
        cursor.execute("ALTER TABLE products ADD COLUMN notify_on_change TINYINT(1) NOT NULL DEFAULT 0")
    if not _column_exists(cursor, "products", "notify_on_anomaly"):
        cursor.execute("ALTER TABLE products ADD COLUMN notify_on_anomaly TINYINT(1) NOT NULL DEFAULT 1")
    if not _column_exists(cursor, "products", "created_at"):
        cursor.execute("ALTER TABLE products ADD COLUMN created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)")
    if not _column_exists(cursor, "products", "updated_at"):
        cursor.execute(
            "ALTER TABLE products ADD COLUMN updated_at DATETIME(6) NOT NULL "
            "DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"
        )

    # Backfill unique canonical product_key values
    cursor.execute("SELECT id, name, product_key FROM products ORDER BY id ASC")
    rows = cursor.fetchall()
    used_product_keys = {r[2] for r in rows if r[2]}
    for prod_id, prod_name, existing_key in rows:
        if existing_key:
            continue
        base_key = generate_product_key(prod_name, fallback_id=prod_id)
        candidate = base_key
        if candidate in used_product_keys:
            candidate = f"{base_key[:170]}-{prod_id}"
        suffix = 2
        while candidate in used_product_keys:
            candidate = f"{base_key[:165]}-{prod_id}-{suffix}"
            suffix += 1
        used_product_keys.add(candidate)
        cursor.execute("UPDATE products SET product_key = %s WHERE id = %s", (candidate, prod_id))

    cursor.execute("ALTER TABLE products MODIFY COLUMN product_key VARCHAR(191) NOT NULL")
    if not _unique_exists_on_columns(cursor, "products", ["product_key"]):
        cursor.execute("ALTER TABLE products ADD UNIQUE KEY uq_products_product_key (product_key)")
    if not _index_exists(cursor, "products", "idx_products_name"):
        cursor.execute("ALTER TABLE products ADD INDEX idx_products_name (name)")

    # 4) Standardize `shops`
    if not _column_exists(cursor, "shops", "shop_key"):
        cursor.execute("ALTER TABLE shops ADD COLUMN shop_key VARCHAR(64) NULL AFTER id")
    if not _column_exists(cursor, "shops", "base_url"):
        cursor.execute("ALTER TABLE shops ADD COLUMN base_url VARCHAR(255) NULL")
    if not _column_exists(cursor, "shops", "created_at"):
        cursor.execute("ALTER TABLE shops ADD COLUMN created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)")

    if _column_exists(cursor, "shops", "url_pattern"):
        cursor.execute(
            """
            UPDATE shops
            SET base_url = LEFT(TRIM(url_pattern), 255)
            WHERE base_url IS NULL AND url_pattern IS NOT NULL AND TRIM(url_pattern) != ''
            """
        )

    cursor.execute("SELECT id, name, shop_key FROM shops ORDER BY id ASC")
    shop_rows = cursor.fetchall()
    used_shop_keys = {r[2] for r in shop_rows if r[2]}
    for shop_id, shop_name, existing_key in shop_rows:
        if existing_key:
            continue
        base_key = normalize_shop_key(shop_name)
        candidate = base_key
        if candidate in used_shop_keys:
            candidate = f"{base_key[:50]}-{shop_id}"
        used_shop_keys.add(candidate)
        cursor.execute("UPDATE shops SET shop_key = %s WHERE id = %s", (candidate, shop_id))

    cursor.execute("ALTER TABLE shops MODIFY COLUMN shop_key VARCHAR(64) NOT NULL")
    if not _unique_exists_on_columns(cursor, "shops", ["shop_key"]):
        cursor.execute("ALTER TABLE shops ADD UNIQUE KEY uq_shops_shop_key (shop_key)")
    if not _unique_exists_on_columns(cursor, "shops", ["name"]):
        cursor.execute("ALTER TABLE shops ADD UNIQUE KEY uq_shops_name (name)")

    # 5) Standardize `product_urls`
    if not _column_exists(cursor, "product_urls", "is_active"):
        cursor.execute("ALTER TABLE product_urls ADD COLUMN is_active TINYINT(1) NOT NULL DEFAULT 1")
    if not _column_exists(cursor, "product_urls", "last_checked_at"):
        cursor.execute("ALTER TABLE product_urls ADD COLUMN last_checked_at DATETIME(6) NULL")
    if not _column_exists(cursor, "product_urls", "last_status_code"):
        cursor.execute("ALTER TABLE product_urls ADD COLUMN last_status_code SMALLINT NULL")
    if not _column_exists(cursor, "product_urls", "last_error"):
        cursor.execute("ALTER TABLE product_urls ADD COLUMN last_error VARCHAR(512) NULL")
    if not _column_exists(cursor, "product_urls", "created_at"):
        cursor.execute("ALTER TABLE product_urls ADD COLUMN created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)")
    if not _column_exists(cursor, "product_urls", "updated_at"):
        cursor.execute(
            "ALTER TABLE product_urls ADD COLUMN updated_at DATETIME(6) NOT NULL "
            "DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"
        )
    if not _unique_exists_on_columns(cursor, "product_urls", ["product_id", "shop_id"]):
        cursor.execute("ALTER TABLE product_urls ADD UNIQUE KEY uq_product_urls_product_shop (product_id, shop_id)")
    if not _index_exists(cursor, "product_urls", "idx_product_urls_shop"):
        cursor.execute("ALTER TABLE product_urls ADD INDEX idx_product_urls_shop (shop_id)")

    # 6) Standardize & optimize `prices`
    id_info = _column_info(cursor, "prices", "id")
    if id_info and id_info[0].lower() != "bigint" and not _has_referencing_fks(cursor, "prices", "id"):
        cursor.execute("ALTER TABLE prices MODIFY COLUMN id BIGINT NOT NULL AUTO_INCREMENT")

    cursor.execute("UPDATE prices SET currency = 'PLN' WHERE currency IS NULL OR TRIM(currency) = ''")
    cursor.execute("UPDATE prices SET currency = UPPER(LEFT(TRIM(currency), 3))")
    cursor.execute("ALTER TABLE prices MODIFY COLUMN currency CHAR(3) NOT NULL DEFAULT 'PLN'")

    if not _column_exists(cursor, "prices", "is_anomaly"):
        cursor.execute("ALTER TABLE prices ADD COLUMN is_anomaly TINYINT(1) NOT NULL DEFAULT 0")
    if not _column_exists(cursor, "prices", "status"):
        cursor.execute(
            "ALTER TABLE prices ADD COLUMN status ENUM('ok', 'anomaly', 'suspect') NOT NULL DEFAULT 'ok'"
        )
    if not _column_exists(cursor, "prices", "http_status"):
        cursor.execute("ALTER TABLE prices ADD COLUMN http_status SMALLINT NULL")
    if not _column_exists(cursor, "prices", "raw_price"):
        cursor.execute("ALTER TABLE prices ADD COLUMN raw_price VARCHAR(255) NULL")

    if not _index_exists(cursor, "prices", "idx_prices_prod_shop_ts_id"):
        cursor.execute(
            "ALTER TABLE prices ADD INDEX idx_prices_prod_shop_ts_id (product_id, shop_id, timestamp, id)"
        )
    if not _index_exists(cursor, "prices", "idx_prices_prod_shop_valid_ts"):
        cursor.execute(
            "ALTER TABLE prices ADD INDEX idx_prices_prod_shop_valid_ts (product_id, shop_id, is_anomaly, timestamp, id)"
        )
    if not _index_exists(cursor, "prices", "idx_prices_timestamp"):
        cursor.execute("ALTER TABLE prices ADD INDEX idx_prices_timestamp (timestamp)")


def _migration_0003_scrape_runs_anomaly_events_and_views(cursor):
    """
    Creates `scrape_runs` and `anomaly_events` audit/forensics tables, links `prices.run_id`,
    and creates analytics/Grafana SQL views (`v_clean_prices`, `v_latest_prices`).
    """
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS scrape_runs (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            started_at DATETIME(6) NOT NULL,
            finished_at DATETIME(6) NULL,
            status ENUM('running', 'completed', 'partial_error', 'failed') NOT NULL DEFAULT 'running',
            products_checked INT NOT NULL DEFAULT 0,
            prices_saved INT NOT NULL DEFAULT 0,
            errors_count INT NOT NULL DEFAULT 0,
            anomalies_count INT NOT NULL DEFAULT 0,
            notes VARCHAR(512) NULL,
            INDEX idx_scrape_runs_started_at (started_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )

    if not _column_exists(cursor, "prices", "run_id"):
        cursor.execute("ALTER TABLE prices ADD COLUMN run_id BIGINT NULL AFTER shop_id")
    if not _index_exists(cursor, "prices", "idx_prices_run_id"):
        cursor.execute("ALTER TABLE prices ADD INDEX idx_prices_run_id (run_id)")
    if not _fk_exists(cursor, "prices", "fk_prices_run_id"):
        cursor.execute(
            """
            ALTER TABLE prices
            ADD CONSTRAINT fk_prices_run_id
            FOREIGN KEY (run_id) REFERENCES scrape_runs(id)
            ON DELETE SET NULL
            """
        )

    # Match prices.id column type cleanly in case an external FK prevented BIGINT upgrade
    price_id_info = _column_info(cursor, "prices", "id")
    price_id_type = "BIGINT" if (price_id_info and price_id_info[0].lower() == "bigint") else "INT"

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS anomaly_events (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            price_id {price_id_type} NULL,
            product_id INT NOT NULL,
            shop_id INT NOT NULL,
            previous_price DECIMAL(10,2) NULL,
            current_price DECIMAL(10,2) NOT NULL,
            price_diff DECIMAL(10,2) NULL,
            percent_change DECIMAL(8,2) NOT NULL,
            threshold_percent DECIMAL(6,2) NOT NULL,
            likely_false_positive TINYINT(1) NOT NULL DEFAULT 0,
            signals_json JSON NULL,
            capture_mode VARCHAR(32) NULL,
            screenshot_path VARCHAR(512) NULL,
            html_path VARCHAR(512) NULL,
            metadata_path VARCHAR(512) NULL,
            page_title VARCHAR(512) NULL,
            raw_price VARCHAR(255) NULL,
            http_status SMALLINT NULL,
            detected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_anomaly_events_prod_shop_dt (product_id, shop_id, detected_at),
            INDEX idx_anomaly_events_detected_at (detected_at),
            CONSTRAINT fk_anomaly_events_price
                FOREIGN KEY (price_id) REFERENCES prices(id) ON DELETE SET NULL,
            CONSTRAINT fk_anomaly_events_product
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
            CONSTRAINT fk_anomaly_events_shop
                FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )

    cursor.execute(
        """
        CREATE OR REPLACE VIEW v_clean_prices AS
        SELECT
            pr.id AS price_id,
            pr.product_id,
            p.product_key,
            p.name AS product_name,
            pr.shop_id,
            s.shop_key,
            s.name AS shop_name,
            pu.product_url,
            pr.price,
            pr.currency,
            pr.timestamp,
            pr.status,
            pr.run_id
        FROM prices pr
        JOIN products p ON p.id = pr.product_id
        JOIN shops s ON s.id = pr.shop_id
        LEFT JOIN product_urls pu ON pu.product_id = pr.product_id AND pu.shop_id = pr.shop_id
        WHERE pr.is_anomaly = 0
        """
    )

    cursor.execute(
        """
        CREATE OR REPLACE VIEW v_latest_prices AS
        SELECT
            price_id,
            product_id,
            product_key,
            product_name,
            shop_id,
            shop_key,
            shop_name,
            product_url,
            price,
            currency,
            timestamp,
            status
        FROM (
            SELECT
                v.*,
                ROW_NUMBER() OVER (
                    PARTITION BY v.product_id, v.shop_id
                    ORDER BY v.timestamp DESC, v.price_id DESC
                ) AS rn
            FROM v_clean_prices v
        ) ranked
        WHERE rn = 1
        """
    )


MIGRATIONS = [
    (
        "0001_baseline_schema",
        "Ensure baseline products, shops, prices, and product_urls tables exist",
        _migration_0001_baseline_schema,
    ),
    (
        "0002_deduplicate_and_standardize",
        "Convert to InnoDB/utf8mb4, merge duplicate products/shops, add product_key/shop_key, anomaly flags, and composite indexes",
        _migration_0002_deduplicate_and_standardize,
    ),
    (
        "0003_scrape_runs_anomaly_events_and_views",
        "Add scrape_runs, anomaly_events tables, prices.run_id FK, and v_clean_prices/v_latest_prices views",
        _migration_0003_scrape_runs_anomaly_events_and_views,
    ),
]


def get_migration_status_with_conn(conn):
    """
    Inspects an open MySQL connection and returns current migration state, pending
    migrations, table row counts, and duplicate-merge counts.
    """
    cursor = conn.cursor()
    try:
        applied = {}
        if _table_exists(cursor, "schema_migrations"):
            cursor.execute("SELECT version, description, applied_at FROM schema_migrations ORDER BY version ASC")
            for ver, desc, applied_at in cursor.fetchall():
                applied[ver] = {"version": ver, "description": desc, "applied_at": str(applied_at)}

        pending = [
            {"version": ver, "description": desc}
            for ver, desc, _ in MIGRATIONS
            if ver not in applied
        ]

        table_counts = {}
        for tbl in ("products", "shops", "product_urls", "prices", "scrape_runs", "anomaly_events"):
            if _table_exists(cursor, tbl):
                cursor.execute(f"SELECT COUNT(*) FROM {tbl}")
                table_counts[tbl] = cursor.fetchone()[0]
            else:
                table_counts[tbl] = None

        duplicate_products = 0
        if table_counts.get("products"):
            cursor.execute(
                """
                SELECT COALESCE(SUM(cnt - 1), 0)
                FROM (SELECT COUNT(*) AS cnt FROM products GROUP BY TRIM(name) HAVING COUNT(*) > 1) t
                """
            )
            duplicate_products = int(cursor.fetchone()[0] or 0)

        duplicate_shops = 0
        if table_counts.get("shops"):
            cursor.execute(
                """
                SELECT COALESCE(SUM(cnt - 1), 0)
                FROM (SELECT COUNT(*) AS cnt FROM shops GROUP BY LOWER(TRIM(name)) HAVING COUNT(*) > 1) t
                """
            )
            duplicate_shops = int(cursor.fetchone()[0] or 0)

        return {
            "applied": list(applied.values()),
            "pending": pending,
            "up_to_date": len(pending) == 0,
            "table_counts": table_counts,
            "duplicate_products": duplicate_products,
            "duplicate_shops": duplicate_shops,
        }
    finally:
        cursor.close()


def apply_migrations_with_conn(conn, dry_run=False):
    """
    Applies all pending schema migrations on an existing MySQL connection.
    Idempotent: already-applied migrations are skipped.
    """
    cursor = conn.cursor()
    try:
        if dry_run:
            status = get_migration_status_with_conn(conn)
            return {
                "dry_run": True,
                "applied_now": [],
                "would_apply": [m["version"] for m in status["pending"]],
                "status": status,
            }

        _ensure_migrations_table(cursor)
        conn.commit()

        cursor.execute("SELECT version FROM schema_migrations")
        already_applied = {row[0] for row in cursor.fetchall()}

        applied_now = []
        for version, description, fn in MIGRATIONS:
            if version in already_applied:
                continue
            _log("INFO", f"Applying database migration {version}: {description}")
            fn(cursor)
            cursor.execute(
                """
                INSERT INTO schema_migrations (version, description, checksum, applied_at)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    version,
                    description,
                    _checksum(f"{version}:{description}"),
                    datetime.now(timezone.utc).replace(tzinfo=None),
                ),
            )
            conn.commit()
            applied_now.append(version)
            _log("INFO", f"Completed database migration {version}")

        status = get_migration_status_with_conn(conn)
        return {
            "dry_run": False,
            "applied_now": applied_now,
            "would_apply": [],
            "status": status,
        }
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        cursor.close()
