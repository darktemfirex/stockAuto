import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import stock_web as web


class MobileTests(unittest.TestCase):
    def request(self, path, method="GET", body=None, who="user", origin=web.MOBILE_ORIGIN):
        handler = web.handler_for("demo", {})
        req = handler.__new__(handler)
        req.command = method
        req.path = web.MOBILE_ROOT + path
        data = json.dumps(body).encode()
        req.rfile, req.wfile = BytesIO(data), BytesIO()
        req.headers = {"Origin": origin, "X-StockAuto": "1", "Content-Type": "application/json",
                       "Content-Length": str(len(data)), "Host": "127.0.0.1:18765"}
        req.server = Mock(server_port=18765)
        req.client_address = ("127.0.0.1", 0)
        req.send_response, req.send_header, req.end_headers = Mock(), Mock(), Mock()
        req.send_error = req.send_response
        with patch.object(web.webauth, "check_identity", return_value=(who, None)), patch.object(
                web.webauth, "allowed_emails", return_value={"user"}):
            getattr(req, "do_" + method)()
        status = req.send_response.call_args.args[0]
        if status in (200, 204):
            req.send_header.assert_any_call("Access-Control-Allow-Origin", web.MOBILE_ORIGIN)
        if status == 200:
            req.send_header.assert_any_call("Cache-Control", "no-store")
        return status, json.loads(req.wfile.getvalue() or b"{}")

    def test_access(self):
        self.assertEqual(self.request("info", "OPTIONS")[0], 204)
        for who in (None, "local", "another"):
            self.assertEqual(self.request("info", who=who)[0], 403)
        for method in ("GET", "POST", "OPTIONS"):
            self.assertEqual(self.request("note", method, origin="https://other.invalid")[0], 403)
        self.assertEqual(self.request("order", "POST")[0], 400)
        self.assertEqual(self.request("info")[0], 200)

    def test_balance_and_rules(self):
        status, data = self.request("balance?acct=all")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 18700000)
        self.assertNotIn("phs_pr", json.dumps(data))
        self.assertEqual(self.request("balance?acct=unknown")[0], 400)
        self.assertEqual(self.request("rules")[1]["us"], web.mobile_rules()["us"])

    def test_journal(self):
        row = dict(time="2026-01-01 09:30:00", account="1", side="sell", qty=1,
                   price=2300, symbol="122630", ok=True, rsi=0, private_field="secret")
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder, patch.object(
                web, "NOTE_DB", Path(folder)/"notes.sqlite3"), patch.object(web, "read_trades", return_value=[row]):
            entry = self.request("journal")[1][0]
            self.assertNotIn("private_field", entry)
            form = dict(id=entry["id"], note="기록")
            self.assertEqual(self.request("note", "POST", form, who=None)[0], 403)
            self.assertEqual(self.request("note", "POST", form)[0], 200)
            self.assertEqual(self.request("journal")[1][0]["note"], "기록")
            self.assertEqual(self.request("note", "POST", dict(form, note=""))[0], 200)
            self.assertEqual(web.read_notes(), {})
