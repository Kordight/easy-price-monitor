"""
Unit and live MySQL 8.0 integration tests for standardized config v2,
versioned database migrations (including legacy duplicate merging),
MySQLStorage connection reuse, scrape_runs, anomaly isolation, and Grafana views.

Set EPM_TEST_MYSQL_PORT (and optionally EPM_TEST_MYSQL_HOST / USER / PASSWORD / DB)
to run the live MySQL integration tests.
"""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import tempfile
import unittest

import utils
from storage.mysql_storage import MySQLStorage, _normalize_timestamp_utc


class TestConfigStandardization(unittest.TestCase):
    def test_generate_product_key_and_shop_key(self):
        self.assertEqual(utils.generate_product_key("ASRock X870 Pro RS"), "asrock-x870-pro-rs")
        self.assertEqual(utils.generate_product_key("Płyta główna / Żółć 123"), "pyta-gowna-zoc-123")
        self.assertEqual(utils.generate_product_key("", fallback_id=7), "product-7")
        self.assertEqual(utils.normalize_shop_key(" X-Kom "), "x-kom")

    def test_load_products_normalizes_legacy_id_format_and_dedups_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "products.json")
            legacy = {
                "products": [
                    {
                        "id": 1,
                        "name": "Sony PlayStation 5 Pro",
                        "notify_on_anomaly": True,
                        "shops": [{"name": "x-kom", "url": "https://www.x-kom.pl/p/1.html"}],
                    },
                    {
                        "id": 2,
                        "name": "Sony PlayStation 5 Pro",
                        "monitor": False,
                        "shops": [{"name": "MediaExpert", "url": "https://www.mediaexpert.pl/p/2"}],
                    },
                ]
            }
            with open(path, "w", encoding="utf-8") as f:
                json.dump(legacy, f)

            products = utils.load_products(path)
            self.assertEqual(len(products), 2)
            self.assertEqual(products[0]["key"], "sony-playstation-5-pro")
            self.assertEqual(products[1]["key"], "sony-playstation-5-pro-2")
            self.assertEqual(products[0]["shops"][0]["key"], "x-kom")
            self.assertEqual(products[1]["shops"][0]["key"], "mediaexpert")
            self.assertTrue(products[0]["monitor"])
            self.assertFalse(products[1]["monitor"])

    def test_normalize_app_config_v1_and_v2_equivalence(self):
        v1 = {
            "settings": [
                {
                    "bUseDelayInterval": True,
                    "interval": [{"minIntervalSeconds": 7, "maxInterval": 15}],
                    "alerts": {
                        "bEnableAlerts": True,
                        "percentDropThreshold": 4.5,
                        "anomalyThresholdPercent": 85,
                        "ProductIDs": [7, 9],
                        "snapshot": {
                            "bEnableSnapshots": True,
                            "screenshotDelivery": "both",
                            "attachHtmlSnapshot": True,
                        },
                    },
                    "email": {
                        "smtpServer": "smtp.example.com",
                        "smtpPort": 465,
                        "user": "bot@example.com",
                        "password": "secret",
                        "from": "bot@example.com",
                        "to": "me@example.com",
                    },
                }
            ]
        }
        v2 = {
            "schema_version": 2,
            "delay": {"enabled": True, "min_seconds": 7, "max_seconds": 15},
            "alerts": {
                "enabled": True,
                "change_threshold_percent": 4.5,
                "anomaly_threshold_percent": 85.0,
                "product_keys": [],
                "legacy_product_ids": [7, 9],
                "snapshot": {
                    "enabled": True,
                    "screenshot_delivery": "both",
                    "attach_html_snapshot": True,
                },
            },
            "email": {
                "smtp_server": "smtp.example.com",
                "smtp_port": 465,
                "user": "bot@example.com",
                "password": "secret",
                "from": "bot@example.com",
                "to": ["me@example.com"],
            },
        }
        n1 = utils.normalize_app_config(v1)
        n2 = utils.normalize_app_config(v2)
        self.assertEqual(n1, n2)
        self.assertEqual(n1["alerts"]["change_threshold_percent"], 4.5)
        self.assertEqual(n1["alerts"]["anomaly_threshold_percent"], 85.0)
        self.assertEqual(n1["alerts"]["snapshot"]["screenshotDelivery"], "both")
        self.assertTrue(n1["alerts"]["snapshot"]["attachHtmlSnapshot"])
        self.assertEqual(n1["email"]["to"], ["me@example.com"])

    def test_standardize_config_files_creates_backups_and_maps_product_ids(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p_path = os.path.join(tmpdir, "products.json")
            c_path = os.path.join(tmpdir, "easyPrice_monitor_config.json")
            with open(p_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "products": [
                            {
                                "id": 1,
                                "name": "Sony PlayStation 5 Pro",
                                "notify_on_anomaly": True,
                                "shops": [{"name": "x-kom", "url": "https://www.x-kom.pl/p/1.html"}],
                            }
                        ]
                    },
                    f,
                )
            with open(c_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "settings": [
                            {
                                "bUseDelayInterval": False,
                                "interval": [{"minIntervalSeconds": 5, "maxInterval": 10}],
                                "alerts": {
                                    "bEnableAlerts": True,
                                    "percentDropThreshold": 5.0,
                                    "anomalyThresholdPercent": 80,
                                    "ProductIDs": [7],
                                },
                                "email": {
                                    "smtpServer": "smtp.gmail.com",
                                    "smtpPort": 587,
                                    "user": "u@gmail.com",
                                    "password": "pw",
                                    "from": "u@gmail.com",
                                    "to": ["dest@gmail.com"],
                                },
                            }
                        ]
                    },
                    f,
                )

            p_bak, clean_products = utils.standardize_products_file(p_path, backup=True)
            c_bak, clean_cfg = utils.standardize_app_config_file(
                c_path, backup=True, id_to_key_map={7: "sony-playstation-5-pro"}
            )
            self.assertTrue(os.path.isfile(p_bak))
            self.assertTrue(os.path.isfile(c_bak))
            self.assertEqual(clean_products[0]["key"], "sony-playstation-5-pro")
            self.assertNotIn("id", clean_products[0])
            self.assertEqual(clean_cfg["schema_version"], 2)
            self.assertEqual(clean_cfg["alerts"]["product_keys"], ["sony-playstation-5-pro"])
            self.assertNotIn("legacy_product_ids", clean_cfg["alerts"])

    def test_normalize_timestamp_utc(self):
        dt = _normalize_timestamp_utc("2026-12-08T22:00:00+02:00")
        self.assertEqual(dt, datetime(2026, 12, 8, 20, 0, 0))
        self.assertIsNone(dt.tzinfo)


@unittest.skipUnless(
    os.environ.get("EPM_TEST_MYSQL_PORT"),
    "Set EPM_TEST_MYSQL_PORT to run live MySQL 8.0 migration integration tests",
)
class TestLiveMySQLMigrationsAndStorage(unittest.TestCase):
    def setUp(self):
        self.db_config = {
            "host": os.environ.get("EPM_TEST_MYSQL_HOST", "127.0.0.1"),
            "port": int(os.environ["EPM_TEST_MYSQL_PORT"]),
            "user": os.environ.get("EPM_TEST_MYSQL_USER", "root"),
            "password": os.environ.get("EPM_TEST_MYSQL_PASSWORD", "testpass"),
            "database": os.environ.get("EPM_TEST_MYSQL_DB", "easy_price_monitor_test"),
        }
        import mysql.connector

        conn = mysql.connector.connect(
            host=self.db_config["host"],
            port=self.db_config["port"],
            user=self.db_config["user"],
            password=self.db_config["password"],
        )
        cur = conn.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS `{self.db_config['database']}`")
        cur.execute(f"CREATE DATABASE `{self.db_config['database']}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        conn.commit()
        cur.close()
        conn.close()

    def _seed_legacy_database(self):
        import mysql.connector

        conn = mysql.connector.connect(**self.db_config)
        cur = conn.cursor()
        # Exact legacy schema from original repository
        cur.execute(
            """
            CREATE TABLE products (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(255) NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE shops (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                url_pattern TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE prices (
                id INT AUTO_INCREMENT PRIMARY KEY,
                product_id INT NOT NULL,
                shop_id INT NOT NULL,
                price DECIMAL(10,2) NOT NULL,
                currency VARCHAR(10) DEFAULT 'PLN',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (product_id) REFERENCES products(id),
                FOREIGN KEY (shop_id) REFERENCES shops(id)
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE product_urls (
                id INT AUTO_INCREMENT PRIMARY KEY,
                product_id INT NOT NULL,
                product_url TEXT NOT NULL,
                shop_id INT NOT NULL,
                UNIQUE KEY unique_product_shop (product_id, shop_id),
                FOREIGN KEY (product_id) REFERENCES products(id),
                FOREIGN KEY (shop_id) REFERENCES shops(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )

        # Seed legacy data WITH realistic messiness:
        # - Duplicate shop names: 'x-kom' (id=1) and 'X-Kom ' (id=2)
        # - Duplicate product names: 'Sony PlayStation 5 Pro' (id=7) and ' Sony PlayStation 5 Pro ' (id=8)
        # - Non-sequential IDs (7, 8, 9) like in a real production DB referenced by Grafana
        cur.execute("INSERT INTO shops (id, name, url_pattern) VALUES (1, 'x-kom', 'https://www.x-kom.pl'), (2, 'X-Kom ', NULL)")
        cur.execute(
            "INSERT INTO products (id, name) VALUES (7, 'Sony PlayStation 5 Pro'), (8, ' Sony PlayStation 5 Pro '), (9, 'RTX 5090')"
        )
        cur.execute(
            """
            INSERT INTO product_urls (product_id, shop_id, product_url) VALUES
            (7, 1, 'https://www.x-kom.pl/p/ps5-pro.html'),
            (8, 2, 'https://www.x-kom.pl/p/ps5-pro-old.html'),
            (9, 1, 'https://www.x-kom.pl/p/rtx-5090.html')
            """
        )
        cur.execute(
            """
            INSERT INTO prices (product_id, shop_id, price, currency, timestamp) VALUES
            (7, 1, 8999.00, 'PLN', '2026-12-01 10:00:00'),
            (8, 2, 8799.00, '',    '2026-12-02 10:00:00'),
            (9, 1, 11999.00, 'pln', '2026-12-01 10:00:00'),
            (9, 1, 11499.00, NULL,  '2026-12-02 10:00:00')
            """
        )
        conn.commit()
        cur.close()
        conn.close()

    def test_legacy_migration_deduplication_idempotency_and_grafana_compat(self):
        self._seed_legacy_database()

        with MySQLStorage(self.db_config, auto_migrate=False) as db:
            # 1) Dry run inspects without mutating
            dry = db.migrate(dry_run=True)
            self.assertEqual(len(dry["would_apply"]), 3)
            self.assertEqual(dry["status"]["duplicate_products"], 1)
            self.assertEqual(dry["status"]["duplicate_shops"], 1)

            # 2) Real migration
            applied = db.migrate(dry_run=False)
            self.assertEqual(len(applied["applied_now"]), 3)
            self.assertTrue(applied["status"]["up_to_date"])
            self.assertEqual(applied["status"]["duplicate_products"], 0)
            self.assertEqual(applied["status"]["duplicate_shops"], 0)

            # Zero price rows lost!
            self.assertEqual(applied["status"]["table_counts"]["prices"], 4)
            # Duplicates merged cleanly: 3 -> 2 products, 2 -> 1 shop
            self.assertEqual(applied["status"]["table_counts"]["products"], 2)
            self.assertEqual(applied["status"]["table_counts"]["shops"], 1)

            # Existing Grafana IDs preserved (7 and 9!)
            id_map = db.get_id_to_key_map()
            self.assertEqual(id_map, {7: "sony-playstation-5-pro", 9: "rtx-5090"})

            # 3) Second migration run is 100% idempotent
            second = db.migrate(dry_run=False)
            self.assertEqual(second["applied_now"], [])

            # 4) Verify legacy Grafana query AND new v_clean_prices view both work
            cur = db.conn.cursor(dictionary=True)
            cur.execute(
                """
                SELECT UNIX_TIMESTAMP(pr.timestamp) AS time_sec, pr.price AS value,
                       CONCAT(SUBSTRING_INDEX(p.name, ' ', 5), ' - ', s.name) AS metric
                FROM prices pr
                JOIN shops s ON s.id = pr.shop_id
                JOIN products p ON p.id = pr.product_id
                WHERE pr.product_id IN (7, 9)
                ORDER BY pr.timestamp
                """
            )
            grafana_rows = cur.fetchall()
            self.assertEqual(len(grafana_rows), 4)

            cur.execute("SELECT COUNT(*) AS cnt FROM v_clean_prices")
            self.assertEqual(cur.fetchone()["cnt"], 4)

            cur.execute("SELECT product_key, price FROM v_latest_prices ORDER BY product_id")
            latest_rows = cur.fetchall()
            self.assertEqual(len(latest_rows), 2)
            self.assertEqual(float(latest_rows[0]["price"]), 8799.0)
            self.assertEqual(float(latest_rows[1]["price"]), 11499.0)
            cur.close()

    def test_anomaly_isolation_prevents_bounceback_false_alerts_and_rename_keeps_history(self):
        with MySQLStorage(self.db_config, auto_migrate=True) as db:
            # 1) Save baseline price 8999.00
            run1 = db.start_run()
            db.save_prices(
                [
                    {
                        "product": "Sony PlayStation 5 Pro",
                        "product_key": "sony-playstation-5-pro",
                        "shop": "x-kom",
                        "price": 8999.00,
                        "date": "2026-12-08T10:00:00+00:00",
                        "product_url": "https://www.x-kom.pl/p/ps5.html",
                        "http_status": 200,
                        "raw_price": "Cena: 8 999,00 zł",
                    }
                ],
                run_id=run1,
            )
            db.finish_run(run1, status="completed", products_checked=1, prices_saved=1)

            # 2) Save anomalous price 329.00
            run2 = db.start_run()
            saved_ids = db.save_prices(
                [
                    {
                        "product": "Sony PlayStation 5 Pro",
                        "product_key": "sony-playstation-5-pro",
                        "shop": "x-kom",
                        "price": 329.00,
                        "date": "2026-12-08T12:00:00+00:00",
                        "product_url": "https://www.x-kom.pl/p/ps5.html",
                        "http_status": 200,
                        "raw_price": "Cena: 329,00 zł miesięcznie",
                    }
                ],
                run_id=run2,
            )
            changes = db.get_price_changes(product_keys=["sony-playstation-5-pro"])
            self.assertEqual(len(changes), 1)
            self.assertEqual(float(changes[0]["previous_price"]), 8999.0)
            self.assertEqual(float(changes[0]["price"]), 329.0)
            self.assertEqual(float(changes[0]["percent_change"]), -96.34)

            # Flag anomaly in DB & record anomaly_events
            anomaly_alert = dict(changes[0])
            anomaly_alert["is_anomaly"] = True
            anomaly_alert["anomaly_threshold"] = 90.0
            anomaly_alert["detected_at"] = "2026-12-08T12:00:05+00:00"
            anomaly_alert["snapshot"] = {
                "capture_mode": "live",
                "screenshot_path": "snapshots/ps5.png",
                "html_path": "snapshots/ps5.html",
                "metadata_path": "snapshots/ps5.json",
                "page_title": "Sony PS5 Pro",
                "raw_price": "Cena: 329,00 zł miesięcznie",
                "status_code": 200,
                "signals": ["Extracted price text looks like an installment/monthly rate"],
                "likely_false_positive": True,
            }
            recorded = db.record_anomaly_alerts([anomaly_alert], saved_price_ids=saved_ids)
            self.assertEqual(recorded, 1)
            db.finish_run(run2, status="completed", products_checked=1, prices_saved=1, anomalies_count=1)

            # v_clean_prices must exclude the 329.00 anomaly!
            cur = db.conn.cursor(dictionary=True)
            cur.execute("SELECT price FROM v_clean_prices")
            clean_prices = [float(r["price"]) for r in cur.fetchall()]
            self.assertEqual(clean_prices, [8999.0])

            # anomaly_events contains forensic snapshot metadata
            cur.execute("SELECT * FROM anomaly_events")
            events = cur.fetchall()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["screenshot_path"], "snapshots/ps5.png")
            self.assertEqual(events[0]["likely_false_positive"], 1)
            cur.close()

            # 3) Next run: price returns to 8999.00 -> MUST compare against 10:00 valid 8999.00 (0% change, NO bounceback alert!)
            run3 = db.start_run()
            db.save_prices(
                [
                    {
                        "product": "Sony PlayStation 5 Pro",
                        "product_key": "sony-playstation-5-pro",
                        "shop": "x-kom",
                        "price": 8999.00,
                        "date": "2026-12-08T14:00:00+00:00",
                        "product_url": "https://www.x-kom.pl/p/ps5.html",
                        "http_status": 200,
                    }
                ],
                run_id=run3,
            )
            changes_after_recovery = db.get_price_changes(product_keys=["sony-playstation-5-pro"])
            self.assertEqual(len(changes_after_recovery), 1)
            self.assertEqual(float(changes_after_recovery[0]["previous_price"]), 8999.0)
            self.assertEqual(float(changes_after_recovery[0]["price_diff"]), 0.0)
            self.assertEqual(float(changes_after_recovery[0]["percent_change"]), 0.0)

            # 4) Rename product display name while keeping same product_key -> keeps same product_id & history!
            orig_id = db.get_product_ids_by_keys(["sony-playstation-5-pro"])[0]
            sync_info = db.sync_products_from_config(
                [
                    {
                        "key": "sony-playstation-5-pro",
                        "name": "Sony PlayStation 5 Pro 2TB (Renamed)",
                        "monitor": True,
                        "notify_on_change": True,
                        "notify_on_anomaly": True,
                        "shops": [{"name": "x-kom", "url": "https://www.x-kom.pl/p/ps5-new.html"}],
                    }
                ]
            )
            self.assertEqual(sync_info["key_to_id"]["sony-playstation-5-pro"], orig_id)
            self.assertEqual(len(db.get_all_product_ids()), 1)

    def test_migrate_db_cli_end_to_end(self):
        self._seed_legacy_database()
        with tempfile.TemporaryDirectory() as tmpdir:
            mysql_cfg_path = os.path.join(tmpdir, "mysql_config.json")
            prod_path = os.path.join(tmpdir, "products.json")
            app_path = os.path.join(tmpdir, "easyPrice_monitor_config.json")

            with open(mysql_cfg_path, "w", encoding="utf-8") as f:
                json.dump({"connection": self.db_config}, f)
            with open(prod_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "products": [
                            {
                                "id": 1,
                                "name": "Sony PlayStation 5 Pro",
                                "notify_on_anomaly": True,
                                "shops": [{"name": "x-kom", "url": "https://www.x-kom.pl/p/ps5.html"}],
                            }
                        ]
                    },
                    f,
                )
            with open(app_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "settings": [
                            {
                                "bUseDelayInterval": True,
                                "interval": [{"minIntervalSeconds": 5, "maxInterval": 20}],
                                "alerts": {
                                    "bEnableAlerts": True,
                                    "percentDropThreshold": 3.5,
                                    "anomalyThresholdPercent": 90,
                                    "ProductIDs": [7],
                                },
                                "email": {
                                    "smtpServer": "smtp.gmail.com",
                                    "smtpPort": 587,
                                    "user": "a@b.com",
                                    "password": "pw",
                                    "from": "a@b.com",
                                    "to": ["c@d.com"],
                                },
                            }
                        ]
                    },
                    f,
                )

            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            cmd = [
                sys.executable,
                os.path.join(repo_root, "migrate_db.py"),
                "--mysql-config",
                mysql_cfg_path,
                "--products-file",
                prod_path,
                "--app-config",
                app_path,
                "--sync-products",
                "--standardize-config",
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertIn("Successfully applied migrations", proc.stdout)
            self.assertIn("Standardized", proc.stdout)

            with open(app_path, "r", encoding="utf-8") as f:
                upgraded_cfg = json.load(f)
            self.assertEqual(upgraded_cfg["schema_version"], 2)
            self.assertEqual(upgraded_cfg["alerts"]["product_keys"], ["sony-playstation-5-pro"])


if __name__ == "__main__":
    unittest.main()
