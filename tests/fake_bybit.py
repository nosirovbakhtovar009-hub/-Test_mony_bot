"""Подставная биржа Bybit для тестов trader.py и автоторговли в main.py: настоящей сети в песочнице нет.
Проверяет подпись запроса по правилам Bybit v5 (timestamp + apiKey + recvWindow + query/body, HMAC-SHA256)."""
import hashlib
import hmac
import json
from urllib.parse import parse_qsl, urlsplit

import requests


class Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._p = payload

    def json(self):
        if self._p is None:
            raise ValueError("не JSON")
        return self._p


class FakeBybit:
    def __init__(self, clock, key="KEY123", secret="SECRET456"):
        self.clock, self.key, self.secret = clock, key, secret
        self.offset_ms = 0                    # на сколько часы биржи опережают часы клиента
        self.calls = []                       # (method, path, params)
        self.positions = []
        self.closed = []
        self.account = {"list": [{"totalEquity": "1000.5", "totalAvailableBalance": "900.25",
                                  "coin": [{"coin": "USDT", "equity": "1000.5", "walletBalance": "1000"}]}]}
        self.instruments = {
            "SOLUSDT": {"status": "Trading", "lotSizeFilter": {"qtyStep": "0.1", "minOrderQty": "0.1",
                                                               "maxMktOrderQty": "1000", "minNotionalValue": "5"},
                        "priceFilter": {"tickSize": "0.01"}, "leverageFilter": {"maxLeverage": "50"}},
            "BTCUSDT": {"status": "Trading", "lotSizeFilter": {"qtyStep": "0.001", "minOrderQty": "0.001",
                                                               "maxMktOrderQty": "100", "minNotionalValue": "5"},
                        "priceFilter": {"tickSize": "0.1"}, "leverageFilter": {"maxLeverage": "100"}},
            "XRPUSDT": {"status": "Trading", "lotSizeFilter": {"qtyStep": "0.1", "minOrderQty": "0.1",
                                                               "maxMktOrderQty": "100000", "minNotionalValue": "5"},
                        "priceFilter": {"tickSize": "0.0001"}, "leverageFilter": {"maxLeverage": "50"}},
            "DEADUSDT": {"status": "Closed", "lotSizeFilter": {}, "priceFilter": {}, "leverageFilter": {}},
        }
        self.tickers = {"SOLUSDT": "150.0", "BTCUSDT": "97000.0", "XRPUSDT": "2.2000"}
        self.orders = {}
        self.fail = {}                        # путь → исключение requests или (retCode, retMsg) или int-статус HTTP
        self.fail_once = {}
        self.key_info = {"readOnly": 0, "ips": ["*"], "expiredAt": "2027-01-01T00:00:00Z",
                         "permissions": {"ContractTrade": ["Order", "Position"], "Spot": [],
                                         "Wallet": ["AccountTransfer"], "Exchange": ["ExchangeHistory"]}}
        self.auto_position = True
        self.lose_reply_on_create = False     # ордер принят, но ответ «потерялся»
        self.order_counter = 0
        self.reduce_calls = []                # ордера reduceOnly, дошедшие до «биржи»
        self.reduce_status = "Filled"         # во что превращается ордер reduceOnly: Filled / Rejected / New
        self.reduce_pnl = "0.5"
        self.lose_reply_on_reduce = False

    def _server_ms(self):
        return int(self.clock() * 1000) + self.offset_ms

    def _reply(self, result):
        return Resp(200, {"retCode": 0, "retMsg": "OK", "result": result, "time": self._server_ms()})

    def _err(self, code, msg):
        return Resp(200, {"retCode": code, "retMsg": msg, "result": {}, "time": self._server_ms()})

    def request(self, method, url, data=None, headers=None, timeout=None):
        sp = urlsplit(url)
        path, qs = sp.path, sp.query
        params = dict(parse_qsl(qs)) if method == "GET" else json.loads(data or "{}")
        self.calls.append((method, path, params))
        headers = headers or {}
        f = self.fail_once.pop(path, None) or self.fail.get(path)
        if f is not None:
            if isinstance(f, Exception):
                raise f
            if isinstance(f, int):
                return Resp(f, None)
            return self._err(*f)
        private = path not in ("/v5/market/time", "/v5/market/instruments-info", "/v5/market/tickers")
        if path == "/v5/market/time":
            return self._reply({"timeSecond": str(self._server_ms() // 1000)})
        if private:
            ts = headers.get("X-BAPI-TIMESTAMP", "")
            rw = headers.get("X-BAPI-RECV-WINDOW", "")
            if headers.get("X-BAPI-API-KEY") != self.key:
                return self._err(10003, "API key is invalid.")
            payload = ts + self.key + rw + (qs if method == "GET" else (data or ""))
            want = hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
            if headers.get("X-BAPI-SIGN") != want:
                return self._err(10004, "Error sign")
            if abs(self._server_ms() - int(ts)) > int(rw):
                return self._err(10002, "invalid request, please check your server timestamp or recv_window param")
        if path == "/v5/user/query-api":
            return self._reply(self.key_info)
        if path == "/v5/account/wallet-balance":
            if params.get("accountType") != "UNIFIED":
                return self._err(10001, "accountType only support UNIFIED")
            return self._reply(self.account)
        if path == "/v5/market/instruments-info":
            row = self.instruments.get(params.get("symbol"))
            return self._reply({"list": [dict(row, symbol=params["symbol"])] if row else []})
        if path == "/v5/market/tickers":
            p = self.tickers.get(params.get("symbol"))
            return self._reply({"list": [{"symbol": params["symbol"], "lastPrice": p}] if p else []})
        if path == "/v5/position/list":
            return self._reply({"list": list(self.positions)})
        if path == "/v5/position/closed-pnl":
            return self._reply({"list": list(self.closed)})
        if path == "/v5/position/set-leverage":
            if self.positions_leverage_same(params):
                return self._err(110043, "Set leverage not modified")
            return self._reply({})
        if path == "/v5/order/realtime":
            o = self.orders.get(params.get("orderLinkId"))
            return self._reply({"list": [o] if o else []})
        if path == "/v5/order/create":
            link = params.get("orderLinkId")
            if link in self.orders:
                return self._err(110072, "OrderLinkedID is duplicate")
            self.order_counter += 1
            oid = f"oid-{self.order_counter}"
            if params.get("reduceOnly"):
                sym = params["symbol"]
                pos = next((q for q in self.positions if q["symbol"] == sym), None)
                if pos is None or pos["side"] == params["side"]:
                    return self._err(110017, "Reduce-only rule not satisfied")
                self.reduce_calls.append(dict(params))
                status = self.reduce_status
                self.orders[link] = {"orderId": oid, "orderLinkId": link, "orderStatus": status, "symbol": sym}
                if status == "Filled":
                    take = min(float(params["qty"]), float(pos["size"]))
                    left = float(pos["size"]) - take
                    if left <= 1e-12:
                        self.positions.remove(pos)
                    else:
                        pos["size"] = str(left)
                    self.closed.append({"symbol": sym, "closedPnl": self.reduce_pnl, "avgExitPrice": self.tickers.get(sym),
                                        "updatedTime": str(self._server_ms()), "orderId": oid})
                if self.lose_reply_on_reduce:
                    raise requests.ConnectionError("ответ потерян")
                return self._reply({"orderId": oid, "orderLinkId": link})
            self.orders[link] = {"orderId": oid, "orderLinkId": link, "orderStatus": "Filled", "symbol": params["symbol"]}
            if self.auto_position:
                self.positions.append({"symbol": params["symbol"], "side": params["side"], "size": params["qty"],
                                       "avgPrice": self.tickers.get(params["symbol"]), "markPrice": self.tickers.get(params["symbol"]),
                                       "unrealisedPnl": "0", "stopLoss": params["stopLoss"], "takeProfit": params["takeProfit"],
                                       "leverage": "1"})
            if self.lose_reply_on_create:
                raise requests.ConnectionError("ответ потерян")
            return self._reply({"orderId": oid, "orderLinkId": link})
        return self._err(10001, f"unknown path {path}")

    same_leverage = False

    def positions_leverage_same(self, params):
        return self.same_leverage

    def posts(self, path):
        return [c for c in self.calls if c[0] == "POST" and c[1] == path]
