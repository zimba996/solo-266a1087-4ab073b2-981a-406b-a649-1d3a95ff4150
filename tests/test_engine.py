"""dnsdrill.engine 的单元测试：回绕规则、操作语义、续排与无解。

运行：
    PYTHONPATH=/workspace python3 -m unittest discover -s tests -v
"""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dnsdrill import engine
from dnsdrill.presets import WRAP_PRESET, NO_SOLUTION_PRESET, DEFAULT_CONFIG

MOD = engine.MOD
H = engine.MAX_FORWARD


class WrapMathTests(unittest.TestCase):
    def test_basic_wrap_across_zero(self):
        # 4294967290 (=2^32-6) -> 5：回绕前进 11
        self.assertEqual(engine.wrap_delta(4294967290, 5), 11)
        self.assertTrue(engine.is_forward_advance(4294967290, 5))

    def test_boundary_window(self):
        # Δ = 2^31-1 合法（最大前进量）
        self.assertTrue(engine.is_forward_advance(0, H))
        # Δ = 2^31 是“半个环”，非法
        self.assertFalse(engine.is_forward_advance(0, 1 << 31))
        # Δ = 2^31+1 非法
        self.assertFalse(engine.is_forward_advance(0, (1 << 31) + 1))
        # 相同序列号 Δ=0 不算前进
        self.assertFalse(engine.is_forward_advance(12345, 12345))
        # 2^31-1 -> 2^31 的 Δ=1，合法（容易误判的边界）
        self.assertEqual(engine.wrap_delta(H, 1 << 31), 1)
        self.assertTrue(engine.is_forward_advance(H, 1 << 31))
        # 2^31-1 -> 0 的 Δ=2^31+1，非法
        self.assertFalse(engine.is_forward_advance(H, 0))

    def test_small_mod_parameterization(self):
        # 小模数下窗口为 mod//2-1，供穷举测试使用
        self.assertTrue(engine.is_forward_advance(14, 5, mod=16))   # Δ=7 = 16//2-1
        self.assertFalse(engine.is_forward_advance(0, 8, mod=16))  # Δ=8 半环
        self.assertTrue(engine.is_forward_advance(15, 0, mod=16))   # Δ=1


class SerialParseTests(unittest.TestCase):
    def test_decimal_and_hex(self):
        self.assertEqual(engine.parse_serial("4294967295"), 4294967295)
        self.assertEqual(engine.parse_serial("0xFFFFFFFA"), 4294967290)
        self.assertEqual(engine.parse_serial(101), 101)

    def test_out_of_range_and_garbage(self):
        with self.assertRaises(engine.DrillError):
            engine.parse_serial("4294967296")
        with self.assertRaises(engine.DrillError):
            engine.parse_serial("-1")
        with self.assertRaises(engine.DrillError):
            engine.parse_serial("not-a-serial")
        with self.assertRaises(engine.DrillError):
            engine.parse_serial("")


class WrapScenarioTests(unittest.TestCase):
    """回绕样例：首排 101 一轮全覆盖；手工发 3 + s3 漏收后续排 101 收尾。"""

    def setUp(self):
        self.state = engine.create_session(WRAP_PRESET)

    def test_initial_plan_recommends_101_for_all(self):
        plan = self.state["plan"]
        self.assertTrue(plan["feasible"])
        self.assertFalse(plan["goal_met"])
        self.assertEqual(len(plan["steps"]), 1)
        step = plan["steps"][0]
        self.assertEqual(step["op"], "publish")
        self.assertEqual(step["serial"], 101)
        self.assertEqual(set(step["covers"]), {"s1", "s2", "s3"})
        self.assertEqual(plan["counts"], {"publishes": 1, "repulls": 0})
        # 四个旧号对 101 的回绕 Δ
        self.assertEqual(engine.wrap_delta(4294967290, 101), 107)   # 主站
        self.assertEqual(engine.wrap_delta(4294967293, 101), 104)   # s1
        self.assertEqual(engine.wrap_delta(100, 101), 1)           # s2
        self.assertEqual(engine.wrap_delta(4294967295, 101), 102)  # s3

    def test_manual_publish_3_with_s3_miss_then_replan_101(self):
        # 第一步：操作员选择合法但只覆盖部分站的新号 3，并让 s3 漏收
        engine.apply_publish(self.state, 3, miss_ids=["s3"])
        self.assertEqual(self.state["used"]["publishes"], 1)
        self.assertEqual(self.state["primary"]["serial"], 3)

        by_id = {s["id"]: s for s in self.state["slaves"]}
        # s1: 4294967293 -> 3 的 Δ=7，接收换区
        self.assertEqual(by_id["s1"]["serial"], 3)
        self.assertEqual(by_id["s1"]["answer"], "10.10.8.8")
        # s2: 100 -> 3 的 Δ=4294967199，超出窗口，拒收并保留旧值
        self.assertEqual(engine.wrap_delta(100, 3), MOD - 97)
        self.assertEqual(by_id["s2"]["serial"], 100)
        self.assertEqual(by_id["s2"]["answer"], "10.0.0.66")
        # s3: 漏收，原样保留
        self.assertEqual(by_id["s3"]["serial"], 4294967295)
        self.assertEqual(by_id["s3"]["answer"], "10.0.0.66")

        last = self.state["history"][-1]
        results = {r["id"]: r for r in last["data"]["results"]}
        self.assertEqual(results["s1"]["reason"], "accepted")
        self.assertEqual(results["s2"]["reason"], "serial-window-reject")
        self.assertEqual(results["s3"]["reason"], "missed-notify")
        self.assertFalse(results["s3"]["received"])

        # 续排：剩余 1 轮发布 + 1 次重拉，应推荐发布 101 覆盖 s2/s3
        plan = self.state["plan"]
        self.assertTrue(plan["feasible"])
        self.assertEqual(plan["remaining"], {"publishes": 1, "repulls": 1})
        self.assertEqual(len(plan["steps"]), 1)
        self.assertEqual(plan["steps"][0]["op"], "publish")
        self.assertEqual(plan["steps"][0]["serial"], 101)
        self.assertEqual(set(plan["steps"][0]["covers"]), {"s2", "s3"})

        # 第二步：执行 101，通知全部送达 -> 全部对齐
        engine.apply_publish(self.state, 101)
        self.assertEqual(self.state["used"]["publishes"], 2)
        self.assertTrue(self.state["plan"]["goal_met"])
        for s in self.state["slaves"]:
            self.assertEqual(s["answer"], "10.10.8.8")
            self.assertEqual(s["serial"], 101)
        self.assertEqual(self.state["plan"]["steps"], [])

    def test_direct_repull_path(self):
        # 对 s3 整区重拉：不比较序列号，直接采用主站当前区
        engine.apply_repull(self.state, "s3")
        self.assertEqual(self.state["used"]["repulls"], 1)
        s3 = next(s for s in self.state["slaves"] if s["id"] == "s3")
        self.assertEqual(s3["serial"], WRAP_PRESET["primary"]["serial"])
        self.assertEqual(s3["answer"], "10.10.8.8")
        # 续排只需一轮发布覆盖 s1/s2
        plan = self.state["plan"]
        self.assertTrue(plan["feasible"])
        self.assertEqual(plan["steps"][0]["op"], "publish")
        self.assertEqual(set(plan["steps"][0]["covers"]), {"s1", "s2"})
        engine.apply_publish(self.state, plan["steps"][0]["serial"])
        self.assertTrue(self.state["plan"]["goal_met"])
        self.assertEqual(self.state["used"], {"publishes": 1, "repulls": 1})

    def test_publish_window_violation_changes_nothing(self):
        before = self.state["primary"]["serial"]
        with self.assertRaises(engine.DrillError) as cm:
            engine.apply_publish(self.state, 1 << 31)  # 主站 4294967290 -> 2147483648 Δ 巨大
        self.assertEqual(cm.exception.code, "serial_window_rejected")
        self.assertEqual(self.state["primary"]["serial"], before)
        self.assertEqual(self.state["used"]["publishes"], 0)
        self.assertEqual(len(self.state["history"]), 1)  # 只有 create 事件


class NoSolutionTests(unittest.TestCase):
    def test_window_conflict_with_tight_quota_is_infeasible(self):
        state = engine.create_session(NO_SOLUTION_PRESET)
        plan = state["plan"]
        self.assertFalse(plan["goal_met"])
        self.assertFalse(plan["feasible"])
        self.assertEqual(plan["steps"], [])
        self.assertEqual(len(plan["stuck_slaves"]), 1)
        stuck = plan["stuck_slaves"][0]
        self.assertEqual(stuck["id"], "s1")
        self.assertEqual(stuck["serial"], 2147483648)
        self.assertEqual(stuck["answer"], "172.16.0.99")

        # 操作员仍可执行一轮合法发布（0 -> 1），但对冲突从站无效
        engine.apply_publish(state, 1)
        s1 = state["slaves"][0]
        self.assertEqual(s1["serial"], 2147483648)   # 拒收，保留
        self.assertEqual(s1["answer"], "172.16.0.99")  # 应答保留
        self.assertEqual(state["used"]["publishes"], 1)
        plan2 = state["plan"]
        self.assertFalse(plan2["feasible"])
        self.assertEqual(plan2["remaining"], {"publishes": 0, "repulls": 0})
        self.assertEqual(plan2["stuck_slaves"][0]["id"], "s1")

        # 额度用尽后再发布被拒绝
        with self.assertRaises(engine.DrillError) as cm:
            engine.apply_publish(state, 2)
        self.assertEqual(cm.exception.code, "quota_exhausted")


class QuotaAndValidationTests(unittest.TestCase):
    def test_zero_quota_blocks_operations(self):
        cfg = dict(DEFAULT_CONFIG)
        cfg["quota"] = {"max_publishes": 0, "max_repulls": 0}
        state = engine.create_session(cfg)
        with self.assertRaises(engine.DrillError) as cm:
            engine.apply_publish(state, 2026120901)
        self.assertEqual(cm.exception.code, "quota_exhausted")
        with self.assertRaises(engine.DrillError) as cm2:
            engine.apply_repull(state, "s1")
        self.assertEqual(cm2.exception.code, "quota_exhausted")

    def test_quota_caps_enforced_at_config(self):
        for bad_quota in ({"max_publishes": 3, "max_repulls": 1},
                          {"max_publishes": 2, "max_repulls": 2},
                          {"max_publishes": -1, "max_repulls": 1}):
            cfg = dict(DEFAULT_CONFIG)
            cfg["quota"] = bad_quota
            with self.assertRaises(engine.DrillError):
                engine.normalize_config(cfg)

    def test_too_many_slaves_and_bad_ip(self):
        cfg = dict(WRAP_PRESET)
        cfg["slaves"] = WRAP_PRESET["slaves"] + [dict(WRAP_PRESET["slaves"][0], id="s4")]
        with self.assertRaises(engine.DrillError):
            engine.create_session(cfg)
        cfg2 = dict(DEFAULT_CONFIG)
        cfg2["target_answer"] = "not-an-ip"
        with self.assertRaises(engine.DrillError):
            engine.create_session(cfg2)

    def test_miss_unknown_slave_rejected(self):
        state = engine.create_session(DEFAULT_CONFIG)
        with self.assertRaises(engine.DrillError):
            engine.apply_publish(state, 2026120901, miss_ids=["ghost"])
        self.assertEqual(state["used"]["publishes"], 0)


class WalkHopConflictTests(unittest.TestCase):
    def test_half_ring_conflict_needs_two_hop_walk(self):
        # 主站 0 与从站 2^31 的允许弧不相交；1 轮发布无解，
        # 但两轮发布可先把主站挪到 H=2^31-1（过渡跳号），再发 2^31+1 同时满足两边。
        cfg = {
            "zone": "x.lab", "record": "a",
            "target_answer": "10.0.0.1", "stale_answer": "10.0.0.2",
            "quota": {"max_publishes": 2, "max_repulls": 0},
            "primary": {"name": "p", "address": "1.1.1.1:53", "serial": 0},
            "slaves": [{"id": "s1", "name": "slave", "address": "1.1.1.2:53",
                        "serial": 1 << 31, "answer": "10.0.0.2", "enabled": True}],
        }
        state = engine.create_session(cfg)
        self.assertFalse(state["plan"]["feasible"] and len(state["plan"]["steps"]) == 1)
        plan = state["plan"]
        self.assertTrue(plan["feasible"])
        self.assertEqual([st["serial"] for st in plan["steps"]], [H, (1 << 31) + 1])
        # 按方案用真实 32 位引擎逐步执行
        engine.apply_publish(state, plan["steps"][0]["serial"])
        self.assertEqual(state["slaves"][0]["answer"], "10.0.0.2")  # 过渡轮不覆盖
        engine.apply_publish(state, plan["steps"][1]["serial"])
        self.assertTrue(state["plan"]["goal_met"])
        self.assertEqual(state["slaves"][0]["serial"], (1 << 31) + 1)
        self.assertEqual(state["slaves"][0]["answer"], "10.0.0.1")
        self.assertEqual(state["used"], {"publishes": 2, "repulls": 0})


class PlannerExhaustivePropertyTests(unittest.TestCase):
    """用小模数（8/16）把规划器与独立穷举 BFS 对拍，验证续排完整性。"""

    @staticmethod
    def _oracle_feasible(mod, p0, slaves, rp, rr):
        """独立穷举：slaves=[(sid, serial, synced)]，返回额度内能否全部对齐。"""
        lf = mod // 2 - 1

        def fwd(a, b):
            d = (b - a) % mod
            return 1 <= d <= lf

        start = (p0, tuple((sid, s, synced) for sid, s, synced in slaves), rp, rr)
        seen = {start}
        stack = [start]
        while stack:
            p, ss, rpu, rru = stack.pop()
            if all(synced for _, _, synced in ss):
                return True
            # 普通发布：枚举所有新号（小模数下可穷举）
            if rpu > 0:
                for x in range(mod):
                    if not fwd(p, x):
                        continue
                    nss = []
                    for sid, s, synced in ss:
                        if fwd(s, x):
                            nss.append((sid, x, True))
                        else:
                            nss.append((sid, s, synced))
                    ns = (x, tuple(nss), rpu - 1, rru)
                    if ns not in seen:
                        seen.add(ns)
                        stack.append(ns)
            # 整区重拉：选一台未对齐的从站
            if rru > 0:
                for i, (sid, s, synced) in enumerate(ss):
                    if synced:
                        continue
                    nss = list(ss)
                    nss[i] = (sid, p, True)
                    ns = (p, tuple(nss), rpu, rru - 1)
                    if ns not in seen:
                        seen.add(ns)
                        stack.append(ns)
        return False

    @staticmethod
    def _simulate_plan(mod, state, steps):
        """按小模数规则实际执行规划步骤，断言能到达全对齐。"""
        lf = mod // 2 - 1
        p = state["primary"]["serial"]
        slaves = {s["id"]: dict(s) for s in state["slaves"]}
        for st in steps:
            if st["op"] == "publish":
                x = st["serial"]
                d = (x - p) % mod
                assert 1 <= d <= lf, "计划中的发布号相对主站不合法"
                p = x
                for s in slaves.values():
                    dd = (x - s["serial"]) % mod
                    if 1 <= dd <= lf:
                        s["serial"] = x
                        s["answer"] = state["target_answer"]
            else:
                s = slaves[st["slave_id"]]
                s["serial"] = p
                s["answer"] = state["target_answer"]
        return all(s["answer"] == state["target_answer"] for s in slaves.values())

    def test_find_covering_serial_matches_exhaustive_scan(self):
        rng = random.Random(20261208)
        for mod in (8, 16, 32):
            lf = mod // 2 - 1
            for _ in range(400):
                k = rng.randint(1, 4)
                bases = [rng.randrange(mod) for _ in range(k)]
                got = engine.find_covering_serial(bases, mod=mod)
                brute = next((x for x in range(mod)
                              if all(1 <= (x - b) % mod <= lf for b in bases)), None)
                if brute is None:
                    self.assertIsNone(got, f"mod={mod} bases={bases} 求解器误报")
                else:
                    self.assertIsNotNone(got, f"mod={mod} bases={bases} 漏解")
                    self.assertTrue(all(1 <= (got - b) % mod <= lf for b in bases))

    def test_planner_matches_exhaustive_oracle(self):
        rng = random.Random(424242)
        checked = 0
        for mod in (8, 16):
            for _ in range(300):
                n = rng.randint(1, 3)
                p0 = rng.randrange(mod)
                rp = rng.randint(0, 2)
                rr = rng.randint(0, 1)
                slaves = []
                for i in range(n):
                    synced = rng.random() < 0.25
                    slaves.append({
                        "id": f"s{i+1}", "name": f"从站{i+1}", "address": f"10.0.0.{i+2}",
                        "serial": rng.randrange(mod),
                        "answer": "T" if synced else f"O{i}",
                    })
                state = {
                    "primary": {"serial": p0},
                    "slaves": slaves,
                    "target_answer": "T",
                    "quota": {"max_publishes": rp, "max_repulls": rr},
                    "used": {"publishes": 0, "repulls": 0},
                }
                plan = engine.build_plan(state, mod=mod)
                oracle = self._oracle_feasible(
                    mod, p0, [(s["id"], s["serial"], s["answer"] == "T") for s in slaves], rp, rr
                )
                self.assertEqual(plan["feasible"], oracle,
                                 f"mod={mod} p0={p0} slaves={slaves} rp={rp} rr={rr} "
                                 f"plan={plan['feasible']} oracle={oracle}")
                if plan["feasible"]:
                    self.assertTrue(self._simulate_plan(mod, state, plan["steps"]),
                                    f"规划步骤不可执行 mod={mod} state={state} steps={plan['steps']}")
                checked += 1
        self.assertGreater(checked, 500)

    def test_endpoint_candidate_planner_matches_oracle_at_mod128(self):
        """32 位生产路径使用弧端点候选；在 mod=128 下强制同样策略与穷举对拍。"""
        rng = random.Random(777)
        for _ in range(60):
            mod = 128
            n = rng.randint(1, 3)
            p0 = rng.randrange(mod)
            rp = rng.randint(0, 2)
            rr = rng.randint(0, 1)
            slaves = []
            for i in range(n):
                synced = rng.random() < 0.25
                slaves.append({
                    "id": f"s{i+1}", "name": f"从站{i+1}", "address": f"10.0.1.{i+2}",
                    "serial": rng.randrange(mod),
                    "answer": "T" if synced else f"O{i}",
                })
            state = {
                "primary": {"serial": p0},
                "slaves": slaves,
                "target_answer": "T",
                "quota": {"max_publishes": rp, "max_repulls": rr},
                "used": {"publishes": 0, "repulls": 0},
            }
            plan = engine.build_plan(state, mod=mod, exhaustive_serials=False)
            oracle = self._oracle_feasible(
                mod, p0, [(s["id"], s["serial"], s["answer"] == "T") for s in slaves], rp, rr
            )
            self.assertEqual(plan["feasible"], oracle,
                             f"endpoint 策略不一致 mod={mod} p0={p0} slaves={slaves} "
                             f"rp={rp} rr={rr} plan={plan['feasible']} oracle={oracle}")
            if plan["feasible"]:
                self.assertTrue(self._simulate_plan(mod, state, plan["steps"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
