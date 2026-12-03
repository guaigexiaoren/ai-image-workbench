"""88API 客户端：模型查询、付费调用台账、响应解析。

付费安全：发网前先把 api_calls 落库为 sent；结果不明一律 unknown，绝不自动重发。
"""
from __future__ import annotations

import base64
import errno
import ipaddress
import json
import logging
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .config import Config
from .util import atomic_write, detect_mime, now_iso

log = logging.getLogger(__name__)

DATA_URI_RE = re.compile(
    r"data:(image/(?:png|jpeg|jpg|webp|gif))((?:;[a-z0-9._-]+=[^;,\s]+)*);base64,([A-Za-z0-9+/=\s]+)",
    re.I,
)
MD_IMG_RE = re.compile(r"!\[[^\]\r\n]{0,256}\]\((https?://[^)\s]+)\)", re.I)

@dataclass
class ApiResult:
    state: str  # succeeded | failed_known | unknown
    http_status: int | None = None
    text: str = ""
    image: bytes | None = None
    ext: str | None = None
    error: str = ""


def list_models(cfg: Config) -> tuple[set[str], str]:
    """GET /models（免费），主线路失败再试备用线路。"""
    if not cfg.api_key:
        raise RuntimeError("未配置 API88_KEY")
    errors = []
    for base in (cfg.base_url, cfg.fallback_base_url):
        try:
            req = urllib.request.Request(
                base + "/models",
                headers={"Authorization": f"Bearer {cfg.api_key}"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            ids = {str(m.get("id")) for m in data.get("data", []) if m.get("id")}
            if ids:
                return ids, base
            errors.append(f"{base}: 返回空模型列表")
        except Exception as exc:  # noqa: BLE001 - 统一汇总
            errors.append(f"{base}: {exc}")
    raise RuntimeError("; ".join(errors))


def _not_sent(exc: Exception) -> bool:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
        return True
    code = getattr(reason, "errno", None)
    # 只把「连接都没建立」的错误视为未发送；DNS 失败已由 socket.gaierror 覆盖。
    return code in {errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH}


def _post_json(url: str, api_key: str, body: dict, timeout: int) -> tuple[int, bytes]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return exc.code, raw


def _finish(conn, call_id: int, state: str, status: int | None, error: str, response_path: str | None) -> None:
    conn.execute(
        """UPDATE api_calls SET state=?, http_status=?, finished_at=?,
                               error=?, response_path=? WHERE id=?""",
        (state, status, now_iso(), error[:2000] if error else None, response_path, call_id),
    )
    conn.commit()


def _save_response(cfg: Config, task_id: int, stage: str, attempt: int, raw: bytes) -> Path:
    path = Path(cfg.artifacts_dir) / str(task_id) / f"{stage}_a{attempt}_response.txt"
    atomic_write(path, raw)
    return path


def _error_text(status: int, raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    return f"HTTP {status}: {text[:500]}"


def paid_chat(
    conn,
    cfg: Config,
    *,
    task_id: int | None,
    stage: str,
    attempt: int,
    model: str,
    body: dict,
    expect: str,
) -> ApiResult:
    """expect: 'image' 或 'text'。"""
    if not cfg.api_key:
        return ApiResult(state="failed_known", error="未配置 API88_KEY")
    if cfg.daily_paid_call_limit > 0:
        paid_today = conn.execute(
            "SELECT COUNT(*) AS n FROM api_calls "
            "WHERE date(created_at,'localtime')=date('now','localtime') "
            "AND state IN ('sent','succeeded','unknown')"
        ).fetchone()["n"]
        if paid_today >= cfg.daily_paid_call_limit:
            return ApiResult(
                state="failed_known",
                error=f"达到每日付费调用上限 {cfg.daily_paid_call_limit}",
            )

    endpoint = cfg.base_url + "/chat/completions"
    cur = conn.execute(
        """INSERT INTO api_calls(task_id, stage, attempt, model, endpoint, state, created_at)
           VALUES(?,?,?,?,?, 'prepared', ?)""",
        (task_id, stage, attempt, model, endpoint, now_iso()),
    )
    call_id = cur.lastrowid
    conn.commit()

    # 关键：先标记 sent 并提交，再发网。
    conn.execute(
        "UPDATE api_calls SET state='sent', sent_at=? WHERE id=?",
        (now_iso(), call_id),
    )
    conn.commit()

    try:
        status, raw = _post_json(endpoint, cfg.api_key, body, cfg.request_timeout_seconds)
    except Exception as exc:  # noqa: BLE001
        if _not_sent(exc):
            state, error = "failed_known", f"request not sent: {exc}"
        else:
            state, error = "unknown", f"request state unknown: {exc}"
        log.warning("88API %s/%s 调用失败(%s): %s", stage, model, state, exc)
        _finish(conn, call_id, state, None, error, None)
        return ApiResult(state=state, error=error)

    raw_text = raw.decode("utf-8", "replace")
    text = extract_assistant_text(raw_text) if expect == "text" else raw_text
    image_data: bytes | None = None
    ext: str | None = None

    if 400 <= status < 500:
        state, error = "failed_known", _error_text(status, raw)
    elif status >= 500:
        state, error = "unknown", f"HTTP {status}"
    elif expect == "image":
        parsed = parse_image(raw_text)
        if parsed:
            image_data, ext = parsed
            state, error = "succeeded", ""
        else:
            state, error = "unknown", "HTTP 200 但没有解析到图片"
    else:
        if text.strip():
            state, error = "succeeded", ""
        else:
            state, error = "unknown", "HTTP 200 但响应为空"

    response_path = None
    if task_id is not None:
        try:
            response_path = str(_save_response(cfg, task_id, stage, attempt, raw))
        except Exception as exc:  # noqa: BLE001
            log.warning("保存原始响应失败: %s", exc)

    _finish(conn, call_id, state, status, error, response_path)
    if state != "succeeded":
        log.warning("88API %s/%s 结果 %s: %s", stage, model, state, error)
    return ApiResult(
        state=state, http_status=status, text=text,
        image=image_data, ext=ext, error=error,
    )


def extract_assistant_text(raw: str) -> str:
    """从 OpenAI 兼容响应里取 choices[0].message.content 的文本。"""
    try:
        obj = json.loads(raw)
    except Exception:
        return raw
    choices = obj.get("choices") if isinstance(obj, dict) else None
    if not isinstance(choices, list) or not choices:
        return raw
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return raw
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        if parts:
            return "\n".join(parts)
    return raw


def _collect_json(obj, out: list) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            low = key.lower()
            if low in ("b64_json", "base64") and isinstance(value, str):
                try:
                    data = base64.b64decode(re.sub(r"\s+", "", value))
                    if data:
                        out.append(data)
                except Exception:
                    pass
            elif low in ("url", "image_url") and isinstance(value, str):
                if value.startswith(("http://", "https://")):
                    out.append(("url", value))
                else:
                    _collect_json(value, out)
            else:
                _collect_json(value, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_json(item, out)
    elif isinstance(obj, str):
        for match in DATA_URI_RE.finditer(obj):
            try:
                data = base64.b64decode(re.sub(r"\s+", "", match.group(3)))
                if data:
                    out.append(data)
            except Exception:
                pass


def _safe_image_url(url: str) -> bool:
    """只允许公网 http(s) 图片，阻止回环/内网/保留地址。"""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        infos = socket.getaddrinfo(parsed.hostname, None)
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def parse_image(text: str) -> tuple[bytes, str] | None:
    """从响应文本中取最后一张图。支持 data URI、Markdown 链接、JSON base64。"""
    candidates: list = []
    try:
        obj = json.loads(text)
    except Exception:
        obj = None
    if obj is not None:
        _collect_json(obj, candidates)

    for match in DATA_URI_RE.finditer(text):
        try:
            data = base64.b64decode(re.sub(r"\s+", "", match.group(3)))
            if data:
                candidates.append(data)
        except Exception:
            pass

    for match in MD_IMG_RE.finditer(text):
        candidates.append(("url", match.group(1)))

    if not candidates:
        return None

    last = candidates[-1]
    if isinstance(last, tuple) and last[0] == "url":
        if not _safe_image_url(last[1]):
            log.warning("拒绝下载非公网图片链接: %s", last[1])
            return None
        try:
            with urllib.request.urlopen(last[1], timeout=120) as resp:
                data = resp.read()
            if not data:
                return None
            _, ext = detect_mime(data)
            return data, ext
        except Exception as exc:  # noqa: BLE001
            log.warning("下载图片链接失败: %s", exc)
            return None

    data = last
    _, ext = detect_mime(data)
    return data, ext


def extract_json(text: str) -> dict | None:
    """从可能带 Markdown 围栏/前后文的文本里提取第一个 JSON 对象。"""
    if not text:
        return None
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass

    start = stripped.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(stripped)):
        ch = stripped[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(stripped[start:i + 1])
                        return obj if isinstance(obj, dict) else None
                    except Exception:
                        return None
    return None
