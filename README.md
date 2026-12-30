# TroGuard 侵权与商标风险检测

用 TroGuard 检查 POD 印花、服装和跨境电商图片的版权、TRO、文字商标和图形商标风险。通过团队 API Key 调用，按团队盾石计费：版权检测 **5 盾石/张**、文本商标 **2 盾石/商品**、图形商标 **5 盾石/张**；支持本地图片路径/URL、单张、批量、多类型组合检测、长轮询和精简结果。

## 配置 API Key

1. 登录 <https://app.troguard.com/>，进入左侧「API Key」页创建 API Key（需要团队管理员或超级管理员；完整 Key 只显示一次）。
2. 配置到环境变量或本地文件：

```bash
export TROGUARD_API_KEY="trk_..."
# 或
mkdir -p ~/.config/troguard
printf '%s\n' 'trk_...' > ~/.config/troguard/api_key
chmod 600 ~/.config/troguard/api_key
```

3. 团队盾石不足时返回 402 `insufficient_credits`，到 <https://app.troguard.com/pricing> 充值。

## 使用（推荐：通用 CLI）

安装 Skill 后，智能体会优先调用 `scripts/troguard-mcp.py`，本地图片直接读取，不需要把 base64 放进上下文：

```bash
# 版权检测（本地图片；也支持 --image-url）
python3 scripts/troguard-mcp.py check --checks copyright --image ./pattern.png --wait-seconds 30 --compact

# 文本商标检测（每行一条商品文案）
python3 scripts/troguard-mcp.py check --checks trademark_text --text-file ./listings.txt --wait-seconds 30 --compact

# 图形商标检测（先截取/裁剪图形）
python3 scripts/troguard-mcp.py check --checks trademark_graphic --image ./logo.png --wait-seconds 30 --compact

# 多类型组合检测：返回同一个组合 batch
python3 scripts/troguard-mcp.py check --checks copyright,trademark_graphic,trademark_text \
  --image ./pattern.png --text-file ./listings.txt --wait-seconds 30 --compact

# 查询批次 / 余额 / 上传图片
python3 scripts/troguard-mcp.py get-batch <batch_id> --wait-seconds 30 --compact
python3 scripts/troguard-mcp.py balance
python3 scripts/troguard-mcp.py upload ./pattern.png
```

- 输出 JSON，包含批次状态、结果与余额；支持 `--wait-seconds`、`--compact`、`--classes` 等参数
- 结果枚举：`risk_level=high|medium|low`；`verdict=likely_infringing|possible_infringing|unlikely_infringing|inconclusive`；文本/图形 `tier=key|general|none|failed`
- 单张图片 ≤10MB，PNG/JPG/WebP，100x100–12000x12000；版权检测 1–200 张，图形 1–20 张，文本 1–500 条
- 旧版版权单接口脚本 `scripts/tro-check.py` 保留，输出完整报告并内嵌证据图片

## 安装

```bash
npx skills add mind6683b-a11y/troguard-skills@troguard
```

支持 Claude Code、Codex / OpenCode、Cursor、WorkBuddy 等兼容 Agent Skills 的工具。安装后直接发指令即可使用；WorkBuddy 也可以在技能市场导入 `troguard-workbuddy-skill.zip`。

## 本地 MCP 桥接（可选）

如果客户端支持本地 stdio MCP，可使用 `scripts/troguard-mcp.py` 连接远程 TroGuard MCP，图片工具支持直接传本机 `image_path` / `image_paths`（也支持 `image_url`），不需要把图片 base64 放进模型上下文。桥接脚本与 `tro-check.py` 共用同一个 API Key 来源：`TROGUARD_API_KEY` 或 `~/.config/troguard/api_key`。

```json
{
  "mcpServers": {
    "troguard": {
      "command": "python3",
      "args": ["/path/to/troguard-mcp.py"]
    }
  }
}
```

## 目录

```text
troguard/
├── SKILL.md
├── README.md
├── scripts/
│   ├── tro-check.py      # 旧版版权检测脚本 + 检测报告
│   └── troguard-mcp.py   # 本地 CLI（全类型检测）与 stdio MCP 桥接（支持 image_path）
└── references/
    └── api.md            # 接口、计费、错误
```

## 边界

- 只做图片侧风险筛查，不提供法律意见、诉讼代理或 TRO 应对方案。
- 不承诺覆盖所有权利来源；未命中不代表没有风险。
