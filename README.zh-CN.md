# Duolingo Chess Skill & 独立自动下棋工具

[English](./README.md) | **简体中文** | [Français](./README.fr.md)

一套 **「终端独立高速运行 + 可复用 Agent Skill」二合一** 的 Duolingo 国际象棋自动化项目，支持排位随机对局、奥斯卡 AI 对战与**每日谜题破解**，基于前置应用 **[Pinky](https://github.com/DIYgod/pinky) MCP**、本地像素与棋子轮廓识盘及常驻 **Stockfish** UCI 引擎构建。

> **环境与前置依赖说明**
> - **构建与验证环境**：本项目基于 **Mac + iPhone** 环境构建与实测（macOS 运行 Pinky 与 Stockfish，连接真机 iPhone 上的 Duolingo iOS 客户端）。
> - **前置应用**：必须先安装并配置 **[Pinky](https://github.com/DIYgod/pinky)**（`Pinky.app`）。Pinky 提供本地 stdio MCP 服务与实时可视化监管，你在电脑窗口里可以随时查看每一步操作、批准授权或点击 Stop 接管手机。
> - **推荐使用方式**：强烈建议在 **Antigravity** 等 Agent Harness 中以 Skill 形态运行本项目。常规对局仍由本地零 Token 脚本极速执行，同时依托 Harness 具备更强的**遇问题自修复能力**——当遇到 Duolingo 新活动弹窗、未知主题或偶发 `AMBIGUOUS` 识别异常时，Agent 可直接看图接管、纠偏局面甚至即时修复脚本与模板。
> - **暂不自动安装**：本仓库将 `SKILL.md` 与脚本保留在项目目录内，不会改动 `~/.agents/skills` 或 `~/.gemini`。当你需要注册为全局 Skill 时，手动执行一次 `./install-skill.sh` 即可。

---

## 项目结构

```text
duolingo-chess-skill/
├── SKILL.md                   # Agent Skill 入口（符合 Antigravity / Agent Skills 规范）
├── references/
│   └── sop.md                 # UI 状态机、Agent 兜底模板、每日谜题、兵升变与异常排障手册
├── scripts/
│   ├── chess_engine.py        # 动态标定 + 深浅色识盘 + 16×16 棋子轮廓 FEN 识别 + 自愈恢复 + 常驻 Stockfish/Ponder
│   ├── pinky_mcp.py           # 零第三方依赖的 Pinky stdio JSON-RPC 2.0 客户端（元素/OCR/Toast/截图解析）
│   └── auto_play.py           # 独立挂机主程序（随机/奥斯卡对局、每日谜题破解、中局接管、冷却检测）
├── tests/                     # 单元测试（合成棋盘、FEN 识别、Mock MCP 服务、UI 状态机）
└── install-skill.sh           # 可选安装脚本（软链接或复制到 ~/.agents/skills/duolingo-chess）
```

### 核心特性

- **零 Token 极速独立运行**：`scripts/auto_play.py` 通过 stdio 直连本地 Pinky MCP，无大模型往返延迟，单步识别 + 算步 + 落子约 `1~2s`，彻底避免执黑 20 秒首步超时判负。
- **常驻 Stockfish + 后台 Ponder 预思考**：单进程复用 Stockfish，在对手思考期间后台预计算应对主变，命中即 `0ms` 秒回。
- **动态棋盘标定 & 多分辨率自适应**：基于逐行棋盘格交替校验自动检测 8×8 棋盘边界，兼容深/浅色主题、常规对局（`y0≈832`）与浅色低对比度每日谜题（`y0≈930`）布局，也支持 `--board-y0` 手动指定。
- **每日谜题与多题连解（`--mode puzzle`，不限残局与步数）**：通过外边界 BFS 轮廓提取实现分辨率/主题无关的 16×16 棋子类型（`P/N/B/R/Q/K`）本地识盘与任意残局 FEN 还原（支持对局首盘自动学习真机模板、`learn_templates` 单独学习及 `--fen`/`--color` 手动覆盖），结合将军合法性校验与待升变兵启发式自动判断黑白方向（首步未落子时支持自动翻转视角重解与重试上限保护），由 Stockfish 动态求解任意步数的将杀或战术得子路线，并复用 `GameTracker.step()` 逐手应着直至破解完成；支持搭配 `--games N` 连续破解多道课程/谜题。
- **断帧自愈恢复 & 中局接管**：遇到动画滑帧或识别 `AMBIGUOUS` 时，`GameTracker.recover_from_board()` 会先回溯 1–4 半回合纠偏，必要时自动回退至全盘视觉 FEN 重建并无缝续打；同时支持 `--mode current` 直接接管进行中的对局（可选 `--init-moves` 注入已有走法）。
- **混合落子策略（零掉子）**：单格移动（周围 8 格）、马跳（`1×2`/`2×1`，无中途合法落点）与开局直推两格采用快速 `phone_drag`；长距离滑行（后/车/象）、王车易位、升变与重试自动切换为 `phone_batch` 双次点击，杜绝 iOS 长距离拖子中途掉落。
- **三层水平升变校验与 UI 鲁棒性**：适配 Duolingo 真实的棋盘内水平 `"兵升变"` / `"Promote"` 弹窗（按三层兜底从左到右点选 Q/R/B/N：棋盘内无障碍按钮 → 限定棋盘垂直区域的 OCR 标题锚点 `< 1 px` 实测偏移 → 几何边界裁剪坐标，支持升后与低升变，避免棋盘上方课程提示误触发，并在点击后二次校验弹窗关闭、未关自动重试）；支持 `toast:` 与无坐标节点解析、过滤静态表扬标题防误点、大厅开局坐标重试、战后/谜题弹窗自动跳过（避开分享与复盘）、`RETRY_LAST` 重试、匹配冷却识别及 `Ctrl+C` 强制 `phone_release`。

---

## 环境准备（Mac + iPhone）

1. **在 Mac 上安装并连接 [Pinky](https://github.com/DIYgod/pinky)**：
   - 安装并启动 `Pinky.app`（默认二进制路径：`/Applications/Pinky.app/Contents/MacOS/Pinky`），通过数据线或同一 Wi-Fi 连接已解锁的 iPhone。
2. **安装 Stockfish**：
   ```bash
   brew install stockfish
   ```
3. **Python 3.10+ 与 Pillow**（无需额外安装第三方 Python 依赖）：
   ```bash
   python3 -c "import PIL; print(PIL.__version__)"
   ```

---

## 用法一：终端直接独立运行（最快、零 Token）

```bash
# 连打 3 局随机对手（默认混合落子 + 后台预思考 + 每步 150ms）
python3 scripts/auto_play.py --games 3 --mode random

# 冲段模式：一直打到累计赢够 2 局为止
python3 scripts/auto_play.py --wins 2 --mode random --movetime 150

# 挑战奥斯卡 AI（支持 --skill-level 0..20 调棋力与 --human-delay 拟人延迟）
python3 scripts/auto_play.py --games 1 --mode oscar --skill-level 15 --human-delay 0.5,1.5

# 进入并自动破解今日每日谜题（支持 --games N 连续求解课程中的多道谜题）
python3 scripts/auto_play.py --mode puzzle
python3 scripts/auto_play.py --mode puzzle --games 5

# 若今日已破解可加 --replay-puzzle 重玩，或手动传入已核对的 FEN / 执子方
python3 scripts/auto_play.py --mode puzzle --replay-puzzle
python3 scripts/auto_play.py --mode puzzle --fen "<FEN>" --color w

# 接管 iPhone 屏幕上已经开局的棋局（支持 --dry-run 仅算步不点击，或用 --init-moves 续接）
python3 scripts/auto_play.py --mode current --dry-run
python3 scripts/auto_play.py --mode current --init-moves "e2e4 e7e5 g1f3"

# 查看全部命令行参数
python3 scripts/auto_play.py --help
```

### 识盘与引擎 CLI 工具（`scripts/chess_engine.py`）

可用于单图棋盘标定、Agent 兜底步进，或为当前机型/主题缓存精确棋子模板：

```bash
python3 scripts/chess_engine.py calibrate /path/to/board.jpg --screen-w 1170 --screen-h 2532
python3 scripts/chess_engine.py learn_templates /path/to/startpos.jpg
python3 scripts/chess_engine.py recognize /path/to/puzzle.jpg
python3 scripts/chess_engine.py sync_puzzle /path/to/puzzle.jpg 500
```

> 首次以独立脚本连接 Pinky 时，Pinky 会在 Mac 上弹出一次授权卡片，点击同意后脚本将自动继续；运行中可随时按 `Ctrl+C` 或在 Pinky 窗口点击 **Stop** 安全释放 iPhone。

---

## 用法二：安装为全局 Agent Skill（推荐在 Antigravity 等 Harness 中使用）

在 **Antigravity** 等支持 Agent Skills 的 Harness 中使用，既能享受独立脚本的高速与零 Token，又能在遇到 Duolingo UI 改版、奇葩活动弹窗或识别异常时由 Agent 自动接管并完成自修复。如需在任意新对话中通过自然语言（例如 *“帮我用 Duolingo 赢两盘随机棋”* 或 *“帮我解一下今天的 Duolingo 每日象棋谜题”*）自动调用本 Skill，执行一次安装脚本即可：

```bash
# 默认以软链接安装到跨运行时目录 ~/.agents/skills/duolingo-chess（随仓库更新自动生效）
./install-skill.sh

# 或安装到 ~/.gemini/config/skills/duolingo-chess
./install-skill.sh --target ~/.gemini/config/skills/duolingo-chess

# 如需复制文件而非软链接
./install-skill.sh --copy
```

---

## 本地测试

全部 22 项单元测试仅使用 Python 标准库 `unittest`、Pillow 与本地 Stockfish（不会操作你的 iPhone）：

```bash
python3 -m unittest discover -s tests -v
```

---

## 免责声明

本项目与 Agent Skill 仅作技术学习与个人自动化辅助用途。用户使用本工具或 Skill 所产生的一切行为及后果均由用户自行承担，与开发者无关。本项目仅用于协助具备相应棋力的用户快速提升 Elo 分以匹配自身实际段位，**而非用于作弊或破坏公平竞技**。请遵守 Duolingo 及相关平台的服务条款与社区规范。

---

## 许可证

[MIT](./LICENSE)
