"""
X-Kom Price Parser

This module extracts product prices from X-Kom (x-kom.pl), a popular
Polish electronics retailer. Uses data-name and aria-label attributes
for robust price extraction that survives CSS class changes.
"""
import re
from datetime import datetime
import cloudscraper
from bs4 import BeautifulSoup

DEFAULT_REQUEST_TIMEOUT = 30


def _extract_numeric_price(raw_price):
    """
    Extracts the first numeric price value from an x-kom aria-label string.
    Handles Polish formatting such as 'Cena: 3 299,00 zł' or 'Cena: 329,00 zł. ...'.
    """
    if not raw_price:
        raise ValueError("[xkom] Empty price string")

    match = re.search(r"(\d[\d\s\xa0]*(?:[.,]\d{1,2})?)", raw_price)
    if not match:
        raise ValueError(f"[xkom] Could not parse numeric price from: {raw_price!r}")

    clean_price = re.sub(r"[\s\xa0]+", "", match.group(1)).replace(",", ".")
    return float(clean_price)


def scrape_price_xkom(url, timeout=DEFAULT_REQUEST_TIMEOUT):
    """
    Downloads and parses the product page from X-Kom and returns price along with
    page context (raw HTML, HTTP status, final URL, page title, raw price text).
    """
    scraper = cloudscraper.create_scraper()
    response = scraper.get(url, timeout=timeout)

    if response.status_code != 200:
        raise Exception(f"[xkom] Error, downloading webpage {url}: failed, response: {response.status_code}")

    soup = BeautifulSoup(response.text, "html.parser")
    page_title = soup.title.get_text(strip=True) if soup.title else ""

    # Find the price container using data-name attribute
    price_container = soup.find(attrs={"data-name": "productPrice"})
    if not price_container:
        raise Exception("[xkom] Price container not found on the page")

    # Search for the price span using aria-label that contains "Cena:"
    price_span = price_container.find(attrs={"aria-label": re.compile(r"Cena:")})
    if not price_span:
        raise Exception("[xkom] Screen reader price (aria-label) not found")

    raw_price = price_span.get("aria-label")
    price = _extract_numeric_price(raw_price)

    return {
        "price": price,
        "raw_price": raw_price,
        "selector": 'data-name="productPrice" -> aria-label~="Cena:"',
        "html": response.text,
        "status_code": response.status_code,
        "requested_url": url,
        "final_url": getattr(response, "url", None) or url,
        "page_title": page_title,
        "scraped_at": datetime.now().isoformat(),
    }


def get_price_xkom(url):
    """
    Downloads and parses the product page from X-Kom to extract the price.
    Uses robust data-name and aria-label attributes to survive CSS class changes.
    """
    return scrape_price_xkom(url)["price"]