# TroGuard Agent Skill 接口

Base：`https://app.troguard.com`

所有接口都需要团队 API Key：

```http
X-API-Key: trk_...
```

也可以用 `Authorization: Bearer trk_...`。Key 在门户「Agent Skill」页创建/吊销；完整 Key 只返回一次。

- 版权深度检测：**5 盾石/张**，按提交图片张数扣 API Key 所在团队的盾石。
- 单次 1–200 张，单张解码后 ≤10MB；公开批量接口请求体上限 82MB。
- 余额不足返回 402 `insufficient_credits`；充值入口 <https://app.troguard.com/pricing>。

## 提交批量检测

```http
POST /api/public/tro-check/batch
X-API-Key: trk_...
Content-Type: application/json
```

```json
{
  "name": "春季新印花",
  "images": [
    { "image_base64": "iVBORw0KGgo...", "filename": "pattern.png" }
  ]
}
```

可选请求头 `Idempotency-Key`（8–64 位字母、数字或 `-_.:`）：同一团队 + 用户 + Key 重复请求返回同一批次，不重复扣盾石。

成功 200：

```json
{
  "code": "ok",
  "message": "success",
  "data": {
    "id": "a1b2c3d4e5f6...",
    "jobs": []
  },
  "billing": "credits",
  "credit_balance": 195.0,
  "already_submitted": false
}
```

`data` 是 `BatchView`。`credit_balance` 为扣费后的团队盾石余额。单图也可使用 `POST /api/public/tro-check`（JSON：`image_base64`、`filename`、`name`，同样 5 盾石/张），返回结构相同但不含 `already_submitted`。

## 查询检测结果

```http
GET /api/public/tro-check/{batch_id}
X-API-Key: trk_...
```

```json
{
  "code": "ok",
  "message": "success",
  "data": {
    "id": "a1b2c3d4e5f6...",
    "status": "running",
    "jobs": [
      {
        "id": "job-1",
        "filename": "pattern.png",
        "status": "succeeded",
        "image_url": "https://...",
        "result": {
          "risk_level": "high",
          "infringement_risk": "high",
          "verdict": "likely_infringing",
          "confidence": 0.82,
          "compliance": {
            "violation": false,
            "risk_level": "low",
            "categories": [],
            "matched_terms": [],
            "reason": "未发现平台合规风险"
          },
          "summary": "命中案件库同图，疑似侵犯他人印花版权。",
          "evidence": [
            {
              "title": "TATIANA ... / 26-cv-2438",
              "url": "https://...",
              "domain": "cases.troguard.com",
              "source_type": "tro_case",
              "relation": "same_image",
              "relation_confidence": 0.91,
              "thumbnail": "https://..."
            }
          ],
          "advice": ["核对权利人授权", "上架前下架或替换"],
          "requires_verification": true
        }
      }
    ]
  }
}
```

任务全部进入 `succeeded` / `failed` / `canceled` 即终态。只有 API Key 所属团队可以查询该批次，否则返回 404/401。

## 字段

| 字段 | 说明 |
|---|---|
| `batch.status` | `pending` / `running` / `completed` / `failed` / `canceled` |
| `jobs[].status` | `pending` / `dispatching` / `queued` / `running` / `succeeded` / `failed` / `canceled` |
| `result.infringement_risk` | 侵权风险（版权/TRO/商标/品牌/角色/真人肖像）：`critical` / `high` / `medium` / `low` / `unknown` |
| `result.risk_level` | 综合风险（侵权 + 平台合规）：`critical` / `high` / `medium` / `low` / `unknown`，只用于排序/综合展示 |
| `result.verdict` | 侵权判定：`likely_infringing` / `possible_infringing` / `unlikely_infringing` / `inconclusive` |
| `result.confidence` | 0–1 |
| `result.compliance.violation` | 是否命中平台合规违禁；true 时不要上架 |
| `result.compliance.risk_level` | 合规风险：`high` / `medium` / `low` |
| `result.compliance.categories[]` | 规则类别，目前为 `violence_gore_crime_weapons_suicide` |
| `result.compliance.visible_text` | 上传图中逐字转写的可见文字 |
| `result.compliance.matched_terms[]` | 命中的违禁词，如 `MURDER`、`自杀` |
| `result.compliance.reason` | 合规原因 |
| `result.summary` | 一句话结论 |
| `result.evidence[]` | 来源标题、URL、域名、类型、匹配关系、缩略图 |
| `result.advice[]` | 处理建议 |
| `result.requires_verification` | 是否建议人工复核 |
| `result.ai.basic_only` | 为 true 时没有版权匹配图，结论来自基础检测（合规/肖像/明显品牌） |
| `jobs[].image_url` | 原图签名 URL |
| `evidence[].thumbnail` | 案件库/证据缩略图签名 URL |

## 错误

| 状态 | code | 说明 |
|---|---|---|
| 400 | `invalid_input` | 图片格式/大小不对、字段缺失或超过 200 张 |
| 401 | `unauthorized` | 缺少、无效、已吊销或已过期的 API Key |
| 402 | `insufficient_credits` | 团队盾石不足，到 <https://app.troguard.com/pricing> 充值 |
| 429 | `too_many_requests` | 按 Key 限流或排队任务过多，稍后重试 |
| 500 | `internal_error` / `database_error` | 服务端内部错误；不要连续重提 |
| 502 / 503 / 504 | — | 网关或服务暂时不可用；不要重新提交 |

## 网络

- 只支持 `https://app.troguard.com`；不要用 `http://`。
- 大陆网络下 `curl` / 部分 TLS 客户端可能握手重置；优先用 `scripts/tro-check.py`，或换 TLS 1.3 客户端。
- 公司代理环境可加 `--no-proxy`。
