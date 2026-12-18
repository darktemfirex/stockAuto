import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

import stock_auto as api


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=api.ROOT)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(api, "ROOT", Path(tmp.name)))
        self.enterContext(patch.object(api, "RATE_DB", api.ROOT / "rate.sqlite3"))
        self.enterContext(patch.object(api.Namuh, "_shared", {"token": "old", "expires": 0}))
        self.send = self.enterContext(patch.object(api, "_post_once"))

    def test_no_order_retry(self):
        with patch.object(api, "wait_for_slot"), patch.object(api.Namuh, "auth") as auth:
            for market, sides in (("gb", ("buy", "sell")), ("kr", ("cashBuy", "cashSell"))):
                for side in sides:
                    for code in ("IGW42903", "IGW40043"):
                        self.send.reset_mock()
                        self.send.side_effect = RuntimeError("API HTTP 403 " + code)
                        with self.assertRaisesRegex(RuntimeError, code):
                            api.post(f"{api.LIVE}/{market}stock/order/v1/{side}", token="old")
                        self.send.assert_called_once()
            auth.assert_not_called()

    def test_retry_limit_and_log(self):
        self.send.side_effect = RuntimeError("API HTTP 403 IGW42903")
        with patch.object(api, "wait_for_slot"), patch.object(api.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "IGW42903"):
                api.post(api.LIVE + "/oauth2/token?appsecretkey=private", form=True)
            self.assertEqual(sleep.call_args_list, [call(2), call(4), call(8)])
            self.assertEqual(self.send.call_count, 4)
        log = (api.ROOT / "logs/nh_api.log").read_text()
        self.assertIn("/oauth2/token API HTTP 403 IGW42903", log)
        self.assertNotIn("private", log)

    def test_query_recovers(self):
        self.send.side_effect = [({"rsp_cd": "IGW42903"}, {}), ({"value": 1}, {"page": 2})]
        with patch.object(api, "wait_for_slot"), patch.object(api.time, "sleep") as sleep:
            result = api.post(api.LIVE + "/gbstock/quote/v1/current", include_headers=True)
            self.assertEqual(result, ({"value": 1}, {"page": 2}))
            sleep.assert_called_once_with(2)

    def test_shared_spacing(self):
        with (patch.object(api.time, "monotonic", side_effect=[10, 10.25, 11]),
              patch.object(api.time, "sleep") as sleep):
            api.wait_for_slot()
            api.wait_for_slot()
            sleep.assert_called_once_with(0.75)
