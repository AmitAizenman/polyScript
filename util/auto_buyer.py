from decimal import Decimal, ROUND_FLOOR

from polymarket import SecureClient

import constants
from util.telegram_notifier import notify_background

MIN_SHARES = 5.0


def truncate(number, decimals):
    if number is None:
        return 0
    # Decimal on the repr: float math turns 0.29 into 0.28 (0.29 * 100 == 28.999...)
    return float(Decimal(str(number)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_FLOOR))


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
            # Credentials are derived by create(); wallet type is resolved from the address.
            _client = SecureClient.create(
                private_key=constants.WALLET_KEY,
                wallet=constants.POLYMARKET_PROXY_ADDRESS,
            )
            print("✅ Poly Client Ready!")
        except Exception as e:
            print(f"❌ Failed to init Poly Client: {e}")
    return _client


def _no_client():
    return {"success": False, "errorMsg": "client is None — WALLET_KEY missing or init failed"}


def _to_dict(resp):
    """Normalize an SDK OrderResponse to the {"success", "orderID", "errorMsg"} dict callers use."""
    if resp.ok:
        return {
            "success": True, "orderID": resp.order_id, "status": resp.status,
            "making_amount": str(resp.making_amount), "taking_amount": str(resp.taking_amount),
        }
    return {"success": False, "errorMsg": f"{resp.code}: {resp.message}"}


def _best_bid(order_book):
    if not order_book.bids:
        return None
    return float(max(b.price for b in order_book.bids))  # SDK sorts ascending; don't rely on it


def _min_shares(client, token_id):
    """Per-market minimum order size from the order book (falls back to MIN_SHARES)."""
    try:
        return float(client.get_order_book(asset_id=token_id).min_order_size)
    except Exception:
        return MIN_SHARES


def _finish(label, resp, token_id, side, desc):
    """Print and Telegram-notify the outcome of an order call; returns the response dict."""
    tag = f"{label} | ...{str(token_id)[-6:]} | {desc}"
    if resp.get("success"):
        print(f"✅ {label} OK! Order ID: {resp.get('orderID')} ({resp.get('status')})")
        making, taking = resp.get("making_amount"), resp.get("taking_amount")
        fill = f"spent ${making}, got {taking} shares" if side == "BUY" else f"sold {making} shares for ${taking}"
        notify_background(f"✅ {tag}\n{resp.get('status')}: {fill}\nOrder {resp.get('orderID')}")
    else:
        print(f"❌ {label} failed: {resp}")
        notify_background(f"❌ {tag}\n{resp.get('errorMsg')}")
    return resp


def _check_size(client, token_id, shares, label):
    """Return an error dict if shares is below the market's minimum order size, else None."""
    min_shares = _min_shares(client, token_id)
    if shares < min_shares:
        print(f"🛑 {label} too small: {shares} shares. Minimum is {min_shares}.")
        return {"success": False, "errorMsg": f"shares too small: {shares} < {min_shares} minimum"}
    return None


# ==========================================
# BUY
# ==========================================
def market_buy_fak(token_id, cash_amount, max_price=None):
    """Market buy a dollar amount with a FAK order: fills what it can now, cancels the rest.

    max_price: optional worst-acceptable fill price (0-1), truncated to 2 decimals (safely
    at or below the given cap). When None the order has no price bound.
    A partial fill still returns success: compare taking_amount (shares bought) to expectations.
    """
    client = get_client()
    if client is None:
        return _no_client()
    try:
        price_cap = truncate(float(max_price), 2) if max_price is not None else None
        if price_cap is not None and price_cap <= 0:
            return {"success": False, "errorMsg": f"max_price {max_price} truncates to 0"}
        print(f"💰 MARKET BUY (FAK): ${cash_amount}" + (f" | max price ${price_cap}" if price_cap else ""))
        resp = _to_dict(client.place_market_order(
            asset_id=token_id,
            side="BUY",
            amount=cash_amount,
            max_price=price_cap,
            order_type="FAK",
        ))
        return _finish("Market buy FAK", resp, token_id, "BUY", f"${cash_amount}, max {price_cap}")
    except Exception as e:
        return _finish("Market buy FAK", {"success": False, "errorMsg": f"exception: {e}"}, token_id, "BUY", f"${cash_amount}, max {max_price}")


def limit_buy(token_id, limit_price, cash_to_spend):
    """Rest a limit buy on the book at limit_price until filled, cancelled or the market resolves."""
    client = get_client()
    if client is None:
        return _no_client()
    try:
        shares = truncate(cash_to_spend / limit_price, 5)
        too_small = _check_size(client, token_id, shares, "Order size")
        if too_small:
            return too_small

        print(f"Placing limit buy: {shares} shares @ {limit_price} (${cash_to_spend})")
        resp = _to_dict(client.place_limit_order(
            asset_id=token_id, price=limit_price, size=shares, side="BUY"
        ))
        return _finish("Limit buy", resp, token_id, "BUY", f"{shares} @ {limit_price}")
    except Exception as e:
        return _finish("Limit buy", {"success": False, "errorMsg": f"exception: {e}"}, token_id, "BUY", f"${cash_to_spend} @ {limit_price}")


# ==========================================
# SELL
# ==========================================
def market_sell_fak(token_id, shares_to_sell):
    """Sell shares one cent below the best bid with a FAK order: fills what it can now.

    The unfilled remainder is cancelled, not kept on the book. A partial fill still returns
    success: compare making_amount (shares sold) to shares_to_sell.
    """
    client = get_client()
    if client is None:
        return _no_client()
    try:
        book = client.get_order_book(asset_id=token_id)
        best_bid = _best_bid(book)
        if best_bid is None:
            print("❌ No bids available in order book")
            return {"success": False, "errorMsg": "no bids in order book"}

        sell_price = truncate(max(best_bid - 0.01, 0.01), 2)
        shares = truncate(shares_to_sell, 5)
        if shares < float(book.min_order_size):
            print(f"🛑 Sell order too small: {shares} shares. Minimum is {book.min_order_size}.")
            return {"success": False, "errorMsg": f"shares too small: {shares} < {book.min_order_size} minimum"}

        print(f"🔴 MARKET SELL (FAK): {shares} shares @ ${sell_price} (Best Bid: ${best_bid})")
        resp = _to_dict(client.place_market_order(
            asset_id=token_id, side="SELL", shares=shares, min_price=sell_price, order_type="FAK"
        ))
        return _finish("Market sell FAK", resp, token_id, "SELL", f"{shares} shares, min {sell_price}")
    except Exception as e:
        return _finish("Market sell FAK", {"success": False, "errorMsg": f"exception: {e}"}, token_id, "SELL", f"{shares_to_sell} shares")


def limit_sell(token_id, limit_price, shares_to_sell):
    """Rest a limit sell on the book at limit_price until filled, cancelled or the market resolves."""
    client = get_client()
    if client is None:
        return _no_client()
    try:
        shares = truncate(shares_to_sell, 5)
        too_small = _check_size(client, token_id, shares, "Sell order")
        if too_small:
            return too_small

        print(f"Placing limit sell: {shares} shares @ {limit_price}")
        resp = _to_dict(client.place_limit_order(
            asset_id=token_id, price=limit_price, size=shares, side="SELL"
        ))
        return _finish("Limit sell", resp, token_id, "SELL", f"{shares} @ {limit_price}")
    except Exception as e:
        return _finish("Limit sell", {"success": False, "errorMsg": f"exception: {e}"}, token_id, "SELL", f"{shares_to_sell} @ {limit_price}")
