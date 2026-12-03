import base64
import http.client
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from helpers import make_cfg
from app.api88 import _not_sent, extract_assistant_text, extract_json, parse_image
from app.prompts import build_chat_body
from app.util import make_solid_png

PNG = make_solid_png(32, 32, (10, 20, 30))
B64 = base64.b64encode(PNG).decode("ascii")


class ParseImageTest(unittest.TestCase):
    def test_markdown_data_uri(self):
        parsed = parse_image(f"结果如下\n\n![x](data:image/png;base64,{B64})")
        self.assertIsNotNone(parsed)
        data, ext = parsed
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertEqual(ext, "png")

    def test_json_parts(self):
        text = json.dumps({
            "choices": [{
                "message": {
                    "content": [
                        {"type": "text", "text": "done"},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{B64}"}},
                    ]
                }
            }]
        })
        parsed = parse_image(text)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[1], "png")

    def test_b64_json(self):
        text = json.dumps({"data": [{"b64_json": B64}]})
        parsed = parse_image(text)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[1], "png")

    def test_no_image(self):
        self.assertIsNone(parse_image("服务返回了纯文本"))

    def test_last_image_wins(self):
        text = (
            f"![a](data:image/png;base64,{B64})\n"
            f"![b](data:image/png;base64,{B64})"
        )
        self.assertIsNotNone(parse_image(text))


class ChatBodyTest(unittest.TestCase):
    def test_gemini_image_gets_resolution(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            body = build_chat_body(cfg, "gemini-3-pro-image", "x", [], image_resolution="2K")
            self.assertEqual(
                body["extra_body"]["google"]["image_config"]["image_size"], "2K"
            )

    def test_text_model_has_no_extra_body(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            body = build_chat_body(cfg, "gemini-3.1-pro-preview", "x", [])
            self.assertNotIn("extra_body", body)


class NotSentTest(unittest.TestCase):
    def test_connection_refused_counts_as_not_sent(self):
        self.assertTrue(_not_sent(urllib.error.URLError(ConnectionRefusedError())))

    def test_remote_disconnected_counts_as_unknown(self):
        self.assertFalse(_not_sent(http.client.RemoteDisconnected("closed")))

    def test_dns_error_counts_as_not_sent(self):
        import socket
        self.assertTrue(_not_sent(urllib.error.URLError(socket.gaierror("dns"))))


class ExtractAssistantTextTest(unittest.TestCase):
    def test_string_content(self):
        raw = json.dumps({"choices": [{"message": {"content": '{"a": 1}'}}]})
        self.assertEqual(extract_assistant_text(raw), '{"a": 1}')

    def test_parts_content(self):
        raw = json.dumps({"choices": [{"message": {"content": [{"type": "text", "text": "hi"}]}}]})
        self.assertEqual(extract_assistant_text(raw), "hi")

    def test_plain_text_fallback(self):
        self.assertEqual(extract_assistant_text("plain"), "plain")


class ExtractJsonTest(unittest.TestCase):
    def test_fenced(self):
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_surrounding_text(self):
        self.assertEqual(extract_json('好的，结果如下：{"a": {"b": 2}} 完毕'), {"a": {"b": 2}})

    def test_invalid(self):
        self.assertIsNone(extract_json("这不是 JSON"))


if __name__ == "__main__":
    unittest.main()
