# TroGuard API 接口

Base：`https://app.troguard.com`

所有接口都需要团队 API Key：

```http
X-API-Key: trk_...
```

也可以用 `Authorization: Bearer trk_...`。Key 在门户「API Key」页创建/吊销；完整 Key 只返回一次。完整文档见 <https://www.troguard.com/api-docs/>。

- 版权深度检测：**5 盾石/张**，按提交图片张数扣 API Key 所在团队的盾石。
- 单次 1–200 张，单张解码后 ≤10MB；公开批量接口请求体上限 82MB。
- 余额不足返回 402 `insufficient_credits`；充值入口 <https://app.troguard.com/pricing>。

## 限流

| 接口 | 限制 |
|---|---|
| `POST /api/public/tro-check` | 每个 API Key 60 次/分钟 |
| `POST /api/public/tro-check/batch` | 每个 API Key 20 次/分钟，最多 1000 张/分钟 |
| `POST /api/public/tro-check/batch/upload` | 每个 API Key 20 次/分钟，最多 1000 张/分钟 |

单次批量 1–200 张，单张图片解码后 ≤10MB；超出限制返回 429 `too_many_requests`，稍后重试即可。

## 提交批量检测

```http
POST /api/public/tro-check/batch
X-API-Key: trk_...
Content-Type: application/json
Idempotency-Key: spring-print-01
```

`Idempotency-Key` 为可选请求头（8–64 位字母、数字或 `-_.:`）：同一团队 + 用户 + Key 重复请求返回同一批次，不重复扣盾石；响应里的 `already_submitted` 为 `true` 表示命中已有批次。

```json
{
  "name": "春季新印花",
  "images": [
    { "image_base64": "iVBORw0KGgo...", "filename": "pattern.png" }
  ]
}
```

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

`data` 是 `BatchView`。`credit_balance` 为扣费后的团队盾石余额。单图 `POST /api/public/tro-check`（JSON：`image_base64`、`filename`、`name`，同样 5 盾石/张，请求体 ≤16MB）返回相同结构，也支持 `Idempotency-Key` 与 `already_submitted`。

## 查询检测结果

```http
GET /api/public/tro-check/{batch_id}?view=summary
X-API-Key: trk_...
If-None-Match: W/"..."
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
| `result` | 成功时返回检测结论；未得出有效结论的任务状态为 `failed`，`result` 为 `null` 并退还盾石 |
| `result.infringement_risk` | 侵权风险（版权/TRO/商标/品牌/角色/真人肖像）：`high` / `medium` / `low` |
| `result.risk_level` | 综合风险（侵权 + 平台合规）：`high` / `medium` / `low`，只用于排序/综合展示 |
| `result.verdict` | 侵权判定：`likely_infringing` / `possible_infringing` / `unlikely_infringing` |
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
| 400/415/422 | `invalid_input` | 图片格式/大小不对、字段缺失、非法 JSON 或超过 200 张 |
| 413 | `payload_too_large` | 单张请求体 >16MB 或批量请求体 >82MB |
| 401 | `unauthorized` | 缺少、无效、已吊销或已过期的 API Key |
| 402 | `insufficient_credits` | 团队盾石不足，到 <https://app.troguard.com/pricing> 充值 |
| 404 | `not_found` | 批次不存在或不属于当前 API Key 所属团队 |
| 429 | `too_many_requests` | 按 Key 限流或排队任务过多，稍后重试；带 `Retry-After` |
| 500 | `internal_error` / `database_error` | 服务端内部错误；不要连续重提 |
| 502 | `upstream_error` | 上游服务暂时不可用；稍后重试 |
| 502 / 503 / 504 | — | 网关或服务暂时不可用；不要重新提交 |

## 响应头

- 所有公开响应包含 `X-Request-Id`；提交接口另含 `X-RateLimit-Limit`、`X-RateLimit-Remaining`、`X-RateLimit-Reset`，批量提交再含 `X-RateLimit-Image-Limit`、`X-RateLimit-Image-Remaining`；429 带 `Retry-After`。
- 轮询响应带 `ETag`，可用 `If-None-Match` 条件请求，未变化返回 304。
- 批量请求体 ≤82MB，单张接口请求体 ≤16MB；base64 约膨胀 33%。

## 网络

- 只支持 `https://app.troguard.com`；不要用 `http://`。
- 大陆网络下 `curl` / 部分 TLS 客户端可能握手重置；优先用 `scripts/tro-check.py`，或换 TLS 1.3 客户端。
- 公司代理环境可加 `--no-proxy`。
