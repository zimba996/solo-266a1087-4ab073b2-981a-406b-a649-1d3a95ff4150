"""DNS 主站恢复修复演练 —— 纯逻辑核心（不依赖 Flask）。

演练范围（刻意收窄）：
- 一个区（zone）内的一条 A 记录；
- 一个主站 + 最多三台从站；
- 不产生真实 DNS/NOTIFY/AXFR 报文，只模拟序列号比较与区交换结果。

规则依据 RFC 1982（Serial Number Arithmetic）：序列号为 32 位无符号整数，
``new`` 相对 ``old`` 的回绕前进量为 ``(new - old) mod 2**32``；
仅当该差值落在 ``1 .. 2**31-1`` 时，才认为新号“前进”。

两类操作：
1. 普通发布 publish：主站改号（先通过主站自身的回绕窗口校验），向所有从站发
   NOTIFY（可模拟某台漏收）；收到的从站用“主站新号 vs 自己当前序列号”再做
   一次同样的回绕比较，通过才换区（采用主站当前区：新序列号 + 主站 A 应答）。
2. 整区重拉 repull：指定一台从站直接 AXFR 主站当前区，不做序列号比较。

额度由值班员在创建会话时设定，硬上限为普通发布 2 轮、整区重拉 1 次。
"""

from __future__ import annotations

import copy
import time
import uuid
from ipaddress import IPv4Address, AddressValueError
from typing import Any

# ---------------------------------------------------------------------------
# 常量与回绕运算
# ---------------------------------------------------------------------------

MOD = 1 << 32                  # 2^32，32 位序列号取模基数
MAX_SERIAL = MOD - 1           # 4294967295
MAX_FORWARD = (1 << 31) - 1    # 2^31 - 1 = 2147483647，允许的最大前进量

MAX_SLAVES = 3
CAP_MAX_PUBLISHES = 2
CAP_MAX_REPULLS = 1


class DrillError(Exception):
    """演练参数/操作错误；``field`` 指向出错字段，便于前端定位。"""

    def __init__(self, message: str, field: str | None = None, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.field = field
        self.code = code

    def to_dict(self) -> dict[str, str | None]:
        return {"error": self.message, "field": self.field, "code": self.code}


def wrap_delta(old: int, new: int, mod: int = MOD) -> int:
    """RFC 1982 回绕差值：``(new - old) mod mod``，结果在 ``[0, mod-1]``。"""
    return (int(new) - int(old)) % mod


def in_forward_window(delta: int, max_forward: int = MAX_FORWARD) -> bool:
    """前进量是否落在允许窗口 ``1 .. max_forward``。"""
    return 1 <= int(delta) <= int(max_forward)


def is_forward_advance(old: int, new: int, mod: int = MOD,
                       max_forward: int | None = None) -> bool:
    """``new`` 是否相对 ``old`` 按 32 位回绕规则前进 1..2^31-1。"""
    if max_forward is None:
        max_forward = mod // 2 - 1
    return in_forward_window(wrap_delta(old, new, mod), max_forward)


def parse_serial(value: Any, field: str = "serial") -> int:
    """把用户输入解析为 0..2^32-1 的序列号；接受十进制与 ``0x`` 十六进制。"""
    if isinstance(value, bool):
        raise DrillError("SOA 序列号必须是 0..4294967295 的整数", field=field)
    if isinstance(value, int):
        n = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise DrillError("SOA 序列号不能为空", field=field)
        try:
            if text.lower().startswith(("0x", "-0x", "+0x")):
                n = int(text, 16)
            else:
                n = int(text, 10)
        except ValueError:
            raise DrillError(
                f"SOA 序列号必须是整数（0..{MAX_SERIAL}），收到：{value!r}", field=field
            )
    else:
        raise DrillError("SOA 序列号必须是整数或数字字符串", field=field)
    if not 0 <= n <= MAX_SERIAL:
        raise DrillError(
            f"SOA 序列号超出 32 位无符号范围 0..{MAX_SERIAL}：{n}", field=field
        )
    return n


def parse_ipv4(value: Any, label: str) -> str:
    """校验并规范化 IPv4 地址（A 记录应答）。"""
    if not isinstance(value, str) or not value.strip():
        raise DrillError(f"{label}不能为空（IPv4，例如 10.10.8.8）", field="answer")
    try:
        return str(IPv4Address(value.strip()))
    except (AddressValueError, ValueError):
        raise DrillError(f"{label}不是合法的 IPv4 地址：{value!r}", field="answer")


def _require_text(obj: dict, key: str, label: str, max_len: int = 120) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DrillError(f"{label}不能为空", field=key)
    text = value.strip()
    if len(text) > max_len:
        raise DrillError(f"{label}长度不能超过 {max_len} 个字符", field=key)
    return text


def _parse_quota(value: Any, label: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            value = int(value.strip())
        else:
            raise DrillError(f"{label}必须是 {lo}..{hi} 的整数", field="quota")
    if not lo <= value <= hi:
        raise DrillError(f"{label}超出允许范围 {lo}..{hi}", field="quota")
    return value


# ---------------------------------------------------------------------------
# 配置规范化与会话创建
# ---------------------------------------------------------------------------

def normalize_config(cfg: Any) -> dict:
    """校验录入表单/API 配置，返回规范化配置。"""
    if not isinstance(cfg, dict):
        raise DrillError("请求体必须是 JSON 对象")

    zone = _require_text(cfg, "zone", "区名", 100).rstrip(".")
    record = _require_text(cfg, "record", "A 记录名", 100).rstrip(".")
    fqdn = record if "." in record else f"{record}.{zone}"

    target_answer = parse_ipv4(cfg.get("target_answer"), "主站当前应答地址")

    stale_answer = cfg.get("stale_answer")
    if stale_answer is not None and str(stale_answer).strip():
        stale_answer = parse_ipv4(stale_answer, "旧应答地址")
    else:
        stale_answer = None

    quota_in = cfg.get("quota") if isinstance(cfg.get("quota"), dict) else {}
    max_publishes = _parse_quota(
        quota_in.get("max_publishes", CAP_MAX_PUBLISHES),
        "普通发布额度", 0, CAP_MAX_PUBLISHES,
    )
    max_repulls = _parse_quota(
        quota_in.get("max_repulls", CAP_MAX_REPULLS),
        "整区重拉额度", 0, CAP_MAX_REPULLS,
    )

    primary_in = cfg.get("primary")
    if not isinstance(primary_in, dict):
        raise DrillError("缺少主站信息 primary", field="primary")
    primary = {
        "id": "primary",
        "role": "primary",
        "name": _require_text(primary_in, "name", "主站名称"),
        "address": _require_text(primary_in, "address", "主站地址"),
        "serial": parse_serial(primary_in.get("serial"), "primary.serial"),
        "answer": target_answer,
    }

    raw_slaves = cfg.get("slaves")
    if not isinstance(raw_slaves, list):
        raise DrillError("slaves 必须是数组", field="slaves")
    if len(raw_slaves) > MAX_SLAVES:
        raise DrillError(f"最多录入 {MAX_SLAVES} 台从站（当前 {len(raw_slaves)} 台）",
                         field="slaves")

    slaves: list[dict] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_slaves, start=1):
        if not isinstance(raw, dict):
            raise DrillError(f"第 {index} 台从站的配置必须是对象", field="slaves")
        if not raw.get("enabled", True):
            continue
        sid = str(raw.get("id") or f"s{index}").strip()
        if not sid or len(sid) > 40:
            raise DrillError(f"第 {index} 台从站的 id 非法", field="slaves")
        if sid in seen_ids:
            raise DrillError(f"从站 id 重复：{sid}", field="slaves")
        seen_ids.add(sid)
        slaves.append({
            "id": sid,
            "role": "slave",
            "name": _require_text(raw, "name", f"第 {index} 台从站名称"),
            "address": _require_text(raw, "address", f"第 {index} 台从站地址"),
            "serial": parse_serial(raw.get("serial"), f"slaves[{index - 1}].serial"),
            "answer": parse_ipv4(raw.get("answer"), f"第 {index} 台从站当前应答地址"),
        })

    if not slaves:
        raise DrillError("至少需要启用一台从站", field="slaves")

    return {
        "zone": zone,
        "record": record,
        "fqdn": fqdn,
        "target_answer": target_answer,
        "stale_answer": stale_answer,
        "quota": {"max_publishes": max_publishes, "max_repulls": max_repulls},
        "primary": primary,
        "slaves": slaves,
    }


def _make_event(state: dict, kind: str, title: str, detail: str,
                data: dict | None = None) -> dict:
    state["seq"] += 1
    return {
        "seq": state["seq"],
        "ts": round(time.time(), 3),
        "kind": kind,
        "title": title,
        "detail": detail,
        "data": data or {},
    }


def create_session(config: dict) -> dict:
    """根据配置创建一个新的演练会话（纯内存状态），并生成首条续排方案。"""
    cfg = normalize_config(config)
    state = {
        "session_id": uuid.uuid4().hex[:12],
        "created_at": round(time.time(), 3),
        "zone": cfg["zone"],
        "record": cfg["record"],
        "fqdn": cfg["fqdn"],
        "target_answer": cfg["target_answer"],
        "stale_answer": cfg["stale_answer"],
        "quota": dict(cfg["quota"]),
        "used": {"publishes": 0, "repulls": 0},
        "primary": cfg["primary"],
        "slaves": cfg["slaves"],
        "history": [],
        "seq": 0,
        "goal_met": False,
    }
    state["history"].append(_make_event(
        state, "create", "演练会话已创建",
        f"区 {state['fqdn']}；主站 {state['primary']['name']} 序列号 "
        f"{state['primary']['serial']}，当前应答 {state['target_answer']}；"
        f"已录入 {len(state['slaves'])} 台从站；额度：普通发布 "
        f"{state['quota']['max_publishes']} 轮、整区重拉 "
        f"{state['quota']['max_repulls']} 次。",
        {"config": copy.deepcopy(cfg)},
    ))
    state["plan"] = build_plan(state)
    state["goal_met"] = state["plan"]["goal_met"]
    return state


# ---------------------------------------------------------------------------
# 操作：普通发布 / 整区重拉
# ---------------------------------------------------------------------------

def apply_publish(state: dict, new_serial: Any, miss_ids: list[str] | None = None) -> dict:
    """执行一轮普通发布。校验全部通过后才修改状态（校验失败不产生任何变更）。"""
    if state["used"]["publishes"] >= state["quota"]["max_publishes"]:
        raise DrillError(
            f"普通发布额度已用完（上限 {state['quota']['max_publishes']} 轮）；"
            f"请按续排方案使用整区重拉，或新建演练会话。",
            field="serial", code="quota_exhausted",
        )

    new_x = parse_serial(new_serial, field="serial")
    primary = state["primary"]
    delta_primary = wrap_delta(primary["serial"], new_x)
    if not in_forward_window(delta_primary):
        raise DrillError(
            f"主站改号未通过 32 位回绕比较：旧序列号 {primary['serial']} → "
            f"新序列号 {new_x}，回绕前进量 Δ={delta_primary}；"
            f"规则要求 1 ≤ Δ ≤ {MAX_FORWARD}（2^31−1）。"
            f"注意 Δ=2^31（{1 << 31}）属于“半个环”，不算前进。",
            field="serial", code="serial_window_rejected",
        )

    miss_set = {str(m) for m in (miss_ids or [])}
    slave_ids = {s["id"] for s in state["slaves"]}
    unknown = miss_set - slave_ids
    if unknown:
        raise DrillError(f"漏收通知标记包含不存在的从站：{sorted(unknown)}",
                         field="misses", code="unknown_slave")

    old_primary_serial = primary["serial"]
    primary["serial"] = new_x  # 主站改号成功；主站区内容（A 应答）保持恢复后的当前值

    results: list[dict] = []
    accepted = 0
    rejected = 0
    missed = 0
    for slave in state["slaves"]:
        old_serial = slave["serial"]
        old_answer = slave["answer"]
        delta = wrap_delta(old_serial, new_x)
        base = {
            "id": slave["id"],
            "name": slave["name"],
            "address": slave["address"],
            "old_serial": old_serial,
            "incoming_serial": new_x,
            "delta": delta,
            "old_answer": old_answer,
        }
        if slave["id"] in miss_set:
            missed += 1
            results.append({
                **base,
                "received": False,
                "accepted": False,
                "reason": "missed-notify",
                "reason_text": "模拟漏收 NOTIFY：该从站未收到通知，保持原序列号与应答。",
                "serial_after": old_serial,
                "answer_after": old_answer,
            })
        elif in_forward_window(delta):
            accepted += 1
            slave["serial"] = new_x
            slave["answer"] = state["target_answer"]
            results.append({
                **base,
                "received": True,
                "accepted": True,
                "reason": "accepted",
                "reason_text": f"收到 NOTIFY；回绕 Δ={delta} 在 1..{MAX_FORWARD} 内，"
                               f"认可新号并传送区，采用主站当前区（序列号 {new_x}，"
                               f"A 应答 {state['target_answer']}）。",
                "serial_after": new_x,
                "answer_after": state["target_answer"],
            })
        else:
            rejected += 1
            results.append({
                **base,
                "received": True,
                "accepted": False,
                "reason": "serial-window-reject",
                "reason_text": f"收到 NOTIFY，但回绕 Δ={delta} 不在 1..{MAX_FORWARD} 内，"
                               f"按 RFC 1982 判定主站新号相对本机旧号 {old_serial} 没有前进，"
                               f"拒绝换区，保留当前应答 {old_answer}。",
                "serial_after": old_serial,
                "answer_after": old_answer,
            })

    state["used"]["publishes"] += 1
    round_no = state["used"]["publishes"]
    state["history"].append(_make_event(
        state, "publish", f"第 {round_no} 轮普通发布（主站改号 + NOTIFY）",
        f"主站序列号 {old_primary_serial} → {new_x}（Δ={delta_primary}）；"
        f"从站换区 {accepted} 台，回绕拒收 {rejected} 台，模拟漏收 {missed} 台。",
        {
            "old_serial": old_primary_serial,
            "new_serial": new_x,
            "delta_primary": delta_primary,
            "miss_ids": sorted(miss_set),
            "results": results,
        },
    ))
    state["plan"] = build_plan(state)
    state["goal_met"] = state["plan"]["goal_met"]
    return state


def apply_repull(state: dict, slave_id: str) -> dict:
    """让一台从站整区重拉（AXFR），无条件采用主站当前区。"""
    if state["used"]["repulls"] >= state["quota"]["max_repulls"]:
        raise DrillError(
            f"整区重拉额度已用完（上限 {state['quota']['max_repulls']} 次）。",
            field="slave_id", code="quota_exhausted",
        )
    slave = next((s for s in state["slaves"] if s["id"] == str(slave_id)), None)
    if slave is None:
        raise DrillError(f"找不到从站：{slave_id!r}", field="slave_id", code="unknown_slave")

    old_serial = slave["serial"]
    old_answer = slave["answer"]
    primary_serial = state["primary"]["serial"]
    slave["serial"] = primary_serial
    slave["answer"] = state["target_answer"]
    state["used"]["repulls"] += 1

    already = old_answer == state["target_answer"] and old_serial == primary_serial
    result = {
        "id": slave["id"],
        "name": slave["name"],
        "address": slave["address"],
        "mode": "axfr-full-zone",
        "old_serial": old_serial,
        "adopted_serial": primary_serial,
        "old_answer": old_answer,
        "answer_after": state["target_answer"],
        "changed": not already,
        "reason_text": (
            f"整区重拉成功：直接 AXFR 主站当前区，序列号取主站当前值 {primary_serial}，"
            f"A 应答采用 {state['target_answer']}（不做回绕比较）。"
            + ("该站原本已与主站一致，本次重拉未产生变化。" if already else "")
        ),
    }
    state["history"].append(_make_event(
        state, "repull", f"整区重拉：{slave['name']}（{slave['address']}）",
        f"{slave['name']} 直接重拉主站当前区：序列号 {old_serial} → {primary_serial}，"
        f"应答 {old_answer} → {state['target_answer']}。",
        {"slave_id": slave["id"], "result": result},
    ))
    state["plan"] = build_plan(state)
    state["goal_met"] = state["plan"]["goal_met"]
    return state


# ---------------------------------------------------------------------------
# 续排规划：在剩余额度内搜索具体操作序列与建议序列号
# ---------------------------------------------------------------------------

def find_covering_serial(bases: list[int], mod: int = MOD,
                         max_forward: int | None = None) -> int | None:
    """找一个序列号 x，使它相对 ``bases`` 中每个旧号都按回绕规则前进 1..窗口上限。

    每个约束对应圆周上的一段弧 ``(b, b+max_forward]``（端点都包含）。
    若干段弧的公共交点若存在，其边界必是某条弧的端点，因此只需要检查
    所有弧的两个端点 ``b+1`` 与 ``b+max_forward``（取模）。
    """
    if max_forward is None:
        max_forward = mod // 2 - 1
    bs = [int(b) % mod for b in bases]
    candidates: set[int] = set()
    for b in bs:
        candidates.add((b + 1) % mod)
        candidates.add((b + max_forward) % mod)
    for x in sorted(candidates):
        if all(in_forward_window(wrap_delta(b, x, mod), max_forward) for b in bs):
            return x
    return None


def _stuck_views(stale: list[dict]) -> list[dict]:
    return [
        {
            "id": s["id"],
            "name": s["name"],
            "address": s["address"],
            "serial": s["serial"],
            "answer": s["answer"],
        }
        for s in stale
    ]


def _publish_step(seq: int, serial: int, covers: list[dict], delta_primary: int,
                  mod: int = MOD, max_forward: int | None = None) -> dict:
    if max_forward is None:
        max_forward = mod // 2 - 1
    ids = [s["id"] for s in covers]
    expect = []
    for s in covers:
        d = wrap_delta(s["serial"], serial, mod)
        expect.append({"id": s["id"], "name": s["name"], "delta": d,
                       "accept": in_forward_window(d, max_forward)})
    if covers:
        names = "、".join(s["name"] for s in covers)
        detail = (
            f"主站旧号相对新号的回绕 Δ={delta_primary}（合法）；"
            f"若 NOTIFY 全部送达，预期 {names} 接受新号并换区。"
        )
    else:
        detail = (
            f"主站序列号前移到 {serial}（Δ={delta_primary}，合法）；本轮没有未对齐从站"
            f"满足接收窗口，属于“过渡跳号”，用于把主站基线挪到能与后续从站序列号"
            f"构造公共新号的位置。"
        )
    return {
        "seq": seq,
        "op": "publish",
        "serial": serial,
        "title": f"普通发布：主站序列号改为 {serial}",
        "detail": detail,
        "covers": ids,
        "expect": expect,
        "consumes": {"publishes": 1, "repulls": 0},
    }


def _repull_step(seq: int, slave: dict, target_answer: str) -> dict:
    return {
        "seq": seq,
        "op": "repull",
        "slave_id": slave["id"],
        "title": f"整区重拉：{slave['name']}",
        "detail": f"对 {slave['name']}（{slave['address']}）执行一次整区重拉（AXFR），"
                  f"直接采用主站当前区：序列号取主站当前值，A 应答切换为 {target_answer}，"
                  f"不做序列号回绕比较。",
        "covers": [slave["id"]],
        "consumes": {"publishes": 0, "repulls": 1},
    }


def _plan_candidate_serials(p_serial: int, stale: list[dict], mod: int,
                            max_forward: int, exhaustive: bool) -> list[int]:
    """生成发布候选新号。

    小模数测试时穷举全部序列号；生产 32 位下只取各回绕弧的端点
    （``b+1`` 与 ``b+max_forward``）——覆盖集合只在弧端点处变化，
    可行序列中的任一步都可由某个端点候选等价或更优地模拟。
    """
    if exhaustive:
        return [x for x in range(mod)
                if in_forward_window(wrap_delta(p_serial, x, mod), max_forward)]
    candidates: set[int] = set()
    bases = [p_serial] + [s["serial"] for s in stale]
    for b in bases:
        candidates.add((b + 1) % mod)
        candidates.add((b + max_forward) % mod)
    return sorted(
        x for x in candidates
        if in_forward_window(wrap_delta(p_serial, x, mod), max_forward)
    )


def _enumerate_plan(state: dict, stale: list[dict], remaining: dict,
                    mod: int = MOD, max_forward: int | None = None,
                    exhaustive_serials: bool | None = None) -> tuple[list[dict], dict] | None:
    """有界 DFS 搜索最优修复序列（额度 ≤ 2 发布 + 1 重拉，未对齐从站 ≤ 3）。

    规划世界只跟踪仍返回非主站地址的从站：发布被回绕窗口接受的站立即视为
    已对齐并移出；整区重拉直接移除一台。允许“过渡跳号”发布（本轮不覆盖任何
    旧站，只前移主站序列号），这对解决半环两侧的窗口冲突是必要的。

    返回 ``(steps, counts)``；按 ``(总步数, 发布数, 重拉数)`` 取最优。
    """
    if max_forward is None:
        max_forward = mod // 2 - 1
    if exhaustive_serials is None:
        exhaustive_serials = mod <= 32
    target = state["target_answer"]
    p_start = state["primary"]["serial"]
    rp0 = remaining["publishes"]
    rr0 = remaining["repulls"]

    world: dict[str, dict] = {
        s["id"]: {"id": s["id"], "name": s["name"], "address": s["address"],
                  "serial": s["serial"]}
        for s in stale
    }
    best: tuple[tuple[int, int, int], list[dict]] | None = None

    def dfs(p: int, slaves: dict[str, dict], rp: int, rr: int,
            path: list[dict]) -> None:
        nonlocal best
        if not slaves:
            score = (
                len(path),
                sum(1 for st in path if st["op"] == "publish"),
                sum(1 for st in path if st["op"] == "repull"),
            )
            if best is None or score < best[0]:
                best = (score, [dict(st) for st in path])
            return
        if rp == 0 and rr == 0:
            return
        if best is not None and len(path) >= best[0][0]:
            return

        # 分支一：普通发布（候选号已保证相对当前主站合法）
        if rp > 0:
            for x in _plan_candidate_serials(p, list(slaves.values()), mod,
                                              max_forward, exhaustive_serials):
                new_slaves = dict(slaves)
                covered: list[dict] = []
                for sid, slave in list(slaves.items()):
                    d = wrap_delta(slave["serial"], x, mod)
                    if in_forward_window(d, max_forward):
                        covered.append(slave)
                        del new_slaves[sid]
                step = _publish_step(0, x, covered, wrap_delta(p, x, mod),
                                     mod, max_forward)
                dfs(x, new_slaves, rp - 1, rr, path + [step])

        # 分支二：对一台未对齐从站整区重拉
        if rr > 0:
            for sid, slave in list(slaves.items()):
                new_slaves = dict(slaves)
                del new_slaves[sid]
                step = _repull_step(0, slave, target)
                dfs(p, new_slaves, rp, rr - 1, path + [step])

    dfs(p_start, world, rp0, rr0, [])

    if best is None:
        return None
    _, steps = best
    for i, st in enumerate(steps, start=1):
        st["seq"] = i
    counts = {
        "publishes": sum(1 for st in steps if st["op"] == "publish"),
        "repulls": sum(1 for st in steps if st["op"] == "repull"),
    }
    return steps, counts


def build_plan(state: dict, mod: int = MOD, max_forward: int | None = None,
               exhaustive_serials: bool | None = None) -> dict:
    """根据当前实况与剩余额度续排，返回方案视图（不修改状态）。"""
    stale = [s for s in state["slaves"] if s["answer"] != state["target_answer"]]
    remaining = {
        "publishes": max(0, state["quota"]["max_publishes"] - state["used"]["publishes"]),
        "repulls": max(0, state["quota"]["max_repulls"] - state["used"]["repulls"]),
    }
    if not stale:
        return {
            "goal_met": True,
            "feasible": True,
            "steps": [],
            "counts": {"publishes": 0, "repulls": 0},
            "remaining": remaining,
            "stuck_slaves": [],
            "summary": "所有从站返回的 A 地址均已等于主站当前地址，演练目标达成。",
        }

    found = _enumerate_plan(
        state, stale, remaining,
        mod=mod, max_forward=max_forward, exhaustive_serials=exhaustive_serials,
    )
    stuck = _stuck_views(stale)
    if found is None:
        return {
            "goal_met": False,
            "feasible": False,
            "steps": [],
            "counts": {"publishes": 0, "repulls": 0},
            "remaining": remaining,
            "stuck_slaves": stuck,
            "summary": (
                "在剩余额度与 32 位回绕窗口约束下，已找不到可让全部从站换区的操作序列。"
                "下列从站仍返回非主站地址；系统保留各站当前序列号与应答，不做自动变更。"
            ),
        }

    steps, counts = found
    return {
        "goal_met": False,
        "feasible": True,
        "steps": steps,
        "counts": counts,
        "remaining": remaining,
        "stuck_slaves": [],
        "summary": (
            f"按当前实况续排：建议 {len(steps)} 步完成修复，"
            f"其中普通发布 {counts['publishes']} 轮、整区重拉 {counts['repulls']} 次。"
            f"通知全部送达时方案成立；若执行中出现漏收/拒收，可再次按实况续排。"
        ),
    }


def session_summary(state: dict) -> dict:
    """供页面/脚本使用的简短结论。"""
    return {
        "session_id": state["session_id"],
        "fqdn": state["fqdn"],
        "target_answer": state["target_answer"],
        "goal_met": state["plan"]["goal_met"],
        "feasible": state["plan"]["feasible"],
        "used": copy.deepcopy(state["used"]),
        "quota": copy.deepcopy(state["quota"]),
        "remaining": state["plan"]["remaining"],
        "stuck_slaves": state["plan"]["stuck_slaves"],
    }
