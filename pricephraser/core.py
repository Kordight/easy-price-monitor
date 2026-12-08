"""
Price Parser Core Module

This module provides the main interface for extracting prices from shop websites.
It dispatches to shop-specific parsers based on the shop name.
"""
from datetime import datetime
from . import CORE_HANDLERS, CONTEXT_HANDLERS


def get_price(shop):
    """
    Retrieves the current price for a product from a specific shop.
    
    Dispatches to the appropriate shop-specific price parser based on the shop name.
    
    Args:
        shop: Dictionary containing 'name' and 'url' keys
        
    Returns:
        Float representing the product price
        
    Raises:
        NotImplementedError: If no price parser is available for the specified shop
    """
    handler = CORE_HANDLERS.get(shop["name"].lower())
    if not handler:
        raise NotImplementedError(f"No handler for {shop['name']} found.")
    return handler(shop["url"])


def get_price_with_context(shop):
    """
    Retrieves the current price along with diagnostic page context (raw HTML,
    HTTP status, final URL, page title, raw extracted price string) when supported
    by the shop parser.

    Falls back to CORE_HANDLERS for custom shop parsers that only return a float.

    Args:
        shop: Dictionary containing 'name' and 'url' keys

    Returns:
        Dictionary containing at least 'price', 'requested_url', 'final_url', and 'scraped_at'
    """
    shop_key = shop["name"].lower()
    context_handler = CONTEXT_HANDLERS.get(shop_key)
    if context_handler:
        return context_handler(shop["url"])

    price = get_price(shop)
    return {
        "price": price,
        "raw_price": None,
        "selector": None,
        "html": None,
        "status_code": None,
        "requested_url": shop["url"],
        "final_url": shop["url"],
        "page_title": "",
        "scraped_at": datetime.now().isoformat(),
    }
