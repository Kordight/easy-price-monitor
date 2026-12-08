# Easy Price Monitor

**Easy Price Monitor** is a tool for tracking and monitoring product prices from various online sources.  
It tracks products from multiple sites using easy-to-extend plugins. Currently, the tool supports popular tech stores in Poland, including x-kom and MediaExpert.

---

## Disclaimer

The tool stores price history in CSV and/or MySQL. It can also generate a price-history plot with the `default` handler. For a Grafana-based view, see the template in [docs/grafana.md](docs/grafana.md).

---

## Features

- Track prices from multiple websites
- Easy to expand support for new websites via plugins
- Saving price records to CSV
- **MySQL support**
- Lightweight
- **Built-in email alerting system for both MySQL and CSV**
- **Anomaly detection with automatic page snapshots, screenshots, and diagnostics**
- **Support for multiple email recipients**
- **Automatic alert consolidation when using multiple handlers**
- Enable or disable monitoring for individual products
- Enable email notifications globally or for selected products
- Randomized delays between product requests

---

## Installation

```bash
git clone https://github.com/Kordight/Easy-Price-Monitor
cd Easy-Price-Monitor
chmod +x save_prices.sh
```

> Make sure to edit `save_prices.sh` and replace `PROJECT_DIR` with your project path.
>
> For example, in `save_prices.sh`:
>
> **Before:**
> ```bash
> PROJECT_DIR="/path/to/your/project"
> ```
> **After (replace with your actual path):**
> ```bash
> PROJECT_DIR="/home/youruser/Easy-Price-Monitor"
> ```

---

## Usage

You can use the tool in **two ways**:

1. **Run the script directly**
   The easiest way is to run:

   ```bash
   ./save_prices.sh
   ```

  **Warning:** By default, this script also saves data to the database.
   Make sure to check the [scheduled price scraping guide](docs/scheduled_price_scraping.md) or disable it by changing the desired handlers:

    ```bash
    $PYTHON_BIN "$SCRIPT_PATH" --handlers mysql csv
    ```
2. **Console call via Python**
   Run the script with:

   ```bash
  python easyPriceMonitor.py --handlers csv mysql
   ```

   Example:
   - `python easyPriceMonitor.py --handlers csv mysql` 
   - `python easyPriceMonitor.py --handlers mysql`
  - `python easyPriceMonitor.py --handlers csv default`

  `--handlers` accepts one or more space-separated handlers:
  - `csv` saves prices to `price_history.csv`
  - `mysql` saves prices to MySQL
  - `default` generates the price-history plot

  Email alerts are checked using changes from the selected `csv` and/or `mysql` handlers. Add `--notify` to enable email alerts for this run:

  ```bash
  python easyPriceMonitor.py --handlers csv mysql --notify
  ```

---

### Configuring Watchlist

To add products to monitor, edit `products.json`.
This file is **automatically created if it does not exist** (legacy `id`-based files remain fully supported).

**Example structure (standardized v2):**

```json
{
  "schema_version": 2,
  "products": [
    {
      "key": "asrock-x870-pro-rs",
      "name": "ASRock X870 Pro RS",
      "monitor": true,
      "notify_on_change": true,
      "notify_on_anomaly": true,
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
      "shops": [
        {
          "name": "x-kom",
          "url": "https://www.x-kom.pl/p/748392-bateria-i-akumulatorek-gembird-cr2032-2szt.html?cid=api09&eid=pdp_pcacc"
        }
      ]
    }
  ]
}
```

Product fields:
- `key`: stable unique slug identifier (maps directly to `products.product_key` in MySQL, decoupling config from DB auto-increment IDs). If omitted in legacy files, it is derived automatically from `name`.
- `monitor`: when `false`, the product is skipped and is not scraped. If omitted, it defaults to `true`.
- `notify_on_change`: when `true`, an eligible price change for this product can trigger an email. If omitted, it defaults to `false`.
- `notify_on_anomaly`: when `true`, a price change of at least `anomaly_threshold_percent` can trigger an email even if `notify_on_change` is `false`.
- `shops`: one or more supported shops and their product URLs.

Use `--notify` as the instance-level switch. It is off by default and disables email sending for the entire run. When it is on, products with `notify_on_change: true` are reported normally. A normal change must meet `change_threshold_percent`, and `alerts.enabled` must be `true`.

Extreme price changes are additionally reported for products with `notify_on_anomaly: true` when the absolute percentage change reaches `anomaly_threshold_percent`, even if `notify_on_change` is `false`.

---

### Configuring MySQL Connection & Database Migrations

To configure the connection with the database, edit `mysql_config.json`.
This file is **automatically created if it does not exist**.

**Example structure:**

```json
{
  "connection": {
    "host": "localhost",
    "database": "easy_price_monitor",
    "user": "easy-price-monitor",
    "password": "",
    "port": 3306,
    "charset": "utf8mb4"
  }
}
```

Schema migrations run automatically when using `--handlers mysql`, or you can inspect and run them explicitly (including upgrading legacy databases and config files):

```bash
python migrate_db.py --status
python migrate_db.py --dry-run
python migrate_db.py --sync-products --standardize-config
```

See [docs/my-sql.md](docs/my-sql.md) for the full ER diagram, composite indexes, anomaly isolation (`v_clean_prices`), and migration details.

---

### Configuring Email Alerts

To configure email alerts, edit `easyPrice_monitor_config.json`.
This file is **automatically created if it does not exist** (legacy v1 `settings: [...]` files remain fully supported and can be upgraded via `python migrate_db.py --standardize-config`).

**Example structure (standardized v2):**

```json
{
  "schema_version": 2,
  "delay": {
    "enabled": true,
    "min_seconds": 5,
    "max_seconds": 20
  },
  "alerts": {
    "enabled": true,
    "change_threshold_percent": 3.5,
    "anomaly_threshold_percent": 90.0,
    "product_keys": [],
    "snapshot": {
      "enabled": true,
      "output_dir": "snapshots",
      "capture_screenshot": true,
      "save_html_snapshot": true,
      "save_metadata": true,
      "screenshot_delivery": "inline",
      "attach_html_snapshot": false,
      "full_page": false,
      "viewport_width": 1366,
      "viewport_height": 900,
      "timeout_ms": 20000,
      "wait_after_load_ms": 1500,
      "max_snapshots_to_keep": 100
    }
  },
  "email": {
    "smtp_server": "smtp.gmail.com",
    "smtp_port": 587,
    "user": "source@gmail.com",
    "password": "your-app-password",
    "from": "source@gmail.com",
    "to": ["recipient1@example.com", "recipient2@example.com"]
  }
}
```

**Notes:**
- `alerts.enabled`: Enable or disable email alerts
- `alerts.change_threshold_percent`: Minimum absolute percentage change to trigger a regular alert (e.g., `3.5` means ±3.5%)
- `alerts.anomaly_threshold_percent`: Minimum absolute percentage change for anomaly alerts (default `90.0`)
- `alerts.product_keys`: List of specific `product_key` slugs to monitor, or empty array `[]` for all monitored products (legacy `ProductIDs` still works)
- `email.to`: Can be a single email address as a string, or an array of multiple recipients
- **When using both CSV and MySQL handlers**, only one consolidated email will be sent
- Email alerts require `--notify` for the current run and `notify_on_change: true` (or `notify_on_anomaly: true` for anomalies) on the affected product
- The threshold applies to both price increases and decreases; the absolute percentage change must meet or exceed the configured value

#### Anomaly Snapshots & Screenshots

When an anomaly is detected (`notify_on_anomaly: true` and `abs(percent_change) >= anomalyThresholdPercent`), Easy Price Monitor captures a forensic snapshot of the page and enriches the email alert with:
- Distinct anomaly subject (`⚠️ ANOMALY ALERT`) and highlighted card with previous vs. current price
- Heuristic diagnostic signals (redirects, HTTP status, raw parsed price text, installment/out-of-stock/anti-bot indicators)
- Visual page screenshot (PNG) embedded inline in the email and/or attached as a file
- Local forensic archive in `snapshots/` (`.png`, raw `.html`, and `.json` metadata)

Snapshot options under `alerts.snapshot`:
- `bEnableSnapshots`: Enable or disable snapshot capture on anomalies (default `true`)
- `outputDir`: Directory where snapshots are saved locally (default `"snapshots"`)
- `captureScreenshot`: Capture a PNG screenshot using headless Chromium (default `true`)
- `saveHtmlSnapshot`: Save the scraped/rendered HTML page locally (default `true`)
- `saveMetadata`: Save structured anomaly diagnostics to `.json` (default `true`)
- `screenshotDelivery`: How to include the screenshot in the email:
  - `"inline"` *(default)* — embeds the screenshot directly in the HTML email body (CID)
  - `"attachment"` — sends the screenshot as a standard email attachment
  - `"both"` — embeds the screenshot inline AND attaches it as a downloadable file
- `attachHtmlSnapshot`: Also attach the saved `.html` snapshot file to the email (default `false`)
- `fullPage`: Capture full scrolling page (`true`) or above-the-fold viewport (`false`, default)
- `viewportWidth` / `viewportHeight`: Browser viewport dimensions (default `1366` × `900`)
- `timeoutMs` / `waitAfterLoadMs`: Navigation timeout and settle delay in milliseconds
- `maxSnapshotsToKeep`: Automatic retention limit for local snapshot groups (default `100`)

**Browser setup for screenshots:**
```bash
pip install -r requirements.txt
playwright install chromium
```
If Playwright's bundled Chromium is not installed, Easy Price Monitor automatically falls back to a system `google-chrome`/`chromium` binary if available, and falls back to rendering the scraper's captured HTML when live navigation is blocked by anti-bot protection. If no headless browser is available, email alerts are still sent without failing.

The `save_prices.sh` script runs the monitor with `--handlers mysql csv --notify`. It uses its own directory as the project directory by default; set `PROJECT_DIR` when launching it from another location. Remove `--notify` from `save_prices.sh` if you want scheduled runs without email alerts.

---

## Contributing

Contributions are welcome!
Please open issues or submit pull requests to improve the project.

---

## License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for details.
