#!/usr/bin/env python3
"""Self-check for ChunyunRadar: logic, persistence, HTTP API, and compliance word scan."""

import json
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

import app

BANNED_WORDS = [
    "抢票神器", "代抢", "加速包", "绕过12306", "外挂", "自动抢票",
    "验证码绕过", "代理IP", "候补插队", "保底低价", "全网最低",
    "自动下单", "自动支付", "黄牛", "内部票", "bug价", "薅羊毛",
]


class RadarTests(unittest.TestCase):
    def test_parse_and_summary(self):
        parsed = app.parse_quick_text("CA1405 直飞 1280元 税费120 行李0 3小时10分 国航")
        self.assertEqual(parsed["mode"], "直飞")
        self.assertEqual(parsed["carrier"], "CA1405")
        self.assertEqual(parsed["base_price"], 1280.0)
        self.assertEqual(parsed["tax_fee"], 120.0)
        self.assertEqual(parsed["duration_min"], 190)
        self.assertEqual(parsed["source_name"], "国航")

        q1 = app.enrich_quote({**parsed, "id": 1, "transfer_fee": 75})
        q2 = app.enrich_quote({
            "id": 2, "mode": "高铁", "carrier": "G89", "source_name": "12306",
            "base_price": 778.5, "tax_fee": 0, "baggage_fee": 0, "transfer_fee": 25,
            "duration_min": 452, "airport_buffer_min": 40,
        })
        summary = app.compute_summary([q1, q2], target_price=850)
        self.assertEqual(summary["cheapest"]["carrier"], "G89")
        self.assertEqual(summary["fastest"]["carrier"], "CA1405")
        self.assertTrue(summary["alert_triggered"])
        self.assertEqual(summary["max_saving"], 671.5)

    def test_summary_without_a_tradeoff(self):
        q = dict(id=1, carrier="G89", mode="高铁", total_price=803.5, door_to_door_min=492)
        slower = dict(q, id=2, carrier="G90", total_price=910, door_to_door_min=505)
        for rows in ([], [q], [q, slower]):
            with self.subTest(count=len(rows)):
                summary = app.compute_summary(rows, None)
                self.assertEqual(summary["extra_price"], 0)
                self.assertEqual(summary["saved_minutes"], 0)
                self.assertIsNone(summary["cost_per_hour"])
                note = summary["price_vs_time_note"]
                if not rows:
                    self.assertEqual(note, "")
                elif len(rows) == 1:
                    self.assertIn("一条报价", note)
                    self.assertNotIn("最省", note)
                else:
                    self.assertIn("同时最省、最快", note)
                    self.assertIn("¥803.50", note)

    def test_summary_rounds_half_up_after_time_conversion(self):
        base = dict(id=1, carrier="G89", mode="高铁", total_price=800, door_to_door_min=492)
        quicker = dict(base, id=2, carrier="G90", total_price=800.05, door_to_door_min=468)
        pricier = dict(base, id=3, carrier="G91", total_price=950)
        summary = app.compute_summary([base, quicker, pricier], None)
        self.assertEqual(summary["max_saving"], 150)
        self.assertEqual(summary["extra_price"], 0.05)
        self.assertEqual(summary["saved_minutes"], 24)
        self.assertEqual(summary["cost_per_hour"], 0.13)

    def test_parse_codes_and_modes(self):
        cases = [
            ("直飞3U8882票价1060元 携程", "3U8882", "直飞", 1060, "携程"),
            ("铁路12306G89二等座 778.5元", "G89", "高铁", 778.5, "12306"),
            ("G89 778.5", "G89", "高铁", 778.5, "待确认"),
            ("MU5108+高铁 空铁联运 820元", "MU5108", "中转", 820, "待确认"),
            ("高铁G89中转 12306 980", "G89", "中转", 980, "12306"),
            ("国航CA1405 12306元", "CA1405", "直飞", 12306, "国航"),
        ]
        for raw, carrier, mode, price, source in cases:
            with self.subTest(raw=raw):
                quote = app.parse_quick_text(raw)
                self.assertEqual(quote["carrier"], carrier)
                self.assertEqual(quote["mode"], mode)
                self.assertEqual(quote["base_price"], price)
                self.assertEqual(quote["source_name"], source)

    def test_parse_formatted_fare(self):
        self.assertEqual(app.parse_quick_text("12306,G89,778.5元")["base_price"], 778.5)
        quote = app.parse_quick_text("CA1405 国航 ¥1,280.50 税费120元 接驳75元 3小时10分")
        self.assertEqual(quote["base_price"], 1280.50)
        self.assertEqual(app.enrich_quote(quote)["total_price"], 1475.50)
        self.assertEqual(app.enrich_quote(quote)["door_to_door_min"], 310)

    def test_parse_fare_separately_from_fees(self):
        self.assertEqual(app.parse_quick_text("12306 G89 接驳25元")["base_price"], 0)
        quote = app.parse_quick_text("3U8882 税费：￥120元 行李费160元 接驳75元 3小时15分")
        self.assertEqual(quote["base_price"], 0)
        self.assertEqual(quote["tax_fee"], 120)
        self.assertEqual(quote["baggage_fee"], 160)
        self.assertEqual(quote["transfer_fee"], 75)
        quote = app.parse_quick_text("CA1405 机建50元 燃油70元 托运20kg 1280元")
        self.assertEqual(quote["base_price"], 1280)
        self.assertEqual(quote["tax_fee"], 120)
        self.assertEqual(quote["baggage_fee"], 0)

    def test_compliance_words(self):
        html = (app.STATIC_DIR / "index.html").read_text(encoding="utf-8")
        clean_html = html.replace("不提供抢票、代抢、加速、锁票、自动下单或支付服务", "")
        for word in BANNED_WORDS:
            self.assertNotIn(word, clean_html, f"Found banned word in index.html: {word}")


class RadarHttpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = patch.multiple(app, DATA_DIR=Path(tmp.name), DB_PATH=Path(tmp.name) / "test.db")
        paths.start()
        self.addCleanup(paths.stop)
        app.init_db()

        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.RadarHandler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.route = dict(origin="北京", destination="成都", travel_date="2027-01-25")
        self.query = "?" + urllib.parse.urlencode({
            "origin": self.route["origin"], "destination": self.route["destination"],
            "date": self.route["travel_date"],
        })

    def api(self, path, body=None):
        req = urllib.request.Request(self.base + "/api/" + path)
        if body is not None:
            req.data = json.dumps(body).encode()
            req.add_header("Content-Type", "application/json")
        with self.opener.open(req, timeout=5) as response:
            data = json.load(response)
        self.assertTrue(data["ok"])
        return data

    def test_http_api(self):
        self.assertIn("北京", self.api("meta")["cities"])
        self.assertEqual(self.api("sample", self.route)["count"], 4)
        result = self.api("route" + self.query)
        self.assertEqual(len(result["quotes"]), 4)
        self.assertEqual(result["summary"]["cheapest"]["mode"], "高铁")

    def test_preview_is_read_only(self):
        self.api("alert", {**self.route, "target_price": 900})
        before = self.api("route" + self.query)
        preview = self.api("preview" + self.query)
        self.assertEqual(self.api("route" + self.query), before)
        self.assertIsNone(preview["target_price"])
        self.assertEqual(preview["official_links"], before["official_links"])
        self.assertEqual(len(preview["quotes"]), 4)
        self.assertEqual({q["id"] for q in preview["quotes"]}, {-1, -2, -3, -4})
        self.assertTrue(all(q["is_sample"] == 1 for q in preview["quotes"]))
        self.assertEqual(preview["summary"]["cheapest"]["total_price"], 803.5)
        self.assertEqual(preview["summary"]["fastest"]["door_to_door_min"], 310)
        self.assertEqual(preview["summary"]["extra_price"], 671.5)
        self.assertEqual(preview["summary"]["saved_minutes"], 182)
        self.assertEqual(preview["summary"]["cost_per_hour"], 221.37)
        self.assertIn("¥671.50", preview["summary"]["price_vs_time_note"])
        self.assertIn("¥221.37/小时", preview["summary"]["price_vs_time_note"])

    def test_alert_excludes_samples_and_tracks_saved_quotes(self):
        self.api("sample", self.route)
        self.api("alert", {**self.route, "target_price": 1500})
        self.assertFalse(self.api("route" + self.query)["summary"]["alert_triggered"])
        parsed = self.api("parse", {"text": "CA1405 直飞 1280元 税费120 行李0 3小时10分 国航"})["parsed"]
        qid = self.api("quotes", {**self.route, **parsed})["id"]
        summary = self.api("route" + self.query)["summary"]
        self.assertTrue(summary["alert_triggered"])
        self.assertEqual([q["id"] for q in summary["alert_hits"]], [qid])
        self.api("quotes/clear_samples", self.route)
        self.assertEqual([q["id"] for q in self.api("route" + self.query)["quotes"]], [qid])
        self.api("quotes/delete", {"id": qid})
        self.assertEqual(self.api("route" + self.query)["quotes"], [])

    def test_batch_parse_and_import(self):
        blob = "\n".join(
            [
                "出发时间  票价  排序",
                "G89 高铁 二等座 778元 7小时38分 12306",
                "CA1405",
                "直飞 3小时10分 国航",
                "¥1280 税费120 行李0",
            ]
        )
        parsed = self.api("parse_batch", {"text": blob})
        self.assertTrue(parsed["ok"])
        self.assertEqual(len(parsed["items"]), 2)
        carriers = {item["carrier"] for item in parsed["items"]}
        self.assertEqual(carriers, {"G89", "CA1405"})
        saved = self.api("quotes/batch", {**self.route, "items": parsed["items"]})
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["count"], 2)
        route_data = self.api("route" + self.query)
        self.assertEqual(len(route_data["quotes"]), 2)

    def test_open_portals_endpoint(self):
        import os

        prev = os.environ.get("CHUNYUN_NO_BROWSER")
        os.environ["CHUNYUN_NO_BROWSER"] = "1"
        try:
            res = self.api("open_portals", self.route)
            self.assertTrue(res["ok"])
            self.assertEqual(res["count"], 4)
        finally:
            if prev is None:
                os.environ.pop("CHUNYUN_NO_BROWSER", None)
            else:
                os.environ["CHUNYUN_NO_BROWSER"] = prev


if __name__ == "__main__":
    if not unittest.main(exit=False).result.wasSuccessful():
        raise SystemExit(1)
    print("ALL_CHECKS_PASSED")
