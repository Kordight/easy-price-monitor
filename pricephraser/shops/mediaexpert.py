"""
MediaExpert Price Parser

This module extracts product prices from MediaExpert (mediaexpert.pl), a popular
Polish electronics and home appliances retailer. Extracts pricing information from
JSON-LD structured data embedded in product pages.
"""
from datetime import datetime
import json
import cloudscraper
from bs4 import BeautifulSoup

constant_price_divisor = 1  # MediaExpert usually flips decimal in prices; temporary solution, variable should be 1 or 100 value
DEFAULT_REQUEST_TIMEOUT = 30


def scrape_price_mediaexpert(url, timeout=DEFAULT_REQUEST_TIMEOUT):
    """
    Downloads and parses the product page from MediaExpert and returns price along with
    page context (raw HTML, HTTP status, final URL, page title, raw JSON-LD price).
    """
    scraper = cloudscraper.create_scraper()
    response = scraper.get(url, timeout=timeout)
    if response.status_code != 200:
        raise Exception(f"[mediaexpert] Error, downloading webpage {url}: failed, response: {response.status_code}")

    soup = BeautifulSoup(response.text, "html.parser")
    page_title = soup.title.get_text(strip=True) if soup.title else ""

    # Collect all <script type="application/ld+json">
    scripts = soup.find_all("script", type="application/ld+json")
    if not scripts:
        raise Exception("[mediaexpert] No <script type='application/ld+json'> found on the page")

    price = None
    raw_price = None
    selector = None

    for script in scripts:
        script_content = script.string if script.string is not None else script.get_text()
        if not script_content:
            continue
        try:
            data = json.loads(script_content)
        except Exception:
            continue

        if isinstance(data, dict):
            # easy case
            if data.get("@type") == "Product" and isinstance(data.get("offers"), dict) and "price" in data["offers"]:
                raw_price = str(data["offers"]["price"])
                price = float(data["offers"]["price"]) / constant_price_divisor
                selector = 'script[type="application/ld+json"] -> Product.offers.price'
                break
            # case when there is a list of nodes
            if "@graph" in data and isinstance(data["@graph"], list):
                for node in data["@graph"]:
                    if (
                        isinstance(node, dict)
                        and node.get("@type") == "Product"
                        and isinstance(node.get("offers"), dict)
                        and "price" in node["offers"]
                    ):
                        raw_price = str(node["offers"]["price"])
                        price = float(node["offers"]["price"]) / constant_price_divisor
                        selector = 'script[type="application/ld+json"] -> @graph.Product.offers.price'
                        break
                if price is not None:
                    break

    if price is None:
        raise Exception("[mediaexpert] Price not found in the JSON-LD scripts")

    return {
        "price": price,
        "raw_price": raw_price,
        "selector": selector,
        "html": response.text,
        "status_code": response.status_code,
        "requested_url": url,
        "final_url": getattr(response, "url", None) or url,
        "page_title": page_title,
        "scraped_at": datetime.now().isoformat(),
    }


def get_price_mediaexpert(url):
    """
    Downloads and parses the product page from MediaExpert to extract the price.
    
    MediaExpert is a popular Polish electronics and home appliances retailer.
    This function extracts pricing from JSON-LD structured data embedded in the page.
    
    Args:
        url: Product page URL on mediaexpert.pl
        
    Returns:
        Float representing the product price in PLN
        
    Raises:
        Exception: If the page cannot be downloaded or price cannot be found
    """
    return scrape_price_mediaexpert(url)["price"]
