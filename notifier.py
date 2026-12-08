"""
Email Notification Module for Easy Price Monitor

This module handles sending email alerts when significant price changes or price
anomalies are detected. Supports both SSL and STARTTLS SMTP connections, single or
multiple recipients, HTML + plain-text emails, inline (CID) and/or attached page
screenshots, and optional HTML snapshot attachments for anomaly alerts.
"""
from datetime import datetime
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape as html_escape
import os
import smtplib
from urllib.parse import urlparse

from snapshot import get_snapshot_config
from storage import get_product_url_by_id_mysql, get_shop_id_by_name_mysql
from utils import load_products


def _is_safe_http_url(url):
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _format_price(value, currency=""):
    try:
        formatted = f"{float(value):.2f}"
    except (TypeError, ValueError):
        formatted = str(value) if value is not None else "N/A"
    return f"{formatted} {currency}".strip()


def _resolve_previous_price(change, price_diff_val):
    if change.get("previous_price") is not None:
        try:
            return float(change["previous_price"])
        except (TypeError, ValueError):
            pass
    try:
        current_price = float(change["price"])
        return round(current_price - price_diff_val, 2)
    except (KeyError, TypeError, ValueError):
        return None


def _detect_image_subtype(path, data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in ("png", "jpeg", "jpg", "webp", "gif"):
        return "jpeg" if ext == "jpg" else ext
    return "png"


def _build_subject(changes):
    anomalies = [c for c in changes if c.get("is_anomaly")]
    if not anomalies:
        return "[Easy Price Monitor] Alert: Price Change Detected"

    if len(anomalies) == 1:
        item = anomalies[0]
        name = item.get("product_name", "Unknown product")
        try:
            pct = f"{float(item.get('percent_change', 0)):+.2f}%"
        except (TypeError, ValueError):
            pct = "anomaly"
        return f"[Easy Price Monitor] ⚠️ ANOMALY ALERT: {name} ({pct})"

    return f"[Easy Price Monitor] ⚠️ ANOMALY ALERT: {len(anomalies)} anomalies detected"


def build_email_message(changes, email_from, email_to, snapshot_config=None):
    """
    Constructs a MIME email message for regular price changes and/or anomaly alerts.

    Supports inline CID screenshots, file attachments, or both based on
    snapshot_config['screenshotDelivery'].

    Args:
        changes: List of dictionaries containing price change / anomaly details
        email_from: Sender email address
        email_to: Recipient email address (string) or list of recipient addresses
        snapshot_config: Optional snapshot configuration dictionary

    Returns:
        Configured email.mime.multipart.MIMEMultipart instance
    """
    if isinstance(email_to, str):
        recipients = [email_to]
    else:
        recipients = list(email_to)
    email_to_header = ", ".join(recipients)

    snap_cfg = get_snapshot_config({"snapshot": snapshot_config} if snapshot_config else None)
    delivery_mode = snap_cfg["screenshotDelivery"]
    attach_html_snapshot = bool(snap_cfg.get("attachHtmlSnapshot", False))

    subject = _build_subject(changes)
    has_anomalies = any(c.get("is_anomaly") for c in changes)
    has_regular = any(not c.get("is_anomaly") for c in changes)

    # Build fallback map from products.json in case URL is missing (without creating the file)
    url_fallback = {}
    if os.path.exists("products.json"):
        try:
            products = load_products("products.json")
            for p in products:
                name = p.get("name")
                for s in p.get("shops", []):
                    url_fallback[(name, s.get("name"))] = s.get("url")
        except Exception:
            url_fallback = {}

    anomaly_cards_html = []
    regular_items_html = []
    text_sections = []
    inline_images = []
    file_attachments = []

    for idx, c in enumerate(changes, start=1):
        try:
            product_name = str(c.get("product_name", "(unknown)"))
            shop_name = str(c.get("shop_name", "(unknown)"))
            currency = str(c.get("currency", "PLN") or "PLN")
            is_anomaly = bool(c.get("is_anomaly", False))

            # Prefer DB lookup when product_id present; otherwise use provided URL; finally fallback to products.json
            url = ""
            if "product_id" in c and not c.get("product_url"):
                try:
                    url = get_product_url_by_id_mysql(
                        c["product_id"], get_shop_id_by_name_mysql(shop_name)
                    ) or ""
                except Exception:
                    url = ""
            else:
                url = c.get("product_url", "") or ""
            if not url:
                url = url_fallback.get((product_name, shop_name), "") or ""

            try:
                price_diff_val = float(c.get("price_diff", 0) or 0)
            except (TypeError, ValueError):
                price_diff_val = 0.0
            try:
                percent_val = float(c.get("percent_change", 0) or 0)
            except (TypeError, ValueError):
                percent_val = 0.0

            arrow = "↑" if price_diff_val > 0 else "↓" if price_diff_val < 0 else "→"
            prev_price = _resolve_previous_price(c, price_diff_val)
            current_price_str = _format_price(c.get("price", ""), currency)
            prev_price_str = _format_price(prev_price, currency) if prev_price is not None else "N/A"
            diff_str = f"{price_diff_val:+.2f} {currency}".strip()

            safe_name = html_escape(product_name, quote=True)
            safe_shop = html_escape(shop_name, quote=True)
            safe_current = html_escape(current_price_str, quote=True)
            safe_prev = html_escape(prev_price_str, quote=True)
            safe_diff = html_escape(diff_str, quote=True)

            if _is_safe_http_url(url):
                safe_url = html_escape(url.strip(), quote=True)
                linked_name = f'<a href="{safe_url}" style="color:#0b69a3; text-decoration:underline;">{safe_name}</a>'
            else:
                safe_url = ""
                linked_name = safe_name

            if not is_anomaly:
                prev_html = f" (was {safe_prev})" if prev_price is not None else ""
                regular_items_html.append(
                    f"<li>{linked_name} at <b>{safe_shop}</b>: "
                    f"(change: <b>{safe_diff}</b>, {percent_val:+.2f}% {arrow})"
                    f"<br>Current price: <b>{safe_current}</b>{prev_html}</li>"
                )
                prev_text = f" (previous: {prev_price_str})" if prev_price is not None else ""
                text_sections.append(
                    f"- {product_name} at {shop_name}: {diff_str} ({percent_val:+.2f}% {arrow}), "
                    f"current: {current_price_str}{prev_text}\n  URL: {url or 'N/A'}"
                )
                continue

            # Rich Anomaly Alert Card
            snapshot = c.get("snapshot") if isinstance(c.get("snapshot"), dict) else {}
            anomaly_threshold = c.get("anomaly_threshold")
            threshold_label = (
                f"≥ {float(anomaly_threshold):.1f}%"
                if anomaly_threshold is not None
                else "configured anomaly threshold"
            )
            detected_at = c.get("detected_at") or snapshot.get("captured_at") or c.get("timestamp") or ""
            prev_timestamp = c.get("previous_timestamp") or ""

            signals = snapshot.get("signals") or []
            likely_fp = bool(snapshot.get("likely_false_positive", False))
            page_title = snapshot.get("page_title") or ""
            status_code = snapshot.get("status_code")
            raw_price = snapshot.get("raw_price") or ""
            selector = snapshot.get("selector") or ""
            final_url = snapshot.get("final_url") or ""
            redirected = bool(snapshot.get("redirected", False))
            capture_mode = snapshot.get("capture_mode") or "none"
            screenshot_path = snapshot.get("screenshot_path")
            screenshot_error = snapshot.get("screenshot_error")
            html_path = snapshot.get("html_path")
            metadata_path = snapshot.get("metadata_path")

            # Handle screenshot inline / attachment delivery
            screenshot_html_block = ""
            screenshot_text_lines = []

            if screenshot_path and os.path.isfile(screenshot_path):
                try:
                    with open(screenshot_path, "rb") as img_file:
                        img_bytes = img_file.read()
                    subtype = _detect_image_subtype(screenshot_path, img_bytes)
                    img_filename = os.path.basename(screenshot_path)

                    if delivery_mode in ("inline", "both"):
                        cid = f"anomaly_{idx}_{img_filename}"
                        inline_part = MIMEImage(img_bytes, _subtype=subtype)
                        inline_part.add_header("Content-ID", f"<{cid}>")
                        inline_part.add_header("Content-Disposition", "inline", filename=img_filename)
                        inline_images.append(inline_part)

                        mode_note = html_escape(f"{capture_mode} capture", quote=True)
                        cap_time = html_escape(str(snapshot.get("captured_at", "")), quote=True)
                        screenshot_html_block += (
                            f'<div style="margin-top:12px;">'
                            f'<div style="font-size:13px; font-weight:bold; color:#333; margin-bottom:6px;">'
                            f'📸 Page Snapshot ({mode_note})</div>'
                            f'<img src="cid:{html_escape(cid, quote=True)}" '
                            f'alt="Snapshot of {safe_name} at {safe_shop}" '
                            f'style="max-width:100%; height:auto; border:1px solid #d0d7de; border-radius:6px; display:block;" />'
                            f'<div style="font-size:11px; color:#666; margin-top:4px;">'
                            f'File: {html_escape(img_filename, quote=True)} | Captured: {cap_time}</div>'
                            f'</div>'
                        )
                        screenshot_text_lines.append(
                            f"  Screenshot (inline): {img_filename} ({capture_mode})"
                        )

                    if delivery_mode in ("attachment", "both"):
                        attach_part = MIMEImage(img_bytes, _subtype=subtype)
                        attach_part.add_header("Content-Disposition", "attachment", filename=img_filename)
                        file_attachments.append(attach_part)
                        screenshot_html_block += (
                            f'<div style="margin-top:8px; font-size:12px; color:#444;">'
                            f'📎 Screenshot attached: <b>{html_escape(img_filename, quote=True)}</b></div>'
                        )
                        screenshot_text_lines.append(f"  Screenshot (attached): {img_filename}")
                except Exception as img_err:
                    safe_err = html_escape(str(img_err), quote=True)
                    screenshot_html_block = (
                        f'<div style="margin-top:10px; font-size:12px; color:#8a5300;">'
                        f'⚠️ Could not attach screenshot: {safe_err}</div>'
                    )
                    screenshot_text_lines.append(f"  Screenshot error: {img_err}")
            elif screenshot_error:
                safe_err = html_escape(str(screenshot_error), quote=True)
                screenshot_html_block = (
                    f'<div style="margin-top:10px; font-size:12px; color:#8a5300;">'
                    f'ℹ️ Page screenshot unavailable: {safe_err}</div>'
                )
                screenshot_text_lines.append(f"  Screenshot unavailable: {screenshot_error}")

            # Optional HTML snapshot attachment
            if attach_html_snapshot and html_path and os.path.isfile(html_path):
                try:
                    with open(html_path, "rb") as html_file:
                        html_bytes = html_file.read()
                    html_filename = os.path.basename(html_path)
                    html_attach = MIMEApplication(html_bytes, _subtype="octet-stream")
                    html_attach.add_header("Content-Disposition", "attachment", filename=html_filename)
                    file_attachments.append(html_attach)
                    screenshot_html_block += (
                        f'<div style="margin-top:4px; font-size:12px; color:#444;">'
                        f'📎 HTML snapshot attached: <b>{html_escape(html_filename, quote=True)}</b></div>'
                    )
                    screenshot_text_lines.append(f"  HTML snapshot (attached): {html_filename}")
                except Exception as html_err:
                    screenshot_text_lines.append(f"  HTML snapshot attachment error: {html_err}")

            # Verdict banner
            if likely_fp:
                verdict_html = (
                    '<div style="background:#fff4e5; border-left:4px solid #e65100; padding:8px 10px; '
                    'margin-top:10px; font-size:13px; color:#663c00;">'
                    '⚠️ <b>Possible scraping / availability artifact detected</b> — inspect the snapshot carefully.'
                    '</div>'
                )
                verdict_text = "Possible scraping/availability artifact detected"
            else:
                verdict_html = (
                    '<div style="background:#eef7ee; border-left:4px solid #2e7d32; padding:8px 10px; '
                    'margin-top:10px; font-size:13px; color:#1b5e20;">'
                    '✅ <b>No obvious anti-bot / error signals detected</b> — verify screenshot & store page!'
                    '</div>'
                )
                verdict_text = "No obvious anti-bot/error signals detected"

            signals_html = ""
            if signals:
                signal_items = "".join(
                    f"<li>{html_escape(str(sig), quote=True)}</li>" for sig in signals
                )
                signals_html = (
                    '<div style="margin-top:8px; font-size:13px;">'
                    '<b>Diagnostic signals:</b>'
                    f'<ul style="margin:4px 0 0 18px; padding:0;">{signal_items}</ul>'
                    '</div>'
                )

            # Technical metadata rows
            meta_rows = []
            if detected_at:
                meta_rows.append(("Detected at", str(detected_at)))
            if prev_timestamp:
                meta_rows.append(("Previous record", str(prev_timestamp)))
            meta_rows.append(("Triggered rule", f"Anomaly ({threshold_label})"))
            if status_code is not None:
                meta_rows.append(("HTTP status", str(status_code)))
            if page_title:
                meta_rows.append(("Page title", page_title))
            if raw_price:
                meta_rows.append(("Raw parsed price", raw_price))
            if selector:
                meta_rows.append(("Parser selector", selector))
            if redirected and final_url:
                meta_rows.append(("Final URL (redirect)", final_url))
            local_artifacts = [p for p in (screenshot_path, html_path, metadata_path) if p]
            if local_artifacts:
                meta_rows.append(("Saved snapshots", ", ".join(local_artifacts)))

            meta_html = "".join(
                f'<tr><td style="padding:3px 8px 3px 0; color:#555; font-weight:bold; vertical-align:top; white-space:nowrap;">'
                f'{html_escape(label, quote=True)}:</td>'
                f'<td style="padding:3px 0; color:#222; word-break:break-word;">{html_escape(val, quote=True)}</td></tr>'
                for label, val in meta_rows
            )

            cta_html = (
                f'<div style="margin-top:10px;">'
                f'<a href="{safe_url}" style="display:inline-block; background:#C62828; color:#ffffff; '
                f'text-decoration:none; padding:8px 14px; border-radius:4px; font-size:13px; font-weight:bold;">'
                f'Open Product Page →</a></div>'
                if safe_url
                else ""
            )

            anomaly_cards_html.append(
                f'<div style="border:1px solid #f2b8b5; border-left:5px solid #C62828; border-radius:6px; '
                f'background:#fffafa; padding:14px; margin-bottom:16px;">'
                f'<div style="margin-bottom:6px;">'
                f'<span style="display:inline-block; background:#C62828; color:#fff; font-size:11px; '
                f'font-weight:bold; padding:2px 7px; border-radius:3px; letter-spacing:0.4px;">⚠️ ANOMALY</span> '
                f'<span style="font-size:12px; color:#666;">at <b>{safe_shop}</b></span>'
                f'</div>'
                f'<div style="font-size:17px; font-weight:bold; margin-bottom:8px;">{linked_name}</div>'
                f'<table style="width:100%; border-collapse:collapse; background:#ffffff; border:1px solid #eee; border-radius:4px; margin-bottom:8px;">'
                f'<tr>'
                f'<td style="padding:8px; width:33%; border-right:1px solid #eee;">'
                f'<div style="font-size:11px; color:#666;">Previous Price</div>'
                f'<div style="font-size:15px; font-weight:bold; color:#444;">{safe_prev}</div>'
                f'</td>'
                f'<td style="padding:8px; width:33%; border-right:1px solid #eee;">'
                f'<div style="font-size:11px; color:#666;">Current Price</div>'
                f'<div style="font-size:16px; font-weight:bold; color:#C62828;">{safe_current}</div>'
                f'</td>'
                f'<td style="padding:8px; width:34%;">'
                f'<div style="font-size:11px; color:#666;">Change</div>'
                f'<div style="font-size:15px; font-weight:bold; color:#C62828;">{safe_diff} ({percent_val:+.2f}% {arrow})</div>'
                f'</td>'
                f'</tr>'
                f'</table>'
                f'{verdict_html}'
                f'{signals_html}'
                f'<table style="width:100%; border-collapse:collapse; font-size:12px; margin-top:10px;">{meta_html}</table>'
                f'{cta_html}'
                f'{screenshot_html_block}'
                f'</div>'
            )

            # Plain text anomaly entry
            anomaly_text = [
                f"[ANOMALY] {product_name} at {shop_name}",
                f"  Previous price: {prev_price_str}",
                f"  Current price:  {current_price_str}",
                f"  Change:         {diff_str} ({percent_val:+.2f}% {arrow})",
                f"  Rule:           Anomaly ({threshold_label})",
                f"  Assessment:     {verdict_text}",
                f"  URL:            {url or 'N/A'}",
            ]
            if detected_at:
                anomaly_text.append(f"  Detected at:    {detected_at}")
            if page_title:
                anomaly_text.append(f"  Page title:     {page_title}")
            if raw_price:
                anomaly_text.append(f"  Raw price:      {raw_price}")
            if signals:
                anomaly_text.append("  Signals:        " + "; ".join(str(s) for s in signals))
            anomaly_text.extend(screenshot_text_lines)
            if local_artifacts:
                anomaly_text.append("  Saved files:    " + ", ".join(local_artifacts))
            text_sections.append("\n".join(anomaly_text))

        except Exception:
            fallback_name = html_escape(str(c.get("product_name", "(unknown)")), quote=True)
            fallback_shop = html_escape(str(c.get("shop_name", "(unknown)")), quote=True)
            regular_items_html.append(
                f"<li>{fallback_name} at {fallback_shop} (details unavailable)</li>"
            )
            text_sections.append(
                f"- {c.get('product_name', '(unknown)')} at {c.get('shop_name', '(unknown)')} (details unavailable)"
            )

    print(
        f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] "
        f"Preparing email with {len(anomaly_cards_html)} anomaly item(s) and {len(regular_items_html)} regular item(s)"
    )

    if not anomaly_cards_html and not regular_items_html:
        regular_items_html.append("<li>No detailed items available. Check logs for filtering.</li>")
        text_sections.append("(No detailed items available. Check logs for filtering.)")

    header_bg = "#C62828" if has_anomalies else "#00A4BD"
    if has_anomalies and has_regular:
        header_title = "⚠️ Price Anomaly &amp; Changes Detected"
    elif has_anomalies:
        header_title = "⚠️ Price Anomaly Detected"
    else:
        header_title = "🔔 Price Change Detected"

    body_sections_html = []
    if anomaly_cards_html:
        body_sections_html.append(
            '<h2 style="color:#C62828;">Anomaly Alerts (Immediate Verification Recommended):</h2>'
            + "".join(anomaly_cards_html)
        )
    if regular_items_html:
        section_heading = "Other Price Updates:" if anomaly_cards_html else "Easy Price Monitor found updates:"
        body_sections_html.append(
            f'<h2>{section_heading}</h2>'
            f'<ul class="product-list">{"".join(regular_items_html)}</ul>'
        )

    body = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="UTF-8">
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>Price Alert</title>
      <style>
        body {{
          margin: 0;
          padding: 0;
          background-color: #f5f8fa;
          font-family: Arial, sans-serif;
          -webkit-text-size-adjust: 100%;
        }}
        .container {{
          max-width: 680px;
          margin: 0 auto;
          background: #ffffff;
          border-radius: 8px;
          overflow: hidden;
          box-shadow: 0 2px 6px rgba(0,0,0,0.1);
        }}
        .header {{
          background: {header_bg};
          color: #ffffff;
          text-align: center;
          padding: 24px;
        }}
        .header h1 {{
          margin: 0;
          font-size: 24px;
        }}
        .content {{
          padding: 20px;
          color: #333333;
          font-size: 15px;
          line-height: 1.5;
        }}
        .content h2 {{
          font-size: 18px;
          margin-bottom: 12px;
          color: #00A4BD;
        }}
        .product-list li {{
          margin-bottom: 8px;
        }}
        .footer {{
          font-size: 12px;
          color: #888888;
          text-align: center;
          padding: 16px;
        }}
        @media only screen and (max-width: 600px) {{
          .header h1 {{
            font-size: 20px;
          }}
          .content {{
            font-size: 14px;
          }}
        }}
      </style>
    </head>
    <body>
      <div class="container">
        <div class="header">
          <h1>{header_title}</h1>
        </div>
        <div class="content">
          {"".join(body_sections_html)}
          <p style="margin-top:20px;">
            Best regards,<br>
            <b>Easy Price Monitor</b><br>
            <span style="font-size:12px; color:#888;">This is an automated message, please do not reply.</span>
          </p>
        </div>
        <div class="footer">
          Generated by <a href="https://github.com/Kordight/Easy-Price-Monitor">Easy Price Monitor</a>
        </div>
      </div>
    </body>
    </html>
    """

    text_heading = "PRICE ANOMALY DETECTED" if has_anomalies else "Price Change Detected"
    text_body = (
        f"{text_heading}\n\n"
        + "\n\n".join(text_sections)
        + "\n\nBest regards,\nEasy Price Monitor\n"
    )

    alt_part = MIMEMultipart("alternative")
    alt_part.attach(MIMEText(text_body, "plain", "utf-8"))
    alt_part.attach(MIMEText(body, "html", "utf-8"))

    if inline_images and file_attachments:
        related_part = MIMEMultipart("related")
        related_part.attach(alt_part)
        for img_part in inline_images:
            related_part.attach(img_part)

        msg = MIMEMultipart("mixed")
        msg.attach(related_part)
        for att_part in file_attachments:
            msg.attach(att_part)
    elif inline_images:
        msg = MIMEMultipart("related")
        msg.attach(alt_part)
        for img_part in inline_images:
            msg.attach(img_part)
    elif file_attachments:
        msg = MIMEMultipart("mixed")
        msg.attach(alt_part)
        for att_part in file_attachments:
            msg.attach(att_part)
    else:
        msg = alt_part

    msg["From"] = email_from
    msg["To"] = email_to_header
    msg["Subject"] = subject
    return msg


def send_email_alert(changes, smtp_config, email_from, email_to, snapshot_config=None):
    """
    Sends email alerts for price changes and price anomalies.

    Supports both single and multiple recipients. Handles both SSL (port 465) and STARTTLS
    (other ports) SMTP connections. Formats alerts as HTML emails with product links,
    anomaly diagnostics, and inline/attached page snapshots.

    Args:
        changes: List of dictionaries containing price change information
        smtp_config: Dictionary with 'server', 'port', 'user', 'password' keys
        email_from: Sender email address
        email_to: Recipient email address (string) or list of recipient addresses
        snapshot_config: Optional snapshot configuration dictionary
    """
    if not changes:
        return

    if isinstance(email_to, str):
        recipients = [email_to]
    else:
        recipients = list(email_to)
    email_to_header = ", ".join(recipients)

    msg = build_email_message(changes, email_from, recipients, snapshot_config=snapshot_config)

    port = smtp_config["port"]
    host = smtp_config["server"]
    try:
        if port == 465:
            # SSL
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Connecting to SMTP server {host}:{port} using SSL")
            with smtplib.SMTP_SSL(host, port) as smtp:
                smtp.login(smtp_config["user"], smtp_config["password"])
                smtp.send_message(msg, to_addrs=recipients)
        else:
            # STARTTLS
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Connecting to SMTP server {host}:{port} using STARTTLS")
            with smtplib.SMTP(host, port) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(smtp_config["user"], smtp_config["password"])
                smtp.send_message(msg, to_addrs=recipients)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [INFO] Email alert sent successfully to {email_to_header}")
    except Exception as e:
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [ERROR] Failed to send email to {email_to_header}: {e}")
