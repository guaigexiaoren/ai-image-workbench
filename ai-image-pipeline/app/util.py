"""通用工具：文件、图片、时间。图片后端按 Pillow → sips → PowerShell 兜底。"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

IS_WINDOWS = os.name == "nt"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

IGNORE_DIR_NAMES = {"AI成片", "AI成品", "run", ".tmp", "@eaDir", "#recycle", "$RECYCLE.BIN", "人脸图"}
IGNORE_FILE_SUFFIXES = (".part", ".crdownload", ".tmp", ".download", "~")


def is_image(name: str) -> bool:
    return Path(name).suffix.lower() in IMAGE_EXTS


def is_ignored(name: str) -> bool:
    """目录/文件名是否应忽略。注意：人脸图 是项目级目录，由调用方显式处理。"""
    if not name or name.startswith("."):
        return True
    if name in IGNORE_DIR_NAMES:
        return True
    if name.startswith("._"):
        return True
    low = name.lower()
    if low in {".ds_store", "thumbs.db"}:
        return True
    if low.startswith("~$"):
        return True
    if low.endswith(IGNORE_FILE_SUFFIXES):
        return True
    return False


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk_size)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def natural_key(text: str):
    """让 2.jpg 排在 10.jpg 前面。"""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def list_images(directory: str | Path) -> list[Path]:
    p = Path(directory)
    if not p.is_dir():
        return []
    items = [
        x for x in p.iterdir()
        if x.is_file() and is_image(x.name) and not is_ignored(x.name)
    ]
    items.sort(key=lambda x: natural_key(x.name))
    return items


def detect_mime(data: bytes) -> tuple[str, str]:
    """返回 (mime, ext)。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return "image/png", "png"


def mime_for_path(path: str | Path) -> str:
    return MIME_BY_EXT.get(Path(path).suffix.lower(), "image/png")


def to_data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _load_pillow():
    try:
        from PIL import Image, ImageOps
        return Image, ImageOps
    except Exception:  # noqa: BLE001 - 没装 Pillow 就用系统后端
        return None


def _powershell_path() -> str:
    if not IS_WINDOWS:
        return ""
    return shutil.which("powershell") or shutil.which("pwsh") or ""


def image_backend() -> str:
    if _load_pillow():
        return "Pillow"
    if shutil.which("sips"):
        return "sips"
    if _powershell_path():
        return "PowerShell"
    return ""


def _prepare_with_pillow(src: Path, target: Path, max_edge: int) -> bool:
    pil = _load_pillow()
    if not pil:
        return False
    Image, ImageOps = pil
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
            im.thumbnail((max_edge, max_edge), Image.LANCZOS)
            im.save(target, format="JPEG", quality=90, optimize=True)
        return target.exists() and target.stat().st_size > 0
    except Exception:  # noqa: BLE001
        return False


def _prepare_with_sips(src: Path, target: Path, max_edge: int) -> bool:
    if not shutil.which("sips"):
        return False
    try:
        subprocess.run(
            ["sips", "-Z", str(max_edge), "-s", "format", "jpeg", str(src), "--out", str(target)],
            check=True, capture_output=True, timeout=60,
        )
        return target.exists() and target.stat().st_size > 0
    except Exception:  # noqa: BLE001
        return False


def _prepare_with_powershell(src: Path, target: Path, max_edge: int) -> bool:
    ps = _powershell_path()
    if not ps:
        return False
    script = r"""
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
$src = $env:AI_IMG_SRC
$dst = $env:AI_IMG_DST
$max = [int]$env:AI_IMG_MAX
$img = [System.Drawing.Image]::FromFile($src)
try {
  $ratio = [Math]::Min(1.0, $max / [Math]::Max($img.Width, $img.Height))
  $w = [int][Math]::Round($img.Width * $ratio)
  $h = [int][Math]::Round($img.Height * $ratio)
  $bmp = New-Object System.Drawing.Bitmap($w, $h)
  try {
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    try {
      $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
      $g.DrawImage($img, 0, 0, $w, $h)
    } finally { $g.Dispose() }
    $bmp.Save($dst, [System.Drawing.Imaging.ImageFormat]::Jpeg)
  } finally { $bmp.Dispose() }
} finally { $img.Dispose() }
"""
    env = dict(os.environ, AI_IMG_SRC=str(src), AI_IMG_DST=str(target), AI_IMG_MAX=str(max_edge))
    try:
        subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            check=True, capture_output=True, timeout=60, env=env,
        )
        return target.exists() and target.stat().st_size > 0
    except Exception:  # noqa: BLE001
        return False


def prepare_image(src: str | Path, cache_dir: str | Path, max_edge: int = 2048) -> tuple[bytes, str]:
    """把参考图缩到 max_edge 并转 jpeg，控制请求体；失败则原样返回。"""
    src = Path(src)
    original = src.read_bytes()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(original).hexdigest()[:16]
    target = cache_dir / f"{digest}.jpg"
    if target.exists() and target.stat().st_size > 0:
        return target.read_bytes(), "image/jpeg"
    try:
        # 先写唯一临时文件再原子替换，避免多个 worker 同时缩放同一张图时读到半写文件。
        fd, tmp_name = tempfile.mkstemp(dir=str(cache_dir), prefix=f"{digest}.", suffix=".tmp")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            ok = (
                _prepare_with_pillow(src, tmp, max_edge)
                or _prepare_with_sips(src, tmp, max_edge)
                or _prepare_with_powershell(src, tmp, max_edge)
            )
            if ok and tmp.stat().st_size > 0:
                os.replace(tmp, target)
                data = target.read_bytes()
                if data:
                    return data, "image/jpeg"
        finally:
            if tmp.exists():
                tmp.unlink()
    except Exception:
        pass
    return original, mime_for_path(src)


def atomic_write(path: str | Path, data: bytes) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def cleanup_cache(cache_dir: str | Path, max_age_days: int = 30) -> int:
    """删除超过 max_age_days 未使用的缓存文件，避免无限增长。"""
    root = Path(cache_dir)
    if not root.is_dir():
        return 0
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    for path in root.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    n = len(data)
    while i + 9 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 4 > n:
            break
        length = int.from_bytes(data[i + 2:i + 4], "big")
        if length < 2:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height = int.from_bytes(data[i + 5:i + 7], "big")
            width = int.from_bytes(data[i + 7:i + 9], "big")
            return (width, height) if width and height else None
        i += 2 + length
    return None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        return (
            1 + int.from_bytes(data[24:27], "little"),
            1 + int.from_bytes(data[27:30], "little"),
        )
    if chunk == b"VP8 ":
        start = data.find(b"\x9d\x01\x2a", 20)
        if start < 0 or start + 7 > len(data):
            return None
        width = int.from_bytes(data[start + 3:start + 5], "little") & 0x3FFF
        height = int.from_bytes(data[start + 5:start + 7], "little") & 0x3FFF
        return (width, height) if width and height else None
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        b = data[21:25]
        width = 1 + (((b[1] & 0x3F) << 8) | b[0])
        height = 1 + (((b[3] & 0x0F) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
        return width, height
    return None


def _image_size_pure(path: str | Path) -> tuple[int, int] | None:
    """不依赖外部命令读宽高；覆盖 jpg/png/gif/webp。"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n"):
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return (width, height) if width and height else None
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        width = int.from_bytes(data[6:8], "little")
        height = int.from_bytes(data[8:10], "little")
        return (width, height) if width and height else None
    if data.startswith(b"\xff\xd8\xff"):
        return _jpeg_size(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp_size(data)
    return None


def _image_size_powershell(path: str | Path) -> tuple[int, int] | None:
    ps = _powershell_path()
    if not ps:
        return None
    script = r"""
Add-Type -AssemblyName System.Drawing
$img = [System.Drawing.Image]::FromFile($env:AI_IMG_SRC)
try { Write-Output "$($img.Width) $($img.Height)" } finally { $img.Dispose() }
"""
    env = dict(os.environ, AI_IMG_SRC=str(path))
    try:
        r = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=30, env=env,
        )
        parts = r.stdout.strip().split()
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    except Exception:  # noqa: BLE001
        pass
    return None


def image_size(path: str | Path) -> tuple[int, int] | None:
    """读宽高：先纯 Python，再用系统后端兜底。"""
    size = _image_size_pure(path)
    if size:
        return size
    if shutil.which("sips"):
        try:
            r = subprocess.run(
                ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                capture_output=True, text=True, timeout=30,
            )
            width = height = None
            for line in r.stdout.splitlines():
                line = line.strip()
                if line.startswith("pixelWidth:"):
                    width = int(line.split(":", 1)[1].strip())
                elif line.startswith("pixelHeight:"):
                    height = int(line.split(":", 1)[1].strip())
            if width and height:
                return width, height
        except Exception:  # noqa: BLE001
            pass
    pil = _load_pillow()
    if pil:
        Image, _ = pil
        try:
            with Image.open(path) as im:
                return im.size
        except Exception:  # noqa: BLE001
            pass
    return _image_size_powershell(path)


ASPECT_RATIOS = [(1, 1), (2, 3), (3, 2), (3, 4), (4, 3), (4, 5), (5, 4), (9, 16), (16, 9), (21, 9)]


def best_aspect_ratio(path: str | Path) -> str | None:
    """按原图宽高比选最接近的标准画幅，用于出图时锁定比例。"""
    size = image_size(path)
    if not size or not size[1]:
        return None
    target = size[0] / size[1]
    w, h = min(ASPECT_RATIOS, key=lambda r: abs(r[0] / r[1] - target))
    return f"{w}:{h}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def epoch_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def now_epoch() -> float:
    return time.time()


def make_solid_png(width: int = 64, height: int = 64, rgb: tuple[int, int, int] = (200, 200, 200)) -> bytes:
    """生成纯色 PNG，用于测试和本地假 API，避免引入 Pillow。"""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
