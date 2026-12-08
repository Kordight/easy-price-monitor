"""
Utility Functions for Easy Price Monitor

This module provides utility functions for loading configuration files including:
- Product watchlist (products.json)
- MySQL database configuration (mysql_config.json)
- Application settings (easyPrice_monitor_config.json)

All configuration files are automatically created with sensible defaults if they don't exist.
"""
import json
import os
from datetime import datetime

DEFAULT_PRODUCTS = {
    "products": [
        {
            "id": 1,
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
            "id": 2,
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
    Loads products from a JSON file, creating a default file if it doesn't exist.
    
    If the products file is not found, creates a new file with example products
    from popular Polish tech stores.
    
    Args:
        PRODUCTS_FILE: Path to the products JSON file
        
    Returns:
        List of product dictionaries containing id, name, and shops information
    """
    if not os.path.exists(PRODUCTS_FILE):
        with open(PRODUCTS_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_PRODUCTS, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default product list: {PRODUCTS_FILE}")

    with open(PRODUCTS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    return data["products"]

DEFAULT_MYSQL_CONFIG = {
    "connection": {
        "host": "localhost",
        "database": "easy_price_monitor",
        "user": "easy-price-monitor",
        "password": "",
        "port": 3306,
    }
}


def load_mysql_config(MYSQL_CONFIG):
    """
    Loads MySQL configuration from a JSON file, creating a default file if it doesn't exist.
    
    If the configuration file is not found, creates a new file with default localhost settings.
    
    Args:
        MYSQL_CONFIG: Path to the MySQL configuration JSON file
        
    Returns:
        Dictionary containing MySQL connection parameters (host, database, user, password, port)
    """
    if not os.path.exists(MYSQL_CONFIG):
        with open(MYSQL_CONFIG, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_MYSQL_CONFIG, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default MySQL config file: {MYSQL_CONFIG}")
        return DEFAULT_MYSQL_CONFIG["connection"]

    with open(MYSQL_CONFIG, "r", encoding="utf-8") as f:
        config = json.load(f)
    return config["connection"]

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
                    "screenshotDelivery": "inline",  # "inline", "attachment", or "both"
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

def load_app_config(app_config_path):
    """
    Loads application configuration from a JSON file, creating a default file if it doesn't exist.
    
    Configuration includes delay intervals, alert settings, and email notification parameters.
    If the configuration file is not found, creates a new file with sensible defaults.
    
    Args:
        app_config_path: Path to the application configuration JSON file
        
    Returns:
        List of settings dictionaries containing interval, alerts, and email configuration
    """
    if not os.path.exists(app_config_path):
        with open(app_config_path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_APP_CONFIG, f, indent=4, ensure_ascii=False)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Created default config file: {app_config_path}")
        return DEFAULT_APP_CONFIG["settings"]

    with open(app_config_path, "r", encoding="utf-8") as f:
        config = json.load(f)
    return config["settings"]
