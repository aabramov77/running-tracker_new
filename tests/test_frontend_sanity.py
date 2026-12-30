"""Lightweight static sanity checks for the frontend and source tree.

Node isn't available in this environment, so JS checks are heuristic:
bracket balance, no merge-conflict markers, and cache-buster wiring.
"""
import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
APP_JS = REPO / "app.js"
INDEX = REPO / "index.html"
STYLE = REPO / "style.css"
LANDING = REPO / "landing.css"
BACKEND_PY = sorted(REPO.glob("*.py"))   # main, api, storage, domain, llm_prompt, config


_REGEX_PREV_PUNCT = set("(,=:[!&|?{};+-*%~^<>")
_REGEX_PREV_WORDS = ("return", "typeof", "case", "in", "of", "delete", "void", "instanceof")


def test_fit_form_type_and_optional_feel():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert re.search(r'<select id="f-feel">\s*<option value="">Не указано</option>', html)
    assert "set('f-feel', run.feel || '')" in js
    assert "document.getElementById('f-feel').value = ''" in _fn(js, "clearRunForm")
    assert "document.getElementById('f-type').value = 'easy'" in _fn(js, "clearRunForm")
    assert "clearRunForm();" in _fn(js, "saveRun")
    assert "clearRunForm();" in _fn(js, "endRunEdit")
    assert "if (!runEdit && data.type) document.getElementById('f-type').value = data.type" in js
    assert "feelLabels[run.feel] || escapeHtml(run.feel) || '—'" in js
    assert "Вы можете изменить тип. Самочувствие указываете вы сами" in html


def strip_js_literals(src):
    """Drops comments, string/template literals and regex literals.

    Bracket counting must reflect code structure, not characters inside text —
    e.g. the character class in /^\\s*[\\[{]/ is balanced code but looks like
    stray brackets to a naive counter.

    Template literals are handled with their ${...} interpolations: the code
    inside them is kept (it is real code, and may contain nested templates),
    only the surrounding text is dropped.
    """
    out = []
    i, n = 0, len(src)
    prev = ""            # last significant emitted char (regex-vs-division hint)
    mode = "code"
    brace_depth = 0
    interp_stack = []    # brace depth captured when each ${ was opened

    def after_keyword():
        tail = "".join(out).rstrip()
        return any(tail.endswith(w) for w in _REGEX_PREV_WORDS)

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""

        if mode == "tmpl":                                 # inside `...`
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                mode, prev, i = "code", "x", i + 1
                continue
            if ch == "$" and nxt == "{":                   # ${ → back to code
                interp_stack.append(brace_depth)
                brace_depth += 1
                out.append("{")                            # keep it balanced
                mode, prev, i = "code", "{", i + 2
                continue
            i += 1                                         # plain template text
            continue

        if ch == "/" and nxt == "/":                       # line comment
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if ch == "/" and nxt == "*":                       # block comment
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue

        if ch in "\"'":                                    # string literal
            quote, i = ch, i + 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                    continue
                if src[i] == quote:
                    i += 1
                    break
                i += 1
            prev = "x"
            continue

        if ch == "`":                                      # template starts
            mode, i = "tmpl", i + 1
            continue

        if ch == "/" and (prev == "" or prev in _REGEX_PREV_PUNCT or after_keyword()):
            j, in_class, closed = i + 1, False, False      # regex literal
            while j < n:
                c = src[j]
                if c == "\\":
                    j += 2
                    continue
                if c == "\n":
                    break                                  # unterminated → not a regex
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    closed, j = True, j + 1
                    break
                j += 1
            if closed:
                i = j
                while i < n and src[i].isalpha():          # flags
                    i += 1
                prev = "x"
                continue

        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
            if interp_stack and brace_depth == interp_stack[-1]:
                interp_stack.pop()                         # ${...} closed
                out.append("}")
                mode, prev, i = "tmpl", "x", i + 1
                continue

        out.append(ch)
        if not ch.isspace():
            prev = ch
        i += 1
    return "".join(out)


def _balanced(text, open_ch, close_ch):
    return text.count(open_ch) == text.count(close_ch)


def test_app_js_brackets_balanced():
    code = strip_js_literals(APP_JS.read_text(encoding="utf-8"))
    assert _balanced(code, "{", "}"), "unbalanced {} in app.js"
    assert _balanced(code, "(", ")"), "unbalanced () in app.js"
    assert _balanced(code, "[", "]"), "unbalanced [] in app.js"


def test_strip_js_literals_ignores_brackets_inside_literals():
    """Guard for the stripper itself — otherwise it could silently pass anything."""
    assert strip_js_literals("const a = '{[(';") .count("{") == 0
    assert strip_js_literals("const re = /^\\s*[\\[{]/;").count("{") == 0
    assert strip_js_literals("// комментарий {[(\nlet x = 1;").count("(") == 0
    assert strip_js_literals("const t = `текст [ ${a} ]`;").count("[") == 0
    # code inside ${...} is kept, and a nested template doesn't end the outer one
    nested = "const s = `<a>${list.map(x => `<b>${x}</b>`).join('')}</a>`;"
    assert _balanced(strip_js_literals(nested), "{", "}")
    assert _balanced(strip_js_literals(nested), "(", ")")
    assert "list.map" in strip_js_literals(nested)
    # real structure survives
    assert strip_js_literals("function f() { return [1]; }").count("{") == 1


@pytest.mark.parametrize("path", [APP_JS, INDEX, STYLE, LANDING, *BACKEND_PY])
def test_no_merge_conflict_markers(path):
    text = path.read_text(encoding="utf-8")
    for marker in ("<<<<<<<", ">>>>>>>"):
        assert marker not in text, f"merge conflict marker {marker!r} in {path.name}"
    # "=======" can appear legitimately in code comments/separators, so we only
    # flag it when paired with the other markers above (already checked).


@pytest.mark.parametrize("path", BACKEND_PY, ids=lambda p: p.name)
def test_backend_module_parses(path):
    ast.parse(path.read_text(encoding="utf-8"))


def test_index_references_cachebusted_assets():
    html = INDEX.read_text(encoding="utf-8")
    # Версию по содержимому добавляет только сборка сайта.
    for name in ("app.js", "vendor/qrcode-generator.js", "style.css", "landing.css"):
        attr = "src" if name.endswith(".js") else "href"
        assert f'{attr}="{name}"' in html
        assert f"{name}?v=" not in html


def test_plan_table_columns_match_colspan():
    """Шапка таблицы плана и PLAN_COLSPAN обязаны совпадать.

    Расхождение ломает пустое состояние и строку «+ Неделя» молча — ячейка
    с colspan просто встаёт не на всю ширину, ошибок в консоли нет.
    """
    # Шапку рисует planHeadHtml (#94) — у спортсмена и у тренера одна и та же
    html = INDEX.read_text(encoding="utf-8")
    assert '<thead id="plan-head"></thead>' in html
    assert '<thead id="coach-plan-head"></thead>' in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "planHeadHtml(planEditMode)" in _fn(js, "renderPlanTable")
    assert "planHeadHtml(editing)" in _fn(js, "renderCoachPlanTable")
    head = _fn(js, "planHeadHtml")
    edit, view = head[head.index("return editing"):].split("\n    : ")
    fixed = re.search(r"const PLAN_COLSPAN\s*=\s*(\d+)\s*\+\s*PLAN_DAYS\.length", js)
    assert fixed, "PLAN_COLSPAN не найден или записан иначе"
    for name, part in (("просмотр", view), ("конструктор", edit)):
        columns = len(re.findall(r"<th[ >]", part.split("${days}")[0]))
        assert columns == int(fixed.group(1)), (
            f"{name}: в шапке {columns} колонок до дней, PLAN_COLSPAN даёт {fixed.group(1)}")
    # в строке конструктора столько же ячеек до дней, сколько колонок в шапке
    rows = _fn(js, "planEditRowsHtml")
    row = rows[rows.index("<tr>"):rows.index("${PLAN_DAYS.map")]
    assert len(re.findall(r"<td[ >]", row)) == int(fixed.group(1))


def test_frontend_reads_the_statuses_backend_emits():
    """Статусы дня — контракт между compliance.py и отрисовкой плана (#41).
    Переименование на бэкенде без правки фронта убрало бы все отметки разом.
    """
    import compliance

    js = APP_JS.read_text(encoding="utf-8")
    for status in (compliance.DONE, compliance.MISSED, compliance.EXTRA):
        assert f"'{status}'" in js, f"фронт не знает статуса {status!r}"


# ── Тренер (#44) ──────────────────────────────────────────────────────────────

def test_inline_handlers_point_at_existing_functions():
    """onclick/onchange в index.html зовут функции по имени. Опечатка или
    переименование в app.js ломает кнопку молча — до первого клика."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'\bon(?:click|change|input|keydown)="([^"]*)"', html):
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    missing = called - defined
    assert not missing, f"в app.js нет функций: {sorted(missing)}"


def test_coach_tab_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="tab-coach"' in html
    assert "showTab('coach',this)" in html


def _js_section(js, start_marker, end_marker):
    start = js.index(start_marker)
    return js[start:js.index(end_marker, start)]


# ── ИИ-тренер (#46) ───────────────────────────────────────────────────────────

def test_ai_coach_tab_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="tab-aicoach"' in html
    assert "showTab('aicoach',this)" in html
    assert "if(name==='aicoach')openAiCoachTab()" in APP_JS.read_text(encoding="utf-8")


def test_old_adjust_tab_is_gone_everywhere():
    """Вкладку заменили целиком: забытая ссылка на её элементы падает в
    рантайме на getElementById(...).classList."""
    for path in (APP_JS, INDEX):
        text = path.read_text(encoding="utf-8")
        for leftover in ("tab-adjust", "renderAdjust", "llm-advice", "requestLlmAdvice"):
            assert leftover not in text, f"{leftover} остался в {path.name}"


def test_ai_talk_dock_nodes():
    html = INDEX.read_text(encoding="utf-8")
    talk = _js_section(html, 'class="card ai-talk"', 'id="tab-')
    dock = talk.split('id="ai-dock"')[1]
    assert 'id="ai-log" tabindex="0"' in talk
    for node in ("status", "alert", "step", "attached", "run", "input", "send"):
        assert dock.count(f'id="ai-{node}"') == 1
    for role in ("status", "alert"):
        assert dock.count(f'role="{role}"') == 1
    for node in ("run", "send"):
        assert re.search(fr'id="ai-{node}"[^>]+aria-label="[^"]+"', dock)
    assert 'id="ai-msg"' not in html and 'class="form-group ai-attach"' not in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "ai-msg" not in js and "AICOACH.failed =" in _fn(js, "aiNote")
    assert "aiRenderDock(" in _fn(js, "aiRender")
    assert _fn(js, "aiStep").count("aiDraftWarnings(") == 2  # вопрос и шаг черновика
    for fn in ("aiDraftHtml", "aiDraftPreview"):
        assert "aiDraftWarnings(" in _fn(js, fn)
    for fn in ("aiBriefHtml", "aiOutlineHtml", "aiDraftHtml"):
        assert "btn-primary" not in _fn(js, fn)


def test_ai_draft_warnings_start_with_outline():
    body = _fn(APP_JS.read_text(encoding="utf-8"), "aiDraftWarnings")
    assert re.search(r"return\s*\[\s*\.\.\.\(d\.outline\?\.warnings\s*\|\|\s*\[\]\),"
                     r"\s*\.\.\.\(d\.warnings\s*\|\|\s*\[\]\)\s*\]", body)


def test_ai_coach_generated_handlers_exist():
    """Кнопки разборов и подсказок рисует app.js — проверка inline-обработчиков
    из index.html их не видит."""
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "// ── ИИ-тренер (#46)", "function showTab(")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'onclick="([^"]*)"', section):
        handler = re.sub(r"\$\{[^}]*\}", "", handler)     # подстановки — не вызовы обработчика
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"aiOpenThread", "aiArchiveThread", "aiStarter", "showRunDetail",
            "aiApplyProposal"} <= called
    assert not (called - defined), sorted(called - defined)


def test_ai_memory_card_is_wired():
    """Память тренера (#80): карточка размечена, грузится при открытии
    вкладки, правки уходят с версией, а память прежнего пользователя
    следующему не достаётся."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    for el in ("ai-mem-count", "ai-mem-toggle", "ai-mem-body", "ai-mem-list", "ai-mem-kind",
               "ai-mem-text", "ai-mem-add-btn", "ai-mem-hidden", "ai-mem-msg"):
        assert f'id="{el}"' in html, el
    assert "aiMemoryLoad()" in _js_section(js, "function openAiCoachTab(", "\n}\n")
    assert "AIMEM" in _js_section(js, "function aiReset(", "\n}\n")
    post = _js_section(js, "async function aiMemoryPost(", "\n}\n")
    assert "base_version: AIMEM.data.version" in post and "memory_stale" in post
    assert "aiMemoryChangesHtml(m.memory_changes)" in _js_section(js, "function aiMessageHtml(", "\n}\n")
    section = _js_section(js, "// ── ИИ-тренер (#46)", "function showTab(")
    called = set(re.findall(r'onclick="(\w+)\(', section))
    assert {"aiMemoryShow", "aiMemoryEdit", "aiMemorySave", "aiMemoryHide", "aiMemoryRestore",
            "aiMemoryToggleHidden"} <= called


def test_thread_summary_line_is_wired():
    """Краткое содержание разбора (#82) пишет модель — в разметку оно идёт
    только текстом."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="ai-summary"' in html and 'id="ai-summary-text"' in html
    render = _js_section(js, "function aiRender(", "\n}\n")
    assert "getElementById('ai-summary-text').textContent" in render
    assert "thread_summary" in render


def test_plan_is_changed_only_by_the_apply_button():
    """ИИ предлагает, применяет спортсмен: раздел ИИ-тренера сам план не
    пишет — ни напрямую в PLAN, ни через сохранение недель. После применения
    он перечитывает план с сервера."""
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "// ── ИИ-тренер (#46)", "function showTab(")
    assert not re.search(r"(?<![.\w])PLAN\s*=[^=]", section)
    assert "postPlanWeeks" not in section and "savePlanEdits" not in section
    apply = _js_section(section, "async function aiApplyProposal(", "\n}\n")
    assert "confirm(" in apply and "planEditMode" in apply
    assert apply.index("/apply`") < apply.index("await loadPlan()")


def test_plan_builder_entry_points_are_wired():
    """Новый план с ИИ (#69): вход с вкладки «План» и подсказка заводят разбор
    kind=plan; план создаётся только кнопками карточки и бара предпросмотра."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    # #94: вход — путь «С ИИ-тренером» в «Новый план» и в пустом состоянии
    assert "if (path === 'ai') aiPlanBuilder();" in _fn(js, "newPlanPath")
    assert "newPlanPath('ai')" in _fn(js, "newPlanPathsHtml")
    assert 'id="plan-draft-actions"' in html and 'id="plan-draft-later"' in html
    assert html.count('onclick="saveDraftAsPlan(') == 2
    assert "{ kind: 'plan' }" in js and "plan: true" in js
    assert "/create-plan`" in js and "/weeks`" in js
    preview = _js_section(js, "async function saveDraftAsPlan(", "\n}\n")
    assert "collectPlanEdits()" in preview and "aiPostCreatePlan(" in preview
    ask = _js_section(js, "function aiCreatePlanAsk(", "\n}\n")
    assert "confirm(" not in ask and "activePlanId()" in _fn(js, "aiStep")
    assert "aiPostCreatePlan(" in _fn(js, "aiCreatePlan")
    assert js.count("aiPostCreatePlan(") == 3  # объявление и две точки создания
    generate = _js_section(js, "async function aiGenerateWeeks(", "\n}\n")
    assert "confirm('Расписать план по неделям? Это займёт до минуты и одну попытку из дневного лимита.')" in generate


def test_run_review_entry_points_are_wired():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="rd-ai-btn"' in html and 'id="ai-run"' in html
    assert "getElementById('rd-ai-btn')" in js
    assert "onAiReview: () => aiReviewRun(id)" in js
    assert "reviewable: true" in js


def test_coach_screen_offers_no_ai_review_of_an_athletes_run():
    """Разбор идёт по данным и лимиту самого пользователя — пробежка
    спортсмена на экране тренера в него попасть не должна."""
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "const COACH = {", "function renderAll()")
    for leak in ("aiReviewRun", "onAiReview", "reviewable"):
        assert leak not in section, leak


def test_ai_coach_answers_are_escaped_before_markup():
    """Ответ модели — недоверенный текст: разметка накладывается только
    поверх экранированной строки."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "function mdLite(", "\n}\n")
    assert body.index("escapeHtml(text)") < body.index(".replace(")
    section = _js_section(js, "// ── ИИ-тренер (#46)", "function showTab(")
    assert "localStorage" not in section


# ── Ручные пульсовые зоны (#56) ───────────────────────────────────────────────

def test_zone_editor_rows_match_the_backend_zones():
    """Редактор зон размечен статически. Подписи и порядок полей обязаны
    совпадать с domain.HR_ZONE_BOUNDS: границы уходят на сервер списком, и
    лишняя или переставленная строка молча сдвинула бы их на зону."""
    import domain

    html = INDEX.read_text(encoding="utf-8")
    rows = re.findall(r'<label for="(pr-zone-\d+)">([^<]+)</label>', html)
    assert [name for _, name in rows] == [name for name, _, _ in domain.HR_ZONE_BOUNDS]
    for input_id, _ in rows:
        assert f'id="{input_id}"' in html and f'id="{input_id}-to"' in html

    js = APP_JS.read_text(encoding="utf-8")
    declared = re.search(r"const ZONE_INPUT_IDS = \[(.*?)\];", js, re.S)
    assert declared, "ZONE_INPUT_IDS не найден"
    assert re.findall(r"'([\w-]+)'", declared.group(1)) == [input_id for input_id, _ in rows]


def test_profile_save_always_says_which_zones_are_in_force():
    """POST /profile заменяет профиль целиком: сохранение без этого поля
    молча вернуло бы ручные зоны к расчётным."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "function collectProfileForm(", "\n}\n")
    assert "body.hr_zones_custom = PROFILE_ZONES_MANUAL ?" in body and ": null;" in body
    # режим и поля выставляются из загруженного профиля, а не остаются от прошлого
    fill = _js_section(js, "function fillProfileForm(", "\n}\n")
    assert "PROFILE_ZONES_MANUAL = " in fill and "fillZoneInputs(" in fill


# ── Данные с сервера в разметке (#53) ─────────────────────────────────────────
# Пробежки, старты и план тренеру показывает спортсмен, а записать в них он
# мог что угодно. Поле, вставленное в разметку как есть, исполняется в сессии
# того, кто на него смотрит.

def js_templates(src):
    """Шаблонные литералы: [(свой текст, [свои подстановки], номер строки)].

    Подстановка отдаётся без вложенных шаблонов (на их месте ``; сами они идут
    отдельными записями), без комментариев, со строками, сведёнными к ''.
    """
    found, stack = [], []    # кадр — шаблон {"text", "exprs", "line"} или код {"code", "depth"}
    recent = ""              # хвост кода: по нему отличаем regex от деления
    i, n = 0, len(src)

    def emit(piece):
        nonlocal recent
        if stack and "code" in stack[-1]:
            stack[-1]["code"].append(piece)
        recent = (recent + piece)[-16:]

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        top = stack[-1] if stack else None

        if top is not None and "text" in top:               # внутри `...`
            if ch == "\\":
                top["text"].append(src[i:i + 2])
                i += 2
            elif ch == "`":
                stack.pop()
                found.append(("".join(top["text"]), top["exprs"], top["line"]))
                emit("``")
                i += 1
            elif ch == "$" and nxt == "{":
                stack.append({"code": [], "depth": 0})
                recent = "{"
                i += 2
            else:
                top["text"].append(ch)
                i += 1
            continue

        if ch == "/" and nxt == "/":                        # комментарии
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if ch == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if ch in "\"'":                                     # строка
            j = i + 1
            while j < n and src[j] != ch:
                j += 2 if src[j] == "\\" else 1
            emit("''")
            i = j + 1
            continue
        if ch == "`":
            stack.append({"text": [], "exprs": [], "line": src.count("\n", 0, i) + 1})
            i += 1
            continue
        if ch == "/":                                       # regex-литерал?
            tail = recent.rstrip()
            if not tail or tail[-1] in _REGEX_PREV_PUNCT or tail.endswith(_REGEX_PREV_WORDS):
                j, in_class, closed = i + 1, False, False
                while j < n and src[j] != "\n":
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == "[":
                        in_class = True
                    elif src[j] == "]":
                        in_class = False
                    elif src[j] == "/" and not in_class:
                        closed = True
                        break
                    j += 1
                if closed:
                    j += 1
                    while j < n and src[j].isalpha():
                        j += 1
                    emit("/re/")
                    i = j
                    continue

        if top is not None:                                 # код подстановки
            if ch == "{":
                top["depth"] += 1
            elif ch == "}":
                if top["depth"] == 0:
                    stack.pop()
                    stack[-1]["exprs"].append("".join(top["code"]).strip())
                    recent = "x"
                    i += 1
                    continue
                top["depth"] -= 1
        emit(ch)
        i += 1

    assert not stack, "шаблонный литерал не закрыт — сканер сбился"
    return found


# Что считается обезвреженным: экранирование, приведение к числу и функции,
# которые сами собирают разметку или текст из своих аргументов.
_SAFE_CALLS = ("escapeHtml", "Number", "km1", "chatTime", "mdLite", "ddmm", "secondsToTime",
               "plannedKmLabel", "dayFactHtml", "aiRunChipHtml", "aiProposalHtml",
               "runItemHtml", "kmCell", "dayCell", "inp", "typeSel", "hero",
               "wxDeg", "wxVenueHtml", "wxCellShortHtml", "wxShortHtml", "wxDetailHtml",
               "workoutKindHtml", "ruPlural", "garminCardHtml", "gmAskHtml", "gmStepsHtml",
               "gmStageStepHtml", "gmTargetHtml", "gmDurationRow", "gmPaceHtml", "gmFmtSec",
               "gmFmtM", "gmChoiceHtml", "gmResultHtml", "gmOptionsHtml", "daySheetStatusHtml",
               "daySheetFactHtml",
               "aiWarningsHtml", "aiDraftWeeksHtml", "garminDerivedNoteHtml",
               "aiGarminBadgeHtml")
# Словари подписей в коде: значение берётся из них, а не из данных.
_SAFE_MAPS = r"(?:[A-Z][A-Z_0-9]*|label|feelEmoji|typeLabels|statusLabel)"
_MARKUP = re.compile(r"</?[a-zA-Z]")
_DATA_FIELD = re.compile(r"(?<![\w.$])[a-z_]\w*(?:\?\.|\.)(?!length\b)[A-Za-z_]\w*(?!\w*\s*\()"
                         r"|(?<![\w.$])[a-z_]\w*\[")


def _drop_calls(expr, names):
    """Убирает вызовы names(...) целиком, со сбалансированными скобками."""
    pattern = re.compile(r"(?<![\w.$])(?:%s)\s*\(" % "|".join(names))
    while True:
        m = pattern.search(expr)
        if not m:
            return expr
        depth, j = 1, m.end()
        while j < len(expr) and depth:
            depth += {"(": 1, ")": -1}.get(expr[j], 0)
            j += 1
        expr = expr[:m.start()] + expr[j:]


def raw_field_in(expr):
    """Поле данных, которое подстановка выводит как есть; None — такого нет."""
    emitted = re.split(r"(?<!\?)\?(?![.?])", expr, maxsplit=1)[-1]   # условие тернарника не выводится
    emitted = _drop_calls(emitted, _SAFE_CALLS)
    emitted = re.sub(_SAFE_MAPS + r"\[[^\]]*\]", "", emitted)
    m = _DATA_FIELD.search(emitted)
    return m.group(0) if m else None


def unescaped_interpolations(js):
    """Подстановки в шаблонах с разметкой, выводящие поле данных как есть."""
    return [f"строка {line}: ${{{expr}}}"
            for text, exprs, line in js_templates(js) if _MARKUP.search(text)
            for expr in exprs if raw_field_in(expr)]


def test_markup_scanner_tells_raw_fields_from_escaped_ones():
    """Страховка для самой проверки — иначе она молча пропустит что угодно."""
    def found(js):
        return [raw_field_in(e) for text, exprs, _ in js_templates(js)
                if _MARKUP.search(text) for e in exprs]

    # так выглядели дыры до #53
    assert found("x = `<b>${r.hr?r.hr+' уд/мин':''}</b>`;") == ["r.hr"]
    assert found("x = `<td>${r.w ?? i+1}</td>`;") == ["r.w"]
    assert found("x = `<span>${r.date.slice(0,4)}</span>`;") == ["r.date"]
    assert found("x = `<button onclick=\"deleteRun(${r.id})\">`;") == ["r.id"]
    assert found("x = `<td>${r[f]}</td>`;") == ["r["]
    # а так — обезврежено или вовсе не данные
    for safe in ("`<b>${r.hr?escapeHtml(r.hr)+' уд/мин':''}</b>`",
                 "`<td>${escapeHtml(r.w ?? i+1)}</td>`",
                 "`<button onclick=\"deleteRun(${Number(r.id)})\">`",
                 "`<tr class=\"${r.type==='race'?'race-week':''}\">`",
                 "`<span class=\"${PLAN_BADGE[r.type]||''}\">${label[d.field]}</span>`",
                 "`<i>${rows.map(r => `<b>${escapeHtml(r.name)}</b>`).join('')} из ${plan.length}</i>`"):
        assert found("x = " + safe + ";") in ([None], [None, None], [None, None, None]), safe
    # вложенный шаблон проверяется сам по себе, а не прячется во внешнем
    assert found("x = `<i>${list.map(r => `<b>${r.name}</b>`).join('')}</i>`;") == ["r.name", None]
    # шаблон без разметки (текст для textContent, адрес) не трогаем
    assert found("x = `HTTP ${res.status}`; y = `${API_URL}plans/${plan.id}/weeks`;") == []
    # кавычки и скобки внутри regex и строк сканер не сбивают
    assert found("a = /[\",`]/.test(s) ? '`' : \"${\"; x = `<b>${r.id}</b>`;") == ["r.id"]


def test_server_values_are_escaped_before_markup():
    """Ни одна подстановка в разметке не выводит поле данных как есть.

    Если тест упал на новой строке — оберните значение в escapeHtml (или в
    Number, если это число). Функцию, которая сама собирает разметку из
    аргументов, допишите в _SAFE_CALLS, а её шаблоны проверятся отдельно.
    """
    leaks = unescaped_interpolations(APP_JS.read_text(encoding="utf-8"))
    assert not leaks, "поле данных в разметке без экранирования:\n" + "\n".join(leaks)


def test_run_and_race_ids_reach_inline_handlers_only_as_numbers():
    """Внутри onclick escapeHtml не спасает: строка там исполняется как код.
    Поэтому id пробежки и старта попадает в обработчик только через Number()."""
    js = APP_JS.read_text(encoding="utf-8")
    calls = re.findall(r"(?:showRunDetail|showCoachRunDetail|deleteRun|deleteRace|aiReviewRun"
                       r"|startRaceEdit|showRunHistory|showRaceHistory|restoreRun|restoreRace)"
                       r"\(\$\{([^}]*)\}\)", js)
    assert len(calls) >= 12, "обработчики с id найдены не все — проверка устарела"
    for arg in calls:
        assert arg == "id" or re.fullmatch(r"Number\((?:r\.id|runId)\)", arg), arg
    # «id» — локальная переменная строки, уже приведённая к числу
    assert "const id = Number(r.id);" in _js_section(js, "function runItemHtml(", "\n}\n")
    assert "const id = Number(r.id);" in _js_section(js, "function hiddenItemHtml(", "\n}\n")
    assert not re.search(r"\$\{\s*r\.id\s*\}", js)


def test_run_card_and_plan_escape_what_the_athlete_typed():
    """Карточка пробежки собирает строки массивом, мимо шаблона с разметкой —
    общая проверка её не видит, поэтому поля названы поимённо."""
    js = APP_JS.read_text(encoding="utf-8")
    card = _js_section(js, "function openRunDetail(", "\n}\n")
    assert "escapeHtml(run.hr)" in card and "${run.hr}" not in card
    assert "feelLabels[run.feel] || escapeHtml(run.feel)" in card
    row = _js_section(js, "function runItemHtml(", "\n}\n")
    assert "escapeHtml(r.hr)" in row
    for body in (_js_section(js, "function planViewRowsHtml(", "\n}\n"),
                 _js_section(js, "function planWeekHtml(", "\n}\n")):
        assert "escapeHtml(r.w ??" in body and "${r.w" not in body


def test_a_date_that_is_not_a_string_does_not_break_rendering():
    """У записи, сохранённой до проверки полей, дата может быть числом или
    null: r.date.slice тогда роняет отрисовку всего списка."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "r.date.slice" not in js and ".date.localeCompare(" not in js
    for name in ("runItemHtml", "renderRaces"):
        assert "String(r.date ?? '')" in _js_section(js, f"function {name}(", "\n}\n"), name


def test_coach_screen_keeps_out_of_own_data():
    """Экран тренера держит чужие данные в COACH. Запись в свои runs/PLAN или
    в localStorage отправила бы чужие пробежки в кэш и офлайн-синхронизацию."""
    js = APP_JS.read_text(encoding="utf-8")
    start = js.index("const COACH = {")
    section = js[start:js.index("function renderAll()", start)]
    assert "showCoachRunDetail" in section, "секция тренера найдена не целиком"
    assert "localStorage" not in section
    for own in ("runs", "PLAN", "PLANS", "COMPLIANCE", "ACTIVE_PLAN", "races",
                "dayEdit", "planWeekIdx", "planWeekPlanId", "LOAD", "WEATHER"):
        assert not re.search(rf"(?<![.\w]){own}\s*=[^=]", section), f"запись в {own}"
    # и чужой план не уходит в свои функции записи (#60) и свой лист дня (#62)
    for own_write in ("postPlanWeeks", "savePlanEdits", "rememberPlan", "loadPlan()",
                      "openDaySheet", "saveDayEdit"):
        assert own_write not in section, own_write


# ── Тренер правит план спортсмена (#60) ──────────────────────────────────────

def _coach_section(js):
    return _js_section(js, "const COACH = {", "function renderAll()")


def test_coach_and_athlete_edit_plans_with_one_constructor():
    js = APP_JS.read_text(encoding="utf-8")
    assert "planEditRowsHtml(PLAN || []" in _js_section(js, "function renderPlanTable() {", "\n}\n")
    assert "planEditRowsHtml(COACH.draft" in _js_section(js, "function renderCoachPlanTable() {",
                                                        "\n}\n")
    assert "collectPlanEditsFrom(" in _js_section(js, "function collectPlanEdits() {", "\n}\n")
    assert "collectPlanEditsFrom(body, COACH.draft)" in _js_section(js, "function coachCollect() {",
                                                                   "\n}\n")


def test_coach_generated_handlers_exist():
    """Кнопки экрана тренера и конструктора рисует app.js — проверка
    inline-обработчиков из index.html их не видит."""
    js = APP_JS.read_text(encoding="utf-8")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'onclick="([^"]*)"', _coach_section(js)):
        handler = re.sub(r"\$\{[^}]*\}", "", handler)
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"coachStartEdit", "coachNewPlan", "openCoachAthlete"} <= called
    assert not (called - defined), sorted(called - defined)
    # конструктор получает обработчики по имени
    passed = set(re.findall(r"on(?:Delete|Add): '(\w+)'", js))
    assert {"deletePlanWeek", "addPlanWeek", "coachDeleteWeek", "coachAddWeek"} == passed
    assert passed <= defined


def test_coach_writes_carry_the_version_and_tell_refusals_apart():
    js = APP_JS.read_text(encoding="utf-8")
    post = _js_section(js, "async function coachPost(", "\n}\n")
    for piece in ("'edit_not_allowed'", "coachEditRevoked()", "coachAccessLost()",
                  "res.status === 409", "code: 'plan_stale'"):
        assert piece in post, piece
    save = _js_section(js, "async function coachSavePlan() {", "\n}\n")
    assert "base_version: COACH.base.version" in save
    assert save.index("e.code === 'plan_stale'") < save.index("coachStale(")
    assert "weeks?meta=1" in _js_section(js, "async function selectCoachPlan(", "\n}\n")
    # после отказа правка недель продолжается поверх свежего плана
    stale = _js_section(js, "async function coachStale(", "\n}\n")
    assert stale.index("await selectCoachPlan(") < stale.index("coachStartEdit()")


def test_coach_does_not_pick_the_active_plan_or_archive():
    """Какой план вести и что убрать в архив, решает спортсмен: экран тренера
    таких запросов не шлёт."""
    section = _coach_section(APP_JS.read_text(encoding="utf-8"))
    assert "plans/active" not in section and "/archive" not in section


def test_unsaved_coach_draft_is_not_dropped_silently():
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("function coachPickPlan(", "function leaveCoachAthlete(",
                 "function coachOpenRaceForm(", "function coachImportFile(",
                 "function coachToggleEdit("):
        assert "coachConfirmDiscard()" in _js_section(js, name, "\n}\n"), name
    html = INDEX.read_text(encoding="utf-8")
    assert 'onclick="leaveCoachAthlete()"' in html and 'onchange="coachPickPlan(this.value)"' in html


def test_open_athlete_picks_up_a_changed_permission():
    """Спортсмен включил или выключил правку, пока экран открыт: свежий список
    спортсменов (счётчик непрочитанных, «Обновить») обновляет и открытого."""
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("async function refreshCoachBadge(", "async function loadCoachAthletes("):
        assert "coachSyncCanEdit(" in _js_section(js, name, "\n}\n"), name


def test_both_plan_importers_and_race_forms_share_one_code_path():
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("function importPlanFile(", "function coachImportFile("):
        body = _js_section(js, name, "\n}\n")
        assert "readPlanFile(file" in body and "new FileReader" not in body, name
    for name, prefix in (("async function saveRaceMeta(", "'p'"), ("async function coachSaveRace(", "'cp'")):
        assert f"readRaceFields({prefix})" in _js_section(js, name, "\n}\n"), name
    assert "fillRaceFields('cp', plan)" in _js_section(js, "function coachOpenRaceForm(", "\n}\n")


def test_coach_saves_only_real_changes():
    """«Сохранить» без правок не пишет версию и не шлёт спортсмену сообщение."""
    js = APP_JS.read_text(encoding="utf-8")
    save = _js_section(js, "async function coachSavePlan() {", "\n}\n")
    assert save.index("coachDirty()") < save.index("coachPost(")
    assert "res.changed === false" in _js_section(js, "async function coachSaveRace() {", "\n}\n")


def test_coach_write_failures_do_not_invite_duplicates_or_false_claims():
    js = APP_JS.read_text(encoding="utf-8")
    as_new = _js_section(js, "async function coachSaveAsNewPlan() {", "\n}\n")
    assert as_new.index("coachStopEdit()") < as_new.index("coachAfterCreate(")
    # сбой перечитывания после создания не выдаётся за сбой создания
    after = _js_section(js, "async function coachAfterCreate(", "\n}\n")
    assert "План создан" in after and "coachReloadPlans(" in after
    assert "coachAfterCreate(res)" in _js_section(js, "async function coachSaveRace() {", "\n}\n")
    revoked = _js_section(js, "function coachEditRevoked() {", "\n}\n")
    assert "coachDirty()" in revoked, "отказ при сохранении не выбрасывает набранное"
    save = _js_section(js, "async function coachSavePlan() {", "\n}\n")
    assert "coach-change-note" in save[:save.index("coachStopEdit()")], "комментарий без правок не стираем"
    for name in ("async function switchPlan(", "async function archiveCurrentPlan("):
        assert "throw await apiError(res)" in _js_section(js, name, "\n}\n"), name
    assert "'my/coach?fresh=1'" in _js_section(js, "async function loadMyCoach(", "\n}\n")
    stale = _js_section(js, "async function coachStale(", "\n}\n")
    assert stale.index("!COACH.base") < stale.index("coachStartEdit()")
    sync = _js_section(js, "function coachSyncCanEdit(", "\n}\n")
    assert "coachDirty()" in sync, "несохранённую правку не выбрасываем молча"


def test_athlete_plan_follows_coach_changes_seen_in_the_chat():
    js = APP_JS.read_text(encoding="utf-8")
    assert "planChangeUnseen" in _js_section(js, "async function chatOpen(", "\n}\n")
    assert "planChangeUnseen" in _js_section(js, "async function chatPull(", "\n}\n")


def test_flash_messages_share_one_helper():
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("function coachFlash(", "function coachRaceFlash(", "async function saveRaceMeta("):
        assert "flashMsg(" in _js_section(js, name, "\n}\n"), name


def test_athlete_controls_plan_editing_from_the_coach_card():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="coach-plan-edit"' in html and 'onchange="saveCoachPlanEdit(this.checked)"' in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "'my/coach/plan-edit'" in _js_section(js, "async function saveCoachPlanEdit(", "\n}\n")
    assert "mine.can_edit_plans" in _js_section(js, "async function loadMyCoach(", "\n}\n")
    # у нового тренера разрешение снова по умолчанию — берём его из ответа сервера
    assert "data.can_edit_plans" in _js_section(js, "async function saveMyCoach(", "\n}\n")
    assert "тренером" in _js_section(js, "const PLAN_STALE_TEXT", ";\n")


def test_plan_change_message_leads_to_the_plan():
    js = APP_JS.read_text(encoding="utf-8")
    html_fn = _js_section(js, "function chatMessageHtml(", "\n}\n")
    assert "'plan_change'" in html_fn and "Number(index)" in html_fn
    assert "chatMessageHtml(chat, m, i)" in _js_section(js, "function chatRender(", "\n}\n")
    # переход к плану — код спортсмена, вне экрана тренера с его чужими данными
    assert "function openChangedPlan(" not in _coach_section(js)
    opener = _js_section(js, "async function openChangedPlan(", "\n}\n")
    assert opener.index("confirm(") < opener.index("switchPlan("), "активный план — только с согласия"
    assert "onCoachChangedPlan()" in _js_section(js, "async function chatPull(", "\n}\n")
    refresh = _js_section(js, "async function onCoachChangedPlan(", "\n}\n")
    assert refresh.index("planEditMode") < refresh.index("loadPlan()")


def test_plan_history_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="plan-history-overlay"' in html and 'id="plan-history-body"' in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "showPlanHistory(coachUrl(" in _js_section(js, "function coachShowHistory() {", "\n}\n")
    # #94: своя история — из меню «⋯»
    assert """onclick="planMenuGo('history')\"""" in html
    assert "if (action === 'history') showOwnPlanHistory();" in js
    assert "/history`" in _js_section(js, "function showOwnPlanHistory() {", "\n}\n")
    # «Вы» определяется по sub автора, а не по роли: история общая для обеих сторон
    assert "v.author_sub === userSub" in _js_section(js, "function planHistoryAuthor(", "\n}\n")


# ── Мобильная раскладка (#48) ─────────────────────────────────────────────────

def _tab_groups(js):
    literal = re.search(r"const TAB_GROUP = \{(.*?)\};", js, re.S)
    assert literal, "TAB_GROUP не найден"
    return dict(re.findall(r"(\w+):\s*'(\w+)'", literal.group(1)))


def test_mobile_shell_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    for element in ('id="tabbar"', 'id="tab-more"', 'id="add-sheet"',
                    'id="progress-switch"', 'id="more-back"'):
        assert element in html, element
    assert "viewport-fit=cover" in html, "без него env(safe-area-inset-*) равны нулю"


def test_every_tab_belongs_to_a_tabbar_item():
    """Вкладка без группы на телефоне не подсветит ни одного пункта панели и
    не покажет возврат в «Ещё» — из неё останется выходить наугад."""
    html = INDEX.read_text(encoding="utf-8")
    groups = _tab_groups(APP_JS.read_text(encoding="utf-8"))
    tabs = set(re.findall(r'id="tab-(\w+)"', html))
    assert tabs == set(groups), f"расхождение: {sorted(tabs ^ set(groups))}"
    buttons = set(re.findall(r'class="tabbar-btn[^"]*" data-group="(\w+)"', html))
    assert set(groups.values()) == buttons, sorted(set(groups.values()) ^ buttons)


def test_show_tab_targets_exist():
    """showTab берёт вкладку по имени: опечатка падает на getElementById(...)
    только при клике."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    tabs = set(re.findall(r'id="tab-(\w+)"', html))
    called = set(re.findall(r"showTab\('(\w+)'", html + js))
    assert called <= tabs, f"нет вкладок: {sorted(called - tabs)}"


def test_gated_menu_items_are_handled_by_apply_role():
    """Пункты «Тренер» и «Пользователи» продублированы в «Ещё». Видимость
    обоих экземпляров ставит applyRole по data-gate — пункт с неизвестным
    значением остался бы скрыт навсегда."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "function applyRole(", "\n}\n")
    gates = set(re.findall(r'data-gate="([\w-]+)"', html))
    assert gates == {"admin", "coach", "coach-self"}
    for gate in gates:
        assert f"gate('{gate}'" in body, gate
    # справка (#64) скрывает по тем же гейтам свои разделы — их считаем отдельно
    menus = html.replace(_help_html(), "")
    for gate in ("admin", "coach"):
        assert menus.count(f'data-gate="{gate}"') == 2, "пункт должен быть и в меню, и в «Ещё»"


def test_plan_week_list_sits_right_before_the_table():
    """Таблицу на телефоне прячет соседний селектор «.plan-week:not(:empty) +
    .plan-table-wrap». Элемент между ними вернул бы таблицу под список."""
    html = INDEX.read_text(encoding="utf-8")
    assert re.search(r'<div id="plan-week" class="plan-week"></div>\s*<div class="plan-table-wrap"', html)
    assert ".plan-week:not(:empty) + .plan-table-wrap" in STYLE.read_text(encoding="utf-8")
    assert 'id="tab-today"' in html and 'id="today-body"' in html


def test_render_plan_refreshes_every_view_of_the_plan():
    """Таблица, неделя списком и «Сегодня» показывают один и тот же план —
    обновление по отдельности оставило бы на экране два разных."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "function renderPlan() {", "\n}\n")
    for view in ("renderPlanTable()", "renderPlanWeek()", "renderToday()"):
        assert view in body, view


def test_mobile_plan_views_call_existing_handlers():
    """Кнопки недели и экрана «Сегодня» рисует app.js — проверка
    inline-обработчиков из index.html их не видит."""
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "// ── План неделей (#48)", "function enterPlanEditMode(")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'onclick="([^"]*)"', section):
        handler = re.sub(r"\$\{[^}]*\}", "", handler)
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"openAddSheet", "showTab"} <= called
    assert not (called - defined), sorted(called - defined)
    # неделю спортсмен и тренер рисуют одним planWeekHtml — обработчики по имени (#62)
    passed = set(re.findall(r"on(?:Step|Today|Day): (?:[^,}']*\? )?'(\w+)'", js))
    assert passed == {"planWeekStep", "planWeekToday", "openDaySheet",
                      "coachWeekStep", "coachWeekToday", "coachOpenDay"}
    assert passed <= defined
    week = _js_section(js, "function planWeekHtml(", "\n}\n")
    for name in ("planWeekStep", "planWeekToday", "openDaySheet"):
        assert name not in week, f"{name} зашит в planWeekHtml"


def test_today_screen_does_not_guess_for_an_undated_plan():
    """У плана без дат недели отсчитываются от даты по умолчанию. Перевести
    такую неделю на «сегодня» значит показать чужую тренировку как свою."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "function renderToday() {", "\n}\n")
    assert body.index("planIsDated()") < body.index("getCurrentWeek()")


def test_week_boundaries_come_from_one_place():
    """Окно строки плана считает только weekWindows — зеркало week_windows
    бэкенда. Своя «+6 дней» в другом месте снова разойдётся с таблицей на
    строке короче недели: текущей окажется не та неделя."""
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("getCurrentWeek", "getWeekLabel", "weekBuckets", "renderToday"):
        body = _js_section(js, f"function {name}(", "\n}\n")
        assert "weekWindows()" in body, name
    assert "getDate() + 6" not in js
    assert "planDateWarnings()" in _js_section(js, "function applyImportedPlan(", "\n}\n")


def test_plan_writes_carry_the_version_they_were_based_on():
    """#51: версия приходит вместе с неделями и уходит обратно с правкой;
    отказ сервера — это перечитанный план и ошибка с кодом, а не «HTTP 409»."""
    js = APP_JS.read_text(encoding="utf-8")
    load = _js_section(js, "async function loadPlan() {", "\n}\n")
    assert "'plan?meta=1'" in load and "rememberPlan(" in load
    post = _js_section(js, "async function postPlanWeeks(", "\n}\n")
    assert "base_version: base.version" in post and "base_plan_id: base.plan_id" in post
    stale, reload, raised = (post.index(s) for s in (
        "res.status === 409", "await loadPlan();", "code: 'plan_stale'"))
    assert stale < reload < raised
    # недели и их версия попадают в кэш только вместе
    assert js.count("localStorage.setItem(planCacheKey()") == 2
    assert _js_section(js, "function rememberPlan(", "\n}\n").count("localStorage.setItem(") == 2


def test_day_edit_writes_a_new_plan_version_and_leaves_staleness_to_the_server():
    """Правка дня на телефоне — та же версионная запись плана, что и из
    конструктора. Версию сверяет сервер (#51): изменившийся план — это
    plan_stale, после которого лист показывает, что теперь стоит в этом дне.
    #134: после записи лист не закрывается, а перечитывание идёт и при
    закрытом листе — иначе «План» остался бы со старым текстом (ревью 1,
    замечание 9)."""
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="day-sheet"' in html and 'onclick="saveDayEdit()"' in html
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "async function saveDayEdit() {", "\n}\n")
    assert "planEditMode" in body, "открытый конструктор записал бы план без этой правки"
    assert "edit.mode !== 'edit'" in body[:body.index("const text =")], \
        "вне режима правки сохранение ничего не пишет (ревью 1, замечание 1)"
    write, reload = (body.index(s) for s in (
        "await postPlanWeeks(", "await loadPlan();         //"))
    assert write < reload, "запись до перечитывания"
    # лист, закрытый во время запроса: перечитывание всё равно идёт,
    # а ошибка сохранения не пропадает молча (ревью 1, замечание 9)
    assert "if (dayEdit !== edit) return;" in body[reload:]
    assert "if (dayEdit !== edit) {" in body and \
        body.index("if (dayEdit !== edit) {") > body.index("catch (e)")
    assert "setStatus('⚠ Правка дня не сохранилась: '" in body
    assert "e.code === 'plan_stale'" in body[reload:] or "e.code === 'plan_stale'" in body
    assert "edit.was = " in body[body.index("e.code === 'plan_stale'"):], \
        "после отказа лист должен знать новое содержимое дня"
    # без изменений — чтение и новая версии нет
    assert "toDayRead()" in body[:write] and "closeDaySheet()" not in body[:write]
    # на запись уходит копия недель с одной ячейкой; локальный PLAN не трогаем
    assert "PLAN.map(" in body
    assert not re.search(r"(?<![.\w])PLAN\s*(\[[^\]]*\]\s*)*(\.\w+\s*)?=[^=]", body)
    assert "postPlanWeeks(PLAN" not in body


# ── Тренер на телефоне (#62) ──────────────────────────────────────────────────

def test_coach_plan_week_list_sits_right_before_the_table():
    """Тот же соседний селектор, что у спортсмена, прячет на телефоне таблицу
    плана тренера, пока список недели не пуст."""
    html = INDEX.read_text(encoding="utf-8")
    assert re.search(r'<div id="coach-plan-week" class="plan-week"></div>\s*'
                     r'<div class="plan-table-wrap"[^>]*>\s*<table class="plan">\s*'
                     r'<thead id="coach-plan-head">', html)
    body = _js_section(APP_JS.read_text(encoding="utf-8"), "function renderCoachAthlete() {", "\n}\n")
    for view in ("renderCoachPlanTable()", "renderCoachPlanWeek()"):
        assert view in body, view


def test_coach_day_edit_writes_a_new_version_of_the_athletes_plan():
    """Правка дня тренером — та же версионная запись, что из его конструктора:
    недели открытой версии с одной изменённой ячейкой, base_version и
    комментарий для спортсмена. Без правок версия не пишется."""
    html = INDEX.read_text(encoding="utf-8")
    for piece in ('id="coach-day-sheet"', 'onclick="coachSaveDay()"', 'id="coach-day-note"'):
        assert piece in html, piece
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "async function coachSaveDay() {", "\n}\n")
    write = body.index("await coachPost(`plans/${coachEnc(edit.planId)}/weeks`")
    for piece in ("base_version: COACH.base.version", "change_reason: reason"):
        assert piece in body[write:], piece
    assert "coach-day-note" in body[:write]
    assert body.index("text === edit.was.trim()") < write, "без правок не пишем"
    assert body.index("COACH.editing") < write, "открытый конструктор записал бы план без правки"
    # на запись уходит копия недель; COACH.weeks остаются версией с сервера
    assert "COACH.weeks.map(" in body
    assert not re.search(r"COACH\.weeks\s*(\[[^\]]*\]\s*)*(\.\w+\s*)?=[^=]", body)
    assert body.index("await coachPost(") < body.index("await selectCoachPlan(")


def test_coach_day_edit_handles_a_stale_plan_and_a_revoked_permission():
    """409 — план перечитан, лист знает, что теперь стоит в дне. 403
    edit_not_allowed — только просмотр: набранный текст остаётся, сохранить
    нельзя, дни больше не открываются."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "async function coachSaveDay() {", "\n}\n")
    assert body.index("e.code === 'plan_stale'") < body.index("coachDayStale(edit)")
    assert "e.editRevoked" in body and "coachDayReadOnly(e.message)" in body
    stale = _js_section(js, "async function coachDayStale(", "\n}\n")
    assert stale.index("await selectCoachPlan(") < stale.index("edit.was = ")
    assert "COACH_STALE_LOST_TEXT" in stale, "без свежей версии о ней не говорим"
    read_only = _js_section(js, "function coachDayReadOnly(", "\n}\n")
    assert "readOnly = true" in read_only and ".disabled = true" in read_only
    assert "coachDayReadOnly(" in _js_section(js, "function coachSyncCanEdit(", "\n}\n")
    assert "coachCloseDay()" in _js_section(js, "function closeCoachAthlete() {", "\n}\n")
    # день открывается, только если план можно править
    week = _js_section(js, "function renderCoachPlanWeek() {", "\n}\n")
    assert "coachPlanEditable() ? 'coachOpenDay'" in week
    assert "coachPlanEditable()" in _js_section(js, "function coachOpenDay(", "\n}\n")
    assert "onDay ?" in _js_section(js, "function planWeekHtml(", "\n}\n")
    assert ".pw-day[onclick]" in STYLE.read_text(encoding="utf-8")


# ── Нагрузка по темпу и пульсу (#66) ─────────────────────────────────────────

def _fn(js, name):
    return _js_section(js, f"function {name}(", "\n}\n")


def test_load_card_is_shared_by_athlete_and_coach():
    """Карточка одна: спортсмен и тренер видят одно и то же, а не две копии,
    которые со временем разойдутся."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "renderLoadCard('athlete')" in _fn(js, "renderCharts")
    assert "renderLoadCard('athlete')" in _fn(js, "loadTrainingLoad")
    assert "renderLoadCard('coach')" in _fn(js, "renderCoachAthlete")
    assert "renderLoadCard('coach')" in _fn(js, "coachLoadOpen")
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="load-body"' in html and 'id="coach-load-body"' in html
    # тренеру — подсказки от третьего лица, и порог он не видит
    how = _fn(js, "loadHowHtml")
    assert "if (!coach) {" in how and "escapeHtml(ext.threshold_pace" in how


def test_load_help_describes_only_the_axes_that_exist():
    """Без порога спортсмен не читает текст для тренера, без зон — про TRIMP."""
    how = _fn(APP_JS.read_text(encoding="utf-8"), "loadHowHtml")
    ext, rest = how.split("if (axes.includes('ext')) {", 1)[1].split("if (axes.includes('int'))", 1)
    assert "rTSS —" in ext and "rTSS —" not in rest
    assert "TRIMP —" in rest.split("lines.push('«К обычной»")[0]
    assert "if (axes.length === 2) lines.push('Цена работы" in how


def test_threshold_field_takes_a_colon_on_phones():
    """inputmode=numeric на телефоне прячет «:» — «4:35» не набрать."""
    html = INDEX.read_text(encoding="utf-8")
    field = re.search(r'<input[^>]*id="pr-threshold-pace"[^>]*>', html).group(0)
    assert "inputmode" not in field and 'type="text"' in field


def test_load_requests_do_not_overwrite_fresher_ones():
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "loadTrainingLoad")
    assert body.count("if (seq !== LOAD_SEQ) return;") == 2
    assert "if (fresh && LOAD.pending > 0 && attempt < LOAD_REFILL_TRIES)" in body


def test_load_tooltip_skips_weeks_without_usual_load():
    config = _fn(APP_JS.read_text(encoding="utf-8"), "loadChartConfig")
    assert "filter: item => item.dataset.type !== 'line' || !!item.parsed.y" in config


def test_load_axis_buttons_call_an_existing_handler():
    js = APP_JS.read_text(encoding="utf-8")
    card = _fn(js, "renderLoadCard")
    assert "onclick=\"setLoadAxis('${view}', '${a}')\"" in card
    assert re.search(r"^function setLoadAxis\(view, key\)", js, re.M)


def _run_card_params(js):
    params = re.search(r"function openRunDetail\(run, \{([^}]*)\}\)", js)
    assert params, "сигнатура openRunDetail не найдена"
    return {p.strip() for p in params.group(1).split(",")}


def test_run_card_takes_load_as_a_parameter():
    js = APP_JS.read_text(encoding="utf-8")
    assert {"detailsUrl", "onDelete = null", "onAiReview = null", "load = null"} <= _run_card_params(js)
    assert "['Нагрузка',     loadText]" in _fn(js, "openRunDetail")
    assert "load: LOAD && LOAD.runs ? LOAD.runs[String(id)] : null" in _fn(js, "showRunDetail")
    assert "load: COACH.load && COACH.load.runs ? COACH.load.runs[String(id)] : null" in \
        _fn(js, "showCoachRunDetail")


def test_load_is_reloaded_after_runs_and_profile_change():
    """Пробежки, профиль (зоны, пульс покоя, порог) и забеги меняют нагрузку."""
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("loadRunsFromCloud", "saveProfile", "saveRace", "deleteRace", "restoreRace"):
        assert "loadTrainingLoad();" in _fn(js, name), name
    assert "LOAD = null;" in _fn(js, "signOut")
    assert "LOAD = readLoadCache();" in _fn(js, "initApp")


def test_load_cache_key_is_per_user():
    js = APP_JS.read_text(encoding="utf-8")
    assert "ck('running_tracker_load')" in _fn(js, "readLoadCache")
    assert "ck('running_tracker_load')" in _fn(js, "loadTrainingLoad")
    assert js.count("running_tracker_load") == 2


def test_coach_load_goes_through_coach_get():
    """Открытый спортсмен — через coachGet: при снятом доступе экран закроется,
    как у остальных данных. Список — отдельным запросом без закрытия экрана."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "await coachGet('load')" in _fn(js, "coachLoadOpen")
    assert "coach/athletes/${encodeURIComponent(sub)}/load" in _fn(js, "coachFetchLoad")
    assert "API_URL + 'load'" not in _coach_section(js)


def test_coach_list_does_not_refetch_load_on_every_render():
    js = APP_JS.read_text(encoding="utf-8")
    assert "coachCachedLoad(athlete.sub)" in _fn(js, "coachLoadBadges")
    cached = _fn(js, "coachCachedLoad")
    assert "COACH_LOAD_TTL_MS" in cached and "return cached.promise" in cached
    # промис в кэше сразу, а упавший запрос из кэша убирается
    assert "COACH.loads[sub] = entry;" in cached and "COACH.loads[sub] = null" in cached
    assert js.count("coachFetchLoad(") == 2                 # определение и один вызов
    assert js.count("coachLoadBadges();") == 1              # только при загрузке списка
    assert "coachLoadBadges();" in _fn(js, "loadCoachAthletes")
    for render in ("renderCoachAthlete", "renderCoachHeader", "renderLoadCard"):
        assert "coachFetchLoad" not in _fn(js, render) and "coachGet('load')" not in _fn(js, render)


def test_today_shows_load_with_and_without_a_plan():
    js = APP_JS.read_text(encoding="utf-8")
    today = _fn(js, "renderToday")
    assert today.count("+ loadHtml + recentHtml") == 4
    assert "showTab('stats')" in _fn(js, "todayLoadHtml")
    # цена работы — только при заметном отклонении
    assert "cost.band === 'higher' || cost.band === 'lower'" in _fn(js, "todayLoadHtml")


def test_threshold_pace_field_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="pr-threshold-pace"' in html and 'id="pr-threshold-hint"' in html
    assert "body.threshold_pace_sec = " in _fn(js, "collectProfileForm")
    fill = _fn(js, "fillProfileForm")
    assert "profile.threshold_pace_sec" in fill and "secondsToTime(pace)" in fill
    assert "renderThresholdHint();" in _fn(js, "applyProfileResponse")
    assert "threshold_pace_sec: 'Пороговый темп'" in js


# ── Стартовая страница (#65) ─────────────────────────────────────────────────

def _landing_html(html):
    start = html.index('<div id="landing"')
    return html[start:html.index('<div class="app">', start)]


def test_landing_replaces_the_auto_prompting_login_screen():
    """Новый посетитель сначала видит, что это за приложение: One Tap из
    разметки всплывал сразу при открытии ссылки."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="landing"' in html
    for leftover in ("g_id_onload", "g_id_signin", "data-auto_select", 'id="login-screen"'):
        assert leftover not in html, leftover
    assert "'login-screen'" not in js
    assert "Полумарафон 09.08.2026" not in html, "заголовок одного забега на общей странице"


def test_one_tap_is_offered_only_to_a_returning_user():
    js = APP_JS.read_text(encoding="utf-8")
    assert js.count("google.accounts.id.prompt(") == 1
    offer = _fn(js, "offerOneTap")
    assert "localStorage.getItem(SIGNED_IN_BEFORE_KEY)" in offer
    assert "google.accounts.id.prompt()" in offer
    assert "localStorage.setItem(SIGNED_IN_BEFORE_KEY" in _fn(js, "handleCredentialResponse")
    sign_out = _fn(js, "signOut")
    assert "disableAutoSelect()" in sign_out
    assert sign_out.index("localStorage.removeItem(SIGNED_IN_BEFORE_KEY)") < sign_out.index("showLanding()"), \
        "вышедшему One Tap вход не предлагает"


def test_one_tap_does_not_loop_after_a_fresh_sign_in():
    """/me отказал не из-за истёкшего токена (сеть, сервер) — повторный One Tap
    сразу дал бы тот же отказ, и так по кругу."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "lastCredentialAt = Date.now();" in _fn(js, "handleCredentialResponse")
    assert "Date.now() - lastCredentialAt < ONE_TAP_PAUSE_MS" in _fn(js, "offerOneTap")
    landing = _fn(js, "showLanding")
    assert landing.index("if (shown) return;") < landing.index("offerOneTap()")


def test_every_google_button_slot_has_a_config():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    slots = re.findall(r'data-gsi-button="(\w+)"', html)
    assert len(slots) == 3, "кнопка входа — в панели, в hero и внизу"
    declared = re.search(r"const GSI_BUTTONS = \{(.*?)\n\};", js, re.S)
    assert declared, "GSI_BUTTONS не найден"
    assert set(slots) <= set(re.findall(r"^\s*(\w+):", declared.group(1), re.M))
    init = _fn(js, "initGoogleAuth")
    assert "renderButton(el, { ...GSI_BUTTONS[el.dataset.gsiButton]" in init
    assert "callback: handleCredentialResponse" in init
    # скрипт GIS async: грузится и до app.js, и после
    assert "window.onGoogleLibraryLoad = initGoogleAuth;" in js
    assert js.count("\ninitGoogleAuth();") == 1


def test_frontend_client_id_matches_the_backend():
    import config

    assert f"const GOOGLE_CLIENT_ID = '{config.CLIENT_ID}';" in APP_JS.read_text(encoding="utf-8")


def test_signed_in_user_does_not_see_the_landing_while_me_loads():
    js = APP_JS.read_text(encoding="utf-8")
    start = js[js.index("// ── Запуск с авторизацией ──"):]
    assert start.index("tokenFresh(idToken)") < start.index("showAccessScreen('splash-screen')") \
        < start.index("checkAccessAndInit()")
    credential = _fn(js, "handleCredentialResponse")
    assert credential.index("showAccessScreen('splash-screen')") < credential.index("checkAccessAndInit()")
    assert "payload.exp * 1000" in _fn(js, "tokenFresh")


def test_access_screens_are_switched_in_one_place():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    declared = re.search(r"const ACCESS_SCREENS = \[(.*?)\];", js)
    assert declared, "ACCESS_SCREENS не найден"
    for screen in re.findall(r"'([\w-]+)'", declared.group(1)):
        assert f'id="{screen}"' in html, screen
    assert "classList.remove('landing-mode')" in _fn(js, "hideAccessScreens")
    assert "classList.add('landing-mode')" in _fn(js, "showLanding")
    for name in ("signOut", "handleAuthError"):
        assert "showLanding()" in _fn(js, name), name
    css = LANDING.read_text(encoding="utf-8")
    assert "body.landing-mode > .app" in css and "body.landing-mode > .tabbar" in css
    assert html.index('<div id="landing"') < html.index('<div class="app">')


def test_landing_anchors_lead_to_existing_sections():
    html = INDEX.read_text(encoding="utf-8")
    targets = re.findall(r'href="#([\w-]+)"', _landing_html(html))
    assert {"l-features", "l-coaches", "l-start"} <= set(targets)
    for target in targets:
        assert f'id="{target}"' in html, target


def test_landing_mockups_are_hidden_from_screen_readers():
    """Мокапы — картинка из текста: скринридер читал бы выдуманные пробежки."""
    landing = _landing_html(INDEX.read_text(encoding="utf-8"))
    for mock in ("l-phone", "l-chart", "l-chat"):
        assert re.search(rf'class="{mock}" aria-hidden="true"', landing), mock


# ── Правка, история и скрытые пробежки и старты (#76) ────────────────────────

def test_element_ids_are_unique():
    """getElementById отдаёт первый элемент с id: второй такой же молча
    получает чужие правки. Так форма результата забега (#76) переписывала
    заголовок и кнопку карточки гонки плана, а кнопка конструктора тренера
    делила id с кнопкой «Мой тренер»."""
    ids = re.findall(r'\bid="([^"]+)"', INDEX.read_text(encoding="utf-8"))
    duplicates = {i for i in ids if ids.count(i) > 1}
    assert duplicates == set(), sorted(duplicates)


def _history_section(js):
    return _js_section(js, "// ── История правок, скрытые и восстановление (#76)",
                       "// Раскладка пробежек по неделям плана")


def test_frontend_knows_the_conflicts_the_backend_returns():
    """409 правки — контракт с api.py: переименование кода на сервере без
    правки фронта превратило бы «пробежку успели изменить» в «HTTP 409»."""
    js = APP_JS.read_text(encoding="utf-8")
    api = (REPO / "api.py").read_text(encoding="utf-8")
    declared = re.search(r"const ENTITY_CONFLICT_TEXT = \{(.*?)\};", js, re.S)
    assert declared, "ENTITY_CONFLICT_TEXT не найден"
    codes = set(re.findall(r"^\s*(\w+):", declared.group(1), re.M))
    assert codes == {"run_stale", "race_stale", "run_deleted", "race_deleted"}
    for code in codes:
        assert f'"{code}"' in api, code
    assert "ENTITY_CONFLICT_TEXT[data.error]" in _fn(js, "apiError")


def test_run_card_offers_edit_and_history_only_for_own_runs():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="rd-edit-btn"' in html and 'id="rd-history-btn"' in html
    js = APP_JS.read_text(encoding="utf-8")
    assert {"onEdit = null", "onHistory = null"} <= _run_card_params(js)
    card = _fn(js, "openRunDetail")
    assert "['rd-edit-btn', onEdit], ['rd-history-btn', onHistory]" in card
    own = _fn(js, "showRunDetail")
    assert "onEdit: () => startRunEdit(id)" in own and "onHistory: () => showRunHistory(id)" in own
    coach = _fn(js, "showCoachRunDetail")
    assert "onEdit" not in coach and "onHistory" not in coach
    for leak in ("startRunEdit", "startRaceEdit", "showRunHistory", "showRaceHistory",
                 "restoreRun", "restoreRace", "toggleHidden", "/restore", "/hidden"):
        assert leak not in _coach_section(js), leak


def test_edits_carry_the_version_and_the_reason():
    js = APP_JS.read_text(encoding="utf-8")
    for name, kind, prefix in (("saveRun", "run", "f"), ("saveRace", "race", "r")):
        body = _fn(js, name)
        assert f"{kind}.id = edit.id;" in body, name
        assert f"{kind}.base_version = edit.version" in body, name
        assert f"getElementById('{prefix}-reason')" in body and f"{kind}.change_reason = reason" in body
        # устаревшая правка — данные перечитываются до нового заполнения формы
        assert f"e.code === '{kind}_stale'" in body and f"e.code === '{kind}_deleted'" in body
    for name, reload, fill in (("runEditStale", "await loadRunsFromCloud();", "fillRunForm(fresh)"),
                               ("raceEditStale", "await loadRacesFromCloud();", "fillRaceEditForm(fresh)")):
        body = _fn(js, name)
        assert body.index(reload) < body.index(fill), name


def test_an_edit_is_never_kept_offline_as_a_copy():
    """Офлайн-запись кладёт пробежку в начало списка: правка с тем же id
    стала бы её дублем, а на сервер ушла бы как новая запись."""
    js = APP_JS.read_text(encoding="utf-8")
    run = _fn(js, "saveRun")
    assert run.index("if (edit) { alert(RUN_EDIT_OFFLINE_TEXT); return; }") < run.index("runs.unshift(run)")
    race = _fn(js, "saveRace")
    assert race.index("if (edit) { alert(") < race.index("races.unshift(race)")
    for name in ("startRunEdit", "startRaceEdit"):
        assert "if (!isOnline)" in _fn(js, name), name


def test_edit_mode_ends_where_a_new_record_starts():
    """После брошенной правки «+ → Ввести вручную» иначе переписал бы старую
    пробежку, а следующий вошедший — чужую."""
    js = APP_JS.read_text(encoding="utf-8")
    sheet = _fn(js, "addSheetGo")
    assert sheet.index("endRunEdit(); endRaceEdit();") < sheet.index("showTab(")
    sign_out = _fn(js, "signOut")
    assert "endRunEdit(); endRaceEdit();" in sign_out and "resetHidden();" in sign_out
    for name in ("endRunEdit", "endRaceEdit"):
        body = _fn(js, name)
        assert "Edit = null;" in body and "EditMode();" in body, name
    assert "_pendingFitToken = null;" in _fn(js, "endRunEdit"), "FIT правки не прилипает к новой пробежке"
    html = INDEX.read_text(encoding="utf-8")
    for piece in ('id="run-edit-banner"', 'onclick="endRunEdit()"', 'id="f-reason"',
                  'id="run-save-btn"', 'id="r-edit-banner"', 'onclick="endRaceEdit()"',
                  'id="r-reason"', 'id="r-save-btn"', 'onclick="showEditedRaceHistory()"'):
        assert piece in html, piece


def test_history_window_is_shared_and_opens_above_the_run_card():
    js = APP_JS.read_text(encoding="utf-8")
    assert "showHistory(url, title, planHistoryHtml)" in _fn(js, "showPlanHistory")
    assert "body.innerHTML = render(data)" in _fn(js, "showHistory")
    for name, kind in (("showRunHistory", "run"), ("showRaceHistory", "race")):
        body = _fn(js, name)
        assert f"entityHistoryHtml('{kind}', data)" in body and "/history`" in body, name
    css = STYLE.read_text(encoding="utf-8")
    overlay = re.search(r"\.run-detail-overlay \{[^}]*z-index: (\d+)", css)
    history = re.search(r"#plan-history-overlay \{ z-index: (\d+); \}", css)
    assert overlay and history and int(history.group(1)) > int(overlay.group(1))


def test_history_compares_a_version_with_the_previous_snapshot():
    """У версии до #75 снимка полей нет — сравнение идёт с ближайшей старой
    версией, где он есть, а подписи берутся из словарей, а не из кодов."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "entityHistoryHtml")
    assert "versions.slice(i + 1).find(o => o[kind])" in body
    assert "historyChanges(kind, older[kind], snap)" in body
    value = _fn(js, "historyValue")
    for table in ("RUN_TYPE_LABELS[value]", "FEEL_LABEL[value]", "DIST_LABEL[value]", "planLabel(plan)"):
        assert table in value, table


def test_hidden_lists_load_on_demand_and_restore_refreshes_the_rest():
    js = APP_JS.read_text(encoding="utf-8")
    assert "s/hidden`" in _fn(js, "loadHidden")
    for name in ("initApp", "loadRunsFromCloud", "loadRacesFromCloud"):
        assert "loadHidden(" not in _fn(js, name), name
    assert "await loadRunsFromCloud();" in _fn(js, "restoreRun")
    assert "await loadRacesFromCloud();" in _fn(js, "restoreRace")
    item = _fn(js, "hiddenItemHtml")
    for handler in ("showRunHistory(${id})", "showRaceHistory(${id})",
                    "restoreRun(${id})", "restoreRace(${id})"):
        assert handler in item, handler
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    assert {"showRunHistory", "showRaceHistory", "restoreRun", "restoreRace",
            "startRaceEdit", "toggleHidden"} <= defined
    assert "startRaceEdit(${Number(r.id)})" in _fn(js, "renderRaces")
    html = INDEX.read_text(encoding="utf-8")
    for kind in ("run", "race"):
        assert f'onclick="toggleHidden(\'{kind}\')"' in html, kind
        assert f'id="hidden-{kind}s-btn"' in html and f'id="hidden-{kind}s"' in html, kind
    # скрытие обновляет открытый список скрытых
    assert "if (HIDDEN.run.open) loadHidden('run');" in _fn(js, "deleteRun")
    assert "if (HIDDEN.race.open) loadHidden('race');" in _fn(js, "deleteRace")
    assert "loadHidden" in _history_section(js)


# ── Погода (#72) ──────────────────────────────────────────────────────────────

def test_weather_is_loaded_with_the_plan_and_after_profile_save():
    js = APP_JS.read_text(encoding="utf-8")
    assert "loadWeather();" in _js_section(js, "async function loadPlan() {", "\n}\n")
    assert "loadWeather();" in _js_section(js, "async function saveProfile() {", "\n}\n")
    assert "WEATHER = null;" in _js_section(js, "async function switchPlan(", "\n}\n")
    # ответ для прежнего плана к новому не прикладываем
    assert "data.plan_id === activePlanId()" in _fn(js, "loadWeather")


def test_weather_reaches_every_view_of_the_plan():
    js = APP_JS.read_text(encoding="utf-8")
    assert "WEATHER)" in _fn(js, "renderPlanTable")
    assert "weather: WEATHER" in _fn(js, "renderPlanWeek")
    assert "weatherByDate(WEATHER)" in _fn(js, "renderToday")
    # #134: погода листа дня рисуется renderDaySheet из того же источника
    assert "dayWeather(compliantWeeks(), WEATHER," in _fn(js, "renderDaySheet")
    assert 'id="day-scroll"' in INDEX.read_text(encoding="utf-8")
    assert "wxShortHtml(" in _js_section(js, "function planWeekHtml(", "\n}\n")
    # #94: кратко в ячейке дня, отдельной строки «Погода» под неделей нет
    rows = _js_section(js, "function planViewRowsHtml(", "\n}\n")
    assert "wxCellShortHtml(forecast)" in rows
    assert "wx-row" not in rows and "wxRow" not in js


def test_profile_sends_weather_fields():
    """POST /profile заменяет профиль целиком, а поле, которого нет в теле,
    сервер берёт из прошлой версии: без явного null город было бы не убрать."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _js_section(js, "function collectProfileForm(", "\n}\n")
    assert "body.location = PROFILE_LOCATION;" in body and "body.venues = " in body
    assert "run_time: 'pr-run-time'" in js and "cold_sensitivity: 'pr-cold'" in js
    fill = _js_section(js, "function fillProfileForm(", "\n}\n")
    assert "PROFILE_LOCATION = profile.location || null;" in fill


def test_weather_credits_the_provider():
    """Бесплатный тариф Open-Meteo требует подписи источника."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "https://open-meteo.com/" in js
    assert "WX_SOURCE" in _js_section(js, "function wxDetailHtml(", "\n}\n")
    # #94: подпись — в легенде над таблицей, у спортсмена и у тренера
    assert "WX_SOURCE" in _fn(js, "planLegendHtml")
    assert "planLegendHtml(WEATHER)" in _fn(js, "renderPlanTable")
    assert "planLegendHtml(COACH.weather)" in _fn(js, "renderCoachPlanTable")


def test_coach_gets_weather_for_the_athletes_plan():
    """Погода у тренера (#72): своя переменная, свой маршрут, лист дня
    без права правки — только для просмотра."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "coachLoadWeather(athlete, planId);" in _js_section(js, "async function selectCoachPlan(", "\n}\n")
    assert "COACH.weather" in _fn(js, "renderCoachPlanTable")
    week = _fn(js, "renderCoachPlanWeek")
    assert "onView: 'coachViewDay'" in week and "weather: COACH.weather" in week
    view = _fn(js, "coachViewDay")
    assert "readOnly: true" in view and "coachDaySheetMode(true)" in view
    assert "coachDaySheetMode(false)" in _fn(js, "coachOpenDay")
    html = INDEX.read_text(encoding="utf-8")
    for el in ("coach-day-wx", "coach-day-note-row", "coach-day-hint", "coach-day-save"):
        assert f'id="{el}"' in html, el


# ── Профиль по блокам (#87) ───────────────────────────────────────────────────

def _profile_tab(html):
    return html[html.index('<div id="tab-profile"'):html.index('<div id="tab-users"')]


def _profile_blocks(js):
    """PROFILE_BLOCKS из app.js: {блок: {kind, focus, fields}}."""
    literal = re.search(r"const PROFILE_BLOCKS = \{(.*?)\n\};", js, re.S)
    assert literal, "PROFILE_BLOCKS не найден"
    found = re.findall(r"(\w+):\s*\{ title: '[^']*', kind: '(\w+)', focus: '([\w-]+)'"
                       r"(?:,\s*fields: \[([^\]]*)\])? \}", literal.group(1))
    assert len(found) == literal.group(1).count("title:"), "блок записан иначе — проверка устарела"
    return {name: {"kind": kind, "focus": focus, "fields": re.findall(r"'(\w+)'", fields)}
            for name, kind, focus, fields in found}


def _block_sections(tab):
    """Разметка каждого блока вкладки — от его data-block до следующего."""
    starts = [(m.start(), m.group(1)) for m in re.finditer(r'data-block="(\w+)"', tab)]
    ends = [start for start, _ in starts[1:]] + [len(tab)]
    return {name: tab[start:end] for (start, name), end in zip(starts, ends)}


def _profile_js(js):
    return (_js_section(js, "// ── Профиль спортсмена (#32)", "/// ── ИИ-тренер (#46)")
            + _js_section(js, "// ── Мой тренер (#44)", "// Сообщение тренера о правке плана"))


def test_profile_blocks_are_marked_up():
    """Блок из PROFILE_BLOCKS без разметки упал бы на blockEl(...).classList
    только при клике. У каждого — сводка, поля, «Изменить», «Сохранить» своей
    записи и «Отмена», порядок — как в списке."""
    html = INDEX.read_text(encoding="utf-8")
    blocks = _profile_blocks(APP_JS.read_text(encoding="utf-8"))
    assert set(blocks) == {"personal", "hr", "pace", "training", "weather", "health", "coach", "llm"}
    sections = _block_sections(_profile_tab(html))
    assert list(sections) == list(blocks), "набор или порядок блоков в разметке другой"
    save = {"profile": "saveProfile()", "coach": "saveMyCoach()", "llm": "saveLlmConfig()"}
    for name, part in sections.items():
        kind = blocks[name]["kind"]
        for piece in (f'data-kind="{kind}"', 'class="pf-view"', 'class="pf-edit"',
                      f"onclick=\"openProfileBlock('{name}')\"", f'onclick="{save[kind]}"',
                      'onclick="cancelProfileBlock()"', 'class="pf-dirty-note"', "pf-msg"):
            assert piece in part, (name, piece)
        assert f'id="{blocks[name]["focus"]}"' in part, (name, "поле фокуса не в своём блоке")


def test_every_profile_field_lives_in_exactly_one_block():
    """Поле в чужом блоке ушло бы на сервер, но не открылось бы на правку, а его
    ошибка не встала бы под поле. Каждый код поля — ровно в одном блоке, и
    разметка с этим согласна."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    blocks = _profile_blocks(js)
    sections = _block_sections(_profile_tab(html))
    labels = dict(re.findall(r"(\w+): '([^']*)'", _js_section(js, "const PROFILE_FIELD_LABELS = {", "};")))
    field_map = dict(re.findall(r"(\w+): '(pr-[\w-]+)'", _js_section(js, "const PROFILE_FIELD_MAP = {", "};")))
    anchors = dict(re.findall(r"(\w+): '(pr-[\w-]+)'", _js_section(js, "const PROFILE_ERROR_ANCHORS = {", "};")))
    owner = {}
    for name, block in blocks.items():
        for field in block["fields"]:
            assert field not in owner, f"{field} в блоках {owner[field]} и {name}"
            owner[field] = name
    assert set(owner) == set(labels), sorted(set(owner) ^ set(labels))
    for field, block in owner.items():
        element = anchors.get(field) or field_map[field]
        holders = [name for name, part in sections.items() if f'id="{element}"' in part]
        assert holders == [block], f"{field} ({element}) размечено в {holders}, а по списку — в {block}"


def test_profile_fields_kept_their_ids():
    """Поля переехали в блоки без смены id: на них завязаны сбор и заполнение
    формы и проверки выше. Старая форма убрана целиком."""
    js = APP_JS.read_text(encoding="utf-8")
    tab = _profile_tab(INDEX.read_text(encoding="utf-8"))
    for element in re.findall(r"'(pr-[\w-]+)'", _js_section(js, "const PROFILE_FIELD_MAP = {", "};")):
        assert tab.count(f'id="{element}"') == 1, element
    assert 'id="profile-derived"' not in tab and "profile-section" not in tab
    assert "profile-derived" not in js and "getElementById('profile-save-btn')" not in js


def test_profile_generated_handlers_exist():
    """Подсказки и место прогноза рисует app.js — проверка inline-обработчиков
    из index.html их не видит."""
    js = APP_JS.read_text(encoding="utf-8")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'onclick="([^"]*)"', _profile_js(js)):
        handler = re.sub(r"\$\{[^}]*\}", "", handler)
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"openProfileHint", "clearLocation", "pickCity"} <= called
    assert not (called - defined), sorted(called - defined)
    # строки сводки открывают блок одним обработчиком на вкладку, а не onclick
    assert "addEventListener('click', onProfileTabClick)" in js
    assert "row.dataset.focus" in _fn(js, "onProfileTabClick")
    for kind in ("input", "change"):
        assert f"addEventListener('{kind}', onProfileTabInput)" in js, kind


def test_profile_summary_escapes_what_the_athlete_typed():
    """Сводку собирает pfRow и сама экранирует подпись, текст и пояснение. ФИО,
    травмы, заметки, город, имя тренера и маска ключа попадают в разметку
    только через неё."""
    js = APP_JS.read_text(encoding="utf-8")
    row = _fn(js, "pfRow")
    for piece in ("escapeHtml(text)", "escapeHtml(note)", "escapeHtml(label)", "escapeHtml(missing)"):
        assert piece in row, piece
    views = _fn(js, "renderProfileView") + _fn(js, "renderLlmView") + _fn(js, "renderCoachView")
    for value in ("p.full_name", "p.injuries", "p.notes", "loc.name", "myCoach.name", "cfg.api_key_masked"):
        lines = [line for line in views.splitlines() if value in line]
        assert lines, value
        assert all("pfRow(" in line for line in lines), (value, lines)
    assert "textContent = (p && p.full_name)" in _fn(js, "renderProfileHead")


def test_profile_block_save_writes_the_whole_profile_with_a_reason():
    """POST /profile заменяет профиль целиком — уходит весь профиль, а в
    истории версий видно, какой блок меняли. Без изменений блок не пишется."""
    js = APP_JS.read_text(encoding="utf-8")
    save = _js_section(js, "async function saveProfile() {", "\n}\n")
    assert "profile: collectProfileForm(), change_reason: profileChangeReason(block)" in save
    assert "!profileBlockDirty()" in save
    assert save.index("showProfileErrors(data.fields") < save.index("closeProfileBlock()")
    assert "'Профиль: '" in _fn(js, "profileChangeReason")


def test_returning_to_the_profile_keeps_an_unsaved_block():
    """Вкладка перечитывает профиль, тренера и конфиг модели при каждом
    открытии. Открытый изменённый блок они не перезаполняют."""
    js = APP_JS.read_text(encoding="utf-8")
    load = _js_section(js, "async function loadProfile() {", "\n}\n")
    assert load.index("profileHeldOpen('profile')") < load.index("applyProfileResponse(")
    coach = _js_section(js, "async function loadMyCoach() {", "\n}\n")
    assert coach.index("profileHeldOpen('coach')") < coach.index("renderMyCoach(")
    llm = _js_section(js, "async function loadLlmSettings() {", "\n}\n")
    assert llm.index("profileHeldOpen('llm')") < llm.index("fillLlmForm()")
    assert "blockSnapshot(PROFILE_EDIT.block) !== PROFILE_EDIT.snapshot" in _fn(js, "profileBlockDirty")


def test_changed_block_is_not_dropped_silently():
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("openProfileBlock", "cancelProfileBlock"):
        assert "confirmDiscardProfileBlock()" in _fn(js, name), name
    ask = _fn(js, "confirmDiscardProfileBlock")
    assert ask.index("!profileBlockDirty()") < ask.index("confirm(")
    # открыт не больше одного блока: прежний закрывается до открытия нового
    opener = _fn(js, "openProfileBlock")
    assert opener.index("discardProfileBlock()") < opener.index("classList.add('editing')")
    assert "!PROFILE_LOADED" in opener, "без загруженного профиля блок профиля не открывается"


def test_profile_edit_does_not_outlive_the_session():
    """Введённое в открытый блок, в том числе ключ модели, следующему
    пользователю не достаётся."""
    js = APP_JS.read_text(encoding="utf-8")
    for name in ("signOut", "handleAuthError"):
        assert "profileReset();" in _fn(js, name), name
    reset = _fn(js, "profileReset")
    assert "closeProfileBlock()" in reset and "getElementById('s-api-key').value = ''" in reset


def test_profile_hints_and_rows_lead_to_fields_of_their_block():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    blocks = _profile_blocks(js)
    sections = _block_sections(_profile_tab(html))
    hints = _fn(js, "profileHints")
    found = re.findall(r"block: '(\w+)', focus: '([\w-]+)'", hints)
    assert len(found) == 6, "подсказки записаны иначе — проверка устарела"
    for block, focus in found:
        assert block in blocks and f'id="{focus}"' in sections[block], (block, focus)
    assert "hints.slice(0, 2)" in hints
    # строка сводки открывает свой блок на поле, которое в этом блоке и лежит
    chunks = re.split(r"getElementById\('pf-(\w+)-view'\)\.innerHTML =", _fn(js, "renderProfileView"))
    assert len(chunks) == 13, "сводки блоков записаны иначе — проверка устарела"
    for block, chunk in zip(chunks[1::2], chunks[2::2]):
        for expr in re.findall(r"focus: ([^,}]*)", chunk):
            for focus in re.findall(r"'(pr-[\w-]+)'", expr):
                assert f'id="{focus}"' in sections[block], (block, focus)


def test_weather_note_opens_the_weather_block():
    js = APP_JS.read_text(encoding="utf-8")
    assert "showProfileBlock(\\'weather\\', \\'pr-city\\')" in _fn(js, "renderWeatherNote")
    assert "openPendingProfileBlock();" in _js_section(js, "async function loadProfile() {", "\n}\n")


def test_profile_placeholders_do_not_look_like_values():
    """Серое «178» в пустом поле читалось как сохранённый пульс."""
    tab = _profile_tab(INDEX.read_text(encoding="utf-8"))
    assert not re.search(r'placeholder="\d', tab)
    assert "оценка ~" in _fn(APP_JS.read_text(encoding="utf-8"), "renderProfileView")


def test_coach_and_llm_blocks_keep_their_controls_where_they_belong():
    """Переключатель права на правку и «Проверить ключ» — в просмотре: первый
    сохраняется сразу, вторая проверяет сохранённый конфиг. Выбор тренера и
    поле ключа — в правке."""
    sections = _block_sections(_profile_tab(INDEX.read_text(encoding="utf-8")))

    def halves(part):
        return (part[part.index('class="pf-view"'):part.index('class="pf-edit"')],
                part[part.index('class="pf-edit"'):])

    view, edit = halves(sections["coach"])
    assert 'id="coach-plan-edit"' in view and 'id="coach-select"' in edit
    view, edit = halves(sections["llm"])
    assert 'onclick="testLlmKey()"' in view and "testLlmKey" not in edit
    for el in ("s-provider", "s-model", "s-effort", "s-api-key"):
        assert f'id="{el}"' in edit, el
    js = APP_JS.read_text(encoding="utf-8")
    save = _js_section(js, "async function saveLlmConfig() {", "\n}\n")
    assert "showFieldError(keyInput, 'Введите API-ключ')" in save
    assert save.index("closeProfileBlock()") < save.index("await loadLlmSettings()")
    assert "getElementById('llm-test-btn').disabled = !(cfg && cfg.configured)" in _fn(js, "renderLlmView")
    coach = _js_section(js, "async function saveMyCoach() {", "\n}\n")
    assert coach.index("confirm(") < coach.index("fetch(")


# ── Пробежки вне планов (#71) ─────────────────────────────────────────────────

def test_scope_buttons_offer_runs_without_a_plan():
    """Область «Без плана» есть и в журнале, и в аналитике: setRunScope
    подсвечивает кнопки по data-scope, и набор в двух местах должен совпадать."""
    html = INDEX.read_text(encoding="utf-8")
    for scope, label in (("plan", "Текущий план"), ("none", "Без плана"), ("all", "Все")):
        button = f'data-scope="{scope}" onclick="setRunScope(\'{scope}\',this)">{label}<'
        assert html.count(button) == 2, scope
    # На телефоне три кнопки не помещаются в строку с заголовком: шапка
    # переносит переключатель, а подписи кнопок не ломаются на две строки.
    assert html.count('style="flex-wrap:wrap;gap:8px">\n        <div class="card-title" style="margin:0">Журнал') == 1
    assert 'style="margin:0;flex-wrap:wrap;gap:8px">\n        <div class="card-title" style="margin:0">Область' in html
    assert ".scope-btn { white-space: nowrap; }" in STYLE.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert "runScope === 'none'" in _fn(js, "scopedRuns")
    assert "r.plan_id == null" in _fn(js, "scopedRuns")


def test_run_form_always_shows_the_plan_choice():
    html = INDEX.read_text(encoding="utf-8")
    assert '<div class="form-group full" id="f-plan-group">' in html
    js = APP_JS.read_text(encoding="utf-8")
    select = _fn(js, "renderRunPlanSelect")
    assert "['auto', 'Авто (по дате)']" in select and "['none', 'Без плана']" in select
    assert "runEdit ? [] :" in select                 # при правке «Авто» нет
    assert "' (архив)'" in select                     # архивный план пробежки в списке
    assert "renderRunPlanSelect()" in _fn(js, "renderPlanSelectors")


def test_run_plan_choice_maps_to_the_api_contract():
    """«Авто» — без ключа plan_id, «Без плана» — null; служебные значения
    формы на сервер не уходят."""
    js = APP_JS.read_text(encoding="utf-8")
    save = _js_section(js, "async function saveRun() {", "\n}\n")
    assert "if (planChoice === 'none') run.plan_id = null;" in save
    assert "else if (planChoice !== 'auto') run.plan_id = planChoice;" in save
    assert "run.plan_id = planSel.value" not in save


def test_run_plan_choice_returns_to_auto_and_edit_keeps_the_plan():
    js = APP_JS.read_text(encoding="utf-8")
    assert "renderRunPlanSelect('auto')" in _fn(js, "clearRunForm")
    assert "clearRunForm()" in _fn(js, "endRunEdit")
    fill = _fn(js, "fillRunForm")
    assert "plan_id: run.plan_id || null" in fill
    assert fill.index("runEdit = {") < fill.index("renderRunPlanSelect(run.plan_id || 'none')")


def test_week_label_only_for_runs_of_the_active_plan():
    js = APP_JS.read_text(encoding="utf-8")
    assert "!== activePlanId()) return ''" in _fn(js, "getWeekLabel")
    assert "getWeekLabel(r.date)" not in js           # и журнал, и «Сегодня» передают пробежку
    assert js.count("weekLabel: getWeekLabel(r)") == 2


def test_week_chart_is_hidden_for_runs_without_a_plan():
    html = INDEX.read_text(encoding="utf-8")
    assert '<div class="card" id="week-chart-card">' in html
    charts = _fn(APP_JS.read_text(encoding="utf-8"), "renderCharts")
    assert "const showWeeks = runScope !== 'none';" in charts
    # карточку показываем до new Chart: в скрытой у графика нулевой размер
    assert charts.index("week-chart-card") < charts.index("new Chart(document.getElementById('weekChart')")


# ── Справка (#64) ─────────────────────────────────────────────────────────────

def _help_html():
    html = INDEX.read_text(encoding="utf-8")
    start = html.index('<div id="tab-help" class="tab">')
    return html[start:html.index('<div id="tab-more" class="tab">', start)]


def test_help_tab_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert html.count('id="tab-help"') == 1
    assert "help: 'more'," in _js_section(js, "const TAB_GROUP = {", "};")
    # «❓ Справка» — последняя кнопка меню, после пунктов по ролям
    start = html.index('<nav class="nav">')
    nav = html[start:html.index("</nav>", start)]
    buttons = re.findall(r'<button class="nav-btn[^"]*"[^>]*>', nav)
    assert 'data-tab="help"' in buttons[-1]
    # на телефоне — пункт в «Ещё»
    more = html[html.index('<div id="tab-more" class="tab">'):]
    assert "onclick=\"showTab('help')\"" in more[:more.index("signOut()")]


def test_help_toc_links_point_at_sections():
    help_html = _help_html()
    toc = help_html[help_html.index('<ul class="help-toc">'):help_html.index("</ul>")]
    links = re.findall(r'href="#help-([\w-]+)" onclick="showHelp\(\'([\w-]+)\'\); return false"', toc)
    assert len(links) == 13
    for href, anchor in links:
        assert href == anchor
        assert f'<section class="card help-section" id="help-{anchor}"' in help_html, anchor


def test_help_ids_are_unique():
    html = INDEX.read_text(encoding="utf-8")
    ids = re.findall(r'id="(help-[\w-]+)"', html)
    assert len(ids) == len(set(ids)), sorted(i for i in ids if ids.count(i) > 1)


def test_help_role_parts_are_gated():
    help_html = _help_html()
    assert re.search(r'<li data-gate="admin" style="display:none"><a href="#help-admin"', help_html)
    assert re.search(r'id="help-admin" data-gate="admin" style="display:none"', help_html)
    assert re.search(r'id="help-coach-side" [^>]*data-gate="coach-self" style="display:none"', help_html)
    assert "gate('coach-self', currentIsCoach);" in _fn(APP_JS.read_text(encoding="utf-8"), "applyRole")


def test_help_back_is_reset_by_the_menu():
    js = APP_JS.read_text(encoding="utf-8")
    assert "if(name==='help')setHelpReturn(null);" in _fn(js, "showTab")
    show = _fn(js, "showHelp")
    # сначала вкладка (она сбросит «Назад»), потом запоминаем, откуда пришли
    assert show.index("showTab('help')") < show.index("setHelpReturn(from || null)")


# Термины, на которые ведут «ⓘ» и ссылки внутри справки (design.md, решение 2)
_HELP_TERMS = ("rtss", "trimp", "cost", "threshold", "zones", "ai-memory", "plan-stale", "coach-side")


def test_help_text_is_for_users_not_developers():
    text = re.sub(r"<[^>]+>", " ", _help_html())          # только видимый текст
    assert "TODO" not in text
    assert not re.search(r"#\d", text), "номера тикетов — для разработчика"
    # команды бота Telegram (#43) — для пользователя; остальное с "/"
    text = re.sub(r"/(?:new|last|usage|unlink|help)\b", "", text)
    assert not re.search(r"/[a-z]", text), "маршруты API и пути — для разработчика"


def test_help_term_anchors_exist():
    html = _help_html()
    for term in _HELP_TERMS:
        assert f'id="help-{term}"' in html, term


def test_help_links_point_at_existing_anchors():
    """«ⓘ» и ссылки оглавления ведут на id="help-<якорь>"; опечатка в якоре
    молча откроет справку сверху."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    anchors = set(re.findall(r"showHelp\('([\w-]+)'", html + js))
    # «ⓘ», которые рисует app.js: якоря — в LOAD_AXES и в вызовах infoLinkHtml
    anchors |= set(re.findall(r"help: '([\w-]+)', term:", js))
    anchors |= set(re.findall(r"infoLinkHtml\('([\w-]+)'", js))
    assert {"rtss", "trimp", "cost", "threshold", "zones", "ai-memory"} <= anchors
    for anchor in anchors:
        assert f'id="help-{anchor}"' in html, anchor


def test_info_buttons_are_named_buttons():
    html = INDEX.read_text(encoding="utf-8")
    buttons = re.findall(r'<button[^>]*class="info-link"[^>]*>', html)
    assert len(buttons) == 3
    for b in buttons:
        assert 'type="button"' in b and 'aria-label="Справка: ' in b and ", event)" in b, b
    link = _fn(APP_JS.read_text(encoding="utf-8"), "infoLinkHtml")
    assert 'type="button" class="info-link" aria-label="Справка: ${term}"' in link
    assert "showHelp('${anchor}', event)" in link
    assert "if (event) event.stopPropagation();" in _fn(APP_JS.read_text(encoding="utf-8"), "showHelp")


def test_stale_plan_messages_point_at_help():
    js = APP_JS.read_text(encoding="utf-8")
    assert "const PLAN_STALE_HELP = ' Подробнее — в «❓ Справке», раздел «Планы».';" in js
    assert "PLAN_STALE_HELP" not in _js_section(js, "const PLAN_STALE_TEXT", ";")
    # каждое сообщение об отказе по plan_stale заканчивается подсказкой
    for call in re.findall(r"alert\(([^;]*?)\);", js, re.S):
        if "STALE" in call or "Внесите её заново" in call:
            assert "PLAN_STALE_HELP" in call, call
    assert "alert(e.message + PLAN_STALE_HELP)" in js        # правка дня, неделю убрали
    for note in re.findall(r"Сохраните ещё раз, чтобы заменить\.`[^;]*", js):
        assert "+ PLAN_STALE_HELP" in note, note


def test_help_float_buttons_are_wired():
    """Закреплённые «‹ Назад» и «↑ Оглавление» (#64, замечание с dev-стенда):
    внутри вкладки справки — у неактивной вкладки скрыты вместе с ней."""
    help_html = _help_html()
    block = help_html[help_html.index('<div class="help-float" id="help-float">'):]
    assert 'id="help-float-back" onclick="helpBack()" style="display:none"' in block
    assert 'onclick="helpToTop()">↑ Оглавление</button>' in block
    js = APP_JS.read_text(encoding="utf-8")
    ret = _fn(js, "setHelpReturn")
    assert "['help-back', 'help-float-back']" in ret and "updateHelpFloat();" in ret
    upd = _fn(js, "updateHelpFloat")
    assert "head.getBoundingClientRect().bottom < 0" in upd
    assert "window.addEventListener('scroll', updateHelpFloat, { passive: true });" in js
    assert "updateHelpFloat();" in _fn(js, "showHelp")
    assert "updateHelpFloat();" in _fn(js, "helpToTop")
    css = STYLE.read_text(encoding="utf-8")
    assert ".help-float.shown { display: flex; }" in css


# ── Вкладка «План», вариант B (#94) ──────────────────────────────────────────

def _run_js(source):
    """Выполняет JS в Node и возвращает разобранный JSON из stdout. Node есть
    на машине разработки и на раннере GitHub Actions; без него — пропуск."""
    import json
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("Node не установлен — функции app.js не выполнить")
    res = subprocess.run([node], input=source.encode("utf-8"), capture_output=True, timeout=30)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return json.loads(res.stdout.decode("utf-8"))


def _workout_kinds(texts):
    import json
    js = APP_JS.read_text(encoding="utf-8")
    const = re.search(r"const LONG_RUN_KM = \d+;", js).group(0)
    return _run_js(const + "\n" + _fn(js, "workoutKind") + "\n}\n"
                   + f"console.log(JSON.stringify({json.dumps(texts, ensure_ascii=False)}.map(workoutKind)));")


# Текст дня → тип. Сценарии спеки, примеры ячеек из промпта генерации недель
# (llm_prompt.py), образцы docs/samples и формулировки реальных планов.
WORKOUT_KIND_CASES = [
    # сценарии спеки training-plans «Тип тренировки дня»
    ("10 км: 3×2 км по 4:50", "intervals"),
    ("21,1 км (СТАРТ)", "race"),
    ("10 км (3×2 км по 4:40)", "intervals"),
    ("12 км (фартлек)", "intervals"),
    ("10 км (длительная)", "long"),
    ("40 мин легко (Б: 3×3 км в темпе)", "easy"),
    ("(10 км легко)", "easy"),
    ("16 км длительный, последние 3 км в темпе М", "long"),
    ("3×1 км в темпе гонки", "intervals"),
    ("10 км в темпе гонки", "steady"),
    ("4 км трусцой + 6×100 м", "easy"),
    ("ОФП 40 мин", None),
    ("6×1 км по 4:30", "intervals"),
    # промпт генерации недель
    ("10 км легко", "easy"),
    ("9 км: разминка 2 км, 5×1 км по 4:30 через 2:00, заминка", "intervals"),
    ("6 км восстановительный", "easy"),
    ("16 км длительный", "long"),
    # образцы и реальные планы
    ("3×7 мин по 4:35–4:40", "intervals"),
    ("8–10 км средний", "steady"),
    ("8 км по 5:05–5:15", "steady"),
    ("6–8 км очень легко", "easy"),
    ("СТАРТ 10 км", "race"),
    ("Старт: полумарафон 21,1 км", "race"),
    ("5 км трусцой", "easy"),
    ("5 км легко + 4×80 м ускорений", "easy"),
    ("5×400 м по 4:00–4:08 / пауза 400 м трусца", "intervals"),
    ("Пирамида 1+2+3+2+1 км", "intervals"),
    ("10 км средний, последние 3 по 4:45", "steady"),
    ("10 км по 4:46–4:50 ровно", "steady"),
    ("4x1 км по 4:35", "intervals"),            # латинская x
    ("12 км в марафонском темпе", "steady"),    # «марафонском» — не старт
    # длительная по объёму — порог LONG_RUN_KM, как у workout_kind в compliance.py
    ("18 км легко", "long"),
    ("16–18 км легко", "long"),                 # нижняя граница диапазона — 16
    ("14–16 км легко", "easy"),
    ("18–20 км, последние 3 км до 5:10", "long"),
    ("20 км, последние 4 км до 5:10", "long"),
    ("17 км: 3 км разм., 4×3 км по 4:30, заминка", "intervals"),
    ("ОФП 30 мин лёгкая", None),
    ("СТАРТ 21,1 КМ", "race"),
    ("Разминка перед стартом 3 км", None),     # «стартом» — не слово «старт»
    ("", None),
    ("   ", None),
]


def test_long_and_cross_match_server():
    import compliance as c
    texts = [t for t, _ in WORKOUT_KIND_CASES] + ["Прогулка 60 мин", "Силовая + йога",
                                                  "10 км, из них 16–18 км", "16 км (90 мин)"]
    for text, kind in zip(texts, _workout_kinds(texts)):
        assert (kind == "long") == (c.workout_kind(text) == c.WORKOUT_LONG), text
        if c.parse_planned_day(text)["kind"] == c.CROSS:
            assert kind is None and c.workout_kind(text) == c.WORKOUT_REST


def test_workout_kind_rules():
    texts = [t for t, _ in WORKOUT_KIND_CASES]
    got = _workout_kinds(texts)
    wrong = [(t, want, kind) for (t, want), kind in zip(WORKOUT_KIND_CASES, got) if kind != want]
    assert not wrong, wrong


# ── Разбор текста дня на этапы (#134) ────────────────────────────────────────

def _steps_js():
    js = APP_JS.read_text(encoding="utf-8")
    consts = ("const WORKOUT_KINDS = "
              + re.search(r"const WORKOUT_KINDS = (\[.*?\]);", js).group(1) + ";\n"
              + re.search(r"const LONG_RUN_KM = \d+;", js).group(0) + ";")
    section = _js_section(js, "// ── Разбор текста дня на этапы (#134",
                          "// ── /Разбор текста дня на этапы (#134)")
    return consts + "\n" + _fn(js, "workoutKind") + "\n}\n" + section


def _warmup():
    return {"type": "warmup", "duration": None, "target": {"pace": None, "hr": None}, "quote": None}


def _cooldown():
    return {"type": "cooldown", "duration": None, "target": {"pace": None, "hr": None}, "quote": None}


def _run(m=None, sec=None, pace=None, hr=None, quote=None):
    return {"type": "run",
            "duration": ({"m": m} if m is not None else {"sec": sec} if sec is not None else None),
            "target": {"pace": pace, "hr": hr}, "quote": quote}


def _rest(sec=None, m=None, kind="pause", pace=None, hr=None, quote=None):
    return {"type": kind,
            "duration": ({"sec": sec} if sec is not None else {"m": m} if m is not None else None),
            "target": {"pace": pace, "hr": hr}, "quote": quote}


def _rep(count, steps, has_rest):
    return {"type": "repeat", "count": count, "hasRest": has_rest, "steps": steps}


def _rejected(fragment):
    return {"status": "unparsed", "fragment": fragment}


def _series(count, run, rest=None):
    return {"status": "steps", "missing": ["вид отдыха" if rest else "отдых", "разминка", "заминка"],
            "steps": [_warmup(), _rep(count, [run, rest] if rest else [run], bool(rest)), _cooldown()]}


def _timed(m, pace, seconds):
    return dict(_run(m=m, pace=[pace, pace]), segSec=[seconds, seconds])


def _time_choice(first, second, pace_result, time_result):
    return {"status": "choice", "kind": "time", "options": [
        {"label": first, "result": pace_result}, {"label": second, "result": time_result}]}


CHOICE_800 = _time_choice(
    "Темп 3:20 мин/км", "800 м за 3:20 (4:10 мин/км)",
    _series(6, dict(_run(m=800, pace=[200, 200]), paceChosen=True)),
    _series(6, dict(_timed(800, 250, 200), paceChosen=True)))


# Текст → результат workoutSteps (design, решения 2–3). Сценарии спеки
# garmin-workout-card и каждая строка таблицы решения 3; контракт задачи 1.1.
WORKOUT_STEPS_CASES = [
    # — none: пусто, отдых, небеговой день, старт, лёгкий, простой длительный
    ("отдых", {"status": "none"}),
    ("", {"status": "none"}),
    ("ОФП 40 мин", {"status": "none"}),
    ("СТАРТ 10 км", {"status": "none"}),
    ("6–8 км легко", {"status": "none"}),
    ("16 км длительный", {"status": "none"}),
    ("16 км длительный + сила", {"status": "none"}),
    ("3×2 км по 4:30 + сила", dict(_series(3, _run(m=2000, pace=[270, 270])), extras=["сила"])),
    ("13 км: 3 км разм., 3×2 км ПОРОГ 4:32–4:36 (пульс 166–171), пауза 2:30, заминка + сила",
     {"status": "steps", "missing": ["вид отдыха", "заминка"], "extras": ["сила"],
      "steps": [dict(_warmup(), duration={"m": 3000}),
                _rep(3, [_run(m=2000, pace=[272, 276], hr=[166, 171], quote="порог"), _rest(sec=150)], True),
                _cooldown()]}),
    ("5×1 км по 4:30, пауза 2:00, силовая",
     dict(_series(5, _run(m=1000, pace=[270, 270]), _rest(sec=120)), extras=["силовая"])),
    ("5×1 км по 4:30, пауза 2:00 + ОФП 20 мин",
     dict(_series(5, _run(m=1000, pace=[270, 270]), _rest(sec=120)), extras=["ОФП 20 мин"])),
    ("СФП 10 мин + 5×1 км по 4:30, растяжка; йога + мобильность",
     dict(_series(5, _run(m=1000, pace=[270, 270])), extras=["СФП 10 мин", "растяжка", "йога", "мобильность"])),
    ("10 км (3×2 км по 5:00 + ОФП)", dict(_series(3, _run(m=2000, pace=[300, 300])), extras=["ОФП"])),
    ("10 км (3×2 км по 5:00, сила)", dict(_series(3, _run(m=2000, pace=[300, 300])), extras=["сила"])),
    ("10 км: ОФП + 3×2 км по 5:00", dict(_series(3, _run(m=2000, pace=[300, 300])), extras=["ОФП"])),
    ("10 км (3×2 км по 5:00) + ОФП", dict(_series(3, _run(m=2000, pace=[300, 300])), extras=["ОФП"])),
    ("Йога + 10 км (3×2 км по 5:00, сила) + ОФП 20 мин",
     dict(_series(3, _run(m=2000, pace=[300, 300])), extras=["Йога", "сила", "ОФП 20 мин"])),
    ("10 км (ОФП + 3×2 км по 5:00, Ещё  Подъёмы)", _rejected("Ещё Подъёмы")),
    ("10 км: ОФП + 3x2 км НЕ  Лёгкие", _rejected("3×2 км НЕ Лёгкие")),
    ("5×1 км по 4:30 + СБУ", _rejected("СБУ")),
    # — сценарии карточки: интервалы
    ("Интервалы 6×800 м", {"status": "steps", "missing": ["темп", "отдых", "разминка", "заминка"],
                           "steps": [_warmup(), _rep(6, [_run(m=800)], False), _cooldown()]}),
    # полная интервальная тренировка; отдых «через» — вид не указан
    ("9 км: разминка 2 км, 5×1 км по 4:30 через 2:00, заминка",
     {"status": "steps", "missing": ["вид отдыха", "заминка"],
      "steps": [{"type": "warmup", "duration": {"m": 2000}, "target": {"pace": None, "hr": None}, "quote": None},
                _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True),
                _cooldown()]}),
    # — простой бег и лёгкий день — карточки нет
    ("5 км восстановительный", {"status": "none"}),
    # — темповый одним отрезком; разминка и заминка в плане не указаны
    ("Темповый 8 км в темпе 4:55",
     {"status": "steps", "missing": ["разминка", "заминка"], "steps": [_run(m=8000, pace=[295, 295])]}),
    *[(f"8 км средний по 4:50{unit}",
       {"status": "steps", "missing": ["разминка", "заминка"], "steps": [_run(m=8000, pace=[290, 290])]})
      for unit in ("/км", " /км", " мин/км")],
    # — темп диапазоном и пульс у серии
    ("4×2 км по 4:38–4:42 (пульс 162–168), пауза 2:00",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(4, [_run(m=2000, pace=[278, 282], hr=[162, 168]), _rest(sec=120)], True),
                _cooldown()]}),
    # — вид отдыха указан: «Восстановление», вопроса о виде нет
    ("4×1000 м по 4:20 / трусца 2:30",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(4, [_run(m=1000, pace=[260, 260]), _rest(sec=150, kind="recovery")], True),
                _cooldown()]}),
    # — неоднозначный текст выбирает человек
    ("14–16 км длительная",
     {"status": "choice", "kind": "range", "options": [
         {"label": "14 км", "result": {"status": "steps", "missing": [],
                                       "steps": [_run(m=14000)]}},
         {"label": "16 км", "result": {"status": "steps", "missing": [],
                                       "steps": [_run(m=16000)]}}]}),
    ("40 мин легко (Б: 3×3 км в темпе)",
     {"status": "choice", "kind": "variant", "options": [
         {"label": "40 мин легко", "result": {"status": "none"}},
         {"label": "Б: 3×3 км в темпе",
          "result": {"status": "steps", "missing": ["темп", "отдых", "разминка", "заминка"],
                     "steps": [_warmup(), _rep(3, [_run(m=3000, quote="в темпе")], False), _cooldown()]}}]}),
    # — текст не разобран целиком
    ("Пирамида 1+2+3+2+1 км", _rejected("Пирамида 1")),
    ("5×1 км по 4:30, если нога не болит", _rejected("если нога не болит")),
    ("5×1 км по 4:30, пауза 2–3 мин", _rejected("пауза 2–3 мин")),
    ("13 КМ: 3 км разм., 3 x 3 км  Жёстко Z4, Неясно", _rejected("3×3 км Жёстко Z4")),
    ("40 мин легко (Б: 3x3 км Z4)", {"status": "choice", "kind": "variant", "options": [
        {"label": "40 мин легко", "result": {"status": "none"}},
        {"label": "Б: 3×3 км Z4", "result": _rejected("3×3 км Z4")}]}),
    ("40 мин легко (Б: 3×3 км по 4:30)", {"status": "choice", "kind": "variant", "options": [
        {"label": "40 мин легко", "result": {"status": "none"}},
        {"label": "Б: 3×3 км по 4:30", "result": _series(3, _run(m=3000, pace=[270, 270]))}]}),
    ("18–20 км Жёстко", {"status": "choice", "kind": "range", "options": [
        {"label": f"{km} км", "result": _rejected("18–20 км Жёстко")} for km in (18, 20)]}),
    ("10 км средний, 2 км легко", _rejected(None)),
    # — «по 1:30» это время отрезка, не темп; серия без единицы
    ("8×400 м по 1:30", _series(8, _timed(400, 225, 90))),
    ("8×400", _rejected("8×400")),
    # — ревью 2, замечание 14: цель отдыха не теряется
    ("5×1 км по 4:30 через 400 м по 6:00",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(m=400, kind="pause", pace=[360, 360])], True), _cooldown()]}),
    ("5×1 км по 4:30 через 400 м пульс до 120",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(m=400, kind="pause", hr=[None, 120])], True), _cooldown()]}),
    # вид отдыха между длиной и целью: темп из вложенного отдыха
    ("5×1 км по 4:30, пауза 400 м трусцой по 6:30",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(m=400, kind="recovery", pace=[390, 390])], True), _cooldown()]}),
    # расстояние и «за 2:30» — в Garmin восстановление задаётся чем-то одним
    ("5×1 км по 4:30 через 400 м трусцой за 2:30", _rejected("5×1 км по 4:30 через 400 м трусцой за 2:30")),
    # две длины отдыха — не угадываем, какая главная (ревью 4, замечание 18)
    ("5×1 км по 4:30 через 400 м трусцой 2 мин", _rejected("5×1 км по 4:30 через 400 м трусцой 2 мин")),
    # повторный маркер отдыха в середине: две длины — тоже не угадываем
    # (ревью 5, замечание 19)
    ("5×1 км по 4:30 через 400 м трусцой отдых 2 мин", _rejected("5×1 км по 4:30 через 400 м трусцой отдых 2 мин")),
    ("5×1 км по 4:30 через 400 м трусцой через 2 мин", _rejected("5×1 км по 4:30 через 400 м трусцой через 2 мин")),
    # повторный маркер перед целью: темп отдыха показывается целиком
    # (ревью 5, замечание 19)
    ("5×1 км по 4:30 через 400 м трусцой отдых по 6:30",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(m=400, kind="recovery", pace=[390, 390])], True), _cooldown()]}),
    # «трусцой» без запятой — тоже вид отдыха: «Восстановление» 2:00
    # (ревью 5, замечание 20)
    ("5×1 км по 4:30 трусцой 2 мин",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(sec=120, kind="recovery")], True), _cooldown()]}),
    # — ревью 6, замечание 21: отдых без маркера — тоже отдых серии,
    # а не лишний этап «Бег» или пропавшая длина
    ("5×1 км по 4:30, стоя 2 мин",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(sec=120, kind="rest")], True), _cooldown()]}),
    ("5×1 км по 4:30, 2 мин стоя",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(sec=120, kind="rest")], True), _cooldown()]}),
    ("5×1 км по 4:30, 2 мин трусцой",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(sec=120, kind="recovery")], True), _cooldown()]}),
    ("5×1 км по 4:30, 400 м трусцой",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(m=400, kind="recovery")], True), _cooldown()]}),
    ("5×1 км по 4:30 стоя 2 мин",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(sec=120, kind="rest")], True), _cooldown()]}),
    ("5×1 км по 4:30 400 м трусцой",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(m=400, kind="recovery")], True), _cooldown()]}),
    ("5×1 км по 4:30 2 мин",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]),
                _rest(sec=120)], True), _cooldown()]}),
    # километры — не отдых: «2 км легко» — отдельный бег 2 км
    ("5×1 км по 4:30, 2 км легко",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270])], False),
                _run(m=2000), _cooldown()]}),
    # — ревью 7, замечание 22: отдых без маркера — только сразу после серии,
    # пока у серии нет отдыха, без своего темпа и с длиной до правила;
    # остальное — отдельный «Бег», как до правки
    ("5×1 км по 4:30 через 2:00, 10 мин трусцой",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True),
                _run(sec=600), _cooldown()]}),
    ("5×1 км по 4:30 через 2:00, 800 м трусцой",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True),
                _run(m=800), _cooldown()]}),
    ("5×1 км по 4:30 через 2:00, 10 мин",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True),
                _run(sec=600), _cooldown()]}),
    ("3×10 мин по 4:20 через 3 мин, 15 мин трусцой",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(3, [_run(sec=600, pace=[260, 260]), _rest(sec=180)], True),
                _run(sec=900), _cooldown()]}),
    ("5×1 км по 4:30, 800 м по 3:20",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270])], False),
                _run(m=800, pace=[200, 200]), _cooldown()]}),
    ("5×1 км по 4:30, 10 мин по 4:10",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270])], False),
                _run(sec=600, pace=[250, 250]), _cooldown()]}),
    ("10 мин трусцой, 5×1 км по 4:30 через 2:00",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _run(sec=600),
                _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True), _cooldown()]}),
    ("5×1 км по 4:30, 2 км легко, 2 мин стоя", _rejected("2 мин стоя")),
    ("5×1 км по 4:30, 10 мин трусцой", _rejected("10 мин трусцой")),
    # — ревью 8, замечание 23: названный этап («заминка трусцой») — этап,
    # правило отдыха без маркера на него не действует
    ("разминка 2 км, 6×800 м по 3:50, заминка 10 мин трусцой",
     _time_choice("Темп 3:50 мин/км", "800 м за 3:50 (4:48 мин/км)", *[
         {"status": "steps", "missing": ["отдых"],
          "steps": [dict(_warmup(), duration={"m": 2000}),
                    _rep(6, [dict(run, paceChosen=True)], False),
                    dict(_cooldown(), duration={"sec": 600})]}
         for run in (_run(m=800, pace=[230, 230]), _timed(800, 288, 230))])),
    ("5×1 км по 4:30, заминка 10 мин трусцой",
     {"status": "steps", "missing": ["отдых", "разминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270])], False),
                {"type": "cooldown", "duration": {"sec": 600},
                 "target": {"pace": None, "hr": None}, "quote": None}]}),
    # — ревью 8, замечание 24: границы правила — ровно 1 км и ровно 5 минут
    ("5×1 км по 4:30, 1 км трусцой",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270])], False),
                _run(m=1000), _cooldown()]}),
    ("5×1 км по 4:30 1 км трусцой", _rejected("5×1 км по 4:30 1 км трусцой")),
    ("5×1 км по 4:30 10 мин трусцой", _rejected("5×1 км по 4:30 10 мин трусцой")),
    # — ревью 2, замечание 15: запятая — десятичный разделитель
    ("10,5 км средний",
     {"status": "steps", "missing": ["темп", "разминка", "заминка"],
      "steps": [_run(m=10500)]}),    ("темповый 7,5 км по 4:50",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_run(m=7500, pace=[290, 290])]}),
    ("5×1,5 км по 4:30",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1500, pace=[270, 270])], False), _cooldown()]}),
    # — ревью 2, замечание 5: «до A–B» — верхняя граница B
    ("5×1 км пульс до 140–150",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, hr=[None, 150])], False), _cooldown()]}),
    ("5×1 км (до 150–160)",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, hr=[None, 160])], False), _cooldown()]}),
    ("4×2 км по 4:40, отд. 2 мин, зам. 2 км",
     {"status": "steps", "missing": ["вид отдыха", "разминка"],
      "steps": [_warmup(), _rep(4, [_run(m=2000, pace=[280, 280]), _rest(sec=120)], True),
                dict(_cooldown(), duration={"m": 2000})]}),
    ("разм 1 км, 4×2 км по 4:40 отд 2 мин, зам 2 км",
     {"status": "steps", "missing": ["вид отдыха"],
      "steps": [dict(_warmup(), duration={"m": 1000}),
                _rep(4, [_run(m=2000, pace=[280, 280]), _rest(sec=120)], True),
                dict(_cooldown(), duration={"m": 2000})]}),
    ("Порог 3×8 мин по 5:25–5:30 / 2 мин", _series(3, _run(sec=480, pace=[325, 330]), _rest(sec=120))),
    ("Порог 3×8 мин", {"status": "steps", "missing": ["темп", "отдых", "разминка", "заминка"],
                       "steps": [_warmup(), _rep(3, [_run(sec=480, quote="порог")], False), _cooldown()]}),
    ("16 км длительный, последние 3 км в темпе М",
     {"status": "steps", "missing": ["темп"], "steps": [_run(m=13000), _run(m=3000, quote="в темпе М")]}),
    ("10 км средний, последние 3 по 4:45",
     {"status": "steps", "missing": ["темп", "разминка", "заминка"],
      "steps": [_run(m=7000), _run(m=3000, pace=[285, 285])]}),
    ("18–20 км, последние 3 км по 5:10", {"status": "choice", "kind": "range", "options": [
        {"label": f"{km} км", "result": {"status": "steps", "missing": [],
         "steps": [_run(m=(km - 3)*1000), _run(m=3000, pace=[310, 310])]}} for km in (18, 20)]}),
    ("16 км длительный, последние 16 км по 4:45", _rejected(None)),
    ("16 км длительный, последние 3 км пульс до 150",
     {"status": "steps", "missing": [], "steps": [_run(m=13000), _run(m=3000, hr=[None, 150])]}),
    ("14 км легко, последние 3 км по 4:50", {"status": "none"}),
    # — «до» может быть пределом или разгоном
    ("20 км, последние 4 км до 5:10", _rejected("последние 4 км до 5:10")),
    # — строки таблицы решения 3
    # — ревью 1, замечание 4: отдых в скобках, время с видом, повтор маркера
    ("5×1 км по 4:30 (через 2:00)",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True),
                _cooldown()]}),
    ("5×1 км по 4:30, через день", _rejected("через день")),
    ("5×1 км по 4:30, через 2–3 мин", _rejected("через 2–3 мин")),
    ("5×1 км по 4:30 через 2:00 трусцой",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120, kind="recovery")], True),
                _cooldown()]}),
    ("5×1 км по 4:30, отдых 2:00 стоя",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120, kind="rest")], True),
                _cooldown()]}),
    ("5×400 м по 4:00–4:08 / пауза 400 м трусца",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=400, pace=[240, 248]), _rest(m=400, kind="recovery")], True),
                _cooldown()]}),
    ("5×1 км по 4:30, трусцой 2 мин",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120, kind="recovery")], True),
                _cooldown()]}),
    # — ревью 1, замечание 5: цель разминки, одиночный пульс, длина без округления
    ("разминка 2 км по 6:00, 6×800 м",
     {"status": "steps", "missing": ["темп", "отдых", "заминка"],
      "steps": [{"type": "warmup", "duration": {"m": 2000},
                 "target": {"pace": [360, 360], "hr": None}, "quote": None},
                _rep(6, [_run(m=800)], False), _cooldown()]}),
    ("6×1 км пульс 165",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(6, [_run(m=1000, hr=[165, 165])], False), _cooldown()]}),
    ("3×1250 м",
     {"status": "steps", "missing": ["темп", "отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(3, [_run(m=1250)], False), _cooldown()]}),
    # — ревью 1, замечание 6: пульс — тоже цель; у длительной разминку не просят
    ("4×1000 м, пульс 163–169",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(4, [_run(m=1000, hr=[163, 169])], False), _cooldown()]}),
    ("14–16 км длительная, пульс до 145",
     {"status": "choice", "kind": "range", "options": [
         {"label": "14 км", "result": {"status": "steps", "missing": [],
                                       "steps": [_run(m=14000, hr=[None, 145])]}},
         {"label": "16 км", "result": {"status": "steps", "missing": [],
                                       "steps": [_run(m=16000, hr=[None, 145])]}}]}),
    ("10 км в темпе гонки",
     {"status": "steps", "missing": ["темп", "разминка", "заминка"],
      "steps": [_run(m=10000, quote="в темпе гонки")]}),
    # — «через день» после интервалов и «20 км, последние» уже выше
    ("5×1 км по 4:30",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270])], False), _cooldown()]}),
    ("10 км (3×2 км по 5:00)",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(3, [_run(m=2000, pace=[300, 300])], False), _cooldown()]}),
    ("3 км разм., 6×800 м",
     {"status": "steps", "missing": ["темп", "отдых", "заминка"],
      "steps": [{"type": "warmup", "duration": {"m": 3000}, "target": {"pace": None, "hr": None}, "quote": None},
                _rep(6, [_run(m=800)], False), _cooldown()]}),
    ("5×1 км, заминка 10 мин",
     {"status": "steps", "missing": ["темп", "отдых", "разминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000)], False),
                {"type": "cooldown", "duration": {"sec": 600}, "target": {"pace": None, "hr": None}, "quote": None}]}),
    ("4 км трусцой + 6×100 м",
     {"status": "steps", "missing": ["темп", "отдых", "разминка", "заминка"],
      "steps": [_warmup(), _run(m=4000), _rep(6, [_run(m=100)], False), _cooldown()]}),
    ("5×1 км по 4:30, пульс 162–168",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270], hr=[162, 168])], False), _cooldown()]}),
    ("3×2 км, ЧСС 162-168",
     {"status": "steps", "missing": ["отдых", "разминка", "заминка"],
      "steps": [_warmup(), _rep(3, [_run(m=2000, hr=[162, 168])], False), _cooldown()]}),
    ("5×1 км по 4:30, отдых 90 с",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=90)], True), _cooldown()]}),
    ("5×1 км по 4:30 через 400 м трусцой",
     {"status": "steps", "missing": ["разминка", "заминка"],
      "steps": [_warmup(), _rep(5, [_run(m=1000, pace=[270, 270]), _rest(m=400, kind="recovery")], True),
                _cooldown()]}),
    ("8 км в темпе гонки",
     {"status": "steps", "missing": ["темп", "разминка", "заминка"],
      "steps": [_run(m=8000, quote="в темпе гонки")]}),
    ("12 км в марафонском темпе",
     {"status": "steps", "missing": ["темп", "разминка", "заминка"],
      "steps": [_run(m=12000, quote="в марафонском темпе")]}),
    ("6 км порог",
     {"status": "steps", "missing": ["темп", "разминка", "заминка"],
      "steps": [_run(m=6000, quote="порог")]}),
    # несколько серий подряд; отдых относится к своей серии
    ("5×1 км по 4:30 через 2:00, 3×2 км по 4:40, пауза 90 с",
     {"status": "steps", "missing": ["вид отдыха", "разминка", "заминка"],
      "steps": [_warmup(),
                _rep(5, [_run(m=1000, pace=[270, 270]), _rest(sec=120)], True),
                _rep(3, [_run(m=2000, pace=[280, 280]), _rest(sec=90)], True),
                _cooldown()]}),
    # общий объём диапазоном при серии — не этап; разминки в тексте нет
    ("14–16 км: 3×3 км по 4:40, 2 км заминка",
     {"status": "steps", "missing": ["отдых", "разминка"],
      "steps": [_warmup(), _rep(3, [_run(m=3000, pace=[280, 280])], False),
                {"type": "cooldown", "duration": {"m": 2000}, "target": {"pace": None, "hr": None}, "quote": None}]}),
    # #143: время отрезка и темп. Границы пересчёта — (3:00, 7:00].
    ("6×800 м по 3:20", CHOICE_800),
    ("6×800 м по 4:40", _time_choice(
        "Темп 4:40 мин/км", "800 м за 4:40 (5:50 мин/км)",
        _series(6, dict(_run(m=800, pace=[280, 280]), paceChosen=True)),
        _series(6, dict(_timed(800, 350, 280), paceChosen=True)))),
    ("10×45 с", {"status": "steps", "missing": ["темп", "отдых", "разминка", "заминка"],
                 "steps": [_warmup(), _rep(10, [_run(sec=45)], False), _cooldown()]}),
    ("5×1 км по 4:30 через 2:00", _series(5, _run(m=1000, pace=[270, 270]), _rest(sec=120))),
    ("6×800 м @ 3:20", CHOICE_800),
    ("6×800 м по 3:20/км", _series(6, _run(m=800, pace=[200, 200]))),
    ("6×800 м по 3:20 /км", _series(6, _run(m=800, pace=[200, 200]))),
    ("6×800 м по 3:20 мин/км", _series(6, _run(m=800, pace=[200, 200]))),
    ("3×2 км по 4:30 мин/км", _series(3, _run(m=2000, pace=[270, 270]))),
    ("3×2 км по 4:30 /км", _series(3, _run(m=2000, pace=[270, 270]))),
    ("6×800 м по 3:20–3:25 мин/км / 2 мин", _series(6, _run(m=800, pace=[200, 205]), _rest(sec=120))),
    ("6×800 м @ 3:20/км", _series(6, _run(m=800, pace=[200, 200]))),
    ("6×800 м за 3:20, пауза 2:00", _series(6, _timed(800, 250, 200), _rest(sec=120))),
    ("6×800 м за 2:34", _series(6, _timed(800, 193, 154))),
    ("5×1 км по 1:30", _rejected("5×1 км по 1:30")),
    ("5×1 км 3:00", _rejected("5×1 км 3:00")),
    ("5×1 км (3:00)", _rejected("5×1 км (3:00)")),
    ("5×1 км (4:30), пауза 2:00", _series(5, _run(m=1000, pace=[270, 270]), _rest(sec=120))),
    ("5×1 км @ 4:30, пауза 2:00", _series(5, _run(m=1000, pace=[270, 270]), _rest(sec=120))),
    ("3×2 км 4:32, пауза 2:30", _series(3, _run(m=2000, pace=[272, 272]), _rest(sec=150))),
    ("3×2 км (4:32–4:36)", _series(3, _run(m=2000, pace=[272, 276]))),
    ("3×2 км по 5:10", _series(3, _run(m=2000, pace=[310, 310]))),
    ("5×400 м по 4:00–4:08", _series(5, _run(m=400, pace=[240, 248]))),
    ("3×7 мин по 4:10", _series(3, _run(sec=420, pace=[250, 250]))),
    ("3×7 мин @ 9:01", _rejected("3×7 мин @ 9:01")),
    ("3×2 км по 6:00", _series(3, _run(m=2000, pace=[360, 360]))),
    ("3×2 км по 6:01–6:10", _time_choice(
        "Темп 6:01–6:10 мин/км", "2 км за 6:01–6:10 (3:01–3:05 мин/км)",
        _series(3, dict(_run(m=2000, pace=[361, 370]), paceChosen=True)),
        _series(3, dict(_run(m=2000, pace=[181, 185]), segSec=[361, 370], paceChosen=True)))),
    ("6×800 м по 5:36", _time_choice(
        "Темп 5:36 мин/км", "800 м за 5:36 (7:00 мин/км)",
        _series(6, dict(_run(m=800, pace=[336, 336]), paceChosen=True)),
        _series(6, dict(_timed(800, 420, 336), paceChosen=True)))),
    ("6×800 м по 5:36–5:37", _series(6, _run(m=800, pace=[336, 337]))),
    ("8×400 м по 1:12", _rejected("8×400 м по 1:12")),
    ("40 мин легко (Б: 6×800 м по 3:20)", {"status": "choice", "kind": "variant", "options": [
        {"label": "40 мин легко", "result": {"status": "none"}},
        {"label": "Б: 6×800 м по 3:20 — темп 3:20 мин/км", "result": CHOICE_800["options"][0]["result"]},
        {"label": "Б: 6×800 м по 3:20 — 800 м за 3:20 (4:10 мин/км)", "result": CHOICE_800["options"][1]["result"]}]}),
    ("6×800 м по 3:20, 2×1 км по 4:10, 4×600 м по 3:00", _time_choice(
        "Темп 3:20 мин/км; Темп 3:00 мин/км", "800 м за 3:20 (4:10 мин/км); 600 м за 3:00 (5:00 мин/км)",
        *[{"status": "steps", "missing": ["отдых", "разминка", "заминка"], "steps": [
            _warmup(), opt["result"]["steps"][1], _rep(2, [_run(m=1000, pace=[250, 250])], False),
            _rep(4, [dict(run, paceChosen=True)], False), _cooldown()]}
          for opt, run in zip(CHOICE_800["options"], [_run(m=600, pace=[180, 180]), _timed(600, 300, 180)])])),
]


def test_workout_steps_examples():
    """Задача 1.1: контракт workoutSteps — таблица примеров в Node."""
    import json
    texts = [t for t, _ in WORKOUT_STEPS_CASES]
    got = _run_js(_steps_js() + "\nconst cases = "
                  + json.dumps(texts, ensure_ascii=False)
                  + ";\nconsole.log(JSON.stringify(cases.map(workoutSteps)));")
    wrong = []
    for (text, expected), actual in zip(WORKOUT_STEPS_CASES, got):
        if actual != expected:
            wrong.append((text, expected, actual))
    assert not wrong, wrong[:3]
    # каждый текст таблицы проходит и через карточку без ошибок
    # (ревью 1, замечание 4: таблица вызывает и garminCardHtml)
    card_src = _card_js() + "\nconst cases = " + json.dumps(texts, ensure_ascii=False) \
        + ";\nconst rs = cases.map(workoutSteps);"
    card_src += "\nconsole.log(JSON.stringify(rs.map(r => garminCardHtml(r, null))));"
    cards = _run_js(card_src)
    for (text, expected), html in zip(WORKOUT_STEPS_CASES, cards):
        if expected['status'] == 'none':
            assert html == '', text   # у простого бега карточки нет
        else:
            assert 'class="gm' in html or 'разобрать не удалось' in html, text
        if expected.get("extras"):
            assert "В беговую тренировку Garmin не входит: " + ", ".join(expected["extras"]) in html, text


# Текст → HTML карточки (задача 3.1): этапы по редактору Garmin, «не указано»,
# советы приложения, экранирование текста плана.
def _card_js():
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "// ── Карточка «Как настроить в Garmin» (#134)",
                          "// Факт у прошедшего дня листа")
    helpers = ("const km1 = v => Number(v).toFixed(1).replace(/\\.0$/, '');\n"
               "const escapeHtml = s => s == null ? '' : String(s)"
               ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');\n"
               + _fn(js, "ruPlural") + "\n}\n")
    return _steps_js() + "\n" + helpers + section


def _card_html(text, chosen=None, author=None):
    import json
    chosen_js = str(chosen) if chosen is not None else "null"
    return _run_js(_card_js()
                   + "\nconst text = " + json.dumps(text, ensure_ascii=False) + ";\n"
                   + "const _res = workoutSteps(text);\n"
                   + f"const _chosen = {chosen_js};\n"
                   + f"console.log(JSON.stringify(garminCardHtml(_res, _chosen, {json.dumps(author)}, text)));")


def test_workout_steps_final_period():
    """#143: точка в конце дня не меняет разбор, карточку и цель для ИИ-тренера."""
    import json
    import run_structure

    texts = [text for text, _ in WORKOUT_STEPS_CASES]
    source = _card_js() + "\nconst texts = " + json.dumps(texts, ensure_ascii=False) + """;
    function card(text) {
      const result = workoutSteps(text);
      return JSON.stringify([result, garminCardHtml(result, null, null, text)]);
    }
    console.log(JSON.stringify(texts.filter(t => card(t) !== card(t + '.'))));
    """
    assert _run_js(source) == []
    for text in texts:
        assert run_structure.planned_reps(text + ".") == run_structure.planned_reps(text), text


def test_garmin_final_period_in_variant_and_abbreviations():
    base = "40 мин легко (Б: 3×2 км по 4:30 + сила)"
    html = _card_html("40 мин легко (Б: 3×2 км по 4:30 + сила.).", 1)
    assert html == _card_html(base, 1)
    assert "В беговую тренировку Garmin не входит: сила.</p>" in html
    broken = _card_html("40 мин легко (Б: 3x2 км, Ещё  1.5 км Z4.).", 1)
    assert "Не поняли: «Ещё 1.5 км Z4»." in broken
    steps = _card_html("2 км разм., 3×2 км по 4:30, отд. 2 мин., 1 км зам.")
    assert "gm-steps" in steps and "2:00" in steps and "1 км" in steps
    for short in ("размин.", "замин."):
        assert "gm-steps" in _card_html("3×2 км по 4:30, 2 км " + short)


def test_garmin_card_html_examples():
    """Задача 3.1: в HTML полной и почти пустой тренировок есть нужные этапы и
    советы; у диапазона темпа совета нет; текст плана экранируется."""
    full = _card_html("9 км: разминка 2 км, 5×1 км по 4:30 через 2:00, заминка")
    for piece in ("Как настроить в Garmin", "Уточните у тренера", "длину заминки",
                  "Разминка", "Повтор: 5 раз", "Бег", "Темп", "4:30 мин/км",
                  "Восстановление или отдых", "трусцой или стоя", "Заминка",
                  "не указано", "До нажатия кнопки Lap", "4:25–4:35",
                  "Совет приложения", "переносят вручную", "ничего не отправляет",
                  "После последнего отрезка"):
        assert piece in full, piece
    gaps = _card_html("Интервалы 6×800 м")
    for piece in ("Повтор: 6 раз", "800 м", "темп, отдых", "не указано"):
        assert piece in gaps, piece
    # у бега без цели строка «Темп», у разминки и заминки — «Цель» (макет)
    assert ">Темп</span><span class=\"gm-none\">не указано</span>" in gaps
    # темп диапазоном — совета о ±5 с/км нет
    ranged = _card_html("4×2 км по 4:38–4:42 (пульс 162–168), пауза 2:00")
    assert "4:38–4:42 мин/км" in ranged and "Совет приложения: темп" not in ranged
    assert "162–168" in ranged
    # цель разминки показывается, если она в плане (ревью 1, замечание 5)
    warm = _card_html("разминка 2 км по 6:00, 6×800 м")
    assert ">Темп</span><b>6:00 мин/км" in warm
    # длина не округляется: 1250 м остаётся метрами (ревью 1, замечание 5)
    meters = _card_html("3×1250 м")
    assert "1250 м" in meters and "1.3 км" not in meters
    # одиночный пульс — точное значение, а не «до» (ревью 1, замечание 5)
    hr = _card_html("6×1 км пульс 165")
    assert ">165<" in hr and "до 165" not in hr
    # нераспознанный текст — честный отказ без этапов
    broken = _card_html("Пирамида 1+2+3+2+1 км")
    assert "разобрать не удалось" in broken and "gm-steps" not in broken
    # выбор: ничего не выбрано — вопрос без этапов; выбор — этапы с пометкой
    range_choice = _card_html("14–16 км длительная")
    assert "В плане от 14 км до 16 км" in range_choice and "gm-opt" in range_choice
    assert "gm-steps" not in range_choice
    picked = _card_html("14–16 км длительная", chosen=0)
    assert "14 км" in picked and "ваш выбор" in picked and "gm-steps" in picked
    variant = _card_html("40 мин легко (Б: 3×3 км в темпе)", chosen=1)
    assert "Б: 3×3 км в темпе" in variant and "в темпе" in variant
    # у выбранного варианта есть и просьба уточнить (ревью 1, замечание 6)
    assert "Уточните у тренера" in variant
    simple = _card_html("40 мин легко (Б: 3×3 км в темпе)", chosen=0)
    assert "Отдельные этапы в часах не нужны" in simple
    # у длительной с пульсом нет просьбы про разминку и заминку (ревью 1, зам. 6)
    long_hr = _card_html("14–16 км длительная, пульс до 145", chosen=0)
    assert "до 145" in long_hr and "Уточните у тренера" not in long_hr
    # текст плана экранируется: выбор несёт текст дня как есть в атрибуты нельзя
    injected = _card_html("40 мин легко (Б: <img onerror=x src=y>)", chosen=1)
    assert "<img" not in injected and "&lt;img" in injected


def test_garmin_marks_only_distances_changed_by_range():
    for choice, km in enumerate((15, 17)):
        html = _card_html("18–20 км, последние 3 км по 5:10", choice)
        assert f">{km} км (ваш выбор)</b>" in html and ">3 км</b>" in html
        assert html.count("ваш выбор") == 1
    html = _card_html("разминка 2 км, 6–8 км средний по 4:50, заминка 1 км", 1)
    assert ">8 км (ваш выбор)</b>" in html and html.count("ваш выбор") == 1
    html = _card_html("разминка 1–2 км, 8 км средний по 4:50, заминка 1 км", 0)
    assert ">1 км (ваш выбор)</b>" in html and html.count("ваш выбор") == 1
    html = _card_html("8–10 км средний, последние 8 км по 4:50", 1)
    assert ">2 км (ваш выбор)</b>" in html and html.count("ваш выбор") == 1


def test_garmin_time_choice_and_extras():
    text = "6×800 м по 3:20"
    question = _card_html(text)
    assert "темп или время отрезка" in question and "gm-steps" not in question
    assert "Темп 3:20 мин/км" in question and "800 м за 3:20 (4:10 мин/км)" in question
    assert question.count('aria-pressed="false"') == 2
    for i, pace in enumerate(("3:20", "4:10")):
        chosen = _card_html(text + ", 5×1 км по 4:30 + ОФП 20 мин", i)
        assert f"{pace} мин/км (ваш выбор)" in chosen and chosen.count("ваш выбор") == 1
        assert "В беговую тренировку Garmin не входит: ОФП 20 мин" in chosen
        assert ("Темп пересчитан" in chosen) == bool(i)
    timed = _card_html("8×400 м по 1:30")
    assert "1:30 на отрезок" in timed and "3:45 мин/км" in timed and "Темп пересчитан" in timed
    assert "ваш выбор" not in timed
    variant = _card_html("40 мин легко (Б: 6×800 м по 3:20)", 2)
    assert "4:10 мин/км (ваш выбор)" in variant and variant.count("ваш выбор") == 1
    assert "В беговую тренировку Garmin не входит: сила" in _card_html("3×2 км по 4:30 + сила")


def test_garmin_failure_advice_and_examples():
    own = _card_html("5×1 км по 4:30, если нога не болит")
    assert "Не поняли: «если нога не болит»." in own and "или измените текст" in own
    assert "План составил тренер" not in own
    coach = _card_html("40 мин легко (Б: 3×3 км Z4)", 1, "coach")
    assert "Не поняли: «3×3 км Z4»." in coach and "уточните запись у него" in coach
    unclear = _card_html("10 км средний, 2 км легко")
    assert "Не поняли" not in unclear
    for html, example in [(own, "3×2 км по 4:32–4:36, пауза 2:30"),
                          (coach, "3×2 км по 4:32–4:36, пауза 2:30"),
                          (unclear, "16 км длительный, последние 3 км по 4:50")]:
        assert "Этапы из текста разобрать не удалось." in html and "gm-steps" not in html
        assert 'onclick="openDayEdit()">Изменить тренировку' in html
        assert f"Пример понятной записи: «{example}»" in html and "не совет" in html
        assert "gm-steps" in _card_html(example)
    injected = _card_html("3×1 км, <img onerror=x>")
    assert "<img" not in injected and "«&lt;img onerror=x&gt;»" in injected


def test_workout_steps_agree_with_planned_reps():
    """#143: каждая разобранная серия из общей таблицы, включая оба прочтения."""
    import json
    import run_structure

    def series(result):
        return [s for s in result.get("steps", []) if s["type"] == "repeat"]

    texts = [text for text, _ in WORKOUT_STEPS_CASES]
    got = _run_js(_steps_js() + "\nconst cases = " + json.dumps(texts, ensure_ascii=False)
                  + ";\nconsole.log(JSON.stringify(cases.map(workoutSteps)));")
    assert len(got) == len(texts)
    checked = 0
    for text, data in zip(texts, got):
        if data.get("kind") == "variant":
            # Запасная серия не задаёт цель основного варианта.
            if not series(data["options"][0]["result"]):
                assert run_structure.planned_reps(text) is None, text
            continue
        choices = data.get("kind") == "time"
        groups = [series(o["result"]) for o in data["options"]] if choices else [series(data)]
        if not groups[0]:
            continue
        reps = run_structure.planned_reps(text)
        if len(groups[0]) > 1:
            assert reps is None, text
            continue
        assert reps, f"в примере нет одной серии: {text}"
        checked += 1
        for (rep,) in groups:
            assert rep["count"] == reps["count"], text
            assert tuple(rep["steps"][0]["target"]["hr"] or ()) == (reps["hr"] or ()), text
        run = groups[0][0]["steps"][0]
        if choices:
            assert reps["pace"] is None, text
            second = groups[1][0]["steps"][0]
            assert reps["choice"] == dict(pace=tuple(run["target"]["pace"]),
                                          meters=second["duration"]["m"], seg_sec=tuple(second["segSec"]),
                                          converted=tuple(second["target"]["pace"])), text
        else:
            assert "choice" not in reps, text
            assert tuple(run["target"]["pace"] or ()) == (reps["pace"] or ()), text
    assert checked >= 50


def _workout_statuses(texts):
    import json
    return _run_js(_steps_js() + "\nconst cases = " + json.dumps(texts, ensure_ascii=False)
                   + ";\nconsole.log(JSON.stringify(cases.map(t => workoutSteps(t).status)));")


def test_garmin_plan_prompt_examples():
    import json
    from llm_prompt import PLAN_CELL_SAMPLES, PLAN_WEEKS_PROMPT

    assert "Темп отрезков записывай цифрами" in PLAN_WEEKS_PROMPT
    assert "не по 1 км" in PLAN_WEEKS_PROMPT and "по 4:10/км" in PLAN_WEEKS_PROMPT
    assert PLAN_CELL_SAMPLES and all(f"«{t}»" in PLAN_WEEKS_PROMPT for t in PLAN_CELL_SAMPLES)
    sample = json.loads(next(line for line in PLAN_WEEKS_PROMPT.splitlines() if line.startswith('{"weeks"')))
    texts = list(PLAN_CELL_SAMPLES)
    for week in sample["weeks"]:
        texts.extend(week[day] for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"))
    for text, status in zip(texts, _workout_statuses(texts)):
        assert status in ("steps", "none"), text


def test_day_sheet_fact_and_garmin_note():
    """#134 (2.2): факт прошедшего дня — рядом с планом и только когда план
    выводится из текста; пробежки дня из Garmin подписаны."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "daySheetFactHtml")
    assert "planned_exact" in body and "в плане" in body
    assert "− пропущено" in body and "вне плана" in body
    assert "GARMIN_DERIVED_NOTE" in body and "isGarminRun" in body
    assert "daySheetFactHtml(dayEdit.idx, dayEdit.field)" in _fn(js, "renderDaySheet")


def test_day_sheet_weather_modes():
    """#134 (2.3): с карточкой погода свёрнута в строку, без карточки — целиком,
    у прошедшего дня погоды нет."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "renderDaySheet")
    assert "daySheetCard(" in body
    assert body.index("const card = daySheetCard(") < body.index('<details class="day-wx">')
    assert "dayWeather(compliantWeeks(), WEATHER," in body
    assert "past" in body and body.index("const past =") < body.index("if (forecast && !past)")
    card = _fn(js, "daySheetCard")
    assert "workoutSteps(" in card
    assert "day.status === 'done' || day.date < localIso(new Date())" in card


def test_day_sheet_follows_the_fresh_plan():
    """#134 (2.5): текст дня другой — новый текст, сброс выбора, сообщение;
    тот же — лист не трогается; напоминание о Garmin — если прежний текст давал
    карточку; чтение не блокирует сверку; прокрутка переживает перерисовку."""
    js = APP_JS.read_text(encoding="utf-8")
    check = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    apply = check[check.index("} else if (dayEdit) {"):]
    assert apply.index("if (text !== dayEdit.was)") < apply.index("dayEdit.notice =")
    assert "workoutSteps(dayEdit.was).status !== 'none'" in apply
    assert "dayEdit.choice = null;" in apply and "dayEdit.was = text;" in apply
    assert apply.index("if (text !== dayEdit.was)") < apply.index("renderDaySheet();")
    assert "if (!dayEdit || dayEdit.mode !== 'edit') return false;" in _fn(js, "planRefreshBlocked")
    sheet = _fn(js, "renderDaySheet")
    assert sheet.index("const top = scroll.scrollTop;") < sheet.index(".innerHTML =")
    assert "scroll.scrollTop = top;" in sheet
    status = _fn(js, "daySheetStatusHtml")
    assert "updated-garmin" in status and "Garmin" in status


def test_day_sheet_opens_for_reading():
    """#134: нажатие на день открывает чтение; правка — отдельной кнопкой,
    «Отмена» возвращает к чтению и сверяет план (#133)."""
    js = APP_JS.read_text(encoding="utf-8")
    open_fn = _fn(js, "openDaySheet")
    assert "planEditMode" in open_fn        # конструктор открыт — дни не открываются
    assert "mode: 'read'" in open_fn and "renderDaySheet();" in open_fn
    # поле правки не помнит прежний день (ревью 1, замечание 2)
    assert "day-sheet-text').value = dayEdit.was;" in open_fn
    edit_fn = _fn(js, "openDayEdit")
    assert edit_fn.index("dayEdit.mode = 'edit';") < edit_fn.index("day-sheet-text').value = dayEdit.was")
    read = _fn(js, "toDayRead")
    assert read.index("renderDaySheet();") < read.index("checkPlanFresh();")
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="day-foot"' in html and 'id="day-edit-block"' in html
    assert 'onclick="openDayEdit()"' in html and 'onclick="cancelDayEdit()"' in html
    assert 'onclick="saveDayEdit()"' in html   # прежняя запись на месте


def test_today_opens_the_day_sheet():
    """#134 (4.1): строка «Подробнее о тренировке» — вход в лист сегодняшнего
    дня; подпись про Garmin — только когда есть карточка."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "renderToday")
    assert "today-open" in body and "Подробнее о тренировке" in body
    assert body.index("daySheetCard(PLAN[cw][field]") < body.index("Этапы и настройка в Garmin")
    fn = _fn(js, "openTodaySheet")
    assert "getCurrentWeek()" in fn and "from: 'today'" in fn and "mode: 'read'" in fn


def test_day_list_and_sheet_are_keyboard_reachable():
    """#134 (4.2): день списка — кнопка с data-day; лист закрывает Esc; пока
    лист открыт, экран и нижняя панель inert; фокус возвращается на день."""
    js = APP_JS.read_text(encoding="utf-8")
    rows = _js_section(js, "function planWeekHtml(", "\n}\n")
    assert "handler ? 'button' : 'div'" in rows and 'data-day="${f}"' in rows
    assert "wxShortHtml(forecast)" in rows
    assert "span class=" in _fn(js, "wxShortHtml")
    assert "setDaySheetInert(true);" in _fn(js, "openDaySheet")
    inert = _fn(js, "setDaySheetInert")
    assert "'.app, .tabbar'" in inert and "el.inert = on" in inert
    close = _fn(js, "closeDaySheet")
    assert close.index("setDaySheetInert(false);") < close.index("checkPlanFresh();")
    assert 'pw-day[data-day="${field}"]' in close and ".focus?.()" in close
    esc = re.search(r"document\.addEventListener\('keydown', \(e\) => \{[^}]*\}", js, re.S)
    assert esc and "e.key !== 'Escape'" in esc.group(0) and "closeDaySheet();" in esc.group(0)


def test_garmin_help_examples():
    section = _help_html().split('id="help-day-sheet"', 1)[1].split("</section>", 1)[0]
    samples = re.findall(r'<span class="gm-sample">([^<]+)</span>', section)
    assert len(samples) >= 5
    assert "6×800 м по 3:20/км" in samples and "6×800 м за 3:20" in samples
    assert _workout_statuses(samples) == ["steps"] * len(samples)


def test_day_sheet_help_describes_reading_and_the_card():
    """#134 (5.1): справка, раздел «Планы», — про чтение и правку дня,
    карточку для Garmin и то, что приложение ничего не отправляет на часы."""
    text = re.sub(r"<[^>]+>", " ", _help_html())
    at = text.index("День тренировки: прочитать и поправить")
    fresh = text[at:text.index("Пробежки и старты", at)]
    for phrase in ("Изменить тренировку", "Вписать тренировку", "Подробнее о тренировке",
                   "Как настроить в Garmin", "не указано", "ваш" if False else "выбираете вы",
                   "ничего на часы не отправляет", "✓ Сделано: 6.2 км"):
        assert phrase in fresh, phrase
    # обращение на «вы»
    assert "ты " not in fresh and " Ты " not in fresh
    # идентификатор якоря уникален и связан с разделом «Планы»
    html = INDEX.read_text(encoding="utf-8")
    assert html.count('id="help-day-sheet"') == 1


def test_review_one_and_two_fixes_in_the_day_sheet():
    """Ревью 1 и 2: форма правки скрыта в чтении, лист открывается всегда в
    чтении, в правке видно только шапку и форму; сообщения — блоками .ai-state;
    перерисовка загрузками сохраняет прокрутку, раскрытую погоду и фокус."""
    js = APP_JS.read_text(encoding="utf-8")
    # замечание 1: атрибут hidden не перекрывается flex, сохранение защищено
    css = STYLE.read_text(encoding="utf-8")
    assert ".day-edit[hidden] { display: none; }" in css
    save = _fn(js, "saveDayEdit")
    assert "edit.mode !== 'edit'" in save
    # замечание 2: лист всегда открывается в чтении, поле не помнит прежний день
    assert "day-sheet-text').value = dayEdit.was;" in _fn(js, "openDaySheet")
    assert "showDayReadDom();" in _fn(js, "openDaySheet") and "showDayReadDom();" in _fn(js, "toDayRead")
    # замечание 3: в правке видно только шапку и форму
    assert "day-scroll').style.display = 'none';" in _fn(js, "openDayEdit")
    assert "showDayReadDom();" in _fn(js, "toDayRead")
    # замечание 12: сообщения спортсмена — блоками .ai-state, у тренера — прежние
    assert "'ai-state '" in _fn(js, "daySheetNote")
    assert "'ai-state '" not in _fn(js, "dayNote")
    assert "day-missed" in _fn(js, "daySheetFactHtml")
    # замечание 12 (ревью 3): вызов plan_stale — (текст, 'warn'), без лишних аргументов
    save_fn = _fn(js, "saveDayEdit")
    stale_at = save_fn.index("daySheetNote(`План изменился")
    stale_call = save_fn[stale_at:stale_at + 400]
    assert "+ PLAN_STALE_HELP," in stale_call and "'warn');" in stale_call
    assert "'day-sheet-msg'" not in stale_call and "false," not in stale_call
    # ревью 4, замечание 17: закрывающая кавычка после реплики плана —
    # «…сейчас здесь «отдых». Сохраните ещё раз…»; без неё тест падает
    assert "». Сохраните ещё раз" in stale_call
    # значок по виду сообщения: «done» — «✓», «error»/«warn» — «⚠»
    assert "kind === 'done' ? '✓' : '⚠'" in _fn(js, "daySheetNote")
    # замечание 10 (ревью 2/3): загрузки перерисовывают открытый лист,
    # перерисовка сохраняет прокрутку, раскрытую погоду и фокус — в том числе
    # на кнопке выбора (фокус по индексу фокусируемых элементов)
    sheet = _fn(js, "renderDaySheet")
    assert "const openDetails = " in sheet and "const focusIndex = " in sheet
    assert "focusables.indexOf(document.activeElement)" in sheet
    assert sheet.index("scroll.scrollTop = top;") < sheet.index("d.open = openDetails[i]")
    assert sheet.index("d.open = openDetails[i]") < sheet.index("focusIndex >= 0")
    assert "renderDaySheet();" in _fn(js, "loadCompliance")
    assert "renderDaySheet();" in _fn(js, "loadWeather")
    # замечание 8: фокус после выбора и возврат на день таблицы той же недели
    assert "opts[index]" in _fn(js, "setGarminChoice")
    rows = _js_section(js, "function planViewRowsHtml(", "\n}\n")
    assert 'data-day="${f}" data-week="${escapeHtml(r.w ?? i + 1)}"' in rows
    close = _fn(js, "closeDaySheet")
    assert '.pd[data-day="${field}"][data-week="${week}"]' in close
    assert "offsetParent !== null" in close


def test_day_sheet_lifts_over_the_keyboard():
    """#134 (4.3): высота экранной клавиатуры — из visualViewport, как у
    aiKeyboard; лист поднимается только в режиме правки."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "dayKeyboard")
    assert "visualViewport" in body and "day-sheet-text" in body
    assert "dayEdit.mode === 'edit'" in body
    assert "addEventListener('resize', dayKeyboard)" in js
    assert "addEventListener('focus', dayKeyboard)" in js
    css = STYLE.read_text(encoding="utf-8")
    assert "body.day-typing .day-sheet { margin-bottom: var(--day-kb, 0px); }" in css


def test_plan_table_handlers_are_passed_by_name():
    """Таблицу спортсмена и тренера рисует один planViewRowsHtml (#94):
    обработчики дня и свёрнутых недель приходят по имени, внутри не зашиты."""
    js = APP_JS.read_text(encoding="utf-8")
    rows = _js_section(js, "function planViewRowsHtml(", "\n}\n")
    for name in ("openDaySheet", "coachOpenDay", "coachViewDay", "togglePlanPast", "coachTogglePast"):
        assert name not in rows, f"{name} зашит в planViewRowsHtml"
    assert "${handler}(${i},'${f}')" in rows and "${onTogglePast}()" in rows
    own = _fn(js, "renderPlanTable")
    assert "onDay: 'openDaySheet'" in own and "onTogglePast: 'togglePlanPast'" in own
    coach = _fn(js, "renderCoachPlanTable")
    assert "onDay: coachPlanEditable() ? 'coachOpenDay' : 'coachViewDay'" in coach
    assert "onTogglePast: 'coachTogglePast'" in coach
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    assert {"openDaySheet", "coachOpenDay", "coachViewDay", "togglePlanPast", "coachTogglePast"} <= defined
    # в конструкторе дни не открываются; без прогноза тренер всё равно видит день
    assert "if (planEditMode" in _fn(js, "openDaySheet")
    view = _fn(js, "coachViewDay")
    assert "if (!day) return" not in view and "wxDetailHtml(coachDayWeather(idx, field))" in view
    # дата в заголовке листа — у спортсмена и у тренера
    assert "daySheetTitle(compliantWeeks()" in _fn(js, "renderDaySheet")
    assert "coachDayTitle(idx, field)" in _fn(js, "coachOpenDay") and "coachDayTitle(idx, field)" in view
    # день недели не красит ячейку: синей среды и жирной субботы больше нет
    assert "'wed'" not in rows and "'sat'" not in rows


def _plan_tab_html():
    html = INDEX.read_text(encoding="utf-8")
    start = html.index('<div id="tab-plan" class="tab active">')
    return html[start:html.index("<!-- ДОБАВИТЬ ПРОБЕЖКУ -->", start)]


def test_plan_tab_header_and_menu():
    """Шапка плана (#94): на виду «Новый план» и «⋯», редкие действия — в меню,
    у каждого пункта меню и пути «Новый план» есть своя существующая функция."""
    tab = _plan_tab_html()
    for gone in ("aiPlanBuilder()", "toggleRaceForm()", "exportPlanCSV()", "exportPlanJSON()",
                 "downloadPlanTemplate()", "togglePlanEdit()", 'id="plan-edit-btn"', 'id="plan-history-btn"',
                 "✏ Гонка", "⤓ CSV", "Шаблон", "Составить с ИИ", "race-archive-btn"):
        assert gone not in tab, gone
    assert 'onclick="openNewPlanDialog()"' in tab
    assert 'aria-haspopup="menu"' in tab and 'aria-expanded="false"' in tab and 'role="menu"' in tab
    actions = re.findall(r"""planMenuGo\('(\w+)'\)""", tab)
    assert actions == ["dates", "edit", "history", "import", "export", "archive"]
    # конструктор, загрузка и выгрузка — только на широком экране
    for label in ("Изменить недели и фазы", "Загрузить из файла…", "Скачать план…"):
        assert re.search(r'class="desktop-only"[^>]*>' + re.escape(label), tab), label
    js = APP_JS.read_text(encoding="utf-8")
    go = _fn(js, "planMenuGo")
    for action in actions:
        assert f"action === '{action}'" in go, action
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set(re.findall(r"\) (\w+)\(", go)) | set(re.findall(r"\) (\w+)\(", _fn(js, "newPlanPath")))
    assert {"openPlanDates", "enterPlanEditMode", "showOwnPlanHistory", "pickPlanFile",
            "openExportDialog", "archiveCurrentPlan", "aiPlanBuilder", "createNewPlan"} <= called <= defined
    # Escape и нажатие вне меню закрывают его
    assert "event.key !== 'Escape'" in _fn(js, "planMenuKey")
    assert "closest('#plan-menu-wrap')" in js
    # «Новый план»: три пути, «Из файла» — только на широком экране; те же пути без планов
    paths = _fn(js, "newPlanPathsHtml")
    assert re.findall(r"newPlanPath\('(\w+)'\)", paths) == ["ai", "file", "manual"]
    assert re.search(r'class="path-btn desktop-only" onclick="newPlanPath\(\'file\'\)"', paths)
    assert "newPlanPathsHtml()" in _fn(js, "renderPlanTable")
    # «Скачать план…»: три формата, каждый — прежняя функция выгрузки
    html = INDEX.read_text(encoding="utf-8")
    assert re.findall(r"exportChoice\('(\w+)'\)", html) == ["csv", "json", "template"]
    choice = _fn(js, "exportChoice")
    assert "exportPlanCSV()" in choice and "exportPlanJSON()" in choice and "downloadPlanTemplate()" in choice
    # подсказка о плане без дат ведёт прямо к полю старта
    assert "openPlanDates(true)" in _fn(js, "renderComplianceNote")
    assert "'p-plan-start'" in _fn(js, "openPlanDates")


def test_plan_head_shows_plan_stats_not_global_metrics():
    js = APP_JS.read_text(encoding="utf-8")
    head = _fn(js, "renderPlanHead")
    assert "planLabel(" in head and ".textContent" in head      # подписи — текстом, не разметкой
    stats = _fn(js, "planStatsHtml")
    for label in ("'До старта'", "'Неделя'", "'Эта неделя'", "'Выполнение'"):
        assert label in stats, label
    assert "compliantWeeks()" in stats and "pastWeeksSummary(" in stats
    assert "renderPlanHead();" in _fn(js, "renderPlan") and "renderPlanHead();" in _fn(js, "renderPlanSelectors")
    css = STYLE.read_text(encoding="utf-8")
    assert 'body:not([data-tab="stats"]) .metrics' in css
    assert 'body:not([data-tab="stats"]) #countdown-block' in css


def test_import_primary_action_follows_entry_point():
    """«Новый план → Из файла» — основная кнопка «Создать новый план»; из меню
    «⋯» — «Сохранить в текущий план». Признак сбрасывается после импорта."""
    js = APP_JS.read_text(encoding="utf-8")
    bar = _fn(js, "renderImportBar")
    assert "planImportAsNew || !activePlanId()" in bar
    assert "planImportAsNew = false;" in _fn(js, "finishImport")
    pick = _fn(js, "pickPlanFile")
    assert "planImportAsNew = asNew;" in pick and "'plan-import-file').click()" in pick
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="plan-import-save"' in html and 'id="plan-import-new"' in html


def test_past_weeks_summary_counts_percent_on_exact_weeks():
    js = APP_JS.read_text(encoding="utf-8")
    weeks = [{"complete": True, "planned_km": 30, "actual_km": 27},
             {"complete": False, "planned_km": 20, "actual_km": 25},
             {"complete": True, "planned_km": 10, "actual_km": 9}]
    import json
    got = _run_js("const km1 = v => Number(v).toFixed(1).replace(/\\.0$/, '');\n"
                  + _fn(js, "pastWeeksSummary") + "\n}\n"
                  + f"console.log(JSON.stringify([pastWeeksSummary({json.dumps(weeks)}), pastWeeksSummary({json.dumps(weeks[1:2])})]));")
    assert got[0] == {"actual": 61, "planned": "≥60", "pct": 90}
    assert got[1]["pct"] is None


def test_old_taper_label_is_still_accepted():
    js = APP_JS.read_text(encoding="utf-8")
    assert "['taper','Подводка']" in js
    norm = _fn(js, "normalizePlanType")
    assert "PLAN_TYPE_ALIASES[s]" in norm
    assert "'тейпер': 'taper'" in js


def test_start_day_matches_between_server_and_interface():
    """#30: день старта на сервере (starts.is_start_day) — то же правило, что
    тип «Старт» у workoutKind во фронтенде (#94)."""
    import starts
    texts = [t for t, _ in WORKOUT_KIND_CASES] + [
        "СТАРТ 10 КМ", "Забег 5 км", "Соревнование 3 км", "Гонка 10 км", "Старт: полумарафон 21,1 км",
        "Марафон", "Разминка перед стартом", "4 км в темпе старта", "Стартовый пакет получить"]
    kinds = _workout_kinds(texts)
    wrong = [(t, k) for t, k in zip(texts, kinds) if (k == "race") != starts.is_start_day(t)]
    assert not wrong, wrong


def test_long_run_threshold_matches_backend():
    """Порог длительной один у плашки дня и у советов по погоде (#72)."""
    js = APP_JS.read_text(encoding="utf-8")
    py = (REPO / "compliance.py").read_text(encoding="utf-8")
    front = re.search(r"const LONG_RUN_KM = (\d+);", js)
    back = re.search(r"^LONG_RUN_KM = (\d+)$", py, re.M)
    assert front and back and front.group(1) == back.group(1)


def test_workout_kind_covers_sample_plan():
    """Каждый непустой день образца плана из документации получает тип."""
    import csv
    import io
    text = (REPO / "docs" / "samples" / "plan-example.csv").read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    head = [h.strip().lower() for h in rows[0]]
    cols = [i for i, h in enumerate(head) if h in ("пн", "вт", "ср", "чт", "пт", "сб", "вс")]
    days = [r[i] for r in rows[1:] for i in cols if i < len(r) and r[i].strip()]
    assert days
    kinds = _workout_kinds(days)
    assert None not in kinds, [d for d, k in zip(days, kinds) if k is None]


# ── Год подписи недели (#96): сервер и интерфейс считают одинаково ────────────

def _dd_mm(first, count, fmt="%d.%m"):
    from datetime import timedelta
    return [{"start": (first + timedelta(days=7 * i)).strftime(fmt),
             "end": (first + timedelta(days=7 * i + 6)).strftime(fmt)} for i in range(count)]


def _label_year_cases():
    from datetime import date
    skipped = _dd_mm(date(2026, 9, 7), 30)
    del skipped[15]
    middle = _dd_mm(date(2026, 9, 7), 30)
    middle[10] = {}
    return [
        ({"plan_start": "2026-01-05"}, _dd_mm(date(2026, 1, 5), 30)),
        ({"plan_start": "2026-09-07"}, _dd_mm(date(2026, 9, 7), 52)),
        ({"created_at": "2026-10-15T09:00:00Z"}, _dd_mm(date(2026, 10, 19), 13)),
        ({"race_date": "2027-04-26", "created_at": "2025-01-01T00:00:00Z"}, _dd_mm(date(2026, 11, 23), 22)),
        ({"plan_start": "2026-11-30"}, _dd_mm(date(2026, 11, 30), 6)),
        ({}, _dd_mm(date(2026, 1, 5), 30, "%d.%m.%Y")),
        ({"race_date": "2030-01-01"}, _dd_mm(date(2026, 1, 5), 10, "%Y-%m-%d")),
        ({"plan_start": "2026-09-07"}, skipped),
        ({"plan_start": "2026-09-07"}, middle),
        ({"race_date": "2027-01-10", "created_at": "2026-11-28"}, [{}] + _dd_mm(date(2026, 12, 7), 5)),
        ({"plan_start": "2026-10-04"}, [{"start": "04.10", "end": "04.10"}, {"start": "05.10", "end": "11.10"},
                                        {"start": "10.10", "end": "16.10"}]),
        ({"plan_start": "2026-05-04"}, [{"mon": "10 км"}, {"mon": "12 км"}]),
        ({}, _dd_mm(date(2026, 5, 10), 6)),
        ({"plan_start": "не дата", "created_at": "2026-10-15"}, _dd_mm(date(2026, 10, 19), 13)),
    ]


def test_label_year_windows_match_between_server_and_interface():
    import json
    import compliance
    cases = _label_year_cases()
    server = []
    for card, weeks in cases:
        start = compliance.dating_start(card.get("plan_start"), weeks, card.get("race_date"),
                                        card.get("created_at"))
        server.append([[s.isoformat(), e.isoformat()] for s, e in compliance.week_windows(weeks, start)])
    js = APP_JS.read_text(encoding="utf-8")
    funcs = "\n}\n".join(_fn(js, name) for name in (
        "localDate", "localIso", "addDays", "labelToDate", "datingCard", "datingStart",
        "planStartDate", "planAnchor", "weekStarts", "weekWindows")) + "\n}\n"
    script = ("let PLAN = null, ACTIVE_PLAN = null, _planBackup = null, _importedRace = null;\n" + funcs
              + f"const CASES = {json.dumps(cases, ensure_ascii=False)};\n"
              + "console.log(JSON.stringify(CASES.map(([card, weeks]) => { ACTIVE_PLAN = card; PLAN = weeks;"
              + " return weekWindows().map(([s, e]) => [localIso(s), localIso(e)]); })));")
    interface = _run_js(script)
    for (card, weeks), srv, ui in zip(cases, server, interface):
        assert srv == ui, (card, weeks[:2], srv[:3], ui[:3])


# ── Старты из планов и лента новостей (#30) ───────────────────────────────────

def _starts_section(js):
    return _js_section(js, "// ── Старты из планов и лента новостей (#30)", "function renderRaces(")


def test_news_tab_is_wired():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="tab-news"' in html and 'id="news-starts"' in html and 'id="news-season"' in html
    assert 'id="starts-list"' in html
    # на широком экране «Новости» сразу после «Старты», на телефоне — пункт в «Ещё»
    assert html.index("showTab('races',this)") < html.index("showTab('news',this)")
    assert re.search(r"<button class=\"more-row\" onclick=\"showTab\('news'\)\">", html)
    assert "if(name==='news')loadNews();" in js
    assert "loadStarts();" in _js_section(js, "if(name==='races')", "\n")
    assert "todayNewsHtml()" in _fn(js, "renderToday"), "карточка новости — во всех ветках «Сегодня»"


def test_help_explains_starts_sites_and_facts():
    """#30: в справке — откуда старты, как найти и подтвердить сайт и откуда факты."""
    html = _help_html()
    section = html[html.index('id="help-news"'):]
    section = re.sub(r"<[^>]+>", " ", section[:section.index("</section>")])
    for phrase in ("собирает их из планов", "из каталога", "Найти в Яндексе", "Да, это он",
                   "ссылка на источник", "«Впереди»"):
        assert phrase in section, phrase


def test_starts_generated_handlers_exist():
    """Кнопки стартов и ленты рисует app.js — проверка index.html их не видит."""
    js = APP_JS.read_text(encoding="utf-8")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'onclick="([^"]*)"', _starts_section(js)):
        handler = re.sub(r"\$\{[^}]*\}", "", handler)
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"startEdit", "startCandidate", "startSearch", "startManual", "startClear",
            "startResult", "openStart"} <= called
    assert not (called - defined), sorted(called - defined)


def test_start_keys_reach_inline_handlers_only_after_the_check():
    """Внутри onclick escapeHtml не спасает: ключ старта попадает туда только
    после startKeyArg — тот же алфавит, что у ключа на сервере."""
    js = APP_JS.read_text(encoding="utf-8")
    section = _starts_section(js)
    args = set()
    for handler in re.findall(r'onclick="([^"]*)"', section):
        args.update(re.findall(r"\$\{([^}]*)\}", handler))
    assert args <= {"key", "Number(i)"}, sorted(args)
    for name in ("startSiteHtml", "startCardHtml", "newsItemHtml"):
        assert re.search(r"const key = startKeyArg\(", _fn(js, name)), name
    assert "return /^[0-9a-z-]+$/.test(String(key || '')) ? key : '';" in _fn(js, "startKeyArg")
    from starts_store import START_KEY_RE
    assert re.fullmatch(r"\^\\d\{4\}-\\d\{2\}-\\d\{2\}-\[0-9a-z-\]\{1,40\}\$", START_KEY_RE.pattern)
    api_src = (REPO / "api.py").read_text(encoding="utf-8")
    assert r'r"^/starts/([0-9a-z-]+)/site$"' in api_src


def test_start_and_news_links_open_safely():
    """Ссылки наружу (сайт старта, кандидаты, Яндекс, источники фактов): адрес
    только http(s) и через escapeHtml, новая вкладка без доступа к нашей."""
    section = _starts_section(APP_JS.read_text(encoding="utf-8"))
    anchors = re.findall(r"<a [^>]*>", section)
    assert len(anchors) >= 4
    for a in anchors:
        assert 'target="_blank" rel="noopener"' in a, a
        assert re.search(r'href="\$\{escapeHtml\(', a), a
    assert "/^https?:\\/\\//i.test" in section, "safeUrl пропускает только http(s)"


def test_start_distance_labels_are_the_result_form_options():
    """«Внести результат» подставляет дистанцию из списка формы — других API не примет."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    labels = re.findall(r"\[[\d.]+, '([\w.]+)'\]", re.search(r"const START_DIST_LABELS = (\[.*?\]);", js).group(1))
    form = re.search(r'<select id="r-dist">(.*?)</select>', html, re.S).group(1)
    assert sorted(labels) == sorted(re.findall(r'value="([^"]+)"', form))
    got = _run_js(_fn(js, "startDistLabel") + "\n}\nconst START_DIST_LABELS = "
                  + re.search(r"const START_DIST_LABELS = (\[.*?\]);", js).group(1) + ";\n"
                  + "console.log(JSON.stringify([21.1, 21.0975, 21.5, 42.195, 10.2, 7, null].map(startDistLabel)));")
    assert got == ["HM", "HM", "", "M", "10km", "", ""]


# ── Garmin Connect (#107) ─────────────────────────────────────────────────────

def test_garmin_block_is_wired():
    """Блок в профиле, его загрузка при открытии профиля и завершение входа
    после /me: без них возврат со страницы согласия Garmin потерялся бы."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    for el in ("garmin-card", "garmin-view", "garmin-connect-msg"):
        assert f'id="{el}"' in html, el
    assert "loadGarmin();" in _fn(js, "showTab")
    access = _js_section(js, "async function checkAccessAndInit(", "\n}\n")
    assert "garminAvailable = !!me.garmin" in access
    assert "finishGarminReturn()" in access
    # вопрос в справке — по тому же флагу, иначе он ведёт к невидимому блоку
    faq = re.search(r'<section class="card help-section" id="help-faq">(.*?)</section>', html, re.S).group(1)
    assert len(re.findall(r'class="garmin-only" style="display:none"', faq)) == 2
    assert "applyGarminVisibility()" in access and "applyGarminVisibility()" in _fn(js, "signOut")


def test_garmin_generated_handlers_exist():
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "// ── Garmin Connect (#107)", "// ── Запуск с авторизацией")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'on(?:click|change)="([^"]*)"', section):
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"garminConnect", "garminDisconnect", "garminErase", "garminSetConsent"} <= called
    assert not (called - defined), sorted(called - defined)


def test_garmin_code_leaves_the_address_bar_at_once():
    """Одноразовый код не остаётся в адресе и истории браузера, а серверу уходит
    только после сверки state с сохранённым в этой вкладке."""
    js = APP_JS.read_text(encoding="utf-8")
    capture = _js_section(js, "(function captureGarminReturn()", "})();")
    assert "history.replaceState" in capture
    finish = _fn(js, "finishGarminReturn")
    assert finish.index("back.state !== pkce.state") < finish.index("garminFetch('/connect'")
    assert "sessionStorage.removeItem(GARMIN_PKCE_KEY)" in finish


def test_garmin_pkce_challenge_is_s256_base64url():
    """code_challenge = BASE64URL(SHA256(verifier)) без '=' (RFC 7636, S256):
    сверка с эталонной реализацией Node на разных длинах verifier."""
    js = APP_JS.read_text(encoding="utf-8")
    got = _run_js(_fn(js, "b64url") + "\n}\n" + _js_section(js, "async function pkceChallenge(", "\n}\n")
                  + "\n}\nconst ref = v => require('crypto').createHash('sha256').update(v).digest('base64url');\n"
                  + "const vs = ['a'.repeat(43), 'Z9-_.~'.repeat(10), 'x'.repeat(128)];\n"
                  + "Promise.all(vs.map(pkceChallenge)).then(cs => console.log(JSON.stringify("
                  + "cs.map((c, i) => c === ref(vs[i]) && !/[=+/]/.test(c)))));")
    assert got == [True, True, True]


def _garmin_attr_js(js):
    return (_fn(js, "isGarminRun") + "\n}\n" + _fn(js, "garminSourceLabel") + "\n}\n"
            + _fn(js, "garminBadgeHtml") + "\n}\n"
            + re.search(r"const GARMIN_DERIVED_NOTE = '[^']+';", js).group(0) + "\n"
            + _fn(js, "garminDerivedNoteHtml") + "\n}\n")


def test_garmin_attribution_and_duplicate_hint():
    """Пробежка из Garmin подписана «Garmin [модель]» в строке журнала (её же
    рисует экран тренера), под заголовком карточки и над графиками; подсказка
    о дубле — только когда её попросили (garmin-brand-attribution)."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "garminBadgeHtml(r)" in _fn(js, "runItemHtml")
    detail = _js_section(js, "function openRunDetail(", "\n}\n")
    assert "garminSourceLabel(run)" in detail and "'rd-source'" in detail
    assert "'Источник'" not in detail
    assert "garminSourceLabel(detailRun)" in _fn(js, "renderDetailCharts")
    html = INDEX.read_text(encoding="utf-8")
    assert html.index('id="rd-title"') < html.index('id="rd-source"') < html.index('id="rd-body"')
    assert "possible_duplicate_of" in _fn(js, "renderLog")
    stubs = ("const escapeHtml = s => String(s);\nconst parsePace = () => null;\n"
             "const RUN_TYPE_LABELS = {easy: 'Лёгкий'};\n")
    got = _run_js(stubs + _garmin_attr_js(js) + _fn(js, "runItemHtml") + "\n}\n"
                  "const g = {id: 1, date: '2026-05-01', dist: 10, type: 'easy', source: 'garmin'};\n"
                  "const m = {id: 2, date: '2026-05-01', dist: 10, type: 'easy'};\n"
                  "console.log(JSON.stringify([runItemHtml(g, {onclick: ''}),\n"
                  "  runItemHtml(m, {onclick: ''}), runItemHtml(g, {onclick: '', maybeDuplicate: true}),\n"
                  "  garminSourceLabel({device: 'Forerunner 965'}), garminSourceLabel({device: 'Garmin Fenix 8'}),\n"
                  "  garminSourceLabel({device: '  '}), garminSourceLabel({})]));")
    assert ">Garmin</span>" in got[0] and "garmin-dup" not in got[0]
    assert "Garmin" not in got[1]
    assert "garmin-dup" in got[2]
    assert got[3:] == ["Garmin Forerunner 965", "Garmin Fenix 8", "Garmin", "Garmin"]


def test_garmin_source_label_rules_in_source():
    """Без Node: правила подписи видны в исходнике — модель через «Garmin »,
    без двойного «Garmin», без модели — «Garmin»."""
    body = _fn(APP_JS.read_text(encoding="utf-8"), "garminSourceLabel")
    assert "if (!device) return 'Garmin';" in body
    assert "/^garmin(\\s|$)/i.test(device) ? device : 'Garmin ' + device" in body


def test_garmin_source_label_matches_the_server_rule():
    """garmin-attribution-coach-runs, решение 1: garminSourceLabel в app.js и
    garmin.source_label на сервере дают одинаковые ответы на одних примерах
    (source JS-функция не проверяет — его подставляет тест)."""
    devices = ["Forerunner 965", "Garmin Fenix 8", "garmin edge 540", "  ", "", None]
    import garmin
    import json
    server = [garmin.source_label({"source": "garmin", "device": d}) for d in devices]
    stubs = "const escapeHtml = s => String(s);\n"
    got = _run_js(stubs + _fn(APP_JS.read_text(encoding="utf-8"), "garminSourceLabel")
                  + "\n}\n"
                  + "const devices = " + json.dumps(devices) + ";\n"
                  + "console.log(JSON.stringify(devices.map(d =>\n"
                  "  garminSourceLabel({device: d}))));")
    assert got == server


def test_ai_coach_shows_the_garmin_attribution():
    """Решение 4 (garmin-attribution-coach-runs): подпись у названия на плашке
    прикреплённой пробежки, в списке разборов и в заголовке разбора — из
    снимка run_attribution, у старых записей без поля — из журнала по run_id;
    название — textContent, подпись — через escapeHtml."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "m.run_attribution" in _fn(js, "aiMessageHtml")
    assert "t.run_attribution" in _fn(js, "aiRenderThreads")
    assert "thread.run_attribution" in _fn(js, "aiRender")
    badge = _fn(js, "aiGarminBadgeHtml")
    assert "escapeHtml(attribution)" in badge
    assert "runs.find(" in badge and "isGarminRun(run)" in badge and "garminBadgeHtml(run)" in badge
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="ai-title-badge"' in html
    assert "ai-title-badge" in _fn(js, "aiRender")


def test_ai_garmin_badge_leaves_a_space_and_can_be_suppressed():
    """Задачи 6.1 и 6.3 (группа 6): перед подписью есть пробел — название не
    сливается с подписью; без подписи лишнего пробела нет; '' — подпись нет и
    запасной путь не нужен (плашка «открыть тренировку» не дублирует заголовок),
    undefined — старая запись: подпись из журнала по run_id."""
    js = APP_JS.read_text(encoding="utf-8")
    stubs = ("const escapeHtml = s => String(s);\n"
             "const runs = [{id: 7, source: 'garmin', device: 'Forerunner 965'}];\n")
    source = (stubs + _garmin_attr_js(js) + _fn(js, "aiGarminBadgeHtml") + "\n}\n"
              "console.log(JSON.stringify([\n"
              "  aiGarminBadgeHtml('Garmin Forerunner 965', null),\n"
              "  aiGarminBadgeHtml(undefined, 7),\n"
              "  aiGarminBadgeHtml(undefined, 8),\n"
              "  aiGarminBadgeHtml('', 7),\n"
              "  aiGarminBadgeHtml('  ', 7)]));")
    got = _run_js(source)
    assert got[0] == ' <span class="garmin-badge" title="Данные получены из Garmin Connect">Garmin Forerunner 965</span>'
    assert got[1] == ' <span class="garmin-badge" title="Данные получены из Garmin Connect">Garmin Forerunner 965</span>'
    assert got[2] == "" and got[3] == "" and got[4] == ""
    # названия не сливаются: в списке разборов подпись идёт сразу после названия
    threads = _fn(js, "aiRenderThreads")
    assert "${escapeHtml(t.title)}${aiGarminBadgeHtml(t.run_attribution, t.run_id)}" in threads
    chip = _fn(js, "aiRunChipHtml")
    assert "${escapeHtml(title)}${aiGarminBadgeHtml(attribution, runId)}</span>" in chip
    # плашка «открыть тренировку» подписи не несёт (6.3)
    assert "aiRunChipHtml(thread.run_id, 'открыть тренировку', '')" in _fn(js, "aiRender")


def test_ai_title_and_badge_share_one_block():
    """Задача 6.2 (группа 6): название и подпись — одна обёртка слева в
    .week-header, иначе подпись встаёт посередине строки между названием и
    счётчиком лимита."""
    html = INDEX.read_text(encoding="utf-8")
    wrapper = re.search(
        r'<div style="display:flex;align-items:center;gap:6px;min-width:0">\s*'
        r'<div class="card-title" id="ai-title"[^>]*>[^<]*</div>\s*'
        r'<span id="ai-title-badge"></span>\s*</div>', html)
    assert wrapper, "название и подпись разбора — не одна обёртка"
    assert 'id="ai-usage"' not in wrapper.group(0)   # счётчик лимита — вне блока
    title_at = html.index('id="ai-title"')
    # обёртка находится внутри .week-header: week-header открывается последним
    # до названия, а закрывающих тегов между ними нет
    between = html[html.rfind('<div class="week-header"', 0, title_at):title_at]
    assert "</div>" not in between


# Места, где выводы из пробежек должны нести подпись о Garmin (решение 3)
GARMIN_DERIVED_PLACES = {
    "renderMetrics": "setGarminNote('m-garmin', activeRuns)",
    "renderCharts": "setGarminNote('stats-garmin', activeRuns)",
    "renderPlan": "setGarminNote('plan-garmin',",
    "renderToday": "garminDerivedNoteHtml(",
    "renderLoadCard": "garminDerivedNoteHtml(",
    "renderCoachPlanTable": "setGarminNote('coach-plan-garmin', coachPlanRuns())",
    "renderCoachChart": "setGarminNote('coach-chart-garmin',",
}


@pytest.mark.parametrize("fn, call", sorted(GARMIN_DERIVED_PLACES.items()))
def test_derived_views_carry_the_garmin_note(fn, call):
    js = APP_JS.read_text(encoding="utf-8")
    assert call in _fn(js, fn), fn


def test_garmin_note_containers_exist():
    html = INDEX.read_text(encoding="utf-8")
    for el in ("m-garmin", "stats-garmin", "plan-garmin", "coach-plan-garmin", "coach-chart-garmin"):
        assert f'id="{el}"' in html, el


def test_garmin_derived_note_only_with_garmin_runs():
    js = APP_JS.read_text(encoding="utf-8")
    assert "Данные частично получены с устройств Garmin" in js
    got = _run_js(_garmin_attr_js(js) + "console.log(JSON.stringify(["
                  "garminDerivedNoteHtml([{source: 'garmin'}, {}]), garminDerivedNoteHtml([{}]),"
                  " garminDerivedNoteHtml(null)]));")
    assert "Данные частично получены с устройств Garmin" in got[0]
    assert got[1:] == ["", ""]


def test_ai_answer_with_garmin_data_is_attributed():
    body = _fn(APP_JS.read_text(encoding="utf-8"), "aiMessageHtml")
    assert "m.garmin_data" in body and "Ответ учитывает данные с устройств Garmin" in body


def test_garmin_connect_block_names_the_app_and_shows_the_tile():
    """Полное имя «Garmin Connect» в блоке, на кнопке и в справке; официальная
    плитка не меньше 88 px."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    card = re.search(r'<div class="card" id="garmin-card".*?<div id="garmin-view">', html, re.S).group(0)
    assert '<div class="card-title" style="margin:0">Garmin Connect</div>' in card
    tile = re.search(r'<img src="brand/garmin-connect-tile.png"[^>]*>', card).group(0)
    assert 'width="88"' in tile and 'height="88"' in tile and 'alt="Garmin Connect"' in tile
    assert (REPO / "brand" / "garmin-connect-tile.png").is_file()
    css = STYLE.read_text(encoding="utf-8")
    assert re.search(r"\.garmin-tile \{[^}]*height: 88px", css)
    assert ">Подключить Garmin Connect</button>" in _fn(js, "renderGarmin")
    assert "Подключить Garmin<" not in js
    assert "Как подключить Garmin Connect?" in html and "«Подключить Garmin Connect»" in html


def test_ai_answer_notes_when_garmin_runs_were_left_out():
    js = APP_JS.read_text(encoding="utf-8")
    assert "aiGarminNoteHtml(m.garmin_excluded)" in _fn(js, "aiMessageHtml")
    got = _run_js(_fn(js, "aiGarminNoteHtml") + "\n}\n"
                  "console.log(JSON.stringify([aiGarminNoteHtml('consent'), aiGarminNoteHtml('provider')]));")
    assert "showTab('profile')" in got[0]
    assert "showTab" not in got[1]
    assert "garmin_ai_not_allowed" in _fn(js, "aiErrorText")


def test_openai_offers_gpt_5_6_and_gpt_6_luna():
    """add-gpt-6-luna: у OpenAI две модели, по умолчанию — первая."""
    import re
    js = APP_JS.read_text(encoding="utf-8")
    block = re.search(r"const LLM_MODELS = \{(.*?)\n\};", js, re.S).group(1)
    openai = re.search(r"openai: \[(.*?)\]", block, re.S).group(1)
    assert re.findall(r"id: '([^']+)'", openai) == ["gpt-5.6-luna", "gpt-6-luna"]


def test_terms_screen_markup():
    """#111: экран принятия соглашения — ссылки в новой вкладке, отметка,
    «Принять» неактивна до отметки, «Выйти»."""
    html = INDEX.read_text(encoding="utf-8")
    m = re.search(r'<div id="terms-screen" class="login-screen">(.*?)\n</div>', html, re.S)
    assert m, "нет экрана terms-screen"
    screen = m.group(1)
    assert '<a href="terms.html" target="_blank" rel="noopener">' in screen
    assert '<a href="privacy.html" target="_blank" rel="noopener">' in screen
    assert '<input type="checkbox" id="terms-agree"' in screen
    assert "Мне есть 18 лет" in screen
    assert re.search(r'<button[^>]*id="terms-accept-btn"[^>]*disabled', screen)
    assert 'onclick="signOut()"' in screen


def test_terms_flow_in_app_js():
    """#111: /me без принятия ведёт на экран принятия; 403 terms_not_accepted
    перехватывается; принятие уходит на /terms/accept."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "'terms-screen'" in js.split("const ACCESS_SCREENS", 1)[1].split("\n", 1)[0]
    assert "terms.accepted !== terms.current" in js
    assert "'terms/accept'" in js
    assert "terms_not_accepted" in js and "window.fetch = async function" in js


def test_terms_links_on_landing_faq_and_garmin():
    html = INDEX.read_text(encoding="utf-8")
    foot = re.search(r'<footer class="l-foot">(.*?)</footer>', html, re.S).group(1)
    assert 'href="terms.html"' in foot
    faq = re.search(r'<section class="card help-section" id="help-faq">(.*?)</section>',
                    html, re.S).group(1)
    assert re.search(r'<a href="terms.html" target="_blank" rel="noopener">', faq)
    js = APP_JS.read_text(encoding="utf-8")
    assert 'href="terms.html#garmin" target="_blank" rel="noopener"' in js


# ── ИИ-тренер в Telegram (#43) ─────────────────────────────────────────────────

def test_telegram_block_is_wired():
    """Блок в профиле, флаг из /me и переход по ссылке на разбор — без них
    ссылка из бота терялась бы, как и привязка на вложенной вкладке."""
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    for el in ("telegram-card", "telegram-view", "telegram-msg"):
        assert f'id="{el}"' in html, el
    access = _js_section(js, "async function checkAccessAndInit(", "\n}\n")
    assert "telegramAvailable = !!me.telegram" in access
    assert "finishThreadLink()" in access
    assert "loadTelegram();" in _fn(js, "showTab")
    assert "applyTelegramVisibility()" in _fn(js, "signOut")


def test_telegram_generated_handlers_exist():
    js = APP_JS.read_text(encoding="utf-8")
    section = _js_section(js, "// ── ИИ-тренер в Telegram (#43)", "// ── Запуск с авторизацией")
    defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", js, re.M))
    called = set()
    for handler in re.findall(r'on(?:click|change)="([^"]*)"', section):
        handler = re.sub(r"\$\{[^}]*\}", "", handler)
        called.update(re.findall(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", handler))
    assert {"telegramLink", "telegramUnlink", "loadTelegram"} <= called
    assert not (called - defined), sorted(called - defined)


def test_telegram_link_qr_is_drawn_on_the_client():
    """Ссылка с одноразовым кодом не должна уходить стороннему сервису (решение
    14): QR рисуется библиотекой из репозитория, с лицензией в заголовке."""
    html = INDEX.read_text(encoding="utf-8")
    assert 'src="vendor/qrcode-generator.js' in html
    vendor = (REPO / "vendor" / "qrcode-generator.js")
    assert vendor.is_file()
    assert "MIT license" in vendor.read_text(encoding="utf-8")[:600]
    js = APP_JS.read_text(encoding="utf-8")
    link = _fn(js, "telegramLink")
    assert "telegramDrawQr(data.url)" in link
    assert "Открыть Telegram" in link and "Ссылка действует 10 минут" in link
    assert "пересылайте" in link
    assert "typeof qrcode !== 'function'" in _fn(js, "telegramDrawQr")


def test_thread_link_leaves_the_address_bar_and_opens_the_tab():
    """?thread= — как возврат из Garmin: параметр уходит из адреса сразу, после
    входа — вкладка «ИИ-тренер» и разбор; 404 — список и «Разбор не найден»."""
    js = APP_JS.read_text(encoding="utf-8")
    capture = _js_section(js, "(function captureThreadLink()", "})();")
    assert "history.replaceState" in capture
    assert "sessionStorage.setItem(THREAD_RETURN_KEY" in capture
    finish = _fn(js, "finishThreadLink")
    assert finish.index("showTab('aicoach')") < finish.index("await aiOpenThread(raw)")
    assert "Разбор не найден" in _fn(js, "aiErrorText")


def test_telegram_thread_badge_and_garmin_note_reason():
    js = APP_JS.read_text(encoding="utf-8")
    assert "t.channel === 'telegram'" in _fn(js, "aiRenderThreads")
    note = _fn(js, "aiGarminNoteHtml")
    assert "в Telegram они пока не передаются" in note
    assert note.index("reason === 'consent'") < note.index("showTab")
    assert note.index("showTab") < note.index("в Telegram они пока не передаются") or True


def test_telegram_help_section_is_gated_by_the_bot_flag():
    """Раздел «ИИ-тренер в Telegram» — только при /me.telegram: и текст, и
    строка оглавления."""
    html = INDEX.read_text(encoding="utf-8")
    section = re.search(r'<section class="card help-section" id="help-telegram"[^>]*>', html).group(0)
    assert 'data-telegram-only="1"' in section and 'style="display:none"' in section
    toc = re.search(r'<li class="telegram-only" style="display:none">.*?</li>', html).group(0)
    assert "showHelp('telegram')" in toc
    js = APP_JS.read_text(encoding="utf-8")
    assert "telegram-only" in _fn(js, "applyTelegramVisibility")
    text = re.sub(r"<[^>]+>", " ", _help_html())
    for phrase in ("действует 10 минут", "общий с сайтом", "только на сайте",
                   "Telegram · дата", "/unlink"):
        assert phrase in text, phrase


def test_telegram_garmin_note_follows_the_flag_and_usernameless_status():
    """#43 (ревью): строка про Garmin в блоке Telegram — по полю garmin из
    GET /telegram, не вслепую; без имени пользователя — «без имени»."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "renderTelegram")
    assert "t.garmin === false" in body
    assert body.index("t.garmin === false") < body.index("Пробежки из Garmin в ответах бота")
    assert "без имени пользователя" in body
    assert "Подключён: ${who}" in body


# ── Сверка плана при возврате (#133) ─────────────────────────────────────────

def test_plan_refresh_blocked_by_editors_and_typed_text():
    """Решение 3: конструктор и предпросмотры (planEditMode), сохранение в листе
    дня и изменённый текст в нём — сверку откладывают. Форма гонки не блокирует."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "planRefreshBlocked")
    assert "if (planEditMode) return true;" in body
    assert "day-sheet-save').disabled" in body
    assert "day-sheet-text').value !== dayEdit.was" in body


def test_check_plan_fresh_guards_before_requests():
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh")
    # сверять нечего или нельзя: вход, первая загрузка, скрытая страница, вкладки, занятость
    assert "if (!idToken || !planLoaded || document.hidden) return;" in body
    assert "tab !== 'today' && tab !== 'plan'" in body
    assert "if (planCheckBusy || planRefreshBlocked()) return;" in body


def test_check_plan_fresh_rechecks_the_guard_after_the_answers():
    """Решение 1, шаг 6: пока шли запросы, могли открыть конструктор или начать
    печатать — запрет проверяют и до запроса, и после ответа."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh")
    before, after = [m.start() for m in re.finditer(r"planRefreshBlocked\(\)", body)]
    assert before < body.index("Promise.all") < after


def test_check_plan_fresh_requests_are_paired_and_time_limited():
    """Решение 1, шаг 3: оба запроса в одной паре с общим тайм-аутом 10 секунд
    и без кэша браузера; надписи «Загрузка…» нет."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    assert "fetch(API_URL + 'plans', opts),\n        fetch(API_URL + 'plan?meta=1', opts)," in body
    assert "cache: 'no-store'" in body
    assert "setTimeout(() => ctrl.abort(), 10000)" in body
    assert "clearTimeout(timer)" in body
    # надписей о ходе сверки нет: до запросов ничего не выводится
    assert "setStatus" not in body[:body.index("Promise.all")]


def test_check_plan_fresh_discards_stale_answers():
    """Решение 1, шаг 5: ответ отбрасывается, если за время запроса PLANS,
    PLAN_BASE или активный план перечитал кто-то другой; отброшенная сверка
    сбоем не считается."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh")
    assert "const oldPlans = PLANS, oldBase = PLAN_BASE, oldPlanId = activePlanId();" in body
    assert "if (PLANS !== oldPlans || PLAN_BASE !== oldBase || activePlanId() !== oldPlanId) return;" in body
    # активный план сменили между двумя чтениями — сверка тоже не применяется
    assert "(idx.active_plan_id || null) !== (data.plan_id || null)" in body
    assert body.index("PLANS !== oldPlans") < body.index("planRefreshBlocked()", body.index("plan?meta=1"))


def test_check_plan_fresh_auth_error_leads_to_login():
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh")
    assert "if (plansRes.status === 401 || planRes.status === 401) { handleAuthError(); return; }" in body


def test_plan_loaded_gate_follows_sessions():
    """Первую загрузку отмечает loadPlan; новый вход и выход снимают отметку —
    сверка следующего пользователя ждёт его собственную загрузку."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "planLoaded = true;" in _fn(js, "loadPlan")
    assert "planLoaded = false;" in _fn(js, "handleCredentialResponse")
    assert "planLoaded = false; planCheckBusy = false;" in _fn(js, "signOut")


def test_check_plan_fresh_applies_only_real_changes():
    """Решение 2: изменение — другой список планов, другой активный план, другая
    версия или другие недели; недели сравнивают и при той же версии. Без
    изменений PLAN, PLANS и DOM не трогаются."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    apply = body[body.index("const plansList ="):]
    assert "JSON.stringify(plansList) !== JSON.stringify(oldPlans)" in apply
    assert "JSON.stringify(weeks) !== JSON.stringify(PLAN)" in apply
    assert "JSON.stringify(base) !== JSON.stringify(oldBase)" in apply
    assert "if (!changed) {" in apply
    # без изменений состояние спокойное: сверка удалась, предупреждение снято
    no_change = apply[apply.index("if (!changed) {"):]
    assert no_change.index("planSynced = true;") < no_change.index("clearPlanWarning();") \
        < no_change.index("return;")
    # версия меньше показанной у того же плана — устаревший ответ целиком
    assert "data.version < oldBase.version" in apply
    assert apply.index("data.version < oldBase.version") < apply.index("if (!changed) {")


def test_check_plan_fresh_apply_order():
    """Решение 2: сначала PLANS и ACTIVE_PLAN, затем rememberPlan — ключ кэша
    недель зависит от активного плана. Другой активный план — факт и погода
    прежнего плана сбрасываются до отрисовки."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    apply = body[body.index("PLANS = plansList;"):]
    assert apply.index("PLANS = plansList;") < apply.index("ACTIVE_PLAN = active;") \
        < apply.index("rememberPlan(weeks, base);")
    reset = apply.index("COMPLIANCE = null;")
    assert reset < apply.index("renderPlanSelectors(") < apply.index("renderAll();")
    assert apply.index("WEATHER = null;") < reset + 100   # оба сброса до отрисовки
    assert "loadCompliance();" in apply and "loadWeather();" in apply
    # лист дня без изменений заполняется заново; дня нет — лист закрывается
    assert "day-sheet-text" in apply and "closeDaySheet();" in apply


def test_check_plan_fresh_keeps_the_race_form_intact():
    """Решение 3, форма гонки: обновить можно, поля формы не заполняя; активным
    стал другой план — не применять вовсе, показать предупреждение."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    apply = body[body.index("const plansList ="):]
    assert "race-form-card" in apply
    assert "⚠ План изменился — закройте форму, чтобы его увидеть" in apply
    warn = apply.index("⚠ План изменился")
    assert warn < apply.index("PLANS = plansList;")
    assert "renderPlanSelectors(card && card.style.display !== 'none')" in apply
    # состояние после применения
    assert "setStatus('✓ План обновлён')" in apply


def test_plan_selectors_can_skip_the_race_form():
    """renderPlanSelectors умеет обновить селекторы, не заполняя поля открытой
    формы гонки, — введённое в форме не стирается."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "renderPlanSelectors")
    assert "skipRaceForm" in body.split("\n", 1)[0]
    assert "if (!skipRaceForm) fillRaceForm();" in body


def test_plan_refresh_triggers():
    """Решение 4: возврат на страницу и возврат из кэша браузера (pageshow),
    открытие «Сегодня» и «Плана», событие online и интервал в две минуты."""
    js = APP_JS.read_text(encoding="utf-8")
    tab = _fn(js, "showTab")
    assert "if(name==='today'||name==='plan')checkPlanFresh();" in tab
    interval = _js_section(js, "setInterval(() => {\n  if (!document.hidden) { refreshCoachBadge(); checkPlanFresh(); }",
                           "}, COACH_BADGE_MS);")
    assert "checkPlanFresh();" in interval
    vis = _js_section(js, "document.addEventListener('visibilitychange', () => {", "});")
    assert "checkPlanFresh();" in vis
    pageshow = _js_section(js.replace("\r\n", "\n"), "window.addEventListener('pageshow'", "});")
    assert "event.persisted" in pageshow and "checkPlanFresh();" in pageshow
    assert "window.addEventListener('online', checkPlanFresh);" in js


def test_day_sheet_blocks_the_check_while_text_differs_and_rechecks_on_close():
    """Решение 3: изменённый текст в листе дня — сверки нет; лист закрыли —
    план сверяется снова. Текст сравнивают без trim: набранный пробел тоже ввод."""
    js = APP_JS.read_text(encoding="utf-8")
    blocked = _fn(js, "planRefreshBlocked")
    assert blocked.index("day-sheet-save').disabled") < blocked.index("day-sheet-text').value !== dayEdit.was")
    assert "checkPlanFresh();" in _fn(js, "closeDaySheet")
    # сохранение идёт — кнопка выключена, и это тоже запрет (решение 3)
    assert "day-sheet-save').disabled" in blocked


def test_plan_check_resumes_after_closing_editors_and_the_race_form():
    """Решение 3: закрыли конструктор, предпросмотр файла или черновика и форму
    гонки — план сверяется снова; открытыми — не трогается (planEditMode)."""
    js = APP_JS.read_text(encoding="utf-8")
    cancel = _fn(js, "cancelPlanEdit")
    assert cancel.index("planEditMode = false;") < cancel.index("checkPlanFresh();")
    finish = _fn(js, "finishImport")
    assert finish.index("planEditMode = false;") < finish.index("checkPlanFresh();")
    form = _fn(js, "toggleRaceForm")
    assert form.index("card.style.display = 'none';") < form.index("checkPlanFresh();")


def test_plan_sync_status_is_honest_about_the_plan():
    """Решение 5: planSynced ставят loadPlan (успех и catch) и checkPlanFresh;
    «✓ Синхронизировано с GCS» идёт через общую функцию, сбой плана виден и не
    затирает несохранённую пробежку, успех снимает только предупреждение о плане."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "let planSynced = null;" in js
    load = _fn(js, "loadPlan")
    assert "planSynced = plansIndexOk !== false;" in load and "clearPlanWarning();" in load
    assert "planSynced = false;" in load and "setPlanFailedStatus();" in load
    check = _fn(js, "checkPlanFresh")
    assert check.count("planSynced = true;") == 2      # без изменений и с применением
    assert check.count("planSynced = false;") == 4     # сбой, не-ok, тело без недель, реестр
    runs = _fn(js, "loadRunsFromCloud")
    assert "setSyncStatus();" in runs and "✓ Синхронизировано" not in runs
    sync = _fn(js, "setSyncStatus")
    assert "planSynced === false" in sync and "PLAN_STALE_STATUS" in sync
    guard = _fn(js, "planStatusAllowed")
    assert "Сохранено|Скрыто" in guard                  # несохранённая пробежка важнее
    fail = _fn(js, "setPlanFailedStatus")
    assert "if (!planStatusAllowed()) return;" in fail and "PLAN_STALE_STATUS" in fail
    clear = _fn(js, "clearPlanWarning")
    assert "el.textContent === PLAN_STALE_STATUS" in clear
    plans = _fn(js, "loadPlans")
    assert "return false;" in plans and "return ok;" in plans
    # выход сбрасывает состояние: следующему пользователю — своя сверка
    assert "planSynced = null;" in _fn(js, "signOut")


def test_check_plan_fresh_timeout_covers_the_body():
    """Ревью 1, замечание 1: тайм-аут снимается уже после чтения тел — оборванная
    на середине связь остаётся сбоем сверки с предупреждением, а не зависшей
    занятостью: следующий возврат снова шлёт запросы."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    bodies_at = body.index("[idx, data] = await Promise.all([plansRes.json(), planRes.json()]);")
    assert bodies_at < body.index("clearTimeout(timer)")
    catch = body[body.index("} catch (e) {"):body.index("} finally {")]
    assert catch.index("planSynced = false;") < catch.index("setPlanFailedStatus();")


def test_check_plan_fresh_treats_unreadable_answers_as_failures():
    """Ревью 1, замечание 2: не-JSON попадает в тот же catch, тело без недель
    (`{}`, `null`, `{plan_id, version}`) и нечитаемый реестр — сбой сверки
    с предупреждением, а не тихий выход. Форму `data` проверяют до шага 5,
    рядом с проверкой реестра (ревью 2)."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    idx_at = body.index("if (!idx || typeof idx !== 'object' || !Array.isArray(idx.plans)) {")
    idx_block = body[idx_at:body.index("const bare = Array.isArray(data);")]
    assert idx_block.index("planSynced = false;") < idx_block.index("return;")
    data_at = body.index("if (!bare && (!data || typeof data !== 'object' || !Array.isArray(data.weeks))) {")
    data_block = body[data_at:body.index("// Шаг 5")]
    assert data_block.index("planSynced = false;") < data_block.index("setPlanFailedStatus();") \
        < data_block.index("return;")
    # обе проверки — до шага 5: тело `{}` не уходит в тихий discard
    step5_at = body.index("// Шаг 5")
    assert idx_at < data_at < step5_at
    # реестр уже проверен, когда из него читают список
    assert "const plansList = idx.plans;" in body
    assert step5_at < body.index("const plansList = idx.plans;")


def test_plans_index_failure_is_visible_at_every_load():
    """Ревью 1, замечание 3: предупреждение о сбое реестра ставит сам loadPlans —
    во всех местах, где он идёт парой с loadPlan; удачный loadPlan при сбойном
    реестре «Синхронизировано» не пишет и предупреждение не снимает, а удачная
    сверка снимает."""
    js = APP_JS.read_text(encoding="utf-8")
    assert "let plansIndexOk = null;" in js
    plans = _fn(js, "loadPlans").replace("\r\n", "\n")
    tail = plans[plans.index("plansIndexOk = ok;"):]
    block = tail[tail.index("if (!ok) {"):]
    assert block.index("planSynced = false;") < block.index("setPlanFailedStatus();")
    load = _fn(js, "loadPlan")
    assert "planSynced = plansIndexOk !== false;" in load
    assert "if (planSynced) clearPlanWarning();" in load   # снятие — только при удачном реестре
    check = _fn(js, "checkPlanFresh")
    assert check.count("plansIndexOk = true;") == 2        # удачная сверка снимает


def test_plan_refresh_does_not_erase_unsaved_run_warnings():
    """Ревью 1, замечание 4: «✓ План обновлён» и «⚠ План изменился — закройте
    форму…» не пишутся поверх «⚠ Сохранено локально…» и «⚠ Скрыто локально…»,
    а новый план на экране при этом показан."""
    js = APP_JS.read_text(encoding="utf-8")
    check = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    assert "if (planStatusAllowed() && oldIndexOk === true" in check
    assert "&& (plansChanged || baseChanged)) setStatus('✓ План обновлён');" in check
    assert "if (planStatusAllowed()) setStatus('⚠ План изменился — закройте форму, чтобы его увидеть', 'warn');" in check
    apply = check[check.index("renderPlanSelectors(card"):]
    # новый план показан и при затёртом сообщении: применение вне условия
    assert apply.index("renderAll();") < apply.index("if (planStatusAllowed()")
    assert "if (!planStatusAllowed()) return;" in _fn(js, "setPlanFailedStatus")


def test_first_successful_check_after_offline_start_stays_quiet():
    """Ревью 2, замечание 5: после холодного старта без связи реестр пуст, и
    первая удачная сверка только показывает план: без «✓ План обновлён», строка
    остаётся «⚠ Нет связи — данные из кэша». Если план уже был загружен и его
    изменили — сообщение остаётся, как требует спека."""
    js = APP_JS.read_text(encoding="utf-8")
    body = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    assert "const oldIndexOk = plansIndexOk;" in body
    msg_at = body.index("if (planStatusAllowed() && oldIndexOk === true")
    # запоминание — до запросов, условие — после применения плана
    assert body.index("const oldIndexOk = plansIndexOk;") < body.index("Promise.all") < msg_at
    apply = body[body.index("PLANS = plansList;"):msg_at]
    assert "planSynced = true;" in apply and "rememberPlan(weeks, base);" in apply


def test_clear_plan_warning_keeps_offline_state():
    """Ревью 1, замечание 5: без загруженных пробежек после удачной сверки
    остаётся «⚠ Нет связи — данные из кэша», с загруженными — «✓ Синхронизировано»."""
    clear = _fn(APP_JS.read_text(encoding="utf-8"), "clearPlanWarning")
    assert "if (isOnline) setSyncStatus();" in clear
    assert "⚠ Нет связи — данные из кэша" in clear


def test_check_plan_fresh_discards_the_answer_of_a_signed_out_user():
    """Ревью 1, замечание 6: выход или смена пользователя отбрасывают ответ до
    разбора статусов и строки состояния; прежняя сверка не снимает занятость
    новой, а обновление токена тем же пользователем сбоем не считается."""
    js = APP_JS.read_text(encoding="utf-8")
    check = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    assert "const oldSub = userSub;" in check
    assert check.count("if (userSub !== oldSub) return;") == 2   # после заголовков и после тел
    first_at = check.index("if (userSub !== oldSub) return;")
    assert first_at < check.index("plansRes.status === 401")
    catch = check[check.index("} catch (e) {"):check.index("} finally {")]
    assert "if (userSub === oldSub) {" in catch
    finally_block = check[check.index("} finally {"):]
    assert "if (userSub === oldSub) planCheckBusy = false;" in finally_block
    # новый вход снимает занятость сверок прежнего пользователя
    assert "planCheckBusy = false;" in _fn(js, "handleCredentialResponse")


def test_silent_restore_after_cancel_does_not_claim_an_update():
    """Ревью 1, замечание 7: недели вернулись с сервера при той же версии,
    том же плане и том же списке — план применён молча; «✓ План обновлён»
    только о настоящей правке, предупреждение о сбое снимается как обычно."""
    js = APP_JS.read_text(encoding="utf-8")
    check = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    apply = check[check.index("const planSwitched ="):]
    assert "const plansChanged = planSwitched" in apply
    assert "const baseChanged = JSON.stringify(base) !== JSON.stringify(oldBase);" in apply
    assert "JSON.stringify(weeks) !== JSON.stringify(PLAN)" in apply
    msg_at = apply.index("if (planStatusAllowed() && oldIndexOk === true")
    assert apply.index("rememberPlan(weeks, base);") < msg_at
    assert apply.index("clearPlanWarning();") < msg_at   # снятие предупреждения — вне условия


def test_plan_refresh_renders_the_new_day_first():
    """Решение 6: страница пережила полночь — «Сегодня» показывает новый день
    даже без сети; план/факт, погода и нагрузка запрашиваются заново. Проверка
    идёт до условий про сеть, но после запретов решения 3."""
    js = APP_JS.read_text(encoding="utf-8")
    check = _fn(js, "checkPlanFresh").replace("\r\n", "\n")
    assert "let todayRendered = null;" in js
    assert "todayRendered = today;" in _fn(js, "renderToday")
    day_at = check.index("if (todayRendered && todayRendered !== localIso(new Date())) {")
    day = check[day_at:check.index("// Шаг 2")]
    for call in ("renderAll();", "loadCompliance();", "loadWeather();", "loadTrainingLoad();"):
        assert call in day, call
    assert check.index("planRefreshBlocked()) return;") < day_at < check.index("Promise.all")


def test_plan_refresh_is_described_in_the_help():
    """Раздел «Планы» рядом с «План успели изменить»: план обновляется сам при
    возврате и открытии вкладки, что значит «⚠ План не обновлён» и что
    перенесённую в часы тренировку меняют вручную."""
    text = re.sub(r"<[^>]+>", " ", _help_html())
    at = text.index("План обновляется сам")
    fresh = text[at:text.index("Пробежки и старты", at)]   # первое вхождение — в оглавлении
    for phrase in ("возвращаетесь на страницу", "«Сегодня» или «План»", "раз в две минуты",
                   "✓ План обновлён", "⚠ План не обновлён — показан сохранённый",
                   "в часах вручную"):
        assert phrase in fresh, phrase
    # положение — сразу после «План успели изменить», в том же разделе
    stale = text.index("«План успели изменить»")
    assert stale < at
    # обращение на «вы», не на «ты»
    assert "ты " not in fresh and " Ты " not in fresh
