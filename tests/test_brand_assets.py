"""Знак приложения для внешних сервисов (OpenSpec change branding-image).

Garmin при подключении аккаунта показывает пользователю картинку по URL из
портала разработчика и принимает не больше 300×300. Тест держит файл в этих
рамках и сверяет цвет фона со знаком rt-mark в index.html.
"""
import re
import struct
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOGO = REPO / "brand" / "logo-300.png"
MAX_SIDE = 300


def test_logo_is_png_within_300():
    data = LOGO.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "brand/logo-300.png — не PNG"
    width, height = struct.unpack(">II", data[16:24])
    assert 0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE, (width, height)


def test_logo_matches_rt_mark_color():
    html = (REPO / "index.html").read_text(encoding="utf-8")
    m = re.search(r'<symbol id="rt-mark".*?fill="(#[0-9A-Fa-f]{6})"', html, re.S)
    assert m, "в index.html нет символа rt-mark с цветом фона"
    assert m.group(1).upper() == "#1D9E75", "знак сменил цвет — перерисуйте brand/logo-300.png"
