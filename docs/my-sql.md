# MySQL Database Architecture & Migrations

Easy Price Monitor uses a normalized **InnoDB / `utf8mb4`** MySQL 8+ schema with versioned, automatic migrations (`storage/migrations.py`), composite time-series indexes, UTC timestamps, and full anomaly/audit tracking.

---

## Entity-Relationship Diagram

```mermaid
erDiagram
    products ||--o{ product_urls : "tracked_at"
    shops ||--o{ product_urls : "lists"
    products ||--o{ prices : "has_history"
    shops ||--o{ prices : "quoted_by"
    scrape_runs ||--o{ prices : "recorded_in"
    prices ||--o{ anomaly_events : "flagged_as"
    products ||--o{ anomaly_events : "experienced"
    shops ||--o{ anomaly_events : "occurred_at"

    products {
        INT id PK
        VARCHAR product_key UK
        VARCHAR name
        TINYINT monitor
        TINYINT notify_on_change
        TINYINT notify_on_anomaly
        DATETIME created_at
        DATETIME updated_at
    }

    shops {
        INT id PK
        VARCHAR shop_key UK
        VARCHAR name UK
        VARCHAR base_url
        DATETIME created_at
    }

    product_urls {
        INT id PK
        INT product_id FK
        INT shop_id FK
        TEXT product_url
        TINYINT is_active
        DATETIME last_checked_at
        SMALLINT last_status_code
        VARCHAR last_error
    }

    scrape_runs {
        BIGINT id PK
        DATETIME started_at
        DATETIME finished_at
        ENUM status
        INT products_checked
        INT prices_saved
        INT errors_count
        INT anomalies_count
    }

    prices {
        BIGINT id PK
        INT product_id FK
        INT shop_id FK
        BIGINT run_id FK
        DECIMAL price
        CHAR currency
        DATETIME timestamp
        TINYINT is_anomaly
        ENUM status
        SMALLINT http_status
        VARCHAR raw_price
    }

    anomaly_events {
        BIGINT id PK
        BIGINT price_id FK
        INT product_id FK
        INT shop_id FK
        DECIMAL previous_price
        DECIMAL current_price
        DECIMAL price_diff
        DECIMAL percent_change
        DECIMAL threshold_percent
        TINYINT likely_false_positive
        JSON signals_json
        VARCHAR capture_mode
        VARCHAR screenshot_path
        VARCHAR html_path
        VARCHAR metadata_path
        DATETIME detected_at
    }

    schema_migrations {
        VARCHAR version PK
        VARCHAR description
        VARCHAR checksum
        DATETIME applied_at
    }
```

---

## Key Design Decisions

1. **Decoupled Canonical Business Keys (`product_key`, `shop_key`)**
   - `products.id` remains an auto-increment surrogate primary key (preserving existing IDs for Grafana dashboards).
   - `products.product_key` (`UNIQUE`) is a stable slug (e.g. `asrock-x870-pro-rs`) matching `key` in `products.json`. Fixing a typo or renaming a product's display `name` no longer splits its price history.
2. **Composite Time-Series Indexes on `prices`**
   - `idx_prices_prod_shop_ts_id (product_id, shop_id, timestamp, id)` — optimizes window functions and per-product history queries.
   - `idx_prices_prod_shop_valid_ts (product_id, shop_id, is_anomaly, timestamp, id)` — instant lookup of the latest valid non-anomaly baseline.
   - `idx_prices_timestamp (timestamp)` — fast time-window filtering for Grafana `$__timeFilter(pr.timestamp)`.
3. **Anomaly Isolation (Clean Graphs & No Bounceback False Alerts)**
   - Detected anomalies are flagged in `prices` (`is_anomaly = 1`, `status = 'anomaly'|'suspect'`) and logged with snapshot paths & diagnostic signals in `anomaly_events`.
   - Price change detection compares the newest reading against the **latest valid (`is_anomaly = 0`)** reading, so a temporary scraper glitch does not trigger a second reverse anomaly alert when the price returns to normal.
4. **Built-in SQL Views**
   - `v_clean_prices` — joins `prices`, `products`, `shops`, and `product_urls` excluding anomalies (`is_anomaly = 0`). Ideal for Grafana dashboards.
   - `v_latest_prices` — latest valid price per `(product, shop)` pair.
5. **Single Connection per Run + UTC Timestamps**
   - `MySQLStorage` reuses a single MySQL connection across migrations, product sync, `scrape_runs`, price writes, change queries, and anomaly recording. All timestamps are stored in UTC.

---

## Migrating an Existing Database

Migrations run **automatically** on startup when using `--handlers mysql`, or can be inspected and executed explicitly using `migrate_db.py`:

```bash
# 1. Recommended: take a compressed backup first
./database_backup.sh

# 2. Check current schema version, pending migrations, and any duplicate names
python migrate_db.py --status

# 3. Preview pending migrations without modifying the database
python migrate_db.py --dry-run

# 4. Apply migrations safely (preserves all existing IDs and historical prices)
python migrate_db.py

# 5. Optional: sync products.json with MySQL and upgrade configs to clean v2 format
#    (automatically saves timestamped .bak backups before rewriting JSON files)
python migrate_db.py --sync-products --standardize-config
```

You can also trigger status/migrations directly via the main script:
```bash
python easyPriceMonitor.py --db-status
python easyPriceMonitor.py --migrate-db
```

### What the migration does on a legacy database
- Converts all core tables to `InnoDB` + `utf8mb4_unicode_ci`.
- Safely merges any legacy duplicate `products.name` or `shops.name` rows (repointing `prices` and merging `product_urls` without data loss).
- Preserves existing `products.id` and `shops.id` so existing Grafana dashboards continue working immediately.
- Backfills unique `product_key` and `shop_key` values.
- Upgrades `prices.id` to `BIGINT`, normalizes `currency` to `CHAR(3)`, adds anomaly columns & composite indexes, creates `scrape_runs`, `anomaly_events`, `schema_migrations`, and SQL views `v_clean_prices` / `v_latest_prices`.
