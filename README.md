# TroGuard Image Infringement Check

用 TroGuard 检查 POD 印花、服装和跨境电商图片的版权与 TRO 侵权风险。通过团队 API Key 调用，按团队盾石计费（版权深度检测 **5 盾石/张**），支持单张和批量（1–200 张）。

## 配置 API Key

1. 登录 <https://app.troguard.com/>，进入「Agent」→「Agent Skill」页创建 API Key（需要团队管理员或超级管理员；完整 Key 只显示一次）。
2. 配置到环境变量或本地文件：

```bash
export TROGUARD_API_KEY="trk_..."
# 或
mkdir -p ~/.config/troguard
printf '%s\n' 'trk_...' > ~/.config/troguard/api_key
chmod 600 ~/.config/troguard/api_key
```

3. 团队盾石不足时返回 402 `insufficient_credits`，到 <https://app.troguard.com/pricing> 充值。

## 使用

```bash
# 单张
python3 scripts/tro-check.py ./pattern.png

# 批量
python3 scripts/tro-check.py ./a.png ./b.png --name "春季新印花"
```

- 输出完整检测报告：风险等级、判定、置信度、结论、证据、建议、人工复核；默认内嵌原图、案件库同图和图库/电商证据缩略图（最多 3–5 张）
- 报告显示本次计费：5 盾石/张 × 图片张数，以及扣费后的团队盾石余额
- 单次 1–200 张，单张 ≤10MB，编码后请求体 ≤82MB
- `--json` 输出 batch + billing + credit_balance；`--no-proxy` 绕过代理；`--timeout` 设置等待秒数
- 失败或取消按平台规则退还盾石；充值、历史记录和 API Key 管理都在 <https://app.troguard.com/>

## 安装

```bash
npx skills add mind6683b-a11y/troguard-skills@troguard
```

支持 Claude Code、Codex / OpenCode、Cursor、WorkBuddy 等兼容 Agent Skills 的工具。

## 目录

```text
troguard/
├── SKILL.md
├── README.md
├── scripts/
│   └── tro-check.py      # API Key 计费检测 + 检测报告
└── references/
    └── api.md            # 接口、计费、错误
```

## 边界

- 只做图片侧风险筛查，不提供法律意见、诉讼代理或 TRO 应对方案。
- 不承诺覆盖所有权利来源；未命中不代表没有风险。
