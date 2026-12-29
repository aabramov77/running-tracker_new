"""Состав сайта и проверки перед публикацией на обеих площадках."""
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.build_site import build_site


REPO = Path(__file__).resolve().parents[1]
EXPECTED = {
    "index.html", "privacy.html", "privacy-en.html", "terms.html", "terms-en.html",
    "app.js", "style.css", "landing.css", "vendor/qrcode-generator.js",
    "brand/garmin-connect-tile.png", "brand/logo-300.png",
}


@pytest.fixture
def source(tmp_path):
    """Копия для проверок с изменёнными файлами."""
    root = tmp_path / "source"
    for name in EXPECTED | {"scripts/build_site.py", "VERSION"}:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, target)
    return root


def test_site_contains_only_frontend(tmp_path):
    output = tmp_path / "site"
    build_site(REPO, output)
    files = {p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()}
    assert files == EXPECTED
    for name in files - {"index.html"}:
        assert (output / name).read_bytes() == (REPO / name).read_bytes(), name


@pytest.mark.parametrize("github, cloudflare, expected", [
    ("abc1234def", "", "2.10.3 · abc1234"),
    ("", "123beef456", "2.10.3 · 123beef"),
    ("", "", "2.10.3"),
])
def test_help_version(source, monkeypatch, github, cloudflare, expected):
    for key, value in (("GITHUB_SHA", github), ("CF_PAGES_COMMIT_SHA", cloudflare)):
        if value:
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.delenv(key, raising=False)
    (source / "VERSION").write_bytes(b"2.10.3\r\n")
    build_site(source, source / "_site")
    page = (source / "_site/index.html").read_text(encoding="utf-8")
    after_nav = page.split('class="card help-head"')[1].split("</nav>", 1)[1].split("</div>", 1)[0]
    assert f'<span id="app-version">{expected}</span>' in after_nav
    assert '<span id="app-version">локальная</span>' in (source / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("version", [None, b"", b"v1.0.0", b"1.0", b"1.0.0\n\n", b"1.0.0\n2.0.0"])
def test_invalid_version(source, version):
    path = source / "VERSION"
    if version is None:
        path.unlink()
    else:
        path.write_bytes(version)
    result = _run_build(source)
    assert result.returncode == 1 and "VERSION" in result.stderr


@pytest.mark.parametrize("count", [0, 2])
def test_version_element_required_once(source, count):
    path = source / "index.html"
    element = '<span id="app-version">локальная</span>'.encode()
    path.write_bytes(path.read_bytes().replace(element, element * count))
    with pytest.raises(ValueError, match="index.html.*app-version"):
        build_site(source, source / "_site")


def _asset_url(root, name):
    digest = hashlib.sha256((root / name).read_bytes()).hexdigest()[:10]
    return f"{name}?v={digest}".encode()


def test_asset_hashes_are_stable_and_only_track_content(source):
    output = source / "_site"
    original = {name: (source / name).read_bytes() for name in EXPECTED}
    build_site(source, output)
    first = {name: (output / name).read_bytes() for name in EXPECTED}
    for name in ("app.js", "vendor/qrcode-generator.js", "style.css", "landing.css"):
        assert b'"' + _asset_url(source, name) + b'"' in first["index.html"]
    build_site(source, output)
    for name in EXPECTED:
        assert (output / name).read_bytes() == first[name]
        assert (source / name).read_bytes() == original[name]

    before = _asset_url(source, "app.js")
    (source / "app.js").write_bytes(original["app.js"] + b"\n// changed\n")
    after = _asset_url(source, "app.js")
    build_site(source, output)
    assert before != after
    assert (output / "index.html").read_bytes() == first["index.html"].replace(before, after)


def test_html_substitution_preserves_other_bytes(source):
    page = source / "terms.html"
    raw = (b"<link href='./style.css#part'>\r\n<script src=app.js></script>\r\n"
           b'<script src="https://example.org/a.js?v=3"></script>\r\n'
           b'<link href="//example.org/a.css"><img src="brand/logo-300.png?v=2">\r\n'
           b'<!-- <script src="app.js?v=1"></script> -->\r\n')
    page.write_bytes(raw)
    build_site(source, source / "_site")
    expected = raw.replace(b"style.css", _asset_url(source, "style.css"))
    expected = expected.replace(b"src=app.js", b"src=" + _asset_url(source, "app.js"))
    assert (source / "_site/terms.html").read_bytes() == expected
    assert page.read_bytes() == raw


@pytest.mark.parametrize("tag, name", [
    ('<script src="./app.js?v=3"></script>', "app.js"),
    ("<link href='style.css?v=old'>", "style.css"),
])
def test_rejects_manual_asset_version(source, tag, name):
    (source / "privacy.html").write_text(tag, encoding="utf-8")
    result = _run_build(source)
    assert result.returncode == 1
    assert "privacy.html" in result.stderr and name in result.stderr and "?v=" in result.stderr


def test_rebuild_removes_old_files(tmp_path):
    output = tmp_path / "site"
    build_site(REPO, output)
    stale = output / "vendor/old.js"
    stale.touch()
    build_site(REPO, output)
    assert not stale.exists()


@pytest.mark.parametrize("name", [
    "landing.css", "brand/notes.md", "vendor/sub/code.py", "brand/.logo.png", "vendor/.test.js",
])
def test_invalid_input_fails_before_cleanup(source, name):
    target = source / name
    if name == "landing.css":
        target.unlink()
    else:
        target.parent.mkdir(exist_ok=True)
        target.touch()
    output = source / "_site"
    output.mkdir()
    previous = output / "previous.js"
    previous.touch()
    with pytest.raises(ValueError) as error:
        build_site(source, output)
    assert target.name in str(error.value)
    assert previous.exists()


def _run_build(source):
    return subprocess.run(
        [sys.executable, "-X", "utf8", source / "scripts/build_site.py"],
        cwd=source.parent, capture_output=True, encoding="utf-8",
    )


def test_cli_reports_all_missing_links(source):
    # Даже существующий исходник недоступен, если его нет в списке публикации.
    (source / "new.js").touch()
    for name, text in {
        "index.html": '<script src="new.js"></script>',
        "terms-en.html": '<a href="missing.html#part">Link</a>',
        "style.css": "body {background: url('brand/missing.png')}",
    }.items():
        with (source / name).open("a", encoding="utf-8") as file:
            file.write(text)
    result = _run_build(source)
    assert result.returncode == 1
    assert "index.html → new.js" in result.stderr
    assert "terms-en.html → missing.html" in result.stderr
    assert "style.css → brand/missing.png" in result.stderr


@pytest.mark.parametrize("name, text, link", [
    ("index.html", '<script src="/app.js"></script>', "/app.js"),
    ("terms.html", '<a href="/privacy.html">Privacy</a>', "/privacy.html"),
    ("style.css", "body {background: url(/brand/logo-300.png)}", "/brand/logo-300.png"),
])
def test_cli_rejects_domain_root_links(source, name, text, link):
    with (source / name).open("a", encoding="utf-8") as file:
        file.write(text)
    result = _run_build(source)
    assert result.returncode == 1
    assert f"{name} → {link}" in result.stderr


def test_valid_links(source):
    with (source / "index.html").open("a", encoding="utf-8") as file:
        file.write("""
            <script src="https://example.org/external.js"></script>
            <img src="//example.org/image.png">
            <a href="mailto:test@example.org">Email</a>
            <a href="#section">Section</a>
            <a href="./?code=1">Home</a>
            <a href="privacy.html#garmin">Privacy</a>
            <script src="./app.js"></script>
        """)
    (source / "vendor/theme.css").write_text("""
        a {background: url(../brand/logo-300.png?v=2#logo)}
        b {background: url("data:image/png;base64,AAAA")}
        c {background: url(https://example.org/external.png)}
    """, encoding="utf-8")
    build_site(source, source / "_site")


def test_pages_publishes_only_tested_main_build():
    workflow = (REPO / ".github/workflows/deploy-pages.yml").read_text(encoding="utf-8")
    header, jobs = workflow.split("\n  test:\n")
    test, deploy = jobs.split("\n  deploy:\n")
    assert "branches: [main]" in header and "workflow_dispatch:" in header
    assert "paths:" not in header and "paths-ignore:" not in header
    for job in (test, deploy):
        assert "    if: github.ref == 'refs/heads/main'" in job.splitlines()
    assert "run: python -m pytest" in test
    assert "    needs: test" in deploy.splitlines()
    assert "    environment: github-pages" in deploy.splitlines()
    for permission in ("pages: write", "id-token: write"):
        assert permission not in header + test
        assert f"      {permission}" in deploy.splitlines()
    assert (deploy.index("python3 scripts/build_site.py")
            < deploy.index("actions/upload-pages-artifact@v5")
            < deploy.index("path: _site")
            < deploy.index("actions/deploy-pages@v5"))
    assert "          path: _site" in deploy.splitlines()
