"""
Utility Functions for Easy Price Monitor

This module provides utility functions for loading, normalizing, and standardizing
configuration files including:
- Product watchlist (products.json)
- MySQL database configuration (mysql_config.json)
- Application settings (easyPrice_monitor_config.json)

Supports both the standardized v2 schema (using stable product keys and consistent
snake_case naming) and legacy v1 configuration files for seamless backward compatibility.
All configuration files are automatically created with sensible defaults if they don't exist.
"""
from datetime import datetime
import json
import os
import re
import shutil
import unicodedata


def generate_product_key(name, fallback_id=None):
    """
    Generates a deterministic, URL- and DB-safe canonical product key (slug) from a product name.

    Example:
        'ASRock X870 Pro RS' -> 'asrock-x870-pro-rs'
    """
    if name:
        normalized = unicodedata.normalize("NFKD", str(name))
        ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
        if slug:
            return slug[:160].rstrip("-")
    if fallback_id is not None:
        return f"product-{fallback_id}"
    return "unnamed-product"


def normalize_shop_key(shop_name):
    """
    Generates a canonical lowercase shop key (e.g. 'X-Kom' -> 'x-kom').
    """
    if not shop_name:
        return "unknown"
    normalized = unicodedata.normalize("NFKD", str(shop_name))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", ascii_text).strip("-")
    return slug[:64] or "unknown"


def normalize_product(product, index=0):
    """
    Normalizes a single product dictionary from products.json into the standardized shape
    while preserving backward compatibility with legacy 'id'-based entries.
    """
    if not isinstance(product, dict):
        return None

    name = (product.get("name") or "").strip()
    raw_key = (product.get("key") or product.get("product_key") or "").strip()
    product_key = generate_product_key(raw_key or name, fallback_id=product.get("id", index + 1))

    shops = []
    for shop in product.get("shops", []) or []:
        if not isinstance(shop, dict):
            continue
        shop_name = (shop.get("name") or "").strip()
        shop_url = (shop.get("url") or "").strip()
        if not shop_name or not shop_url:
            continue
        shops.append({
            "key": normalize_shop_key(shop.get("key") or shop_name),
            "name": shop_name,
            "url": shop_url,
        })

    normalized = {
        "key": product_key,
        "name": name,
        "monitor": bool(product.get("monitor", True)),
        "notify_on_change": bool(product.get("notify_on_change", False)),
        "notify_on_anomaly": bool(product.get("notify_on_anomaly", False)),
        "shops": shops,
    }
    if "id" in product and product["id"] is not None:
        normalized["legacy_id"] = product["id"]
    return normalized


DEFAULT_PRODUCTS = {
    "schema_version": 2,
    "products": [
        {
            "key": "asrock-x870-pro-rs",
            "name": "ASRock X870 Pro RS",
            "monitor": True,
            "notify_on_change": False,
            "notify_on_anomaly": True,
            "shops": [
                {
                    "name": "x-kom",
                    "url": "https://www.x-kom.pl/p/1281720-plyta-glowna-socket-am5-asrock-x870-pro-rs.html"
                }
            ]
        },
        {
            "key": "gembird-cr2032-2szt",
            "name": "Gembird CR2032 (2szt)",
            "monitor": True,
            "notify_on_change": False,
            "notify_on_anomaly": True,
            "shops": [
                {
                    "name": "x-kom",
                    "url": "https://www.x-kom.pl/p/748392-bateria-i-akumulatorek-gembird-cr2032-2szt.html?cid=api09&eid=pdp_pcacc"
                }
            ]
        }
    ]
}


def load_products(PRODUCTS_FILE):
    """
    Loads and normalizes products from a JSON file, creating a default file if it doesn't exist.

    Supports both legacy products.json (with numeric 'id') and standardized v2 files (with 'key').
    Guarantees unique product keys across the loaded watchlist.

    Args:
        PRODUCTS_FILE: Path to the products JSON file

    Returns:
        List of normalized product dictionaries
    """
    if not os.path.exists(PRODUCTS_FILE):
        with open(PRODUCTS_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_PRODUCTS, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default product list: {PRODUCTS_FILE}")

    with open(PRODUCTS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    raw_products = data.get("products", []) if isinstance(data, dict) else []
    normalized_products = []
    seen_keys = set()

    for idx, raw in enumerate(raw_products):
        item = normalize_product(raw, index=idx)
        if item is None:
            continue
        base_key = item["key"]
        unique_key = base_key
        suffix = 2
        while unique_key in seen_keys:
            unique_key = f"{base_key}-{suffix}"
            suffix += 1
        item["key"] = unique_key
        seen_keys.add(unique_key)
        normalized_products.append(item)

    return normalized_products


DEFAULT_MYSQL_CONFIG = {
    "connection": {
        "host": "localhost",
        "database": "easy_price_monitor",
        "user": "easy-price-monitor",
        "password": "",
        "port": 3306,
        "charset": "utf8mb4",
    }
}


def load_mysql_config(MYSQL_CONFIG):
    """
    Loads MySQL configuration from a JSON file, creating a default file if it doesn't exist.

    Args:
        MYSQL_CONFIG: Path to the MySQL configuration JSON file

    Returns:
        Dictionary containing MySQL connection parameters (host, database, user, password, port)
    """
    if not os.path.exists(MYSQL_CONFIG):
        with open(MYSQL_CONFIG, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_MYSQL_CONFIG, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default MySQL config file: {MYSQL_CONFIG}")
        return dict(DEFAULT_MYSQL_CONFIG["connection"])

    with open(MYSQL_CONFIG, "r", encoding="utf-8") as f:
        config = json.load(f)
    conn = dict(config.get("connection", {}))
    conn.setdefault("charset", "utf8mb4")
    return conn


DEFAULT_SNAPSHOT_SETTINGS_V2 = {
    "enabled": True,
    "output_dir": "snapshots",
    "capture_screenshot": True,
    "save_html_snapshot": True,
    "save_metadata": True,
    "screenshot_delivery": "inline",  # "inline", "attachment", or "both"
    "attach_html_snapshot": False,
    "full_page": False,
    "viewport_width": 1366,
    "viewport_height": 900,
    "timeout_ms": 20000,
    "wait_after_load_ms": 1500,
    "max_snapshots_to_keep": 100,
}

DEFAULT_APP_CONFIG_V2 = {
    "schema_version": 2,
    "delay": {
        "enabled": True,
        "min_seconds": 5,
        "max_seconds": 20,
    },
    "alerts": {
        "enabled": True,
        "change_threshold_percent": 3.5,
        "anomaly_threshold_percent": 90.0,
        "product_keys": [],  # empty list means all monitored products
        "snapshot": dict(DEFAULT_SNAPSHOT_SETTINGS_V2),
    },
    "email": {
        "smtp_server": "smtp.gmail.com",
        "smtp_port": 587,
        "user": "source@gmail.com",
        "password": "password",
        "from": "source@gmail.com",
        "to": ["target@gmail.com"],  # Can be a list or a single string
    },
}

# Kept for backward compatibility with existing callers/tests
DEFAULT_APP_CONFIG = {
    "settings": [
        {
            "bUseDelayInterval": True,
            "interval": [
                {
                    "minIntervalSeconds": 5,
                    "maxInterval": 20
                }
            ],
            "alerts": {
                "bEnableAlerts": True,
                "percentDropThreshold": 3.5,
                "anomalyThresholdPercent": 90,
                "ProductIDs": [],  # empty list means all products
                "snapshot": {
                    "bEnableSnapshots": True,
                    "outputDir": "snapshots",
                    "captureScreenshot": True,
                    "saveHtmlSnapshot": True,
                    "saveMetadata": True,
                    "screenshotDelivery": "inline",
                    "attachHtmlSnapshot": False,
                    "fullPage": False,
                    "viewportWidth": 1366,
                    "viewportHeight": 900,
                    "timeoutMs": 20000,
                    "waitAfterLoadMs": 1500,
                    "maxSnapshotsToKeep": 100
                }
            },
            "email": {
                "smtpServer": "smtp.gmail.com",
                "smtpPort": 587,
                "user": "source@gmail.com",
                "password": "password",
                "from": "source@gmail.com",
                "to": ["target@gmail.com"]  # Can be a list or a single string
            }
        }
    ]
}


def _normalize_snapshot_dict(raw_snapshot):
    raw = raw_snapshot if isinstance(raw_snapshot, dict) else {}
    return {
        "bEnableSnapshots": bool(raw.get("enabled", raw.get("bEnableSnapshots", True))),
        "outputDir": str(raw.get("output_dir", raw.get("outputDir", "snapshots"))),
        "captureScreenshot": bool(raw.get("capture_screenshot", raw.get("captureScreenshot", True))),
        "saveHtmlSnapshot": bool(raw.get("save_html_snapshot", raw.get("saveHtmlSnapshot", True))),
        "saveMetadata": bool(raw.get("save_metadata", raw.get("saveMetadata", True))),
        "screenshotDelivery": str(raw.get("screenshot_delivery", raw.get("screenshotDelivery", "inline"))).lower(),
        "attachHtmlSnapshot": bool(raw.get("attach_html_snapshot", raw.get("attachHtmlSnapshot", False))),
        "fullPage": bool(raw.get("full_page", raw.get("fullPage", False))),
        "viewportWidth": int(raw.get("viewport_width", raw.get("viewportWidth", 1366))),
        "viewportHeight": int(raw.get("viewport_height", raw.get("viewportHeight", 900))),
        "timeoutMs": int(raw.get("timeout_ms", raw.get("timeoutMs", 20000))),
        "waitAfterLoadMs": int(raw.get("wait_after_load_ms", raw.get("waitAfterLoadMs", 1500))),
        "maxSnapshotsToKeep": int(raw.get("max_snapshots_to_keep", raw.get("maxSnapshotsToKeep", 100))),
    }


def normalize_app_config(raw_config):
    """
    Normalizes either a legacy v1 ('settings': [...]) or standardized v2 config dict
    into a clean, canonical dictionary with predictable keys.
    """
    if isinstance(raw_config, dict) and "settings" in raw_config and isinstance(raw_config["settings"], list) and raw_config["settings"]:
        src = raw_config["settings"][0]
    elif isinstance(raw_config, dict):
        src = raw_config
    else:
        src = DEFAULT_APP_CONFIG_V2

    # Delay section
    if "delay" in src and isinstance(src["delay"], dict):
        delay_src = src["delay"]
        delay_enabled = bool(delay_src.get("enabled", True))
        min_sec = int(delay_src.get("min_seconds", 5))
        max_sec = int(delay_src.get("max_seconds", 20))
    else:
        delay_enabled = bool(src.get("bUseDelayInterval", True))
        intervals = src.get("interval") or [{}]
        first_interval = intervals[0] if isinstance(intervals, list) and intervals else {}
        min_sec = int(first_interval.get("minIntervalSeconds", 5))
        max_sec = int(first_interval.get("maxInterval", 20))

    if max_sec < min_sec:
        min_sec, max_sec = max_sec, min_sec

    # Alerts section
    alerts_src = src.get("alerts") if isinstance(src.get("alerts"), dict) else {}
    alerts_enabled = bool(alerts_src.get("enabled", alerts_src.get("bEnableAlerts", True)))
    change_threshold = float(alerts_src.get("change_threshold_percent", alerts_src.get("percentDropThreshold", 3.5)))
    anomaly_threshold = float(alerts_src.get("anomaly_threshold_percent", alerts_src.get("anomalyThresholdPercent", 90.0)))
    product_keys = [
        generate_product_key(k)
        for k in (alerts_src.get("product_keys") or [])
        if k
    ]
    legacy_product_ids = list(
        alerts_src.get("legacy_product_ids")
        or alerts_src.get("ProductIDs")
        or alerts_src.get("product_ids")
        or []
    )
    snapshot_cfg = _normalize_snapshot_dict(alerts_src.get("snapshot"))

    # Email section
    email_src = src.get("email") if isinstance(src.get("email"), dict) else {}
    email_to = email_src.get("to", [])
    if isinstance(email_to, str):
        email_to = [email_to]
    else:
        email_to = list(email_to)

    return {
        "schema_version": 2,
        "delay": {
            "enabled": delay_enabled,
            "min_seconds": min_sec,
            "max_seconds": max_sec,
        },
        "alerts": {
            "enabled": alerts_enabled,
            "change_threshold_percent": change_threshold,
            "anomaly_threshold_percent": anomaly_threshold,
            "product_keys": product_keys,
            "legacy_product_ids": legacy_product_ids,
            "snapshot": snapshot_cfg,
        },
        "email": {
            "server": email_src.get("smtp_server", email_src.get("smtpServer", "smtp.gmail.com")),
            "port": int(email_src.get("smtp_port", email_src.get("smtpPort", 587))),
            "user": email_src.get("user", ""),
            "password": email_src.get("password", ""),
            "from": email_src.get("from", ""),
            "to": email_to,
        },
    }


def _to_v2_file_payload(normalized_cfg):
    snap = normalized_cfg["alerts"]["snapshot"]
    payload = {
        "schema_version": 2,
        "delay": dict(normalized_cfg["delay"]),
        "alerts": {
            "enabled": normalized_cfg["alerts"]["enabled"],
            "change_threshold_percent": normalized_cfg["alerts"]["change_threshold_percent"],
            "anomaly_threshold_percent": normalized_cfg["alerts"]["anomaly_threshold_percent"],
            "product_keys": list(normalized_cfg["alerts"]["product_keys"]),
            "snapshot": {
                "enabled": snap["bEnableSnapshots"],
                "output_dir": snap["outputDir"],
                "capture_screenshot": snap["captureScreenshot"],
                "save_html_snapshot": snap["saveHtmlSnapshot"],
                "save_metadata": snap["saveMetadata"],
                "screenshot_delivery": snap["screenshotDelivery"],
                "attach_html_snapshot": snap["attachHtmlSnapshot"],
                "full_page": snap["fullPage"],
                "viewport_width": snap["viewportWidth"],
                "viewport_height": snap["viewportHeight"],
                "timeout_ms": snap["timeoutMs"],
                "wait_after_load_ms": snap["waitAfterLoadMs"],
                "max_snapshots_to_keep": snap["maxSnapshotsToKeep"],
            },
        },
        "email": {
            "smtp_server": normalized_cfg["email"]["server"],
            "smtp_port": normalized_cfg["email"]["port"],
            "user": normalized_cfg["email"]["user"],
            "password": normalized_cfg["email"]["password"],
            "from": normalized_cfg["email"]["from"],
            "to": list(normalized_cfg["email"]["to"]),
        },
    }
    if normalized_cfg["alerts"]["legacy_product_ids"]:
        payload["alerts"]["legacy_product_ids"] = list(normalized_cfg["alerts"]["legacy_product_ids"])
    return payload


def load_normalized_app_config(app_config_path):
    """
    Loads application configuration from a JSON file (supporting both v1 and v2 formats)
    and returns a normalized dictionary. Creates a clean v2 default file if missing.
    """
    if not os.path.exists(app_config_path):
        with open(app_config_path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_APP_CONFIG_V2, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default v2 config file: {app_config_path}")
        return normalize_app_config(DEFAULT_APP_CONFIG_V2)

    with open(app_config_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return normalize_app_config(raw)


def load_app_config(app_config_path):
    """
    Backward-compatible loader returning a 1-element settings list.
    Prefer load_normalized_app_config() for new code.
    """
    if not os.path.exists(app_config_path):
        with open(app_config_path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_APP_CONFIG_V2, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default config file: {app_config_path}")
        raw = DEFAULT_APP_CONFIG_V2
    else:
        with open(app_config_path, "r", encoding="utf-8") as f:
            raw = json.load(f)

    if isinstance(raw, dict) and "settings" in raw:
        return raw["settings"]

    norm = normalize_app_config(raw)
    return [
        {
            "bUseDelayInterval": norm["delay"]["enabled"],
            "interval": [
                {
                    "minIntervalSeconds": norm["delay"]["min_seconds"],
                    "maxInterval": norm["delay"]["max_seconds"],
                }
            ],
            "alerts": {
                "bEnableAlerts": norm["alerts"]["enabled"],
                "percentDropThreshold": norm["alerts"]["change_threshold_percent"],
                "anomalyThresholdPercent": norm["alerts"]["anomaly_threshold_percent"],
                "ProductIDs": list(norm["alerts"]["legacy_product_ids"]),
                "product_keys": list(norm["alerts"]["product_keys"]),
                "snapshot": dict(norm["alerts"]["snapshot"]),
            },
            "email": {
                "smtpServer": norm["email"]["server"],
                "smtpPort": norm["email"]["port"],
                "user": norm["email"]["user"],
                "password": norm["email"]["password"],
                "from": norm["email"]["from"],
                "to": list(norm["email"]["to"]),
            },
        }
    ]


def standardize_products_file(products_path, backup=True):
    """
    Upgrades an existing products.json to the standardized v2 schema (using canonical 'key'
    instead of mismatched numeric 'id') while optionally creating a .bak backup first.

    Returns:
        Tuple of (backup_path_or_none, standardized_products_list)
    """
    if not os.path.exists(products_path):
        raise FileNotFoundError(f"Products file not found: {products_path}")

    backup_path = None
    if backup:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = f"{products_path}.{stamp}.bak"
        shutil.copy2(products_path, backup_path)

    products = load_products(products_path)
    clean_products = []
    for p in products:
        clean_products.append({
            "key": p["key"],
            "name": p["name"],
            "monitor": p["monitor"],
            "notify_on_change": p["notify_on_change"],
            "notify_on_anomaly": p["notify_on_anomaly"],
            "shops": [{"name": s["name"], "url": s["url"]} for s in p["shops"]],
        })

    payload = {
        "schema_version": 2,
        "products": clean_products,
    }
    with open(products_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=4, ensure_ascii=False)
    return backup_path, clean_products


def standardize_app_config_file(app_config_path, backup=True, id_to_key_map=None):
    """
    Upgrades an existing easyPrice_monitor_config.json to the standardized v2 schema.
    If id_to_key_map ({db_product_id: product_key}) is provided, converts legacy ProductIDs
    to stable product_keys automatically!

    Returns:
        Tuple of (backup_path_or_none, standardized_payload)
    """
    if not os.path.exists(app_config_path):
        raise FileNotFoundError(f"App config file not found: {app_config_path}")

    backup_path = None
    if backup:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = f"{app_config_path}.{stamp}.bak"
        shutil.copy2(app_config_path, backup_path)

    norm = load_normalized_app_config(app_config_path)
    if id_to_key_map and norm["alerts"]["legacy_product_ids"]:
        resolved_keys = list(norm["alerts"]["product_keys"])
        unresolved_ids = []
        for pid in norm["alerts"]["legacy_product_ids"]:
            key = id_to_key_map.get(pid)
            if key and key not in resolved_keys:
                resolved_keys.append(key)
            elif not key:
                unresolved_ids.append(pid)
        norm["alerts"]["product_keys"] = resolved_keys
        norm["alerts"]["legacy_product_ids"] = unresolved_ids

    payload = _to_v2_file_payload(norm)
    with open(app_config_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=4, ensure_ascii=False)
    return backup_path, payload
