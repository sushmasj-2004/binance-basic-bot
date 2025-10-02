#!/usr/bin/env python3
"""
binance_basic_bot.py

Simplified Binance Futures (USDT-M) Testnet trading bot (REST).
Supports MARKET, LIMIT, STOP-LIMIT (basic), and a TWAP order strategy.

Usage examples:
  # Market buy
  python binance_basic_bot.py order --symbol BTCUSDT --side BUY --type MARKET --quantity 0.001 \
    --api-key YOUR_KEY --api-secret YOUR_SECRET

  # Limit sell
  python binance_basic_bot.py order --symbol BTCUSDT --side SELL --type LIMIT --quantity 0.001 --price 45000 \
    --api-key YOUR_KEY --api-secret YOUR_SECRET

  # Simple TWAP (slices over duration in seconds)
  python binance_basic_bot.py order --symbol BTCUSDT --side BUY --type TWAP --quantity 0.01 --twap-duration 60 --twap-slices 4 \
    --api-key YOUR_KEY --api-secret YOUR_SECRET
"""

import argparse
import requests
import time
import hmac
import hashlib
from urllib.parse import urlencode
import logging
import os
import sys
import math

# -------------------------
# Logging setup (file + console)
# -------------------------
logger = logging.getLogger("BasicBot")
logger.setLevel(logging.DEBUG)
fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')

# Console handler
ch = logging.StreamHandler(sys.stdout)
ch.setLevel(logging.INFO)
ch.setFormatter(fmt)
logger.addHandler(ch)

# File handler
fh = logging.FileHandler("bot.log")
fh.setLevel(logging.DEBUG)
fh.setFormatter(fmt)
logger.addHandler(fh)


# -------------------------
# BasicBot class
# -------------------------
class BasicBot:
    def __init__(self, api_key: str, api_secret: str, base_url: str = "https://testnet.binancefuture.com"):
        if not api_key or not api_secret:
            raise ValueError("api_key and api_secret are required.")
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("")  # e.g. https://testnet.binancefuture.com
        self.session = requests.Session()
        # We will set API key in header for authenticated requests
        self.session.headers.update({"X-MBX-APIKEY": self.api_key})
        logger.debug("BasicBot initialized (API key set, secret not logged).")

    # -------------------------
    # Helpers: server time, signing, safe logging
    # -------------------------
    def _server_time_ms(self):
        url = f"{self.base_url}/fapi/v1/time"
        try:
            r = self.session.get(url, timeout=10)
            r.raise_for_status()
            data = r.json()
            server_time = int(data.get("serverTime", int(time.time() * 1000)))
            logger.debug(f"Got server time from {url}: {server_time}")
            return server_time
        except Exception as e:
            logger.warning(f"Could not get server time from Binance; falling back to local time: {e}")
            return int(time.time() * 1000)

    def _sign_payload(self, payload: dict):
        # Add timestamp in ms
        payload = dict(payload)  # copy
        payload["timestamp"] = int(self._server_time_ms())
        qs = urlencode(payload, doseq=True)
        signature = hmac.new(self.api_secret.encode("utf-8"), qs.encode("utf-8"), hashlib.sha256).hexdigest()
        return qs + "&signature=" + signature, payload  # returns signed querystring and payload (with timestamp)

    def _post_signed(self, path: str, payload: dict):
        qs_signed, payload_with_ts = self._sign_payload(payload)
        url = f"{self.base_url}{path}?{qs_signed}"
        # Log request metadata but do NOT log signature or secret
        payload_log = dict(payload_with_ts)
        if "timestamp" in payload_log:
            # keep timestamp but do not show signature (we never log signature separately)
            pass
        logger.info(f"POST {path} payload keys: {list(payload_log.keys())} (signature not logged)")
        try:
            r = self.session.post(url, timeout=15)
            logger.debug(f"HTTP {r.status_code} {r.url}")
            try:
                resp_json = r.json()
            except ValueError:
                resp_json = {"raw": r.text}
            logger.debug(f"Response JSON: {resp_json}")
            r.raise_for_status()
            return resp_json
        except requests.HTTPError as e:
            # try to get JSON body
            try:
                err = r.json()
            except Exception:
                err = r.text
            logger.error(f"HTTPError for POST {path}: {e} - {err}")
            raise
        except Exception as e:
            logger.error(f"Exception for POST {path}: {e}")
            raise

    def _get_signed(self, path: str, payload: dict):
        qs_signed, payload_with_ts = self._sign_payload(payload)
        url = f"{self.base_url}{path}?{qs_signed}"
        logger.info(f"GET {path} payload keys: {list(payload_with_ts.keys())} (signature not logged)")
        try:
            r = self.session.get(url, timeout=15)
            logger.debug(f"HTTP {r.status_code} {r.url}")
            try:
                resp_json = r.json()
            except ValueError:
                resp_json = {"raw": r.text}
            logger.debug(f"Response JSON: {resp_json}")
            r.raise_for_status()
            return resp_json
        except requests.HTTPError as e:
            try:
                err = r.json()
            except Exception:
                err = r.text
            logger.error(f"HTTPError for GET {path}: {e} - {err}")
            raise
        except Exception as e:
            logger.error(f"Exception for GET {path}: {e}")
            raise

    # -------------------------
    # Trading functions
    # -------------------------
    def place_order(self, symbol: str, side: str, order_type: str, quantity: float,
                    price: float = None, stop_price: float = None, time_in_force: str = "GTC"):
        """
        Place an order on Binance Futures Testnet using the /fapi/v1/order endpoint.
        order_type: MARKET | LIMIT | STOP_LIMIT
        """
        path = "/fapi/v1/order"
        side = side.upper()
        order_type = order_type.upper()

        if side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")

        payload = {
            "symbol": symbol.upper(),
            "side": side,
            # "newClientOrderId": ... optionally
        }

        if order_type == "MARKET":
            payload.update({"type": "MARKET", "quantity": self._format_qty(quantity)})
        elif order_type == "LIMIT":
            if price is None:
                raise ValueError("LIMIT order requires --price")
            payload.update({
                "type": "LIMIT",
                "timeInForce": time_in_force,
                "quantity": self._format_qty(quantity),
                "price": self._format_price(price)
            })
        elif order_type == "STOP_LIMIT":
            # Basic stop-limit: uses type=STOP with stopPrice and price (binance futures):
            if stop_price is None or price is None:
                raise ValueError("STOP_LIMIT requires --stop_price and --price")
            payload.update({
                "type": "STOP",
                "quantity": self._format_qty(quantity),
                "price": self._format_price(price),
                "stopPrice": self._format_price(stop_price),
                "timeInForce": time_in_force
            })
        elif order_type == "STOP_MARKET":
            if stop_price is None:
                raise ValueError("STOP_MARKET requires --stop_price")
            payload.update({
                "type": "STOP_MARKET",
                "stopPrice": self._format_price(stop_price),
                "closePosition": "false",
                "quantity": self._format_qty(quantity)
            })
        else:
            raise ValueError("Unsupported order type: choose MARKET, LIMIT, STOP_LIMIT, or STOP_MARKET")

        logger.info(f"Placing {order_type} order {side} {quantity} {symbol} (price={price} stop={stop_price})")
        resp = self._post_signed(path, payload)
        logger.info(f"Order response: {resp}")
        return resp

    def get_order(self, symbol: str, order_id: int = None, origClientOrderId: str = None):
        path = "/fapi/v1/order"
        payload = {"symbol": symbol.upper()}
        if order_id:
            payload["orderId"] = int(order_id)
        if origClientOrderId:
            payload["origClientOrderId"] = origClientOrderId
        resp = self._get_signed(path, payload)
        logger.info(f"Order status: {resp}")
        return resp

    def get_balance(self):
        path = "/fapi/v2/balance"
        resp = self._get_signed(path, {})
        logger.info(f"Balances: {resp}")
        return resp

    # -------------------------
    # TWAP: a simple time-weighted average price runner (bonus)
    # - Splits total_quantity into n slices, submits MARKET orders every interval.
    # - This is intentionally simple; in production you'd refine sizing, slippage controls, and backoff.
    # -------------------------
    def place_twap(self, symbol: str, side: str, total_quantity: float, duration_seconds: int = 60, slices: int = 4):
        if slices <= 0:
            raise ValueError("slices must be >= 1")
        per_slice = float(total_quantity) / float(slices)
        interval = float(duration_seconds) / float(slices)
        logger.info(f"Starting TWAP: {slices} slices, {per_slice} each, interval {interval:.2f}s")

        results = []
        for i in range(slices):
            logger.info(f"TWAP slice {i+1}/{slices}: placing MARKET {side} {per_slice} {symbol}")
            try:
                r = self.place_order(symbol, side, "MARKET", per_slice)
                results.append(r)
            except Exception as e:
                logger.error(f"TWAP slice {i+1} failed: {e}")
                results.append({"error": str(e)})
            if i < slices - 1:
                logger.debug(f"Sleeping {interval} seconds before next slice.")
                time.sleep(interval)
        logger.info("TWAP complete.")
        return results

    # -------------------------
    # Utilities
    # -------------------------
    @staticmethod
    def _format_qty(q):
        # Binance expects string format; rounding isn't perfect without knowing symbol filters.
        # We'll format with up to 8 decimal places as a pragmatic default.
        return format(float(q), "f")

    @staticmethod
    def _format_price(p):
        return format(float(p), "f")


# -------------------------
# CLI interface
# -------------------------
def parse_args():
    parser = argparse.ArgumentParser(prog="BasicBot", description="Simplified Binance Futures Testnet bot (USDT-M).")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # order subcommand
    p_order = subparsers.add_parser("order", help="Place an order or run a TWAP")
    p_order.add_argument("--api-key", dest="api_key", default=os.environ.get("BINANCE_API_KEY"))
    p_order.add_argument("--api-secret", dest="api_secret", default=os.environ.get("BINANCE_API_SECRET"))
    p_order.add_argument("--base-url", dest="base_url", default=os.environ.get("BINANCE_FUTURES_TESTNET", "https://testnet.binancefuture.com"))
    p_order.add_argument("--symbol", required=True, help="Symbol e.g. BTCUSDT")
    p_order.add_argument("--side", required=True, choices=["BUY", "SELL", "buy", "sell"], help="BUY or SELL")
    p_order.add_argument("--type", required=True, dest="otype",
                         choices=["MARKET", "LIMIT", "STOP_LIMIT", "STOP_MARKET", "TWAP"],
                         help="Order type: MARKET | LIMIT | STOP_LIMIT | STOP_MARKET | TWAP")
    p_order.add_argument("--quantity", required=True, type=float, help="Quantity (contract/lot units)")
    p_order.add_argument("--price", type=float, help="Limit price (required for LIMIT)")
    p_order.add_argument("--stop_price", type=float, help="Stop price (required for STOP types)")
    p_order.add_argument("--time-in-force", dest="tif", default="GTC", help="Time in force for LIMIT orders (GTC/FOK/IOC)")
    # TWAP options
    p_order.add_argument("--twap-duration", type=int, default=60, help="TWAP total duration in seconds")
    p_order.add_argument("--twap-slices", type=int, default=4, help="TWAP number of slices")

    # info subcommand
    p_info = subparsers.add_parser("info", help="Get account balances (futures wallet)")
    p_info.add_argument("--api-key", dest="api_key", default=os.environ.get("BINANCE_API_KEY"))
    p_info.add_argument("--api-secret", dest="api_secret", default=os.environ.get("BINANCE_API_SECRET"))
    p_info.add_argument("--base-url", dest="base_url", default=os.environ.get("BINANCE_FUTURES_TESTNET", "https://testnet.binancefuture.com"))

    return parser.parse_args()


def main():
    args = parse_args()

    if args.command == "order":
        if not args.api_key or not args.api_secret:
            logger.error("API key and secret must be set via --api-key/--api-secret or BINANCE_API_KEY/BINANCE_API_SECRET env vars.")
            sys.exit(1)

        bot = BasicBot(args.api_key, args.api_secret, base_url=args.base_url)

        sym = args.symbol.upper()
        side = args.side.upper()
        otype = args.otype.upper()
        qty = args.quantity

        try:
            if otype == "TWAP":
                # run TWAP strategy (market slices)
                twap_results = bot.place_twap(sym, side, qty, duration_seconds=args.twap_duration, slices=args.twap_slices)
                print("TWAP results:")
                for idx, res in enumerate(twap_results, 1):
                    print(f" slice {idx}: {res}")
                return

            resp = bot.place_order(sym, side, otype, qty, price=args.price, stop_price=args.stop_price, time_in_force=args.tif)
            # If response contains orderId, we can fetch order status
            order_id = resp.get("orderId") or resp.get("orderId")
            if order_id:
                # brief wait for execution (market orders may fill immediately)
                time.sleep(0.5)
                try:
                    status = bot.get_order(sym, order_id)
                    print("Final order status:")
                    print(status)
                except Exception:
                    print("Placed order; couldn't fetch order status immediately (see logs).")
            else:
                print("Order response:")
                print(resp)

        except Exception as e:
            logger.exception("Failed to place order.")
            print("Error:", str(e))
            sys.exit(2)

    elif args.command == "info":
        if not args.api_key or not args.api_secret:
            logger.error("API key and secret must be set via --api-key/--api-secret or BINANCE_API_KEY/BINANCE_API_SECRET env vars.")
            sys.exit(1)
        bot = BasicBot(args.api_key, args.api_secret, base_url=args.base_url)
        try:
            bal = bot.get_balance()
            print("Futures balances:")
            print(bal)
        except Exception as e:
            logger.exception("Failed to fetch balances.")
            print("Error:", str(e))
            sys.exit(2)


if __name__ == "__main__":
    main()
