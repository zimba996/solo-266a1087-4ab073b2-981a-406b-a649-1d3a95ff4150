"""Flask 路由/API 测试：验证页面、静态资源与网页 JS 使用的同一套接口。"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dnsdrill.web import create_app
from dnsdrill.presets import WRAP_PRESET, NO_SOLUTION_PRESET, DEFAULT_CONFIG


class WebApiTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()

    def test_page_and_static_assets(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("DNS 主站恢复", html)
        self.assertIn("回绕", html)

        js = self.client.get("/static/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("wrapDelta", js.get_data(as_text=True))

        css = self.client.get("/static/styles.css")
        self.assertEqual(css.status_code, 200)

        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.get_json()["ok"])

        preset = self.client.get("/api/presets/wrap")
        self.assertEqual(preset.status_code, 200)
        self.assertEqual(preset.get_json()["primary"]["serial"], 4294967290)

    def test_full_wrap_flow_over_http_like_the_page(self):
        created = self.client.post("/api/sessions", json=WRAP_PRESET)
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        sid = created.get_json()["session_id"]

        state = self.client.get(f"/api/sessions/{sid}").get_json()
        self.assertEqual(state["plan"]["steps"][0]["serial"], 101)

        # 第一步：手工发 3，模拟 s3 漏收
        r1 = self.client.post(f"/api/sessions/{sid}/publish",
                              json={"serial": 3, "misses": ["s3"]})
        self.assertEqual(r1.status_code, 200, r1.get_data(as_text=True))
        s1 = r1.get_json()
        results = {x["id"]: x for x in s1["history"][-1]["data"]["results"]}
        self.assertEqual(results["s1"]["reason"], "accepted")
        self.assertEqual(results["s2"]["reason"], "serial-window-reject")
        self.assertEqual(results["s3"]["reason"], "missed-notify")
        self.assertEqual(s1["plan"]["steps"][0]["serial"], 101)
        self.assertEqual(set(s1["plan"]["steps"][0]["covers"]), {"s2", "s3"})

        # 第二步：续排的 101，全送达 -> 完成
        r2 = self.client.post(f"/api/sessions/{sid}/publish", json={"serial": 101})
        self.assertEqual(r2.status_code, 200, r2.get_data(as_text=True))
        final = r2.get_json()
        self.assertTrue(final["plan"]["goal_met"])
        self.assertEqual(final["used"], {"publishes": 2, "repulls": 0})
        self.assertTrue(all(s["answer"] == "10.10.8.8" for s in final["slaves"]))

    def test_no_solution_session_reports_stuck_and_keeps_answers(self):
        created = self.client.post("/api/sessions", json=NO_SOLUTION_PRESET)
        sid = created.get_json()["session_id"]
        plan = created.get_json()["plan"]
        self.assertFalse(plan["feasible"])
        self.assertEqual(plan["stuck_slaves"][0]["id"], "s1")

        r = self.client.post(f"/api/sessions/{sid}/publish", json={"serial": 1})
        self.assertEqual(r.status_code, 200)
        state = r.get_json()
        self.assertEqual(state["slaves"][0]["answer"], "172.16.0.99")
        self.assertFalse(state["plan"]["feasible"])

    def test_bad_serial_and_quota_errors(self):
        created = self.client.post("/api/sessions", json=NO_SOLUTION_PRESET)
        sid = created.get_json()["session_id"]
        # 主站 0 -> 2^31 非法（Δ=2^31 超出窗口）
        bad = self.client.post(f"/api/sessions/{sid}/publish", json={"serial": 2147483648})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.get_json()["code"], "serial_window_rejected")

        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        cfg["quota"] = {"max_publishes": 0, "max_repulls": 1}
        s2 = self.client.post("/api/sessions", json=cfg).get_json()["session_id"]
        q = self.client.post(f"/api/sessions/{s2}/publish", json={"serial": 2026120901})
        self.assertEqual(q.status_code, 400)
        self.assertEqual(q.get_json()["code"], "quota_exhausted")

        rep = self.client.post(f"/api/sessions/{s2}/repull", json={"slave_id": "s1"})
        self.assertEqual(rep.status_code, 200)  # 重拉额度还有 1 次

    def test_unknown_session_404(self):
        self.assertEqual(self.client.get("/api/sessions/nope").status_code, 404)
        r = self.client.post("/api/sessions/nope/publish", json={"serial": 1})
        self.assertEqual(r.status_code, 404)

    def test_invalid_config_400(self):
        bad = dict(WRAP_PRESET)
        bad["target_answer"] = "256.1.1.1"
        r = self.client.post("/api/sessions", json=bad)
        self.assertEqual(r.status_code, 400)
        self.assertIn("IPv4", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
