import tempfile
from io import BytesIO
from urllib.parse import urlencode
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import accounts
import stock_web as web
import trader
import trader_kr


class JournalTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).parent))
        self.enterContext(patch.object(accounts, "HISTORY", Path(folder) / "trades.jsonl"))
        self.enterContext(patch.object(web, "NOTE_DB", Path(folder) / "notes.sqlite3"))

    def post(self, key, note, token=None, signed_in=True):
        data = urlencode(dict(trade=key, note=note, token=token or web.NOTE_TOKEN)).encode()
        handler = web.handler_for("live", {})
        req = handler.__new__(handler)
        req.path = web.JOURNAL_PATH + "?acct=1&market=USD"
        req.headers = {"Content-Length": str(len(data))}
        req.client_address = ("127.0.0.1", 0)
        req.rfile = BytesIO(data)
        req.host_ok, req.redirect, req.send_error = Mock(return_value=True), Mock(), Mock()
        with patch.object(web.webauth, "identity_enabled", return_value=True), patch.object(
                web.webauth, "check_identity", return_value=("local" if signed_in else None, None)), patch.object(
                web.webauth, "password_mode", return_value=False):
            req.do_POST()
        return req

    def test_opinion_lifecycle(self):
        for key in ("1", "2"):
            trader.log_trade(key, "buy", "QLD", "QLD", 2, 41, 29, "주문 접수 123", False)
        original = accounts.HISTORY.read_bytes()
        rows = accounts.read_trades()
        key = web.trade_id(rows[1])
        req = self.post(key, "첫 매수\r\n<확인>")
        req.redirect.assert_called_once_with(f"{web.JOURNAL_PATH}?acct=1&market=USD&saved={key}#order-{key}")
        self.assertIn("첫 매수\n&lt;확인&gt;", web.render_journal(rows, {}))
        self.assertNotIn("첫 매수", web.render_journal(rows, {"acct": ["2"]}))
        self.post(key, "수정")
        self.assertEqual(web.read_notes(), {key: "수정"})
        self.post(key, "")
        self.assertEqual(web.read_notes(), {})
        self.assertEqual(accounts.HISTORY.read_bytes(), original)

    def test_note_validation(self):
        trader.log_trade("1", "buy", "QLD", "QLD", 2, 41, 29, "주문 접수 123", False)
        key = web.trade_id(accounts.read_trades()[0])
        self.post(key, "test", signed_in=False).send_error.assert_called_once_with(403)
        self.post(key, "test", token="wrong").send_error.assert_called_once_with(403)
        self.post("missing", "test").send_error.assert_called_once_with(404)
        self.post(key, "가" * 2001).send_error.assert_called_once_with(400)
        self.assertFalse(web.NOTE_DB.exists())

    def test_auto_record_and_filters(self):
        trader.log_trade("1", "buy", "QLD", "QLD", 2, 41.25, 29.1, "주문 접수 123", False,
                         signal="QQQ", previous_rsi=31.2, stages="30", budget_ratio=.3)
        trader_kr.log_trade("2", "sell", "122630", "레버리지", 3, 15000, 68.2, "주문 접수 456", False,
                            signal="QQQ", signal_day="2026-12-17", arm=80, trigger=70)
        rows = accounts.read_trades()
        self.assertEqual(len(rows), 2)
        html = web.render_journal(rows, {})
        for expected in ("$82.50", "45,000원", "QQQ RSI 31.2 → 29.1", "30% 배분",
                         "2026-12-17 미국장 판단", "68.2", "주문 접수 456"):
            self.assertIn(expected, html)
        for query in ({"market": ["USD"]}, {"acct": ["1"]}, {"side": ["buy"]}):
            filtered = web.render_journal(rows, query)
            self.assertIn("QLD", filtered)
            self.assertNotIn("122630", filtered)
        self.assertEqual(accounts.read_trades(), rows)

    def test_skip_and_uncertain(self):
        for module in (trader, trader_kr):
            for dry, status in [(True, "dry-run"), (False, "오늘 이미 처리됨")]:
                module.log_trade("1", "buy", "TEST", "TEST", 1, 1, 20, status, dry)
        self.assertEqual(accounts.read_trades(), [])
        trader.log_trade("1", "sell", "TEST", "<script>", 2, 5, 67, "접수 확인 필요", False)
        html = web.render_journal(accounts.read_trades(), {})
        self.assertIn("매도 접수 · 0건", html)
        self.assertIn("$0.00", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("접수 확인 필요", html)

    def test_old_records(self):
        row = dict(time="2026-01-01 09:30:00", account="1", side="sell", qty=1, price=2300,
                   symbol="122630", ok=True, rsi=0)
        second = dict(row, time="2026-02-01 09:30:00", symbol="305050")
        html = web.render_journal([row, second], {"month": ["2026-01"]})
        self.assertIn("RSI 기록 없음", html)
        self.assertIn("2,300원", html)
        self.assertNotIn("305050", html)

    def test_journal_route(self):
        req = Mock(path=web.JOURNAL_PATH, client_address=("127.0.0.1", 0))
        req.cookies.return_value = {}
        with patch.object(web.webauth, "identity_enabled", return_value=True), patch.object(
                web.webauth, "check_identity", return_value=("test", None)):
            web.handler_for("live", {}).do_GET(req)
        code, html = req.respond.call_args.args
        self.assertEqual(code, 200)
        self.assertIn("표시할 주문이 없습니다", html)
