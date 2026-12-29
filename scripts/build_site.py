"""Сборка статического сайта для GitHub Pages и Cloudflare Pages."""
import hashlib
import os
import posixpath
import re
import shutil
import sys
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit


FILES = (
    "index.html", "privacy.html", "privacy-en.html", "terms.html", "terms-en.html",
    "app.js", "style.css", "landing.css",
)
DIRECTORIES = ("brand", "vendor")
ALLOWED_SUFFIXES = {".html", ".css", ".js", ".png"}
CSS_URL = re.compile(r"""\burl\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)""", re.I)
VERSION_ELEMENT = '<span id="app-version">локальная</span>'
ATTRIBUTE = re.compile(r"""\s+([^\s=/>]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")


def _version(root):
    number = (root / "VERSION").read_text(encoding="utf-8").removesuffix("\n")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", number):
        raise ValueError("VERSION: ожидается одна строка X.Y.Z")
    commit = os.getenv("GITHUB_SHA") or os.getenv("CF_PAGES_COMMIT_SHA")
    if not commit:
        return number
    if not re.fullmatch(r"[0-9a-fA-F]{7,}", commit):
        raise ValueError("Неверный идентификатор коммита сборки")
    return f"{number} · {commit[:7]}"


def _site_files(root):
    files = [root / name for name in FILES]
    for name in DIRECTORIES:
        directory = root / name
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Нет каталога сайта: {name}")
        for path in sorted(directory.rglob("*")):
            if path.is_symlink() or path.name.startswith("."):
                raise ValueError(f"Недопустимый путь: {path.relative_to(root)}")
            if not path.is_dir():
                files.append(path)

    for path in files:
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Нет файла сайта: {path.relative_to(root)}")
        if path.suffix not in ALLOWED_SUFFIXES:
            raise ValueError(f"Недопустимый тип файла: {path.relative_to(root)}")
    return [path.relative_to(root) for path in files]


def _css_links(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    for quoted, single, plain in CSS_URL.findall(text):
        yield quoted or single or plain


class _PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        if tag == "style":
            self.in_style = True
        for name, value in attrs:
            if name in ("src", "href") and value:
                self.links.append(value)
            elif name == "style" and value:
                self.links.extend(_css_links(value))

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.links.extend(_css_links(data))


def _local_target(source, url):
    if url.scheme or url.netloc or not url.path:
        return None
    path = unquote(url.path)
    if path.endswith("/"):
        path += "index.html"
    # Сохраняем начальный «/»: на GitHub Pages сайт лежит в подкаталоге.
    return posixpath.normpath(posixpath.join(source.parent.as_posix(), path))


def _check_links(output, files):
    # Сравниваем адреса с учётом регистра и на Windows, как на сервере.
    published = {path.as_posix() for path in files}
    missing = []
    for source in files:
        if source.suffix not in (".html", ".css"):
            continue
        text = (output / source).read_text(encoding="utf-8")
        if source.suffix == ".html":
            page = _PageLinks()
            page.feed(text)
            page.close()
            links = page.links
        else:
            links = _css_links(text)
        for link in links:
            url = urlsplit(link.strip())
            target = _local_target(source, url)
            if target is not None and target not in published:
                missing.append(f"{source.as_posix()} → {url.path}")
    if missing:
        raise ValueError("Нет файлов в сборке:\n" + "\n".join(missing))


class _PageTemplate(HTMLParser):
    """Меняем только нужные участки исходных тегов, сохраняя кавычки и CRLF."""

    def __init__(self, source, hashes):
        super().__init__()
        self.source = source
        self.hashes = hashes
        self.version_positions = []
        self.edits = []

    def handle_starttag(self, tag, attrs):
        line, column = self.getpos()
        start = self.line_starts[line - 1] + column
        if ("id", "app-version") in attrs:
            self.version_positions.append(start)
        if not any(key in ("src", "href") for key, _ in attrs):
            return
        for attr in ATTRIBUTE.finditer(self.get_starttag_text()):
            if attr[1].lower() not in ("src", "href"):
                continue
            raw = attr[attr.lastindex]
            url = urlsplit(unescape(raw).strip())
            target = _local_target(self.source, url)
            if not target or not target.endswith((".js", ".css")):
                continue
            if any(key == "v" for key, _ in parse_qsl(url.query, keep_blank_values=True)):
                raise ValueError(f"{self.source} → {raw}: уберите ручной ?v=")
            if target not in self.hashes:
                continue  # Все отсутствующие файлы вместе перечислит _check_links.
            path, sep, fragment = raw.strip().partition("#")
            suffix = "&amp;" if "?" in path else "?"
            value = f"{path}{suffix}v={self.hashes[target]}{sep}{fragment}"
            left, right = attr.span(attr.lastindex)
            self.edits.append((start + left, start + right, value))

    def render(self, html, version):
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.feed(html)
        self.close()
        if self.source.as_posix() == "index.html":
            if (len(self.version_positions) != 1
                    or not html.startswith(VERSION_ELEMENT, self.version_positions[0])):
                raise ValueError("index.html: нужен ровно один элемент app-version")
            start = self.version_positions[0]
            self.edits.append((start, start + len(VERSION_ELEMENT), f'<span id="app-version">{version}</span>'))
        for left, right, value in sorted(self.edits, reverse=True):
            html = html[:left] + value + html[right:]
        return html


def build_site(root: Path, output: Path):
    """Проверить входные файлы и собрать сайт с номером версии в справке."""
    files = _site_files(root)
    version = _version(root)
    if root.resolve().is_relative_to(output.resolve()):
        raise ValueError(f"Каталог вывода содержит исходники: {output}")
    if output.exists():
        shutil.rmtree(output)
    hashes = {}
    for relative in files:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if relative.suffix != ".html":
            shutil.copyfile(root / relative, target)
            if relative.suffix in (".js", ".css"):
                hashes[relative.as_posix()] = hashlib.sha256(target.read_bytes()).hexdigest()[:10]
    for relative in files:
        if relative.suffix == ".html":
            html = (root / relative).read_bytes().decode("utf-8")
            page = _PageTemplate(relative, hashes).render(html, version)
            (output / relative).write_bytes(page.encode("utf-8"))
    _check_links(output, files)


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[1]
    try:
        build_site(repo, repo / "_site")
    except (OSError, ValueError) as error:
        sys.exit(f"Ошибка сборки сайта: {error}")
