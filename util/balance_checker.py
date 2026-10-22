import requests

import constants

# pUSD is Polymarket's CLOB V2 collateral token (replaced direct USDC use).
PUSD_CONTRACT = "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB"
RPC_URL = constants.POLYGON_RPC_URL
POSITIONS_URL = "https://data-api.polymarket.com/positions"
VALUE_URL = "https://data-api.polymarket.com/value"
def get_cash_balance(address):
    """Checks pUSD (Polymarket collateral) on Polygon with strict type checking."""
    clean_address = address.lower().replace("0x", "")
    data = "0x70a08231" + clean_address.zfill(64)

    payload = {
        "jsonrpc": "2.0",
        "method": "eth_call",
        "params": [{"to": PUSD_CONTRACT, "data": data}, "latest"],
        "id": 1
    }

    try:
        response = requests.post(RPC_URL, json=payload, timeout=10)

        # If the server returns an HTML error (like 502 Bad Gateway), this catches it
        try:
            res_json = response.json()
        except ValueError:
            print(f"⚠️ Invalid JSON from server. Raw response: {response.text[:100]}")
            return 0.0

        # FIX: Ensure the response is actually a dictionary before using .get()
        if not isinstance(res_json, dict):
            print(f"⚠️ Node returned a string instead of JSON dict: {res_json}")
            return 0.0

        # Safely handle RPC-level errors
        if "error" in res_json:
            error_data = res_json["error"]
            # Sometimes the error is a dict with a message, sometimes it's just a string
            err_msg = error_data.get("message", str(error_data)) if isinstance(error_data, dict) else str(error_data)
            print(f"⚠️ RPC Node Error: {err_msg}")
            return 0.0

        result = res_json.get("result")

        if not result or result == "0x":
            return 0.0

        return int(result, 16) / 1_000_000

    except requests.exceptions.RequestException as e:
        print(f"⚠️ Network Connection Error: {e}")
        return 0.0
    except Exception as e:
        print(f"⚠️ Unexpected Error: {e}")
        return 0.0



def get_portfolio_positions(address):
    """Fetches active positions from the Polymarket Data API."""
    try:
        response = requests.get(POSITIONS_URL, params={"user": address}, timeout=10)
        if response.status_code == 200:
            return response.json()
        print(f"⚠️ API Error: {response.status_code}")
        return []
    except Exception as e:
        print(f"Error fetching positions: {e}")
        return []


def get_total_equity(address):
    """Cash + current value of all active positions."""
    cash = get_cash_balance(address)
    positions = get_portfolio_positions(address)
    return cash + sum(float(p.get("currentValue", 0)) for p in positions or [])
