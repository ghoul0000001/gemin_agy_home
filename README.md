# Gemini 多账号隔离

在 cockpit 里切号，各账号自动加载独立的 Gemini / Antigravity 环境、独立的代理出口，互不污染。Codex 走固定出口，不受切号影响。

---

## 它解决什么问题

多个 Gemini 账号共用一套 `~/.gemini` 配置时，切号会互相覆盖令牌、会话和出口 IP。典型症状是「明明切了号，流量还从上一个账号的 IP 出去」，而且没有任何报错。

本工程把每个账号的配置和会话放进独立目录，用目录联接（junction）按当前账号切换指向；同时在 Clash 里为每个账号建独立出口组，并保证**规则失效时硬阻断而不是静默降级**。

---

## 架构

```
cockpit 切号
    │
    ▼
gemini_daemon.py  每 1 秒轮询 ~/.cockpit_tools/current_account.json
    │
    ├─ 重指目录联接   ~/.gemini/config          → ~/.gemini-profiles/N/gemini-config
    │                 ~/.gemini/antigravity-cli → ~/.gemini-profiles/N/agy-home
    ├─ 对齐令牌       搬移当前账号的 OAuth 令牌，清掉他人副本
    └─ 切换出口组     GEMINI-ACTIVE → GEMINI-N
```

Clash 侧注入 7 个代理组和 70 条规则（走 mihomo API 热重载，不重启内核、不动订阅）：
51 条指向 `GEMINI-ACTIVE`、6 条指向 `CODEX-FIXED`、13 条 Fail-Closed 守卫。

| 组 | 作用 |
|---|---|
| `GEMINI-1` … `GEMINI-5` | 5 个账号各自的出口，可在 Verge 里随时改选节点 |
| `GEMINI-ACTIVE` | 总开关，由守护进程随切号自动指向 `GEMINI-N` |
| `CODEX-FIXED` | Codex 固定出口，切 Gemini 账号不会碰到它 |

代理组成员用 `include-all` + `exclude-filter` 生成，**不硬编码节点名**，机场改名也不会失效。

每个出口组另有一个本地 SOCKS5 探测口，用于实测真实出口 IP：

| 账号 | 1 | 2 | 3 | 4 | 5 | Codex |
|---|---|---|---|---|---|---|
| 端口 | 7911 | 7912 | 7913 | 7914 | 7915 | 7916 |

---

## 四道安全机制

### 1. Fail-Closed 守卫

`clash/rules.example.yaml` 里有 13 条 `→ REJECT` 规则，插在 Codex 段之后、`GEOSITE,google` 之前。

平时它们被前面的 `GEMINI-ACTIVE` 规则完全遮蔽，**对流量零影响**。作用是：万一 Gemini 规则整段丢失（增强文件没挂上、订阅更新覆盖、有人误改），Google 流量会被直接阻断，而不是落到订阅自带的 `🧲 海外AI` —— 那样流量照样通，但出口已经换了，用户完全无感。

宁可连不上，也不串号。

### 2. panic 模式

`runtime_cfg.ensure()` 连续失败达 2 轮，就把内核切到阻断态：内置核心域名 + 现有专用规则全部改写为 `REJECT`，同时剥掉探测口。状态写 `logs/panic.json`，冷却 60 秒。故障排除后下一轮巡检自动重建并解除。

### 3. 节点手动优先

`PUT /configs` 热重载会把各组的节点选择重置成内核默认值。所以：

- **刚重载过**（20 秒内）→ 按 `nodes.json` 恢复
- **没重载却不同** → 判定为你在 Verge 里手动改的，**采纳并写回** `nodes.json`

改节点直接在 Clash Verge 里选即可，会自动保存。`nodes.json` 保留 `_previous` 可回退。

### 4. 陈旧连接清理

mihomo 在连接**建立那一刻**就绑定了出口节点，之后改组的选择不会让已存在连接改道。Google GCM 的 `mtalk.google.com` 长连接能活数小时——曾实测抓到存活 170 分钟仍走旧节点的连接。

所以节点变更后，守护进程会主动 `DELETE /connections/{id}` 掐掉走错出口的连接，让客户端按正确节点重连。

---

## 安装

### 前提

- Windows 10/11
- Python 3.8+（监控面板需要带 `tkinter` 的版本）
- [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev) 已安装并至少启用一个订阅
- cockpit_tools 已安装并登录

### 步骤

```bash
git clone https://github.com/ghoul0000001/gemin_agy_home.git
cd gemin_agy_home
python install.py --dry-run     # 先演练，确认无误
python install.py               # 正式安装
```

> **安装前必须完全退出 Clash Verge（含右下角托盘图标）。**
> Verge 运行时把 `profiles.yaml` 放在内存里，退出时会整体回写，把安装脚本写入的增强文件条目冲掉。预检发现 Verge 在运行会直接中止。

`install.py` 分 6 个阶段，任何一步失败即停，不会留下半成品：

| 阶段 | 做什么 |
|---|---|
| 0 环境预检 | 校验系统、Python、Verge、cockpit；确认 Verge 已退出 |
| 1 部署脚本 | 复制 `bin/` 到 `%USERPROFILE%\.gemini-profiles\bin` |
| 2 账号注册表 | 交互填写账号，或用 `--accounts-json` 免交互 |
| 3 Clash 增强文件 | 写入 groups / rules 两个增强文件并挂到当前订阅（先备份、回读校验） |
| 4 热注入内核 | 调 `ensure()` 注入组与规则，用真实选择生成 `nodes.json` |
| 5 自启与启动器 | 生成开机自启 VBS 和桌面一键启动器 |

常用参数：

| 参数 | 作用 |
|---|---|
| `--dry-run` | 只演练，不写任何文件 |
| `--check` | 只做环境预检 |
| `--accounts-json FILE` | 从 JSON 读账号列表，免交互 |
| `--with-browser` | 额外安装 Camoufox 浏览器隔离 |
| `--force` | 覆盖已存在的 `profiles.json` |
| `--skip-clash` / `--skip-autostart` | 跳过对应阶段 |

### 装完之后

1. 重新打开 Clash Verge，确认订阅已启用
2. 在 cockpit 里登录第一个账号，守护进程会自动建好联接
3. 双击桌面 `start-gemini-monitor.vbs` 启动守护进程与监控面板
4. 在 Verge 里为 `GEMINI-1..5` 各选一个节点（会自动保存到 `nodes.json`）

自检：

```bash
python "%USERPROFILE%\.gemini-profiles\bin\verify.py" --ip
```

---

## 日常使用

| 操作 | 做法 |
|---|---|
| 切账号 | 在 cockpit 里切，1 秒内自动联动 |
| 改某账号的出口节点 | 在 Verge 里直接选，自动保存 |
| 启动守护进程 + 面板 | 双击桌面 `start-gemini-monitor.vbs` |
| 启动隔离浏览器 | 双击桌面 `gemini-browser-current.vbs`（当前账号）或 `gemini-browser-pick.vbs`（选号） |

面板每 2 秒刷新状态、30 秒查节点与规则、60 秒实测各账号出口 IP。异常时状态灯变色并弹原生 Toast 通知，同类告警去重只弹一次，恢复后发「已恢复」。

面板监控项：账号与出口链路、守护进程、目录联接、令牌归属、探测端口、规则数、Fail-Closed 状态、出口 IP 重复。

---

## 目录结构

```
~/.gemini-profiles/          运行态目录（不在仓库里）
├── bin/                     脚本
├── 1/ … 5/                  各账号数据
│   ├── gemini-config/
│   └── agy-home/            含 OAuth 令牌与会话
├── _skeleton/               新账号骨架
├── logs/                    daemon.log / panic.json / *.pid
├── profiles.json            账号注册表
└── nodes.json               各组节点记录

~/.gemini/                   IDE 实际读取的位置（联接，指向当前账号）
├── config
└── antigravity-cli
```

---

## 仓库结构

```
bin/
  gemini_daemon.py     守护进程：切号联动 + 自愈
  runtime_cfg.py       Clash 注入、Fail-Closed、panic、节点策略、陈旧连接
  gemini_probe.py      只读状态采集（三层节奏）
  gemini_monitor.py    tkinter 实时面板
  gemini_toast.py      原生 Windows Toast
  mihomo_api.py        mihomo 命名管道 / HTTP 客户端
  junction.py          目录联接（ctypes 直发 FSCTL_SET_REPARSE_POINT）
  pyenv.py             自动定位 pythonw，面板强制要求带 tkinter
  verify.py            全量体检（项数随环境与参数变化，退出码 0=全通过）
  verify-switch.py     真实切号演练
  gemini-browser.py    Camoufox 隔离浏览器
clash/
  groups.example.yaml  代理组定义
  rules.example.yaml   51 条 Gemini 规则 + 6 条 Codex 规则 + 13 条守卫
config/
  profiles.example.json
  nodes.example.json
install.py
```

---

## 已知约束

- **仅 Windows。** 依赖目录联接、mihomo 命名管道、WinRT Toast。
- **热注入只进内核内存。** Verge 磁盘上的 `clash-verge.yaml` 不会同步更新，所以守护进程停了就无人补齐——此时重启 Verge 会让兜底规则落回 `🧲 海外AI`。这正是 Fail-Closed 守卫存在的原因。
- **`.vbs` 必须纯 ASCII。** VBScript 按系统 ANSI 代码页读文件，UTF-8 中文注释会直接导致语法错误（报「缺少对象: 'sh'」）。
- **`mklink /J` 在部分环境下会把绝对路径误解析成开关**（报 `无效开关 - "Users"`），所以改用 ctypes 直接下发 `FSCTL_SET_REPARSE_POINT`。
- **Camoufox 浏览器包约 1.3GB**，下载容易断流。可以自行下载 zip 后用
  `~/.gemini-profiles/_browser/install_from_local.py <zip路径>` 安装（仓库里是 `browser/install_from_local.py`）。

---

## 凭据安全

仓库只含代码与脱敏模板。以下内容由 `.gitignore` 排除，**永远不会进 Git**：

账号数据目录、OAuth 令牌、`.env`、`*.key`、Clash 订阅 URL（含 token）、浏览器环境与 profile、运行时状态与日志。

`profiles.json` / `nodes.json` / Clash 运行时配置只以 `*.example.*` 模板形式入库。
