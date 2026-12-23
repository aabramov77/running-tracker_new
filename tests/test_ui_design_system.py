"""Дизайн-система и база образцов (change ui-expert-agent, задача 2.4).

Без PyYAML: таблицы design-system.md разбираются построчно. Ключевая
проверка — документ не расходится со стилями (спека design-system,
«Документ не расходится со стилями»): цвета совпадают с переменными
style.css в обеих темах в обе стороны, контраст пересчитан с точностью
0,02, падение называет переменную.
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DOC = REPO / "docs" / "ui" / "design-system.md"
REFERENCES = REPO / "docs" / "ui" / "references.md"
STYLE = REPO / "style.css"

TOLERANCE = 0.02


# ── style.css: переменные обеих тем ──────────────────────────────────────────

def _root_blocks():
    """(блок светлой темы, блок тёмной темы) из style.css."""
    text = STYLE.read_text(encoding="utf-8")
    light = re.search(r":root\s*\{(.*?)\n\}", text, flags=re.DOTALL)
    dark = re.search(r"prefers-color-scheme: dark\)\s*\{\s*:root\s*\{(.*?)\n\}",
                     text, flags=re.DOTALL)
    assert light and dark, "в style.css не найдены :root и тёмная тема"
    return light.group(1), dark.group(1)


def _variables(block):
    return {m.group(1): m.group(2).strip()
            for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;]+);", block)}


LIGHT, DARK = _variables(_root_blocks()[0]), _variables(_root_blocks()[1])

DASH = "—"     # прочерк в таблице: в тёмной теме значение не переопределено


# ── design-system.md: таблица «Цвета» ────────────────────────────────────────

def _section(name):
    text = DOC.read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(name)}.*?^(?=^## )", text,
                      flags=re.DOTALL | re.MULTILINE)
    assert match, f"в design-system.md нет раздела «{name}»"
    return match.group(0)


def _color_rows():
    """Словарь переменная → (светлое значение, тёмное значение или None)."""
    rows = {}
    for line in _section("Цвета").splitlines():
        if not line.startswith("| `--"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        assert len(cells) >= 4, f"строка без четырёх колонок: {line}"
        name = cells[0].strip("`")
        light = cells[1].strip("`")
        dark = cells[2].strip("`")
        assert name not in rows, f"переменная {name} в таблице дважды"
        rows[name] = (light, None if dark == DASH else dark)
    return rows


def test_color_table_covers_all_style_variables():
    """Обе стороны: каждая переменная style.css есть в документе и наоборот."""
    rows = _color_rows()
    assert rows, "таблица «Цвета» пуста"
    missing = (LIGHT.keys() | DARK.keys()) - rows.keys()
    extra = rows.keys() - (LIGHT.keys() | DARK.keys())
    assert not missing, f"переменных нет в документе: {sorted(missing)}"
    assert not extra, f"в документе переменных нет в style.css: {sorted(extra)}"


def test_color_values_match_in_both_themes():
    for name, (light, dark) in _color_rows().items():
        assert light == LIGHT[name], \
            f"{name}: светлое значение {light!r} ≠ style.css {LIGHT[name]!r}"
        if dark is None:
            assert name not in DARK, \
                f"{name}: в style.css есть тёмное значение {DARK[name]!r}, " \
                f"а в документе прочерк"
        else:
            assert name in DARK, f"{name}: в документе есть тёмное значение, " \
                                 f"а в style.css тёмная тема его не переопределяет"
            assert dark == DARK[name], \
                f"{name}: тёмное значение {dark!r} ≠ style.css {DARK[name]!r}"


# ── Контраст: пересчёт по значениям документа и стилей ───────────────────────

def _resolve(name, theme):
    """Значение переменной в теме; без переопределения — светлое."""
    if not name.startswith("--"):
        return name                      # literal вроде white
    value = theme.get(name, LIGHT.get(name))
    match = re.fullmatch(r"var\((--[\w-]+)\)", value or "")
    return _resolve(match.group(1), theme) if match else value


def _rgb(value):
    value = value.strip()
    if value == "white":
        return (255.0, 255.0, 255.0)
    if value.startswith("#"):
        hexpart = value[1:]
        if len(hexpart) == 3:
            hexpart = "".join(c * 2 for c in hexpart)
        return tuple(float(int(hexpart[i:i + 2], 16)) for i in (0, 2, 4))
    match = re.match(r"rgba?\(([^)]+)\)", value)
    assert match, f"не разобрать цвет: {value!r}"
    parts = [p.strip() for p in match.group(1).split(",")]
    r, g, b = (float(p) for p in parts[:3])
    alpha = float(parts[3]) if len(parts) > 3 else 1.0
    return (r, g, b) if alpha >= 1 else (r * alpha, g * alpha, b * alpha)


def _luminance(color):
    def channel(x):
        x /= 255.0
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = map(channel, color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(fore, back):
    top, bottom = sorted((_luminance(fore), _luminance(back)), reverse=True)
    return (top + 0.05) / (bottom + 0.05)


def _contrast_rows():
    """Списки (текст, фон, светлое число, тёмное число, жирным?)."""
    rows = []
    for line in _section("Контраст").splitlines():
        if not line.startswith("| `") and not line.startswith("| **"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or cells[0] in ("Текст",) or cells[0].startswith("--"):
            continue
        if cells[1].startswith(":--"):
            continue
        bold = ["**" in c for c in cells[2:4]]
        try:
            light = float(cells[2].strip("*").replace(",", "."))
            dark = float(cells[3].strip("*").replace(",", "."))
        except ValueError:
            continue                       # не числовая строка таблицы
        rows.append((cells[0].strip("`* "), cells[1].strip("`"),
                     light, dark, bold))
    return rows


def test_contrast_table_is_not_empty():
    assert len(_contrast_rows()) >= 15, "таблица «Контраст» потеряла строки"


@pytest.mark.parametrize("row", _contrast_rows())
def test_contrast_row_recomputed(row):
    fore, back, stated_light, stated_dark, bold = row
    light = _contrast(_rgb(_resolve(fore, LIGHT)), _rgb(_resolve(back, LIGHT)))
    dark = _contrast(_rgb(_resolve(fore, DARK)), _rgb(_resolve(back, DARK)))
    assert abs(light - stated_light) <= TOLERANCE, \
        f"{fore} на {back}: светлая тема {stated_light} ≠ вычисленному {light:.2f}"
    assert abs(dark - stated_dark) <= TOLERANCE, \
        f"{fore} на {back}: тёмная тема {stated_dark} ≠ вычисленному {dark:.2f}"
    # Жирным в документе помечено «ниже 4,5» — сверяем и это.
    assert (bold[0] == (stated_light < 4.5)), \
        f"{fore} на {back}: светлая тема — жирность не совпадает с 4,5"
    assert (bold[1] == (stated_dark < 4.5)), \
        f"{fore} на {back}: тёмная тема — жирность не совпадает с 4,5"


# ── База образцов ────────────────────────────────────────────────────────────

FIELDS = ("Вид", "Вывод", "Источник", "Прочитано", "Надёжность",
          "Проверено", "Для приложения")


def _records():
    text = REFERENCES.read_text(encoding="utf-8")
    return [p for p in re.split(r"(?=^### U\d+\. )", text, flags=re.MULTILINE)
            if p.startswith("### U")]


def test_references_have_all_fields_and_link():
    assert _records(), "в references.md нет ни одной записи"
    for record in _records():
        header = record.splitlines()[0]
        for field in FIELDS:
            assert f"**{field}:**" in record, f"{header}: нет поля «{field}»"
        assert re.search(r"https://", record), f"{header}: нет ссылки https://"


def test_reference_numbers_are_unique():
    numbers = re.findall(r"^### U(\d+)\. ", REFERENCES.read_text(encoding="utf-8"),
                         flags=re.MULTILINE)
    assert numbers and len(numbers) == len(set(numbers)), \
        "номер записи U<N> переиспользован"


def test_unread_sources_are_low_reliability():
    for record in _records():
        header = record.splitlines()[0]
        read = re.search(r"\*\*Прочитано:\*\*(.+)", record)
        trust = re.search(r"\*\*Надёжность:\*\*(.+)", record)
        assert read and trust, header
        if "не прочитано" in read.group(1):
            assert trust.group(1).strip().lower().startswith("низкая"), \
                f"{header}: непрочитанный источник должен иметь низкую надёжность"
