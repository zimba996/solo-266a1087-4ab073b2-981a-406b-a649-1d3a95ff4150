# 回绕样例走查（32 位 RFC 1982）

样例数据见 [`wrap_example.json`](wrap_example.json)，网页上点 **“载入 32 位回绕样例”**
即可一键填表；也可以用下面的 curl 逐步复现（先按 README 启动服务，默认 `http://127.0.0.1:8000`）。

## 样例背景

- 区记录：`vpn.corp.lab` 的 A 记录；主站备份恢复后正确应答 `10.10.8.8`。
- 三台从站都仍返回旧地址 `10.0.0.66`，但 SOA 序列号基线各不相同：

| 站点 | 地址 | 当前序列号 | 当前应答 |
|---|---|---:|---|
| 主站 ns1（备份恢复） | `10.10.0.1:53` | `4294967290`（=2³²−6） | `10.10.8.8` |
| 从站 ns2 | `10.10.0.2:53` | `4294967293`（=2³²−3） | `10.0.0.66` |
| 从站 ns3 | `10.10.0.3:53` | `100` | `10.0.0.66` |
| 从站 ns4 | `10.10.0.4:53` | `4294967295`（=2³²−1） | `10.0.0.66` |

额度：普通发布 2 轮、整区重拉 1 次。

## 回绕规则速算

Δ(old→new) = (new − old) mod 2³²，合法前进窗口为 `1 ≤ Δ ≤ 2³¹−1 = 2147483647`。

- `4294967290 → 5`：Δ = 11（越过 0 回绕，合法）。
- `0 → 2147483648`（=2³¹）：Δ = 2147483648，**超过窗口 1**，非法——“半个环”不算前进。
- `2147483647 → 2147483648`：Δ = 1，合法（线性大小关系在这里会骗人）。

## 推荐路径（一轮发布全部修复）

系统首排会给出新号 **101**，它相对四个旧号的 Δ 分别为：

| 旧号 | 新号 | Δ | 结论 |
|---:|---:|---:|---|
| 主站 4294967290 | 101 | 107 | 主站改号合法 |
| ns2 4294967293 | 101 | 104 | 从站认可、换区 |
| ns3 100 | 101 | 1 | 从站认可、换区 |
| ns4 4294967295 | 101 | 102 | 从站认可、换区 |

```bash
BASE=http://127.0.0.1:8000
SID=$(curl -s -X POST "$BASE/api/sessions" -H 'Content-Type: application/json' \
  -d @examples/wrap_example.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')

# 查看首排方案（steps[0].serial 应为 101，covers 为 s1/s2/s3）
curl -s "$BASE/api/sessions/$SID" | python3 -m json.tool | sed -n '/"plan"/,/^}/p'

# 执行推荐的一轮发布（通知全部送达）
curl -s -X POST "$BASE/api/sessions/$SID/publish" -H 'Content-Type: application/json' \
  -d '{"serial": 101}' | python3 -c 'import json,sys; s=json.load(sys.stdin);
print("goal:", s["plan"]["goal_met"], "used:", s["used"]);
[print(x["id"], x["serial"], x["answer"]) for x in s["slaves"]]'
```

预期：三台从站序列号都变为 `101`、应答都变为 `10.10.8.8`；统计为发布 1/2 轮、重拉 0/1 次。

## 漏收后续排演练（网页推荐操作路径）

在网页上可以刻意走出“先失败、再续排”的路径；对应自动化自测见
`scripts/selftest_web.py` 与 `/tmp` 之外的仓库测试 `tests/`。

1. 创建回绕样例会话后，在“普通发布”面板把新序列号填为 `3`，
   勾选 **从站 ns4（s3）模拟漏收**，执行发布。
   - 主站 `4294967290 → 3`：Δ = 9，合法；
   - ns2 `4294967293 → 3`：Δ = 6，接收换区（serial=3，应答 `10.10.8.8`）；
   - ns3 `100 → 3`：Δ = `4294967199 = 2³²−97`，超出窗口，**回绕拒收**，保留 `100 / 10.0.0.66`；
   - ns4 漏收 NOTIFY，保持 `4294967295 / 10.0.0.66`。
2. 页面按实况续排（剩余 1 轮发布 + 1 次重拉），推荐第二轮发布 **101**：
   相对当前主站 `3` 的 Δ = 98；对 ns3(100) Δ = 1；对 ns4(4294967295) Δ = 102，均合法。
3. 点方案卡片上的“执行此步”（或手工填 101、不勾漏收），两台从站全部换区。
   最终统计：**普通发布 2/2 轮，整区重拉 0/1 次**。

对应 curl：

```bash
# 第一步：发 3，模拟 s3（ns4）漏收
curl -s -X POST "$BASE/api/sessions/$SID/publish" -H 'Content-Type: application/json' \
  -d '{"serial": 3, "misses": ["s3"]}' > /tmp/step1.json
python3 - <<'PY'
import json
s = json.load(open('/tmp/step1.json'))
for r in s['history'][-1]['data']['results']:
    print(r['id'], r['reason'], 'delta=', r['delta'], '->', r['answer_after'])
print('next plan:', [(x['op'], x.get('serial'), x.get('covers')) for x in s['plan']['steps']])
PY

# 第二步：按续排发 101
curl -s -X POST "$BASE/api/sessions/$SID/publish" -H 'Content-Type: application/json' \
  -d '{"serial": 101}' | python3 -c 'import json,sys; s=json.load(sys.stdin);
print("goal:", s["plan"]["goal_met"], "used:", s["used"])'
```

## 无解样例

点 **“载入无解样例”**（数据见 [`no_solution_example.json`](no_solution_example.json)）：
主站序列号 `0`、唯一从站序列号 `2147483648`（2³¹），额度仅 1 轮发布、0 次重拉。
两条回绕允许弧 `[1, 2147483647]` 与 `[2147483649, 4294967295]` 不相交，
页面立即显示无解面板，列出该从站仍返回 `172.16.0.99` 并保留其当前应答；
此时即便手工发布 `1`，从站仍以 Δ=`2147483649` 拒收。

## 一键自动化自测

```bash
python3 scripts/selftest_web.py                 # 自动起临时 WSGI 服务，22 项检查
python3 scripts/selftest_web.py --base-url http://127.0.0.1:8000   # 对接 Compose/gunicorn
python3 -m unittest discover -s tests -v        # 24 项单元/API 测试（含小模数穷举对拍）
```
