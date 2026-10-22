import math

from py_clob_client_v2 import ClobClient, OrderArgs, OrderType, MarketOrderArgs, Side

import constants

MIN_SHARES = 5.0


def truncate(number, decimals):
    if number is None:
        return 0
    factor = 10 ** decimals
    return math.floor(number * factor) / factor


# ==========================================
# GLOBAL CLIENT (lazy - no network on import)
# ==========================================
_client = None


def get_client():
    """Build the CLOB client on first use. Returns None if init fails."""
    global _client
    if _client is None:
        try:
            constants.validate_trading_config()
            c = ClobClient(
                constants.HOST,
                chain_id=constants.CHAIN_ID,
                key=constants.WALLET_KEY,
                signature_type=1,
                funder=constants.POLYMARKET_PROXY_ADDRESS,
            )
            c.set_api_creds(c.create_or_derive_api_key())
            _client = c
            print("✅ Poly Client Ready!")
        except Exception as e:
            print(f"❌ Failed to init Poly Client: {e}")
    return _client


def _no_client():
    return {"success": False, "errorMsg": "client is None — WALLET_KEY missing or init failed"}


def _best_bid(order_book):
    bids = order_book.bids if hasattr(order_book, "bids") else order_book.get("bids")
    if not bids:
        return None
    prices = [float(b.price if hasattr(b, "price") else b["price"]) for b in bids]
    return max(prices)  # the book may not be pre-sorted


def market_buy_amount(token_id, cash_amount, max_price=None):
    """Market buy a dollar amount using a FOK market order.

    max_price: optional worst-acceptable fill price (0-1). Truncated to 2 decimals
    (Polymarket's precision limit). When None the order is unbounded (fills up to 0.99).
    """
    client = get_client()
    if client is None:
        return _no_client()
    try:
        price_cap = truncate(float(max_price), 2) if max_price is not None else 0
        print(f"💰 MARKET BUY (FOK): ${cash_amount}" + (f" | max price ${price_cap}" if price_cap else ""))
        resp = client.create_and_post_market_order(
            order_args=MarketOrderArgs(
                token_id=token_id,
                amount=cash_amount,
                side=Side.BUY,
                price=price_cap,
            ),
            order_type=OrderType.FOK,
        )
        if resp and resp.get("success"):
            print(f"✅ Market buy OK! Order ID: {resp.get('orderID')}")
        else:
            print(f"❌ Market buy failed: {resp}")
        return resp or {"success": False, "errorMsg": "empty response"}
    except Exception as e:
        print(f"❌ Error in market_buy_amount: {e}")
        return {"success": False, "errorMsg": f"exception: {e}"}


def execute_limit_buy(token_id, limit_price, cash_to_spend):
    """Place a limit buy order at a specified price."""
    client = get_client()
    if client is None:
        return _no_client()
    try:
        shares = truncate(cash_to_spend / limit_price, 5)
        if shares < MIN_SHARES:
            print(f"Order size too small: {shares} shares. Minimum is {MIN_SHARES}.")
            return {"success": False, "errorMsg": f"shares too small: {shares} < {MIN_SHARES} minimum"}

        print(f"Placing limit order: {shares} shares @ {limit_price} (${cash_to_spend})")
        signed = client.create_order(
            OrderArgs(token_id=token_id, price=limit_price, size=shares, side=Side.BUY)
        )
        resp = client.post_order(signed)
        if resp.get("success"):
            print(f"Order placed! Order ID: {resp.get('orderID')}")
        else:
            print(f"Order rejected: {resp}")
        return resp
    except Exception as e:
        print(f"Execution Error: {e}")
        return {"success": False, "errorMsg": f"exception: {e}"}


def execute_market_sell(token_id, shares_to_sell):
    """Sell shares one cent below the best bid so the order fills immediately."""
    client = get_client()
    if client is None:
        return _no_client()
    try:
        best_bid = _best_bid(client.get_order_book(token_id))
        if best_bid is None:
            print("❌ No bids available in order book")
            return {"success": False, "errorMsg": "no bids in order book"}

        sell_price = truncate(max(best_bid - 0.01, 0.01), 2)
        shares = truncate(shares_to_sell, 5)
        if shares < MIN_SHARES:
            print(f"🛑 Sell order too small: {shares} shares. Minimum is {MIN_SHARES}.")
            return {"success": False, "errorMsg": f"shares too small: {shares} < {MIN_SHARES} minimum"}

        print(f"🔴 MARKET SELL: {shares} shares @ ${sell_price} (Best Bid: ${best_bid})")
        signed = client.create_order(
            OrderArgs(token_id=token_id, price=sell_price, size=shares, side=Side.SELL)
        )
        resp = client.post_order(signed)
        if resp.get("success"):
            print(f"✅ Market sell executed! Order ID: {resp.get('orderID')}")
        else:
            print(f"❌ Market sell failed: {resp}")
        return resp
    except Exception as e:
        print(f"❌ Market sell error: {e}")
        return {"success": False, "errorMsg": f"exception: {e}"}
