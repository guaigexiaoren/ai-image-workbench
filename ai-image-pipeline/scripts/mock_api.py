#!/usr/bin/env python3.11
"""本地假 88API，用于零费用端到端测试。

用法：
  python3.11 scripts/mock_api.py --port 8899 --mode normal
模式：
  normal   正常返回（提示词 JSON / 质检 JSON / 一张 64x64 PNG）
  fail500  所有 POST 返回 500（模拟结果不明的服务端错误）
  empty    图片请求返回 200 但无图片
  timeout  直接断开连接（模拟超时/结果不明）
  qcfail   质检固定返回 fail
  promptfail 提示词固定返回非法 JSON（测试模板回退）
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.util import make_solid_png  # noqa: E402

PNG_BASE64 = base64.b64encode(make_solid_png(64, 64, (205, 190, 170))).decode("ascii")
MODE = "normal"

QC_ITEMS = [
    "person_identity_pose", "outfit_match", "background", "garment_shape",
    "garment_details", "wearing_logic", "lighting", "face_identity",
]


def qc_payload(fail: bool) -> dict:
    items = {
        name: {
            "verdict": "fail" if (fail and name == "garment_details") else "pass",
            "severity": 3 if (fail and name == "garment_details") else 1,
            "reason": "mock 强制失败" if (fail and name == "garment_details") else "mock pass",
            "evidence": "",
        }
        for name in QC_ITEMS
    }
    return {
        "items": items,
        "overall": "fail" if fail else "pass",
        "blocking_issues": (
            [{"item": "garment_details", "detail": "mock 强制失败", "severity": 3}]
            if fail else []
        ),
        "retry_advice": "mock",
    }


ANALYSIS = {
    "garment_keywords": {
        "top": {"category": "mock top", "colors": ["black"], "fabric": "mock", "fit": "regular",
                "collar": "mock", "sleeves": "long", "length": "hip", "waistline": "natural",
                "hem": "straight", "closures": "zip", "pockets": "side", "pattern": "solid",
                "trims": []},
        "bottom": {"category": "mock bottom", "colors": ["navy"], "fabric": "mock", "fit": "straight",
                   "length": "ankle", "waistline": "high", "hem": "straight", "closures": "zip",
                   "pockets": "side", "pattern": "solid"},
    },
    "length_hint": {
        "top": {"length": "hip", "waistline": "natural", "hem": "straight", "confidence": "high"},
        "bottom": {"length": "ankle", "waistline": "high", "hem": "straight", "confidence": "high"},
    },
    "risks": [],
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("[mock] " + (fmt % args) + "\n")

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text_response(self, text: str):
        self._send_json(200, {
            "choices": [{"message": {"role": "assistant", "content": text}}],
            "model": "mock",
        })

    def do_GET(self):
        if self.path.rstrip("/") in ("/v1/models", "/models"):
            return self._send_json(200, {
                "data": [
                    {"id": "gemini-3-pro-image"},
                    {"id": "gemini-3-pro"},
                    {"id": "mock-llm"},
                ]
            })
        return self._send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        text = json.dumps(body, ensure_ascii=False)

        if MODE == "timeout":
            self.close_connection = True
            return
        if MODE == "fail500":
            return self._send_json(500, {"error": "mock 500"})

        if "[TASK:FACE_SELECT]" in text:
            if MODE == "promptfail":
                return self._text_response("这不是 JSON")
            return self._text_response(json.dumps({
                "face_visible": True, "model_face_view": "正面",
                "best_face_index": 2, "confidence": "high", "reason": "mock",
            }, ensure_ascii=False))

        if "[TASK:GARMENT_ANALYZE]" in text:
            if MODE == "promptfail":
                return self._text_response("这不是 JSON")
            return self._text_response(json.dumps(ANALYSIS, ensure_ascii=False))

        if "[TASK:QC_JUDGE]" in text:
            return self._text_response(json.dumps(qc_payload(MODE == "qcfail"), ensure_ascii=False))

        if MODE == "empty":
            return self._text_response("没有图片")
        return self._text_response(f"mock image\n\n![result](data:image/png;base64,{PNG_BASE64})")


def main():
    global MODE
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--mode", default="normal",
                        choices=["normal", "fail500", "empty", "timeout", "qcfail", "promptfail"])
    args = parser.parse_args()
    MODE = args.mode
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"mock 88API listening on http://127.0.0.1:{args.port}/v1  mode={MODE}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
