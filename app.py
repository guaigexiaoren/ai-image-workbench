"""自动化生图 · 最小可运行版

扫描“运营/日期/货号/衣服图|模特图”素材目录，建立一个货号一个主任务，
在本地网页查看任务和素材数量。只换衣服、不换脸。

运行：
    py -3.13 app.py scan
    py -3.13 app.py serve
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

APP_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = Path(
    r"C:\Users\YYMY\Desktop\待制作素材-丽霞麻享-20261202"
)
DB_PATH = APP_DIR / "run" / "state.db"
CONFIG_PATH = APP_DIR / "config.json"

GARMENT_NAMES = {"衣服图", "衣服", "garment"}
MODEL_NAMES = {"模特图", "模特", "model"}
IGNORED_DIRS = {
    "备份", "backup", "副本", "temp", "tmp", "临时", "缓存",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
MAX_GARMENTS = 13


def load_root() -> Path:
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            value = str(data.get("root") or "").strip()
            if value:
                return Path(value)
        except Exception:
            pass
    return DEFAULT_ROOT


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_key TEXT NOT NULL UNIQUE,
            project TEXT NOT NULL,
            product_code TEXT NOT NULL,
            source_dir TEXT NOT NULL,
            task_type TEXT NOT NULL DEFAULT 'normal',
            garment_count INTEGER NOT NULL DEFAULT 0,
            model_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'ready',
            error TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    return conn


def collect_images(folder: Path) -> list[Path]:
    result: list[Path] = []
    if not folder.is_dir():
        return result
    for root, dirs, files in os.walk(folder):
        dirs[:] = [
            name
            for name in dirs
            if name.casefold() not in IGNORED_DIRS
            and not name.startswith(".")
        ]
        for name in files:
            if Path(name).suffix.lower() in IMAGE_SUFFIXES:
                result.append(Path(root) / name)
    return sorted(result, key=lambda p: str(p).casefold())


def _child_dir(parent: Path, names: set[str]) -> Path | None:
    try:
        for child in parent.iterdir():
            if child.is_dir() and child.name.casefold() in names:
                return child
    except OSError:
        return None
    return None


def load_metadata(root: Path) -> dict[str, dict]:
    path = root / "任务信息.json"
    if not path.is_file():
        return {}
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {
        str(row.get("task_key") or ""): row
        for row in rows
        if row.get("task_key")
    }


def scan(root: Path) -> dict:
    conn = connect()
    metadata = load_metadata(root)
    created = 0
    updated = 0
    errors = 0
    seen: set[str] = set()
    try:
        if not root.is_dir():
            raise SystemExit(f"素材根目录不存在：{root}")
        for garment_dir in root.rglob("*"):
            if not garment_dir.is_dir():
                continue
            if garment_dir.name.casefold() not in GARMENT_NAMES:
                continue
            product_dir = garment_dir.parent
            model_dir = _child_dir(product_dir, MODEL_NAMES)
            garments = collect_images(garment_dir)
            models = collect_images(model_dir) if model_dir else []
            rel = product_dir.relative_to(root)
            parts = rel.parts
            project = parts[0] if parts else "未分类"
            meta = metadata.get(rel.as_posix(), {})
            task_type = meta.get("task_type") or (
                "buyer_show"
                if any("买家秀" in part for part in parts)
                else "normal"
            )
            error = ""
            if not garments:
                error = "衣服图为空"
            elif len(garments) > MAX_GARMENTS:
                error = (
                    f"衣服图 {len(garments)} 张，超过 {MAX_GARMENTS} 张上限"
                )
            status = "blocked" if error else "ready"
            if error:
                errors += 1
            key = rel.as_posix()
            seen.add(key)
            existing = conn.execute(
                "SELECT id FROM tasks WHERE task_key = ?", (key,)
            ).fetchone()
            values = (
                project,
                product_dir.name,
                str(product_dir),
                task_type,
                len(garments),
                len(models),
                status,
                error,
                time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            if existing:
                conn.execute(
                    """
                    UPDATE tasks
                    SET project=?, product_code=?, source_dir=?,
                        task_type=?, garment_count=?, model_count=?,
                        status=?, error=?, updated_at=?
                    WHERE task_key=?
                    """,
                    (*values, key),
                )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO tasks (
                        project, product_code, source_dir, task_type,
                        garment_count, model_count, status, error,
                        updated_at, task_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (*values, key),
                )
                created += 1
        if seen:
            placeholders = ",".join("?" * len(seen))
            conn.execute(
                f"DELETE FROM tasks WHERE task_key NOT IN ({placeholders})",
                tuple(seen),
            )
        conn.commit()
        return {
            "root": str(root),
            "created": created,
            "updated": updated,
            "blocked": errors,
            "total": len(seen),
        }
    finally:
        conn.close()


def list_tasks() -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY project, source_dir"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>自动化生图 · 任务</title>
<style>
body{font-family:"Microsoft YaHei",sans-serif;background:#f5f7fb;color:#243044;margin:0}
main{max-width:1280px;margin:0 auto;padding:28px 24px}
h1{font-size:24px;margin:0 0 6px}
.meta{color:#60708a;margin-bottom:18px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #dce5f2}
th,td{padding:9px 11px;border-bottom:1px solid #e7edf6;text-align:left;font-size:13px}
th{background:#eaf0fb;color:#1f3350}
td.num{text-align:right}
.badge{display:inline-block;padding:2px 8px;border-radius:9px;font-size:12px}
.ready{background:#e5f5ec;color:#2a7a50}
.blocked{background:#fdeeee;color:#a63c3c}
</style>
</head>
<body><main>
<h1>自动化生图 · 主任务</h1>
<div class="meta">素材根目录：__ROOT__ · 共 __TOTAL__ 个货号 · 只换衣服，不换脸</div>
<table>
<thead><tr>
<th>运营</th><th>货号</th><th>类型</th><th>衣服图</th><th>模特图</th>
<th>状态</th><th>说明</th><th>素材目录</th>
</tr></thead>
<tbody>
__ROWS__
</tbody>
</table>
</main></body></html>
"""


def render_page(root: Path) -> bytes:
    tasks = list_tasks()

    def kind(value: str) -> str:
        return "买家秀" if value == "buyer_show" else "普通"

    rows = []
    for task in tasks:
        badge = (
            '<span class="badge ready">可制作</span>'
            if task["status"] == "ready"
            else '<span class="badge blocked">需处理</span>'
        )
        rows.append(
            "<tr>"
            f"<td>{html.escape(task['project'])}</td>"
            f"<td>{html.escape(task['product_code'])}</td>"
            f"<td>{kind(task['task_type'])}</td>"
            f"<td class='num'>{task['garment_count']}</td>"
            f"<td class='num'>{task['model_count']}</td>"
            f"<td>{badge}</td>"
            f"<td>{html.escape(task['error'] or '—')}</td>"
            f"<td>{html.escape(task['source_dir'])}</td>"
            "</tr>"
        )
    page = (
        PAGE.replace("__ROOT__", html.escape(str(root)))
        .replace("__TOTAL__", str(len(tasks)))
        .replace("__ROWS__", "\n".join(rows) or "<tr><td colspan='8'>暂无任务，请先运行 scan</td></tr>")
    )
    return page.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    root: Path = DEFAULT_ROOT

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/tasks":
            body = json.dumps(
                {"root": str(self.root), "tasks": list_tasks()},
                ensure_ascii=False,
            ).encode("utf-8")
            self._send(200, "application/json; charset=utf-8", body)
            return
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", render_page(self.root))
            return
        self._send(404, "text/plain; charset=utf-8", b"not found")

    def do_POST(self) -> None:
        if urlparse(self.path).path == "/api/scan":
            summary = scan(self.root)
            self._send(
                200,
                "application/json; charset=utf-8",
                json.dumps(summary, ensure_ascii=False).encode("utf-8"),
            )
            return
        self._send(404, "text/plain; charset=utf-8", b"not found")

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        print("%s %s" % (self.address_string(), fmt % args))


def main() -> int:
    parser = argparse.ArgumentParser(description="自动化生图最小版")
    parser.add_argument("command", choices=("scan", "serve"))
    parser.add_argument("--root", default="")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    args = parser.parse_args()
    root = Path(args.root).expanduser() if args.root else load_root()
    if args.command == "scan":
        print(json.dumps(scan(root), ensure_ascii=False, indent=2))
        return 0
    scan(root)
    Handler.root = root
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"自动化生图已启动：http://{args.host}:{args.port}")
    print(f"素材根目录：{root}")
    print("Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
