"""网页“一键载入”的演练样例配置（与 examples/ 下的 JSON 保持一致）。"""

from __future__ import annotations

# 常规起始表单默认值：普通日期风格序列号，两台从站仍返回旧地址。
DEFAULT_CONFIG = {
    "title": "默认演练：主站备份恢复，两台从站滞后",
    "zone": "intranet.lab",
    "record": "app",
    "target_answer": "10.20.0.10",
    "stale_answer": "10.0.0.99",
    "quota": {"max_publishes": 2, "max_repulls": 1},
    "primary": {
        "id": "primary",
        "name": "主站 ns1（备份恢复）",
        "address": "10.20.0.1:53",
        "serial": 2026120801,
    },
    "slaves": [
        {
            "id": "s1",
            "name": "从站 ns2",
            "address": "10.20.0.2:53",
            "serial": 2026120701,
            "answer": "10.0.0.99",
            "enabled": True,
        },
        {
            "id": "s2",
            "name": "从站 ns3",
            "address": "10.20.0.3:53",
            "serial": 2026120601,
            "answer": "10.0.0.99",
            "enabled": True,
        },
        {
            "id": "s3",
            "name": "从站 ns4（未启用）",
            "address": "10.20.0.4:53",
            "serial": 2026120501,
            "answer": "10.0.0.99",
            "enabled": False,
        },
    ],
}

# 回绕样例：主站序列号位于 2^32 边界附近，三台从站基线各不相同。
# 首排推荐一次发布新号 101（对四个旧号的回绕 Δ 分别为 107/104/1/102）。
WRAP_PRESET = {
    "title": "32 位回绕样例：序列号越过 2^32 边界 + 漏收续排",
    "story": (
        "主站从备份恢复后服务新地址 10.10.8.8，SOA 序列号为 4294967290（=2^32-6）；"
        "三台从站仍返回旧地址 10.0.0.66，但序列号基线分别为 4294967293、100、4294967295。"
        "可先手工发布新号 3 并模拟 ns4 漏收，观察 ns2 换区、ns3 回绕拒收、ns4 漏收，"
        "再按续排发布 101 收尾。"
    ),
    "zone": "corp.lab",
    "record": "vpn",
    "target_answer": "10.10.8.8",
    "stale_answer": "10.0.0.66",
    "quota": {"max_publishes": 2, "max_repulls": 1},
    "primary": {
        "id": "primary",
        "name": "主站 ns1（备份恢复）",
        "address": "10.10.0.1:53",
        "serial": 4294967290,
    },
    "slaves": [
        {
            "id": "s1",
            "name": "从站 ns2（边界附近）",
            "address": "10.10.0.2:53",
            "serial": 4294967293,
            "answer": "10.0.0.66",
            "enabled": True,
        },
        {
            "id": "s2",
            "name": "从站 ns3（小序列号滞后）",
            "address": "10.10.0.3:53",
            "serial": 100,
            "answer": "10.0.0.66",
            "enabled": True,
        },
        {
            "id": "s3",
            "name": "从站 ns4（边界顶端）",
            "address": "10.10.0.4:53",
            "serial": 4294967295,
            "answer": "10.0.0.66",
            "enabled": True,
        },
    ],
}

# 无解样例：主站 0 与从站 2^31 的回绕窗口互不相交，且额度只有 1 轮发布、0 次重拉。
NO_SOLUTION_PRESET = {
    "title": "无解样例：回绕窗口冲突 + 额度耗尽",
    "story": (
        "主站序列号 0，从站序列号 2147483648（=2^31）。不存在一个新号能同时相对两者"
        "前进 1..2^31-1：主站允许的新号弧为 [1, 2147483647]，从站允许的弧为 "
        "[2147483649, 4294967295]，二者不相交。额度仅 1 轮发布且无整区重拉，"
        "页面应指出该从站仍返回旧地址并保留当前应答。"
    ),
    "zone": "lab.example",
    "record": "db",
    "target_answer": "172.16.0.10",
    "stale_answer": "172.16.0.99",
    "quota": {"max_publishes": 1, "max_repulls": 0},
    "primary": {
        "id": "primary",
        "name": "主站 ns1",
        "address": "172.16.0.1:53",
        "serial": 0,
    },
    "slaves": [
        {
            "id": "s1",
            "name": "从站 ns2（半环对侧）",
            "address": "172.16.0.2:53",
            "serial": 2147483648,
            "answer": "172.16.0.99",
            "enabled": True,
        },
    ],
}

PRESETS = {
    "default": DEFAULT_CONFIG,
    "wrap": WRAP_PRESET,
    "no-solution": NO_SOLUTION_PRESET,
}
