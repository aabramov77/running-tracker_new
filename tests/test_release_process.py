"""Проверки рабочего процесса выпуска без обращения к GitHub и Cloud Run."""
import re
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

REPO = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO / ".github/workflows"


def _workflow(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["AGENTS.md", "CLAUDE.md", "README.md", "openspec/config.yaml"])
def test_release_instructions(name):
    text = (REPO / name).read_text(encoding="utf-8")
    if name == "openspec/config.yaml":
        context = text.split("context: |\n", 1)[1]
        text = re.split(r"^\S", context, maxsplit=1, flags=re.M)[0]
        assert "только merge из Dev" not in text
    assert "`fix/N-слаг` от `Dev`" in text
    assert "`hotfix/слаг` от `origin/main`" in text
    assert (REPO / "docs/release-process.md").is_file()
    assert "](docs/release-process.md)" in text
    for obsolete in ("только в ветке `Dev`", "Коммиты только в `Dev`"):
        assert obsolete not in text


def _run_block(workflow, step):
    """Извлекаем весь многострочный run до следующего шага."""
    body = workflow.split(f"- name: {step}\n", 1)[1].split("        run: |\n", 1)[1]
    return dedent(body.split("\n      - ", 1)[0])


def test_pr_workflow_is_read_only():
    text = _workflow("pull-request.yml")
    assert "on:\n  pull_request:\n    branches: [main]" in text
    assert "permissions:\n  contents: read" in text
    assert re.findall(r"^  ([\w-]+):$", text.split("jobs:\n")[1], re.M) == ["pr-tests"]
    for forbidden in ("pull_request_target", "paths:", "paths-ignore:", "secrets", "write"):
        assert forbidden not in text
    assert "persist-credentials: false" in text
    for setting in ("python-version: '3.11'", 'pip install -r requirements.txt "pytest==8.*"',
                    'python -m pytest -o addopts="" -rs'):
        assert setting in text and setting in _workflow("deploy-cloudrun.yml")


@pytest.mark.parametrize("version, git_status, success, message", [
    ("1.0.0", 2, True, "1.0.0"),
    ("1.0.0", 0, False, "1.0.0 уже занята"),
    ("1.0.0", 128, False, "git: 128"),
    ("v1.0.0", 2, False, "VERSION"),
    ("1.0.0\n2.0.0", 2, False, "VERSION"),
    ("", 2, False, "VERSION"),
])
def test_pr_version_check(tmp_path, version, git_status, success, message):
    (tmp_path / "VERSION").write_bytes((version + "\n").encode())
    block = _run_block(_workflow("pull-request.yml"), "Проверить VERSION и тег")
    stub = f'git() {{ echo "git $*"; return {git_status}; }}\n'
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", stub + block],
                            cwd=tmp_path, capture_output=True, encoding="utf-8")
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    assert message in result.stdout
    if version == "1.0.0":
        assert "git ls-remote --exit-code --tags origin refs/tags/v1.0.0\n" in result.stdout
    else:
        assert "git ls-remote" not in result.stdout


@pytest.mark.parametrize("env, service", [("dev", "runs-api-dev"), ("prod", "runs-api")])
def test_deploy_labels_and_traffic(tmp_path, env, service):
    (tmp_path / "VERSION").write_bytes(b"1.0.0\n")
    block = _run_block(_workflow("deploy-cloudrun.yml"), "Deploy to Cloud Run")
    values = {
        "steps.env.outputs.service": service,
        "steps.env.outputs.env": env,
        "steps.env.outputs.bucket": "test-bucket",
        "vars.GCP_PROJECT_ID": "test-project",
        "steps.garmin.outputs.env": ",GARMIN_MODE=admin",
        "steps.telegram.outputs.env": ",TELEGRAM_MODE=admin",
        "steps.garmin.outputs.secrets": "--set-secrets=G=g:latest",
        "steps.telegram.outputs.secrets": ",T=t:latest",
    }
    block = re.sub(r"\$\{\{ (.*?) \}\}", lambda m: values[m[1]], block)
    stub = 'GITHUB_SHA=abcdef1234567890\ngcloud() { echo "$*"; }\n'
    result = subprocess.run(["bash", "-ec", stub + block], cwd=tmp_path,
                            capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    deploy, traffic = result.stdout.splitlines()
    assert deploy == (
        f"run deploy {service} --labels=release=1-0-0,commit=abcdef123456 "
        "--source=. --function=runs_api --base-image=python311 --region=europe-west1 "
        "--allow-unauthenticated --set-env-vars=BUCKET_NAME=test-bucket,"
        f"LLM_KEY_SECRET=projects/test-project/secrets/llm-api-key-{env},"
        "GARMIN_MODE=admin,TELEGRAM_MODE=admin --set-secrets=G=g:latest,T=t:latest "
        "--project=test-project"
    )
    assert traffic == (f"run services update-traffic {service} --to-latest "
                       "--region=europe-west1 --project=test-project")
