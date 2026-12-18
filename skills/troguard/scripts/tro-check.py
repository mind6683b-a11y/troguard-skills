#!/usr/bin/env python3
"""TroGuard Agent Skill: billed image infringement check helper (stdlib only)."""

import argparse
import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE = "https://app.troguard.com"
DEFAULT_KEY_FILE = Path.home() / ".config" / "troguard" / "api_key"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGES = 200
MAX_ENCODED_BODY_BYTES = 80 * 1024 * 1024
MAX_RAW_TOTAL_BYTES = 56 * 1024 * 1024
POLL_INTERVAL = 2.0
TERMINAL = {"succeeded", "failed", "canceled"}
COST_PER_IMAGE_CREDITS = 5.0
RISK_LABEL = {
    "critical": "极高风险",
    "high": "高风险",
    "medium": "中风险",
    "low": "低风险",
    "unknown": "待确认",
}
VERDICT_LABEL = {
    "likely_infringing": "高度疑似侵权",
    "possible_infringing": "疑似侵权",
    "unlikely_infringing": "未发现明显风险",
    "inconclusive": "无法判断",
}
SOURCE_LABEL = {
    "tro_case": "涉诉案件",
    "case_library": "案件库",
    "licensing_agency": "授权机构",
    "stock": "图库素材",
    "portfolio": "作品集",
    "marketplace": "电商在售",
    "brand_official": "品牌官方",
    "social": "社交平台",
    "own": "自有站点",
    "news": "其他来源",
}
RELATION_LABEL = {
    "same_image": "同一张图",
    "same_product_other_shot": "同款商品",
    "similar_style": "风格相似",
    "unrelated": "无关",
    "unknown": "未判定",
}
COMPLIANCE_CATEGORY_LABEL = {
    "violence_gore_crime_weapons_suicide": "暴力、血腥、犯罪、武器与自杀内容",
}


class ApiError(Exception):
    """The service returned a non-200 response."""


class NetworkError(Exception):
    """The request could not reach the service."""


def make_opener(no_proxy: bool) -> urllib.request.OpenerDirector:
    handlers = []
    if no_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    return urllib.request.build_opener(*handlers)


def resolve_api_key(cli_value: str | None) -> str:
    value = (cli_value or "").strip()
    if value:
        return value
    env_value = os.environ.get("TROGUARD_API_KEY", "").strip()
    if env_value:
        return env_value
    try:
        if DEFAULT_KEY_FILE.is_file():
            return DEFAULT_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def request_json(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    api_key: str,
    body: dict | None = None,
    timeout: int = 60,
) -> tuple[int, dict]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "troguard-skill/1.3.0",
        "X-API-Key": api_key,
    }
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"message": raw[:500]}
        return error.code, payload
    except (urllib.error.URLError, ConnectionResetError, TimeoutError, ssl.SSLError) as error:
        raise NetworkError(str(error)) from error


def error_message(status: int, payload: dict) -> str:
    code = str(payload.get("code") or "")
    message = str(payload.get("message") or "").strip()
    if status == 402 or code == "insufficient_credits":
        return (
            "团队盾石不足，无法提交检测（版权检测 5 盾石/张）；"
            "请到 https://app.troguard.com/pricing 充值后再试。"
        )
    if status == 401:
        return "API Key 无效、已吊销或已过期，请重新创建并检查 TROGUARD_API_KEY。"
    if status == 429:
        return message or "请求过于频繁，请稍后再试。"
    if status == 400:
        return message or "请求参数错误，请检查图片和参数。"
    if message:
        return f"HTTP {status} {code}: {message}".strip()
    return f"HTTP {status}"


def read_image(path_arg: str) -> tuple[Path, bytes]:
    file_path = Path(path_arg).expanduser()
    if not file_path.is_file():
        raise ValueError(f"图片不存在: {file_path}")
    data = file_path.read_bytes()
    if not data:
        raise ValueError(f"图片为空: {file_path}")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"{file_path.name} 超过 10MB（{len(data) / 1024 / 1024:.1f}MB）")
    return file_path, data


def read_images(paths: list[str]) -> list[tuple[str, str]]:
    if not paths:
        raise ValueError("至少提供 1 张图片")
    if len(paths) > MAX_IMAGES:
        raise ValueError(f"单次最多提交 {MAX_IMAGES} 张图片，当前 {len(paths)} 张")
    images: list[tuple[str, str]] = []
    total = 0
    for path_arg in paths:
        file_path, data = read_image(path_arg)
        total += len(data)
        if total > MAX_RAW_TOTAL_BYTES:
            raise ValueError("单次图片总量过大（编码后超过约 80MB），请分批提交")
        images.append((base64.b64encode(data).decode("ascii"), file_path.name))
    return images


def submit_batch(
    opener: urllib.request.OpenerDirector,
    base: str,
    api_key: str,
    images: list[tuple[str, str]],
    name: str | None,
) -> tuple[dict, float | None]:
    body: dict = {
        "images": [
            {"image_base64": encoded, "filename": filename}
            for encoded, filename in images
        ]
    }
    if name and name.strip():
        body["name"] = name.strip()[:120]
    length = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    if length > MAX_ENCODED_BODY_BYTES:
        raise ValueError("请求体超过 82MB，请减少图片数量或分批提交")
    status, payload = request_json(
        opener,
        "POST",
        f"{base}/api/public/tro-check/batch",
        api_key,
        body=body,
        timeout=180,
    )
    if status != 200 or payload.get("code") != "ok":
        raise ApiError(error_message(status, payload))
    batch = payload.get("data")
    if not isinstance(batch, dict) or not batch.get("id"):
        raise ApiError("接口没有返回有效的检测批次")
    balance = payload.get("credit_balance")
    return batch, float(balance) if isinstance(balance, (int, float)) else None


def poll_batch(
    opener: urllib.request.OpenerDirector,
    base: str,
    api_key: str,
    batch_id: str,
    timeout: int,
) -> dict:
    url = f"{base}/api/public/tro-check/{batch_id}"
    deadline = time.time() + timeout
    while True:
        try:
            status, payload = request_json(opener, "GET", url, api_key, timeout=60)
        except NetworkError:
            if time.time() >= deadline:
                raise
            time.sleep(POLL_INTERVAL)
            continue
        if status in {500, 502, 503, 504}:
            if time.time() >= deadline:
                raise ApiError(
                    "服务暂时不可用；不要重新提交，保留 batch_id 稍后到 app 查看"
                )
            time.sleep(POLL_INTERVAL)
            continue
        if status != 200 or payload.get("code") != "ok":
            raise ApiError(error_message(status, payload))
        batch = payload.get("data")
        if not isinstance(batch, dict):
            raise ApiError("检测结果格式无效")
        jobs = batch.get("jobs") or []
        if jobs and all(job.get("status") in TERMINAL for job in jobs):
            return batch
        if time.time() >= deadline:
            raise TimeoutError(
                f"等待检测超时（{timeout}s），batch_id={batch_id}；可到 https://app.troguard.com/check 查看"
            )
        time.sleep(POLL_INTERVAL)


def image_lines(batch: dict) -> list[str]:
    """把相关图片放在报告最前面，便于直接内嵌。"""
    lines: list[str] = []
    for job in batch.get("jobs") or []:
        filename = str(job.get("filename") or job.get("id") or "图")
        result = job.get("result") or {}
        for item in result.get("evidence") or []:
            thumbnail = str(item.get("thumbnail") or "")
            if thumbnail:
                title = str(
                    item.get("title")
                    or item.get("url")
                    or item.get("domain")
                    or "证据"
                )
                lines.append(f"![{title}]({thumbnail})")
        image_url = str(job.get("image_url") or "")
        if image_url:
            lines.append(f"![原图：{filename}]({image_url})")
    return lines[:5]


def format_credits(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:g}"


def summarize(
    batch: dict,
    image_count: int,
    credit_balance: float | None,
) -> str:
    jobs = batch.get("jobs") or []
    media = image_lines(batch)
    lines = ["## TroGuard 检测报告", ""]
    if media:
        lines.extend(["### 相关图片", *media, ""])
    total_cost = COST_PER_IMAGE_CREDITS * image_count
    lines.extend(
        [
            f"批次: {batch.get('id') or '-'}",
            f"模式: 版权深度检测 · {image_count} 张",
            f"计费: {COST_PER_IMAGE_CREDITS:g} 盾石/张 · 共 {total_cost:g} 盾石 · 团队余额 {format_credits(credit_balance)} 盾石",
            "",
        ]
    )
    for job in jobs:
        status = job.get("status") or "unknown"
        lines.append(f"### 文件：{job.get('filename') or '-'}")
        lines.append(f"状态: {status}")
        if status != "succeeded":
            if job.get("error"):
                lines.append(f"错误: {job.get('error')}")
            lines.append("")
            continue
        result = job.get("result") or {}
        risk = result.get("risk_level") or "unknown"
        infringement = result.get("infringement_risk") or risk
        verdict = result.get("verdict") or "inconclusive"
        lines.append(f"侵权风险: {RISK_LABEL.get(infringement, infringement)}")
        lines.append(f"判定: {VERDICT_LABEL.get(verdict, verdict)}")
        ai = result.get("ai")
        if isinstance(ai, dict) and ai.get("basic_only"):
            lines.append("检测方式: 基础检测（未找到版权匹配图）")
        compliance = result.get("compliance")
        if isinstance(compliance, dict):
            if compliance.get("violation"):
                level = str(compliance.get("risk_level") or "")
                categories = "、".join(
                    COMPLIANCE_CATEGORY_LABEL.get(str(item), str(item))
                    for item in (compliance.get("categories") or [])
                    if item
                )
                terms = "、".join(
                    str(item) for item in (compliance.get("matched_terms") or []) if item
                )
                detail = " · ".join(
                    value
                    for value in (
                        RISK_LABEL.get(level, level),
                        categories,
                        f"命中 {terms}" if terms else "",
                    )
                    if value
                )
                lines.append(f"平台合规: {detail or '命中'}")
                if compliance.get("visible_text"):
                    lines.append(f"识别文字: {compliance['visible_text']}")
                if compliance.get("reason"):
                    lines.append(f"合规原因: {compliance['reason']}")
            else:
                lines.append("平台合规: 未发现明显违规")
        else:
            lines.append(f"综合风险: {RISK_LABEL.get(risk, risk)}")
        if isinstance(result.get("confidence"), (int, float)):
            lines.append(f"置信度: {float(result['confidence']):.2f}")
        if result.get("summary"):
            lines.append(f"结论: {result['summary']}")
        if result.get("requires_verification"):
            lines.append("人工复核: 建议人工复核")
        evidence = result.get("evidence") or []
        if evidence:
            lines.append("")
            lines.append("### 证据")
            for item in evidence:
                title = item.get("title") or item.get("url") or item.get("domain") or "来源"
                source_type = SOURCE_LABEL.get(str(item.get("source_type") or ""), "")
                relation = RELATION_LABEL.get(str(item.get("relation") or ""), "")
                meta = " · ".join(value for value in (source_type, relation) if value)
                lines.append(f"- {title}" + (f"（{meta}）" if meta else ""))
                if item.get("url"):
                    lines.append(f"  {item['url']}")
        advice = result.get("advice") or []
        if advice:
            lines.append("")
            lines.append("### 建议")
            for item in advice:
                lines.append(f"- {item}")
        lines.append("")
    lines.extend(
        [
            "---",
            "检测历史: https://app.troguard.com/check",
            "充值 / 订单: https://app.troguard.com/pricing",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="TroGuard：通过团队 API Key 检测图片侵权风险（5 盾石/张），输出报告和内嵌图片。",
        epilog="示例: TROGUARD_API_KEY=trk_... python3 tro-check.py ./pattern.png",
    )
    parser.add_argument("images", nargs="+", help="图片路径，一次 1-200 张")
    parser.add_argument("--api-key", default=None, help="API Key；默认读 TROGUARD_API_KEY 或 ~/.config/troguard/api_key")
    parser.add_argument("--name", default=None, help="批次名称（可选）")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    parser.add_argument("--timeout", type=int, default=900, help="等待检测的秒数，默认 900")
    parser.add_argument("--no-proxy", action="store_true", help="不走系统代理")
    parser.add_argument("--base", default="", help="服务地址，默认 https://app.troguard.com")
    args = parser.parse_args()

    api_key = resolve_api_key(args.api_key)
    if not api_key:
        print(
            "缺少 API Key。请到 https://app.troguard.com/team/api-keys 创建 API Key（需要团队管理员），"
            "然后设置环境变量 TROGUARD_API_KEY，或写入 ~/.config/troguard/api_key（chmod 600）。",
            file=sys.stderr,
        )
        return 1
    if not api_key.startswith("trk_"):
        print("API Key 格式不正确，应以 trk_ 开头。", file=sys.stderr)
        return 1

    base = (args.base or DEFAULT_BASE).rstrip("/")
    if base.startswith("http://") and not any(
        host in base for host in ("localhost", "127.0.0.1")
    ):
        print("必须使用 https://，不要用 http://", file=sys.stderr)
        return 1

    try:
        images = read_images(args.images)
        opener = make_opener(args.no_proxy)
        batch, credit_balance = submit_batch(
            opener, base, api_key, images, args.name
        )
        batch = poll_batch(
            opener,
            base,
            api_key,
            str(batch["id"]),
            args.timeout,
        )
    except ValueError as error:
        print(f"参数错误：{error}", file=sys.stderr)
        return 1
    except ApiError as error:
        print(f"检测失败：{error}", file=sys.stderr)
        return 1
    except NetworkError as error:
        print(f"无法连接 TroGuard：{error}", file=sys.stderr)
        print(
            "检查网络或代理；可加 --no-proxy；优先用本脚本而不是系统 curl。",
            file=sys.stderr,
        )
        return 1
    except TimeoutError as error:
        print(str(error), file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "batch": batch,
                    "billing": "credits",
                    "credit_balance": credit_balance,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(summarize(batch, len(images), credit_balance))
    return 0


if __name__ == "__main__":
    sys.exit(main())
