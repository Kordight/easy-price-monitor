"""
Comprehensive unit and integration tests for anomaly detection, page snapshots,
headless screenshot capture, email MIME rendering, storage, and shop parsers.
"""
from email import message_from_bytes
from email.header import decode_header, make_header
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import easyPriceMonitor
import notifier
from pricephraser.shops import mediaexpert, xkom
import snapshot
from storage import csv_storage


MOCK_PS5_HTML = """<!DOCTYPE html>
<html lang="pl">
<head>
  <meta charset="UTF-8">
  <title>Sony PlayStation 5 Pro - Konsola PS5 - Sklep x-kom.pl</title>
  <style>
    body { font-family: Arial, sans-serif; padding: 32px; background: #fafafa; }
    .card { max-width: 720px; background: #fff; border: 1px solid #ddd; border-radius: 12px; padding: 24px; }
    .price { font-size: 36px; font-weight: bold; color: #c62828; margin-top: 12px; }
  </style>
</head>
<body>
  <div class="card">
    <h1>Sony PlayStation 5 Pro</h1>
    <div data-name="productPrice">
      <span aria-label="Cena: 329,00 zł">329,00 zł</span>
    </div>
    <p class="price">329,00 zł</p>
  </div>
</body>
</html>
"""


class _MockShopHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/blocked":
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><head><title>Just a moment...</title></head><body>Cloudflare</body></html>")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(MOCK_PS5_HTML.encode("utf-8"))

    def log_message(self, format, *args):
        return


class TestSnapshotAndSignals(unittest.TestCase):
    def test_sanitize_filename_part(self):
        self.assertEqual(snapshot.sanitize_filename_part("Sony PlayStation 5 Pro"), "sony_playstation_5_pro")
        self.assertEqual(snapshot.sanitize_filename_part("Płyta główna / x-kom"), "pyta_gowna_x_kom")
        self.assertEqual(snapshot.sanitize_filename_part(""), "unknown")

    def test_analyze_signals_clean_extreme_drop(self):
        change = {"price": 329.0, "percent_change": -96.34, "product_url": "https://www.x-kom.pl/p/123-ps5.html"}
        ctx = {
            "status_code": 200,
            "requested_url": "https://www.x-kom.pl/p/123-ps5.html",
            "final_url": "https://www.x-kom.pl/p/123-ps5.html",
            "raw_price": "Cena: 329,00 zł",
            "page_title": "Sony PlayStation 5 Pro - x-kom.pl",
            "html": MOCK_PS5_HTML,
        }
        analysis = snapshot.analyze_anomaly_signals(change, ctx)
        self.assertFalse(analysis["likely_false_positive"])
        self.assertFalse(analysis["redirected"])
        self.assertTrue(any("95%" in s for s in analysis["signals"]))

    def test_analyze_signals_detects_installment_oos_redirect_and_antibot(self):
        change = {"price": 329.0, "percent_change": -96.34, "product_url": "https://www.x-kom.pl/p/123-ps5.html"}
        ctx = {
            "status_code": 200,
            "requested_url": "https://www.x-kom.pl/p/123-ps5.html",
            "final_url": "https://www.x-kom.pl/error-404",
            "raw_price": "Cena: 329,00 zł miesięcznie (raty 0%)",
            "page_title": "Just a moment...",
            "html": "<html><head><title>Just a moment...</title></head><body>Produkt archiwalny</body></html>",
        }
        analysis = snapshot.analyze_anomaly_signals(change, ctx)
        self.assertTrue(analysis["likely_false_positive"])
        self.assertTrue(analysis["redirected"])
        joined = " | ".join(analysis["signals"]).lower()
        self.assertIn("redirect", joined)
        self.assertIn("installment", joined)
        self.assertIn("anti-bot", joined)
        self.assertIn("out-of-stock", joined)

    def test_live_and_html_fallback_screenshot_capture_with_playwright(self):
        server = HTTPServer(("127.0.0.1", 0), _MockShopHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                cfg = {
                    "bEnableSnapshots": True,
                    "outputDir": tmpdir,
                    "captureScreenshot": True,
                    "saveHtmlSnapshot": True,
                    "saveMetadata": True,
                    "timeoutMs": 15000,
                    "waitAfterLoadMs": 200,
                }
                change = {
                    "product_name": "Sony PlayStation 5 Pro",
                    "shop_name": "x-kom",
                    "price": 329.0,
                    "previous_price": 8999.0,
                    "price_diff": -8670.0,
                    "percent_change": -96.34,
                    "currency": "PLN",
                    "anomaly_threshold": 90.0,
                }
                ctx = {
                    "price": 329.0,
                    "raw_price": "Cena: 329,00 zł",
                    "selector": 'data-name="productPrice" -> aria-label~="Cena:"',
                    "html": MOCK_PS5_HTML,
                    "status_code": 200,
                    "requested_url": f"http://127.0.0.1:{port}/ps5",
                    "final_url": f"http://127.0.0.1:{port}/ps5",
                    "page_title": "Sony PlayStation 5 Pro - Konsola PS5 - Sklep x-kom.pl",
                }

                # 1) Live capture
                info = snapshot.capture_page_snapshot(
                    url=f"http://127.0.0.1:{port}/ps5",
                    product_name="Sony PlayStation 5 Pro",
                    shop_name="x-kom",
                    change=change,
                    scrape_context=ctx,
                    snapshot_config=cfg,
                )
                self.assertEqual(info["capture_mode"], "live")
                self.assertIsNone(info["screenshot_error"])
                self.assertTrue(os.path.isfile(info["screenshot_path"]))
                self.assertTrue(os.path.isfile(info["html_path"]))
                self.assertTrue(os.path.isfile(info["metadata_path"]))
                with open(info["screenshot_path"], "rb") as f:
                    self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
                with open(info["metadata_path"], "r", encoding="utf-8") as f:
                    meta = json.load(f)
                self.assertEqual(meta["previous_price"], 8999.0)
                self.assertEqual(meta["price"], 329.0)

                # 2) Blocked live URL -> automatic HTML fallback capture
                fallback_info = snapshot.capture_page_snapshot(
                    url=f"http://127.0.0.1:{port}/blocked",
                    product_name="Sony PlayStation 5 Pro",
                    shop_name="x-kom",
                    change=change,
                    scrape_context=ctx,
                    snapshot_config=cfg,
                )
                self.assertEqual(fallback_info["capture_mode"], "html_fallback")
                self.assertTrue(os.path.isfile(fallback_info["screenshot_path"]))
                with open(fallback_info["screenshot_path"], "rb") as f:
                    self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        finally:
            server.shutdown()
            server.server_close()

    def test_graceful_degradation_without_browsers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = {
                "bEnableSnapshots": True,
                "outputDir": tmpdir,
                "captureScreenshot": True,
                "saveHtmlSnapshot": True,
                "saveMetadata": True,
            }
            ctx = {"html": MOCK_PS5_HTML, "status_code": 200, "raw_price": "Cena: 329,00 zł"}
            with patch.object(snapshot, "_capture_with_playwright", side_effect=ImportError("no playwright")), \
                 patch.object(snapshot, "_find_system_chromium", return_value=None):
                info = snapshot.capture_page_snapshot(
                    url="https://example.com/ps5",
                    product_name="PS5 Pro",
                    shop_name="x-kom",
                    scrape_context=ctx,
                    snapshot_config=cfg,
                )
            self.assertEqual(info["capture_mode"], "none")
            self.assertIsNone(info["screenshot_path"])
            self.assertIsNotNone(info["screenshot_error"])
            self.assertTrue(os.path.isfile(info["html_path"]))
            self.assertTrue(os.path.isfile(info["metadata_path"]))

    def test_prune_old_snapshots(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx in range(4):
                stem = os.path.join(tmpdir, f"20261208_00000{idx}_xkom_item")
                for ext in (".png", ".html", ".json"):
                    path = stem + ext
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("data")
                    os.utime(path, (1000 + idx * 10, 1000 + idx * 10))
            snapshot._prune_old_snapshots(tmpdir, max_keep=2)
            remaining = sorted(os.listdir(tmpdir))
            self.assertEqual(len(remaining), 6)
            self.assertTrue(all("000002" in name or "000003" in name for name in remaining))


class TestNotifierEmailGeneration(unittest.TestCase):
    def _create_dummy_files(self, tmpdir):
        png_path = os.path.join(tmpdir, "20261208_120000_x_kom_ps5_pro.png")
        html_path = os.path.join(tmpdir, "20261208_120000_x_kom_ps5_pro.html")
        # Minimal valid 1x1 PNG header + payload
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with open(png_path, "wb") as f:
            f.write(png_bytes)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(MOCK_PS5_HTML)
        return png_path, html_path

    def _sample_anomaly_change(self, png_path, html_path):
        return {
            "product_name": "Sony PlayStation 5 Pro",
            "shop_name": "x-kom",
            "price": 329.0,
            "previous_price": 8999.0,
            "price_diff": -8670.0,
            "percent_change": -96.34,
            "currency": "PLN",
            "product_url": "https://www.x-kom.pl/p/123-ps5-pro.html",
            "is_anomaly": True,
            "anomaly_threshold": 90.0,
            "detected_at": "2026-12-08T12:00:00",
            "snapshot": {
                "captured_at": "2026-12-08T12:00:01",
                "capture_mode": "live",
                "screenshot_path": png_path,
                "html_path": html_path,
                "metadata_path": None,
                "screenshot_error": None,
                "page_title": "Sony PlayStation 5 Pro - x-kom.pl",
                "status_code": 200,
                "raw_price": "Cena: 329,00 zł",
                "selector": 'data-name="productPrice" -> aria-label~="Cena:"',
                "signals": ["Extreme price swing (>= 95%) — verify screenshot before acting"],
                "likely_false_positive": False,
            },
        }

    def test_inline_screenshot_delivery_mime_structure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            png_path, html_path = self._create_dummy_files(tmpdir)
            change = self._sample_anomaly_change(png_path, html_path)
            msg = notifier.build_email_message(
                [change],
                "sender@example.com",
                ["user1@example.com", "user2@example.com"],
                snapshot_config={"screenshotDelivery": "inline"},
            )
            parsed = message_from_bytes(msg.as_bytes())
            decoded_subject = str(make_header(decode_header(parsed["Subject"])))
            self.assertEqual(parsed.get_content_type(), "multipart/related")
            self.assertIn("ANOMALY ALERT", decoded_subject)
            self.assertIn("-96.34%", decoded_subject)

            html_body = ""
            plain_body = ""
            inline_cids = []
            attachments = []
            for part in parsed.walk():
                ctype = part.get_content_type()
                disp = part.get_content_disposition()
                if ctype == "text/html" and disp != "attachment":
                    html_body = part.get_payload(decode=True).decode("utf-8")
                elif ctype == "text/plain" and disp != "attachment":
                    plain_body = part.get_payload(decode=True).decode("utf-8")
                elif ctype == "image/png" and disp == "inline":
                    inline_cids.append(part.get("Content-ID", "").strip("<>"))
                elif disp == "attachment":
                    attachments.append(part.get_filename())

            self.assertEqual(len(inline_cids), 1)
            self.assertEqual(attachments, [])
            self.assertIn(f'src="cid:{inline_cids[0]}"', html_body)
            self.assertIn("8999.00 PLN", html_body)
            self.assertIn("329.00 PLN", html_body)
            self.assertIn("Cena: 329,00 zł", html_body)
            self.assertIn("[ANOMALY] Sony PlayStation 5 Pro", plain_body)

    def test_attachment_and_both_delivery_modes_with_html_snapshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            png_path, html_path = self._create_dummy_files(tmpdir)
            change = self._sample_anomaly_change(png_path, html_path)

            # Attachment only
            msg_att = notifier.build_email_message(
                [change],
                "sender@example.com",
                "user@example.com",
                snapshot_config={"screenshotDelivery": "attachment"},
            )
            parsed_att = message_from_bytes(msg_att.as_bytes())
            self.assertEqual(parsed_att.get_content_type(), "multipart/mixed")
            att_files = [p.get_filename() for p in parsed_att.walk() if p.get_content_disposition() == "attachment"]
            inline_imgs = [p for p in parsed_att.walk() if p.get_content_disposition() == "inline" and p.get_content_type().startswith("image/")]
            self.assertEqual(att_files, [os.path.basename(png_path)])
            self.assertEqual(inline_imgs, [])

            # Both + attachHtmlSnapshot
            msg_both = notifier.build_email_message(
                [change],
                "sender@example.com",
                "user@example.com",
                snapshot_config={"screenshotDelivery": "both", "attachHtmlSnapshot": True},
            )
            parsed_both = message_from_bytes(msg_both.as_bytes())
            self.assertEqual(parsed_both.get_content_type(), "multipart/mixed")
            att_files_both = [p.get_filename() for p in parsed_both.walk() if p.get_content_disposition() == "attachment"]
            inline_imgs_both = [p for p in parsed_both.walk() if p.get_content_disposition() == "inline" and p.get_content_type().startswith("image/")]
            self.assertEqual(len(inline_imgs_both), 1)
            self.assertIn(os.path.basename(png_path), att_files_both)
            self.assertIn(os.path.basename(html_path), att_files_both)

    def test_regular_alert_html_escaping_and_unsafe_url_protection(self):
        change = {
            "product_name": '<script>alert("xss")</script> GPU',
            "shop_name": "x-kom",
            "price": 1999.0,
            "previous_price": 2199.0,
            "price_diff": -200.0,
            "percent_change": -9.09,
            "currency": "PLN",
            "product_url": "javascript:alert(1)",
            "is_anomaly": False,
        }
        msg = notifier.build_email_message([change], "from@example.com", "to@example.com")
        parsed = message_from_bytes(msg.as_bytes())
        self.assertEqual(parsed["Subject"], "[Easy Price Monitor] Alert: Price Change Detected")
        self.assertEqual(parsed.get_content_type(), "multipart/alternative")
        html_part = [p for p in parsed.walk() if p.get_content_type() == "text/html"][0]
        html_body = html_part.get_payload(decode=True).decode("utf-8")
        self.assertNotIn("<script>alert", html_body)
        self.assertNotIn("javascript:alert", html_body)
        self.assertIn("&lt;script&gt;", html_body)

    def test_send_email_alert_smtp_starttls(self):
        change = {
            "product_name": "GPU",
            "shop_name": "x-kom",
            "price": 1000.0,
            "price_diff": -100.0,
            "percent_change": -9.09,
            "currency": "PLN",
            "product_url": "https://www.x-kom.pl/p/1.html",
        }
        smtp_cfg = {"server": "smtp.example.com", "port": 587, "user": "u", "password": "p"}
        with patch("notifier.smtplib.SMTP") as mock_smtp:
            notifier.send_email_alert([change], smtp_cfg, "from@example.com", ["a@example.com", "b@example.com"])
            instance = mock_smtp.return_value.__enter__.return_value
            instance.starttls.assert_called_once()
            instance.login.assert_called_once_with("u", "p")
            instance.send_message.assert_called_once()


class TestParsersStorageAndOrchestration(unittest.TestCase):
    def test_xkom_price_parser_with_context_and_extra_text(self):
        self.assertEqual(xkom._extract_numeric_price("Cena: 3 299,00 zł"), 3299.0)
        self.assertEqual(xkom._extract_numeric_price("Cena: 329,00 zł. Najniższa cena z 30 dni: 8999,00 zł"), 329.0)

        fake_resp = MagicMock(status_code=200, text=MOCK_PS5_HTML, url="https://www.x-kom.pl/p/123-ps5.html")
        fake_scraper = MagicMock()
        fake_scraper.get.return_value = fake_resp
        with patch("pricephraser.shops.xkom.cloudscraper.create_scraper", return_value=fake_scraper):
            ctx = xkom.scrape_price_xkom("https://www.x-kom.pl/p/123-ps5.html")
        self.assertEqual(ctx["price"], 329.0)
        self.assertEqual(ctx["raw_price"], "Cena: 329,00 zł")
        self.assertEqual(ctx["status_code"], 200)
        self.assertIn("Sony PlayStation 5 Pro", ctx["page_title"])

    def test_mediaexpert_graph_parser_with_context(self):
        html = """<html><head><title>TV - MediaExpert</title>
        <script type="application/ld+json">
        {"@graph": [{"@type": "WebPage"}, {"@type": "Product", "offers": {"price": "2499.99"}}]}
        </script></head><body></body></html>"""
        fake_resp = MagicMock(status_code=200, text=html, url="https://www.mediaexpert.pl/tv")
        fake_scraper = MagicMock()
        fake_scraper.get.return_value = fake_resp
        with patch("pricephraser.shops.mediaexpert.cloudscraper.create_scraper", return_value=fake_scraper):
            ctx = mediaexpert.scrape_price_mediaexpert("https://www.mediaexpert.pl/tv")
        self.assertEqual(ctx["price"], 2499.99)
        self.assertEqual(ctx["raw_price"], "2499.99")
        self.assertEqual(ctx["page_title"], "TV - MediaExpert")

    def test_csv_storage_returns_previous_price(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "price_history.csv")
            with patch.object(csv_storage, "CSV_FILE", csv_path):
                csv_storage.save_price_csv([
                    {
                        "product": "PS5 Pro",
                        "shop": "x-kom",
                        "price": 8999.0,
                        "date": "2026-12-08T10:00:00",
                        "product_url": "https://www.x-kom.pl/p/ps5.html",
                    },
                    {
                        "product": "PS5 Pro",
                        "shop": "x-kom",
                        "price": 329.0,
                        "date": "2026-12-08T12:00:00",
                        "product_url": "https://www.x-kom.pl/p/ps5.html",
                    },
                ])
                changes = csv_storage.get_price_changes_csv()
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0]["previous_price"], 8999.0)
            self.assertEqual(changes[0]["price"], 329.0)
            self.assertEqual(changes[0]["percent_change"], -96.34)

    def test_evaluate_alerts_triggers_snapshot_only_for_anomalies(self):
        changes = [
            {
                "product_name": "PS5 Pro",
                "shop_name": "x-kom",
                "price": 329.0,
                "price_diff": -8670.0,
                "percent_change": -96.34,
                "product_url": "https://www.x-kom.pl/p/ps5.html",
            },
            {
                "product_name": "Regular SSD",
                "shop_name": "x-kom",
                "price": 380.0,
                "price_diff": -20.0,
                "percent_change": -5.0,
                "product_url": "https://www.x-kom.pl/p/ssd.html",
            },
        ]
        with patch("easyPriceMonitor.capture_page_snapshot", return_value={"capture_mode": "live", "signals": []}) as mock_cap:
            alerts = easyPriceMonitor.evaluate_alerts(
                all_changes=changes,
                percent_threshold=3.5,
                anomaly_threshold=90.0,
                notify_products={"Regular SSD"},
                anomaly_products={"PS5 Pro"},
                scrape_contexts={("PS5 Pro", "x-kom"): {"html": MOCK_PS5_HTML, "status_code": 200}},
                snapshot_config={"bEnableSnapshots": True},
            )
        self.assertEqual(len(alerts), 2)
        self.assertTrue(alerts[0]["is_anomaly"])
        self.assertEqual(alerts[0]["previous_price"], 8999.0)
        self.assertFalse(alerts[1]["is_anomaly"])
        mock_cap.assert_called_once()


if __name__ == "__main__":
    unittest.main()
