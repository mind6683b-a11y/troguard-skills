#!/usr/bin/env python3
"""TroGuard 本地 MCP stdio 桥接（标准库实现）。

- 对外暴露与远程 TroGuard MCP 相同的工具；图片检测额外支持直接传本地 image_path / image_url，
  由本机读取或下载后上传，不把 base64 放进模型上下文。
- API Key 只从一处读取：TROGUARD_API_KEY 环境变量，或 ~/.config/troguard/api_key 文件。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

VERSION = "0.1.0"
BASE_URL = os.environ.get("TROGUARD_BASE_URL", "https://app.troguard.com").rstrip("/")
MCP_URL = f"{BASE_URL}/mcp"
KEY_FILE = Path(
    os.environ.get("TROGUARD_API_KEY_FILE", str(Path.home() / ".config" / "troguard" / "api_key"))
)
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_WAIT_SECONDS = 30
IMAGE_CONSTRAINTS = {
    "formats": ["png", "jpeg", "webp"],
    "min_bytes": 1,
    "max_bytes": MAX_IMAGE_BYTES,
    "min_edge": 100,
    "max_edge": 12000,
    "max_pixels": 40_000_000,
}
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
LATEST_PROTOCOL_VERSION = "2025-06-18"


class BridgeError(Exception):
    def __init__(self, payload: dict[str, Any]):
        super().__init__(payload.get("message", "TroGuard 调用失败"))
        self.payload = payload


def log(message: str) -> None:
    print(f"[troguard-mcp] {message}", file=sys.stderr, flush=True)


def api_key() -> str:
    env_value = os.environ.get("TROGUARD_API_KEY", "").strip()
    if env_value:
        return env_value
    try:
        if KEY_FILE.is_file():
            return KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def error_payload(
    code: str,
    message: str,
    *,
    stage: str | None = None,
    reason: str | None = None,
    constraints: dict[str, Any] | None = None,
    top_up_url: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    if stage is not None:
        payload["stage"] = stage
    if reason is not None:
        payload["reason"] = reason
    if constraints is not None:
        payload["constraints"] = constraints
    if top_up_url is not None:
        payload["top_up_url"] = top_up_url
    return payload


def image_error(stage: str, reason: str, message: str) -> BridgeError:
    return BridgeError(
        error_payload(
            "invalid_image",
            message,
            stage=stage,
            reason=reason,
            constraints=IMAGE_CONSTRAINTS,
        )
    )


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_public_url(raw: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(raw.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise image_error("decode", "unsupported_url", "image_url 只支持 http/https 地址")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except OSError as exc:
        raise image_error("decode", "url_unreachable", f"无法解析图片地址：{exc}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            raise image_error("decode", "url_forbidden", "图片地址不能指向本机或内网地址")
    return parsed


def download_image(url: str) -> tuple[bytes, str]:
    validate_public_url(url)
    opener = urllib.request.build_opener(
        SafeRedirectHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    request = urllib.request.Request(
        url.strip(),
        headers={"User-Agent": f"troguard-local-mcp/{VERSION}", "Accept": "image/*,*/*;q=0.8"},
    )
    try:
        with opener.open(request, timeout=30) as response:
            content_length = response.headers.get("Content-Length")
            if content_length and content_length.isdigit() and int(content_length) > MAX_IMAGE_BYTES:
                raise image_error("validate", "too_large", "图片大小超过 10MB")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise image_error("validate", "too_large", "图片大小超过 10MB")
                chunks.append(chunk)
            data = b"".join(chunks)
    except BridgeError:
        raise
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
        raise image_error("decode", "url_failed", f"下载图片失败：{exc}") from exc
    filename = Path(urllib.parse.urlparse(url).path).name or "image"
    return data, filename


def read_local_image(path_value: str) -> tuple[bytes, str]:
    path = Path(os.path.expanduser(path_value.strip()))
    if not path.is_file():
        raise image_error("validate", "file_not_found", f"图片文件不存在：{path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise image_error("validate", "file_unreadable", f"无法读取图片文件：{exc}") from exc
    if size == 0:
        raise image_error("validate", "empty", "图片内容为空（文件大小 0 字节），至少需要 1 字节")
    if size > MAX_IMAGE_BYTES:
        raise image_error(
            "validate",
            "too_large",
            f"图片大小 {size / 1024 / 1024:.2f}MB 超过上限 10MB",
        )
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise image_error("validate", "file_unreadable", f"读取图片文件失败：{exc}") from exc
    return data, path.name or "image"


def jsonrpc_response(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def jsonrpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def tool_success(data: Any) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
        "structuredContent": data,
        "isError": False,
    }


def tool_failure(payload: dict[str, Any]) -> dict[str, Any]:
    data = {"error": payload}
    return {
        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
        "structuredContent": data,
        "isError": True,
    }


class ImageCache:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def get(self, sha256: str) -> dict[str, Any] | None:
        entry = self.items.get(sha256)
        if not entry:
            return None
        expires_at = entry["data"].get("expires_at")
        if isinstance(expires_at, str):
            try:
                expires = datetime.fromisoformat(expires_at)
                if expires <= datetime.utcnow() + timedelta(minutes=5):
                    self.items.pop(sha256, None)
                    return None
            except ValueError:
                pass
        return dict(entry["data"])

    def put(self, sha256: str, data: dict[str, Any]) -> None:
        if len(self.items) >= 200:
            oldest = next(iter(self.items))
            self.items.pop(oldest, None)
        self.items[sha256] = {"data": data}


class RemoteClient:
    def __init__(self) -> None:
        self.initialized = False
        self.next_id = 0

    def _post(self, payload: dict[str, Any], timeout: int = 120) -> tuple[int, Any]:
        key = api_key()
        if not key:
            raise BridgeError(
                error_payload(
                    "unauthorized",
                    "缺少 TroGuard API Key：请设置 TROGUARD_API_KEY 或写入 ~/.config/troguard/api_key",
                )
            )
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "X-API-Key": key,
            "User-Agent": f"troguard-local-mcp/{VERSION}",
        }
        request = urllib.request.Request(MCP_URL, data=data, headers=headers, method="POST")
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context())
        )
        content_type = ""
        try:
            with opener.open(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
                status = response.status
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
                message = body.get("message") or raw[:300]
                code = body.get("code") or "http_error"
            except json.JSONDecodeError:
                message = raw[:300] or str(exc)
                code = "http_error"
            raise BridgeError(error_payload(code, message)) from exc
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
            raise BridgeError(error_payload("network_error", f"无法连接 TroGuard 服务：{exc}")) from exc
        if not raw.strip():
            return status, None
        if "text/event-stream" in content_type:
            for line in raw.splitlines():
                if line.startswith("data:"):
                    return status, json.loads(line[5:].strip())
        return status, json.loads(raw)

    def ensure_initialized(self) -> None:
        if self.initialized:
            return
        self.next_id += 1
        status, body = self._post(
            {
                "jsonrpc": "2.0",
                "id": self.next_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "troguard-local-bridge", "version": VERSION},
                },
            }
        )
        if status != 200 or not isinstance(body, dict) or "error" in body:
            raise BridgeError(
                error_payload(
                    "protocol_error",
                    f"TroGuard MCP 初始化失败：{body if isinstance(body, dict) else status}",
                )
            )
        try:
            self._post(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                }
            )
        except BridgeError:
            pass
        self.initialized = True

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.ensure_initialized()
        self.next_id += 1
        _, body = self._post(
            {
                "jsonrpc": "2.0",
                "id": self.next_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        if not isinstance(body, dict):
            raise BridgeError(error_payload("protocol_error", "TroGuard 响应格式错误"))
        if "error" in body:
            err = body["error"]
            raise BridgeError(
                error_payload(
                    "protocol_error",
                    err.get("message", "TroGuard JSON-RPC 错误"),
                )
            )
        result = body.get("result") or {}
        structured = result.get("structuredContent")
        data: Any
        if isinstance(structured, dict):
            data = structured
        else:
            text = ""
            for item in result.get("content") or []:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = item.get("text", "")
                    break
            try:
                data = json.loads(text) if text else {}
            except json.JSONDecodeError:
                data = {"text": text}
        if result.get("isError"):
            err = data.get("error") if isinstance(data, dict) else None
            if not isinstance(err, dict):
                err = error_payload("tool_error", "TroGuard 工具调用失败")
            raise BridgeError(err)
        return data if isinstance(data, dict) else {"result": data}


CACHE = ImageCache()
CLIENT = RemoteClient()


def upload_bytes(data: bytes, filename: str) -> dict[str, Any]:
    if not data:
        raise image_error("validate", "empty", "图片内容为空（文件大小 0 字节），至少需要 1 字节")
    if len(data) > MAX_IMAGE_BYTES:
        raise image_error("validate", "too_large", "图片大小超过 10MB")
    sha256 = hashlib.sha256(data).hexdigest()
    cached = CACHE.get(sha256)
    if cached is not None:
        cached["deduplicated"] = True
        return cached
    encoded = base64.b64encode(data).decode("ascii")
    result = CLIENT.call_tool("upload_image", {"image_base64": encoded, "filename": filename})
    CACHE.put(sha256, result)
    return result


def resolve_image_ids(args: dict[str, Any]) -> list[str]:
    paths = args.get("image_paths") or []
    urls = args.get("image_urls") or []
    ids = args.get("image_ids") or []
    if not isinstance(paths, list) or not isinstance(urls, list) or not isinstance(ids, list):
        raise BridgeError(
            error_payload(
                "invalid_input",
                "image_paths / image_urls / image_ids 必须是数组",
                stage="validate",
                reason="invalid_arguments",
            )
        )
    resolved: list[str] = []
    for id_value in ids:
        if isinstance(id_value, str) and id_value.strip():
            resolved.append(id_value.strip())
    for path_value in paths:
        if not isinstance(path_value, str) or not path_value.strip():
            continue
        data, filename = read_local_image(path_value)
        uploaded = upload_bytes(data, filename)
        resolved.append(uploaded["image_id"])
    for url_value in urls:
        if not isinstance(url_value, str) or not url_value.strip():
            continue
        data, filename = download_image(url_value)
        uploaded = upload_bytes(data, filename)
        resolved.append(uploaded["image_id"])
    if not resolved:
        raise BridgeError(
            error_payload(
                "invalid_input",
                "请至少提供一个 image_paths、image_urls 或 image_ids",
                stage="validate",
                reason="missing_images",
            )
        )
    return resolved


def image_args_schema(max_items: int) -> dict[str, Any]:
    return {
        "image_paths": {
            "type": "array",
            "maxItems": max_items,
            "items": {"type": "string"},
            "description": "本机图片文件路径列表（推荐，直接读取文件上传，不消耗 base64 token）",
        },
        "image_urls": {
            "type": "array",
            "maxItems": max_items,
            "items": {"type": "string"},
            "description": "公开 http/https 图片地址列表，可选",
        },
        "image_ids": {
            "type": "array",
            "maxItems": max_items,
            "items": {"type": "string"},
            "description": "已上传图片的 image_id 列表，可与路径/URL 混用，可选",
        },
    }


def tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": "upload_image",
            "description": "上传单张图片（推荐直接传本机 image_path，自动读取并上传，不产生 base64 token；也支持 image_url 或 image_base64）。返回 image_id、sha256、宽高、格式和过期时间；同一张图可在 24 小时内复用于多种检测。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "image_path": {"type": "string", "description": "本机图片文件路径，推荐"},
                    "image_url": {"type": "string", "description": "公开 http/https 图片地址，可选"},
                    "image_base64": {"type": "string", "description": "图片 base64 或 data URI，可选"},
                    "filename": {"type": "string", "description": "文件名，可选"},
                },
            },
        },
        {
            "name": "copyright_check_images",
            "description": "提交图片版权深度检测（1-200 张，5 盾石/张）。图片可直接传本机 image_paths（推荐，无需 base64）、image_urls 或 image_ids。返回 batch.status=pending|running|completed|partial_failed|failed|canceled。先提交，再用 copyright_get_batch 查询进度和结果。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **image_args_schema(200),
                    "name": {"type": "string", "description": "批次名称，可选"},
                    "idempotency_key": {"type": "string", "description": "可选幂等键，重试避免重复扣盾石"},
                },
            },
        },
        {
            "name": "copyright_get_batch",
            "description": "查询版权检测批次。batch.status=pending|running|completed|partial_failed|failed|canceled。支持 wait_seconds 长轮询（0-30）和 compact=true 精简结果。枚举：risk_level=high|medium|low；verdict=likely_infringing|possible_infringing|unlikely_infringing|inconclusive；confidence=0-1；stats.total/same_image/same_product/stock/licensing/tro 为证据总数/同图/同款商品/图库/授权机构/TRO案件数；source_type=tro_case|case_library|licensing_agency|stock|portfolio|marketplace|brand_official|social|own|news；relation=same_image|same_product_other_shot|similar_style|unrelated|unknown。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "batch_id": {"type": "string"},
                    "view": {"type": "string", "enum": ["summary", "full"]},
                    "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
                    "compact": {"type": "boolean"},
                },
                "required": ["batch_id"],
            },
        },
        {
            "name": "trademark_check_text",
            "description": "提交美国文字商标批量检测（1-500 个商品，2 盾石/商品）。返回 task_id，再用 trademark_get_text_batch 查询。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 500,
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "title": {"type": "string"},
                                "sku": {"type": "string"},
                                "classes": {"type": "array", "items": {"type": "integer"}},
                            },
                            "required": ["text"],
                        },
                    },
                    "name": {"type": "string"},
                    "default_classes": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["items"],
            },
        },
        {
            "name": "trademark_get_text_batch",
            "description": "查询文本商标检测任务及条目。task.status=queued|processing|completed|failed；支持 wait_seconds、compact。compact 的 risk_level=high|medium|low|failed（由 tier key/general/none/failed 归一），verdict=likely_infringing|possible_infringing|unlikely_infringing|inconclusive，confidence 为 null，summary 为判定摘要。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "include_items": {"type": "boolean"},
                    "filter": {"type": "string", "enum": ["all", "key", "general", "no_match", "failed"]},
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
                    "compact": {"type": "boolean"},
                },
                "required": ["task_id"],
            },
        },
        {
            "name": "trademark_check_graphic",
            "description": "提交图形商标检测（1-20 张，5 盾石/张）。请先裁剪好图形，直接传本机 image_paths（推荐）、image_urls 或 image_ids。返回 task_id，再用 trademark_get_graphic_batch 查询。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    **image_args_schema(20),
                    "name": {"type": "string"},
                    "default_classes": {"type": "array", "items": {"type": "integer"}},
                },
            },
        },
        {
            "name": "trademark_get_graphic_batch",
            "description": "查询图形商标检测任务及条目。task.status=queued|processing|completed|failed；支持 wait_seconds、compact。compact 字段含义同文本商标查询。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "include_items": {"type": "boolean"},
                    "filter": {"type": "string", "enum": ["all", "key", "general", "no_match", "failed"]},
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
                    "compact": {"type": "boolean"},
                },
                "required": ["task_id"],
            },
        },
        {
            "name": "check_batch",
            "description": "一次提交多类型检测，返回同一个组合 batch_id。checks 取 copyright / trademark_graphic / trademark_text；图片检测可直接传本机 image_paths（推荐）或 image_urls / image_ids，文本检测传 text_items。各类型分别计费，可用 get_batch 统一轮询。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "checks": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["copyright", "trademark_graphic", "trademark_text"]},
                    },
                    "image_paths": {"type": "array", "items": {"type": "string"}},
                    "image_urls": {"type": "array", "items": {"type": "string"}},
                    "image_ids": {"type": "array", "items": {"type": "string"}},
                    "text_items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "title": {"type": "string"},
                                "sku": {"type": "string"},
                                "classes": {"type": "array", "items": {"type": "integer"}},
                            },
                            "required": ["text"],
                        },
                    },
                    "name": {"type": "string"},
                    "default_classes": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["checks"],
            },
        },
        {
            "name": "get_batch",
            "description": "查询 check_batch 返回的组合 batch。batch.status=pending|running|completed|partial_failed|failed；支持 wait_seconds 长轮询和 compact=true 精简结果。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "batch_id": {"type": "string"},
                    "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS},
                    "compact": {"type": "boolean"},
                },
                "required": ["batch_id"],
            },
        },
        {
            "name": "get_credit_balance",
            "description": "查询当前 API Key 对应钱包的可用盾石余额与最近到期信息。",
            "inputSchema": {"type": "object", "properties": {}},
        },
    ]


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "upload_image":
        path = args.get("image_path")
        url = args.get("image_url")
        encoded = args.get("image_base64")
        filename = args.get("filename")
        if isinstance(path, str) and path.strip():
            data, default_name = read_local_image(path)
            uploaded = upload_bytes(data, filename or default_name)
            return uploaded
        if isinstance(url, str) and url.strip():
            data, default_name = download_image(url)
            uploaded = upload_bytes(data, filename or default_name)
            return uploaded
        if isinstance(encoded, str) and encoded.strip():
            remote_args = {"image_base64": encoded}
            if isinstance(filename, str) and filename.strip():
                remote_args["filename"] = filename
            return CLIENT.call_tool("upload_image", remote_args)
        raise BridgeError(
            error_payload(
                "invalid_input",
                "请提供 image_path（推荐）、image_url 或 image_base64",
                stage="validate",
                reason="missing_image",
            )
        )

    if name == "copyright_check_images":
        image_ids = resolve_image_ids(args)
        forwarded: dict[str, Any] = {"image_ids": image_ids}
        for key in ("name", "idempotency_key"):
            if key in args and args[key] is not None:
                forwarded[key] = args[key]
        return CLIENT.call_tool(name, forwarded)

    if name == "trademark_check_graphic":
        image_ids = resolve_image_ids(args)
        forwarded = {"image_ids": image_ids}
        for key in ("name", "default_classes"):
            if key in args and args[key] is not None:
                forwarded[key] = args[key]
        return CLIENT.call_tool(name, forwarded)

    if name == "check_batch":
        checks = args.get("checks")
        if not isinstance(checks, list) or not checks:
            raise BridgeError(
                error_payload(
                    "invalid_input",
                    "checks 至少包含一种检测类型",
                    stage="validate",
                    reason="empty_checks",
                )
            )
        needs_images = any(item in ("copyright", "trademark_graphic") for item in checks)
        forwarded = {"checks": checks}
        if needs_images or any(args.get(k) for k in ("image_paths", "image_urls", "image_ids")):
            forwarded["image_ids"] = resolve_image_ids(args)
        for key in ("text_items", "name", "default_classes"):
            if key in args and args[key] is not None:
                forwarded[key] = args[key]
        return CLIENT.call_tool(name, forwarded)

    if name in ("copyright_get_batch", "trademark_get_text_batch", "trademark_get_graphic_batch", "get_batch"):
        return CLIENT.call_tool(name, args)

    if name == "trademark_check_text":
        return CLIENT.call_tool(name, args)

    if name == "get_credit_balance":
        return CLIENT.call_tool(name, args)

    raise BridgeError(error_payload("invalid_input", f"未知工具：{name}"))


def process_message(message: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return jsonrpc_error(None, -32600, "Invalid Request")
    request_id = message.get("id")
    is_notification = "id" not in message
    if message.get("jsonrpc") != "2.0":
        return None if is_notification else jsonrpc_error(request_id, -32600, "Invalid Request")
    method = message.get("method")
    params = message.get("params") or {}
    if is_notification:
        return None
    if method == "initialize":
        requested = params.get("protocolVersion", "") if isinstance(params, dict) else ""
        protocol_version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        return jsonrpc_response(
            request_id,
            {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "troguard-local", "version": VERSION},
                "instructions": "TroGuard 本地桥接：图片检测可直接传本机 image_path/image_paths（推荐）或 image_url，由本机读取并上传，不需要把 base64 放进模型上下文。API Key 从 TROGUARD_API_KEY 或 ~/.config/troguard/api_key 读取，只保留一处。结果同时返回 structuredContent 和 text JSON。",
            },
        )
    if method == "ping":
        return jsonrpc_response(request_id, {})
    if method == "tools/list":
        return jsonrpc_response(request_id, {"tools": tool_schemas()})
    if method == "tools/call":
        if not isinstance(params, dict):
            return jsonrpc_error(request_id, -32602, "参数格式错误")
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not name.strip():
            return jsonrpc_error(request_id, -32602, "缺少工具名称")
        if not isinstance(arguments, dict):
            return jsonrpc_error(request_id, -32602, "arguments 必须是对象")
        try:
            data = handle_tool_call(name.strip(), arguments)
            return jsonrpc_response(request_id, tool_success(data))
        except BridgeError as exc:
            return jsonrpc_response(request_id, tool_failure(exc.payload))
        except Exception as exc:  # noqa: BLE001 - 桥接层兜底，避免进程退出
            log(f"工具 {name} 执行异常: {exc}")
            return jsonrpc_response(
                request_id,
                tool_failure(error_payload("internal_error", f"本地桥接执行失败：{exc}")),
            )
    return jsonrpc_error(request_id, -32601, "Method not found")


def _print_json(data: Any) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _parse_checks(raw: str | None, has_images: bool, has_text: bool) -> list[str]:
    allowed = {"copyright", "trademark_graphic", "trademark_text"}
    if raw:
        values = [item.strip() for item in raw.split(",") if item.strip()]
        unknown = [item for item in values if item not in allowed]
        if unknown:
            raise BridgeError(error_payload("invalid_input", f"不支持的检测类型：{', '.join(unknown)}"))
        if not values:
            raise BridgeError(error_payload("invalid_input", "checks 不能为空"))
        return values
    if has_images and has_text:
        return ["copyright", "trademark_text"]
    if has_text:
        return ["trademark_text"]
    if has_images:
        return ["copyright"]
    raise BridgeError(error_payload("invalid_input", "至少提供 --image / --image-url / --image-id 或 --text-file / --text"))


def _parse_classes(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    values: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = int(part)
        except ValueError as exc:
            raise BridgeError(error_payload("invalid_input", f"尼斯类别格式错误：{part}")) from exc
        if not 1 <= value <= 45:
            raise BridgeError(error_payload("invalid_input", "尼斯类别必须在 1-45"))
        values.append(value)
    return values or None


def _load_text_items(text_file: str | None, texts: list[str] | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if text_file:
        path = Path(os.path.expanduser(text_file))
        if not path.is_file():
            raise BridgeError(error_payload("invalid_input", f"文本文件不存在：{path}"))
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except OSError as exc:
            raise BridgeError(error_payload("invalid_input", f"读取文本文件失败：{exc}")) from exc
        for line in lines:
            value = line.strip()
            if value:
                items.append({"text": value})
    for value in texts or []:
        value = value.strip()
        if value:
            items.append({"text": value})
    return items


def _poll_batch(batch_id: str, wait_seconds: int, compact: bool) -> dict[str, Any]:
    deadline = time.monotonic() + max(0, wait_seconds)
    remaining = max(0, wait_seconds)
    while True:
        if remaining <= 0:
            chunk = 0
        else:
            chunk = min(MAX_WAIT_SECONDS, max(1, int(deadline - time.monotonic())))
        result = CLIENT.call_tool(
            "get_batch",
            {"batch_id": batch_id, "wait_seconds": chunk, "compact": compact},
        )
        status = (result.get("batch") or {}).get("status")
        if status in ("completed", "partial_failed", "failed"):
            return result
        if chunk == 0:
            return result
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            return result


def _cmd_upload(args: argparse.Namespace) -> dict[str, Any]:
    source = args.source.strip()
    if source.startswith("http://") or source.startswith("https://"):
        data, filename = download_image(source)
    else:
        data, filename = read_local_image(source)
    return upload_bytes(data, filename)


def _cmd_check(args: argparse.Namespace) -> dict[str, Any]:
    image_ids: list[str] = list(args.image_id or [])
    has_images = bool(args.image or args.image_url or args.image_id)
    text_items = _load_text_items(args.text_file, args.text)
    has_text = bool(text_items)
    checks = _parse_checks(args.checks, has_images, has_text)
    if ("copyright" in checks or "trademark_graphic" in checks) and not has_images:
        raise BridgeError(error_payload("invalid_input", "checks 包含图片检测时必须提供 --image / --image-url / --image-id"))
    if "trademark_text" in checks and not has_text:
        raise BridgeError(error_payload("invalid_input", "checks 包含 trademark_text 时必须提供 --text-file 或 --text"))
    for path_value in args.image or []:
        data, filename = read_local_image(path_value)
        uploaded = upload_bytes(data, filename)
        image_ids.append(uploaded["image_id"])
    for url_value in args.image_url or []:
        data, filename = download_image(url_value)
        uploaded = upload_bytes(data, filename)
        image_ids.append(uploaded["image_id"])
    forwarded: dict[str, Any] = {"checks": checks}
    if image_ids:
        forwarded["image_ids"] = image_ids
    if text_items:
        forwarded["text_items"] = text_items
    if args.name:
        forwarded["name"] = args.name
    classes = _parse_classes(args.classes)
    if classes:
        forwarded["default_classes"] = classes
    submitted = CLIENT.call_tool("check_batch", forwarded)
    batch_id = (submitted.get("batch") or {}).get("id")
    if not batch_id:
        raise BridgeError(error_payload("protocol_error", "提交成功但未返回 batch_id"))
    result = _poll_batch(batch_id, args.wait_seconds, args.compact)
    return {
        "batch_id": batch_id,
        "checks": checks,
        "sub_batches": submitted.get("sub_batches"),
        "credit_balance": submitted.get("credit_balance"),
        "estimated_credits": submitted.get("estimated_credits"),
        "billing": submitted.get("billing"),
        "result": result,
    }


def _cmd_get_batch(args: argparse.Namespace) -> dict[str, Any]:
    return _poll_batch(args.batch_id, args.wait_seconds, args.compact)


def _cmd_balance(_args: argparse.Namespace) -> dict[str, Any]:
    return CLIENT.call_tool("get_credit_balance", {})


def run_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="troguard-mcp.py",
        description="TroGuard CLI / 本地 MCP stdio 桥接（无参数时作为 MCP 服务运行）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    upload_parser = sub.add_parser("upload", help="上传本地图片或公开图片 URL，返回 image_id")
    upload_parser.add_argument("source", help="本地文件路径或 http/https 图片地址")
    upload_parser.set_defaults(func=_cmd_upload)

    check_parser = sub.add_parser("check", help="提交检测并等待结果（支持版权/文本商标/图形商标组合）")
    check_parser.add_argument("--checks", help="comma separated: copyright,trademark_graphic,trademark_text；默认按输入推断")
    check_parser.add_argument("--image", action="append", help="本地图片路径，可重复")
    check_parser.add_argument("--image-url", action="append", help="公开图片 URL，可重复")
    check_parser.add_argument("--image-id", action="append", help="已上传 image_id，可重复")
    check_parser.add_argument("--text-file", help="每行一条商品文案的文本文件")
    check_parser.add_argument("--text", action="append", help="商品文案，可重复")
    check_parser.add_argument("--name", help="批次名称")
    check_parser.add_argument("--classes", help="默认尼斯类别，如 25,41")
    check_parser.add_argument("--wait-seconds", type=int, default=30, help="等待终态秒数，默认 30，0 表示立即返回")
    check_parser.add_argument("--compact", action="store_true", help="只返回核心结论字段")
    check_parser.set_defaults(func=_cmd_check)

    get_parser = sub.add_parser("get-batch", help="查询组合批次结果")
    get_parser.add_argument("batch_id", help="check 返回的 batch_id")
    get_parser.add_argument("--wait-seconds", type=int, default=30, help="等待终态秒数，默认 30")
    get_parser.add_argument("--compact", action="store_true", help="只返回核心结论字段")
    get_parser.set_defaults(func=_cmd_get_batch)

    balance_parser = sub.add_parser("balance", help="查询当前 API Key 的盾石余额")
    balance_parser.set_defaults(func=_cmd_balance)

    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except BridgeError as exc:
        _print_json({"error": exc.payload})
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        _print_json({"error": error_payload("internal_error", f"执行失败：{exc}")})
        return 1
    _print_json(result)
    return 0


def main() -> None:
    if len(sys.argv) > 1:
        sys.exit(run_cli(sys.argv[1:]))
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            response = jsonrpc_error(None, -32700, "Parse error")
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        responses: list[dict[str, Any]] = []
        if isinstance(payload, list):
            for item in payload:
                response = process_message(item)
                if response is not None:
                    responses.append(response)
            output: Any = responses if responses else None
        else:
            output = process_message(payload)
        if output is not None:
            sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
