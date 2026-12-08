#!/usr/bin/env python3
"""从网页使用的 HTTP 接口做端到端自测：

- 校验首页 HTML、静态 JS/CSS、健康检查与样例接口；
- 载入回绕样例 -> 首排建议 101；
- 手工发布 3 并模拟 s3 漏收 -> 验证 s1 换区 / s2 回绕拒收 / s3 漏收；
- 按续排发布 101 -> 全部返回主站地址，统计两类操作次数；
- 无解样例 -> 指出仍返回旧地址的从站且保留应答；
- 非法回绕号与额度错误返回 400。

用法：
    python3 scripts/selftest_web.py                 # 自动在 127.0.0.1:8000 起 WSGI 服务
    python3 scripts/selftest_web.py --port 8011
    python3 scripts/selftest_web.py --base-url http://127.0.0.1:8000   # 对接 gunicorn/compose
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from wsgiref.simple_server import make_server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dnsdrill.presets import WRAP_PRESET, NO_SOLUTION_PRESET  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append((name, bool(ok), detail))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))
    return ok


class Client:
    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")

    def request(self, method: str, path: str, body=None, expect_status=None):
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            status = exc.code
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw
        if expect_status is not None:
            assert status == expect_status, f"{method} {path} 期望 {expect_status}，实际 {status}：{raw[:300]}"
        return status, parsed


def wait_ready(client: Client, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            status, data = client.request("GET", "/api/health")
            if status == 200 and isinstance(data, dict) and data.get("ok"):
                return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.2)
    raise RuntimeError(f"服务未就绪：{last}")


def run_suite(client: Client) -> int:
    print("\n=== 1. 页面与静态资源 ===")
    status, html = client.request("GET", "/")
    check("GET / 返回 200 且为演练页", status == 200 and isinstance(html, str) and "修复演练台" in html,
          f"status={status}, bytes={len(html) if isinstance(html, str) else 0}")

    status, js = client.request("GET", "/static/app.js")
    check("GET /static/app.js 包含回绕计算", status == 200 and isinstance(js, str) and "wrapDelta" in js)

    status, css = client.request("GET", "/static/styles.css")
    check("GET /static/styles.css 可访问", status == 200 and isinstance(css, str) and "station-table" in css)

    status, health = client.request("GET", "/api/health")
    check("健康检查 /api/health", status == 200 and health.get("ok") is True, json.dumps(health, ensure_ascii=False))

    status, preset = client.request("GET", "/api/presets/wrap")
    check("回绕样例接口数据正确", status == 200 and preset["primary"]["serial"] == 4294967290
          and len(preset["slaves"]) == 3)

    print("\n=== 2. 回绕样例：创建会话与首排 ===")
    status, state = client.request("POST", "/api/sessions", WRAP_PRESET, expect_status=201)
    sid = state["session_id"]
    check("创建回绕演练会话 201", status == 201 and bool(sid), f"sid={sid}")
    plan0 = state["plan"]
    check("首排为一轮发布、建议新号 101、覆盖 s1/s2/s3",
          plan0["feasible"] and len(plan0["steps"]) == 1
          and plan0["steps"][0]["op"] == "publish" and plan0["steps"][0]["serial"] == 101
          and set(plan0["steps"][0]["covers"]) == {"s1", "s2", "s3"},
          f"plan={json.dumps(plan0.get('steps'), ensure_ascii=False)[:220]}")

    print("\n=== 3. 手工发布 3 并模拟 s3 漏收 ===")
    status, state = client.request("POST", f"/api/sessions/{sid}/publish",
                                   {"serial": 3, "misses": ["s3"]}, expect_status=200)
    results = {r["id"]: r for r in state["history"][-1]["data"]["results"]}
    check("主站序列号 4294967290 -> 3（回绕 Δ=9 合法）",
          state["primary"]["serial"] == 3
          and state["history"][-1]["data"]["delta_primary"] == 9)
    check("s1(serial 4294967293) 对 3 的 Δ=6 接收换区",
          results["s1"]["reason"] == "accepted" and results["s1"]["delta"] == 6
          and state["slaves"][0]["answer"] == "10.10.8.8"
          and state["slaves"][0]["serial"] == 3,
          f"s1={results['s1']['reason']} Δ={results['s1']['delta']}")
    check("s2(serial 100) 对 3 的 Δ=4294967199 回绕拒收、保留旧应答",
          results["s2"]["reason"] == "serial-window-reject" and results["s2"]["delta"] == 4294967199
          and state["slaves"][1]["answer"] == "10.0.0.66" and state["slaves"][1]["serial"] == 100)
    check("s3 模拟漏收、保持 serial=4294967295 与旧应答",
          results["s3"]["reason"] == "missed-notify" and results["s3"]["received"] is False
          and state["slaves"][2]["answer"] == "10.0.0.66" and state["slaves"][2]["serial"] == 4294967295)
    check("已用发布 1 轮；剩余额度 1 发布 / 1 重拉",
          state["used"] == {"publishes": 1, "repulls": 0}
          and state["plan"]["remaining"] == {"publishes": 1, "repulls": 1})

    print("\n=== 4. 按实况续排并执行 101 收尾 ===")
    next_step = state["plan"]["steps"][0]
    check("续排推荐发布 101 覆盖 s2/s3",
          next_step["op"] == "publish" and next_step["serial"] == 101
          and set(next_step["covers"]) == {"s2", "s3"},
          f"step={json.dumps(next_step, ensure_ascii=False)[:240]}")
    status, final = client.request("POST", f"/api/sessions/{sid}/publish",
                                   {"serial": 101}, expect_status=200)
    check("第二轮发布后目标达成", final["plan"]["goal_met"] is True)
    check("三台从站序列号均为 101、应答均为主站地址 10.10.8.8",
          all(s["serial"] == 101 and s["answer"] == "10.10.8.8" for s in final["slaves"]),
          json.dumps([(s["id"], s["serial"], s["answer"]) for s in final["slaves"]], ensure_ascii=False))
    check("两类操作计数：普通发布 2/2 轮、整区重拉 0/1 次",
          final["used"] == {"publishes": 2, "repulls": 0}
          and final["quota"] == {"max_publishes": 2, "max_repulls": 1})

    print("\n=== 5. 无解样例：指出旧地址从站并保留应答 ===")
    status, ns = client.request("POST", "/api/sessions", NO_SOLUTION_PRESET, expect_status=201)
    nsid = ns["session_id"]
    check("无解样例初始即判定不可行", ns["plan"]["feasible"] is False and ns["plan"]["goal_met"] is False)
    stuck = ns["plan"]["stuck_slaves"]
    check("指出仍返回旧地址的从站 s1（172.16.0.99, serial 2147483648）",
          len(stuck) == 1 and stuck[0]["id"] == "s1" and stuck[0]["answer"] == "172.16.0.99"
          and stuck[0]["serial"] == 2147483648)
    status, ns2 = client.request("POST", f"/api/sessions/{nsid}/publish",
                                 {"serial": 1}, expect_status=200)
    check("发布 1 后冲突从站仍拒收且应答保留",
          ns2["slaves"][0]["answer"] == "172.16.0.99" and ns2["slaves"][0]["serial"] == 2147483648
          and ns2["plan"]["feasible"] is False
          and ns2["plan"]["remaining"] == {"publishes": 0, "repulls": 0})

    print("\n=== 6. 错误处理 ===")
    # 用全新的无解样例会话（第 5 步那个会话的发布额度已用掉）
    status, err_session = client.request("POST", "/api/sessions", NO_SOLUTION_PRESET, expect_status=201)
    fresh_nsid = err_session["session_id"]
    status, err = client.request("POST", f"/api/sessions/{fresh_nsid}/publish",
                                 {"serial": 2147483648}, expect_status=400)
    check("主站 0 -> 2^31（Δ=2^31）被回绕窗口拒绝",
          err.get("code") == "serial_window_rejected" and "回绕" in err.get("error", ""),
          err.get("error", "")[:120])
    status, err = client.request("GET", "/api/sessions/does-not-exist")
    check("未知会话返回 404 JSON", status == 404 and err.get("code") == "not_found")
    bad_cfg = json.loads(json.dumps(WRAP_PRESET))
    bad_cfg["target_answer"] = "999.1.1.1"
    status, err = client.request("POST", "/api/sessions", bad_cfg, expect_status=400)
    check("非法 IPv4 配置返回 400", status == 400 and "IPv4" in err.get("error", ""))

    failed = [c for c in CHECKS if not c[1]]
    print(f"\n=== 自测汇总：{len(CHECKS) - len(failed)}/{len(CHECKS)} 项通过 ===")
    if failed:
        print("失败项：")
        for name, _, detail in failed:
            print(f"  - {name} {detail}")
        return 1
    print("SELFTEST OK：回绕校验、漏收续排、无解保留与网页接口链路全部符合预期。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="DNS 修复演练网页端到端自测")
    parser.add_argument("--base-url", help="已运行服务的地址，例如 http://127.0.0.1:8000")
    parser.add_argument("--port", type=int, default=8000, help="自建 WSGI 服务端口（默认 8000）")
    args = parser.parse_args()

    server = None
    if args.base_url:
        client = Client(args.base_url)
        wait_ready(client)
    else:
        from dnsdrill.web import create_app
        app = create_app()
        server = make_server("127.0.0.1", args.port, app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = Client(f"http://127.0.0.1:{args.port}")
        wait_ready(client)
        print(f"已在 http://127.0.0.1:{args.port} 启动临时 WSGI 服务用于自测")

    try:
        return run_suite(client)
    finally:
        if server is not None:
            server.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
