#!/usr/bin/env python3
"""
春运回家比价助手（ChunyunRadar）
100% 本地运行、零第三方依赖、零违规爬虫的公开票价比对与出行总账决策工具。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "chunyun_radar.db"
STATIC_DIR = BASE_DIR / "static"
PORT = int(os.environ.get("CHUNYUN_PORT", "8795"))

CITIES = {
    "北京": {"airport": "BJS", "train": "BJP"},
    "上海": {"airport": "SHA", "train": "SHH"},
    "广州": {"airport": "CAN", "train": "GZQ"},
    "深圳": {"airport": "SZX", "train": "SZQ"},
    "成都": {"airport": "CTU", "train": "CDW"},
    "重庆": {"airport": "CKG", "train": "CQW"},
    "武汉": {"airport": "WUH", "train": "WHN"},
    "西安": {"airport": "SIA", "train": "XAY"},
    "杭州": {"airport": "HGH", "train": "HGH"},
    "南京": {"airport": "NKG", "train": "NJH"},
    "长沙": {"airport": "CSX", "train": "CSQ"},
    "郑州": {"airport": "CGO", "train": "ZZF"},
    "哈尔滨": {"airport": "HRB", "train": "HBB"},
    "沈阳": {"airport": "SHE", "train": "SYT"},
    "长春": {"airport": "CGQ", "train": "CCT"},
    "大连": {"airport": "DLC", "train": "DLT"},
    "天津": {"airport": "TSN", "train": "TJP"},
    "青岛": {"airport": "TAO", "train": "QDK"},
    "济南": {"airport": "TNA", "train": "JNK"},
    "合肥": {"airport": "HFE", "train": "HFH"},
    "福州": {"airport": "FOC", "train": "FZS"},
    "厦门": {"airport": "XMN", "train": "XMS"},
    "昆明": {"airport": "KMG", "train": "KMM"},
    "贵阳": {"airport": "KWE", "train": "GIW"},
    "南宁": {"airport": "NNG", "train": "NNZ"},
    "海口": {"airport": "HAK", "train": "VUQ"},
    "三亚": {"airport": "SYX", "train": "SEQ"},
    "太原": {"airport": "TYN", "train": "TYV"},
    "石家庄": {"airport": "SJW", "train": "SJP"},
    "南昌": {"airport": "KHN", "train": "NCG"},
    "兰州": {"airport": "LHW", "train": "LZJ"},
    "乌鲁木齐": {"airport": "URC", "train": "WAR"},
    "呼和浩特": {"airport": "HET", "train": "HHC"},
    "银川": {"airport": "INC", "train": "YIJ"},
    "西宁": {"airport": "XNN", "train": "XNO"},
    "温州": {"airport": "WNZ", "train": "RZH"},
    "宁波": {"airport": "NGB", "train": "NGH"},
    "苏州": {"airport": "SHA", "train": "SZH"},
    "无锡": {"airport": "WUX", "train": "WXH"},
    "徐州": {"airport": "XUZ", "train": "XCH"},
}


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                origin TEXT NOT NULL,
                destination TEXT NOT NULL,
                travel_date TEXT NOT NULL,
                mode TEXT NOT NULL,
                carrier TEXT NOT NULL,
                source_name TEXT NOT NULL,
                seat_class TEXT DEFAULT '',
                base_price REAL NOT NULL,
                tax_fee REAL DEFAULT 0,
                baggage_fee REAL DEFAULT 0,
                transfer_fee REAL DEFAULT 0,
                duration_min INTEGER NOT NULL,
                airport_buffer_min INTEGER DEFAULT 0,
                refund_rule TEXT DEFAULT '',
                official_url TEXT DEFAULT '',
                is_sample INTEGER DEFAULT 0,
                recorded_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                origin TEXT NOT NULL,
                destination TEXT NOT NULL,
                travel_date TEXT NOT NULL,
                target_price REAL NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(origin, destination, travel_date)
            )
            """
        )


def build_official_links(origin: str, destination: str, travel_date: str) -> list[dict]:
    o_info = CITIES.get(origin, {"airport": "", "train": ""})
    d_info = CITIES.get(destination, {"airport": "", "train": ""})
    o_air = o_info["airport"].lower()
    d_air = d_info["airport"].lower()
    o_enc = urllib.parse.quote(origin)
    d_enc = urllib.parse.quote(destination)

    links = [
        {
            "name": "铁路 12306 官网查票",
            "category": "官方直营 · 铁路",
            "url": "https://kyfw.12306.cn/otn/leftTicket/init",
            "hint": f"官方直营：输入 {origin} → {destination}（{travel_date}）查余票与票价",
        },
        {
            "name": "中国国航官网",
            "category": "官方直营 · 航司",
            "url": "https://www.airchina.com.cn/",
            "hint": "航司官方直营，核对含税价与免费托运行李额",
        },
        {
            "name": "南方航空官网",
            "category": "官方直营 · 航司",
            "url": "https://www.csair.com/cn/",
            "hint": "航司官方直营公开价参考",
        },
        {
            "name": "携程机票公开查价",
            "category": "正规平台 · 公开价",
            "url": (
                f"https://flights.ctrip.com/online/list/oneway-{o_air}-{d_air}?depdate={travel_date}"
                if o_air and d_air
                else f"https://flights.ctrip.com/"
            ),
            "hint": "正规平台公开报价对照（非航司直营）",
        },
        {
            "name": "去哪儿机票公开查价",
            "category": "正规平台 · 公开价",
            "url": f"https://flight.qunar.com/site/oneway_list.htm?searchDepartureAirport={o_enc}&searchArrivalAirport={d_enc}&searchDepartureTime={travel_date}",
            "hint": "正规平台多航司公开报价横向对照",
        },
        {
            "name": "飞猪机票公开查价",
            "category": "正规平台 · 公开价",
            "url": f"https://www.fliggy.com/jipiao/",
            "hint": f"正规平台搜索 {origin} → {destination}（{travel_date}）公开价",
        },
    ]
    return links


def parse_quick_text(text: str) -> dict:
    """Parse a pasted single-line quote like: CA1405 直飞 1280元 税费120 行李0 3小时10分 携程"""
    # Websites often format a four-digit fare as ¥1,280.00.
    raw = re.sub(
        r"(?<![A-Za-z0-9])\d{1,3}(?:,\d{3})+(?!\d)",
        lambda m: m.group().replace(",", ""), text.strip(),
    )
    # Remove source and carrier tokens first so their digits cannot become fares.
    body, rail_source = re.subn(r"(?<![\d¥￥])12306(?!\d|\s*(?:元|块|\.\d))", " ", raw)
    code = re.compile(r"(?<![A-Z\d])(?:(?:[A-Z]{2}|\d[A-Z])\d{3,4}|(?P<train>[GDCZTKY]\d{1,4}))(?![A-Z\d])", re.I)
    carrier_m = code.search(body)
    body = code.sub(" ", body)
    if any(k in raw for k in ["中转", "联程", "空铁"]):
        mode = "中转"
    elif rail_source or (carrier_m and carrier_m["train"]) or any(
        k in raw for k in ["高铁", "动车", "火车", "二等座", "一等座", "卧铺"]
    ):
        mode = "高铁"
    else:
        mode = "直飞"
    carrier = carrier_m.group().upper() if carrier_m else ("高铁车次" if mode == "高铁" else "航班待填")

    def read_fee(labels: str, default: float) -> float:
        # Strip labelled amounts before searching for a bare price such as 1280元.
        nonlocal body
        pattern = re.compile(
            rf"(?:{labels})(?:费用?|附加费)?[\s:：¥￥+]*(\d+(?:\.\d+)?)(?![\d.]|\s*(?:kg|公斤|千克))\s*元?", re.I
        )
        amounts = pattern.findall(body)
        body = pattern.sub(" ", body)
        return sum(map(float, amounts)) if amounts else default

    tax_fee = read_fee("税费|机建燃油|机建|燃油|税", 0.0 if mode == "高铁" else 100.0)
    baggage_fee = read_fee("行李|托运", 0.0)
    transfer_fee = read_fee("交通|打车|接驳", 25.0 if mode == "高铁" else 60.0)
    price_m = re.search(r"(?:¥|￥|票价|票面价?)\s*[:：]?\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:元|块)", body)
    if price_m:
        base_price = float(price_m.group(1) or price_m.group(2))
    else:
        bare_price = re.search(r"\b\d{2,5}(?:\.\d+)?\b(?!\s*(?:小时|时|分|kg|公斤))", body, re.I)
        base_price = float(bare_price.group()) if bare_price else 0.0

    # Duration
    dur_min = 0
    hm = re.search(r"(\d+)\s*(?:小时|时|h)\s*(?:(\d+)\s*(?:分|分钟|m))?", body, re.I)
    if hm:
        dur_min = int(hm.group(1)) * 60 + (int(hm.group(2)) if hm.group(2) else 0)
    else:
        mm = re.search(r"(\d+)\s*(?:分钟|分)", body)
        if mm:
            dur_min = int(mm.group(1))
    if dur_min <= 0:
        dur_min = 180 if mode == "直飞" else (420 if mode == "高铁" else 360)

    sources = ["携程", "去哪儿", "飞猪", "同程", "国航", "南航", "东航", "海航", "川航"]
    source_name = next((src for src in sources if src in raw), "12306" if rail_source else "待确认")

    seat_class = ""
    for seat in ["二等座", "一等座", "商务座", "硬卧", "软卧", "超级经济舱", "经济舱", "公务舱"]:
        if seat in raw:
            seat_class = seat
            break
    if not seat_class:
        seat_class = "二等座" if mode == "高铁" else "经济舱"

    return {
        "mode": mode,
        "carrier": carrier,
        "source_name": source_name,
        "seat_class": seat_class,
        "base_price": base_price,
        "tax_fee": tax_fee,
        "baggage_fee": baggage_fee,
        "transfer_fee": transfer_fee,
        "duration_min": dur_min,
        "airport_buffer_min": 120 if mode in ("直飞", "中转") else 40,
    }


_CARRIER_RE = re.compile(
    r"\b(?:[A-Z]{2}\d{3,4}|[A-Z]\d{3,4}|\d[A-Z]\d{3,4}|[GDCZTK]\d{1,4})\b",
    re.I,
)
_PRICE_RE = re.compile(r"(?:[¥￥]\s*\d{2,5}|\d{2,5}\s*元)")


def parse_batch_text(text: str) -> list[dict]:
    """Parse multi-line or messy web-copied fare blocks into quote candidates."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        return []

    chunks: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        has_code = bool(_CARRIER_RE.search(ln))
        has_price = bool(_PRICE_RE.search(ln))
        if has_price:
            chunks.append(ln)
            i += 1
        elif has_code:
            # Merge up to 3 following lines until a price appears (common in web copy-paste).
            buf = [ln]
            j = i + 1
            while j < len(lines) and j < i + 4:
                if _CARRIER_RE.search(lines[j]) and not _PRICE_RE.search(lines[j]):
                    break
                buf.append(lines[j])
                if _PRICE_RE.search(lines[j]):
                    j += 1
                    break
                j += 1
            chunks.append(" ".join(buf))
            i = j
        else:
            chunks.append(ln)
            i += 1

    results: list[dict] = []
    seen: set[tuple] = set()
    for chunk in chunks:
        parsed = parse_quick_text(chunk)
        if parsed["base_price"] <= 0:
            continue
        # Skip noise lines with neither carrier code nor explicit currency/mode hint.
        if parsed["carrier"] in ("高铁车次", "航班待填") and not _PRICE_RE.search(chunk):
            continue
        key = (parsed["mode"], parsed["carrier"], parsed["base_price"], parsed["duration_min"], parsed["source_name"])
        if key in seen:
            continue
        seen.add(key)
        results.append(enrich_quote(parsed))
    return results


def enrich_quote(row: dict) -> dict:
    total_price = round(
        float(row["base_price"])
        + float(row["tax_fee"])
        + float(row["baggage_fee"])
        + float(row["transfer_fee"]),
        2,
    )
    door_to_door_min = int(row["duration_min"]) + int(row["airport_buffer_min"])
    return {
        **row,
        "total_price": total_price,
        "door_to_door_min": door_to_door_min,
    }


def compute_summary(quotes: list[dict], target_price: float | None) -> dict:
    if not quotes:
        return {
            "count": 0,
            "cheapest": None,
            "fastest": None,
            "max_saving": 0,
            "extra_price": 0,
            "saved_minutes": 0,
            "cost_per_hour": None,
            "alert_triggered": False,
            "alert_hits": [],
            "price_vs_time_note": "",
        }
    cheapest = min(quotes, key=lambda q: (q["total_price"], q["door_to_door_min"]))
    most_expensive = max(quotes, key=lambda q: q["total_price"])
    fastest = min(quotes, key=lambda q: (q["door_to_door_min"], q["total_price"]))
    max_saving = round(most_expensive["total_price"] - cheapest["total_price"], 2)

    extra_price = round(fastest["total_price"] - cheapest["total_price"], 2)
    saved_minutes = cheapest["door_to_door_min"] - fastest["door_to_door_min"]
    cost_per_hour = None
    if len(quotes) == 1:
        note = f"目前仅有「{cheapest['carrier']}」一条报价，估算到手总价 ¥{cheapest['total_price']:.2f}。再录入一条即可比较。"
    elif saved_minutes > 0 and extra_price > 0:
        # Divide in cents with half-up rounding, without rounding the time to hours.
        extra_cents = round(extra_price * 100)
        cost_per_hour = ((extra_cents * 60 + saved_minutes // 2) // saved_minutes) / 100
        note = (
            f"选最快方案「{fastest['carrier']}」比最省方案「{cheapest['carrier']}」"
            f"预计省 {saved_minutes} 分钟，多花 ¥{extra_price:.2f}（约 ¥{cost_per_hour:.2f}/小时）。"
        )
    else:
        note = f"「{cheapest['carrier']}（{cheapest['mode']}）」同时最省、最快，估算到手总价 ¥{cheapest['total_price']:.2f}。"

    alert_hits = []
    if target_price is not None and target_price > 0:
        alert_hits = [q for q in quotes if not q.get("is_sample") and q["total_price"] <= target_price]

    return {
        "count": len(quotes),
        "cheapest": cheapest,
        "fastest": fastest,
        "max_saving": max_saving,
        "extra_price": extra_price,
        "saved_minutes": saved_minutes,
        "cost_per_hour": cost_per_hour,
        "alert_triggered": len(alert_hits) > 0,
        "alert_hits": alert_hits,
        "price_vs_time_note": note,
    }


def sample_quotes(origin: str, destination: str, travel_date: str) -> list[dict]:
    """Build examples in memory for both preview and explicit insertion."""
    now = datetime.now()
    common = dict(origin=origin, destination=destination, travel_date=travel_date, is_sample=1)
    return [
        dict(**common, mode="直飞", carrier="CA1405", source_name="航司官网(示例)", seat_class="经济舱(含20kg行李)",
             base_price=1280, tax_fee=120, baggage_fee=0, transfer_fee=75, duration_min=190, airport_buffer_min=120,
             refund_rule="起飞前4小时退改费20%", official_url="https://www.airchina.com.cn/",
             recorded_at=(now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M")),
        dict(**common, mode="直飞", carrier="3U8882", source_name="携程公开页(示例)", seat_class="特价经济舱(无托运)",
             base_price=1060, tax_fee=120, baggage_fee=160, transfer_fee=75, duration_min=195, airport_buffer_min=120,
             refund_rule="仅限退改签按航司规则", official_url="https://flights.ctrip.com/",
             recorded_at=(now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M")),
        dict(**common, mode="高铁", carrier="G89", source_name="铁路12306(示例)", seat_class="二等座",
             base_price=778.5, tax_fee=0, baggage_fee=0, transfer_fee=25, duration_min=452, airport_buffer_min=40,
             refund_rule="按12306阶梯退改规则", official_url="https://kyfw.12306.cn/otn/leftTicket/init",
             recorded_at=now.strftime("%Y-%m-%d %H:%M")),
        dict(**common, mode="中转", carrier="MU5108+高铁", source_name="空铁联运参考(示例)", seat_class="经济舱+二等座",
             base_price=820, tax_fee=120, baggage_fee=0, transfer_fee=45, duration_min=345, airport_buffer_min=100,
             refund_rule="两段分别按官方规则退改", official_url="https://kyfw.12306.cn/otn/leftTicket/init",
             recorded_at=now.strftime("%Y-%m-%d %H:%M")),
    ]


def load_sample_route(origin: str, destination: str, travel_date: str) -> list[dict]:
    """Insert clearly marked sample rows so users can test UI calculation immediately."""
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO quotes (
                origin, destination, travel_date, mode, carrier, source_name, seat_class,
                base_price, tax_fee, baggage_fee, transfer_fee, duration_min, airport_buffer_min,
                refund_rule, official_url, is_sample, recorded_at
            ) VALUES (
                :origin, :destination, :travel_date, :mode, :carrier, :source_name, :seat_class,
                :base_price, :tax_fee, :baggage_fee, :transfer_fee, :duration_min, :airport_buffer_min,
                :refund_rule, :official_url, :is_sample, :recorded_at
            )
            """,
            sample_quotes(origin, destination, travel_date),
        )
    return query_route_quotes(origin, destination, travel_date)


def query_route_quotes(origin: str, destination: str, travel_date: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM quotes
            WHERE origin = ? AND destination = ? AND travel_date = ?
            ORDER BY recorded_at ASC, id ASC
            """,
            (origin, destination, travel_date),
        ).fetchall()
    return [enrich_quote(dict(r)) for r in rows]


def get_alert(origin: str, destination: str, travel_date: str) -> float | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT target_price FROM alerts WHERE origin = ? AND destination = ? AND travel_date = ?",
            (origin, destination, travel_date),
        ).fetchone()
    return float(row["target_price"]) if row else None


class RadarHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return  # keep console clean

    def _send_json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            html = (STATIC_DIR / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/api/meta":
            self._send_json(
                {
                    "ok": True,
                    "cities": list(CITIES.keys()),
                    "default_date": (date.today() + timedelta(days=25)).isoformat(),
                }
            )
            return

        if path in ("/api/route", "/api/preview"):
            origin = qs.get("origin", ["北京"])[0].strip()
            destination = qs.get("destination", ["成都"])[0].strip()
            travel_date = qs.get("date", [(date.today() + timedelta(days=25)).isoformat()])[0].strip()
            if path == "/api/preview":
                samples = sample_quotes(origin, destination, travel_date)
                quotes = [enrich_quote({**row, "id": -i}) for i, row in enumerate(samples, start=1)]
                target_price = None
            else:
                quotes = query_route_quotes(origin, destination, travel_date)
                target_price = get_alert(origin, destination, travel_date)
            self._send_json(
                {
                    "ok": True,
                    "origin": origin,
                    "destination": destination,
                    "travel_date": travel_date,
                    "target_price": target_price,
                    "official_links": build_official_links(origin, destination, travel_date),
                    "quotes": quotes,
                    "summary": compute_summary(quotes, target_price),
                }
            )
            return

        self._send_json({"ok": False, "error": "not_found"}, status=404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"invalid_json: {exc}"}, status=400)
            return

        if path == "/api/parse":
            text = str(body.get("text", "")).strip()
            self._send_json({"ok": True, "parsed": parse_quick_text(text)})
            return

        if path == "/api/parse_batch":
            text = str(body.get("text", "")).strip()
            self._send_json({"ok": True, "items": parse_batch_text(text)})
            return

        if path == "/api/open_portals":
            origin = str(body.get("origin") or "").strip()
            destination = str(body.get("destination") or "").strip()
            travel_date = str(body.get("travel_date") or "").strip()
            if not origin or not destination or not travel_date:
                self._send_json({"ok": False, "error": "missing_route"}, status=400)
                return
            links = build_official_links(origin, destination, travel_date)
            targets = [lk for lk in links if any(k in lk["name"] for k in ("12306", "携程", "去哪儿", "飞猪"))]
            if not targets:
                targets = links[:4]
            if os.environ.get("CHUNYUN_NO_BROWSER") != "1":
                def _open_tabs(urls: list[str]) -> None:
                    for u in urls:
                        webbrowser.open_new_tab(u)
                        time.sleep(0.18)

                threading.Thread(target=_open_tabs, args=([lk["url"] for lk in targets],), daemon=True).start()
            self._send_json({"ok": True, "count": len(targets), "opened": [lk["name"] for lk in targets]})
            return

        if path == "/api/quotes/batch":
            origin = str(body.get("origin") or "").strip()
            destination = str(body.get("destination") or "").strip()
            travel_date = str(body.get("travel_date") or "").strip()
            items = body.get("items")
            if not origin or not destination or not travel_date or not isinstance(items, list) or not items:
                self._send_json({"ok": False, "error": "invalid_batch_payload"}, status=400)
                return
            recorded_at = datetime.now().strftime("%Y-%m-%d %H:%M")
            ids: list[int] = []
            with get_conn() as conn:
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    mode = str(item.get("mode") or "直飞").strip()
                    carrier = str(item.get("carrier") or "").strip() or ("高铁车次" if mode == "高铁" else "航班待填")
                    base_price = float(item.get("base_price") or 0)
                    duration_min = int(item.get("duration_min") or 0)
                    if base_price <= 0 or duration_min <= 0:
                        continue
                    cur = conn.execute(
                        """
                        INSERT INTO quotes (
                            origin, destination, travel_date, mode, carrier, source_name, seat_class,
                            base_price, tax_fee, baggage_fee, transfer_fee, duration_min, airport_buffer_min,
                            refund_rule, official_url, is_sample, recorded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            origin,
                            destination,
                            travel_date,
                            mode,
                            carrier,
                            str(item.get("source_name") or "").strip() or "待确认",
                            str(item.get("seat_class") or "").strip(),
                            base_price,
                            float(item.get("tax_fee") or 0),
                            float(item.get("baggage_fee") or 0),
                            float(item.get("transfer_fee") or 0),
                            duration_min,
                            int(item.get("airport_buffer_min") or 0),
                            str(item.get("refund_rule") or "以官方退改规则为准").strip(),
                            str(item.get("official_url") or "").strip(),
                            0,
                            recorded_at,
                        ),
                    )
                    ids.append(int(cur.lastrowid))
            if not ids:
                self._send_json({"ok": False, "error": "no_valid_items"}, status=400)
                return
            self._send_json({"ok": True, "count": len(ids), "ids": ids})
            return

        if path == "/api/quotes":
            required = ("origin", "destination", "travel_date", "mode", "carrier", "base_price", "duration_min")
            for k in required:
                if body.get(k) in (None, ""):
                    self._send_json({"ok": False, "error": f"missing_field:{k}"}, status=400)
                    return
            recorded_at = body.get("recorded_at") or datetime.now().strftime("%Y-%m-%d %H:%M")
            with get_conn() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO quotes (
                        origin, destination, travel_date, mode, carrier, source_name, seat_class,
                        base_price, tax_fee, baggage_fee, transfer_fee, duration_min, airport_buffer_min,
                        refund_rule, official_url, is_sample, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(body["origin"]).strip(),
                        str(body["destination"]).strip(),
                        str(body["travel_date"]).strip(),
                        str(body["mode"]).strip(),
                        str(body["carrier"]).strip(),
                        str(body.get("source_name") or "").strip() or "待确认",
                        str(body.get("seat_class") or "").strip(),
                        float(body["base_price"]),
                        float(body.get("tax_fee") or 0),
                        float(body.get("baggage_fee") or 0),
                        float(body.get("transfer_fee") or 0),
                        int(body["duration_min"]),
                        int(body.get("airport_buffer_min") or 0),
                        str(body.get("refund_rule") or "以官方退改规则为准").strip(),
                        str(body.get("official_url") or "").strip(),
                        int(body.get("is_sample") or 0),
                        recorded_at,
                    ),
                )
                qid = cur.lastrowid
            self._send_json({"ok": True, "id": qid})
            return

        if path == "/api/alert":
            origin = str(body.get("origin", "")).strip()
            destination = str(body.get("destination", "")).strip()
            travel_date = str(body.get("travel_date", "")).strip()
            target_price = float(body.get("target_price") or 0)
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO alerts (origin, destination, travel_date, target_price, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(origin, destination, travel_date)
                    DO UPDATE SET target_price = excluded.target_price, updated_at = excluded.updated_at
                    """,
                    (origin, destination, travel_date, target_price, now),
                )
            self._send_json({"ok": True, "target_price": target_price})
            return

        if path == "/api/sample":
            origin = str(body.get("origin", "北京")).strip()
            destination = str(body.get("destination", "成都")).strip()
            travel_date = str(body.get("travel_date", (date.today() + timedelta(days=25)).isoformat())).strip()
            quotes = load_sample_route(origin, destination, travel_date)
            self._send_json({"ok": True, "count": len(quotes)})
            return

        if path == "/api/quotes/delete":
            qid = int(body.get("id") or 0)
            with get_conn() as conn:
                conn.execute("DELETE FROM quotes WHERE id = ?", (qid,))
            self._send_json({"ok": True})
            return

        if path == "/api/quotes/clear_samples":
            origin = str(body.get("origin", "")).strip()
            destination = str(body.get("destination", "")).strip()
            travel_date = str(body.get("travel_date", "")).strip()
            with get_conn() as conn:
                conn.execute(
                    "DELETE FROM quotes WHERE origin = ? AND destination = ? AND travel_date = ? AND is_sample = 1",
                    (origin, destination, travel_date),
                )
            self._send_json({"ok": True})
            return

        self._send_json({"ok": False, "error": "not_found"}, status=404)


def run_server(open_browser: bool = True) -> None:
    init_db()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), RadarHandler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"春运回家比价助手已启动：{url}")
    if open_browser and os.environ.get("CHUNYUN_NO_BROWSER") != "1":
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server(open_browser="--no-browser" not in sys.argv)
