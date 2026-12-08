# DNS 主站恢复修复演练台（Flask）

内网域名主 DNS 从备份恢复后，部分从站仍返回旧地址。本项目是一个**本地、纯模拟**的
修复演练网页：只演练**一个区的一条 A 记录**，录入主站与最多三台从站的
站点地址和 SOA 序列号，按 RFC 1982 的 32 位回绕规则模拟
“普通发布 + NOTIFY”与“整区重拉（AXFR）”两类修复操作，逐步展示各站序列号与
应答地址，并按实况和剩余额度自动续排；无解时明确列出仍返回旧地址的从站且保留当前应答。

> 演练不发送任何真实 DNS/NOTIFY/AXFR 报文，所有状态保存在服务进程内存中。

## 需求对照

| 需求 | 实现 |
|---|---|
| Flask 本地修复演练页 | `dnsdrill/web.py` + `templates/index.html` + `static/app.js`（原生 JS，无构建） |
| 单区单条 A 记录、主站 + 最多 3 从站 | 表单固定 3 行从站（可启用/停用），服务端校验 ≤3、至少 1 台 |
| 录入各站地址与 SOA 序列号 | 主站/从站均含“站点地址（DNS 服务器标识）”与 32 位序列号，另录当前 A 应答 |
| 普通发布改主站序列号，收到且认可新号的从站才换区 | `apply_publish`：主站先过回绕窗口；逐从站按“主站新号 vs 本机旧号”再比较，通过才采用主站当前区 |
| 主站改号与从站接收均按 32 位回绕，前进量 1..2³¹−1 | `engine.wrap_delta / in_forward_window`，两处独立校验，越界返回 400 且不变更状态 |
| 一台从站整区重拉、直接采用主站当前区 | `apply_repull`：无条件对齐主站当前序列号与 A 应答，不做回绕比较 |
| 值班员设定额度：≤2 轮发布、≤1 次重拉 | 表单额度输入框（0–2 / 0–1），服务端硬校验，计数与余量实时显示 |
| 给出修复步骤并显示两类操作各用几次 | 续排方案卡片含具体序列号/目标站/Δ 预期与“执行此步”；额度徽章 + 统计卡片显示已用/限额 |
| 逐步执行、模拟从站漏收通知 | 每次发布可为每台从站勾选“模拟漏收”；时间线记录每站 received/accepted/Δ/前后值 |
| 每步显示各站序列号和应答地址 | 态势表每步重渲染；时间线逐条列出 `旧 serial → 新 serial`、`旧应答 → 新应答` |
| 按实况与剩余额度续排 | 每次操作后 `build_plan` 用有界 DFS 重算；“重新规划”按钮拉取最新状态 |
| 无解时指出旧地址从站、保留当前应答 | 方案 `feasible=false` + `stuck_slaves`；规划只读，失败的比较/操作不修改任何状态 |
| Docker Compose 启动并附回绕样例 | `Dockerfile`、`docker-compose.yml`（含健康检查）；页面一键载入回绕/无解样例；`examples/` |
| 交付前自测回绕与漏收后续排 | 24 项 unittest、22 项 HTTP 端到端自测、20 项 jsdom 真实页面交互冒烟（见下文“实测结果”） |

## 目录结构

```
/workspace
├── Dockerfile                 # python:3.11-slim + gunicorn（单 worker/gthread）
├── docker-compose.yml         # 端口 8000:8000 + 健康检查
├── requirements.txt           # Flask 3.1.3 / gunicorn 23.0.0
├── .dockerignore
├── README.md
├── dnsdrill/
│   ├── __init__.py
│   ├── engine.py              # 纯逻辑：回绕运算、校验、操作、续排 DFS（无框架依赖）
│   ├── presets.py             # 默认 / 回绕 / 无解 三套样例
│   ├── web.py                 # Flask 应用工厂与 JSON API、内存会话存储
│   ├── templates/index.html   # 单页界面（中文）
│   └── static/
│       ├── app.js             # 表单、回绕预演、漏收勾选、渲染与交互
│       └── styles.css
├── tests/
│   ├── test_engine.py         # 回绕边界、完整剧本、无解、额度、小模数穷举对拍（24 项中的 18 项）
│   └── test_web_api.py        # Flask test client 页面/资源/API 链路（6 项）
├── scripts/
│   └── selftest_web.py        # 纯标准库 HTTP 自测（可自建服务或对接 --base-url），22 项
└── examples/
    ├── wrap_example.json      # 回绕样例 POST body
    ├── no_solution_example.json
    └── wrap_walkthrough.md    # 回绕样例逐步走查与 curl
```

## 快速开始

### 方式一：Docker Compose（推荐交付方式）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
# 停止：docker compose down
```

Compose 会构建镜像并以 gunicorn 启动 `dnsdrill.web:create_app()`，
容器内健康检查访问 `/api/health`。页面上点击 **“载入 32 位回绕样例”** 即可开始演练。

### 方式二：本地直接运行（需要 Python 3.11+）

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 开发服务器
python -m dnsdrill.web                 # 监听 0.0.0.0:8000（可用 PORT 改端口）

# 或与容器相同的 gunicorn 入口
gunicorn -w 1 -k gthread --threads 8 -b 0.0.0.0:8000 'dnsdrill.web:create_app()'
```

> 演练会话存于进程内存，因此 gunicorn 固定 **1 个 worker**（多线程处理请求）；
> 重启进程会清空会话，重新创建即可。

## 页面操作流程

1. **① 录入参数**：填写区名、A 记录名、主站当前正确应答、旧地址（对照用）；
   设置额度（普通发布 0–2 轮、整区重拉 0–1 次）；填写主站与最多 3 台从站的
   名称、站点地址、SOA 序列号、当前应答。也可一键载入三套样例。
2. **创建会话**：服务端校验后返回当前态势与首条续排方案。
3. **② 当前态势**：表格显示各站序列号、应答地址、对齐状态与最近一步结果；
   额度徽章显示两类操作已用/限额。
4. **③ 续排方案**：给出编号步骤（发布建议号 + 每台从站的预期 Δ/是否换区，
   或指定某台整区重拉），并标注本方案两类操作计数与剩余额度；可点“执行此步”。
5. **④ 逐步执行**：
   - 普通发布：输入新序列号，输入框下方实时按当前各站序列号预演
     主站 Δ 与每台从站“接收换区 / 回绕拒收 / 模拟漏收”；勾选漏收的从站后执行。
   - 整区重拉：下拉选择一台从站执行（额度最多 1 次）。
6. **⑤ 步骤指引与统计**：标准处置清单 + 两类操作实际计数 + 复制结论摘要。
7. **⑥ 执行记录**：时间线按步列出每站的序列号前后值、Δ、应答前后值与原因。

## 核心规则与规划算法

- **回绕比较（RFC 1982）**：`Δ = (new − old) mod 2³²`；合法前进当且仅当
  `1 ≤ Δ ≤ 2³¹−1 = 2147483647`。`Δ = 2³¹`（半个环）不合法，例如
  `0 → 2147483648` 被拒，而 `2147483647 → 2147483648` 的 Δ=1 合法。
- **普通发布的两次比较**：① 新号相对**主站当前号**必须在窗口内（否则整步拒绝、
  不计数、不变更）；② 通知送达后，每台从站用新号相对**自己当前序列号**比较，
  通过才把本机区切换为主站当前区（序列号=新号、应答=主站目标地址）。
  漏收或拒收的从站保持原序列号与应答。
- **整区重拉**：跳过序列号比较，目标从站直接变为“主站当前序列号 + 主站应答”。
- **续排 DFS**：未对齐从站 ≤3、剩余操作 ≤3 步，规划器在状态空间内做有界搜索；
  发布候选号取各回绕弧端点（覆盖集合只在端点处变化），并允许“过渡跳号”
  （本轮不覆盖旧站、仅前移主站基线，用于化解半环两侧的窗口冲突）；
  按 `(总步数, 发布数, 重拉数)` 选最优方案。每次操作后用真实状态重新规划，
  因此漏收/拒收后能自动续排。
- **无解判定**：剩余额度内 DFS 找不到全对齐序列时，返回 `feasible=false` 与
  全部仍未对齐的从站清单（id/名称/地址/序列号/当前应答）；规划本身不写状态。

## HTTP API（页面 `app.js` 调用的同一套接口）

| 方法与路径 | 说明 |
|---|---|
| `GET /` | 演练页 |
| `GET /static/app.js`、`/static/styles.css` | 前端资源 |
| `GET /api/health` | 健康检查 |
| `GET /api/presets` / `GET /api/presets/<name>` | 样例列表 / `default`、`wrap`、`no-solution` |
| `POST /api/sessions` | 创建会话，body 为配置 JSON；201 返回完整状态（含 `plan`） |
| `GET /api/sessions/<sid>` | 读取当前状态与最新方案 |
| `POST /api/sessions/<sid>/publish` | `{"serial": <int|str>, "misses": ["s3", ...]}`；失败 400 `{error,code,field}` |
| `POST /api/sessions/<sid>/repull` | `{"slave_id": "s3"}` |

错误码：`serial_window_rejected`（回绕窗口）、`quota_exhausted`（额度）、
`unknown_slave`、`not_found`、配置校验 400（含 `field`）。

## 回绕样例剧本（详见 `examples/wrap_walkthrough.md`）

- 主站 `4294967290`（2³²−6）恢复后服务 `10.10.8.8`；三台从站仍返回
  `10.0.0.66`，序列号分别为 `4294967293`、`100`、`4294967295`。
- **首排推荐**：一轮发布新号 `101`，对四个旧号 Δ 分别为 107/104/1/102，
  三台从站全部换区（发布 1 次、重拉 0 次）。
- **漏收续排剧本**：先手工发布 `3` 并勾选 ns4(s3) 漏收 → ns2 Δ=6 换区、
  ns3(serial=100) 对 3 的 Δ=4294967199 拒收、ns4 漏收；系统续排发布 `101`
  （对当前主站 3 的 Δ=98，对 ns3 Δ=1，对 ns4 Δ=102）→ 全部对齐；
  最终计数 **发布 2/2 轮、重拉 0/1 次**。
- **无解样例**：主站 0 vs 从站 `2147483648`（2³¹），额度 1 发布/0 重拉，
  两弧不相交，页面列出该从站并保留 `172.16.0.99`。

## 自测与实测结果（本次交付环境实际执行）

运行环境：Linux + Python 3.11.2；沙箱内无 Docker CLI / daemon，故未实际
`docker compose build`，但用与 Dockerfile 完全相同的 gunicorn 命令
（`-w 1 -k gthread --threads 8 -b 0.0.0.0:8000 dnsdrill.web:create_app()`，
依赖版本同为 Flask 3.1.3 / gunicorn 23.0.0）在本地 8011 端口验证通过。

1. **单元/API 测试**：`PYTHONPATH=/workspace:/tmp/pyroot/... python3 -m unittest discover -s tests`
   → `Ran 24 tests ... OK`。覆盖：回绕边界（含 Δ=2³¹ 非法、2³¹−1→2³¹ Δ=1 合法）、
   序列号解析、回绕样例完整漏收续排、整区重拉、额度与配置校验、无解保留应答、
   以及规划器在 mod=8/16/128 下与独立穷举 BFS 对拍（600+ 随机配置，
   端点候选求解器与穷举扫描一致）。
2. **HTTP 端到端自测**：`python3 scripts/selftest_web.py`（内置 WSGI 服务）
   与 `--base-url http://127.0.0.1:8011`（对接 gunicorn）均为
   **22/22 项通过**：页面/JS/CSS/健康检查、回绕首排 101、发 3 + s3 漏收的
   三种结局与 Δ 值、续排 101 全对齐、操作计数 2/0、无解面板与应答保留、
   非法回绕号 400、404、非法 IPv4 400。
3. **真实页面 DOM 冒烟**：用 jsdom 加载 gunicorn 上的真实 `/` 与真实
   `static/app.js`（`runScripts: dangerously`），模拟点击样例按钮、提交表单、
   填序列号、勾选漏收、点方案“执行此步”、再载入无解样例 → **20/20 通过**，
   包括预演提示 `Δ=9`、两行标红、时间线 Δ=4294967199、最终四行应答全为
   `10.10.8.8`、计数卡片 `2 / 限额 2 轮` 与 `0 / 限额 1 次`、无解面板列出
   `172.16.0.99 / 2147483648`。
4. **其他核对**：`node --check static/app.js` 通过；`python -m compileall` 通过；
   `docker-compose.yml` 经 YAML 解析校验，服务/健康检查字段完整；
   `python -m dnsdrill.web` 开发入口与 gunicorn 入口 `GET /` 均返回 200。

## 未完成项与限制（如实说明）

- **未在本机执行 Docker 构建**：交付沙箱没有 `docker`/`docker compose` 且无
  `/var/run/docker.sock`，无法实际构建镜像；Dockerfile/compose 已按标准写法
  提供并用同版本依赖、同 gunicorn 入口在宿主 Python 上完成等价运行验证。
  在有 Docker 的环境执行 `docker compose up --build` 即可，如遇基础镜像拉取
  网络问题需配置镜像源。
- **纯模拟，不接触真实 DNS**：没有真实的 NOTIFY/AXFR/53 端口报文、没有
  实际解析器（如 BIND/Unbound）对接；“接收/换区”是对规则后果的状态仿真，
  用于演练决策与回绕计算教学。
- **会话为进程内存态**：无持久化、无登录鉴权；按演练台定位刻意保持简单，
  因此 Compose 固定单 worker；多实例/重启不保留会话。
- **地址校验限于 IPv4**：A 记录应答按 IPv4 校验；站点“地址”为自由文本
  （可填 `IP:port` 或主机名），未做 DNS 名称解析。
- **漏收由操作员主动勾选模拟**：不内置随机丢包；每次发布可独立选择漏收的从站，
  以便确定性地复现和评分。
- 未做移动端专项视觉测试（CSS 有响应式断点），也未引入前端框架/构建链。
