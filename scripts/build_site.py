"""Сборка статического сайта для GitHub Pages и Cloudflare Pages."""
import posixpath
import re
import shutil
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


FILES = (
    "index.html", "privacy.html", "privacy-en.html", "terms.html", "terms-en.html",
    "app.js", "style.css", "landing.css",
)
DIRECTORIES = ("brand", "vendor")
ALLOWED_SUFFIXES = {".html", ".css", ".js", ".png"}
CSS_URL = re.compile(r"""\burl\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)""", re.I)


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
            if url.scheme or url.netloc or not url.path:
                continue
            path = unquote(url.path)
            if path.endswith("/"):
                path += "index.html"
            target = posixpath.normpath(posixpath.join(source.parent.as_posix(), path))
            # Сохраняем начальный «/»: на GitHub Pages сайт лежит в подкаталоге.
            if target not in published:
                missing.append(f"{source.as_posix()} → {url.path}")
    if missing:
        raise ValueError("Нет файлов в сборке:\n" + "\n".join(missing))


def build_site(root: Path, output: Path):
    """Проверить список до очистки каталога и скопировать файлы без изменений."""
    files = _site_files(root)
    if root.resolve().is_relative_to(output.resolve()):
        raise ValueError(f"Каталог вывода содержит исходники: {output}")
    if output.exists():
        shutil.rmtree(output)
    for relative in files:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, target)
    _check_links(output, files)


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[1]
    try:
        build_site(repo, repo / "_site")
    except (OSError, ValueError) as error:
        sys.exit(f"Ошибка сборки сайта: {error}")
