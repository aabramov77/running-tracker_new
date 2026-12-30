const PROD_API_URL = 'https://runs-api-463368957110.europe-west1.run.app/';
const DEV_API_URL  = 'https://runs-api-dev-463368957110.europe-west1.run.app/';

const IS_PROD = (window.location.hostname === 'aabramov77.github.io');
const API_URL = IS_PROD ? PROD_API_URL : DEV_API_URL;

if (!IS_PROD) {
  // DEV-бейдж в углу, чтобы случайно не путать с prod
  const badge = document.createElement('span');
  badge.textContent = 'DEV';
  badge.className = 'dev-badge';
  badge.style.cssText = 'position:fixed;top:8px;left:8px;background:var(--c-warn);color:white;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:500;z-index:300;font-family:DM Mono,monospace';
  document.addEventListener('DOMContentLoaded', () => document.body.appendChild(badge));
}

let PLAN = null;
// Версия недель в PLAN: { plan_id, version }. Уходит на сервер вместе с правкой,
// и тот отклоняет запись, если план с тех пор изменился (#51). null — версия
// неизвестна (бэкенд до #51): запись идёт без сверки.
let PLAN_BASE = null;
let planEditMode = false;
let idToken = localStorage.getItem('g_id_token') || null;
let currentRole = null;
let currentUser = {};
let currentIsCoach = false; // #44: назначен ли пользователь тренером
let myCoach = null;         // #44: выбранный тренер {sub, name} или null
let myCoachPlanEdit = true; // #60: разрешено ли тренеру править планы
let PLANS = [];             // все планы пользователя (#25)
let ACTIVE_PLAN = null;     // активный план — от него зависят заголовок, метрики, LLM
let runScope = 'plan';      // 'plan' — пробежки активного плана, 'none' — без плана (#71), 'all' — все
let LOAD = null;            // #66: нагрузка по темпу и пульсу — ответ GET /load

// Payload JWT — только для namespace кэша и выбора стартового экрана (не для
// безопасности; сервер сам проверяет подпись). Декодируем без верификации.
function jwtPayload(token) {
  try {
    const p = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    return JSON.parse(decodeURIComponent(escape(atob(p))));
  } catch (e) { return null; }
}
function jwtSub(token) {
  const payload = jwtPayload(token);
  return (payload && payload.sub) || null;
}
// Токен ещё не истёк, с запасом на расхождение часов (#65). Решает только,
// показать ли вошедшему заставку вместо стартовой страницы: доступ — за сервером.
function tokenFresh(token) {
  const payload = jwtPayload(token);
  return !!(payload && payload.exp && payload.exp * 1000 > Date.now() + 60 * 1000);
}
let userSub = idToken ? jwtSub(idToken) : null;
// Ключ кэша с namespace по пользователю (на общем браузере данные не смешиваются)
function ck(base) { return userSub ? `${base}__${userSub}` : base; }

function authHeaders(extra = {}) {
  return idToken ? { ...extra, 'Authorization': `Bearer ${idToken}` } : extra;
}

// ── Вход (#65): стартовая страница и Google Identity Services ──
// client_id тот же, что config.CLIENT_ID: бэкенд принимает токены только для него
const GOOGLE_CLIENT_ID = '463368957110-f1649h2mjd1hbkj5307jllcv3e0hslbc.apps.googleusercontent.com';
// «На этом устройстве уже входили». Только таким One Tap предлагает вход сам —
// новый посетитель сначала видит стартовую страницу. Выход флаг снимает.
const SIGNED_IN_BEFORE_KEY = 'rt_signed_in_before';
// Кнопки Google на стартовой странице: в панели — компактная, в hero и внизу —
// крупная. Ключ — значение data-gsi-button в index.html.
const GSI_BUTTONS = {
  compact: { type: 'standard', theme: 'outline', size: 'medium', shape: 'pill', text: 'signin' },
  large:   { type: 'standard', theme: 'outline', size: 'large', shape: 'pill', text: 'signin_with', width: 300 },
};
// Повторный вход сразу после свежего токена значит, что токен не истёк, а
// что-то другое (сеть, сервер). One Tap тогда не предлагаем — иначе вход по
// кругу; остаются кнопки.
const ONE_TAP_PAUSE_MS = 5 * 60 * 1000;
let gsiReady = false;
let lastCredentialAt = 0;

function initGoogleAuth() {
  if (gsiReady || !(window.google && google.accounts && google.accounts.id)) return;
  gsiReady = true;
  google.accounts.id.initialize({
    client_id: GOOGLE_CLIENT_ID,
    callback: handleCredentialResponse,
    auto_select: true,
    use_fedcm_for_prompt: true,
  });
  document.querySelectorAll('[data-gsi-button]').forEach(el =>
    google.accounts.id.renderButton(el, { ...GSI_BUTTONS[el.dataset.gsiButton], locale: 'ru' }));
  if (document.getElementById('landing').classList.contains('active')) offerOneTap();
}
// Скрипт GIS async: может загрузиться и до app.js, и после. Отсюда — второй
// случай, первый закрывает вызов initGoogleAuth() при запуске.
window.onGoogleLibraryLoad = initGoogleAuth;

function offerOneTap() {
  if (!gsiReady || !localStorage.getItem(SIGNED_IN_BEFORE_KEY)) return;
  if (Date.now() - lastCredentialAt < ONE_TAP_PAUSE_MS) return;
  google.accounts.id.prompt();
}

// ── Экраны доступа ──
const ACCESS_SCREENS = ['landing', 'splash-screen', 'terms-screen', 'pending-screen', 'rejected-screen'];
function hideAccessScreens() {
  ACCESS_SCREENS.forEach(id => document.getElementById(id).classList.remove('active'));
  document.body.classList.remove('landing-mode');
}
function showAccessScreen(id) {
  hideAccessScreens();
  document.getElementById(id).classList.add('active');
  document.getElementById('signout-btn').style.display = 'none';
}
// Стартовая страница вместо приложения: новому посетителю, после выхода и
// когда сессия истекла. Вернувшемуся One Tap предлагает войти сразу.
function showLanding() {
  const shown = document.getElementById('landing').classList.contains('active');
  showAccessScreen('landing');
  document.body.classList.add('landing-mode');
  if (shown) return;            // параллельные 401 — один показ и один One Tap
  window.scrollTo(0, 0);
  offerOneTap();
}

function applyRole(role) {
  const isAdmin = role === 'admin';
  // Пункт есть и в меню десктопа, и в «Ещё» на телефоне (#48) — оба по data-gate
  const gate = (name, on) => document.querySelectorAll(`[data-gate="${name}"]`)
    .forEach(el => { el.style.display = on ? '' : 'none'; });
  gate('admin', isAdmin);
  // #44: вкладка «Тренер» нужна и тренеру, и спортсмену, у которого тренер есть
  gate('coach', currentIsCoach || myCoach);
  // #64: подраздел справки «Для тренера» — только тому, кто сам тренер
  gate('coach-self', currentIsCoach);
  document.getElementById('more-user').textContent = currentUser.name || currentUser.email || '';
  document.getElementById('llm-settings-card').style.display = isAdmin ? '' : 'none';
  document.getElementById('llm-settings-note').style.display = isAdmin ? 'none' : '';
}

// Проверяем статус через /me и решаем что показать
async function checkAccessAndInit() {
  try {
    const res = await fetch(API_URL + 'me', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const me = await res.json();
    // #111: без принятия текущей редакции соглашения — только экран принятия
    const terms = me.terms || {};
    if (terms.current && terms.accepted !== terms.current) {
      showTermsScreen(terms.current);
      return;
    }
    if (me.status === 'approved') {
      currentRole = me.role;
      currentUser = { name: me.name, email: me.email };
      currentIsCoach = !!me.is_coach;
      myCoach = me.coach || null;
      garminAvailable = !!me.garmin;     // #107: блок Garmin в профиле
      telegramAvailable = !!me.telegram;   // #43: блок Telegram и раздел справки
      applyGarminVisibility();
      applyTelegramVisibility();
      hideAccessScreens();
      document.getElementById('signout-btn').style.display = 'inline-flex';
      applyRole(me.role);
      refreshCoachBadge();
      initApp();
      finishGarminReturn();              // #107: вернулись со страницы согласия Garmin
      finishThreadLink();                // #43: пришли по ссылке на разбор из бота
    } else if (me.status === 'pending') {
      showAccessScreen('pending-screen');
    } else {
      showAccessScreen('rejected-screen');
    }
  } catch (e) {
    handleAuthError();
  }
}

// ── Пользовательское соглашение (#111) ──
let termsRevision = null;   // редакция, которую предлагаем принять
let termsBusy = false;

function showTermsScreen(revision) {
  // Повторный 403 от фонового запроса не сбрасывает уже поставленную отметку
  if (termsRevision === revision &&
      document.getElementById('terms-screen').classList.contains('active')) return;
  termsRevision = revision;
  document.getElementById('terms-agree').checked = false;
  document.getElementById('terms-error').style.display = 'none';
  termsAgreeChanged();
  showAccessScreen('terms-screen');
}

function termsAgreeChanged() {
  document.getElementById('terms-accept-btn').disabled =
    termsBusy || !document.getElementById('terms-agree').checked;
}

function termsError(text) {
  const el = document.getElementById('terms-error');
  el.textContent = text;
  el.style.display = '';
}

async function acceptTerms() {
  if (termsBusy || !document.getElementById('terms-agree').checked) return;
  termsBusy = true;
  termsAgreeChanged();
  try {
    const res = await fetch(API_URL + 'terms/accept', {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ revision: termsRevision }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (res.status === 409) {
      // Пока экран был открыт, вышла новая редакция — предлагаем её
      const body = await res.json().catch(() => ({}));
      termsRevision = null;
      showTermsScreen(body.terms_revision);
      termsError('Соглашение обновилось — прочитайте новую редакцию и примите её.');
      return;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    termsRevision = null;
    showAccessScreen('splash-screen');
    checkAccessAndInit();
  } catch (e) {
    termsError('Не удалось сохранить принятие. Попробуйте ещё раз.');
  } finally {
    termsBusy = false;
    termsAgreeChanged();
  }
}

// Новая редакция соглашения во время работы: любой запрос к API получит
// 403 terms_not_accepted. Общего помощника запросов нет, поэтому ответ
// перехватывает обёртка над fetch и показывает экран принятия; вызывающему
// ответ отдаётся как есть (design, решение 5).
const rawFetch = window.fetch.bind(window);
window.fetch = async function (input, init) {
  const res = await rawFetch(input, init);
  const url = typeof input === 'string' ? input : (input && input.url) || '';
  if (res.status === 403 && idToken && url.startsWith(API_URL)) {
    res.clone().json()
      .then(body => { if (body && body.error === 'terms_not_accepted') showTermsScreen(body.terms_revision); })
      .catch(() => {});
  }
  return res;
};

function handleCredentialResponse(response) {
  idToken = response.credential;
  userSub = jwtSub(idToken);
  planLoaded = false;             // #133: новый вход — свере план его первая загрузка
  planSynced = null;
  plansIndexOk = null;
  planCheckBusy = false;          // сверка прежнего пользователя занятость не держит
  lastCredentialAt = Date.now();
  localStorage.setItem('g_id_token', idToken);
  localStorage.setItem(SIGNED_IN_BEFORE_KEY, '1');
  showAccessScreen('splash-screen');   // #65: не стартовая страница, пока идёт /me
  checkAccessAndInit();
}

function signOut() {
  idToken = null; userSub = null; currentRole = null;
  planLoaded = false; planCheckBusy = false; planSynced = null; plansIndexOk = null;   // #133: сверка — следующему пользователю заново
  termsRevision = null;         // #111: экран принятия — следующему заново
  aiReset();                  // #46: разборы прежнего пользователя — не следующему
  LOAD = null;                // #66: и его нагрузка тоже
  endRunEdit(); endRaceEdit();  // #76: и его незаконченная правка
  resetHidden();                //       и его скрытые записи
  profileReset();               // #87: и открытый блок профиля с введённым
  garminAvailable = false; GARMIN = null;   // #107: и его подключение Garmin
  applyGarminVisibility();
  telegramAvailable = false; TELEGRAM = null;   // #43: и привязка Telegram
  applyTelegramVisibility();
  localStorage.removeItem('g_id_token');
  localStorage.removeItem(SIGNED_IN_BEFORE_KEY);   // #65: вышел сам — One Tap не навязываем
  if (window.google) google.accounts.id.disableAutoSelect();
  showLanding();
}

function handleAuthError() {
  idToken = null; currentRole = null;
  profileReset();   // #87: войти может другой — введённое в профиль ему не достаётся
  localStorage.removeItem('g_id_token');
  showLanding();
}

let runs = JSON.parse(localStorage.getItem(ck('running_tracker_runs')) || '[]');
let races = JSON.parse(localStorage.getItem(ck('running_tracker_races')) || '[]');
let isOnline = false;

// ── Планы (#25): реестр, активный план, данные гонки ──
function planWeeks() { return (PLAN && PLAN.length) ? PLAN.length : 13; }

// Дата из 'YYYY-MM-DD' в ЛОКАЛЬНОЙ полуночи. new Date('2026-05-10') разбирает
// строку как UTC, а new Date() — локальное время; их разность уезжала на
// смещение часового пояса и на границе недели давала лишнюю неделю (#40).
function localDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
  return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null;
}
// Дата как 'YYYY-MM-DD' в местном времени — в том же виде, в каком бэкенд
// отдаёт даты дней плана. toISOString() считает в UTC и ночью уезжает на сутки.
function localIso(d) {
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
// Карточка, по которой читается год подписей (#96). В предпросмотре импорта и
// черновика ИИ (#69) недели — чужие: гонка из файла, а без неё — даты
// активного плана, куда импорт можно сохранить; создаётся план сейчас.
function datingCard() {
  if (_planBackup === null) return ACTIVE_PLAN || {};
  const race = _importedRace || {};
  return { plan_start: race.plan_start || ACTIVE_PLAN?.plan_start,
           race_date: race.race_date || ACTIVE_PLAN?.race_date,
           created_at: localIso(new Date()) };
}
// Начало плана, от которого читается год подписей «ДД.ММ», — зеркало
// dating_start в compliance.py (#96): «Старт плана», иначе подпись первой
// строки с годом по дате гонки минус недели плана, а без неё — по дате
// создания плана. null — подсказать нечем.
function datingStart(card, weeks) {
  const explicit = localDate(card.plan_start);
  if (explicit) return explicit;
  const first = weeks && weeks.length ? (weeks[0] || {}).start : null;
  const race = localDate(card.race_date);
  const hint = race ? addDays(race, -7 * (weeks.length - 1)) : localDate(card.created_at);
  return first && hint ? labelToDate(first, hint) : null;
}
function planStartDate() {
  return datingStart(datingCard(), PLAN || []) || localDate('2026-05-10');
}
// Подпись недели «11.05» / «11.05.2026» / «2026-05-11» → Date. Год у первого
// формата отсутствует — берём ближайший к hint, ожидаемой дате строки: план
// через Новый год не разъезжается. Какой hint у какой строки — weekStarts.
function labelToDate(label, hint) {
  const iso = localDate(label);
  if (iso) return iso;
  const m = /^\s*(\d{1,2})[.\-/](\d{1,2})(?:[.\-/](\d{2,4}))?\s*$/.exec(label || '');
  if (!m) return null;
  const day = +m[1], month = +m[2] - 1;
  if (m[3]) { const y = +m[3]; return new Date(y < 100 ? y + 2000 : y, month, day); }
  const base = hint || localDate('2026-05-10');
  return [-1, 0, 1]
    .map(s => new Date(base.getFullYear() + s, month, day))
    .sort((a, b) => Math.abs(a - base) - Math.abs(b - base))[0];
}
// День, с которого начинается план. Приоритет — подпись первой строки: её
// человек заполняет по календарю, тогда как plan_start мог остаться с прежних
// времён и указывать на другой день (#40). К понедельнику ничего не
// притягивается: планы размечают и пн→вс, и вс→сб.
function planAnchor() {
  const start = planStartDate();
  const labelled = PLAN && PLAN.length ? labelToDate(PLAN[0].start, start) : null;
  return labelled || start;
}
// Первые дни строк — из их собственных подписей, чтобы подпись и расчёт не
// разъезжались. Без подписи отсчитываем по семь дней от начала плана. Год
// подписи «ДД.ММ» — ближайший к ожидаемой дате (#96): у первой подписанной
// строки — по началу плана, у следующих — по предыдущей подписанной плюс
// неделя на каждую строку между ними. Зеркало week_windows в compliance.py.
function weekStarts() {
  const anchor = planAnchor();
  let prev = null;          // [индекс, дата] последней подписанной строки
  return (PLAN || []).map((row, i) => {
    const hint = prev ? addDays(prev[1], 7 * (i - prev[0])) : addDays(anchor, 7 * i);
    const labelled = labelToDate((row || {}).start, hint);
    if (labelled) prev = [i, labelled];
    return labelled || addDays(anchor, 7 * i);
  });
}
function addDays(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }
// Окна строк плана: [[первый день, последний], …] — зеркало week_windows из
// compliance.py. Обычно это семь дней; короче, если строка сама подписана
// короче («04.10–04.10») или в эти семь дней уже начинается другая строка.
// Иначе день принадлежал бы двум строкам сразу.
//   naive — окна по одним подписям, без обрезки по соседним строкам.
function weekWindows(naive) {
  const starts = weekStarts();
  return starts.map((s, i) => {
    let e = addDays(s, 6);
    const labelled = labelToDate(PLAN[i].end, s);
    if (labelled && labelled >= s && labelled < e) e = labelled;
    if (!naive) starts.forEach(o => { if (o > s && o <= e) e = addDays(o, -1); });
    return [s, e];
  });
}
function ddmm(d) {
  return `${String(d.getDate()).padStart(2, '0')}.${String(d.getMonth() + 1).padStart(2, '0')}`;
}
// Что в датах недель помешает сопоставить план с фактом: пересекающиеся
// строки и тренировки в днях, которые в даты своей строки не попадают.
function planDateWarnings() {
  if (!PLAN || !PLAN.length || !planIsDated()) return [];
  const natural = weekWindows(true), wins = weekWindows();
  const label = Object.fromEntries(PLAN_DAYS);
  const out = [];
  natural.forEach(([s, e], i) => {
    const same = natural.findIndex(([o], j) => j > i && +o === +s);
    if (same >= 0)
      out.push(`Недели ${i + 1} и ${same + 1} начинаются в один день (${ddmm(s)}) — пробежки попадут в обе`);
    const next = natural.findIndex(([o]) => o > s && o <= e);
    if (next >= 0)
      out.push(`Недели ${i + 1} и ${next + 1} пересекаются по датам — неделя ${i + 1} считается по ${ddmm(wins[i][1])}`);
    // Колонка дня → дата: как day_date на бэкенде (getDay: вс = 0, колонки с пн)
    const outside = PLAN_DAYS.map(([f]) => f).filter((f, k) =>
      String(PLAN[i][f] || '').trim() &&
      addDays(s, (k - (s.getDay() + 6) % 7 + 7) % 7) > wins[i][1]);
    if (outside.length)
      out.push(`Неделя ${i + 1}: ${outside.map(f => label[f]).join(', ')} — вне дат недели, в план/факт не попадут`);
  });
  return out;
}
// Привязан ли план к календарю: подписью первой недели или plan_start. Без
// этого недели отсчитываются от даты по умолчанию — то есть наугад.
function planIsDated() {
  const labelled = PLAN && PLAN.length ? labelToDate(PLAN[0].start, planStartDate()) : null;
  return !!(labelled || localDate(ACTIVE_PLAN?.plan_start));
}
function activePlanId() { return ACTIVE_PLAN ? ACTIVE_PLAN.id : null; }
// Кэш недель — свой у каждого плана, иначе планы затирали бы друг друга
function planCacheKey() { return ck('running_tracker_plan') + '__' + (activePlanId() || 'none'); }
/** Недели с сервера и их версия — в память и в кэш, всегда вместе: иначе
 *  недели из кэша ушли бы на запись без сверки или с чужой версией. */
function rememberPlan(weeks, base) {
  PLAN = weeks;
  PLAN_BASE = base;
  localStorage.setItem(planCacheKey(), JSON.stringify(weeks));
  localStorage.setItem(planCacheKey() + '__base', JSON.stringify(base));
}
function livePlans() { return PLANS.filter(p => !p.archived); }
function planLabel(p) {
  return p.race_name || (p.race_date ? `Забег ${p.race_date}` : 'Без названия');
}

function applyProfileToHeader() {
  const race = ACTIVE_PLAN || {};
  document.getElementById('app-title').textContent =
    race.race_name || (race.race_date ? `Забег ${race.race_date}` : 'Running Tracker');
  const bits = [];
  if (race.target_time) bits.push(`Цель: ${race.target_time}`);
  if (PLAN && PLAN.length) bits.push(`план ${PLAN.length} недель`);
  if (currentUser.name || currentUser.email) bits.push(currentUser.name || currentUser.email);
  document.getElementById('header-subtitle').textContent = bits.join(' · ');
}

// Селектор планов над таблицей + выпадающий список в форме пробежки.
// skipRaceForm — обновить селекторы, не трогая поля открытой формы гонки (#133):
// введённое в них не стирается.
function renderPlanSelectors(skipRaceForm) {
  const list = livePlans();
  const sel = document.getElementById('plan-select');
  if (sel) {
    // План, который создал тренер (#60) или ИИ-тренер (#69), подписан —
    // спортсмен видит, откуда он.
    const from = p => p.created_by_role === 'coach' ? ' · от тренера'
                    : p.created_by_role === 'ai' ? ' · от ИИ' : '';
    sel.innerHTML = list.map(p =>
      `<option value="${escapeHtml(p.id)}"${p.id === activePlanId() ? ' selected' : ''}>${escapeHtml(planLabel(p))}${from(p)}</option>`
    ).join('');
    sel.style.display = list.length ? '' : 'none';
  }
  renderRunPlanSelect();
  if (!skipRaceForm) fillRaceForm();
  renderPlanHead();
}

// Список «План» в форме пробежки (#71). auto и none — значения только формы:
// auto — запрос без ключа plan_id (новую пробежку сервер привяжет по дате),
// none — plan_id: null. При правке «Авто» нет: выбран план пробежки, а её
// архивный (или ещё не загруженный) план добавлен в список — иначе правка
// заметки отвязала бы пробежку. selected — что выбрать; без него остаётся
// прежний выбор, если такой пункт ещё есть.
function renderRunPlanSelect(selected) {
  const sel = document.getElementById('f-plan');
  if (!sel) return;
  const want = selected !== undefined ? selected : sel.value;
  const opts = runEdit ? [] : [['auto', 'Авто (по дате)']];
  opts.push(['none', 'Без плана']);
  livePlans().forEach(p => opts.push([p.id, planLabel(p)]));
  const own = runEdit && runEdit.plan_id;
  if (own && !opts.some(([v]) => v === own)) {
    const plan = PLANS.find(p => p.id === own);
    opts.push([own, plan ? `${planLabel(plan)}${plan.archived ? ' (архив)' : ''}` : 'План пробежки']);
  }
  sel.innerHTML = opts.map(([v, label]) =>
    `<option value="${escapeHtml(v)}">${escapeHtml(label)}</option>`).join('');
  sel.value = opts.some(([v]) => v === want) ? want : (runEdit ? (own || 'none') : 'auto');
}

// Поля карточки гонки. Форм две — своя (p-*) и у тренера (cp-*, #60), — поля
// у них одни и те же, отличается только префикс id.
function fillRaceFields(prefix, race) {
  const set = (id, v) => { const el = document.getElementById(`${prefix}-${id}`); if (el) el.value = v || ''; };
  set('race-name', race?.race_name);
  set('race-date', race?.race_date);
  set('target-time', race?.target_time);
  set('plan-start', race?.plan_start);
}

function readRaceFields(prefix) {
  const val = id => document.getElementById(`${prefix}-${id}`).value;
  return { race_name: val('race-name').trim(), race_date: val('race-date'),
           target_time: val('target-time').trim(), plan_start: val('plan-start') };
}

function fillRaceForm() { fillRaceFields('p', ACTIVE_PLAN); }

async function loadPlans() {
  let ok = false;
  try {
    const res = await fetch(API_URL + 'plans', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return false; }
    if (res.ok) {
      const idx = await res.json();
      PLANS = idx.plans || [];
      ACTIVE_PLAN = PLANS.find(p => p.id === idx.active_plan_id) || null;
      ok = true;
    }
  } catch (e) {}
  plansIndexOk = ok;
  if (!ok) {
    // Сбой реестра виден во всех местах, где loadPlans и loadPlan идут парой:
    // без реестра активный план мог устареть (ревью 1, замечание 3).
    planSynced = false;
    setPlanFailedStatus();
  }
  renderPlanSelectors();
  applyProfileToHeader();
  renderMetrics();
  return ok;    // #133: неудача видна вызывающему
}

async function switchPlan(planId) {
  if (!planId || planId === activePlanId()) return;
  try {
    const res = await fetch(API_URL + 'plans/active', {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ plan_id: planId }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw await apiError(res);     // в том числе plans_busy (#60)
    cancelPlanEdit();
    COMPLIANCE = null;      // факт прежнего плана к новому не относится
    WEATHER = null;         // и советы к его дням (#72)
    await loadPlans();
    await loadPlan();       // недели нового активного плана
    renderAll();
  } catch (e) { alert('Не удалось переключить план: ' + e.message); }
}

// Форма гонки работает в двух режимах: создание нового плана и правка текущего
let planFormMode = 'edit';

function openPlanForm(mode) {
  planFormMode = mode;
  const card = document.getElementById('race-form-card');
  if (!card) return;
  card.style.display = '';
  document.getElementById('race-form-title').textContent =
    mode === 'create' ? 'Новый план' : 'Цель и даты плана';
  document.getElementById('race-save-btn').textContent =
    mode === 'create' ? 'Создать план' : 'Сохранить';
  if (mode === 'create') {
    fillRaceFields('p', null);
    document.getElementById('p-race-name').focus();
  } else {
    fillRaceForm();
  }
}

function createNewPlan() { openPlanForm('create'); }

function toggleRaceForm(show) {
  const card = document.getElementById('race-form-card');
  if (!card) return;
  const visible = show !== undefined ? show : card.style.display === 'none';
  if (visible) openPlanForm('edit');
  else {
    card.style.display = 'none';
    checkPlanFresh();   // #133: форма закрыта — введённого больше нет, сверяем
  }
}

async function saveRaceMeta() {
  const body = readRaceFields('p');
  const flash = (text, ok) => flashMsg(document.getElementById('race-meta-msg'), text, ok, ok ? 2000 : 4000);

  const creating = planFormMode === 'create';
  if (creating && !body.race_name) { flash('⚠ Введите название гонки', false); return; }
  if (!creating && !activePlanId()) { flash('⚠ Сначала создайте план', false); return; }

  const url = creating ? API_URL + 'plans' : `${API_URL}plans/${activePlanId()}/meta`;
  try {
    const res = await fetch(url, {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw await apiError(res);
    if (creating) cancelPlanEdit();
    await loadPlans();
    if (creating) await loadPlan();   // у нового плана недель нет → пустое состояние
    renderAll();
    if (creating) openPlanForm('edit');
    flash(creating ? '✓ План создан' : '✓ Сохранено', true);
  } catch (e) {
    flash('⚠ ' + e.message, false);
  }
}

async function archiveCurrentPlan() {
  const id = activePlanId();
  if (!id) return;
  if (!confirm(`Архивировать план «${planLabel(ACTIVE_PLAN)}»? Данные сохранятся, план пропадёт из списка.`)) return;
  try {
    const res = await fetch(`${API_URL}plans/${id}/archive`, {
      method: 'POST', headers: authHeaders(),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw await apiError(res);     // в том числе plans_busy (#60)
    cancelPlanEdit();
    toggleRaceForm(false);
    await loadPlans();
    await loadPlan();
    renderAll();
  } catch (e) { alert('Не удалось архивировать: ' + e.message); }
}

// ── Шапка карточки плана (#94) ──
// Название активного плана — переключатель (при одном плане просто
// заголовок), строка «Старт … · цель … · составлен …», показатели плана.
const PLAN_AUTHOR_TEXT = { coach: 'составлен тренером', ai: 'составлен с ИИ-тренером' };

function renderPlanHead() {
  const list = livePlans();
  const plan = ACTIVE_PLAN;
  const sel = document.getElementById('plan-select');
  const title = document.getElementById('plan-title');
  sel.style.display = list.length > 1 ? '' : 'none';
  title.style.display = list.length === 1 ? '' : 'none';
  title.textContent = list.length === 1 ? planLabel(list[0]) : '';
  const bits = [];
  const race = plan ? localDate(plan.race_date) : null;
  if (race) bits.push(`Старт ${race.getDate()} ${MONTHS_GEN[race.getMonth()]} ${race.getFullYear()}`);
  if (plan?.target_time) bits.push(`цель ${plan.target_time}`);
  if (plan && PLAN_AUTHOR_TEXT[plan.created_by_role]) bits.push(PLAN_AUTHOR_TEXT[plan.created_by_role]);
  document.getElementById('plan-subtitle').textContent = bits.join(' · ');
  document.getElementById('plan-menu-wrap').style.display = plan ? '' : 'none';
  if (!plan) togglePlanMenu(false);
  document.getElementById('plan-stats').innerHTML = planStatsHtml();
}

// Показатели плана. Показатель без данных не показывается: неделя и объём —
// только у датированного плана, «Выполнение» — по неделям с точным планом.
function planStatsHtml() {
  const chips = [];
  const chip = (label, value) =>
    chips.push(`<span class="plan-stat">${label} <b>${value}</b></span>`);
  const race = ACTIVE_PLAN ? localDate(ACTIVE_PLAN.race_date) : null;
  if (race) {
    const today = localDate(localIso(new Date()));
    const days = Math.round((race - today) / 86400000);
    if (days > 0) chip('До старта', `${days} ${ruPlural(days, 'день', 'дня', 'дней')}`);
    else if (days === 0) chips.push('<span class="plan-stat"><b>Старт сегодня</b></span>');
  }
  const weeks = compliantWeeks();
  if (weeks && PLAN?.length) {
    const cw = Math.max(0, Math.min(PLAN.length - 1, getCurrentWeek()));
    chip('Неделя', `${cw + 1} из ${PLAN.length}`);
    const now = weeks[cw];
    if (now) {
      const planned = plannedKmLabel(now);
      chip('Эта неделя', `${km1(now.actual_km)}${planned ? ` из ${planned}` : ''} км`);
    }
    const s = pastWeeksSummary(weeks.slice(0, cw));
    if (s.pct !== null) chip('Выполнение', `${s.pct}%`);
  }
  return chips.join('');
}

// ── Меню «⋯» (#94): редкие действия с планом ──
function togglePlanMenu(open) {
  const menu = document.getElementById('plan-menu');
  const btn = document.getElementById('plan-menu-btn');
  const show = open !== undefined ? open : menu.hidden;
  menu.hidden = !show;
  btn.setAttribute('aria-expanded', show ? 'true' : 'false');
  if (show) {
    const first = [...menu.querySelectorAll('[role="menuitem"]')].find(el => el.offsetParent !== null);
    if (first) first.focus();
  }
}

// Escape закрывает меню и возвращает фокус на «⋯»
function planMenuKey(event) {
  if (event.key !== 'Escape' || document.getElementById('plan-menu').hidden) return;
  event.preventDefault();
  togglePlanMenu(false);
  document.getElementById('plan-menu-btn').focus();
}

// Нажатие вне меню закрывает его
document.addEventListener('click', event => {
  const menu = document.getElementById('plan-menu');
  if (menu && !menu.hidden && !event.target.closest('#plan-menu-wrap')) togglePlanMenu(false);
});

function planMenuGo(action) {
  togglePlanMenu(false);
  if (action === 'dates') openPlanDates();
  else if (action === 'edit') enterPlanEditMode();
  else if (action === 'history') showOwnPlanHistory();
  else if (action === 'import') pickPlanFile(false);
  else if (action === 'export') openExportDialog();
  else if (action === 'archive') archiveCurrentPlan();
}

// «Цель и даты плана»; из подсказки о плане без дат — сразу к старту плана
function openPlanDates(focusStart = false) {
  openPlanForm('edit');
  const card = document.getElementById('race-form-card');
  card.scrollIntoView({ block: 'nearest' });
  document.getElementById(focusStart ? 'p-plan-start' : 'p-race-name').focus();
}

// Выбор файла открываем прямо из обработчика нажатия: вне жеста
// пользователя браузер окно выбора не покажет.
function pickPlanFile(asNew) {
  planImportAsNew = asNew;
  document.getElementById('plan-import-file').click();
}

// ── «Новый план» (#94): три пути с пояснениями ──
// Те же пути — в пустом состоянии вкладки, когда планов нет.
function newPlanPathsHtml() {
  return `
    <button class="path-btn" onclick="newPlanPath('ai')">
      <span class="path-name">С ИИ-тренером <span class="path-rec">рекомендуем</span></span>
      <span class="path-hint">Тренер расспросит о цели, днях и ограничениях, предложит каркас и распишет недели. План создаётся только по вашему действию.</span>
    </button>
    <button class="path-btn desktop-only" onclick="newPlanPath('file')">
      <span class="path-name">Из файла</span>
      <span class="path-hint">CSV или JSON, например таблица из Excel. Перед сохранением — предпросмотр.</span>
    </button>
    <button class="path-btn" onclick="newPlanPath('manual')">
      <span class="path-name">Вручную</span>
      <span class="path-hint">Название, дата старта и цель. Недели — в конструкторе на компьютере.</span>
    </button>`;
}

function openNewPlanDialog() {
  togglePlanMenu(false);
  document.getElementById('new-plan-paths').innerHTML = newPlanPathsHtml();
  document.getElementById('new-plan-sheet').classList.add('active');
  document.querySelector('#new-plan-paths .path-btn').focus();
}

function closeNewPlanDialog(event) {
  if (event && event.target !== document.getElementById('new-plan-sheet')) return;
  document.getElementById('new-plan-sheet').classList.remove('active');
}

function newPlanPath(path) {
  closeNewPlanDialog();
  if (path === 'ai') aiPlanBuilder();
  else if (path === 'file') pickPlanFile(true);
  else if (path === 'manual') createNewPlan();
}

// ── «Скачать план…» (#94): формат выбирается в окне ──
function openExportDialog() {
  document.getElementById('export-sheet').classList.add('active');
  document.querySelector('#export-sheet .path-btn').focus();
}

function closeExportDialog(event) {
  if (event && event.target !== document.getElementById('export-sheet')) return;
  document.getElementById('export-sheet').classList.remove('active');
}

function exportChoice(kind) {
  closeExportDialog();
  if (kind === 'csv') exportPlanCSV();
  else if (kind === 'json') exportPlanJSON();
  else if (kind === 'template') downloadPlanTemplate();
}

// ── Область данных: текущий план или все пробежки (#25) ──
function setRunScope(scope, btn) {
  runScope = scope;
  document.querySelectorAll('.scope-btn').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  document.querySelectorAll('.scope-btn[data-scope="' + scope + '"]').forEach(b => b.classList.add('active'));
  renderAll();
  if (document.getElementById('tab-stats').classList.contains('active')) renderCharts();
}

/** Активные пробежки с учётом выбранной области (план / без плана / все). */
function scopedRuns() {
  const active = runs.filter(r => !r.deleted);
  if (runScope === 'none') return active.filter(r => r.plan_id == null);   // #71
  const pid = activePlanId();
  if (runScope === 'all' || !pid) return active;
  return active.filter(r => r.plan_id === pid);
}

// Всё, что пришло с сервера, — чужой текст: свои данные тренеру показывает
// спортсмен, а записать в них он мог что угодно (#53). В разметку такое
// значение попадает только через escapeHtml, а id пробежки или старта в
// inline-обработчик (onclick) — только числом, через Number(): внутри
// обработчика escapeHtml не спасает. Исключений «это же число» нет: тип поля
// сервер гарантирует не для всех записей, что уже лежат в хранилище.
function escapeHtml(s) {
  if (s == null) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Правка пробежки или старта (#76) сделана поверх версии, которую уже
// сменили, или поверх скрытой записи. code — чтобы вызывающий решил, что дальше.
const ENTITY_CONFLICT_TEXT = {
  run_stale: 'Пробежку успели изменить на другом устройстве.',
  race_stale: 'Забег успели изменить на другом устройстве.',
  run_deleted: 'Пробежку скрыли — восстановите её, чтобы править.',
  race_deleted: 'Забег скрыли — восстановите его, чтобы править.',
};

// Ошибка неудачного ответа API. Отказ в проверке полей (#53) приходит с их
// перечнем — показываем его, а не голый код ответа.
async function apiError(res) {
  const data = await res.json().catch(() => ({}));
  // Реестр планов меняют параллельно (#60) — это не сбой, повтор поможет.
  if (data.error === 'plans_busy') return new Error('Планы сейчас меняют с другого устройства — попробуйте ещё раз');
  // Те же данные сохраняют параллельно (#35) — повтор поможет.
  if (data.error === 'storage_busy') return new Error('Данные сейчас меняют с другого устройства — попробуйте ещё раз');
  if (ENTITY_CONFLICT_TEXT[data.error])
    return Object.assign(new Error(ENTITY_CONFLICT_TEXT[data.error]), { code: data.error });
  if (data.error !== 'validation_failed' || !data.fields) return new Error(`HTTP ${res.status}`);
  const text = Object.entries(data.fields).map(([field, why]) => `${field} — ${why}`).join('; ');
  return Object.assign(new Error('Проверьте данные: ' + text), { code: 'validation_failed' });
}

async function apiGet() {
  const res = await fetch(API_URL, { headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}
async function apiPost(run) {
  const res = await fetch(API_URL, { method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(run) });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw await apiError(res);
  return res.json();
}
async function apiDelete(id) {
  const res = await fetch(`${API_URL}?id=${id}`, { method: 'DELETE', headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw await apiError(res);
  return res.json();
}

async function apiGetRaces() {
  const res = await fetch(API_URL + 'races', { headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}
async function apiPostRace(race) {
  const res = await fetch(API_URL + 'races', { method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(race) });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw await apiError(res);
  return res.json();
}
async function apiDeleteRace(id) {
  const res = await fetch(`${API_URL}races?id=${id}`, { method: 'DELETE', headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw await apiError(res);
  return res.json();
}

function setStatus(msg, type = 'ok') {
  const el = document.getElementById('api-status');
  if (!el) return;
  el.textContent = msg;
  el.style.color = type === 'ok' ? 'var(--c-accent)' : type === 'warn' ? 'var(--c-warn)' : 'var(--c-danger)';
}

// Короткая подпись рядом с кнопкой: показывается и через ms прячется сама.
// Таймер свой у каждого элемента — прежний не спрячет новое сообщение.
function flashMsg(el, text, ok, ms) {
  clearTimeout(el._flashTimer);
  el.style.display = text ? 'inline' : 'none';
  el.style.color = ok ? 'var(--c-accent)' : 'var(--c-danger)';
  el.textContent = text;
  if (text && ms) el._flashTimer = setTimeout(() => { el.style.display = 'none'; }, ms);
}

async function loadPlan() {
  const cached = localStorage.getItem(planCacheKey());
  if (cached) {
    PLAN = JSON.parse(cached);
    PLAN_BASE = JSON.parse(localStorage.getItem(planCacheKey() + '__base') || 'null');
    renderPlan();
  }
  try {
    const res = await fetch(API_URL + 'plan?meta=1', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    // Бэкенд до #51 параметра не знает и отдаёт голый массив недель — без версии.
    const bare = Array.isArray(data);
    const weeks = bare ? data : (data || {}).weeks;
    // Реестр не удался — «Синхронизировано» и снятие предупреждения не спешат:
    // активный план мог устареть (ревью 1, замечание 3).
    planSynced = plansIndexOk !== false;
    if (planSynced) clearPlanWarning();
    if (Array.isArray(weeks)) {
      // [] — новый пользователь без плана (покажем пустое состояние + «Создать план»)
      rememberPlan(weeks, bare ? null : { plan_id: data.plan_id, version: data.version });
      renderPlan();
      applyProfileToHeader();  // «план N недель» зависит от длины плана
      loadCompliance();        // план/факт — отдельным запросом, не блокирует таблицу
      loadWeather();           // погода (#72) — тоже отдельно
    } else if (!PLAN) {
      document.getElementById('plan-body').innerHTML =
        `<tr><td colspan="${PLAN_COLSPAN}" style="text-align:center;opacity:.5">⚠ Нет данных плана</td></tr>`;
    }
  } catch (e) {
    if (!PLAN) {
      document.getElementById('plan-body').innerHTML =
        `<tr><td colspan="${PLAN_COLSPAN}" style="text-align:center;opacity:.5">⚠ Нет данных плана</td></tr>`;
    }
    planSynced = false;         // #133: сбой плана виден в строке состояния
    setPlanFailedStatus();
  } finally {
    planLoaded = true;          // #133: сверять можно — первая загрузка закончилась
  }
}

// ── Сверка плана при возврате (#133) ─────────────────────────────────────────
// Возврат на страницу, открытие «Сегодня» и «Плана» и интервал в две минуты
// сверяют план с сервером (решение 4). loadPlan и loadPlans остаются для
// запуска и после собственных действий.
// Первая загрузка плана закончилась: сверять раньше не с чем. signOut и новый
// вход снимают флаг — следующему пользователю нужен свой ход.
let planLoaded = false;
let planCheckBusy = false;
// Состояние плана для строки статуса (решение 5): null — ещё не знаем, true —
// загружен или сверен, false — последний ход не удался. Ставят loadPlan
// (успех и catch) и checkPlanFresh; отброшенная сверка состояние не меняет.
let planSynced = null;
// Последняя загрузка реестра планов: loadPlan без удачного реестра не пишет
// «Синхронизировано» и не снимает предупреждение — активный план мог устареть
// (ревью 1, замечание 3).
let plansIndexOk = null;
const PLAN_STALE_STATUS = '⚠ План не обновлён — показан сохранённый';

// Загрузка пробежек зовёт её вместо прямого «✓ Синхронизировано…»: сбой плана
// виден, пока его не снимет удачная сверка или загрузка.
function setSyncStatus() {
  const failed = planSynced === false;
  setStatus(failed ? PLAN_STALE_STATUS : '✓ Синхронизировано с GCS', failed ? 'warn' : 'ok');
}

// Предупреждения о несохранённой пробежке важнее любого статуса плана
// (ревью 1, замечание 4): «⚠ Сохранено локально…» и «⚠ Скрыто локально…»
// ни одно сообщение сверки не затирает.
function planStatusAllowed() {
  const el = document.getElementById('api-status');
  return !(el && /^⚠ (Сохранено|Скрыто) локально/.test(el.textContent));
}

// Сбой плана: поверх «✓ Синхронизировано…», но не поверх несохранённой пробежки.
function setPlanFailedStatus() {
  if (!planStatusAllowed()) return;
  setStatus(PLAN_STALE_STATUS, 'warn');
}

// Успех снимает только предупреждение о плане (ревью 1, замечание 5): при
// загруженных пробежках возвращается «✓ Синхронизировано…», без них
// пробежки по-прежнему из кэша — «⚠ Нет связи» остаётся.
function clearPlanWarning() {
  const el = document.getElementById('api-status');
  if (el && el.textContent === PLAN_STALE_STATUS) {
    if (isOnline) setSyncStatus();
    else setStatus('⚠ Нет связи — данные из кэша', 'warn');
  }
}

// Что открыто — сверку откладываем (решение 3): введённое и версия, поверх
// которой идёт правка, обновлением не трогаются. В режиме чтения обновлять
// можно (решение 6): лист показывает новый текст. Форма гонки не блокирует:
// обновить можно, поля формы не заполняя (решение 2).
function planRefreshBlocked() {
  if (planEditMode) return true;   // конструктор, предпросмотр файла и черновика
  if (!dayEdit || dayEdit.mode !== 'edit') return false;
  if (document.getElementById('day-sheet-save').disabled) return true;   // сохранение идёт
  // Сравнение по самому тексту, без trim: набранный пробел тоже ввод.
  return document.getElementById('day-sheet-text').value !== dayEdit.was;
}

async function checkPlanFresh() {
  // Решение 1, шаг 1: сверять нечего или нельзя.
  if (!idToken || !planLoaded || document.hidden) return;
  const tab = document.body.dataset.tab;
  if (tab !== 'today' && tab !== 'plan') return;
  if (planCheckBusy || planRefreshBlocked()) return;
  planCheckBusy = true;
  // Ответ сверки прежнего пользователя новому не нужен (ревью 1, замечание 6).
  const oldSub = userSub;
  try {
    // Решение 6: страница пережила полночь — «Сегодня» показывает новый день
    // даже без сети; план/факт, погода и нагрузка запрашиваются заново.
    if (todayRendered && todayRendered !== localIso(new Date())) {
      renderAll();
      loadCompliance();
      loadWeather();
      loadTrainingLoad();
    }
    // Шаг 2: ссылки до запроса. loadPlans и rememberPlan присваивают новые
    // значения, поэтому сравнение по ссылке замечает перечитывание плана.
    const oldPlans = PLANS, oldBase = PLAN_BASE, oldPlanId = activePlanId();
    // Успешных загрузок реестра до этого хода (ревью 1, замечание 5): после
    // холодного старта без связи реестр пуст, и первая удачная сверка лишь
    // показывает план — «✓ План обновлён» для неё ложное.
    const oldIndexOk = plansIndexOk;
    // Шаг 3: пара запросов с общим тайм-аутом 10 секунд. Он покрывает и чтение
    // тел: оборванная на середине связь — тоже сбой сверки (ревью 1, замечание 1).
    // Надписей «Загрузка…» нет.
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 10000);
    const opts = { headers: authHeaders(), signal: ctrl.signal, cache: 'no-store' };
    let plansRes, planRes, idx, data;
    try {
      [plansRes, planRes] = await Promise.all([
        fetch(API_URL + 'plans', opts),
        fetch(API_URL + 'plan?meta=1', opts),
      ]);
      if (userSub !== oldSub) return;   // выход или смена пользователя: ответ не наш
      if (plansRes.status === 401 || planRes.status === 401) { handleAuthError(); return; }
      if (!plansRes.ok || !planRes.ok) {
        planSynced = false;             // решение 5: прежний план остаётся
        setPlanFailedStatus();
        return;
      }
      // Не-JSON и обрыв тела попадают в catch ниже — это сбой сверки,
      // а не исключение в консоли (ревью 1, замечание 2).
      [idx, data] = await Promise.all([plansRes.json(), planRes.json()]);
    } catch (e) {
      // Свой тайм-аут или сбой — предупреждение; ответ уже сменившегося
      // пользователя состояние не трогает (ревью 1, замечание 6).
      if (userSub === oldSub) {
        planSynced = false;
        setPlanFailedStatus();
      }
      return;
    } finally {
      clearTimeout(timer);
    }
    if (userSub !== oldSub) return;
    // Формы обоих тел проверяются до шага 5 (ревью 1, замечание 2): `{}` и
    // `null` — это сбой сверки с предупреждением, а не тихий выход или сбой.
    if (!idx || typeof idx !== 'object' || !Array.isArray(idx.plans)) {
      planSynced = false;               // реестр не разобрать — сбой сверки
      setPlanFailedStatus();
      return;
    }
    const bare = Array.isArray(data);
    if (!bare && (!data || typeof data !== 'object' || !Array.isArray(data.weeks))) {
      planSynced = false;               // план без недель — сбой сверки
      setPlanFailedStatus();
      return;
    }
    // Шаг 5: за время запроса план перечитал кто-то другой или сохранилась
    // своя правка — ответ устарел. Отброшенная сверка сбоем не считается.
    if (PLANS !== oldPlans || PLAN_BASE !== oldBase || activePlanId() !== oldPlanId) return;
    // Активный план сменили между двумя чтениями: следующая сверка возьмёт оба.
    if (!bare && (idx.active_plan_id || null) !== (data.plan_id || null)) return;
    // Шаг 6: пока шёл запрос, могли открыть конструктор или начать печатать.
    if (planRefreshBlocked()) return;
    // Шаг 7: сравнение и применение (решение 2). Изменение — другой список
    // планов, другой активный план, другая версия или другие недели (недели
    // сравниваем и при той же версии: «Отмена» в конструкторе оставляет в PLAN
    // добавленные строки, сверка вернёт план с сервера).
    const plansList = idx.plans;
    const active = plansList.find(p => p.id === idx.active_plan_id) || null;
    const weeks = bare ? data : data.weeks;
    const base = bare ? null : { plan_id: data.plan_id, version: data.version };
    // Версия меньше показанной у того же плана — устаревший ответ, отбрасываем целиком.
    if (!bare && oldBase && data.plan_id === oldBase.plan_id
        && typeof data.version === 'number' && typeof oldBase.version === 'number'
        && data.version < oldBase.version) return;
    const planSwitched = (active ? active.id : null) !== oldPlanId;
    const plansChanged = planSwitched
        || JSON.stringify(plansList) !== JSON.stringify(oldPlans);
    const baseChanged = JSON.stringify(base) !== JSON.stringify(oldBase);
    const changed = plansChanged || baseChanged
        || JSON.stringify(weeks) !== JSON.stringify(PLAN);
    if (!changed) {           // ничего не изменилось: PLAN, PLANS и DOM не трогаем
      planSynced = true;      // сверка удалась — предупреждение о плане снимается
      plansIndexOk = true;
      clearPlanWarning();
      return;
    }
    // Форма гонки открыта: обновить можно, поля формы не заполняя. Активным
    // стал другой план — не применяем вовсе: форма сохранила бы данные в чужой план.
    const card = document.getElementById('race-form-card');
    if (card && card.style.display !== 'none' && planSwitched) {
      if (planStatusAllowed()) setStatus('⚠ План изменился — закройте форму, чтобы его увидеть', 'warn');
      return;
    }
    PLANS = plansList;
    ACTIVE_PLAN = active;
    // Порядок важен: ключ кэша недель зависит от активного плана.
    rememberPlan(weeks, base);
    if (planSwitched) {
      COMPLIANCE = null;      // факт прежнего плана к новому не относится
      WEATHER = null;         // и советы к его дням (#72)
      if (dayEdit) closeDaySheet();   // лист был про прежний план
    } else if (dayEdit) {
      // Решение 6: текст дня другой — новый текст, сброс выбора, сообщение;
      // тот же — лист не трогается: раскрытая погода и прокрутка сохраняются.
      const row = PLAN[dayEdit.idx];
      if (!row) closeDaySheet();      // недели с этим номером больше нет
      else {
        const text = row[dayEdit.field] || '';
        if (text !== dayEdit.was) {
          // Напоминание о Garmin — если прежний текст давал карточку (решение 6).
          dayEdit.notice = workoutSteps(dayEdit.was).status !== 'none'
            ? 'updated-garmin' : 'updated';
          dayEdit.choice = null;
          dayEdit.was = text;
          if (dayEdit.mode === 'edit') {
            document.getElementById('day-sheet-text').value = text;
          }
          renderDaySheet();
        }
      }
    }
    renderPlanSelectors(card && card.style.display !== 'none');   // поля открытой формы не заполняем
    applyProfileToHeader();
    renderAll();
    loadCompliance();
    loadWeather();
    planSynced = true;
    plansIndexOk = true;
    clearPlanWarning();
    // «✓ План обновлён» — только о настоящей правке: молчаливый возврат недель
    // при той же версии после «Отмены» в конструкторе сообщений не пишет
    // (решение 2, ревью 1, замечание 7), как и первый показ плана, пока реестр
    // до этого хода не загружался (ревью 2, замечание 5). Несохранённая
    // пробежка не затирается.
    if (planStatusAllowed() && oldIndexOk === true
        && (plansChanged || baseChanged)) setStatus('✓ План обновлён');
  } finally {
    // Выход не снимает занятость сверки нового пользователя (ревью 1, замечание 6).
    if (userSub === oldSub) planCheckBusy = false;
  }
}

// CSV-парсер с поддержкой многострочных ячеек (Garmin Laps export содержит \n внутри кавычек)
function parseCSV(text) {
  const rows = []; let row = []; let cur = ''; let inQ = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"') {
      if (inQ && text[i+1] === '"') { cur += '"'; i++; }   // экранированная кавычка
      else inQ = !inQ;
    } else if (ch === ',' && !inQ) {
      row.push(cur); cur = '';
    } else if ((ch === '\n' || ch === '\r') && !inQ) {
      if (ch === '\r' && text[i+1] === '\n') i++;
      row.push(cur); cur = '';
      if (row.length > 1 || row[0] !== '') rows.push(row);
      row = [];
    } else {
      cur += ch;
    }
  }
  if (cur !== '' || row.length) { row.push(cur); if (row.length > 1 || row[0] !== '') rows.push(row); }
  return rows;
}

function normalizeHeader(h) {
  // "Distance\nkm" → "distance", "Avg Pace\nmin/km" → "avg pace"
  return h.split(/\r?\n/)[0].trim().toLowerCase();
}

let _pendingFitToken = null;  // токен запаршеной но не сохранённой FIT-загрузки

async function parseGarminFit(file) {
  if (!file) return;
  const msg = document.getElementById('garmin-msg');
  const fitInput = document.getElementById('garmin-fit-file');
  msg.style.cssText = 'font-size:12px;display:inline;color:var(--text-muted)';
  msg.textContent = '⏳ Парсю FIT...';

  const fd = new FormData();
  fd.append('fit', file);

  try {
    const res = await fetch(API_URL + 'runs/parse-fit', {
      method: 'POST',
      headers: authHeaders(),  // Content-Type ставит браузер для multipart
      body: fd,
    });
    if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
    if (!res.ok) {
      const err = await res.json().catch(() => ({error: 'HTTP ' + res.status}));
      throw new Error(err.error || `HTTP ${res.status}`);
    }
    const data = await res.json();
    _pendingFitToken = data.fit_token;
    if (!runEdit && data.type) document.getElementById('f-type').value = data.type;

    // Заполняем форму — пользователь проверит и нажмёт "Сохранить пробежку"
    if (data.date) document.getElementById('f-date').value = data.date;
    if (data.dist != null) document.getElementById('f-dist').value = data.dist;
    if (data.time) document.getElementById('f-time').value = data.time;
    if (data.pace) document.getElementById('f-pace').value = data.pace;
    if (data.hr != null) document.getElementById('f-hr').value = data.hr;

    const extras = [];
    if (data.max_hr) extras.push(`пульс макс ${data.max_hr}`);
    if (data.total_ascent_m) extras.push(`набор ${data.total_ascent_m}м`);
    if (data.avg_cadence) extras.push(`каденс ${data.avg_cadence}`);
    if (data.calories) extras.push(`калории ${data.calories}`);
    if (extras.length && !document.getElementById('f-notes').value) {
      document.getElementById('f-notes').value = 'Garmin: ' + extras.join(', ');
    }

    msg.style.color = 'var(--c-accent)';
    msg.textContent = '✓ FIT распарсен. Проверьте поля и нажмите «Сохранить пробежку».';
    fitInput.value = '';
  } catch (e) {
    msg.style.color = 'var(--c-danger)';
    msg.textContent = '⚠ ' + e.message;
    fitInput.value = '';
    _pendingFitToken = null;
  }
}

function importGarminCSV(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = e => {
    try {
      const rows = parseCSV(e.target.result);
      const headers = rows[0];
      const idx = {};
      headers.forEach((h, i) => { idx[normalizeHeader(h)] = i; });

      // Summary может быть в r[0] (Laps export) или r[1] (Splits export)
      const summary = rows.find(r => r[0] === 'Summary' || r[1] === 'Summary');
      if (!summary) throw new Error('Строка Summary не найдена');

      const get = (name) => {
        const i = idx[name.toLowerCase()];
        return (i !== undefined && summary[i] !== undefined) ? summary[i] : null;
      };

      const dist  = get('Distance');
      const time  = get('Cumulative Time') || get('Time');
      const pace  = get('Avg Pace');
      const hr    = get('Avg HR');
      const maxHr = get('Max HR');
      const asc   = get('Total Ascent');
      const cal   = get('Calories');
      const cad   = get('Avg Run Cadence');

      if (dist)  document.getElementById('f-dist').value = parseFloat(dist);
      if (time)  document.getElementById('f-time').value = time;
      if (pace)  document.getElementById('f-pace').value = pace;
      if (hr)    document.getElementById('f-hr').value   = parseInt(hr);

      const parts = [];
      if (maxHr) parts.push(`пульс макс ${maxHr}`);
      if (asc)   parts.push(`набор ${asc}м`);
      if (cad)   parts.push(`каденс ${cad}`);
      if (cal)   parts.push(`калории ${cal}`);
      if (parts.length) document.getElementById('f-notes').value = 'Garmin: ' + parts.join(', ');

      const msg = document.getElementById('garmin-msg');
      msg.textContent = `✓ Загружено: ${dist} км, ${time}, темп ${pace}, пульс ${hr}`;
      msg.style.cssText = 'font-size:12px;display:inline;color:var(--c-accent)';

      document.getElementById('garmin-file').value = '';
    } catch(err) {
      const msg = document.getElementById('garmin-msg');
      msg.textContent = '⚠ ' + err.message;
      msg.style.cssText = 'font-size:12px;display:inline;color:var(--c-danger)';
    }
  };
  reader.readAsText(file, 'UTF-8');
}

async function loadRunsFromCloud() {
  try {
    setStatus('Загрузка из облака…', 'warn');
    const cloudRuns = await apiGet();
    // API уже возвращает только активные записи (бэкенд фильтрует deleted)
    runs = cloudRuns;
    localStorage.setItem(ck('running_tracker_runs'), JSON.stringify(runs));
    isOnline = true;
    setSyncStatus();    // #133: сбой плана не даёт писать «Синхронизировано»
    renderAll();
    loadCompliance();   // пробежки изменились — факт в таблице плана устарел
    loadTrainingLoad(); // и нагрузка (#66)
  } catch (e) {
    isOnline = false;
    // Из кэша тоже фильтруем — на случай если кэш старый (до soft delete)
    runs = runs.filter(r => !r.deleted);
    setStatus('⚠ Нет связи — данные из кэша', 'warn');
  }
}

function getCurrentWeek() {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const n = planWeeks();
  if (PLAN && PLAN.length) {
    // Идём по окнам строк: подписи могут идти не ровно через семь дней,
    // поэтому арифметикой индекс не вычислить.
    let latest = 0;
    const wins = weekWindows();
    for (let i = 0; i < PLAN.length; i++) {
      const [s, e] = wins[i];
      if (today >= s && today <= e) return Math.min(i, n - 1);
      if (today >= s) latest = i;
    }
    return Math.min(latest, n - 1);
  }
  // Плана нет — считаем в целых сутках от его начала, а не делением
  // миллисекунд: так часовой пояс не сдвигает границу (#40).
  const days = Math.round((today - planAnchor()) / 86400000);
  return Math.max(0, Math.min(n - 1, Math.floor(days / 7)));
}
function parsePace(s) {
  if (!s) return null;
  const m = String(s).match(/(\d+):(\d+)/);
  return m ? parseInt(m[1]) + parseInt(m[2]) / 60 : null;
}
function formatPace(v) {
  const m = Math.floor(v), s = Math.round((v - m) * 60);
  return `${m}:${s.toString().padStart(2, '0')}`;
}
// Неделя плана, в чьё окно попадает дата, — по тем же окнам, что и таблица:
// отсчёт семидневок от plan_start расходился с подписями строк.
// «Нед N» — номер недели активного плана, поэтому только у его пробежек (#71):
// пробежке без плана или из другого плана чужой номер ни о чём не говорит.
function getWeekLabel(run) {
  if (!run || (run.plan_id || null) !== activePlanId()) return '';
  const d = localDate(run.date);
  if (!d || !PLAN || !PLAN.length || !planIsDated()) return '';
  const i = weekWindows().findIndex(([s, e]) => d >= s && d <= e);
  return i >= 0 ? `Нед ${i + 1}` : '';
}

async function saveRun() {
  const date = document.getElementById('f-date').value;
  const dist = parseFloat(document.getElementById('f-dist').value);
  if (!date || !dist) { alert('Заполните дату и дистанцию'); return; }
  const run = {
    id: Date.now(), date, dist,
    type: document.getElementById('f-type').value,
    time: document.getElementById('f-time').value,
    pace: document.getElementById('f-pace').value,
    hr: document.getElementById('f-hr').value ? parseInt(document.getElementById('f-hr').value) : null,
    feel: document.getElementById('f-feel').value,
    notes: document.getElementById('f-notes').value,
  };
  // Правка (#76): тот же id и версия, поверх которой правим, — сервер её сверит.
  const edit = runEdit;
  if (edit) {
    run.id = edit.id;
    if (edit.version != null) run.base_version = edit.version;
    const reason = document.getElementById('f-reason').value.trim();
    if (reason) run.change_reason = reason;
  }
  if (_pendingFitToken) run.fit_token = _pendingFitToken;
  // План (#25, #71): «Авто» — без ключа, сервер привяжет по дате; «Без плана» — null
  const planChoice = document.getElementById('f-plan')?.value || 'auto';
  if (planChoice === 'none') run.plan_id = null;
  else if (planChoice !== 'auto') run.plan_id = planChoice;

  const btn = document.getElementById('run-save-btn');
  btn.disabled = true; btn.textContent = 'Сохраняем…';
  try {
    if (isOnline) {
      await apiPost(run);
      await loadRunsFromCloud();
    } else {
      // Правку офлайн не копим: локальная запись с тем же id стала бы дублем.
      if (edit) { alert(RUN_EDIT_OFFLINE_TEXT); return; }
      if (_pendingFitToken) {
        alert('FIT-данные нельзя сохранить офлайн — нужно подключение к серверу');
        return;
      }
      runs.unshift(run);
      localStorage.setItem(ck('running_tracker_runs'), JSON.stringify(runs));
      setStatus('⚠ Сохранено локально (нет связи)', 'warn');
      renderAll();
    }
    _pendingFitToken = null;  // очищаем токен после успешного сохранения
    const msg = document.getElementById('save-msg');
    msg.style.display = 'inline';
    setTimeout(() => msg.style.display = 'none', 2500);
    clearRunForm();
    if (edit) { endRunEdit(); showTab('log'); }
  } catch (e) {
    if (e.code === 'run_stale') { await runEditStale(e.message); return; }
    if (e.code === 'run_deleted') { alert(e.message); endRunEdit(); await loadRunsFromCloud(); return; }
    alert('Ошибка сохранения: ' + e.message);
  } finally {
    btn.disabled = false;
    renderRunEditMode();      // подпись кнопки — по режиму формы
  }
}

function clearRunForm() {
  document.getElementById('f-type').value = 'easy';
  document.getElementById('f-feel').value = '';
  ['f-dist','f-time','f-pace','f-hr','f-notes','f-reason'].forEach(id => document.getElementById(id).value = '');
  renderRunPlanSelect('auto');   // следующая пробежка — снова по дате (#71)
}

// ── Правка пробежки (#76) ──
// Та же форма, что и запись: в ней уже есть все поля, план, импорт FIT и CSV.
// runEdit — id и версия правки; null — форма записывает новую пробежку.
let runEdit = null;
const RUN_EDIT_OFFLINE_TEXT = 'Править пробежку можно только при связи с сервером';

function startRunEdit(id) {
  const run = runs.find(r => r.id === id);
  if (!run) return;
  if (!isOnline) { alert(RUN_EDIT_OFFLINE_TEXT); return; }
  closeRunDetail();
  fillRunForm(run);
  showTab('add');
  document.getElementById('run-form-card').scrollIntoView({ block: 'start' });
}

function fillRunForm(run) {
  const set = (id, v) => { document.getElementById(id).value = v ?? ''; };
  set('f-date', run.date); set('f-type', run.type || 'easy'); set('f-dist', run.dist);
  set('f-time', run.time); set('f-pace', run.pace); set('f-hr', run.hr);
  set('f-feel', run.feel || ''); set('f-notes', run.notes); set('f-reason', '');
  // FIT, разобранный до правки, к этой пробежке не относится
  _pendingFitToken = null;
  document.getElementById('garmin-msg').style.display = 'none';
  runEdit = { id: run.id, version: run.version ?? null, date: run.date, plan_id: run.plan_id || null };
  renderRunPlanSelect(run.plan_id || 'none');
  renderRunEditMode();
}

function renderRunEditMode() {
  const editing = !!runEdit;
  document.getElementById('run-edit-banner').style.display = editing ? '' : 'none';
  document.getElementById('run-edit-title').textContent =
    editing ? `Правка пробежки от ${shortDate(runEdit.date)}` : '';
  document.getElementById('f-reason-group').style.display = editing ? '' : 'none';
  document.getElementById('run-form-title').textContent = editing ? 'Изменить пробежку' : 'Записать пробежку';
  document.getElementById('run-save-btn').textContent = editing ? 'Сохранить изменения' : 'Сохранить пробежку';
}

// Выход из правки: отмена, сохранение, лист «+» и выход из аккаунта. Иначе
// «Ввести вручную» после брошенной правки молча переписал бы старую пробежку.
function endRunEdit() {
  if (!runEdit) return;
  runEdit = null;
  _pendingFitToken = null;
  clearRunForm();
  renderRunEditMode();
}

// Пробежку изменили на другом устройстве: форма — со свежими данными, правка
// продолжается. Так же поступает конструктор плана при plan_stale.
async function runEditStale(message) {
  const id = runEdit.id;
  await loadRunsFromCloud();
  const fresh = runs.find(r => r.id === id);
  if (!fresh) { endRunEdit(); alert(message + ' В журнале её больше нет.'); return; }
  fillRunForm(fresh);
  alert(message + ' В форме — её текущие данные, внесите правку заново.');
}

// «03.11» из «2026-11-03»; что-то другое — как есть.
function shortDate(s) {
  const d = localDate(s);
  return d ? ddmm(d) : String(s ?? '');
}

async function deleteRun(id) {
  if (!confirm('Скрыть эту пробежку? Данные останутся в хранилище.')) return;
  try {
    if (isOnline) {
      await apiDelete(id); // бэкенд ставит deleted=true, не удаляет физически
      if (runEdit && runEdit.id === id) endRunEdit();
      await loadRunsFromCloud();
      if (HIDDEN.run.open) loadHidden('run');
    } else {
      // Оффлайн: помечаем локально, синхронизируется при следующем подключении
      runs = runs.map(r => r.id === id ? {...r, deleted: true} : r);
      const activeRuns = runs.filter(r => !r.deleted);
      localStorage.setItem(ck('running_tracker_runs'), JSON.stringify(runs));
      runs = activeRuns;
      renderAll();
      setStatus('⚠ Скрыто локально — синхронизируется при подключении', 'warn');
    }
  } catch (e) { alert('Ошибка: ' + e.message); }
}

function clearLog() {
  alert('Для удаления всех данных удалите файл runs.json в GCS bucket.');
}

const PLAN_TYPES = [['dev','Развитие'],['peak','Пик'],['taper','Подводка'],['load','Разгрузка'],['race','Старт']];
// Прежние подписи типа недели — файлы, выгруженные до #94
const PLAN_TYPE_ALIASES = { 'тейпер': 'taper' };
// Порядок дней недели плана (7 дней, Пн→Вс). #23
const PLAN_DAYS = [['mon','Пн'],['tue','Вт'],['wed','Ср'],['thu','Чт'],['fri','Пт'],['sat','Сб'],['sun','Вс']];
const PLAN_COLSPAN = 3 + PLAN_DAYS.length;   // Неделя + Фаза + Км + дни = 10 (#94)

// План против факта (#41). Считается на бэкенде, здесь только отображается.
let COMPLIANCE = null;

const km1 = v => Number(v).toFixed(1).replace(/\.0$/, '');

async function loadCompliance() {
  const pid = activePlanId();
  if (!pid) { COMPLIANCE = null; return; }
  try {
    const res = await fetch(`${API_URL}plans/${pid}/compliance`, { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) { COMPLIANCE = null; return; }
    const data = await res.json();
    // План могли переключить, пока запрос был в пути — чужой ответ не берём.
    COMPLIANCE = (data && data.plan_id === activePlanId()) ? data : null;
  } catch (e) {
    COMPLIANCE = null;
  }
  renderPlan();
  renderDaySheet();   // #134: открытый лист читает план/факт (решение 4)
  if (document.getElementById('tab-stats').classList.contains('active')) renderCharts();
}

// Недели, размеченные наугад, фактом не заполняем: разложить пробежки по
// придуманным датам значит показать правдоподобную неверную цифру.
function compliantWeeks() {
  return (COMPLIANCE && COMPLIANCE.dated && COMPLIANCE.plan_id === activePlanId())
    ? COMPLIANCE.weeks : null;
}

function renderComplianceNote() {
  const el = document.getElementById('plan-compliance-note');
  if (!el) return;
  const undated = COMPLIANCE && !COMPLIANCE.dated && PLAN?.length;
  el.style.display = undated ? 'block' : 'none';
  if (undated) {
    el.innerHTML = '⚠ У плана нет дат: заполните «Начало» у первой недели '
      + 'или «Старт плана» в «Цели и датах плана» — тогда появится сравнение с фактом. '
      + '<button class="btn-sm" onclick="openPlanDates(true)">Указать даты</button>';
  }
}

// ── Погода и советы к тренировке (#72) ──
// Прогноз и правила — на бэкенде, здесь только отрисовка. К дням плана погода
// привязывается по датам из план/факта: у плана без дат её нет, как и
// тренировки на экране «Сегодня».
let WEATHER = null;

async function loadWeather() {
  const pid = activePlanId();
  if (!pid) { WEATHER = null; return; }
  try {
    const res = await fetch(`${API_URL}plans/${pid}/weather`, { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    const data = res.ok ? await res.json() : null;
    // План могли переключить, пока запрос был в пути — чужой ответ не берём.
    WEATHER = (data && data.plan_id === activePlanId()) ? data : null;
  } catch (e) {
    WEATHER = null;
  }
  renderPlan();
  renderDaySheet();   // #134: открытый лист читает погоду (решение 4)
}

// Дни прогноза по дате; пусто, если прогноза нет.
function weatherByDate(report) {
  const map = {};
  if (report && report.status === 'ok') (report.days || []).forEach(d => { map[d.date] = d; });
  return map;
}

// Прогноз на день недели плана: дата — из недель план/факта.
function dayWeather(weeks, report, idx, field) {
  const day = (((weeks || [])[idx] || {}).days || []).find(d => d.field === field);
  return day ? weatherByDate(report)[day.date] || null : null;
}

const VENUE_ICON = { outdoor: '🏃', manege: '🏟', treadmill: '🏠', move: '↪' };
const WX_ZONES = [['head', 'Голова'], ['top', 'Верх'], ['bottom', 'Низ'], ['hands', 'Руки'], ['feet', 'Обувь']];
// Подпись источника — условие бесплатного тарифа Open-Meteo
const WX_SOURCE = '<a href="https://open-meteo.com/" target="_blank" rel="noopener">Open-Meteo.com</a>';

function wxDeg(v) {
  const n = Math.round(Number(v));
  return n > 0 ? `+${n}°` : n < 0 ? `−${-n}°` : '0°';
}

// Место дня со значком. Причина есть, когда правила увели с улицы или
// погода на улице тяжёлая.
function wxVenueHtml(day) {
  const v = day.venue;
  if (!v) return '';
  return `${VENUE_ICON[v.code] || ''} ${escapeHtml(v.label)}${v.why ? ' — ' + escapeHtml(v.why) : ''}`;
}

// Кратко — в строке дня недели на телефоне; подробности в листе дня.
// span, потому что строка дня — кнопка (внутри только строчные элементы, #134).
function wxShortHtml(day) {
  if (!day) return '';
  const parts = [`${escapeHtml(day.weather.icon)} ${wxDeg(day.weather.at_run.t)}`];
  const venue = wxVenueHtml(day);
  if (venue) parts.push(venue);
  else if (day.why) parts.push(escapeHtml(day.why));
  return `<span class="pw-wx wx-${escapeHtml(day.level)}">${parts.join(' · ')}</span>`;
}

// Кратко — в ячейке дня таблицы плана (#94): значок и температура, место —
// только если правила увели с улицы. Подробности — в листе дня.
function wxCellShortHtml(day) {
  if (!day) return '';
  const v = day.venue;
  const moved = v && v.code !== 'outdoor' ? ` · ${VENUE_ICON[v.code] || ''} ${escapeHtml(v.label)}` : '';
  return `<span class="pd-wx wx-${escapeHtml(day.level)}">${escapeHtml(day.weather.icon)} ${wxDeg(day.weather.at_run.t)}${moved}</span>`;
}

// Полностью — лист дня и экран «Сегодня»: погода, место, одежда по зонам, пометки.
function wxDetailHtml(day) {
  if (!day) return '';
  const w = day.weather, r = w.at_run, c = day.clothing;
  const meta = [`днём ${wxDeg(w.t_min)}…${wxDeg(w.t_max)}`,
    `ветер ${Number(r.wind)} м/с` + (r.gusts > r.wind ? `, порывы ${Number(r.gusts)}` : '')];
  if (r.precip_mm > 0 || r.precip_prob > 0) meta.push(`осадки ${Number(r.precip_mm)} мм, ${Number(r.precip_prob)}%`);
  if (r.uv >= 3) meta.push(`УФ ${Number(r.uv)}`);
  const zones = c ? WX_ZONES.filter(([k]) => c[k])
    .map(([k, label]) => `<div><span>${label}</span>${escapeHtml(c[k])}</div>`).join('') : '';
  const extra = c && (c.extra || []).length ? `<div><span>Ещё</span>${escapeHtml(c.extra.join(', '))}</div>` : '';
  const notes = (day.notes || []).map(n => `<li>${escapeHtml(n)}</li>`).join('');
  const venue = wxVenueHtml(day);
  return `<div class="wx-detail wx-${escapeHtml(day.level)}">
      <div class="wx-head">${escapeHtml(w.icon)} ${escapeHtml(w.summary)} · в ${escapeHtml(r.time)} ${wxDeg(r.t)}
        <span>(ощущается ${wxDeg(r.feels)})</span></div>
      <div class="wx-meta">${escapeHtml(meta.join(' · '))}</div>
      ${venue ? `<div class="wx-venue">${venue}</div>` : ''}
      ${zones || extra ? `<div class="wx-zones">${zones}${extra}</div>` : ''}
      ${notes ? `<ul class="wx-notes">${notes}</ul>` : ''}
      <div class="wx-src">Прогноз: ${WX_SOURCE}</div>
    </div>`;
}

// Подсказка над планом: города нет — где его указать; прогноз не пришёл —
// что его сейчас нет. Подсказку о городе можно скрыть насовсем.
function weatherHintKey() { return ck('running_tracker_wx_hint_hidden'); }

function hideWeatherHint() {
  try { localStorage.setItem(weatherHintKey(), '1'); } catch (e) {}
  renderWeatherNote();
}

function renderWeatherNote() {
  const el = document.getElementById('plan-weather-note');
  let hidden = false;
  try { hidden = localStorage.getItem(weatherHintKey()) === '1'; } catch (e) {}
  const status = (!planEditMode && PLAN?.length && WEATHER) ? WEATHER.status : null;
  const html = status === 'no_location' && !hidden
    ? '🌦 Укажите город в <a href="#" onclick="showProfileBlock(\'weather\', \'pr-city\');return false">профиле</a> — '
      + 'в плане появятся прогноз и советы, что надеть и где бежать. '
      + '<a href="#" onclick="hideWeatherHint();return false">Скрыть</a>'
    : status === 'unavailable' ? '🌦 Прогноз погоды сейчас недоступен — советы появятся, когда он загрузится.' : '';
  el.innerHTML = html;
  el.style.display = html ? 'block' : 'none';
}

// План рисуется в трёх местах: таблица, неделя списком дней и экран
// «Сегодня» на телефоне (#48). Обновляются всегда вместе.
function renderPlan() {
  renderPlanHead();       // показатели плана зависят от план/факта (#94)
  renderPlanTable();
  renderPlanWeek();
  // Отметки выполнения — по пробежкам этого плана
  setGarminNote('plan-garmin', runs.filter(r => !r.deleted && ACTIVE_PLAN && r.plan_id === ACTIVE_PLAN.id));
  renderToday();
}

// Прошедшие недели свёрнуты (#94). Раскрытие помнится до смены плана.
let planPastOpen = false;
let planPastPlanId = null;

function togglePlanPast() {
  planPastOpen = !planPastOpen;
  renderPlanTable();
}

function renderPlanTable() {
  const body = document.getElementById('plan-body');
  const legend = document.getElementById('plan-legend');
  renderWeatherNote();
  document.getElementById('plan-head').innerHTML = planHeadHtml(planEditMode);
  legend.innerHTML = '';

  // ── Режим конструктора (может быть 0 строк) ──
  if (planEditMode) {
    body.innerHTML = planEditRowsHtml(PLAN || [], { onDelete: 'deletePlanWeek', onAdd: 'addPlanWeek' });
    return;
  }

  // ── Пустое состояние (не в режиме редактирования) ──
  // Планов нет — те же три пути, что в «Новый план» (#94); план есть, но
  // пуст — заполнить его: конструктор и загрузка работают на широком экране.
  if (!activePlanId()) {
    document.getElementById('plan-head').innerHTML = '';
    body.innerHTML = `<tr><td colspan="${PLAN_COLSPAN}" class="plan-empty">
      <div class="empty" style="padding:0 0 12px">Планов пока нет. Выберите, как составить первый:</div>
      <div class="path-list">${newPlanPathsHtml()}</div>
    </td></tr>`;
    return;
  }
  if (!PLAN?.length) {
    document.getElementById('plan-head').innerHTML = '';
    body.innerHTML = `<tr><td colspan="${PLAN_COLSPAN}" class="plan-empty" style="text-align:center">
      <div class="empty" style="padding:0 0 12px">План пуст. Недели заполняются на компьютере — в конструкторе или из файла.</div>
      <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
        <button class="btn-primary desktop-only" onclick="enterPlanEditMode()">Заполнить в конструкторе</button>
        <button class="btn-sm desktop-only" onclick="pickPlanFile(false)">Загрузить из файла</button>
      </div>
    </td></tr>`;
    return;
  }

  // ── Обычный просмотр ──
  renderComplianceNote();
  if (planPastPlanId !== activePlanId()) { planPastOpen = false; planPastPlanId = activePlanId(); }
  legend.innerHTML = planLegendHtml(WEATHER);
  body.innerHTML = planViewRowsHtml(PLAN, compliantWeeks(), getCurrentWeek(), WEATHER,
    { onDay: 'openDaySheet', pastOpen: planPastOpen, onTogglePast: 'togglePlanPast' });
}

// Шапка таблицы плана — общая у спортсмена и тренера (#94). В конструкторе
// вместо «Км» поля фазы и фокуса, колонок столько же — 10.
function planHeadHtml(editing) {
  const days = PLAN_DAYS.map(([, label]) => `<th>${label}</th>`).join('');
  return editing
    ? `<tr><th>Нед</th><th>Даты</th><th>Фокус и фаза</th>${days}</tr>`
    : `<tr><th class="pc-week">Неделя</th><th class="pc-phase">Фаза</th>`
      + `<th class="pc-km" title="Факт и план за неделю, км">Км</th>${days}</tr>`;
}

// Легенда над планом (#94): типы тренировок, отметки факта и подпись
// прогноза — источник Open-Meteo обязан быть подписан.
function planLegendHtml(weather) {
  const kinds = WORKOUT_KINDS.map(([k, label]) =>
    `<span class="lg-item"><span class="lg-swatch kind-${k}"></span>${label}</span>`).join('');
  const marks = '<span class="lg-item"><b class="pd-done">✓</b> выполнено, км</span>'
    + '<span class="lg-item"><b class="pd-missed">−</b> пропущено</span>'
    + '<span class="lg-item"><b class="pd-extra">+</b> вне плана</span>';
  const hasWx = weather && weather.status === 'ok' && (weather.days || []).length;
  const where = hasWx && weather.location?.name ? ` · ${escapeHtml(weather.location.name)}` : '';
  const wx = hasWx
    ? `<span class="lg-item lg-wx">🌦 Погода на ${escapeHtml(weather.run_time)}${where} · ${WX_SOURCE}</span>` : '';
  return `<div class="plan-legend-row" aria-label="Обозначения">${kinds}${marks}${wx}</div>`;
}

// Строки конструктора плана. Как и planViewRowsHtml, зависит только от
// аргументов: тем же кодом план спортсмена правит тренер (#60).
//   weeks — недели; onDelete, onAdd — имена обработчиков «✕» и «+ Неделя».
function planEditRowsHtml(weeks, { onDelete, onAdd }) {
  const inp = (i, field, val) =>
    `<input data-week="${i}" data-field="${field}" value="${escapeHtml(val ?? '')}" style="width:100%;box-sizing:border-box">`;
  const typeSel = (i, val) =>
    `<select data-week="${i}" data-field="type" style="width:100%;box-sizing:border-box">${
      PLAN_TYPES.map(([v,l]) => `<option value="${v}"${val===v?' selected':''}>${l}</option>`).join('')}</select>`;
  const dayCell = (i, field, val) => `<td class="editable" style="font-size:12px">${inp(i, field, val)}</td>`;
  return weeks.map((r,i) => `
    <tr>
      <td style="white-space:nowrap;font-family:'DM Mono',monospace">
        ${escapeHtml(r.w ?? i+1)}
        <button class="btn-sm" onclick="${onDelete}(${i})" style="color:var(--c-danger);padding:2px 6px;margin-left:4px" title="Удалить неделю">✕</button>
      </td>
      <td class="editable" style="min-width:64px">${inp(i,'start',r.start)}${inp(i,'end',r.end)}</td>
      <td class="editable" style="min-width:96px">${inp(i,'accent',r.accent)}${typeSel(i,r.type)}</td>
      ${PLAN_DAYS.map(([f]) => dayCell(i, f, r[f])).join('')}
    </tr>`).join('') +
    `<tr><td colspan="${PLAN_COLSPAN}" style="text-align:center;padding:10px">
      <button class="btn-sm" onclick="${onAdd}()">+ Неделя</button>
    </td></tr>`;
}

// Поля конструктора внутри root — обратно в недели.
function collectPlanEditsFrom(root, weeks) {
  root.querySelectorAll('[data-week][data-field]').forEach(el => {
    const i = +el.dataset.week;
    if (weeks[i]) weeks[i][el.dataset.field] = el.value;
  });
}

function newPlanWeek(n) {
  return { w: n, start:'', end:'', accent:'', type:'dev',
           mon:'', tue:'', wed:'', thu:'', fri:'', sat:'', sun:'' };
}

// Общее для таблицы плана и мобильного списка дней (#48).
const PLAN_BADGE = {dev:'badge-dev',peak:'badge-peak',taper:'badge-taper',load:'badge-load',race:'badge-race'};
const PLAN_TYPE_LABEL = {dev:'Развитие',peak:'Пик',taper:'Подводка',load:'Разгрузка',race:'Старт'};

// ── Тип тренировки дня (#94) ──
// Подписи плашек в порядке легенды. Тип выводится из текста дня — в данных
// плана его нет.
const WORKOUT_KINDS = [['easy','Лёгкий'],['steady','Средний'],['intervals','Интервалы'],['long','Длительная'],['race','Старт']];

// Объём, начиная с которого бег считается длительной. Тот же порог у
// workout_kind в compliance.py (#72): плашка и совет по погоде не спорят.
const LONG_RUN_KM = 16;

/** Тип тренировки по тексту дня: 'race', 'long', 'intervals', 'steady',
 *  'easy' или null. null — тип не распознан: плашки не будет, неверная
 *  пометка хуже никакой. Пустой текст (отдых) — тоже null.
 *  Правила проверяются по порядку, первое совпадение решает. */
function workoutKind(text) {
  const full = String(text ?? '').toLowerCase().replace(/ё/g, 'е')
    .replace(/\s+/g, ' ').trim().replace(/(\d)\s*[xх*]\s*(\d)/g, '$1×$2')
    // «В темпе гонки» — средняя работа, не старт: «гонка» вырезается, а
    // «темпе» остаётся, чтобы тип по правилу ниже был steady (#134).
    .replace(/темп[а-я]*\s+(гонки|старта|забега|соревновани[йя])/g, 'темпе');
  // Старт ищем во всём тексте, как starts.is_start_day.
  if (/(?<![а-я])(старт|забег|соревнование|гонка|полумарафон|марафон)(?![а-я])/.test(full)) return 'race';
  const outside = full.replace(/\([^()]*\)/g, ' ').replace(/\s+/g, ' ').trim();
  const s = outside || full.replace(/[()]/g, ' ').trim();
  if (!s) return null;
  const cross = /^(офп(?![а-я])|сфп(?![а-я])|силов|сила(?![а-я])|растяж|йог|мобильн|плиометр|вело|плаван|прогул)/;
  if (!/(км|km)(?![а-яa-z])/.test(s) && s.split('+').every(p => cross.test(p.trim()))) return null;
  // Общий объём в начале имеет приоритет над километрами отдельных частей.
  if (!/\d\s*×\s*\d/.test(s)) {
    const range = s.match(/(?<![\d,.])(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:км|km)(?![а-яa-z])/);
    const single = s.match(/(?<![\d,.])\d+(?:[.,]\d+)?\s*(?:км|km)(?![а-яa-z])/g) || [];
    const num = v => parseFloat(v.replace(',', '.'));
    let km = 0;
    if (single.length && s.startsWith(single[0])) km = num(single[0]);
    else if (range?.index === 0 || !/\d\s*(мин|min|ч(?![а-я])|час|h\b)/.test(s)) {
      if (range) km = num(range[1]) <= num(range[2]) ? num(range[1]) : 0;
      else if (single.length === 1) km = num(single[0]);
    }
    if (km >= LONG_RUN_KM) return 'long';
  }
  // Уточнение в скобках используем, только если основная часть не дала тип.
  for (const part of (outside && outside !== full ? [outside, full] : [s])) {
    if (/длит|длинн|долг(ий|ая|ое)|\b(long|lsd)\b/.test(part)) return 'long';
    if (/интервал|повтор|фартлек|отрезк|пирамид/.test(part)) return 'intervals';
    // 6×100 м и 4×80 м — ускорения после лёгкого бега.
    for (const m of part.matchAll(/\d+\s*×\s*(\d+(?:[.,]\d+)?)\s*(км|мин|м)(?![а-я])/g)) {
      if (m[2] !== 'м' || parseFloat(m[1].replace(',', '.')) >= 200) return 'intervals';
    }
    if (/средн|темпов|темпе(?![а-я])|порог|пано|прогрессив/.test(part)) return 'steady';
    if (/легк|восстанов|трусц|спокойн/.test(part)) return 'easy';
    if (/(?<![а-я])по\s+\d{1,2}:\d\d/.test(part)) return 'steady';
  }
  return null;
}

// ── Разбор текста дня на этапы (#134, design решения 1–3) ────────────────────
// Чистая функция: без DOM и глобального состояния (решение 1). Согласие с
// run_structure.planned_reps на сервере держит общий тест (решение 8).
// Главное правило (решение 3): каждый фрагмент текста должен быть опознан,
// иначе текст целиком не разбирается — молча отброшенное «если нога не болит»
// опаснее отказа.

const WORKOUT_PACE_MIN = 150;   // 2:30/км — те же границы, что у planned_reps
const WORKOUT_PACE_MAX = 540;   // 9:00/км

const WORKOUT_WARMUP = /размин|разогрев|(?<![а-я])разм(?![а-я])/;
const WORKOUT_COOLDOWN = /заммин|замин|(?<![а-я])зам(?![а-я])/;
const _W_NONE = { status: 'none' };
const _W_UNPARSED = { status: 'unparsed', fragment: null };
function workoutFailure(fragment) {
  return { status: 'unparsed', fragment };
}
// Слова без данных пропускаются (решение 3); «отдых» вида не называет.
const _W_SKIP_RE = /(интервал[а-я]*|фартлек[а-я]*|темпов[а-я]*|длительн[а-я]*|длинн[а-я]*|долг[а-я]*|средн[а-я]*|ускорени[а-я]*|легк[а-я]*|восстановительн[а-я]*|спокойн[а-я]*|ровно|трусц[а-я]*|стоя|бег[а-я]*)/g;

// Нормализация текста: как в workoutKind, но «в темпе гонки» не сворачивается —
// темп словами нужен карточке цитатой.
function workoutDisplay(text) {
  return String(text ?? '').replace(/\s+/g, ' ').trim().replace(/(\d)\s*[xх*]\s*(\d)/gi, '$1×$2');
}

function _wNormForSteps(text) {
  return workoutDisplay(text).toLowerCase().replace(/ё/g, 'е');
}

function workoutSeconds(str) {
  const [m, s] = str.split(':').map(Number);
  return m * 60 + s;
}

function gmFmtM(m) {
  // 10500 → 10,5 км; 1250 м не округляем до 1,3 км.
  return m >= 1000 && m % 100 === 0
    ? `${Number((m / 1000).toFixed(1)).toString().replace('.', ',')} км`
    : `${Math.round(m)} м`;
}

function gmFmtSec(sec) {
  return sec < 60 ? `${Math.round(sec)} с`
    : `${Math.floor(sec / 60)}:${String(Math.round(sec) % 60).padStart(2, '0')}`;
}

function workoutTimeRange([a, b]) {
  return a === b ? gmFmtSec(a) : `${gmFmtSec(a)}–${gmFmtSec(b)}`;
}

// #143: сравниваем границы до округления. «За» явно задаёт время,
// «/км» и «в темпе» явно задают темп.
function workoutReadings(match, meters) {
  const [, prefix, first, last, perKm] = match;
  const values = [workoutSeconds(first), workoutSeconds(last || first)].sort((a, b) => a - b);
  const pace = prefix !== 'за' && values[0] >= WORKOUT_PACE_MIN && values[1] <= WORKOUT_PACE_MAX;
  const converted = meters && values.map(t => t * 1000 / meters);
  const time = converted && !perKm && prefix !== 'в темпе' && (prefix === 'за'
    ? values[0] > 0 : meters !== 1000 && converted[0] > 180 && converted[1] <= 420);
  if (!pace && !time) return { broken: true };
  const segment = time && { pace: converted.map(Math.round), segSec: values };
  return {
    pace: pace ? values : segment.pace,
    segSec: !pace ? values : null,
    alternative: pace && segment,
    needsRest: !prefix && !last && !perKm,
  };
}

function _wNum(v) { return parseFloat(String(v).replace(',', '.')); }

// Общий объём в начале, если дальше есть серия: «9 км:», «10 км (3×2 км…)»,
// «14–16 км: 3×3 км…» — не этап (решение 3).
function _wStripVolume(s) {
  const m = s.match(/^\d+(?:[.,]\d+)?(?:\s*[-–—]\s*\d+(?:[.,]\d+)?)?\s*(?:км|km)(?![а-яa-z])\s*(?=[:(])/i);
  if (!m) return s;
  const rest = s.slice(m[0].length).trim();
  const wrapped = rest.match(/^\((.*)\)$/);
  return (wrapped ? wrapped[1] : rest.replace(/^:\s*/, '')).trim();
}

// Разделители фрагментов — «,», «+», «;»; скобки не разрезаем: «(пульс 162–168)»
// остаётся рядом с серией. Запятая между цифрами — десятичная, не граница
// (ревью 2, замечание 15): «10,5 км», «5×1,5 км».
function _wSplit(s) {
  const out = [];
  let start = 0, depth = 0;
  function add(end) {
    const fragment = s.slice(start, end).trim();
    if (fragment) out.push({ fragment, text: _wNormForSteps(fragment) });
    start = end + 1;
  }
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch === '(') depth++;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    const decimal = ch === ',' && /\d/.test(s[i - 1]) && /\d/.test(s[i + 1]);
    if (depth === 0 && !decimal && ',;+'.includes(ch)) add(i);
  }
  add(s.length);
  return out;
}

// «трусц…» в отдыхе → recovery, «стоя» → rest, иначе pause (решение 3).
function _wRestType(s) {
  return /трусц/.test(s) ? 'recovery' : /стоя/.test(s) ? 'rest' : 'pause';
}

function _wBroken(parts) {
  return parts.broken || /[а-яa-z0-9]/.test(parts.residue);
}

/** Цель, цитата темпа и отдых из куска текста. Всё неопознанное уходит в
 *  residue; цифры или буквы в нём — фрагмент не опознан. */
function _wStepParts(s, extraSkip, series) {
  const out = { pace: null, hr: null, quote: null, rest: null, residue: '' };
  let residue = s;
  // Отдых в хвосте: «через 2:00», «пауза 2:30», «отдых 90 с», «/ 2 мин»,
  // «через 400 м трусцой», «(отдых 90 с)». Границы слов — через а-я: \b
  // кириллицу не видит.
  const restStart = residue.match(
    /(?<![а-яa-z])(?:через|пауза|отдых|отд\.?)(?![а-я])\s*[:]?\s*|\s+\/(?!км)\s*|(?<![а-я])трусц[а-я]*\s+/);
  if (restStart) {
    // at — позиция маркера в исходной строке: вид отдыха определяется вместе
    // с маркером («трусцой 2 мин» — восстановление; ревью 5, замечание 20).
    out.rest = { at: restStart.index,
      content: residue.slice(restStart.index + restStart[0].length)
        .replace(/^[()\s]+|[()\s]+$/g, '') };   // отдых бывает и в скобках
    residue = residue.slice(0, restStart.index);
  }
  const pace = residue.match(/(?<![а-я\d:])(?:(по|в темпе|за|@)\s*)?(\d{1,2}:[0-5]\d)(?:\s*[-–—]\s*(\d{1,2}:[0-5]\d))?(?:\s*((?:мин)?\/км))?/);
  if (pace) {
    if (!series && !['по', 'в темпе'].includes(pace[1])) return { ...out, broken: true };
    Object.assign(out, workoutReadings(pace, series?.m));
    if (out.broken) return out;
    residue = residue.replace(pace[0], ' ');
  }
  // Темп словами: цифр нет, показывается цитатой.
  const quote = residue.match(
    /(?<![а-я])в темпе(?!\s*\d{1,2}:)(?:\s+(?:(?:гонк|старт|забег|марафонск|полумарафонск|соревновательн|сво)[а-я]*|[мтип](?![а-я])))?|(?<![а-я])в (?:марафонск|полумарафонск|гоночн|соревновательн|сво)[а-я]* темпе(?!\s*\d{1,2}:)|(?<![а-я])порог(?![а-я])/);
  if (quote) {
    out.quote = quote[0].trim().replace(/^(в темпе )([мтип])$/, (_, prefix, letter) => prefix + letter.toUpperCase());
    residue = residue.replace(quote[0], ' ');
  }
  // Пульс: «пульс 162–168», «ЧСС 162-168», «пульс до 145», «(166–172)».
  const hr = residue.match(
    /(?<![а-я])(?:пульс|чсс)(?![а-я])\s*[:]?\s*(до\s+)?(\d{2,3})(?:\s*[-–—]\s*(\d{2,3}))?|\(\s*(до\s+)?(\d{2,3})\s*[-–—]\s*(\d{2,3})\s*\)/);
  if (hr) {
    // «до 145» — только верхняя граница; одиночный пульс без «до» — точное
    // значение, а не верхняя граница (ревью 1, замечание 5). «до 140–150» —
    // верхняя граница B, нижняя не выдумывается (ревью 2, замечание 5).
    const up = !!(hr[1] || hr[4]);
    const a = +(hr[2] ?? hr[5]);
    const b = (hr[3] ?? hr[6]) != null ? +(hr[3] ?? hr[6]) : null;
    if (a < 60 || a > 220 || (b != null && (b < 60 || b > 220))) return { ...out, broken: true };
    out.hr = up ? [null, b ?? a] : b != null ? [Math.min(a, b), Math.max(a, b)] : [a, a];
    residue = residue.replace(hr[0], ' ');
  }
  // Длина: километры, минуты, метры, секунды.
  const km = residue.match(/(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:км|km)(?![а-яa-z])/);
  const minutes = residue.match(/(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:мин|min)(?![а-я])/);
  const meters = residue.match(/(?<![\d.,])(\d+(?:[.,]\d+)?)\s*м(?![а-я])/);
  const secs = residue.match(/(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:с|сек|sec)(?![а-яa-z])/);
  const taken = km ?? minutes ?? meters ?? secs;
  if (taken) {
    const v = _wNum(taken[1]);
    out.duration = km ? { m: Math.round(v * 1000) }
      : minutes ? { sec: Math.round(v * 60) }
      : meters ? { m: Math.round(v) } : { sec: Math.round(v) };
    residue = residue.replace(taken[0], ' ');
  }
  residue = residue.replace(_W_SKIP_RE, ' ');
  if (extraSkip) residue = residue.replace(extraSkip, ' ');
  out.residue = residue;
  return out;
}

// Отдых серии: «через 400 м трусцой», «/ 2 мин», «пауза 2:00», «трусца 2:30»,
// «через 2:00 трусцой», «отдых 2:00 стоя», «через 400 м по 6:00» (цель отдыха
// не теряется — ревью 2, замечание 14). Маркер вида может повторяться
// («/ пауза …»). Время в «через 2:00» — это не темп, границы не проверяем.
function _wRestFromContent(content) {
  let trimmed = content.trim();
  while (1) {   // «/ пауза 400 м трусца» — маркер отдыха повторно
    const again = trimmed.match(
      /^(?:через|пауза|отдых|отд\.?)(?![а-я])\s*[:]?\s*|^\s*\/\s*|^трусц[а-я]*\s+/);
    if (!again) break;
    trimmed = trimmed.slice(again[0].length).trim();
  }
  // «за 2:30» — время отдыха, вырезаем до разбора, чтобы остаток был опознан.
  const behind = trimmed.match(/(?<![а-я])за\s+(\d{1,2}:[0-5]\d)(?![\d:])/);
  if (behind) trimmed = trimmed.replace(behind[0], ' ').trim();
  // Время и вид рядом: «2:00 трусцой» — время отдыха и его вид.
  const timeMatch = trimmed.match(/^(\d{1,2}:[0-5]\d)(?![\d:])/);
  const time = timeMatch
    ? { sec: timeMatch[1].split(':').reduce((a, v) => a * 60 + +v, 0) } : null;
  const parts = time ? { residue: trimmed.slice(timeMatch[0].length).replace(_W_SKIP_RE, ' ') }
    : _wStepParts(trimmed);
  if (_wBroken(parts)) return null;
  // «трусцой за 2:30» при указанном расстоянии: в Garmin восстановление
  // задаётся либо расстоянием, либо временем — не угадываем (решение 3).
  if (behind && parts.duration) return null;
  const duration = parts.duration
    ?? (behind ? { sec: behind[1].split(':').reduce((a, v) => a * 60 + +v, 0) }
               : time);
  if (!duration) return null;
  const target = { pace: parts.pace ?? null, hr: parts.hr ?? null, quote: parts.quote ?? null };
  // Вид отдыха между длиной и целью («пауза 400 м трусцой по 6:30»): цель
  // уходит в вложенный отдых — разбираем его, иначе цель теряется
  // (ревью 2, замечание 14). Маркер отдыха может повториться и в середине
  // («трусцой отдых по 6:30» — ревью 5, замечание 19): спускаемся вглубь,
  // пока находится следующий маркер.
  let lengths = (parts.duration ? 1 : 0) + (behind ? 1 : 0) + (time ? 1 : 0);
  let nestedContent = parts.rest ? parts.rest.content : '';
  while (nestedContent) {
    const nested = _wStepParts(nestedContent);
    if (_wBroken(nested)) return null;
    if (nested.duration) lengths++;
    target.pace = target.pace ?? nested.pace ?? null;
    target.hr = target.hr ?? nested.hr ?? null;
    target.quote = target.quote ?? nested.quote ?? null;
    nestedContent = nested.rest ? nested.rest.content : '';
  }
  // Две длины отдыха («400 м трусцой 2 мин», «трусцой отдых 2 мин») —
  // не угадываем, какая главная (ревью 4, замечание 18; ревью 5, замечание 19).
  if (lengths > 1) return null;
  return {
    type: null, duration,
    target: { pace: target.pace, hr: target.hr },
    quote: target.quote,
  };
}

// Отдых целым фрагментом после серии; вид — по всему фрагменту, «трусцой 2
// мин» — восстановление, а не «вид не сказано» (ревью 1, замечание 5).
function _wRestStep(frag) {
  const content = frag.replace(
    /(?<![а-яa-z])(?:через|пауза|отдых|отд\.?)(?![а-я])\s*[:]?\s*|^\s*\/\s*|(?<![а-я])трусц[а-я]*\s+/, '');
  const rest = _wRestFromContent(content);
  return rest ? { ...rest, type: _wRestType(frag) } : null;
}

// Хвост-отдых без маркера: вид («трусц…», «стоя») или, без вида, ничего
// кроме длины и темпа. Беговые слова («легко», «ускорения», «заминка») —
// не отдых: это отдельный отрезок (ревью 6, замечание 21).
function _wIsRestTailText(s) {
  const probe = String(s)
    .replace(/(?<![а-я])(?:по|в темпе)\s+(\d{1,2}:[0-5]\d)(?:\s*[-–—]\s*(\d{1,2}:[0-5]\d))?(?:\s*(?:мин)?\/км)?/g, ' ')
    .replace(/(?<![\d.,])\d+(?:[.,]\d+)?\s*(?:км|km|мин|min|м|с|сек|sec)(?![а-яa-z])/g, ' ');
  return /трусц|стоя/.test(s) || !/[а-яa-z]/.test(probe);
}

// Отдых серии без слов-маркеров, отдельным фрагментом: «стоя 2 мин»,
// «2 мин стоя», «2 мин трусцой», «400 м трусцой» и голая длина «2 мин» —
// отдых серии, только если фрагмент стоит сразу после неё, у серии ещё
// нет отдыха, у фрагмента нет своего темпа, а длина — до 5 минут или
// меньше 1 км (ревью 6, замечание 21; ревью 7, замечание 22).
// Иначе: «стоя» бегом не бывает — не разобрано; трусца дольше 5 минут
// у серии без отдыха — не угадываем; остальное («10 мин трусцой», «800 м
// по 3:20», «2 км легко») — отдельный бег, как до правки (null).
function _wRestTailStep(frag, lastRepeat, afterSeries) {
  // Названный этап («заминка 10 мин трусцой») — не отдых без маркера:
  // «разминка» и «заминка» — этапы (решение 3), правило отдыха — только
  // для фрагмента без названия (ревью 8, замечание 23).
  if (WORKOUT_WARMUP.test(frag) || WORKOUT_COOLDOWN.test(frag)) return null;
  const parts = _wStepParts(frag);
  if (_wBroken(parts) || !parts.duration || parts.rest
      || !afterSeries || (lastRepeat && lastRepeat.hasRest) || parts.pace
      || !_wIsRestTailText(frag)
      || (parts.duration.m != null && parts.duration.m >= 1000)
      || (parts.duration.sec != null && parts.duration.sec > 300)) {
    if (/стоя/.test(frag)) return _W_UNPARSED;
    if (/трусц/.test(frag) && lastRepeat && !lastRepeat.hasRest
        && parts.duration && parts.duration.sec != null
        && parts.duration.sec > 300) return _W_UNPARSED;
    return null;
  }
  return { type: _wRestType(frag), duration: parts.duration,
    target: { pace: parts.pace, hr: parts.hr }, quote: parts.quote };
}

// Отрезок без названия рядом с серией, разминка и заминка.
function _wStageStep(frag) {
  const type = WORKOUT_WARMUP.test(frag) ? 'warmup'
    : WORKOUT_COOLDOWN.test(frag) ? 'cooldown' : 'run';
  // Название этапа само по себе не остаток: «3 км разм.» — тёплый этап с длиной.
  const parts = _wStepParts(frag,
    /разминк[а-я]*|размин\.|(?<![а-я])(?:разм|зам)(?![а-я])\.?|разогрев[а-я]*|замминк[а-я]*|заминк[а-я]*|замин\./g);
  if (_wBroken(parts)) return null;
  // Бег без длины не опознать: «интервалы», «если нога не болит» — отказ.
  if (type === 'run' && !parts.duration) return null;
  if (parts.rest) return null;    // отдых без серии некуда приложить
  return {
    type, duration: parts.duration ?? null,
    target: { pace: parts.pace, hr: parts.hr }, quote: parts.quote,
  };
}

// Серия «5×1 км», «6×800 м», «3×7 мин», «10×45 с» + цель и отдых рядом.
function _wSeriesStep(frag, readings) {
  const m = frag.match(/(?:^|[^(\d.,а-я])(\d+)\s*×\s*(\d+(?:[.,]\d+)?)(\s*[-–—]\s*(\d+(?:[.,]\d+)?))?\s*(км|km|мин|min|сек|sec|м|с)?/);
  if (!m || m[4]) return null;    // диапазон числа повторов или длины — не угадываем
  if (!m[5]) return null;         // «8×400» без единицы — не угадываем
  const tail = frag.slice(m.index + m[0].length);
  if (/^[а-я0-9×]/.test(tail)) return null;   // единица — часть другого слова
  const value = _wNum(m[2]);
  const duration = m[5] === 'км' || m[5] === 'km' ? { m: Math.round(value * 1000) }
    : m[5] === 'м' ? { m: Math.round(value) }
    : { sec: Math.round(value * (/^с/.test(m[5]) ? 1 : 60)) };
  const prefix = frag.slice(0, m.index);
  const before = prefix.replace(/(?<![а-я])порог(?![а-я])/, ' ');
  const after = _wStepParts(tail, null, duration);
  if (_wBroken(after)) return null;
  if (/[а-яa-z0-9]/.test(before.replace(_W_SKIP_RE, ' ').replace(/[\s()—–.\/:;,*-]/g, ''))) return null;
  const run = { type: 'run', duration, target: { pace: after.pace, hr: after.hr }, quote: after.quote };
  if (!after.pace && before !== prefix) run.quote = 'порог';
  if (after.segSec) run.segSec = after.segSec;
  const rep = { type: 'repeat', count: +m[1], steps: [run], hasRest: !!after.rest };
  if (after.rest) {
    // Непонятый отдых — весь текст не разобран (ревью 1, замечание 4):
    // этап с null в карточке не показываем. Вид — по фрагменту отдыха от
    // маркера: в after.rest.content слова вида («трусцой») уже нет — их съел
    // маркер (ревью 5, замечание 20).
    const rest = _wRestFromContent(after.rest.content);
    if (!rest) return null;
    rep.steps.push({ ...rest, type: _wRestType(tail.slice(after.rest.at)) });
  } else if (after.duration) {
    // Длина в хвосте без маркера — отдых серии («по 4:30 стоя 2 мин»,
    // «…400 м трусцой», «…2 мин»): фрагмент с серией — это и есть «сразу
    // после неё», отдыха у серии ещё нет; длина — до 5 минут или меньше
    // 1 км (ревью 6, замечание 21; ревью 7, замечание 22). Бег («2 км
    // легко», «ускорения 100 м») отдыхом не становится, а длину сверх
    // правила не угадываем — молча терять её нельзя.
    if (!_wIsRestTailText(tail)
        || (after.duration.m != null && after.duration.m >= 1000)
        || (after.duration.sec != null && after.duration.sec > 300)) return null;
    rep.steps.push({ type: _wRestType(tail), duration: after.duration,
      target: { pace: null, hr: null }, quote: null });
    rep.hasRest = true;
  }
  if (after.needsRest || after.alternative) readings.set(rep, after);
  return rep;
}

// Только сведения о пульсе — «пульс 162–168», «ЧСС 162-168», «(166–172)».
function _wIsHrOnly(frag) {
  return /^(?:\(?\s*)?(?:пульс|чсс)(?![а-я])/.test(frag)
    || /^\(\s*\d{2,3}\s*[-–—]\s*\d{2,3}\s*\)$/.test(frag);
}

function _wAttachHr(step, frag) {
  const parts = _wStepParts(frag);
  if (_wBroken(parts) || !parts.hr) return false;
  step.target = { ...step.target, hr: parts.hr };
  return true;
}

// Что уточнить: темп, отдых (у повторов и темповой — решение 2), длина
// разминки и заминки. Отдых с неизвестным видом — «вид отдыха» (ревью 1,
// замечание 6).
function _wMissingSteps(steps, mode) {
  const list = { 'темп': false, 'отдых': false, 'вид отдыха': false,
                 'разминка': false, 'заминка': false };
  for (const s of steps) {
    if (s.type === 'repeat') {
      const run = s.steps[0];
      // Пульс тоже цель: при ней темп у тренера не просят (ревью 1, замечание 6).
      if (!run.target.pace && !run.target.hr) list['темп'] = true;
      if (!s.hasRest) list['отдых'] = true;
      const rest = s.steps[s.steps.length - 1];
      if (rest && rest.type === 'pause') list['вид отдыха'] = true;
    }
    if (s.type === 'run' && mode === 'steady' && !s.target.pace && !s.target.hr) {
      list['темп'] = true;
    }
    // Длину разминки и заминки без числа не просят у длительной (решение 2).
    if (mode !== 'long' && s.type === 'warmup' && !s.duration) list['разминка'] = true;
    if (mode !== 'long' && s.type === 'cooldown' && !s.duration) list['заминка'] = true;
  }
  // Разминка и заминка в просьбе — только у темповой (решение 2,
  // ревью 1, замечание 6); у повторов их длину добавляют как «не указано».
  if (mode === 'repeat') {
    if (steps.some(s => s.type === 'warmup' && !s.duration)) list['разминка'] = true;
    if (steps.some(s => s.type === 'cooldown' && !s.duration)) list['заминка'] = true;
  }
  if (mode === 'steady') {
    if (!steps.some(s => s.type === 'warmup')) list['разминка'] = true;
    if (!steps.some(s => s.type === 'cooldown')) list['заминка'] = true;
  }
  return ['темп', 'отдых', 'вид отдыха', 'разминка', 'заминка'].filter(w => list[w]);
}

// Один выбор для всех неоднозначных серий; остальные шаги одинаковы.
function workoutSeriesResult(steps, readings) {
  const result = list => ({ status: 'steps', steps: list, missing: _wMissingSteps(list, 'repeat') });
  let ambiguous = false;
  for (const [rep, info] of readings) {
    if (info.needsRest && !rep.hasRest) return workoutFailure(info.fragment);
    if (info.alternative) ambiguous = true;
  }
  if (!ambiguous) return result(steps);
  const options = [false, true].map(asTime => {
    const labels = [];
    const list = steps.map(rep => {
      const alt = readings.get(rep)?.alternative;
      if (!alt) return rep;
      const [run, ...rest] = rep.steps;
      const pace = asTime ? alt.pace : run.target.pace;
      const label = workoutTimeRange(pace) + ' мин/км';
      labels.push(asTime ? `${gmFmtM(run.duration.m)} за ${workoutTimeRange(alt.segSec)} (${label})`
        : 'Темп ' + label);
      const selected = { ...run, target: { ...run.target, pace }, paceChosen: true };
      if (asTime) selected.segSec = alt.segSec;
      return { ...rep, steps: [selected, ...rest] };
    });
    return { label: labels.join('; '), result: result(list) };
  });
  return { status: 'choice', kind: 'time', options };
}

// Правила 3: серия N×M или тип «интервалы» → разбор по фрагментам.
function _wParseSeriesWorkout(frags) {
  const steps = [];
  const readings = new Map();
  let lastRepeat = null;
  let afterSeries = false;   // предыдущий разобранный фрагмент — серия
  let warmup = false, cooldown = false;
  for (const { text: frag, fragment } of frags) {
    const pending = readings.get(lastRepeat);
    const missingRest = pending?.needsRest && !lastRepeat.hasRest;
    const failed = () => workoutFailure(missingRest ? pending.fragment : fragment);
    if (/^(?:через|пауза|отдых|отд)(?![а-я])|^\s*\//.test(frag) || /^трусц[а-я]*\s+\d/.test(frag)) {
      // Отдых относится к серии, после которой стоит (решение 3).
      if (!lastRepeat) return _W_UNPARSED;
      const rest = _wRestStep(frag);
      if (!rest) return failed();
      lastRepeat.steps.push(rest);
      lastRepeat.hasRest = true;
      continue;
    }
    if (_wIsHrOnly(frag)) {
      if (!lastRepeat) return _W_UNPARSED;
      if (!_wAttachHr(lastRepeat.steps[0], frag)) return failed();
      continue;
    }
    const rep = _wSeriesStep(frag, readings);
    if (rep) {
      if (missingRest) return failed();
      if (readings.has(rep)) readings.get(rep).fragment = fragment;
      steps.push(rep);
      lastRepeat = rep;
      afterSeries = true;
      continue;
    }
    // Отдых серии без маркера — по правилу в _wRestTailStep: только сразу
    // после серии, без отдыха у серии, без своего темпа и с длиной до
    // 5 минут или меньше 1 км (ревью 6, замечание 21; ревью 7, 22).
    const tailRest = _wRestTailStep(frag, lastRepeat, afterSeries);
    if (tailRest === _W_UNPARSED) return failed();
    if (tailRest) {
      lastRepeat.steps.push(tailRest);
      lastRepeat.hasRest = true;
      continue;
    }
    const stage = _wStageStep(frag);
    if (!stage) return failed();
    if (stage.type === 'warmup') warmup = true;
    if (stage.type === 'cooldown') cooldown = true;
    steps.push(stage);
    afterSeries = false;   // между серией и следующим фрагментом стоит этап
  }
  if (!steps.some(s => s.type === 'repeat')) return _W_UNPARSED;
  // Разминка и заминка без длины в тексте — этапы «не указано» (решение 2).
  if (!warmup) steps.unshift({ type: 'warmup', duration: null, target: { pace: null, hr: null }, quote: null });
  if (!cooldown) steps.push({ type: 'cooldown', duration: null, target: { pace: null, hr: null }, quote: null });
  return workoutSeriesResult(steps, readings);
}

// Правила 4–5: один отрезок; диапазон расстояния — выбор человека.
function _wParseSingleWorkout(frags, kind, forceStage) {
  const rangeRe = /(?<![\d.,])(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:км|km)(?![а-яa-z])/;
  const part = frags.find(f => rangeRe.test(f.text));
  if (part) {
    if (forceStage || frags.filter(f => rangeRe.test(f.text)).length > 1) return _W_UNPARSED;
    const range = part.text.match(rangeRe);
    if (rangeRe.test(part.text.slice(range.index + range[0].length))) return _W_UNPARSED;
    const options = [range[1], range[2]].map(num => {
      // Подстановка касается только разбора; исходный срез остаётся для отказа.
      const selected = { ...part, text: part.text.replace(range[0], num + ' км') };
      return { label: num.replace('.', ',') + ' км',
        result: _wParseSingleWorkout(frags.map(f => f === part ? selected : f), kind, true) };
    });
    return { status: 'choice', kind: 'range', options };
  }
  const steps = [];
  let runs = 0, run = null, finish = null;
  for (const { text: frag, fragment } of frags) {
    const last = frag.match(/^последние\s+(\d+(?:[.,]\d+)?)\s*(?:км|km)?\s+(.+)$/);
    if (last) {
      if (finish || !run?.duration.m) return _W_UNPARSED;
      finish = _wStageStep(`${last[1]} км ${last[2]}`);
      if (finish?.type !== 'run' || !(finish.target.pace || finish.target.hr || finish.quote)) return workoutFailure(fragment);
      if (!finish.duration.m || finish.duration.m >= run.duration.m) return _W_UNPARSED;
      run.duration.m -= finish.duration.m;
      steps.push(finish);
      continue;
    }
    if (_wIsHrOnly(frag)) {
      if (!run) return _W_UNPARSED;
      if (!_wAttachHr(finish || run, frag)) return workoutFailure(fragment);
      continue;
    }
    const stage = _wStageStep(frag);
    if (!stage) return workoutFailure(fragment);
    if (stage.type === 'run') { runs++; run = stage; }
    steps.push(stage);
  }
  if (runs !== 1) return _W_UNPARSED;
  // Одно расстояние без цели и других фрагментов — карточки нет (правило 5),
  // если человек сам не выбрал этот вариант.
  if (kind === 'long' && steps.length === 1 && !run.target.pace && !run.target.hr
      && !run.quote && !forceStage) return _W_NONE;
  const missing = _wMissingSteps(steps, kind);
  if (finish && kind === 'long' && !finish.target.pace && !finish.target.hr) missing.unshift('темп');
  return { status: 'steps', steps, missing };
}

// #143: снимаем точку только на границе дня или варианта. У старых
// сокращений «размин.» и «замин.» точка нужна для распознавания этапа.
function workoutWithoutFinalPeriod(text) {
  return text.trim().replace(/(?<!размин|замин)\.$/i, '').trimEnd();
}

/** Разбор текста дня на этапы (design, решение 2). Контракт — таблица
 *  примеров в tests/test_frontend_sanity.py (задача 1.1). */
function workoutSteps(text) {
  const full = workoutWithoutFinalPeriod(workoutDisplay(text));
  if (!full || workoutKind(full) === 'race') return _W_NONE;
  // Правило 2: запасной вариант «Б: …» — выбирает человек.
  const variant = full.match(/\(\s*б\s*:\s*(.+?)\)\s*$|(?:^|[,;+]\s*)б\s*:\s*(.+)$/i);
  if (variant) {
    const main = workoutWithoutFinalPeriod(full.slice(0, variant.index).trimEnd().replace(/[(,;+]$/, ''));
    const body = workoutWithoutFinalPeriod(variant[1] ?? variant[2]);
    const options = [
      { label: main || 'основной вариант', result: _wParseBody(main) },
      { label: 'Б: ' + body, result: _wParseBody(body) },
    ].flatMap(o => o.result.kind === 'time' ? o.result.options.map(opt => ({
      label: o.label + ' — ' + opt.label.replace(/^Темп /, 'темп '), result: opt.result,
    })) : [o]);
    if (options.some(o => o.result.status === 'choice')) return _W_UNPARSED;
    return { status: 'choice', kind: 'variant', options };
  }
  return _wParseBody(full);
}

// Небеговую нагрузку отделяем только целым фрагментом, до определения типа.
function _wParseBody(text) {
  const fragments = _wSplit(text);
  const isExtra = p => /^(?:сила|силовая|офп|сфп|растяжка|йога|мобильность)(?:\s+\d+(?:[.,]\d+)?\s*(?:мин|минут[ыа]?|ч|час|часа|часов|с|сек)\.?)?$/.test(p.text);
  const extras = fragments.filter(isExtra).map(p => p.fragment);
  let parts = fragments.filter(p => !isExtra(p));
  const full = extras.length ? parts.map(p => p.fragment).join(', ') : text;
  const kind = workoutKind(full);
  if (!full || kind === 'race') return _W_NONE;
  if (/\(\s*б\s*:\s*(.+?)\)\s*$|(?:^|[,;+]\s*)б\s*:\s*(.+)$/i.test(full)) return _W_UNPARSED;
  let result;
  if (/\d\s*×\s*\d/.test(full) || kind === 'intervals') {
    const body = _wStripVolume(full);
    if (body !== full) {
      // После снятия общего объёма видна и ОФП в скобках или за двоеточием.
      // Вставляем её после нагрузок, стоявших перед общим объёмом.
      const inner = _wSplit(body);
      extras.splice(fragments.indexOf(parts[0]), 0, ...inner.filter(isExtra).map(p => p.fragment));
      parts = inner.filter(p => !isExtra(p));
    }
    result = _wParseSeriesWorkout(parts);
  } else if (kind === 'steady' || kind === 'long') result = _wParseSingleWorkout(parts, kind);
  else return _W_NONE;
  if (extras.length) {
    const results = result.options?.map(o => o.result) || [result];
    for (const item of results) if (item.status === 'steps') item.extras = extras;
  }
  return result;
}

// ── /Разбор текста дня на этапы (#134) ───────────────────────────────────────

// Отметка факта у дня — значком и словом (#94). Только у прошедших и текущей
// недели: у будущих факта быть не может, и прочерки там читались бы как
// пропуски. Сегодняшний и будущие дни текущей недели ещё не пропущены.
function dayFactHtml(day, past) {
  if (!day || !past) return '';
  if (day.status === 'done')
    return `<span class="pd-fact pd-done">✓ ${km1(day.actual_km)}</span>`;
  if (day.status === 'missed' && day.date < localIso(new Date()))
    return `<span class="pd-fact pd-missed">− пропущено</span>`;
  if (day.status === 'extra')
    return `<span class="pd-fact pd-extra" title="Не было в плане">+${km1(day.actual_km)} вне плана</span>`;
  return '';
}

// Плашка типа тренировки дня (#94); тип не распознан — пусто.
function workoutKindHtml(text) {
  const kind = workoutKind(text);
  return kind ? `<span class="kind kind-${kind}">${Object.fromEntries(WORKOUT_KINDS)[kind]}</span>` : '';
}

// Плановый объём недели. «≥32» — точный объём из текста плана не вывести,
// показана нижняя граница. Это свойство записи в плане, а не выполнения.
function plannedKmLabel(week) {
  return week.planned_km
    ? `${week.complete ? '' : '≥'}${km1(week.planned_km)}`
    : (week.complete ? '' : '?');
}

// Сводка недель до текущей для свёрнутой строки (#94). План — с «≥», если
// среди недель есть неточная; процент — только по неделям с точным планом,
// иначе неточная неделя занизила бы его знаменатель.
function pastWeeksSummary(weeks) {
  const sum = (list, key) => list.reduce((s, w) => s + (Number(w[key]) || 0), 0);
  const exact = weeks.filter(w => w.complete && w.planned_km);
  const planned = sum(weeks, 'planned_km');
  return {
    actual: sum(weeks, 'actual_km'),
    planned: planned ? `${weeks.some(w => !w.complete) ? '≥' : ''}${km1(planned)}` : '',
    pct: exact.length && sum(exact, 'planned_km')
      ? Math.round(sum(exact, 'actual_km') / sum(exact, 'planned_km') * 100) : null,
  };
}

// Строки таблицы плана с план/фактом. Зависит только от аргументов, поэтому
// ею же рисуется план спортсмена на экране тренера (#44).
//   plan  — недели плана; weeks — недели compliance или null; cw — индекс текущей;
//   weather — ответ /weather или null (#72);
//   onDay — имя обработчика нажатия на день (правка), onView — нажатие на день
//   с прогнозом без права правки; без обоих дни только для чтения (#94);
//   pastOpen, onTogglePast — раскрыты ли прошедшие недели и имя переключателя.
function planViewRowsHtml(plan, weeks, cw, weather, { onDay, onView, pastOpen, onTogglePast } = {}) {
  const wx = weatherByDate(weather);
  const today = localIso(new Date());
  const label = Object.fromEntries(PLAN_DAYS);

  const kmCell = (week, i) => {
    if (!week) return '<td class="pc-km"></td>';
    const planned = plannedKmLabel(week);
    const reasons = [];
    if (week.unparsed) reasons.push(`интервалы или время (${Number(week.unparsed)})`);
    if (week.approx) reasons.push(`диапазон (${Number(week.approx)})`);
    const why = reasons.length ? ` — ${reasons.join(', ')}` : '';
    // «Минимум», а не «прогноз»: число ошибается только в одну сторону,
    // и на этой односторонности всё держится.
    const title = week.complete ? ''
      : week.planned_km
        ? ` title="Минимум по плану: ${km1(week.planned_km)} км. Точнее из текста не вывести${why}."`
        : ` title="Объём из текста плана не вывести${why}."`;
    if (i > cw)
      return `<td class="pc-km"><div class="km-main"${title}>${planned}</div>`
        + `${planned ? '<div class="km-sub">по плану</div>' : ''}</td>`;
    const over = week.complete && week.delta_km > 0;
    const color = week.complete ? (over ? 'var(--c-blue)' : 'var(--c-accent)') : 'var(--text-muted)';
    const pct = i < cw && week.pct !== null ? ` · ${Number(week.pct)}%` : '';
    return `<td class="pc-km"><div class="km-main" style="color:${color}">${km1(week.actual_km)}</div>`
      + `${planned ? `<div class="km-sub"${title}>из ${planned}${pct}</div>` : ''}</td>`;
  };

  const dayCell = (r, i, f, day, past) => {
    const text = r[f] || '';
    const forecast = day ? wx[day.date] : null;
    const isToday = day && day.date === today;
    const body = `<span class="sr-only">${label[f]}, неделя ${escapeHtml(r.w ?? i + 1)}: </span>`
      + workoutKindHtml(text)
      + `<span class="pd-text${text ? '' : ' pd-rest'}">${escapeHtml(text) || 'отдых'}</span>`
      + dayFactHtml(day, past) + wxCellShortHtml(forecast);
    const cls = `pd${isToday ? ' today' : ''}`;
    const handler = onDay || (forecast && onView);
    // data-day и data-week — возврат фокуса после закрытия листа (решение 7).
    const dayAttrs = handler ? ` data-day="${f}" data-week="${escapeHtml(r.w ?? i + 1)}"` : '';
    return handler
      ? `<td class="pd-cell"><button type="button" class="${cls}"${dayAttrs} onclick="${handler}(${i},'${f}')">${body}</button></td>`
      : `<td class="pd-cell"><div class="${cls}">${body}</div></td>`;
  };

  // Недели до текущей сворачиваются в одну строку — только у датированного
  // плана: без дат «прошедшие» недели угаданы (#94).
  const collapse = !!(weeks && onTogglePast && cw > 0);
  let pastRow = '';
  if (collapse) {
    const s = pastWeeksSummary(weeks.slice(0, cw));
    const first = escapeHtml(plan[0].w ?? 1), last = escapeHtml(plan[cw - 1].w ?? cw);
    const what = cw === 1 ? `Неделя ${first} пройдена` : `Недели ${first}–${last} пройдены`;
    const km = `${km1(s.actual)}${s.planned ? ` из ${s.planned}` : ''} км${s.pct !== null ? ` · ${s.pct}%` : ''}`;
    pastRow = `<tr class="pt-past"><td colspan="${PLAN_COLSPAN}">
      <button type="button" class="pt-past-btn" onclick="${onTogglePast}()" aria-expanded="${pastOpen ? 'true' : 'false'}">
        <span class="pt-chev" aria-hidden="true">›</span><span class="pt-what">${what}</span>
        <span class="pt-km">${km}</span><span class="pt-act">${pastOpen ? 'Свернуть' : 'Показать'}</span>
      </button></td></tr>`;
  }

  return pastRow + plan.map((r, i) => {
    if (collapse && !pastOpen && i < cw) return '';
    const week = weeks ? weeks[i] : null;
    const past = i <= cw;
    const byField = {};
    (week?.days || []).forEach(d => { byField[d.field] = d; });
    const dates = [r.start, r.end].filter(Boolean).map(escapeHtml).join('–');
    return `
    <tr class="${i === cw ? 'current-week' : ''} ${r.type === 'race' ? 'race-week' : ''}">
      <td class="pc-week"><div class="wk-n">${escapeHtml(r.w ?? i + 1)}</div><div class="wk-dates">${dates}</div>${
        i === cw ? '<span class="wk-now">сейчас</span>' : ''}</td>
      <td class="pc-phase"><span class="badge ${PLAN_BADGE[r.type] || ''}">${PLAN_TYPE_LABEL[r.type] || escapeHtml(r.type || '')}</span>${
        r.accent ? `<div class="wk-focus">${escapeHtml(r.accent)}</div>` : ''}</td>
      ${kmCell(week, i)}
      ${PLAN_DAYS.map(([f]) => dayCell(r, i, f, byField[f], past)).join('')}
    </tr>`;
  }).join('');
}

// ── План неделей (#48): на телефоне вместо таблицы ──
let planWeekIdx = null;       // null — показывать текущую неделю
let planWeekPlanId = null;    // для какого плана выбран planWeekIdx

function renderPlanWeek() {
  const el = document.getElementById('plan-week');
  // Конструктор и пустой план остаются в таблице: пустой список её и показывает
  if (planEditMode || !PLAN?.length) { el.innerHTML = ''; return; }
  if (planWeekPlanId !== activePlanId()) { planWeekIdx = null; planWeekPlanId = activePlanId(); }
  const cw = getCurrentWeek();
  const idx = Math.max(0, Math.min(PLAN.length - 1, planWeekIdx ?? cw));
  el.innerHTML = planWeekHtml(PLAN, compliantWeeks(), cw, idx,
    { onStep: 'planWeekStep', onToday: 'planWeekToday', onDay: 'openDaySheet', weather: WEATHER });
}

function planWeekStep(delta) {
  planWeekIdx = (planWeekIdx ?? getCurrentWeek()) + delta;
  renderPlanWeek();
}
function planWeekToday() { planWeekIdx = null; renderPlanWeek(); }

// Одна неделя списком дней. Как и planViewRowsHtml, зависит только от
// аргументов: тем же кодом план спортсмена смотрит и правит тренер (#62).
//   onStep, onToday, onDay — имена обработчиков «‹ ›», «К текущей неделе» и
//   тапа по дню; без onDay дни только для просмотра.
//   onView — тап по дню без права правки: открывает лист ради погоды (#72);
//   weather — ответ /weather или null.
function planWeekHtml(plan, weeks, cw, idx, { onStep, onToday, onDay, onView, weather }) {
  const wx = weatherByDate(weather);
  const r = plan[idx];
  const week = weeks ? weeks[idx] : null;
  const past = idx <= cw;
  const today = localIso(new Date());
  const label = Object.fromEntries(PLAN_DAYS);
  const byField = {};
  (week?.days || []).forEach(d => { byField[d.field] = d; });
  // Дни идут по датам, а не по колонкам таблицы: неделя плана вс→сб
  // начинается с воскресенья. Без дат остаётся порядок колонок.
  const fields = PLAN_DAYS.map(([f]) => f);
  // У строки короче семи дней части колонок нет в её датах — они в конце.
  if (week) fields.sort((a, b) => (byField[a]?.date || '9').localeCompare(byField[b]?.date || '9'));

  const planned = week ? plannedKmLabel(week) : '';
  const km = !week ? '' : past
    ? `${km1(week.actual_km)} / ${planned || '—'} км`
    : (planned ? `${planned} км` : '');

  const rows = fields.map(f => {
    const day = byField[f];
    const date = day ? `${day.date.slice(8)}.${day.date.slice(5, 7)}` : '';
    const forecast = day ? wx[day.date] : null;
    const handler = onDay ? onDay : (forecast && onView);
    // День, который можно открыть — кнопка: открывается и с клавиатуры (#134).
    // Внутри кнопки только строчные элементы; нажать нельзя — прежний div.
    const tag = handler ? 'button' : 'div';
    const open = handler ? ` onclick="${handler}(${idx},'${f}')"` : '';
    // Сегодняшний и будущие дни текущей недели не пропущены — это решает dayFactHtml
    return `<${tag} class="pw-day${day && day.date === today ? ' today' : ''}"${open} data-day="${f}">
        <span class="pw-dow">${label[f]}<span>${escapeHtml(date)}</span></span>
        <span class="pw-text">${workoutKindHtml(r[f])}${escapeHtml(r[f] || '') || '<span class="pw-rest">—</span>'}${wxShortHtml(forecast)}</span>
        <span class="pw-fact">${dayFactHtml(day, past)}</span>
      </${tag}>`;
  }).join('');

  return `
    <div class="pw-head">
      <button class="btn-sm" onclick="${onStep}(-1)"${idx === 0 ? ' disabled' : ''} aria-label="Предыдущая неделя">‹</button>
      <div class="pw-title">Неделя ${escapeHtml(r.w ?? idx + 1)} <span>из ${plan.length}</span>
        <div class="pw-dates">${escapeHtml(r.start ?? '')} – ${escapeHtml(r.end ?? '')}</div>
      </div>
      <button class="btn-sm" onclick="${onStep}(1)"${idx === plan.length - 1 ? ' disabled' : ''} aria-label="Следующая неделя">›</button>
    </div>
    <div class="pw-meta">
      <span><span class="badge ${PLAN_BADGE[r.type] || ''}">${PLAN_TYPE_LABEL[r.type] || escapeHtml(r.type || '')}</span>
        <span class="pw-accent">${escapeHtml(r.accent ?? '')}</span></span>
      <span class="pw-km">${km}</span>
    </div>
    <div class="pw-days">${rows}</div>
    ${idx !== cw ? `<button class="btn-sm pw-today" onclick="${onToday}()">К текущей неделе</button>` : ''}`;
}

// ── Правка одного дня (#48): конструктора на телефоне нет, день правится в листе ──
let dayEdit = null;   // { idx, field, was } — открытая ячейка и её текст на момент открытия

// Сообщение в листе дня — блок состояния, как в разделе «ИИ-тренер»
// (решение 5, ревью 1, замечание 12). kind — '' | 'error' | 'warn' | 'done'.
function daySheetNote(text, kind) {
  const el = document.getElementById('day-sheet-msg');
  if (!el) return;
  if (!text) {
    el.textContent = '';
    el.style.display = 'none';
    return;
  }
  el.className = 'ai-state ' + kind;
  el.innerHTML = `<span aria-hidden="true">${kind === 'done' ? '✓' : '⚠'}</span>`
    + `<div>${escapeHtml(text)}</div>`;
  el.style.display = '';
}

// Сообщение в листе тренера — как до #134: текст и цвет (ревью 2, замеч. 16).
function dayNote(text, isError = false, id = 'day-sheet-msg') {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text;
  el.style.color = isError ? 'var(--c-danger)' : '';
  el.style.display = text ? 'inline' : 'none';
}

// Заголовок листа дня (#94): день недели, дата, если план датирован, и неделя —
// «Чт, 26 ноября · неделя 6». Общий у спортсмена и тренера.
const MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля',
                    'августа', 'сентября', 'октября', 'ноября', 'декабря'];
function daySheetTitle(weeks, idx, field, weekLabel) {
  const day = (((weeks || [])[idx] || {}).days || []).find(d => d.field === field);
  const date = day ? localDate(day.date) : null;
  return `${Object.fromEntries(PLAN_DAYS)[field]}${
    date ? `, ${date.getDate()} ${MONTHS_GEN[date.getMonth()]}` : ''} · неделя ${weekLabel}`;
}

function openDaySheet(idx, field) {
  if (planEditMode || !PLAN || !PLAN[idx]) return;
  const r = PLAN[idx];
  // Лист открывается для чтения; правка — отдельной кнопкой (решение 4).
  dayEdit = { idx, field, was: r[field] || '', mode: 'read', choice: null, notice: null, saved: false };
  // Поле правки не помнит прежний день (ревью 1, замечание 2).
  document.getElementById('day-sheet-text').value = dayEdit.was;
  renderDaySheet();
  showDayReadDom();   // каким бы режимом лист ни закрыли — открытие в чтении
  document.getElementById('day-sheet').classList.add('active');
  setDaySheetInert(true);   // остальное приложение фокус не получает (решение 7)
  document.querySelector('#day-sheet .day-x').focus();
}

// Вход в лист дня с «Сегодня» (4.1): после закрытия остаёмся на «Сегодня».
// Пустой день тоже открывается — «Вписать тренировку» (ревью 1, замечание 7).
function openTodaySheet() {
  const field = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'][new Date().getDay()];
  const cw = getCurrentWeek();
  if (!PLAN || !PLAN[cw] || PLAN[cw][field] == null) return;
  if (planEditMode) return;
  const r = PLAN[cw];
  dayEdit = { idx: cw, field, was: r[field] || '', mode: 'read', choice: null,
              notice: null, saved: false, from: 'today' };
  renderDaySheet();
  document.getElementById('day-sheet').classList.add('active');
  setDaySheetInert(true);
  document.querySelector('#day-sheet .day-x').focus();
}

function closeDaySheet(event) {
  if (event && event.target !== document.getElementById('day-sheet')) return;
  const sheet = document.getElementById('day-sheet');
  if (!sheet.classList.contains('active')) return;
  const field = dayEdit?.field, from = dayEdit?.from;
  const weekNo = dayEdit && PLAN && PLAN[dayEdit.idx] ? (PLAN[dayEdit.idx].w ?? dayEdit.idx + 1) : null;
  sheet.classList.remove('active');
  setDaySheetInert(false);
  dayEdit = null;
  // Фокус возвращается туда, откуда лист открыли (решение 7): вход с
  // «Сегодня» — на строку входа, из списка — на день по data-day (ищется
  // заново, не по ссылке; у кнопки в таблице — та же неделя, ревью 1,
  // замечание 8), не найден — активная вкладка.
  const week = weekNo;
  const day = from !== 'today' && field && [
    document.querySelector(`#plan-week .pw-day[data-day="${field}"]`),
    document.querySelector(`.pd[data-day="${field}"][data-week="${week}"]`),
  ].find(el => el && el.offsetParent !== null);
  (day || (from === 'today' && document.getElementById('today-open-btn'))
    || document.querySelector('.nav-btn.active, .tabbar-btn.active'))?.focus?.();
  checkPlanFresh();   // #133: лист закрыт — введённого больше нет, план сверяется снова
}

// Пока лист открыт, экран и нижняя панель фокус не получают (решение 7).
function setDaySheetInert(on) {
  document.querySelectorAll('.app, .tabbar').forEach(el => { el.inert = on; });
}

// Esc закрывает лист в любом режиме, введённое теряется — как нажатие мимо.
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || !dayEdit) return;
  closeDaySheet();
});

// «Изменить тренировку»: тот же лист переключается на правку (решение 4).
// Видно только шапку и форму (макет #edit): чтение скрывается целиком.
function openDayEdit() {
  if (!dayEdit || dayEdit.mode === 'edit') return;
  dayEdit.mode = 'edit';
  document.getElementById('day-sheet-text').value = dayEdit.was;
  dayNote('');
  document.getElementById('day-edit-block').hidden = false;
  document.getElementById('day-scroll').style.display = 'none';
  document.getElementById('day-foot').style.display = 'none';
  document.getElementById('day-sheet-text').focus();
}

// «Отмена» и сохранение без изменений возвращают к чтению (решение 4).
function cancelDayEdit() {
  if (!dayEdit || dayEdit.mode !== 'edit') return;
  toDayRead();
}

function toDayRead() {
  dayEdit.mode = 'read';
  renderDaySheet();
  showDayReadDom();
  checkPlanFresh();   // возврат к чтению — план сверяется снова (#133)
}

// Видимость чтения и правки не зависит от истории листа (ревью 1, замечание 2).
function showDayReadDom() {
  document.getElementById('day-edit-block').hidden = true;
  document.getElementById('day-scroll').style.display = '';
  document.getElementById('day-foot').style.display = '';
}

// Лист рисуется целиком из dayEdit, PLAN, план/факта и погоды (решение 4).
// Карточка Garmin (3.1) — ниже.
function renderDaySheet() {
  if (!dayEdit) return;
  const r = PLAN && PLAN[dayEdit.idx] ? PLAN[dayEdit.idx] : null;
  const text = r ? (r[dayEdit.field] || '') : '';
  const scroll = document.getElementById('day-scroll');
  const top = scroll.scrollTop;   // перерисовка не уводит прокрутку (решение 6)
  // Раскрытая погода и фокус внутри листа тоже сохраняются (ревью 2, замеч. 10).
  const openDetails = [...scroll.querySelectorAll('details')].map(d => d.open);
  // Фокус — по индексу среди фокусируемых элементов листа: summary, кнопка
  // выбора, сам скролл (ревью 3, замечание 10).
  const focusables = [...scroll.querySelectorAll('[tabindex], summary, button')];
  const focusIndex = focusables.indexOf(document.activeElement);
  const focusOnScroll = document.activeElement === scroll;
  document.getElementById('day-sheet-title').textContent =
    daySheetTitle(compliantWeeks(), dayEdit.idx, dayEdit.field, r ? (r.w ?? dayEdit.idx + 1) : dayEdit.idx + 1);
  // Карточка берётся по тексту, который показан в листе (решение 2).
  // У отдыха и пустого дня правка начинается с «Вписать тренировку» (макет A).
  const isRest = !text.trim() || /^отдых(?![а-я])/.test(_wNormForSteps(text));
  document.getElementById('day-sheet-edit-btn').textContent =
    isRest ? 'Вписать тренировку' : 'Изменить тренировку';
  // Прошедшему дню погода не нужна — настраивать уже нечего (спека 2.2).
  const day = ((compliantWeeks() || [])[dayEdit.idx] || {}).days?.find(d => d.field === dayEdit.field);
  const past = !!day && day.date < localIso(new Date());
  const forecast = dayWeather(compliantWeeks(), WEATHER, dayEdit.idx, dayEdit.field);
  // С карточкой погода свёрнута в строку (спека weather-advice), без — целиком.
  const card = daySheetCard(text, dayEdit.idx, dayEdit.field);
  let wx = '';
  if (forecast && !past) {
    const short = `${escapeHtml(forecast.weather.icon)} ${wxDeg(forecast.weather.at_run.t)}`
      + (forecast.venue ? `, ${escapeHtml(forecast.venue.label)}` : '');
    wx = card
      ? `<details class="day-wx"><summary>Погода и одежда: ${short}</summary>${wxDetailHtml(forecast)}</details>`
      : `<div class="day-wx">${wxDetailHtml(forecast)}</div>`;
  }
  document.getElementById('day-scroll').innerHTML =
    workoutKindHtml(text)
    + `<h2 class="day-text${text.length > 60 ? ' long' : ''}">${escapeHtml(text) || 'Отдых'}</h2>`
    + daySheetFactHtml(dayEdit.idx, dayEdit.field)
    + daySheetStatusHtml()
    + (card ? garminCardHtml(card, dayEdit.choice, ACTIVE_PLAN?.created_by_role, text) : '')
    + `<div id="day-sheet-wx">${wx}</div>`;
  // Перерисовка не разрушает чтение (решение 4, ревью 2, замечание 10):
  // прокрутка, раскрытая погода и фокус внутри листа сохраняются.
  scroll.scrollTop = top;
  [...scroll.querySelectorAll('details')].forEach((d, i) => {
    if (openDetails[i] !== undefined) d.open = openDetails[i];
  });
  if (focusOnScroll) scroll.focus();
  else if (focusIndex >= 0) {
    [...scroll.querySelectorAll('[tabindex], summary, button')][focusIndex]?.focus();
  }
}

// Сообщения чтения (решения 5 и 6): «✓ Сохранено» после записи и предупреждение
// о плане, изменившемся, пока день был открыт. Своё сохранение notice не ставит;
// карточка Garmin у прежнего текста добавляет напоминание поправить часы.
function daySheetStatusHtml() {
  if (dayEdit.notice === 'updated' || dayEdit.notice === 'updated-garmin') {
    const garmin = dayEdit.notice === 'updated-garmin'
      ? ' Если вы уже перенесли тренировку в Garmin, исправьте её и там.' : '';
    return `<div class="ai-state warn" role="status"><span aria-hidden="true">⚠</span><div>`
      + `<b>План изменился, пока день был открыт</b>Показан новый текст.${garmin}</div></div>`;
  }
  if (dayEdit.saved) {
    return `<div class="ai-state done" role="status"><span aria-hidden="true">✓</span><div>`
      + `<b>Сохранено</b>Прежний текст остался в истории плана.</div></div>`;
  }
  return '';
}

// Когда в листе есть карточка «Как настроить в Garmin» (спека
// garmin-workout-card, задача 3.3): будущие дни и сегодня до пробежки,
// у прошедшего и выполненного — нет; у плана без дат день неизвестен.
function daySheetCard(text, idx, field) {
  const result = workoutSteps(text);
  if (result.status === 'none') return null;
  const day = ((compliantWeeks() || [])[idx] || {}).days?.find(d => d.field === field);
  if (day && (day.status === 'done' || day.date < localIso(new Date()))) return null;
  return result;
}

// ── Карточка «Как настроить в Garmin» (#134) ─────────────────────────────────
// Этапы из workoutSteps, «не указано» — честно, советы приложения отделены
// словами. Вид — из макета docs/ui/mockups/2026-12-24-day-sheet-garmin/a.html;
// весь текст плана экранируется.
const GM_NAMES = { warmup: 'Разминка', run: 'Бег', recovery: 'Восстановление',
                   rest: 'Отдых', pause: 'Восстановление или отдых', cooldown: 'Заминка' };
// Ускорения короче 400 м — темп у тренера не спрашиваем (workoutSteps).
const GM_STRIDE_M = 400;

function gmPaceHtml(pace) {
  return workoutTimeRange(pace) + ' мин/км';
}

// Расстояние или время — единственная строка длины этапа.
function gmDurationRow(step) {
  if (!step.duration) return `<div class="gm-row"><span class="gm-none">не указано</span></div>`;
  return `<div class="gm-row"><span>${step.duration.m != null ? 'Расстояние' : 'Время'}</span>`
       + `<b>${step.duration.m != null ? gmFmtM(step.duration.m) : gmFmtSec(step.duration.sec)}</b></div>`;
}

// Цель этапа: темп, пульс или «не указано»; цитата темпа — со своей пометкой.
// У этапа могут быть и темп, и пульс сразу — строки независимы. У бега без
// цели строка называется «Темп», у разминки и заминки — «Цель» (макет).
// Возвращают { rows, note, tip }: пометка и совет — прямые дети сетки
// строки этапа, во всю ширину (ревью 1, замечание 12).
function gmTargetHtml(step) {
  const rows = [];
  let note = '';
  let tip = '';
  if (step.target.pace) {
    const mark = step.paceChosen ? ' (ваш выбор)' : '';
    rows.push(`<div class="gm-row"><span>Темп</span><b>${gmPaceHtml(step.target.pace)}${mark}</b></div>`);
    if (step.segSec) {
      note = `<p class="gm-note">В плане ${escapeHtml(workoutTimeRange(step.segSec))} на отрезок. `
        + 'Темп пересчитан из времени отрезка.</p>';
    }
    if (step.target.pace[0] === step.target.pace[1]) {
      tip = `<p class="gm-tip"><b>Совет приложения:</b> темп в Garmin задают двумя `
        + `границами. Поставьте ${gmFmtSec(step.target.pace[0] - 5)}–`
        + `${gmFmtSec(step.target.pace[1] + 5)}, это ±5 с/км. Часы могут часто `
        + `пищать — тогда возьмите шире.</p>`;
    }
  } else if (step.quote) {
    rows.push(`<div class="gm-row"><span>Темп</span><span class="gm-none">не указано</span></div>`);
    note = `<p class="gm-note">В плане сказано «${escapeHtml(step.quote)}», без цифр.</p>`;
  }
  if (step.target.hr) {
    const [from, to] = step.target.hr;
    const value = from == null ? `до ${to}` : from === to ? `${from}` : `${from}–${to}`;
    rows.push(`<div class="gm-row"><span>Настраиваемая частота пульса</span><b>${value}</b></div>`);
    if (from == null) {
      rows.push(`<div class="gm-row"><span>Нижняя граница</span><span class="gm-none">не указано</span></div>`);
    }
  }
  // «Темп/Цель: не указано» — у беговых этапов; у отдыха пустой цели не бывает.
  const mayAskTarget = step.type === 'run' || step.type === 'warmup' || step.type === 'cooldown';
  if (mayAskTarget && !step.target.pace && !step.quote && !step.target.hr) {
    rows.push(`<div class="gm-row"><span>${step.type === 'run' ? 'Темп' : 'Цель'}</span>`
      + `<span class="gm-none">не указано</span></div>`);
  }
  return { rows: rows.join(''), note, tip };
}

function gmStageStepHtml(s, chosenMark) {
  const rows = [];
  let extra = '';
  if (s.type === 'run' || s.type === 'warmup' || s.type === 'cooldown') {
    rows.push(gmDurationRow(s));
    if (chosenMark && s.duration) {
      // Человек выбрал расстояние или вариант — план при этом не менялся.
      rows[0] = rows[0].replace('</b>', ' (ваш выбор)</b>');
    }
    // Цель разминки и заминки показывается, если она есть в плане (решение 2).
    const target = gmTargetHtml(s);
    rows.push(target.rows);
    extra += target.note + target.tip;
    if ((s.type === 'warmup' || s.type === 'cooldown') && !s.duration) {
      extra += `<p class="gm-tip"><b>Совет приложения:</b> продолжительность `
        + `«До нажатия кнопки Lap» — закончите ${s.type === 'warmup' ? 'разминку' : 'заминку'}, `
        + `когда будете готовы.</p>`;
    }
  } else {   // recovery | rest | pause
    rows.push(gmDurationRow(s));
    // Цель отдыха — если она есть в плане (ревью 2, замечание 14).
    const target = gmTargetHtml(s);
    rows.push(target.rows);
    extra += target.note + target.tip;
    if (s.type === 'pause') {
      extra += '<p class="gm-note">В плане не сказано, трусцой или стоя. '
        + 'Трусцой — выберите «Восстановление», стоя — «Отдых».</p>';
    }
  }
  return `<li class="gm-step"><span class="gm-name">${GM_NAMES[s.type]}</span>`
    + `<div>${rows.join('')}</div>${extra}</li>`;
}

function gmStepsHtml(steps, markDistance) {
  const items = steps.map((s, i) => {
    const chosenMark = markDistance(s, i);
    if (s.type !== 'repeat') return gmStageStepHtml(s, chosenMark);
    // Отдых не указан вовсе — этап «Восстановление или отдых» с вопросом
    // о виде (спека «Чего нет в плане»).
    const inner = s.hasRest ? s.steps
      : [...s.steps, { type: 'pause', duration: null, target: { pace: null, hr: null }, quote: null }];
    return `<li class="gm-rep"><span class="gm-name">Повтор: ${Number(s.count)} `
      + `${ruPlural(s.count, 'раз', 'раза', 'раз')}</span><ol>`
      + inner.map(st => gmStageStepHtml(st, chosenMark)).join('') + '</ol></li>';
  }).join('');
  // Пояснения переносимых тренировок (спека «Как переносить тренировку»).
  const lastRest = steps.some(s => s.type === 'repeat')
    ? '<p class="gm-how">После последнего отрезка часы дадут ещё один отдых, потом '
      + 'заминку. В настройках повтора его можно пропустить, но не все часы это '
      + 'учитывают.</p>' : '';
  return `<ol class="gm-steps">${items}</ol>${lastRest}
      <p class="gm-how">Этапы переносят вручную: Garmin Connect → «Тренировки» → `
    + '«Создать тренировку» → «Бег». На часы приложение ничего не отправляет.</p>';
}

// Что уточнить в первой строке: в порядке темп, отдых, вид отдыха, длина
// разминки и заминки (решение 2).
function gmAskHtml(missing) {
  if (!missing.length) return '';
  const words = missing.map(w => w === 'разминка' ? 'длину разминки'
    : w === 'заминка' ? 'длину заминки'
    : w === 'вид отдыха' ? 'отдых — трусцой или стоя' : w);
  const list = words.length > 1
    ? words.slice(0, -1).join(', ') + ' и ' + words[words.length - 1] : words[0];
  return `<p class="gm-ask"><b>Уточните у тренера:</b> ${list}. Или впишите сами в текст дня.</p>`;
}

// Выбор человека (решение 2): вопрос и варианты, ничего не выбрано заранее.
function gmOptionsHtml(result, chosen) {
  const options = result.options;
  return `<div class="gm-opts">${options.map((o, i) =>
    `<button class="gm-opt" aria-pressed="${chosen === i}" onclick="setGarminChoice(${i})">`
    + `${escapeHtml(o.label)}</button>`).join('')}</div>`;
}

function gmChoiceHtml(result, chosen, author, text) {
  const opts = gmOptionsHtml(result, chosen)
    + '<p class="gm-how">Выбор нужен только для этапов ниже. План не изменится.</p>';
  const selected = result.options[chosen]?.result;
  const variant = result.kind === 'variant'
    && !selected?.steps?.some(s => s.type === 'repeat' && s.steps[0].paceChosen);
  function markDistance(step, index) {
    if (result.kind !== 'range') return variant;
    const other = result.options[1 - chosen].result.steps;
    // У меньшего объёма может не остаться километров до финишного отрезка.
    if (!other) return step === selected.steps.find(s => s.type === 'run');
    return step.duration?.m !== other[index]?.duration?.m;
  }
  const answer = selected ? gmResultHtml(selected, markDistance, author,
    result.kind === 'variant' ? result.options[chosen].label : text) : '';
  if (result.kind === 'time') {
    return '<p class="gm-note"><b>Как прочитать запись в плане?</b> Это темп или время отрезка?</p>'
      + opts + answer;
  }
  if (result.kind === 'range') {
    return `<p class="gm-note"><b>В плане от ${escapeHtml(result.options[0].label)} до `
      + `${escapeHtml(result.options[1].label)}.</b> Какое расстояние поставить в часы?</p>`
      + opts + answer;
  }
  const question = result.options.length === 2 ? 'В плане два варианта.' : 'Выберите вариант и прочтение темпа.';
  return `<p class="gm-note"><b>${question}</b> Какой бежите?</p>` + opts + answer;
}

function gmResultHtml(result, markDistance, author, text) {
  if (result.status === 'none') {
    return '<p class="gm-note">Это простой бег одним отрезком. Отдельные этапы '
      + 'в часах не нужны.</p>';
  }
  if (result.status === 'unparsed') {
    const fragment = result.fragment ? `<p class="gm-note">Не поняли: «${escapeHtml(result.fragment)}».</p>` : '';
    const advice = author === 'coach'
      ? 'Перенесите тренировку по тексту дня. План составил тренер — уточните запись у него, прежде чем менять текст.'
      : 'Перенесите тренировку по тексту дня или измените текст.';
    const sample = /\d\s*×\s*\d/.test(workoutDisplay(text || result.fragment))
      ? '3×2 км по 4:32–4:36, пауза 2:30' : '16 км длительный, последние 3 км по 4:50';
    return '<p class="gm-note"><b>Этапы из текста разобрать не удалось.</b></p>' + fragment
      + `<p class="gm-note">${advice}</p><p class="gm-note">Пример понятной записи: «${sample}». `
      + 'Цифры приведены для примера, это не совет.</p>'
      + '<button type="button" class="btn-sm gm-edit" onclick="openDayEdit()">Изменить тренировку</button>';
  }
  // Просьба уточнить показывается и у выбранного варианта (ревью 1, замечание 6).
  const extras = result.extras
    ? `<p class="gm-note">В беговую тренировку Garmin не входит: ${escapeHtml(result.extras.join(', '))}.</p>` : '';
  return gmAskHtml(result.missing) + extras + gmStepsHtml(result.steps, markDistance);
}

function garminCardHtml(result, chosen, author, text) {
  if (result.status === 'none') return '';   // карточки нет — вызов защитный
  const head = '<h3 class="gm-title" id="gm-title">Как настроить в Garmin</h3>';
  if (result.status === 'choice') {
    return `<section class="gm">${head}${gmChoiceHtml(result, chosen, author, text)}</section>`;
  }
  return `<section class="gm">${head}${gmResultHtml(result, () => false, author, text)}</section>`;
}

// Выбор варианта или расстояния: только для карточки, план не меняется (3.2).
// Фокус остаётся на нажатой кнопке: лист перерисовывается целиком (ревью 1,
// замечание 8).
function setGarminChoice(index) {
  if (!dayEdit || dayEdit.choice === index) return;
  dayEdit.choice = index;
  renderDaySheet();
  const opts = document.querySelectorAll('#day-scroll .gm-opt');
  (opts[index] || document.querySelector('#day-sheet .day-x'))?.focus?.();
}

// Факт у прошедшего дня листа (спека «Факт в листе прошедшего дня»):
// план показывается, только если его можно вывести из текста (planned_exact).
function daySheetFactHtml(idx, field) {
  const day = ((compliantWeeks() || [])[idx] || {}).days?.find(d => d.field === field);
  if (!day) return '';
  let fact = '';
  if (day.status === 'done' || day.status === 'extra') {
    const planned = day.status === 'extra' ? ' · вне плана'
      : day.planned_exact && day.planned_km ? ` · в плане ${km1(day.planned_km)} км` : '';
    fact = `<p class="day-fact"><span class="${day.status === 'done' ? 'pd-done' : 'pd-extra'}">✓ Сделано:</span>`
         + ` <b>${km1(day.actual_km)} км</b>${planned}</p>`;
  } else if (day.status === 'missed' && day.date < localIso(new Date())) {
    fact = '<p class="day-fact day-missed">− пропущено</p>';   // нейтрально (ревью 1, замечание 12)
  } else {
    return '';
  }
  // Пробежки дня из Garmin — подпись та же, что у производных выводов (#107).
  const garmin = runs.filter(x => !x.deleted && x.date === day.date && isGarminRun(x));
  if (garmin.length) fact += `<p class="day-note">${GARMIN_DERIVED_NOTE}</p>`;
  return fact;
}

async function saveDayEdit() {
  const edit = dayEdit;
  if (!edit) return;
  // Иначе сохранение открытого конструктора записало бы план без этой правки.
  if (planEditMode) { daySheetNote('Сначала сохраните или отмените правку плана', 'error'); return; }
  // Вне правки писать нечего: в чтении кнопки сохранения нет на экране,
  // а случайный вызов не затирает день (ревью 1, замечание 1).
  if (edit.mode !== 'edit') return;
  const text = document.getElementById('day-sheet-text').value.trim();
  if (text === edit.was.trim()) { toDayRead(); return; }   // без изменений — чтение (решение 5)
  const btn = document.getElementById('day-sheet-save');
  btn.disabled = true; btn.textContent = 'Сохранение…';
  const planId = activePlanId();
  try {
    // Пишем поверх локальных недель: их версию сервер сверит сам (#51), так что
    // правка с другого устройства или от ИИ-тренера молча не затрётся.
    const weeks = PLAN.map((w, i) => i === edit.idx ? { ...w, [edit.field]: text } : w);
    const week = PLAN[edit.idx].w ?? edit.idx + 1;
    await postPlanWeeks(weeks, `Правка дня: неделя ${week}, ${Object.fromEntries(PLAN_DAYS)[edit.field]}`);
    // Свежий план/факт — даже если лист закрыли: иначе «План» и «Сегодня»
    // остались бы со старым текстом (ревью 1, замечание 9).
    await loadPlan();         // свежий план/факт
    if (dayEdit !== edit) return;                    // закрыли или сменился лист
    if (!PLAN[edit.idx]) { closeDaySheet(); return; }   // недели больше нет
    // Лист остаётся открытым: чтение с новым текстом и «✓ Сохранено» (решение 5).
    edit.was = PLAN[edit.idx][edit.field] || text;
    edit.choice = null;
    edit.saved = true;
    toDayRead();
  } catch (e) {
    if (dayEdit !== edit) {
      // Лист закрыли, а сохранение не прошло — человек должен об этом узнать
      // (ревью 1, замечание 9): не молча.
      setStatus('⚠ Правка дня не сохранилась: ' + e.message, 'warn');
      return;
    }
    if (e.code === 'plan_stale') {
      // План уже перечитан. Тот же план и неделя на месте — показываем, что
      // теперь стоит в этом дне; иначе править здесь больше нечего.
      const row = activePlanId() === planId ? PLAN[edit.idx] : null;
      if (!row) { closeDaySheet(); alert(e.message + PLAN_STALE_HELP); return; }
      edit.was = row[edit.field] || '';
      daySheetNote(`План изменился: сейчас здесь «${edit.was || 'пусто'}». Сохраните ещё раз, чтобы заменить.` + PLAN_STALE_HELP,
        'warn');
      return;
    }
    daySheetNote('Не удалось сохранить: ' + e.message, 'error');
  } finally {
    btn.disabled = false; btn.textContent = 'Сохранить';
  }
}

// ── Экран «Сегодня» (#48): главный на телефоне ──
// Дата последней отрисовки «Сегодня» (#133): сверка сравнивает её с текущей,
// чтобы страница, пережившая полночь, показала новый день.
let todayRendered = null;

function renderToday() {
  const el = document.getElementById('today-body');
  const now = new Date();
  const today = localIso(now);
  todayRendered = today;
  const when = now.toLocaleDateString('ru-RU', { weekday: 'short', day: 'numeric', month: 'long' });

  const recent = runs.filter(r => !r.deleted)
    .sort((a, b) => String(b.date).localeCompare(String(a.date))).slice(0, 3);
  // Карточка главной новости (#30) — над последними пробежками, во всех ветках экрана
  const recentHtml = todayNewsHtml() + `<div class="card">
      <div class="week-header">
        <div class="card-title" style="margin:0">Последние пробежки</div>
        <button class="btn-sm" onclick="showTab('log')">Весь журнал</button>
      </div>
      ${recent.length
        ? recent.map(r => runItemHtml(r, { onclick: `showRunDetail(${Number(r.id)})`, weekLabel: getWeekLabel(r) })).join('')
        : '<div class="empty">Пробежек пока нет. Добавьте первую!</div>'}
    </div>` + garminDerivedNoteHtml(runs.filter(r => !r.deleted));   // план дня и нагрузка — из пробежек

  // Погода на сегодня (#72) — в любой ветке, где для плана есть прогноз
  const wxToday = wxDetailHtml(weatherByDate(WEATHER)[today]);
  const hero = (meta, title, sub, actions, openHtml = '') => `<div class="card today-hero">
      <div class="today-when">${meta}</div>
      <div class="today-title">${title}</div>
      ${sub ? `<div class="today-sub">${sub}</div>` : ''}
      ${wxToday}
      ${openHtml}
      <div class="today-actions">${actions}</div>
    </div>`;
  const recordBtn = `<button class="btn-primary" onclick="openAddSheet()">Записать</button>`;
  const planBtn = `<button class="btn-sm" onclick="showTab('plan')">Открыть план</button>`;
  const loadHtml = todayLoadHtml();       // #66: и без плана тоже

  if (!PLAN?.length) {
    el.innerHTML = hero(when, 'Плана пока нет', '', recordBtn + planBtn) + loadHtml + recentHtml;
    return;
  }
  // Недели, размеченные наугад, на «сегодня» не переводим: получилась бы
  // правдоподобная, но чужая тренировка.
  if (!planIsDated()) {
    el.innerHTML = hero(when, 'У плана нет дат',
      'Заполните «Старт плана» в «Цели и датах плана» — здесь появится тренировка на сегодня.',
      recordBtn + planBtn) + loadHtml + recentHtml;
    return;
  }

  const cw = getCurrentWeek();
  const [start, end] = weekWindows()[cw];
  const date = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (date < start || date > end) {
    // После окна строки, но не последней: день попал в разрыв между неделями
    const title = date < start ? `План начнётся ${ddmm(start)}`
      : cw === PLAN.length - 1 ? 'План завершён' : 'На сегодня в плане нет недели';
    el.innerHTML = hero(when, title, '', recordBtn + planBtn) + loadHtml + recentHtml;
    return;
  }

  // Колонка плана — по дню недели, как на бэкенде: так сходятся и пн→вс, и вс→сб.
  const field = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'][now.getDay()];
  const week = (compliantWeeks() || [])[cw] || null;
  const day = week ? (week.days || []).find(d => d.date === today) : null;
  const ran = day && (day.status === 'done' || day.status === 'extra');
  // Вход в лист дня с «Сегодня» (4.1): подпись — только если есть карточка.
  const card = daySheetCard(PLAN[cw][field] || '', cw, field);
  const openToday = `<button class="today-open" id="today-open-btn" onclick="openTodaySheet()">`
    + `<span><b>Подробнее о тренировке</b>${card ? '<small>Этапы и настройка в Garmin</small>' : ''}</span>`
    + `<span aria-hidden="true">›</span></button>`;
  const heroHtml = hero(
    `${when} · неделя ${cw + 1} из ${PLAN.length}`,
    escapeHtml(PLAN[cw][field] || '') || 'Отдых',
    ran ? `✓ Сделано: ${km1(day.actual_km)} км` : '',
    recordBtn + `<button class="btn-sm" onclick="showTab('aicoach')">Спросить ИИ</button>`,
    openToday);

  let stripHtml = '';
  if (week) {
    const label = Object.fromEntries(PLAN_DAYS);
    const dots = week.days.slice().sort((a, b) => String(a.date).localeCompare(String(b.date))).map(d => {
      const did = d.status === 'done' || d.status === 'extra';
      const state = did ? 'done'
        : (d.status === 'missed' && d.date < today) ? 'missed'
        : (d.status === 'empty' ? 'rest' : '');
      return `<div class="ws-day ${state}${d.date === today ? ' today' : ''}">
          <span class="ws-dot">${did ? '✓' : state === 'missed' ? '—' : ''}</span>${label[d.field]}
        </div>`;
    }).join('');
    stripHtml = `<div class="card" onclick="showTab('plan')" style="cursor:pointer">
        <div class="week-header">
          <div class="card-title" style="margin:0">Неделя</div>
          <div class="pw-km">${km1(week.actual_km)} / ${plannedKmLabel(week) || '—'} км</div>
        </div>
        <div class="week-strip">${dots}</div>
      </div>`;
  }
  el.innerHTML = heroHtml + stripHtml + loadHtml + recentHtml;
}

function enterPlanEditMode() {
  planEditMode = true;
  if (!Array.isArray(PLAN)) PLAN = [];
  document.getElementById('plan-save-bar').style.display = 'flex';
  renderPlan();
}

function cancelPlanEdit() {
  // Если идёт предпросмотр импорта — «Отмена» откатывает загрузку целиком
  if (_planBackup !== null) { cancelPlanImport(); return; }
  planEditMode = false;
  document.getElementById('plan-save-bar').style.display = 'none';
  renderPlan();
  checkPlanFresh();   // #133: конструктор закрыт — введённого больше нет, сверяем
}

// Считывает все поля строк (даты/акцент/тип/дни) обратно в PLAN
function collectPlanEdits() {
  collectPlanEditsFrom(document.getElementById('plan-body'), PLAN);
}

function addPlanWeek() {
  collectPlanEdits();
  if (!Array.isArray(PLAN)) PLAN = [];
  PLAN.push(newPlanWeek(PLAN.length + 1));
  renderPlan();
}

function deletePlanWeek(i) {
  collectPlanEdits();
  PLAN.splice(i, 1);
  PLAN.forEach((r, idx) => { r.w = idx + 1; });   // перенумерация
  renderPlan();
}

// ── Импорт/экспорт плана (#28) ────────────────────────────────────────────────
// Формат описан в docs/plan-import-format.md

let _planBackup = null;      // план до импорта (для отмены); null = импорта нет
let _importedRace = null;    // данные гонки из JSON — для «Создать новый план»

// Синонимы заголовков CSV → поле недели
const PLAN_CSV_FIELDS = [
  ['w',      ['нед', 'неделя', '№', 'w', 'week']],
  ['start',  ['начало', 'старт', 'start']],
  ['end',    ['конец', 'окончание', 'end']],
  ['accent', ['акцент', 'фокус', 'accent', 'focus']],
  ['type',   ['тип', 'type', 'фаза', 'phase']],
  ['mon',    ['пн', 'понедельник', 'mon', 'monday']],
  ['tue',    ['вт', 'вторник', 'tue', 'tuesday']],
  ['wed',    ['ср', 'среда', 'wed', 'wednesday']],
  ['thu',    ['чт', 'четверг', 'thu', 'thursday']],
  ['fri',    ['пт', 'пятница', 'fri', 'friday']],
  ['sat',    ['сб', 'суббота', 'sat', 'saturday']],
  ['sun',    ['вс', 'воскресенье', 'sun', 'sunday']],
];

/** Принимает код (dev) или подпись (Развитие); неизвестное → dev + предупреждение. */
function normalizePlanType(value) {
  const s = (value || '').toString().trim().toLowerCase();
  if (!s) return { type: 'dev', warn: null };
  const byCode = PLAN_TYPES.find(([code]) => code === s);
  if (byCode) return { type: byCode[0], warn: null };
  const byLabel = PLAN_TYPES.find(([, label]) => label.toLowerCase() === s);
  if (byLabel) return { type: byLabel[0], warn: null };
  if (PLAN_TYPE_ALIASES[s]) return { type: PLAN_TYPE_ALIASES[s], warn: null };
  return { type: 'dev', warn: `неизвестный тип «${value}» → Развитие` };
}

function parsePlanCSV(text) {
  const rows = parseCSV(text).filter(r => r.some(c => (c || '').trim() !== ''));
  if (!rows.length) return { errors: ['Файл пуст'] };

  const colOf = {};
  const unknown = [];
  rows[0].forEach((raw, i) => {
    const h = normalizeHeader(raw);
    if (!h) return;
    const hit = PLAN_CSV_FIELDS.find(([, syn]) => syn.includes(h));
    if (hit) { if (colOf[hit[0]] === undefined) colOf[hit[0]] = i; }
    else unknown.push(raw.trim());
  });

  if (!PLAN_DAYS.some(([f]) => colOf[f] !== undefined)) {
    return { errors: ['Не найдено ни одной колонки дня недели (Пн…Вс). Проверьте строку заголовка — см. docs/plan-import-format.md'] };
  }

  const warnings = [];
  if (unknown.length) warnings.push('Игнорируются колонки: ' + unknown.join(', '));

  const weeks = [];
  rows.slice(1).forEach((r, idx) => {
    const cell = f => (colOf[f] !== undefined ? (r[colOf[f]] || '') : '').trim();
    const t = normalizePlanType(cell('type'));
    if (t.warn) warnings.push(`Строка ${idx + 2}: ${t.warn}`);
    const week = { w: weeks.length + 1, start: cell('start'), end: cell('end'),
                   accent: cell('accent'), type: t.type };
    PLAN_DAYS.forEach(([f]) => { week[f] = cell(f); });
    weeks.push(week);
  });

  if (!weeks.length) return { errors: ['В файле только заголовок, нет строк с данными'] };
  return { weeks, warnings };
}

function parsePlanJSON(text) {
  let data;
  try { data = JSON.parse(text); }
  catch (e) { return { errors: ['Некорректный JSON: ' + e.message] }; }

  const warnings = [];
  let rawWeeks, race = null;
  if (Array.isArray(data)) {
    rawWeeks = data;
  } else if (data && Array.isArray(data.weeks)) {
    rawWeeks = data.weeks;
    race = data.race || null;
    if (data.version && Number(data.version) > 1) {
      warnings.push(`Версия формата ${data.version} новее поддерживаемой (1) — часть полей может быть проигнорирована`);
    }
  } else {
    return { errors: ['Ожидался объект с полем "weeks" или массив недель'] };
  }
  if (!rawWeeks.length) return { errors: ['Список недель пуст'] };

  const weeks = rawWeeks.map((r, i) => {
    const t = normalizePlanType(r && r.type);
    if (t.warn) warnings.push(`Неделя ${i + 1}: ${t.warn}`);
    const week = { w: i + 1, start: ((r && r.start) || '').toString(),
                   end: ((r && r.end) || '').toString(),
                   accent: ((r && r.accent) || '').toString(), type: t.type };
    PLAN_DAYS.forEach(([f]) => { week[f] = ((r && r[f]) || '').toString(); });
    return week;
  });
  return { weeks, race, warnings };
}

/** Читает файл плана (CSV или JSON) и отдаёт разбор в onParsed:
 *  {weeks, race, warnings} либо {errors}. Общий для загрузки спортсменом
 *  и тренером (#60). */
function readPlanFile(file, onParsed) {
  const reader = new FileReader();
  reader.onload = e => {
    const text = (e.target.result || '').replace(/^﻿/, '');   // Excel BOM
    const looksJson = /\.json$/i.test(file.name) || /^\s*[\[{]/.test(text);
    onParsed(looksJson ? parsePlanJSON(text) : parsePlanCSV(text));
  };
  reader.onerror = () => onParsed({ errors: ['Не удалось прочитать файл'] });
  reader.readAsText(file, 'UTF-8');
}

// Файл выбран через «Новый план → Из файла» (#94): в предпросмотре основное
// действие — создать новый план, а не записать в текущий.
let planImportAsNew = false;

function importPlanFile(file) {
  if (!file) return;
  const input = document.getElementById('plan-import-file');
  readPlanFile(file, res => {
    if (input) input.value = '';
    if (res.errors && res.errors.length) {
      renderImportBar({ fileName: file.name, errors: res.errors });
      return;
    }
    applyImportedPlan(res.weeks, file.name, res.warnings || [], res.race || null);
  });
}

/** Показывает загруженный план в конструкторе, ничего не сохраняя. */
// draft — черновик ИИ-тренера (#69): {threadId, messageId}. Предпросмотр тот
// же, что у файла, но действия свои — план создаётся из черновика на сервере.
let _draftPreview = null;

function applyImportedPlan(weeks, fileName, warnings, race, draft = null) {
  _planBackup = Array.isArray(PLAN) ? JSON.parse(JSON.stringify(PLAN)) : [];
  _importedRace = race;
  _draftPreview = draft;
  PLAN = weeks;
  planEditMode = true;
  document.getElementById('plan-save-bar').style.display = 'none';  // свой бар
  renderPlan();
  renderImportBar({ fileName, count: weeks.length, draft: !!draft,
                    warnings: [...warnings, ...planDateWarnings()] });
}

function renderImportBar({ fileName, count, warnings, errors, draft = false }) {
  const bar = document.getElementById('plan-import-bar');
  const summary = document.getElementById('plan-import-summary');
  const warnEl = document.getElementById('plan-import-warnings');
  const actions = document.getElementById('plan-import-actions');
  const draftActions = document.getElementById('plan-draft-actions');
  const closeBtn = document.getElementById('plan-import-close');
  if (!bar) return;
  bar.style.display = '';
  bar.classList.toggle('error', !!errors);
  draftActions.style.display = 'none';
  if (errors) {
    summary.textContent = `⚠ Не удалось загрузить «${fileName}»`;
    warnEl.style.display = '';
    warnEl.innerHTML = errors.map(escapeHtml).join('<br>');
    actions.style.display = 'none';
    closeBtn.style.display = '';
  } else {
    summary.textContent = draft
      ? `🤖 Черновик ИИ-тренера «${fileName}»: недель ${count}. Проверьте и при необходимости поправьте, затем создайте план — текущий план не изменится.`
      : `✓ Загружено недель: ${count} из «${fileName}». Проверьте и при необходимости поправьте, затем выберите действие.`;
    warnEl.style.display = (warnings && warnings.length) ? '' : 'none';
    warnEl.innerHTML = (warnings || []).map(w => '⚠ ' + escapeHtml(w)).join('<br>');
    actions.style.display = draft ? 'none' : 'flex';
    draftActions.style.display = draft ? 'flex' : 'none';
    // Основное действие — по тому, откуда выбран файл (#94). Без активного
    // плана записывать некуда — остаётся только новый план.
    const save = document.getElementById('plan-import-save');
    const asNew = document.getElementById('plan-import-new');
    const newFirst = planImportAsNew || !activePlanId();
    save.className = newFirst ? 'btn-sm' : 'btn-primary';
    asNew.className = newFirst ? 'btn-primary' : 'btn-sm';
    save.style.display = activePlanId() ? '' : 'none';
    if (newFirst) actions.prepend(asNew); else actions.prepend(save);
    // «Активировать позже» имеет смысл, только если активный план есть
    document.getElementById('plan-draft-later').style.display = activePlanId() ? '' : 'none';
    closeBtn.style.display = 'none';
  }
}

function hideImportBar() {
  const bar = document.getElementById('plan-import-bar');
  if (bar) { bar.style.display = 'none'; bar.classList.remove('error'); }
}

function importFlash(text) {
  const summary = document.getElementById('plan-import-summary');
  if (summary) summary.textContent = text;
}

function finishImport() {
  _planBackup = null; _importedRace = null; _draftPreview = null;
  planImportAsNew = false;
  planEditMode = false;
  document.getElementById('plan-save-bar').style.display = 'none';
  hideImportBar();
  checkPlanFresh();   // #133: предпросмотр закрыт — сверяем снова
}

function cancelPlanImport() {
  PLAN = _planBackup || [];
  finishImport();
  renderPlan();
  applyProfileToHeader();
}

async function saveImportedPlan() {
  collectPlanEdits();
  PLAN.forEach((r, i) => { r.w = i + 1; });
  try {
    await postPlanWeeks(PLAN, 'import from file');
    finishImport();
    renderPlan();
    applyProfileToHeader();
  } catch (e) {
    if (e.code === 'plan_stale') {
      // План уже перечитан: предпросмотр файла закрываем, иначе «Отмена»
      // вернула бы недели, которых на сервере больше нет.
      finishImport();
      renderPlan();
      alert(e.message + ' Если план всё ещё нужно заменить, загрузите файл ещё раз.' + PLAN_STALE_HELP);
      return;
    }
    importFlash('⚠ Не удалось сохранить: ' + e.message);
  }
}

async function saveImportedAsNewPlan() {
  collectPlanEdits();
  PLAN.forEach((r, i) => { r.w = i + 1; });
  const weeks = JSON.parse(JSON.stringify(PLAN));
  const race = _importedRace || {};
  try {
    const res = await fetch(API_URL + 'plans', {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({
        race_name: (race.race_name || '').trim() || 'Импортированный план',
        race_date: race.race_date || '', target_time: race.target_time || '',
        plan_start: race.plan_start || '',
      }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw await apiError(res);
    const plan = await res.json();          // новый план сразу становится активным
    const wres = await fetch(`${API_URL}plans/${plan.id}/weeks`, {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ weeks, change_reason: 'import from file' }),
    });
    if (!wres.ok) throw await apiError(wres);
    finishImport();
    await loadPlans();
    await loadPlan();
    renderAll();
  } catch (e) { importFlash('⚠ Не удалось создать план: ' + e.message); }
}

// Черновик ИИ-тренера из предпросмотра (#69): план создаёт сервер из реплики
// черновика, правки уходят полем weeks и ложатся второй версией.
async function saveDraftAsPlan(makeActive) {
  const draft = _draftPreview;
  if (!draft) return;
  collectPlanEdits();
  PLAN.forEach((r, i) => { r.w = i + 1; });
  const weeks = JSON.parse(JSON.stringify(PLAN));
  try {
    const created = await aiPostCreatePlan(draft.threadId, draft.messageId, makeActive, weeks);
    aiMarkDraftCreated(draft.threadId, draft.messageId, created.plan.id);
    PLAN = _planBackup || [];        // недели прежнего активного плана
    finishImport();
    await aiAfterPlanCreated();
    aiRender(false);
  } catch (e) {
    if (e.code === 'already_created') {
      aiMarkDraftCreated(draft.threadId, draft.messageId, e.data.plan_id);
      cancelPlanImport();
      await loadPlans();
      alert('План из этого черновика уже создан.');
      return;
    }
    if (!e.handled) importFlash('⚠ Не удалось создать план: ' + aiErrorText(e));
  }
}

// ── Экспорт ──

function csvCell(v) {
  const s = (v === null || v === undefined) ? '' : String(v);
  return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

function planToCSV(weeks) {
  const header = ['Нед', 'Начало', 'Конец', 'Акцент', 'Тип', ...PLAN_DAYS.map(([, label]) => label)];
  const lines = [header.join(',')];
  (weeks || []).forEach((r, i) => {
    lines.push([r.w ?? i + 1, r.start, r.end, r.accent, r.type,
                ...PLAN_DAYS.map(([f]) => r[f])].map(csvCell).join(','));
  });
  return lines.join('\r\n');
}

function downloadFile(name, content, mime) {
  const blob = new Blob([content], { type: mime + ';charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function planFileName(ext) {
  const raw = (ACTIVE_PLAN && ACTIVE_PLAN.race_name) || 'training';
  const base = raw.replace(/\s+/g, '-').replace(/[^\wа-яА-ЯёЁ-]/g, '') || 'training';
  return `plan-${base}-${new Date().toISOString().slice(0, 10)}.${ext}`;
}

function exportPlanCSV() {
  if (!PLAN || !PLAN.length) { renderImportBar({ fileName: '—', errors: ['План пуст — нечего выгружать'] }); return; }
  // BOM, чтобы Excel открыл русский текст в UTF-8
  downloadFile(planFileName('csv'), '﻿' + planToCSV(PLAN), 'text/csv');
}

function exportPlanJSON() {
  if (!PLAN || !PLAN.length) { renderImportBar({ fileName: '—', errors: ['План пуст — нечего выгружать'] }); return; }
  const race = ACTIVE_PLAN || {};
  const payload = {
    format: 'running-tracker-plan',
    version: 1,
    race: {
      race_name: race.race_name || '', race_date: race.race_date || '',
      target_time: race.target_time || '', plan_start: race.plan_start || '',
    },
    weeks: PLAN.map((r, i) => {
      const w = { w: r.w ?? i + 1, start: r.start || '', end: r.end || '',
                  accent: r.accent || '', type: r.type || 'dev' };
      PLAN_DAYS.forEach(([f]) => { w[f] = r[f] || ''; });
      return w;
    }),
  };
  downloadFile(planFileName('json'), JSON.stringify(payload, null, 2), 'application/json');
}

function downloadPlanTemplate() {
  const sample = [
    { w: 1, start: '10.05', end: '16.05', accent: 'Развитие', type: 'dev',
      mon: '6–8 км легко', tue: '', wed: '3×7 мин по 4:35–4:40', thu: '',
      fri: '8–10 км средний', sat: '8 км по 5:05–5:15', sun: '12 км легко' },
    { w: 2, start: '17.05', end: '23.05', accent: 'Развитие', type: 'dev',
      mon: '7–8 км легко', tue: '4 км восстановительный', wed: '6×1 км по 4:30–4:35', thu: '',
      fri: '10 км средний', sat: '4×2 км по 4:48–4:50', sun: '14–16 км легко' },
  ];
  downloadFile('plan-template.csv', '﻿' + planToCSV(sample), 'text/csv');
}

const PLAN_STALE_TEXT = 'План успели изменить — с другого устройства, тренером или правкой ИИ-тренера. ' +
  'Загружена его свежая версия, ваша правка не сохранена.';
// #64: последняя фраза любого сообщения об отказе по plan_stale — где об этом
// прочитать. В сам PLAN_STALE_TEXT не входит: он же уходит в Error.message.
const PLAN_STALE_HELP = ' Подробнее — в «❓ Справке», раздел «Планы».';

/** Пишет недели в активный план (бэкенд создаёт новую версию).
 *
 *  Вместе с неделями уходит версия, поверх которой сделана правка. Если план
 *  с тех пор изменился (другое устройство, правка ИИ-тренера), сервер отвечает
 *  409: план перечитывается, а вызывающему уходит ошибка с code 'plan_stale'
 *  и готовым текстом для пользователя. */
async function postPlanWeeks(weeks, changeReason) {
  const base = PLAN_BASE;
  const res = await fetch(API_URL + 'plan', {
    method: 'POST',
    headers: authHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({
      weeks, change_reason: changeReason,
      ...(base ? { base_plan_id: base.plan_id, base_version: base.version } : {}),
    })
  });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (res.status === 409) {
    await loadPlans();      // активным могли сделать и другой план
    await loadPlan();
    throw Object.assign(new Error(PLAN_STALE_TEXT), { code: 'plan_stale', status: 409 });
  }
  if (!res.ok) throw await apiError(res);
  const saved = await res.json();
  rememberPlan(weeks, base ? { ...base, version: saved.version } : null);
  return saved;
}

async function savePlanEdits() {
  collectPlanEdits();
  if (!Array.isArray(PLAN)) PLAN = [];
  PLAN.forEach((r, i) => { r.w = i + 1; });   // консистентная нумерация недель
  const btn = document.getElementById('plan-save-btn');
  btn.disabled = true; btn.textContent = 'Сохранение…';
  try {
    await postPlanWeeks(PLAN, 'manual edit');
    const msg = document.getElementById('plan-save-msg');
    msg.style.display = 'inline'; msg.textContent = '✓ Сохранено!';
    setTimeout(() => { msg.style.display = 'none'; cancelPlanEdit(); }, 1500);
  } catch(e) {
    // При plan_stale конструктор остаётся открытым уже со свежими неделями.
    alert(e.code === 'plan_stale' ? e.message + ' Внесите её заново.' + PLAN_STALE_HELP
                                  : 'Ошибка сохранения: ' + e.message);
  } finally {
    btn.disabled = false; btn.textContent = 'Сохранить изменения';
  }
}

// ── История плана (#60): кто, когда и почему менял недели ──
// Общая для спортсмена и тренера: отличается только адрес. «Вы» — по sub
// автора, поэтому одна и та же история читается правильно с обеих сторон.
const PLAN_AUTHOR_LABEL = { ai: 'ИИ-тренер', migration: 'Перенос плана' };
let planHistorySession = 0;

function planHistoryAuthor(v) {
  if (v.author_role === 'coach')
    return v.author_sub === userSub ? 'Вы (тренер)' : `Тренер ${v.author_name || ''}`.trim();
  if (v.author_role === 'athlete')
    return v.author_sub === userSub ? 'Вы' : (v.author_name || 'Спортсмен');
  return PLAN_AUTHOR_LABEL[v.author_role] || '—';
}

function planHistoryHtml(data) {
  const versions = (data && data.versions) || [];
  if (!versions.length) return '<div class="empty">Недели плана ещё не сохраняли</div>';
  return versions.map(v => `<div class="history-row">
      <div class="history-head">
        <span class="history-who history-${escapeHtml(v.author_role)}">${escapeHtml(planHistoryAuthor(v))}</span>
        <span class="chat-time">${chatTime(v.created_at)} · версия ${Number(v.version)}</span>
      </div>
      ${v.change_reason ? `<div class="history-why">${escapeHtml(v.change_reason)}</div>` : ''}
    </div>`).join('') +
    (data.has_more ? '<p class="hint" style="margin:10px 0 0">Показаны последние правки.</p>' : '');
}

function showPlanHistory(url, title) {
  return showHistory(url, title, planHistoryHtml);
}

// Окно истории — общее для плана (#60), пробежки и старта (#76): отличаются
// адрес и то, как строки рисуются (render).
async function showHistory(url, title, render) {
  const session = ++planHistorySession;
  const body = document.getElementById('plan-history-body');
  document.getElementById('plan-history-title').textContent = title;
  body.innerHTML = '<div class="empty">Загрузка…</div>';
  document.getElementById('plan-history-overlay').classList.add('active');
  try {
    const res = await fetch(url, { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    if (session === planHistorySession) body.innerHTML = render(data);
  } catch (e) {
    if (session === planHistorySession)
      body.innerHTML = `<div class="empty">Не удалось загрузить историю: ${escapeHtml(e.message)}</div>`;
  }
}

function closePlanHistory(event) {
  if (event && event.target !== document.getElementById('plan-history-overlay')) return;
  planHistorySession++;
  document.getElementById('plan-history-overlay').classList.remove('active');
}

function showOwnPlanHistory() {
  const id = activePlanId();
  if (!id) return;
  showPlanHistory(`${API_URL}plans/${encodeURIComponent(id)}/history`,
                  `История плана «${planLabel(ACTIVE_PLAN)}»`);
}

function renderMetrics() {
  const activeRuns = scopedRuns();
  const totalKm = activeRuns.reduce((s,r)=>s+r.dist,0);
  const paces = activeRuns.map(r=>parsePace(r.pace)).filter(Boolean);
  const bestPace = paces.length ? Math.min(...paces) : null;
  const cw = getCurrentWeek();
  const n = planWeeks();
  document.getElementById('m-runs').textContent = activeRuns.length;
  document.getElementById('m-km').textContent = totalKm.toFixed(1);
  document.getElementById('m-pace').textContent = bestPace ? formatPace(bestPace) : '—';
  document.getElementById('m-progress').textContent = Math.round((cw/n)*100)+'%';
  document.getElementById('m-week').textContent = `неделя ${Math.min(cw+1, n)} из ${n}`;
  setGarminNote('m-garmin', activeRuns);
  // Обратный отсчёт — только если задана дата гонки в профиле
  const block = document.getElementById('countdown-block');
  const rd = ACTIVE_PLAN?.race_date ? new Date(ACTIVE_PLAN.race_date) : null;
  if (rd && !isNaN(rd)) {
    const days = Math.ceil((rd - new Date())/(24*3600*1000));
    document.getElementById('countdown').textContent = days>0 ? days+' дн' : 'Старт!';
    block.style.display = '';
  } else {
    block.style.display = 'none';
  }
}

function renderLog() {
  const el = document.getElementById('run-log');
  const activeRuns = scopedRuns();
  if (!activeRuns.length) {
    el.innerHTML = runScope === 'plan' && activePlanId()
      ? '<div class="empty">В этом плане пробежек пока нет. Переключитесь на «Все» или добавьте первую!</div>'
      : runScope === 'none'
        ? '<div class="empty">Пробежек вне планов нет.</div>'
        : '<div class="empty">Пробежек пока нет. Добавьте первую!</div>';
    return;
  }
  const planName = {};
  PLANS.forEach(p => { planName[p.id] = planLabel(p); });
  const liveIds = new Set(runs.filter(r => !r.deleted).map(r => r.id));
  el.innerHTML = activeRuns.map(r => runItemHtml(r, {
    onclick: `showRunDetail(${Number(r.id)})`,
    weekLabel: getWeekLabel(r),
    planName: runScope === 'all' ? planName[r.plan_id] : '',
    deletable: true,
    reviewable: true,
    // #107: подсказка, пока активны обе — и пробежка из Garmin, и ручная
    maybeDuplicate: r.possible_duplicate_of != null && liveIds.has(r.possible_duplicate_of),
  })).join('');
}

// Атрибуция Garmin (#107, garmin-brand-attribution) у пробежки, пришедшей из
// Garmin Connect: в журнале, карточке пробежки, над графиками и у тренера.
// Ручным пробежкам её нет. По правилам бренда — «Garmin [модель]»; модель
// (device) приходит в уведомлении Garmin, без неё — просто «Garmin».
function isGarminRun(r) {
  return !!r && r.source === 'garmin';
}

function garminSourceLabel(r) {
  const device = r && typeof r.device === 'string' ? r.device.trim() : '';
  if (!device) return 'Garmin';
  return /^garmin(\s|$)/i.test(device) ? device : 'Garmin ' + device;
}

function garminBadgeHtml(r) {
  return isGarminRun(r)
    ? `<span class="garmin-badge" title="Данные получены из Garmin Connect">${escapeHtml(garminSourceLabel(r))}</span>` : '';
}

// Подпись производных данных (решение 3): сводка, график или план, в расчёт
// которых вошла хотя бы одна пробежка из Garmin. Вызывающий передаёт ровно те
// пробежки, что вошли в расчёт.
const GARMIN_DERIVED_NOTE = 'Данные частично получены с устройств Garmin';
function garminDerivedNoteHtml(list) {
  return (list || []).some(isGarminRun)
    ? `<div class="garmin-derived">${GARMIN_DERIVED_NOTE}</div>` : '';
}

function setGarminNote(id, list) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = garminDerivedNoteHtml(list);
}

const RUN_TYPE_LABELS = {easy:'Лёгкий',interval:'Интервалы',tempo:'Темповый',long:'Длительный',race:'Соревнование',recovery:'Восстановление'};

// Строка журнала. Зависит только от аргументов — ею же рисуется журнал
// спортсмена на экране тренера (#44), там без кнопок удаления и разбора с ИИ.
// onclick собирает вызывающий: id в нём — только через Number().
function runItemHtml(r, { onclick, weekLabel = '', planName = '', deletable = false, reviewable = false,
                          maybeDuplicate = false }) {
  const typeLabels = RUN_TYPE_LABELS;
  const feelEmoji = {great:'😊',good:'🙂',ok:'😐',hard:'😓',bad:'😔'};
  const pace = parsePace(r.pace);
  const pc = pace?(pace<4.8?'pace-good':pace<5.3?'pace-ok':'pace-off'):'';
  const id = Number(r.id);
  const date = String(r.date ?? '');      // у старой записи дата может быть не строкой
  return `<div class="run-item" onclick="${onclick}" style="cursor:pointer">
      <div class="run-date">${escapeHtml(date.slice(5))}<br><span style="opacity:.6">${weekLabel}</span></div>
      <div class="run-info">
        <div class="run-title">${typeLabels[r.type] || escapeHtml(r.type)} — ${escapeHtml(String(r.dist))} км ${feelEmoji[r.feel]||''} ${garminBadgeHtml(r)}</div>
        <div class="run-meta">${r.pace?`<span class="${pc}">${escapeHtml(r.pace)}/км</span> · `:''}${r.time?escapeHtml(r.time)+' · ':''}${r.hr?escapeHtml(r.hr)+' уд/мин':''}</div>
        ${planName?`<div class="run-meta" style="opacity:.65">📋 ${escapeHtml(planName)}</div>`:''}
        ${maybeDuplicate?`<div class="run-meta garmin-dup">Возможно, дубль ручной записи — скройте лишнюю</div>`:''}
        ${r.notes?`<div class="run-note">${escapeHtml(r.notes)}</div>`:''}
      </div>
      ${reviewable?`<button class="btn-sm" title="Разобрать с ИИ-тренером" onclick="event.stopPropagation();aiReviewRun(${id})" style="flex-shrink:0">🤖</button>`:''}
      ${deletable?`<button class="btn-sm" onclick="event.stopPropagation();deleteRun(${id})" style="flex-shrink:0;color:var(--c-danger)">✕</button>`:''}
    </div>`;
}

// ── RACES ─────────────────────────────────────────────────────────────────────

const DIST_KM = { '4.2km': 4.2, '5km': 5, '10km': 10, 'HM': 21.0975, 'M': 42.195 };
const DIST_LABEL = { '4.2km': '4,2 км', '5km': '5 км', '10km': '10 км', 'HM': 'Полумарафон', 'M': 'Марафон' };
const DIST_BADGE = { '4.2km': 'badge-4k', '5km': 'badge-5k', '10km': 'badge-10k', 'HM': 'badge-hm', 'M': 'badge-marathon' };

async function loadRacesFromCloud() {
  try {
    const cloudRaces = await apiGetRaces();
    races = cloudRaces;
    localStorage.setItem(ck('running_tracker_races'), JSON.stringify(races));
    renderRaces();
  } catch (e) {
    races = races.filter(r => !r.deleted);
    renderRaces();
  }
}

async function saveRace() {
  const name = document.getElementById('r-name').value.trim();
  const date = document.getElementById('r-date').value;
  const dist_label = document.getElementById('r-dist').value;
  const time = document.getElementById('r-time').value.trim();
  if (!name) { alert('Введите название забега'); return; }
  if (!date)  { alert('Укажите дату забега'); return; }
  if (!time)  { alert('Введите финишное время'); return; }

  const race = { id: Date.now(), name, date, dist_label, time };
  // Правка (#76): тот же id и версия, поверх которой правим.
  const edit = raceEdit;
  if (edit) {
    race.id = edit.id;
    if (edit.version != null) race.base_version = edit.version;
    const reason = document.getElementById('r-reason').value.trim();
    if (reason) race.change_reason = reason;
  }
  const btn = document.getElementById('r-save-btn');
  btn.disabled = true; btn.textContent = 'Сохраняем…';
  try {
    await apiPostRace(race);
    await loadRacesFromCloud();
    loadTrainingLoad();     // по забегам оценивается пороговый темп (#66)
    loadStarts(); loadNews();   // результат снимает «Внести результат» (#30)
    const msg = document.getElementById('race-save-msg');
    msg.style.display = 'inline';
    setTimeout(() => msg.style.display = 'none', 2500);
    clearRaceForm();
    if (edit) endRaceEdit();
  } catch (e) {
    if (e.code === 'validation_failed') { alert(e.message); return; }
    if (e.code === 'race_stale') { await raceEditStale(e.message); return; }
    if (e.code === 'race_deleted') { alert(e.message); endRaceEdit(); await loadRacesFromCloud(); return; }
    // Правку офлайн не копим: локальная запись с тем же id стала бы дублем.
    if (edit) { alert('Ошибка сохранения: ' + e.message); return; }
    // Офлайн: сохраняем локально
    races.unshift(race);
    localStorage.setItem(ck('running_tracker_races'), JSON.stringify(races));
    renderRaces();
    const msg = document.getElementById('race-save-msg');
    msg.style.display = 'inline';
    setTimeout(() => msg.style.display = 'none', 2500);
    clearRaceForm();
  } finally {
    btn.disabled = false;
    renderRaceEditMode();
  }
}

function clearRaceForm() {
  ['r-name', 'r-time', 'r-reason'].forEach(id => document.getElementById(id).value = '');
}

// ── Правка старта (#76): форма над списком, как у пробежки ──
let raceEdit = null;

function startRaceEdit(id) {
  const race = races.find(r => r.id === id);
  if (!race) return;
  if (!isOnline) { alert('Править забег можно только при связи с сервером'); return; }
  fillRaceEditForm(race);
  document.getElementById('r-card').scrollIntoView({ block: 'start' });
}

// Форма результата забега — не путать с fillRaceForm, карточкой гонки плана.
function fillRaceEditForm(race) {
  const set = (id, v) => { document.getElementById(id).value = v ?? ''; };
  set('r-name', race.name); set('r-date', race.date); set('r-time', race.time); set('r-reason', '');
  const distSel = document.getElementById('r-dist');
  if ([...distSel.options].some(o => o.value === race.dist_label)) distSel.value = race.dist_label;
  raceEdit = { id: race.id, version: race.version ?? null, date: race.date };
  renderRaceEditMode();
}

function renderRaceEditMode() {
  const editing = !!raceEdit;
  document.getElementById('r-edit-banner').style.display = editing ? '' : 'none';
  document.getElementById('r-edit-title').textContent =
    editing ? `Правка забега от ${shortDate(raceEdit.date)}` : '';
  document.getElementById('r-reason-group').style.display = editing ? '' : 'none';
  document.getElementById('r-title').textContent = editing ? 'Изменить результат забега' : 'Записать результат забега';
  document.getElementById('r-save-btn').textContent = editing ? 'Сохранить изменения' : 'Сохранить результат';
}

function endRaceEdit() {
  if (!raceEdit) return;
  raceEdit = null;
  clearRaceForm();
  renderRaceEditMode();
}

function showEditedRaceHistory() {
  if (raceEdit) showRaceHistory(raceEdit.id);
}

async function raceEditStale(message) {
  const id = raceEdit.id;
  await loadRacesFromCloud();
  const fresh = races.find(r => r.id === id);
  if (!fresh) { endRaceEdit(); alert(message + ' В списке его больше нет.'); return; }
  fillRaceEditForm(fresh);
  alert(message + ' В форме — его текущие данные, внесите правку заново.');
}

async function deleteRace(id) {
  if (!confirm('Скрыть этот забег? Данные останутся в хранилище.')) return;
  try {
    await apiDeleteRace(id);
    if (raceEdit && raceEdit.id === id) endRaceEdit();
    await loadRacesFromCloud();
    loadTrainingLoad();     // забег мог быть основанием порога (#66)
    if (HIDDEN.race.open) loadHidden('race');
  } catch (e) {
    races = races.filter(r => r.id !== id);
    localStorage.setItem(ck('running_tracker_races'), JSON.stringify(races));
    renderRaces();
  }
}

function calcRacePace(dist_label, timeStr) {
  const km = DIST_KM[dist_label];
  const sec = parseTimeToSeconds(timeStr);
  if (!km || !sec) return null;
  return secondsToTime(sec / km);
}

// ── Старты из планов и лента новостей (#30) ──
// Старты и новости считает сервер (/starts, /news), здесь только отрисовка и
// решения о сайте старта. Ключ старта — [0-9a-z-]: в обработчик onclick он
// уходит только после проверки startKeyArg.
let STARTS = null;          // {starts: [...], search_available}
let NEWS = null;            // [новости]
let startEditKey = null;    // у какого старта открыто поле сайта
let startFocusKey = null;   // к какому старту перешли из ленты

function startKeyArg(key) { return /^[0-9a-z-]+$/.test(String(key || '')) ? key : ''; }
function safeUrl(url) { return /^https?:\/\//i.test(String(url || '')) ? url : ''; }

const START_SOURCE_LABEL = { catalog: 'из каталога', search: 'найден поиском', manual: 'указан вручную' };
// Стандартные дистанции результата: API принимает только их (#30, решение 7)
const START_DIST_LABELS = [[4.2, '4.2km'], [5, '5km'], [10, '10km'], [21.1, 'HM'], [42.2, 'M']];

function startDistLabel(km) {
  const hit = START_DIST_LABELS.find(([d]) => km && Math.abs(km - d) <= 0.3);
  return hit ? hit[1] : '';
}

function startDaysLeft(st) {
  const day = localDate(st.date);
  return day ? Math.round((day - localDate(localIso(new Date()))) / 86400000) : st.days_left;
}

function startWhen(left) {
  if (left === 0) return 'сегодня';
  if (left > 0) return `через ${left} ${ruPlural(left, 'день', 'дня', 'дней')}`;
  return `${-left} ${ruPlural(-left, 'день', 'дня', 'дней')} назад`;
}

async function loadStarts() {
  try {
    const res = await fetch(API_URL + 'starts', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    STARTS = await res.json();
  } catch (e) {
    STARTS = STARTS || { starts: [], search_available: false, error: true };
  }
  renderStarts();
}

async function loadNews() {
  try {
    const res = await fetch(API_URL + 'news', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    NEWS = (await res.json()).items || [];
  } catch (e) {
    NEWS = NEWS || [];
  }
  renderNews();
  renderToday();
}

// Строка сайта старта: ссылка с источником, кандидаты поиска или поиск и поле
function startSiteHtml(st) {
  const key = startKeyArg(st.key);
  const site = st.site;
  const editing = startEditKey === st.key;
  if (site && !editing) {
    const url = safeUrl(site.url);
    return `<div class="start-site start-site-set">
        <a href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(site.domain || url)}</a>
        <span class="start-src">${START_SOURCE_LABEL[site.source] || ''}</span>
        <button class="btn-sm" onclick="startEdit('${key}')">Изменить</button>
      </div>`;
  }
  const cands = (st.search && st.search.candidates) || [];
  const candHtml = cands.map((c, i) => `<div class="start-cand">
        <div><a href="${escapeHtml(safeUrl(c.url))}" target="_blank" rel="noopener">${escapeHtml(c.domain)}</a>
          ${c.title ? `<span class="start-src">${escapeHtml(c.title)}</span>` : ''}
          ${c.why ? `<div class="start-why">${escapeHtml(c.why)}</div>` : ''}</div>
        <div class="start-cand-act">
          <button class="btn-sm" onclick="startCandidate('${key}',${Number(i)},true)">Да, это он</button>
          <button class="btn-sm" onclick="startCandidate('${key}',${Number(i)},false)">Нет</button>
        </div>
      </div>`).join('');
  const searchBtn = st.search && st.search.available && !st.search.done
    ? `<button class="btn-sm" onclick="startSearch('${key}')">Найти сайт</button>` : '';
  const noneFound = st.search && st.search.done && !cands.length
    ? '<div class="hint" style="margin:4px 0 0">Поиск ничего не нашёл — попробуйте Яндекс.</div>' : '';
  const year = String(st.date).slice(0, 4);
  const query = `${st.name} ${year} официальный сайт`;
  const yandex = `https://yandex.ru/search/?text=${encodeURIComponent(query)}`;
  return `<div class="start-site">
      ${candHtml ? `<div class="start-cands"><div class="start-label">Это сайт старта?</div>${candHtml}</div>` : ''}
      ${noneFound}
      <div class="start-find">
        ${searchBtn}
        <a class="btn-sm" href="${escapeHtml(yandex)}" target="_blank" rel="noopener">Найти в Яндексе</a>
      </div>
      <div class="start-manual">
        <input type="url" id="start-url-${key}" maxlength="500" placeholder="Ссылка на сайт старта"
               aria-label="Ссылка на сайт старта «${escapeHtml(st.name)}»">
        <button class="btn-sm" onclick="startManual('${key}')">Сохранить</button>
        ${editing && site ? `<button class="btn-sm" onclick="startClear('${key}')">Убрать сайт</button>
          <button class="btn-sm" onclick="startEdit('')">Отмена</button>` : ''}
      </div>
      <span class="save-msg" id="start-msg-${key}"></span>
    </div>`;
}

// Старт из серии (каталог, например SuperHalfs): ссылка на новости серии
function startSeriesHtml(st) {
  const s = st.series;
  if (!s || !safeUrl(s.url)) return '';
  return `<div class="start-series">
      <a href="${escapeHtml(s.url)}" target="_blank" rel="noopener">Новости серии ${escapeHtml(s.name || '')}</a>
    </div>`;
}

function startCardHtml(st) {
  const key = startKeyArg(st.key);
  const left = startDaysLeft(st);
  const day = localDate(st.date);
  const date = day ? `${ddmm(day)}.${day.getFullYear()}` : escapeHtml(st.date);
  const plans = (st.plans || []).map(p => escapeHtml(p.name || 'план')).join(', ');
  const km = st.distance_km ? ` · ${km1(st.distance_km)} км` : '';
  const result = left < 0 && !st.has_result
    ? `<button class="btn-primary" onclick="startResult('${key}')">Внести результат</button>` : '';
  return `<div class="start-card" id="start-${key}">
      <div class="start-head">
        <div><div class="start-name">${escapeHtml(st.name)}</div>
          <div class="start-meta">${date} · ${startWhen(left)}${escapeHtml(km)}${st.city ? ' · ' + escapeHtml(st.city) : ''}</div></div>
        <span class="badge ${st.kind === 'main' ? 'badge-race' : 'badge-dev'}">${st.kind === 'main' ? 'главный' : 'промежуточный'}</span>
      </div>
      ${plans ? `<div class="start-plans">План: ${plans}</div>` : ''}
      ${left >= 0 ? startSiteHtml(st) : ''}
      ${startSeriesHtml(st)}
      ${result}
    </div>`;
}

function renderStarts() {
  const el = document.getElementById('starts-list');
  if (!el) return;
  if (!STARTS) { el.innerHTML = '<div class="empty">Загрузка…</div>'; return; }
  const list = STARTS.starts || [];
  el.innerHTML = list.length ? list.map(startCardHtml).join('')
    : '<div class="empty">Стартов пока нет. Они берутся из планов: дата гонки в «Цели и датах плана» и дни «СТАРТ …» в неделях.</div>';
  focusStartCard();
}

function findStart(key) { return ((STARTS && STARTS.starts) || []).find(s => s.key === key); }

function startMsg(key, text, ok) {
  const el = document.getElementById('start-msg-' + key);
  if (el) flashMsg(el, text, ok, 4000);
}

async function startSiteAction(key, body) {
  try {
    const res = await fetch(`${API_URL}starts/${encodeURIComponent(key)}/site`, {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(body),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw await apiError(res);
    const data = await res.json();
    startEditKey = null;
    replaceStart(data.start);
  } catch (e) {
    startMsg(key, '⚠ ' + e.message, false);
  }
}

function replaceStart(start) {
  if (!start || !STARTS) return;
  STARTS.starts = STARTS.starts.map(s => s.key === start.key ? start : s);
  renderStarts();
}

function startEdit(key) { startEditKey = key || null; renderStarts(); }

function startCandidate(key, idx, yes) {
  const st = findStart(key);
  const cand = st && st.search && st.search.candidates[idx];
  if (!cand) return;
  startSiteAction(key, { action: yes ? 'confirm' : 'reject', url: cand.url, source: 'search' });
}

function startManual(key) {
  const input = document.getElementById('start-url-' + key);
  const url = (input && input.value || '').trim();
  if (!safeUrl(url)) { startMsg(key, '⚠ Нужна ссылка, начинающаяся с http:// или https://', false); return; }
  startSiteAction(key, { action: 'manual', url });
}

function startClear(key) {
  if (!confirm('Убрать сайт этого старта? Его можно будет указать снова.')) return;
  startSiteAction(key, { action: 'clear' });
}

async function startSearch(key) {
  startMsg(key, 'Ищем сайт…', true);
  try {
    const res = await fetch(`${API_URL}starts/${encodeURIComponent(key)}/site/search`, {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: '{}',
    });
    if (res.status === 401) { handleAuthError(); return; }
    const data = await res.json().catch(() => ({}));
    if (res.status === 429 && data.error === 'daily_limit_reached') throw new Error('дневной лимит обращений к ИИ исчерпан');
    if (res.status === 429) throw new Error('сервер занят, попробуйте ещё раз');
    if (!res.ok) throw new Error(data.error === 'search_failed' ? 'поиск не удался, попробуйте позже' : 'HTTP ' + res.status);
    replaceStart(data.start);
  } catch (e) {
    startMsg(key, '⚠ ' + e.message, false);
  }
}

// «Внести результат»: форма результата с названием, датой и стандартной дистанцией
function startResult(key) {
  const st = findStart(key);
  if (!st) return;
  if (typeof endRaceEdit === 'function') endRaceEdit();
  showTab('races');
  document.getElementById('r-name').value = st.name;
  document.getElementById('r-date').value = st.date;
  const label = startDistLabel(st.distance_km);
  if (label) document.getElementById('r-dist').value = label;
  const card = document.getElementById('r-card');
  if (card) card.scrollIntoView({ block: 'start' });
  document.getElementById('r-time').focus();
}

// Переход из новости к старту в «Впереди»
// Подсветку ставит renderStarts: showTab('races') перезапрашивает старты, и
// список перерисовывается уже после перехода.
function openStart(key) {
  startFocusKey = startKeyArg(key) || null;
  showTab('races');
}

function focusStartCard() {
  if (!startFocusKey) return;
  const card = document.getElementById('start-' + startFocusKey);
  if (!card) return;
  startFocusKey = null;
  card.scrollIntoView({ block: 'center' });
  card.classList.add('start-focus');
  setTimeout(() => card.classList.remove('start-focus'), 2000);
}

// ── Лента ──
function newsItemHtml(n) {
  const key = startKeyArg(n.start_key);
  const toStart = key ? `<button class="btn-sm" onclick="openStart('${key}')">К старту</button>` : '';
  const src = n.source && safeUrl(n.source.url)
    ? `<a class="news-src" href="${escapeHtml(n.source.url)}" target="_blank" rel="noopener">${escapeHtml(n.source.name)}</a>` : '';
  let body = n.text ? `<div class="news-text">${escapeHtml(n.text)}</div>` : '';
  if (n.kind === 'checklist') {
    const lines = (n.items || []).map(i => '<li>' + escapeHtml(i) + '</li>').join('');
    body += `<ul class="news-list">${lines}</ul>`;
  }
  if (n.kind === 'forecast' && n.weather) {
    const r = n.weather.at_run || {};
    const wear = Object.values(n.clothing || {}).flat().filter(Boolean).map(String);
    body = `<div class="news-text">${escapeHtml(n.weather.icon || '')} ${escapeHtml(n.weather.summary || '')} · в ${escapeHtml(r.time || '')} ${wxDeg(r.t)} (ощущается ${wxDeg(r.feels)})</div>`
      + (wear.length ? `<div class="news-text">Надеть: ${escapeHtml(wear.join(', '))}</div>` : '');
  }
  const action = n.kind === 'result'
    ? `<button class="btn-primary" onclick="startResult('${key}')">Внести результат</button>` : toStart;
  return `<div class="news-item news-${escapeHtml(n.kind)}">
      <div class="news-title">${escapeHtml(n.title)}</div>
      ${body}
      <div class="news-foot">${src}${action}</div>
    </div>`;
}

function renderNews() {
  const mine = document.getElementById('news-starts');
  const season = document.getElementById('news-season');
  if (!mine || !season) return;
  if (!NEWS) { mine.innerHTML = season.innerHTML = '<div class="empty">Загрузка…</div>'; return; }
  const own = NEWS.filter(n => n.kind !== 'season');
  const facts = NEWS.filter(n => n.kind === 'season');
  mine.innerHTML = own.length ? own.map(newsItemHtml).join('')
    : '<div class="empty">Новостей о стартах нет. Старты берутся из планов — укажите дату гонки в «Цели и датах плана».</div>';
  season.innerHTML = facts.length ? facts.map(newsItemHtml).join('')
    : '<div class="empty">Сезонных фактов на сегодня нет.</div>';
}

// Карточка главной новости на «Сегодня»
function todayNewsHtml() {
  const top = (NEWS || [])[0];
  return top ? `<div class="card today-news">${newsItemHtml(top)}</div>` : '';
}

function renderRaces() {
  const el = document.getElementById('races-list');
  if (!el) return;
  const active = races.filter(r => !r.deleted);
  if (!active.length) {
    el.innerHTML = '<div class="empty">Забегов пока нет. Добавьте первый!</div>';
    return;
  }
  el.innerHTML = active.map(r => {
    const pace = calcRacePace(r.dist_label, r.time);
    const badgeClass = DIST_BADGE[r.dist_label] || 'badge-5k';
    const label = DIST_LABEL[r.dist_label] || r.dist_label;
    const date = String(r.date ?? '');
    return `<div class="run-item">
      <div class="run-date">${escapeHtml(date.slice(5))}<br><span style="opacity:.6">${escapeHtml(date.slice(0,4))}</span></div>
      <div class="run-info">
        <div class="run-title">${escapeHtml(r.name)}</div>
        <div class="run-meta">
          <span class="badge ${badgeClass}" style="margin-right:6px">${escapeHtml(label)}</span>
          ${escapeHtml(r.time)}${pace ? ` · ${escapeHtml(pace)}/км` : ''}
        </div>
      </div>
      <button class="btn-sm" title="Изменить" onclick="startRaceEdit(${Number(r.id)})" style="flex-shrink:0">✎</button>
      <button class="btn-sm" onclick="deleteRace(${Number(r.id)})" style="flex-shrink:0;color:var(--c-danger)">✕</button>
    </div>`;
  }).join('');
}

function showRunDetail(id) {
  const run = runs.find(r => r.id === id);
  if (!run) return;
  openRunDetail(run, {
    detailsUrl: `${API_URL}runs/${id}/details`,
    onDelete: () => { closeRunDetail(); deleteRun(id); },
    onAiReview: () => aiReviewRun(id),
    onEdit: () => startRunEdit(id),                             // #76
    onHistory: () => showRunHistory(id),
    load: LOAD && LOAD.runs ? LOAD.runs[String(id)] : null,    // #66
  });
}

// Карточка пробежки. Источник задаётся снаружи: своя пробежка или пробежка
// спортсмена на экране тренера (#44) — там без onDelete, onAiReview, onEdit и
// onHistory, кнопки скрыты: тренер чужую пробежку не скрывает, не правит, её
// историю не читает и со своим ИИ её не разбирает.
function openRunDetail(run, { detailsUrl, onDelete = null, onAiReview = null,
                              onEdit = null, onHistory = null, load = null }) {
  const typeLabels = {easy:'Лёгкий бег',interval:'Интервалы',tempo:'Темповый',
                      long:'Длительный',race:'Соревнование',recovery:'Восстановительный'};
  const feelLabels = {great:'Отлично 😊',good:'Хорошо 🙂',ok:'Нормально 😐',
                      hard:'Тяжело 😓',bad:'Плохо 😔'};
  const pace = parsePace(run.pace);
  const pc = pace ? (pace<4.8?'pace-good':pace<5.3?'pace-ok':'pace-off') : '';
  const loadText = runLoadText(load);
  document.getElementById('rd-title').textContent =
    `${typeLabels[run.type] || run.type} · ${run.date}`;
  // Атрибуция Garmin — сразу под заголовком (garmin-brand-attribution, решение 2)
  const rdSource = document.getElementById('rd-source');
  rdSource.textContent = isGarminRun(run) ? garminSourceLabel(run) : '';
  rdSource.style.display = isGarminRun(run) ? '' : 'none';
  detailRun = run;
  const rows = [
    ['Дата',         escapeHtml(run.date)],
    ['Дистанция',    `${escapeHtml(String(run.dist))} км`],
    run.time  ? ['Время',        escapeHtml(run.time)]  : null,
    run.pace  ? ['Темп',         `<span class="${pc}">${escapeHtml(run.pace)}/км</span>`] : null,
    run.hr    ? ['Пульс',        `${escapeHtml(run.hr)} уд/мин`]   : null,
    loadText  ? ['Нагрузка',     loadText] : null,               // #66
    ['Самочувствие', feelLabels[run.feel] || escapeHtml(run.feel) || '—'],
    run.notes ? ['Заметки',      `<span style="font-style:italic">${escapeHtml(run.notes)}</span>`] : null,
  ].filter(Boolean);
  document.getElementById('rd-body').innerHTML = rows
    .map(([label, val]) =>
      `<div class="detail-row">
         <span class="detail-label">${label}</span>
         <span style="text-align:right">${val}</span>
       </div>`)
    .join('');
  const deleteBtn = document.getElementById('rd-delete-btn');
  deleteBtn.style.display = onDelete ? '' : 'none';
  deleteBtn.onclick = onDelete;
  const aiBtn = document.getElementById('rd-ai-btn');
  aiBtn.style.display = onAiReview ? '' : 'none';
  aiBtn.onclick = onAiReview;
  for (const [btnId, handler] of [['rd-edit-btn', onEdit], ['rd-history-btn', onHistory]]) {
    const btn = document.getElementById(btnId);
    btn.style.display = handler ? '' : 'none';
    btn.onclick = handler;
  }
  document.getElementById('run-detail-overlay').classList.add('active');

  // Графики из FIT-данных (если есть)
  destroyDetailCharts();
  const chartsEl = document.getElementById('rd-charts');
  if (run.details_available) {
    chartsEl.innerHTML = '<div class="empty" style="padding:1rem">⏳ Загружаю детали тренировки…</div>';
    loadRunDetailCharts(detailsUrl);
  } else {
    chartsEl.innerHTML = '';
  }
}

let detailCharts = [];
let detailRun = null;           // пробежка открытой карточки: атрибуция над графиками
function destroyDetailCharts() {
  detailCharts.forEach(c => { try { c.destroy(); } catch (e) {} });
  detailCharts = [];
}

async function loadRunDetailCharts(detailsUrl) {
  const chartsEl = document.getElementById('rd-charts');
  try {
    const res = await fetch(detailsUrl, { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const details = await res.json();
    // Модалку могли закрыть/переключить пока грузилось
    if (!document.getElementById('run-detail-overlay').classList.contains('active')) return;
    renderDetailCharts(details);
  } catch (e) {
    chartsEl.innerHTML = `<div class="empty" style="padding:1rem;color:var(--c-danger)">⚠ Не удалось загрузить детали: ${escapeHtml(e.message)}</div>`;
  }
}

// Прореживание параллельных массивов до maxPoints точек
function downsample(arrays, maxPoints) {
  const n = arrays[0].length;
  if (n <= maxPoints) return arrays;
  const step = Math.ceil(n / maxPoints);
  return arrays.map(arr => arr.filter((_, i) => i % step === 0));
}

function renderDetailCharts(details) {
  const chartsEl = document.getElementById('rd-charts');
  const s = details.samples || {};
  const laps = details.laps || [];
  const t = s.t_offset_sec || [];

  if (!t.length && !laps.length) {
    chartsEl.innerHTML = '<div class="empty" style="padding:1rem">Нет детальных данных по этой тренировке</div>';
    return;
  }

  let html = isGarminRun(detailRun)
    ? `<div class="garmin-badge rd-charts-source">Данные: ${escapeHtml(garminSourceLabel(detailRun))}</div>` : '';
  if (t.length) {
    html += '<div class="card-title" style="margin-top:18px">Пульс по времени</div><div class="chart-wrap" style="height:160px"><canvas id="rd-hr-chart"></canvas></div>';
    html += '<div class="card-title" style="margin-top:14px">Темп по времени</div><div class="chart-wrap" style="height:160px"><canvas id="rd-pace-chart"></canvas></div>';
    if ((s.altitude_m || []).some(v => v != null)) {
      html += '<div class="card-title" style="margin-top:14px">Высота</div><div class="chart-wrap" style="height:120px"><canvas id="rd-alt-chart"></canvas></div>';
    }
  }
  if (laps.length > 1) {
    html += '<div class="card-title" style="margin-top:14px">Темп по кругам</div><div class="chart-wrap" style="height:150px"><canvas id="rd-laps-chart"></canvas></div>';
  }
  chartsEl.innerHTML = html;

  // Прореживаем сэмплы для лёгкости рендера (до ~200 точек)
  const [td, hrd, pacd, altd] = downsample(
    [t, s.hr || [], s.pace_sec_per_km || [], s.altitude_m || []], 200);
  const timeLabels = td.map(sec => secondsToTime(sec));

  const baseOpts = {
    responsive: true, maintainAspectRatio: false,
    plugins: { legend: { display: false } },
    elements: { point: { radius: 0 } },
    scales: { x: { ticks: { font: { size: 9 }, maxTicksLimit: 8 } } },
  };

  if (t.length) {
    // Пульс
    detailCharts.push(new Chart(document.getElementById('rd-hr-chart'), {
      type: 'line',
      data: { labels: timeLabels, datasets: [{
        data: hrd, borderColor: '#A32D2D', backgroundColor: 'rgba(163,45,45,0.08)',
        borderWidth: 1.5, fill: true, tension: 0.2, spanGaps: true }] },
      options: { ...baseOpts, scales: { ...baseOpts.scales,
        y: { beginAtZero: false, ticks: { font: { size: 10 } } } } },
    }));

    // Темп (мин/км, ось перевёрнута — быстрее сверху)
    const paceMin = pacd.map(v => v ? +(v / 60).toFixed(2) : null);
    detailCharts.push(new Chart(document.getElementById('rd-pace-chart'), {
      type: 'line',
      data: { labels: timeLabels, datasets: [{
        data: paceMin, borderColor: '#185FA5', backgroundColor: 'rgba(24,95,165,0.08)',
        borderWidth: 1.5, fill: true, tension: 0.2, spanGaps: true }] },
      options: { ...baseOpts, scales: { ...baseOpts.scales,
        y: { reverse: true, ticks: { font: { size: 10 }, callback: v => v ? formatPace(v) : '' } } } },
    }));

    // Высота
    if ((s.altitude_m || []).some(v => v != null)) {
      detailCharts.push(new Chart(document.getElementById('rd-alt-chart'), {
        type: 'line',
        data: { labels: timeLabels, datasets: [{
          data: altd, borderColor: '#6b6a65', backgroundColor: 'rgba(107,106,101,0.12)',
          borderWidth: 1, fill: true, tension: 0.2, spanGaps: true }] },
        options: { ...baseOpts, scales: { ...baseOpts.scales,
          y: { ticks: { font: { size: 10 } } } } },
      }));
    }
  }

  // Темп по кругам — столбики
  if (laps.length > 1) {
    const lapPaceMin = laps.map(l => {
      const p = parsePace(l.pace);
      return p ? +p.toFixed(2) : null;
    });
    detailCharts.push(new Chart(document.getElementById('rd-laps-chart'), {
      type: 'bar',
      data: { labels: laps.map(l => l.lap), datasets: [{
        data: lapPaceMin, backgroundColor: '#1D9E75', borderRadius: 3 }] },
      options: { ...baseOpts, elements: {}, scales: {
        x: { ticks: { font: { size: 9 } } },
        y: { reverse: true, ticks: { font: { size: 10 }, callback: v => v ? formatPace(v) : '' } } } },
    }));
  }
}

function closeRunDetail(event) {
  if (event && event.target !== document.getElementById('run-detail-overlay')) return;
  document.getElementById('run-detail-overlay').classList.remove('active');
  destroyDetailCharts();
}

// ── История правок, скрытые и восстановление (#76) ──
// Версии пробежки и старта пишет сервер (#75). Здесь — их показ: что
// поменялось от версии к версии, список скрытых и возврат скрытой записи.
const RUN_HISTORY_FIELDS = [['date', 'Дата'], ['dist', 'Дистанция'], ['type', 'Тип'],
  ['time', 'Время'], ['pace', 'Темп'], ['hr', 'Пульс'], ['feel', 'Самочувствие'],
  ['plan_id', 'План'], ['notes', 'Заметки']];
const RACE_HISTORY_FIELDS = [['name', 'Название'], ['date', 'Дата'],
  ['dist_label', 'Дистанция'], ['time', 'Время']];
const FEEL_LABEL = { great: 'Отлично', good: 'Хорошо', ok: 'Нормально', hard: 'Тяжело', bad: 'Плохо' };
const ENTITY_AUTHOR_LABEL = { athlete: 'Вы', migration: 'Перенос данных' };

// Значение поля в истории — текстом, подписью вместо кода. В разметку оно
// попадает только через escapeHtml.
function historyValue(field, value) {
  if (value == null || value === '') return '—';
  if (field === 'type') return RUN_TYPE_LABELS[value] || String(value);
  if (field === 'feel') return FEEL_LABEL[value] || String(value);
  if (field === 'dist_label') return DIST_LABEL[value] || String(value);
  if (field === 'dist') return `${value} км`;
  if (field === 'plan_id') {
    const plan = PLANS.find(p => p.id === value);
    return plan ? planLabel(plan) : 'другой план';
  }
  return String(value);
}

// «Дистанция: 10 км → 10.5 км» — поля, которые версия поменяла.
function historyChanges(kind, before, after) {
  const fields = kind === 'run' ? RUN_HISTORY_FIELDS : RACE_HISTORY_FIELDS;
  return fields
    .filter(([f]) => String(before[f] ?? '') !== String(after[f] ?? ''))
    .map(([f, label]) => `${label}: ${historyValue(f, before[f])} → ${historyValue(f, after[f])}`);
}

function entityHistoryHtml(kind, data) {
  const versions = (data && data.versions) || [];
  if (!versions.length) return '<div class="empty">Правок ещё не было</div>';
  return versions.map((v, i) => {
    const snap = v[kind];
    // Сравниваем с ближайшей более старой версией, у которой есть снимок
    // полей: у версии до #75 (только детали FIT) его нет.
    const older = versions.slice(i + 1).find(o => o[kind]);
    const changes = snap && older ? historyChanges(kind, older[kind], snap) : [];
    return `<div class="history-row">
      <div class="history-head">
        <span class="history-who">${escapeHtml(ENTITY_AUTHOR_LABEL[v.author] || 'Вы')}</span>
        <span class="chat-time">${chatTime(v.created_at)} · версия ${Number(v.version)}</span>
      </div>
      ${v.change_reason ? `<div class="history-why">${escapeHtml(v.change_reason)}</div>` : ''}
      ${v.fit_attached && snap ? '<div class="history-why">приложен FIT</div>' : ''}
      ${changes.length ? `<ul class="history-diff">${changes.map(c => `<li>${escapeHtml(c)}</li>`).join('')}</ul>` : ''}
    </div>`;
  }).join('') +
    (data.has_more ? '<p class="hint" style="margin:10px 0 0">Показаны последние правки.</p>' : '');
}

// Пробежка — из журнала или из списка скрытых: историю открывают оттуда и оттуда.
function knownEntity(kind, id) {
  const list = kind === 'run' ? runs : races;
  return list.find(r => r.id === id) || HIDDEN[kind].items.find(r => r.id === id) || null;
}

function showRunHistory(id) {
  const run = knownEntity('run', id);
  showHistory(`${API_URL}runs/${Number(id)}/history`,
              run ? `История пробежки от ${shortDate(run.date)}` : 'История пробежки',
              data => entityHistoryHtml('run', data));
}

function showRaceHistory(id) {
  const race = knownEntity('race', id);
  showHistory(`${API_URL}races/${Number(id)}/history`,
              race ? `История забега «${race.name || ''}»` : 'История забега',
              data => entityHistoryHtml('race', data));
}

// Скрытые грузятся по кнопке: обычный список их не отдаёт (#75), и тянуть
// их при каждом запуске приложения незачем.
const HIDDEN = { run: { open: false, items: [] }, race: { open: false, items: [] } };
const HIDDEN_TITLE = { run: 'Скрытые пробежки', race: 'Скрытые забеги' };

function resetHidden() {
  for (const kind of Object.keys(HIDDEN)) {
    HIDDEN[kind] = { open: false, items: [] };
    const el = document.getElementById(`hidden-${kind}s`);
    el.style.display = 'none'; el.innerHTML = '';
    document.getElementById(`hidden-${kind}s-btn`).textContent = HIDDEN_TITLE[kind];
  }
}

function toggleHidden(kind) {
  const state = HIDDEN[kind];
  state.open = !state.open;
  document.getElementById(`hidden-${kind}s`).style.display = state.open ? '' : 'none';
  document.getElementById(`hidden-${kind}s-btn`).textContent =
    state.open ? 'Свернуть скрытые' : HIDDEN_TITLE[kind];
  if (state.open) loadHidden(kind);
}

async function loadHidden(kind) {
  const el = document.getElementById(`hidden-${kind}s`);
  el.innerHTML = '<div class="empty">Загрузка…</div>';
  try {
    const res = await fetch(`${API_URL}${kind}s/hidden`, { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw await apiError(res);
    HIDDEN[kind].items = await res.json();
    renderHidden(kind);
  } catch (e) {
    el.innerHTML = `<div class="empty">Не удалось загрузить: ${escapeHtml(e.message)}</div>`;
  }
}

function renderHidden(kind) {
  const el = document.getElementById(`hidden-${kind}s`);
  const items = HIDDEN[kind].items;
  el.innerHTML = items.length ? items.map(r => hiddenItemHtml(kind, r)).join('')
    : `<div class="empty">${kind === 'run' ? 'Скрытых пробежек нет' : 'Скрытых забегов нет'}</div>`;
}

// Строка скрытой записи. id в обработчики — только числом.
function hiddenItemHtml(kind, r) {
  const id = Number(r.id);
  const date = String(r.date ?? '');
  const title = kind === 'run'
    ? `${RUN_TYPE_LABELS[r.type] || r.type || 'Пробежка'} — ${r.dist} км`
    : `${r.name || 'Забег'} · ${DIST_LABEL[r.dist_label] || r.dist_label || ''}`;
  const historyCall = kind === 'run' ? `showRunHistory(${id})` : `showRaceHistory(${id})`;
  const restoreCall = kind === 'run' ? `restoreRun(${id})` : `restoreRace(${id})`;
  return `<div class="run-item">
      <div class="run-date">${escapeHtml(date.slice(5))}<br><span style="opacity:.6">${escapeHtml(date.slice(0, 4))}</span></div>
      <div class="run-info">
        <div class="run-title">${escapeHtml(title)}</div>
        <div class="run-meta">${r.deleted_at ? `скрыто ${chatTime(r.deleted_at)}` : 'скрыто'}</div>
      </div>
      <button class="btn-sm" title="История правок" onclick="${historyCall}" style="flex-shrink:0">🕘</button>
      <button class="btn-sm" onclick="${restoreCall}" style="flex-shrink:0">Восстановить</button>
    </div>`;
}

async function apiRestore(kind, id) {
  const res = await fetch(`${API_URL}${kind}/${Number(id)}/restore`,
                          { method: 'POST', headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw await apiError(res);
  return res.json();
}

async function restoreRun(id) {
  try {
    await apiRestore('runs', id);
    await loadRunsFromCloud();       // и выполнение плана, и нагрузку (#66)
    if (HIDDEN.run.open) loadHidden('run');
  } catch (e) { alert('Не удалось восстановить: ' + e.message); }
}

async function restoreRace(id) {
  try {
    await apiRestore('races', id);
    await loadRacesFromCloud();
    loadTrainingLoad();              // забег мог стать основой порога (#66)
    if (HIDDEN.race.open) loadHidden('race');
  } catch (e) { alert('Не удалось восстановить: ' + e.message); }
}

// Раскладка пробежек по неделям плана — по тем же окнам, что и в таблице
// (#41). Прежняя формула делила миллисекунды на семь суток от plan_start и
// с подписями недель не совпадала.
function weekBuckets(runsList, n) {
  const wins = weekWindows();
  const anchor = planAnchor();     // недели за концом плана — по семь дней от начала
  const bounds = Array.from({length: n}, (_, i) =>
    wins[i] || [addDays(anchor, 7 * i), addDays(anchor, 7 * i + 6)]);
  const km = Array(n).fill(0);
  runsList.forEach(r => {
    const d = localDate(r.date);
    if (!d) return;
    for (let i = 0; i < n; i++) {
      if (d >= bounds[i][0] && d <= bounds[i][1]) { km[i] += (+r.dist || 0); break; }
    }
  });
  return km.map(v => +v.toFixed(1));
}

// Конфигурация недельного графика «план и факт». planned/exact могут быть
// null — тогда рисуется один факт. Используется и на экране тренера (#44).
function weekChartConfig(n, planned, exact, actual) {
  const datasets = [];
  if (planned) datasets.push({
    label: 'план',
    data: planned,
    // Неточные недели — бледнее: там нижняя граница, а не плановый объём.
    backgroundColor: exact.map(e => e ? 'rgba(24,95,165,0.40)' : 'rgba(24,95,165,0.15)'),
    borderRadius: 4,
  });
  datasets.push({label:'факт', data: actual, backgroundColor:'#1D9E75', borderRadius:4});
  return {
    type:'bar',
    data:{labels:Array.from({length:n},(_,i)=>`Нед ${i+1}`),datasets},
    options:{responsive:true,maintainAspectRatio:false,
      plugins:{legend:{display:datasets.length>1,labels:{boxWidth:12,font:{size:11}}},
        tooltip:{callbacks:{label:ctx=>{
          const v=ctx.parsed.y;
          if(ctx.dataset.label!=='план') return `факт ${v} км`;
          return exact && exact[ctx.dataIndex] ? `план ${v} км` : `план не меньше ${v} км`;
        }}}},
      scales:{x:{ticks:{font:{size:10},autoSkip:false,maxRotation:45}},y:{beginAtZero:true}}}};
}

let wChart=null,pChart=null;
function renderCharts() {
  const activeRuns = scopedRuns();
  const n = planWeeks();
  // План берём из compliance — он же считает и «не меньше» для неточных
  // недель. При области «все» пробежки идут из разных планов, и плановая
  // линия к ним не относится.
  const weeks = (runScope === 'plan') ? compliantWeeks() : null;
  const actual = weeks ? weeks.map(w => w.actual_km) : weekBuckets(activeRuns, n);
  const planned = weeks ? weeks.map(w => w.planned_km || null) : null;
  const exact = weeks ? weeks.map(w => w.complete) : null;
  const sortedRuns = [...activeRuns].sort((a,b) => String(a.date).localeCompare(String(b.date)));

  // В области «без плана» недельного графика нет (#71): недели — это окна
  // активного плана, а пробежки этой области почти все вне них. Карточку
  // показываем до создания графика: в скрытой Chart.js получит нулевой размер.
  const showWeeks = runScope !== 'none';
  document.getElementById('week-chart-card').style.display = showWeeks ? '' : 'none';
  if(wChart){wChart.destroy();wChart=null;}
  if (showWeeks)
    wChart=new Chart(document.getElementById('weekChart').getContext('2d'),
                     weekChartConfig(n, planned, exact, actual));
  if(pChart)pChart.destroy();
  setGarminNote('stats-garmin', activeRuns);
  pChart=new Chart(document.getElementById('paceChart').getContext('2d'),{type:'line',data:{labels:sortedRuns.map(r=>String(r.date).slice(5)),datasets:[{label:'темп',data:sortedRuns.map(r=>{const p=parsePace(r.pace);return p?+p.toFixed(2):null;}),borderColor:'#185FA5',backgroundColor:'rgba(24,95,165,0.08)',pointRadius:4,tension:.3,spanGaps:true}]},options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{display:false}},scales:{y:{reverse:true,ticks:{callback:v=>v?formatPace(v):''},beginAtZero:false},x:{ticks:{font:{size:10}}}}}});
  renderLoadCard('athlete');
}

// ── Нагрузка (#66) ──
// Две оси: по темпу (rTSS, 100 = час на пороге) и по пульсу (TRIMP). Считает
// бэкенд, здесь только показ. Карточка одна на спортсмена и тренера — у
// тренера тот же ответ, но без порога и параметров профиля, и подсказки от
// третьего лица.

const LOAD_BAND_LABELS = { low: 'ниже обычного', ok: 'в норме', high: 'выше обычного', spike: 'резкий рост' };
const LOAD_BAND_COLORS = { low: '#85B7EB', ok: '#1D9E75', high: '#EF9F27', spike: '#E24B4A' };
const LOAD_COST_LABELS = { usual: 'как обычно', higher: 'дороже обычного', lower: 'дешевле обычного' };
const LOAD_COST_HINTS = { usual: 'пульс как обычно при той же работе',
                          higher: 'пульс выше обычного при той же работе',
                          lower: 'пульс ниже обычного при той же работе' };
const LOAD_AXES = {
  ext: { unit: 'rTSS', label: 'По темпу', help: 'rtss', term: 'нагрузка по темпу, rTSS' },
  int: { unit: 'TRIMP', label: 'По пульсу', help: 'trimp', term: 'нагрузка по пульсу, TRIMP' },
};

// Кнопка «ⓘ» (#64): открывает справку на объяснении термина. Якорь и термин —
// константы из кода, не данные сервера.
function infoLinkHtml(anchor, term) {
  return `<button type="button" class="info-link" aria-label="Справка: ${term}" `
    + `onclick="showHelp('${anchor}', event)">ⓘ</button>`;
}
const LOAD_VIEWS = {
  athlete: { body: 'load-body', canvas: 'loadChart', axis: null, chart: null },
  coach: { body: 'coach-load-body', canvas: 'coachLoadChart', axis: null, chart: null },
};
const LOAD_REFILL_TRIES = 3;    // сколько раз подряд дочитывать историю, пока сервер считает
// Номер последнего запроса /load: запросы идут и после пробежек, и после
// профиля, и после забегов, а ответ на более ранний не должен затереть свежий.
let LOAD_SEQ = 0;

function readLoadCache() {
  try { return JSON.parse(localStorage.getItem(ck('running_tracker_load')) || 'null'); }
  catch (e) { return null; }
}

// Сервер за вызов дочитывает не больше 60 пробежек. Осталось ещё — просим
// снова, чтобы история посчиталась за один заход, а не за несколько.
async function loadTrainingLoad(attempt = 0) {
  const seq = ++LOAD_SEQ;
  let fresh = false;
  try {
    const res = await fetch(API_URL + 'load', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    if (seq !== LOAD_SEQ) return;           // пока шёл запрос, ушёл более свежий
    LOAD = data;
    fresh = true;
    try { localStorage.setItem(ck('running_tracker_load'), JSON.stringify(LOAD)); } catch (e) {}
  } catch (e) {
    if (seq !== LOAD_SEQ) return;
    // Нет связи — остаётся прошлый ответ из кэша.
  }
  renderToday();
  if (document.getElementById('tab-stats').classList.contains('active')) renderLoadCard('athlete');
  // Дочитываем историю, только пока сервер отвечает и говорит, что ещё считает:
  // pending из кэша без связи — не повод слать запросы подряд.
  if (fresh && LOAD.pending > 0 && attempt < LOAD_REFILL_TRIES) loadTrainingLoad(attempt + 1);
}

function loadViewData(view) { return view === 'coach' ? COACH.load : LOAD; }

function loadRatioText(ratio) { return '×' + Number(ratio).toFixed(2).replace('.', ','); }

function isoDdmm(iso) { return String(iso || '').slice(8, 10) + '.' + String(iso || '').slice(5, 7); }

function loadAxesOf(load) {
  return ['ext', 'int'].filter(a => ((a === 'ext' ? load.external : load.internal) || {}).method);
}

// Оценка периода по оси: «×1,31 · выше обычного» или «мало данных».
function loadVerdictHtml(axis) {
  if (!axis || !axis.band || !LOAD_BAND_LABELS[axis.band]) {
    return '<span class="load-pill none">мало данных для сравнения</span>';
  }
  const band = axis.band;
  const ratio = loadRatioText(axis.ratio);
  return `<span class="load-pill ${band}">${ratio} · ${LOAD_BAND_LABELS[band]}</span>`;
}

function loadValueText(axis, unit) {
  return `${axis.unknown ? 'не меньше ' : ''}${Number(axis.load)} ${unit}`;
}

function loadTileHtml(period, key) {
  const axis = period && period[key];
  if (!axis) return '';
  const value = loadValueText(axis, LOAD_AXES[key].unit);
  return `<div class="load-tile">
      <div class="load-tile-label">${LOAD_AXES[key].label}, последние 7 дней${infoLinkHtml(LOAD_AXES[key].help, LOAD_AXES[key].term)}</div>
      <div class="load-tile-value">${value}</div>${loadVerdictHtml(axis)}
    </div>`;
}

function loadCostTileHtml(load) {
  if (!loadAxesOf(load).includes('ext') || !loadAxesOf(load).includes('int')) return '';
  const cost = load.rolling && load.rolling.cost;
  const label = `<div class="load-tile-label">Цена работы${infoLinkHtml('cost', 'цена работы')}</div>`;
  if (!cost || !LOAD_COST_LABELS[cost.band]) {
    return `<div class="load-tile">${label}
      <div class="load-tile-value">—</div>
      <div class="load-tile-note">Нужны хотя бы 2 лёгкие или длительные пробежки за неделю и 4 за месяц до неё — с пульсом и темпом.</div></div>`;
  }
  const band = cost.band;
  const pct = `${cost.dev_pct > 0 ? '+' : ''}${Number(cost.dev_pct)} %`;
  return `<div class="load-tile">${label}
      <div class="load-tile-value">${pct}</div>
      <span class="load-pill cost-${band}">${LOAD_COST_LABELS[band]}</span>
      <div class="load-tile-note">${LOAD_COST_HINTS[band]} — на лёгких и длительных</div></div>`;
}

// Чего не хватает и что ещё считается. Спортсмену — что заполнить, тренеру —
// чего нет у спортсмена.
function loadNotes(load, coach) {
  const notes = [];
  const axes = loadAxesOf(load);
  if (!axes.includes('ext')) notes.push(coach
    ? 'Нагрузки по темпу нет: спортсмен не указал пороговый темп, и результатов забегов нет.'
    : 'Нагрузки по темпу нет: укажите пороговый темп в профиле или добавьте результат забега в «Стартах».');
  if (!axes.includes('int')) notes.push(coach
    ? 'Нагрузки по пульсу нет: у спортсмена не заполнены пульсовые данные.'
    : 'Нагрузки по пульсу нет: укажите в профиле максимальный пульс или дату рождения.');
  if (!coach && (load.internal || {}).method === 'edwards') {
    notes.push('По пульсу считается по зонам. Укажите в профиле пульс покоя и пол — расчёт станет точнее.');
  }
  if (load.pending > 0) notes.push(coach
    ? `Часть истории посчитается, когда спортсмен откроет приложение: ${Number(load.pending)} проб. пока по средним.`
    : `Часть истории ещё считается: ${Number(load.pending)} проб. пока по средним — обновится сама.`);
  return notes;
}

// Описываются только те оси, что есть. Порог спортсмену называется, тренеру — нет.
function loadHowHtml(load, coach) {
  const axes = loadAxesOf(load);
  const lines = [];
  if (axes.includes('ext')) {
    const ext = load.external || {};
    let threshold = 'Порог — пороговый темп спортсмена; сам он здесь не показывается.';
    if (!coach) {
      const basis = ext.threshold_basis;
      const source = ext.threshold_source === 'manual' ? 'задан в профиле'
        : basis ? `оценка по забегу ${escapeHtml(PB_LABELS[basis.dist_label] || basis.dist_label || '')} `
                  + `${escapeHtml(basis.time || '')} от ${escapeHtml(basis.date || '')}`
                  + (basis.stale ? ' — забег старше года, порог лучше указать в профиле' : '')
        : 'оценка';
      threshold = `Порог ${escapeHtml(ext.threshold_pace || '')}/км — ${source}.`;
    }
    lines.push(`rTSS — нагрузка по темпу с поправкой на уклон: 100 = час на пороговом темпе. ${threshold}`);
  }
  if (axes.includes('int')) lines.push((load.internal || {}).method === 'banister'
    ? 'TRIMP — по пульсу, метод Банистера: учитывает резерв пульса от покоя до максимума.'
    : 'TRIMP — по пульсовым зонам (метод Эдвардса): минуты в зоне × номер зоны.');
  lines.push('«К обычной» — неделя против среднего за 4 предыдущие: 0,8–1,3 — в норме, выше 1,5 — резкий рост.');
  if (axes.length === 2) lines.push('Цена работы — пульсовая нагрузка на единицу темповой на лёгких и '
    + 'длительных пробежках: растёт при усталости, жаре, болезни.');
  lines.push('Это ориентир, а не диагноз.');
  return `<details class="load-how"><summary>Как считается</summary><div>${lines.join('<br>')}</div></details>`;
}

function loadTooltipLines(week, key) {
  const axis = week[key];
  if (!axis) return [];
  const lines = [loadValueText(axis, LOAD_AXES[key].unit)];
  if (week.partial) lines.push('неделя идёт — оценки пока нет');
  else if (axis.band) lines.push(`${loadRatioText(axis.ratio)} к обычной (${axis.chronic}) — ${LOAD_BAND_LABELS[axis.band] || ''}`);
  else lines.push('мало данных для сравнения');
  if (axis.unknown) lines.push(`без данных: ${axis.unknown} проб. — не в счёт`);
  const total = (week.easy || 0) + (week.moderate || 0) + (week.hard || 0);
  if (week.easy !== null && week.easy !== undefined && total > 0) {
    const pct = m => Math.round(m / total * 100);
    lines.push(`лёгкая ${week.easy} мин (${pct(week.easy)} %) · средняя ${week.moderate} (${pct(week.moderate)} %) · высокая ${week.hard} (${pct(week.hard)} %)`);
  }
  return lines;
}

function loadChartConfig(load, key) {
  const weeks = load.weeks || [];
  const unit = LOAD_AXES[key].unit;
  return {
    type: 'bar',
    data: {
      labels: weeks.map(w => isoDdmm(w.start)),
      datasets: [
        { type: 'line', label: 'обычная', data: weeks.map(w => (w[key] && w[key].chronic) || null),
          borderColor: '#888780', borderDash: [4, 3], borderWidth: 1.5, pointRadius: 0,
          fill: false, spanGaps: false, order: 0 },
        { label: unit, data: weeks.map(w => (w[key] ? w[key].load : 0)), borderRadius: 4, order: 1,
          // Неделя идёт — бледнее; без оценки — серым.
          backgroundColor: weeks.map(w => w.partial ? 'rgba(29,158,117,0.35)'
            : (LOAD_BAND_COLORS[w[key] && w[key].band] || '#B4B2A9')) },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          // Неделя без обычной нагрузки — без пустой строки «обычная» в подсказке.
          filter: item => item.dataset.type !== 'line' || !!item.parsed.y,
          callbacks: {
            title: items => { const w = weeks[items[0].dataIndex]; return `${isoDdmm(w.start)}–${isoDdmm(w.end)}`; },
            label: ctx => ctx.dataset.type === 'line'
              ? `обычная ${Math.round(ctx.parsed.y)} ${unit}`
              : loadTooltipLines(weeks[ctx.dataIndex], key),
          },
        },
      },
      scales: { x: { ticks: { font: { size: 10 }, autoSkip: false, maxRotation: 45 } },
                y: { beginAtZero: true } },
    },
  };
}

function setLoadAxis(view, key) {
  LOAD_VIEWS[view].axis = key;
  renderLoadCard(view);
}

function destroyLoadChart(view) {
  const cfg = LOAD_VIEWS[view];
  if (cfg.chart) { cfg.chart.destroy(); cfg.chart = null; }
}

function renderLoadCard(view) {
  const cfg = LOAD_VIEWS[view];
  const el = document.getElementById(cfg.body);
  if (!el) return;
  destroyLoadChart(view);
  const coach = view === 'coach';
  const load = loadViewData(view);
  if (!load) {
    el.innerHTML = `<div class="empty">${coach && COACH.loadError ? 'Не удалось загрузить нагрузку' : 'Загрузка…'}</div>`;
    return;
  }
  const axes = loadAxesOf(load);
  const notes = loadNotes(load, coach).map(n => `<p class="hint load-note">${escapeHtml(n)}</p>`).join('');
  if (!axes.length) {
    el.innerHTML = `<div class="empty">Нагрузку пока не из чего посчитать.</div>${notes}`;
    return;
  }
  const key = axes.includes(cfg.axis) ? cfg.axis : axes[0];
  cfg.axis = key;
  const toggle = axes.length > 1 ? `<div class="load-axis">${axes.map(a =>
      `<button class="btn-sm scope-btn${a === key ? ' active' : ''}" onclick="setLoadAxis('${view}', '${a}')">${LOAD_AXES[a].label} · ${LOAD_AXES[a].unit}</button>`).join('')}</div>` : '';
  const canvasId = cfg.canvas;
  const tiles = loadTileHtml(load.rolling, 'ext') + loadTileHtml(load.rolling, 'int') + loadCostTileHtml(load);
  const legend = Object.entries(LOAD_BAND_LABELS).map(([band, label]) =>
      `<span><i style="background:${LOAD_BAND_COLORS[band]}"></i>${label}</span>`).join('')
    + '<span><i style="background:#B4B2A9"></i>мало данных</span>'
    + '<span><i style="background:rgba(29,158,117,0.35)"></i>неделя идёт</span>'
    + '<span>- - - обычная</span>';
  // «Все пробежки» — и подпись о Garmin по всем нескрытым пробежкам этого вида
  const garminNote = garminDerivedNoteHtml((coach ? COACH.runs : runs).filter(r => !r.deleted));
  el.innerHTML = `<div class="load-head">
      <div class="load-sub">Все пробежки, недели пн–вс. Пунктир — обычная нагрузка: среднее за 4 предыдущие недели.</div>
      ${toggle}
    </div>
    <div class="chart-wrap"><canvas id="${canvasId}"></canvas></div>
    <div class="load-legend">${legend}</div>
    <div class="load-tiles">${tiles}</div>
    ${garminNote}
    ${notes}${loadHowHtml(load, coach)}`;
  cfg.chart = new Chart(document.getElementById(cfg.canvas).getContext('2d'), loadChartConfig(load, key));
}

// Строка «Нагрузка» в карточке пробежки: «62 rTSS · ≈ 89 TRIMP».
function runLoadText(load) {
  if (!load) return '';
  const parts = [];
  if (load.ext !== null && load.ext !== undefined) parts.push(`${load.ext_est ? '≈ ' : ''}${Number(load.ext)} rTSS`);
  if (load.int !== null && load.int !== undefined) parts.push(`${load.int_est ? '≈ ' : ''}${Number(load.int)} TRIMP`);
  return parts.join(' · ');
}

// Основная ось нагрузки: темп, без порога — пульс; null — считать нечего.
function loadMainAxis(period) {
  if (!period) return null;
  return period.ext ? 'ext' : (period.int ? 'int' : null);
}

// «Сегодня»: нагрузка за 7 дней. Основная ось — темп, без порога — пульс.
// Цена работы — отдельной строкой и только когда она заметно отклонилась.
function todayLoadHtml() {
  const period = LOAD && LOAD.rolling;
  const key = loadMainAxis(period);
  if (!key) return '';
  const axis = period[key];
  const of = key === 'ext' ? 'по темпу' : 'по пульсу';
  const value = loadValueText(axis, LOAD_AXES[key].unit);
  const usual = axis.chronic ? ` · обычно около ${Number(axis.chronic)}` : '';
  const cost = period.cost;
  const costBand = cost && (cost.band === 'higher' || cost.band === 'lower') ? cost.band : null;
  const costPct = costBand ? `${cost.dev_pct > 0 ? '+' : ''}${Number(cost.dev_pct)} %` : '';
  const costLine = costBand
    ? `<div class="load-cost-line ${costBand}">♥ ${LOAD_COST_HINTS[costBand]}: ${costPct}</div>` : '';
  return `<div class="card load-today" onclick="showTab('stats')" style="cursor:pointer">
      <div class="card-title" style="margin:0 0 6px">Нагрузка за 7 дней${infoLinkHtml(LOAD_AXES[key].help, LOAD_AXES[key].term)}</div>
      <div class="load-verdict">${loadVerdictHtml(axis)}</div>
      <div class="hint" style="margin:4px 0 0">${of} ${value}${usual}</div>
      ${costLine}
      <div class="load-more">Подробнее в «Прогрессе» ›</div>
    </div>`;
}

// ── LLM Settings ──────────────────────────────────────────────────────────────

// По одному варианту на провайдера. Anthropic убран из выбора: своего ключа
// нет, а платить за токены незачем — клиент под него остаётся в storage.py,
// вернуть можно строкой здесь и опцией в index.html.
const LLM_MODELS = {
  openai: [
    { id: 'gpt-5.6-luna', label: 'GPT-5.6 Luna' },
    { id: 'gpt-6-luna', label: 'GPT-6 Luna' },
  ],
  deepseek: [
    { id: 'deepseek-v4-pro', label: 'DeepSeek V4-Pro' },
  ],
};

function updateModelOptions() {
  const providerSel = document.getElementById('s-provider');
  // Сохранённый конфиг может ссылаться на провайдера, которого больше нет
  // в списке (так ушёл Anthropic). Тогда select не примет значение и станет
  // пустым — откатываемся на первого доступного, иначе падаем на .map.
  if (!LLM_MODELS[providerSel.value]) {
    providerSel.value = Object.keys(LLM_MODELS)[0];
  }
  const sel = document.getElementById('s-model');
  sel.innerHTML = LLM_MODELS[providerSel.value].map(m =>
    `<option value="${escapeHtml(m.id)}">${escapeHtml(m.label)}</option>`).join('');
}

/// ── Профиль спортсмена (#32) ──

const PROFILE_FIELD_MAP = {
  full_name: 'pr-full-name', birth_date: 'pr-birth-date', sex: 'pr-sex',
  height_cm: 'pr-height-cm', weight_kg: 'pr-weight-kg',
  hr_max: 'pr-hr-max', hr_threshold: 'pr-hr-threshold', hr_rest: 'pr-hr-rest',
  vo2max: 'pr-vo2max', years_running: 'pr-years-running',
  weekly_km_typical: 'pr-weekly-km', sessions_per_week: 'pr-sessions',
  long_run_day: 'pr-long-run-day', injuries: 'pr-injuries', notes: 'pr-notes',
  run_time: 'pr-run-time', cold_sensitivity: 'pr-cold',
};

// Подписи для сообщений валидации с бэка (там приходят коды полей)
const PROFILE_FIELD_LABELS = {
  full_name: 'ФИО', birth_date: 'Дата рождения', sex: 'Пол', height_cm: 'Рост',
  weight_kg: 'Вес', hr_max: 'Пульс максимальный', hr_threshold: 'Пульс ПАНО',
  hr_rest: 'Пульс покоя', vo2max: 'МПК', years_running: 'Стаж',
  weekly_km_typical: 'Обычный объём', sessions_per_week: 'Тренировок в неделю',
  long_run_day: 'День длительной', available_days: 'Доступные дни',
  injuries: 'Травмы и ограничения', notes: 'Заметки',
  hr_zones_custom: 'Пульсовые зоны', threshold_pace_sec: 'Пороговый темп',
  location: 'Город для прогноза', run_time: 'Время тренировки', venues: 'Где тренироваться',
  cold_sensitivity: 'Холод',
};

const PB_LABELS = {'4.2km':'4,2 км','5km':'5 км','10km':'10 км','HM':'Полумарафон','M':'Марафон'};

// Пульсовые зоны считает бэкенд — формула живёт в одном месте.
let PROFILE_DERIVED = null;

// Ручные зоны (#56): поле на зону, в нём её начало. Верх зоны — начало
// следующей. Режим «вручную» уходит на сервер только с «Сохранить».
const ZONE_INPUT_IDS = ['pr-zone-1', 'pr-zone-2', 'pr-zone-3', 'pr-zone-4', 'pr-zone-5'];
let PROFILE_ZONES_MANUAL = false;

// POST /profile заменяет профиль целиком, поэтому сохранять можно только то,
// что мы успешно загрузили: иначе неудачная загрузка + «Сохранить» затрут
// заполненный профиль пустыми полями.
let PROFILE_LOADED = false;

// ── Профиль по блокам (#87) ──
// Вкладка открывается сводкой: блоки показывают значения текстом.
// «Изменить» раскрывает поля одного блока; на вкладке открыт не больше
// одного блока. Блоки профиля пишутся тем же POST /profile, что и раньше:
// поля закрытых блоков всегда равны последнему ответу сервера, поэтому
// уходит весь профиль, а меняются только поля открытого блока. «Мой
// тренер» и «Настройки LLM» — такие же блоки со своей записью.
const PROFILE_BLOCKS = {
  personal: { title: 'Личное', kind: 'profile', focus: 'pr-full-name',
              fields: ['full_name', 'birth_date', 'sex', 'height_cm', 'weight_kg'] },
  hr:       { title: 'Пульс и зоны', kind: 'profile', focus: 'pr-hr-max',
              fields: ['hr_max', 'hr_threshold', 'hr_rest', 'hr_zones_custom'] },
  pace:     { title: 'Порог и МПК', kind: 'profile', focus: 'pr-threshold-pace',
              fields: ['threshold_pace_sec', 'vo2max'] },
  training: { title: 'Режим тренировок', kind: 'profile', focus: 'pr-sessions',
              fields: ['sessions_per_week', 'weekly_km_typical', 'years_running', 'long_run_day', 'available_days'] },
  weather:  { title: 'Погода и место', kind: 'profile', focus: 'pr-city',
              fields: ['location', 'run_time', 'cold_sensitivity', 'venues'] },
  health:   { title: 'Здоровье и пожелания', kind: 'profile', focus: 'pr-injuries',
              fields: ['injuries', 'notes'] },
  coach:    { title: 'Мой тренер', kind: 'coach', focus: 'coach-select' },
  llm:      { title: 'Настройки LLM', kind: 'llm', focus: 's-provider' },
};

// Куда ставить ошибку поля, у которого нет своего поля ввода в PROFILE_FIELD_MAP
const PROFILE_ERROR_ANCHORS = {
  available_days: 'pr-available-days', hr_zones_custom: 'pr-zone-editor',
  threshold_pace_sec: 'pr-threshold-pace', location: 'pr-location', venues: 'pr-venues',
};

let PROFILE_SAVED = null;                         // профиль из последнего ответа сервера
let PROFILE_META = { version: 0, updated_at: null };
// Открытый блок: имя, снимок его полей при открытии и идёт ли запись
let PROFILE_EDIT = { block: null, snapshot: null, saving: false };
// Блок, который открыть, когда профиль загрузится: переход из других разделов
let PROFILE_OPEN_AFTER_LOAD = null;
let PROFILE_HINTS = [];

function blockEl(block) {
  return document.querySelector(`.pf-block[data-block="${block}"]`);
}

function profileEditKind() {
  return PROFILE_EDIT.block ? PROFILE_BLOCKS[PROFILE_EDIT.block].kind : null;
}

// Поля блока, по которым видно, изменён ли он. Строка поиска города — не
// значение профиля; поля ручных зон считаются, только пока зоны ручные.
function profileBlockControls(block) {
  return Array.from(blockEl(block).querySelectorAll('.pf-edit input, .pf-edit select, .pf-edit textarea'))
    .filter(el => !el.hasAttribute('data-pf-skip')
      && (PROFILE_ZONES_MANUAL || !ZONE_INPUT_IDS.includes(el.id)));
}

function blockSnapshot(block) {
  const values = profileBlockControls(block).map(el => el.type === 'checkbox' ? el.checked : el.value);
  if (block === 'hr') values.push(PROFILE_ZONES_MANUAL);
  if (block === 'weather') values.push(PROFILE_LOCATION);
  return JSON.stringify(values);
}

function profileBlockDirty() {
  return !!PROFILE_EDIT.block && blockSnapshot(PROFILE_EDIT.block) !== PROFILE_EDIT.snapshot;
}

// Открыт и изменён блок этого вида: свежие данные с сервера его не затирают
function profileHeldOpen(kind) {
  return profileEditKind() === kind && profileBlockDirty();
}

function updateProfileBlockState() {
  const block = PROFILE_EDIT.block;
  if (!block) return;
  const dirty = profileBlockDirty();
  const el = blockEl(block);
  el.classList.toggle('dirty', dirty);
  el.querySelector('.pf-save').disabled = !dirty || PROFILE_EDIT.saving;
}

function setBlockSaving(on) {
  PROFILE_EDIT.saving = on;
  updateProfileBlockState();
}

function confirmDiscardProfileBlock() {
  return !profileBlockDirty()
    || confirm(`Изменения в блоке «${PROFILE_BLOCKS[PROFILE_EDIT.block].title}» не сохранены и пропадут. Продолжить?`);
}

function openProfileBlock(block, focusId) {
  const def = PROFILE_BLOCKS[block];
  if (!def) return;
  if (def.kind === 'profile' && !PROFILE_LOADED) {
    flashProfileMsg('⚠ Профиль не загружен — обновите страницу', false);
    return;
  }
  if (PROFILE_EDIT.block !== block) {
    if (PROFILE_EDIT.block) {
      if (!confirmDiscardProfileBlock()) return;
      discardProfileBlock();
    }
    blockEl(block).classList.add('editing');
    PROFILE_EDIT = { block, snapshot: blockSnapshot(block), saving: false };
    updateProfileBlockState();
  }
  revealProfileBlock(blockEl(block), document.getElementById(focusId || def.focus));
}

// Блок далеко или под шапкой — прокручиваем к его началу, затем фокус на поле
function revealProfileBlock(el, target) {
  const top = el.getBoundingClientRect().top;
  if (top < 56 || top > window.innerHeight * 0.6) el.scrollIntoView({ block: 'start', behavior: 'smooth' });
  if (target && !target.disabled) target.focus({ preventScroll: true });
}

function closeProfileBlock() {
  const block = PROFILE_EDIT.block;
  if (!block) return;
  clearBlockErrors(block);
  blockEl(block).classList.remove('editing', 'dirty');
  PROFILE_EDIT = { block: null, snapshot: null, saving: false };
}

// Вернуть полям открытого блока сохранённые значения и закрыть его
function discardProfileBlock() {
  const kind = profileEditKind();
  if (kind === 'coach') document.getElementById('coach-select').value = myCoach ? myCoach.sub : '';
  else if (kind === 'llm') fillLlmForm();
  else if (kind === 'profile' && PROFILE_SAVED) {
    fillProfileForm(PROFILE_SAVED);
    renderHrZones();
    renderProfileDerived();
  }
  closeProfileBlock();
}

function cancelProfileBlock() {
  if (!confirmDiscardProfileBlock()) return;
  discardProfileBlock();
}

// Выход и смена пользователя: открытая правка и данные прежнего — не следующему
function profileReset() {
  closeProfileBlock();
  PROFILE_LOADED = false;
  PROFILE_SAVED = null;
  PROFILE_OPEN_AFTER_LOAD = null;
  LLM_CFG = null;
  document.getElementById('s-api-key').value = '';
}

// Переход к блоку из других разделов: открыть, когда профиль загрузится
function showProfileBlock(block, focusId) {
  PROFILE_OPEN_AFTER_LOAD = { block, focusId };
  showTab('profile');
}

function openPendingProfileBlock() {
  const pending = PROFILE_OPEN_AFTER_LOAD;
  PROFILE_OPEN_AFTER_LOAD = null;
  if (pending) openProfileBlock(pending.block, pending.focusId);
}

function profileChangeReason(block) {
  const title = PROFILE_BLOCKS[block].title;
  return 'Профиль: ' + title[0].toLowerCase() + title.slice(1);
}

// ── Ошибки у полей (#87) ──

function showFieldError(anchor, message) {
  anchor.classList.add('invalid');
  const err = document.createElement('p');
  err.className = 'field-error';
  err.dataset.for = anchor.id;
  err.textContent = message;
  const host = anchor.closest('.form-group');
  if (host) host.appendChild(err);
  else anchor.insertAdjacentElement('afterend', err);
}

// Правка поля снимает его ошибку; target — само поле или что-то внутри составного
function clearFieldErrorFrom(target) {
  document.querySelectorAll('#tab-profile .field-error').forEach(err => {
    const anchor = document.getElementById(err.dataset.for);
    if (!anchor || anchor === target || anchor.contains(target)) {
      err.remove();
      if (anchor) anchor.classList.remove('invalid');
    }
  });
}

function clearBlockErrors(block) {
  const el = blockEl(block);
  el.querySelectorAll('.field-error').forEach(err => err.remove());
  el.querySelectorAll('.invalid').forEach(node => node.classList.remove('invalid'));
}

// validation_failed: ошибка — под своим полем открытого блока. Поле из
// другого блока (границы блоков это исключают) — строкой у кнопок.
function showProfileErrors(fields) {
  const open = blockEl(PROFILE_EDIT.block);
  const elsewhere = [];
  Object.entries(fields).forEach(([field, message]) => {
    const anchor = document.getElementById(PROFILE_ERROR_ANCHORS[field] || PROFILE_FIELD_MAP[field] || '');
    if (anchor && open && open.contains(anchor)) showFieldError(anchor, message);
    else elsewhere.push(`${PROFILE_FIELD_LABELS[field] || field} — ${message}`);
  });
  if (elsewhere.length) flashProfileMsg('⚠ ' + elsewhere.join('; '), false);
}

// Правка в открытом блоке: снять ошибку с поля и пересчитать «изменён ли
// блок». Один обработчик на вкладку вместо oninput у каждого поля.
function onProfileTabInput(event) {
  clearFieldErrorFrom(event.target);
  updateProfileBlockState();
}

// Клик по строке сводки открывает блок с фокусом на её поле
function onProfileTabClick(event) {
  const row = event.target.closest('.pf-row[data-focus]');
  const block = row && row.closest('.pf-block');
  if (block && !block.classList.contains('editing')) openProfileBlock(block.dataset.block, row.dataset.focus);
}

function profileDayBoxes() {
  return Array.from(document.querySelectorAll('#pr-available-days input[type=checkbox]'));
}

function fillProfileForm(profile) {
  Object.entries(PROFILE_FIELD_MAP).forEach(([field, id]) => {
    const v = profile[field];
    document.getElementById(id).value = (v === null || v === undefined) ? '' : v;
  });
  const days = profile.available_days || [];
  profileDayBoxes().forEach(cb => { cb.checked = days.includes(cb.value); });
  const starts = profile.hr_zones_custom;
  PROFILE_ZONES_MANUAL = Array.isArray(starts) && starts.length === ZONE_INPUT_IDS.length;
  fillZoneInputs(PROFILE_ZONES_MANUAL ? starts : null);
  // #66: хранится в секундах на км, вводится и показывается как «м:сс»
  const pace = profile.threshold_pace_sec;
  document.getElementById('pr-threshold-pace').value = pace > 0 ? secondsToTime(pace) : '';
  // #72: место прогноза — объектом, площадки — списком
  PROFILE_LOCATION = profile.location || null;
  CITY_RESULTS = [];
  document.getElementById('pr-city').value = '';
  document.getElementById('pr-city-results').innerHTML = '';
  renderLocation('');
  const venues = profile.venues || [];
  profileVenueBoxes().forEach(cb => { cb.checked = venues.includes(cb.value); });
}

// ── Погода: место прогноза (#72) ──
// Поле города — только поиск. Выбранное место показано строкой ниже и уходит
// на сервер с «Сохранить»: так набранный, но не найденный город не подменит
// координаты прежнего.
let PROFILE_LOCATION = null;
let CITY_RESULTS = [];

function profileVenueBoxes() {
  return Array.from(document.querySelectorAll('#pr-venues input[type=checkbox]'));
}

function renderLocation(note) {
  const loc = PROFILE_LOCATION;
  document.getElementById('pr-location').innerHTML = loc
    ? `📍 <b>${escapeHtml(loc.name)}</b>
       <span class="hint" style="margin:0">${Number(loc.lat).toFixed(2)}, ${Number(loc.lon).toFixed(2)}</span>
       <button class="btn-sm" onclick="clearLocation()">Убрать</button>`
    : '<span class="hint" style="margin:0">Место не выбрано — прогноза в плане не будет.</span>';
  document.getElementById('pr-location-note').textContent = note || '';
}

// Выбор, определение и удаление места — правка блока «Погода и место» (#87)
function locationChanged(note) {
  renderLocation(note);
  clearFieldErrorFrom(document.getElementById('pr-location'));
  updateProfileBlockState();
}

// Enter в поле города — поиск, а не отправка чего-то ещё
function cityKeydown(event) {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  searchCity();
}

async function searchCity() {
  const q = document.getElementById('pr-city').value.trim();
  const box = document.getElementById('pr-city-results');
  if (q.length < 2) { box.innerHTML = '<div class="hint">Введите хотя бы две буквы</div>'; return; }
  box.innerHTML = '<div class="hint">Ищем…</div>';
  try {
    const res = await fetch(`${API_URL}weather/geocode?q=${encodeURIComponent(q)}`, { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error === 'geocoder_unavailable' ? 'поиск сейчас недоступен' : 'HTTP ' + res.status);
    CITY_RESULTS = data.results || [];
    box.innerHTML = CITY_RESULTS.length
      ? CITY_RESULTS.map((c, i) => `<button class="city-option" onclick="pickCity(${i})">
          <b>${escapeHtml(c.name)}</b> <span>${escapeHtml([c.admin1, c.country].filter(Boolean).join(', '))}</span>
        </button>`).join('')
      : '<div class="hint">Ничего не нашлось — проверьте название</div>';
  } catch (e) {
    box.innerHTML = `<div class="hint">⚠ ${escapeHtml(e.message)}</div>`;
  }
}

function pickCity(i) {
  const c = CITY_RESULTS[i];
  if (!c) return;
  PROFILE_LOCATION = { name: c.name, lat: c.lat, lon: c.lon };
  CITY_RESULTS = [];
  document.getElementById('pr-city').value = '';
  document.getElementById('pr-city-results').innerHTML = '';
  locationChanged('Нажмите «Сохранить», чтобы прогноз появился в плане');
}

function useMyLocation() {
  if (!navigator.geolocation) { renderLocation('Браузер не умеет определять местоположение — найдите город'); return; }
  renderLocation('Определяем местоположение…');
  navigator.geolocation.getCurrentPosition(pos => {
    // Прогнозу хватает ~1 км, точнее координаты не храним
    const round = v => Math.round(v * 100) / 100;
    PROFILE_LOCATION = { name: 'Моё местоположение',
                         lat: round(pos.coords.latitude), lon: round(pos.coords.longitude) };
    locationChanged('Нажмите «Сохранить», чтобы прогноз появился в плане');
  }, err => renderLocation(err.code === 1
    ? 'Доступ к местоположению запрещён — найдите город по названию'
    : 'Не удалось определить местоположение — найдите город по названию'),
  { timeout: 10000, maximumAge: 10 * 60 * 1000 });
}

function clearLocation() {
  PROFILE_LOCATION = null;
  locationChanged('Нажмите «Сохранить», чтобы убрать прогноз из плана');
}

// Подсказка у порогового темпа: оценка по «Стартам» — видна и при ручном пороге.
function renderThresholdHint() {
  const el = document.getElementById('pr-threshold-hint');
  const auto = PROFILE_DERIVED && PROFILE_DERIVED.threshold_pace_auto;
  const basis = auto && auto.basis;
  el.textContent = basis
    ? `Оценка ${secondsToTime(auto.pace_sec)}/км — по забегу ${PB_LABELS[basis.dist_label] || basis.dist_label} `
      + `${basis.time} от ${basis.date}${basis.stale ? ' (забег старше года)' : ''}. `
      + 'Оставьте поле пустым, чтобы нагрузка считалась по оценке.'
    : 'Темп, который вы держите около часа. Не знаете — добавьте результат забега в «Стартах», и он оценится сам.';
}

function collectProfileForm() {
  const body = {};
  Object.entries(PROFILE_FIELD_MAP).forEach(([field, id]) => {
    body[field] = document.getElementById(id).value.trim();
  });
  body.available_days = profileDayBoxes().filter(cb => cb.checked).map(cb => cb.value);
  // null — зоны считает сервер. Поле шлём всегда: POST заменяет профиль целиком.
  body.hr_zones_custom = PROFILE_ZONES_MANUAL ? zoneInputs().map(input => input.value.trim()) : null;
  body.threshold_pace_sec = document.getElementById('pr-threshold-pace').value.trim();   // «м:сс» (#66)
  body.location = PROFILE_LOCATION;     // null — прогноз не нужен (#72)
  body.venues = profileVenueBoxes().filter(cb => cb.checked).map(cb => cb.value);
  return body;
}

function zoneInputs() {
  return ZONE_INPUT_IDS.map(id => document.getElementById(id));
}

function fillZoneInputs(starts) {
  zoneInputs().forEach((input, i) => {
    const v = starts ? starts[i] : null;
    input.value = (v === null || v === undefined) ? '' : v;
  });
}

// Верх зоны на лету: начало следующей, у последней — максимальный пульс.
function updateZoneEditor() {
  const inputs = zoneInputs();
  inputs.forEach((input, i) => {
    const next = inputs[i + 1];
    document.getElementById(input.id + '-to').textContent =
      next ? 'до ' + (next.value.trim() || '—') : 'до макс.';
  });
}

function setZonesManual(on) {
  PROFILE_ZONES_MANUAL = on;
  // Зоны правят, а не вводят заново: пустые поля заполняем расчётными
  // границами. Уже введённое не трогаем — случайный «Вернуть авторасчёт»
  // отменяется обратным переключением.
  const auto = (PROFILE_DERIVED && PROFILE_DERIVED.hr_zones_auto) || [];
  if (on && auto.length === ZONE_INPUT_IDS.length && zoneInputs().every(input => !input.value.trim())) {
    fillZoneInputs(auto.map(z => z.from));
  }
  renderHrZones();
  clearFieldErrorFrom(document.getElementById('pr-zone-editor'));
  updateProfileBlockState();
}

function renderHrZones() {
  document.getElementById('pr-zones-auto').style.display = PROFILE_ZONES_MANUAL ? 'none' : '';
  document.getElementById('pr-zones-manual').style.display = PROFILE_ZONES_MANUAL ? '' : 'none';
  if (PROFILE_ZONES_MANUAL) { updateZoneEditor(); return; }

  const zones = (PROFILE_DERIVED && PROFILE_DERIVED.hr_zones_auto) || [];
  document.getElementById('pr-zones-chips').innerHTML = hrZoneChips(zones);
  document.getElementById('pr-zones-auto-hint').textContent = zones.length
    ? 'Рассчитаны от максимального пульса — ориентир, не медицинская рекомендация. Обновляются после сохранения.'
    : 'Укажите максимальный пульс или дату рождения и сохраните — зоны рассчитаются сами. Или задайте их вручную.';
}

// Зоны «Z2 аэробная 106–123»; short — «Z2 106–123» с полным названием в
// подсказке (сводка, #87). У ручной Z5 без известного HRmax верха нет.
function hrZoneChips(zones, short = false) {
  return zones.map(z => {
    const name = String(z.name ?? '');
    return `<span class="hr-zone" title="${escapeHtml(name)}">${escapeHtml(short ? name.split(' ')[0] : name)} `
      + `<b>${escapeHtml(z.from)}${z.to != null ? '–' + escapeHtml(z.to) : '+'}</b></span>`;
  }).join('');
}

// Возраст и ИМТ пересчитываем на лету — арифметика в одну строку.
function profileAgeLocal() {
  const value = document.getElementById('pr-birth-date').value;
  if (!value) return null;
  const born = new Date(value + 'T00:00:00');
  if (isNaN(born.getTime())) return null;
  const today = new Date();
  let age = today.getFullYear() - born.getFullYear();
  const m = today.getMonth() - born.getMonth();
  if (m < 0 || (m === 0 && today.getDate() < born.getDate())) age--;
  return (age >= 0 && age <= 100) ? age : null;
}

function profileBmiLocal() {
  const h = parseFloat(document.getElementById('pr-height-cm').value);
  const w = parseFloat(document.getElementById('pr-weight-kg').value);
  if (!h || !w) return null;
  return Math.round(w / Math.pow(h / 100, 2) * 10) / 10;
}

// Возраст и ИМТ под полями «Личного» — пока их правят
function renderProfileDerived() {
  const bits = [];
  const age = profileAgeLocal();
  if (age !== null) bits.push(`Возраст: <b>${age}</b>`);
  const bmi = profileBmiLocal();
  if (bmi !== null) bits.push(`ИМТ: <b>${pfNum(bmi)}</b>`);
  document.getElementById('pf-personal-calc').innerHTML = bits.join('<span class="derived-sep">·</span>');
}

// Живой пересчёт при вводе (вызывается из oninput)
function updateProfileHints() { renderProfileDerived(); }

// ── Сводка блоков (#87) ──

// Строка сводки. Текст и пояснение экранируются здесь: вызывающий передаёт
// данные как есть. Пустой текст — «не указано» (или своё missing).
function pfRow(label, text, { note = '', missing = 'не указано', focus = '', clamp = false } = {}) {
  const value = (text === '' || text === null || text === undefined)
    ? `<span class="pf-missing">${escapeHtml(missing)}</span>` : escapeHtml(text);
  const tail = note ? `<span class="pf-note"> · ${escapeHtml(note)}</span>` : '';
  return `<div class="pf-row"${focus ? ` data-focus="${escapeHtml(focus)}"` : ''}>`
    + `<span class="pf-label">${escapeHtml(label)}</span>`
    + `<span class="pf-val${clamp ? ' pf-clamp' : ''}">${value}${tail}</span></div>`;
}

// 74.5 → «74,5 кг»; пусто → ''
function pfNum(value, unit) {
  if (value === null || value === undefined || value === '') return '';
  return String(value).replace('.', ',') + (unit ? ' ' + unit : '');
}

// '2026-11-02…' → '02.11.2026'
function pfDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
  return m ? `${m[3]}.${m[2]}.${m[1]}` : '';
}

// 1 год, 2 года, 5 лет; дробное — как «2,5 года»
function ruPlural(n, one, few, many) {
  if (!Number.isInteger(n)) return few;
  const d = n % 10, h = n % 100;
  return d === 1 && h !== 11 ? one : d >= 2 && d <= 4 && (h < 12 || h > 14) ? few : many;
}

// Подпись варианта из самого списка: формулировки живут в разметке один раз
function selectLabel(id, value) {
  const option = value ? Array.from(document.getElementById(id).options).find(o => o.value === value) : null;
  return option ? option.textContent.trim() : '';
}

function checkedLabels(boxes, values) {
  return boxes.filter(cb => (values || []).includes(cb.value))
    .map(cb => cb.parentElement.textContent.trim()).join(', ');
}

function renderProfileView() {
  renderProfileHead();
  const p = PROFILE_SAVED;
  if (!p) return;                 // «Загрузка…» или сообщение о сбое остаются
  const d = PROFILE_DERIVED || {};

  document.getElementById('pf-personal-view').innerHTML =
    pfRow('ФИО', p.full_name, { focus: 'pr-full-name' })
    + pfRow('Дата рождения', pfDate(p.birth_date),
            { note: d.age != null ? `${d.age} ${ruPlural(d.age, 'год', 'года', 'лет')}` : '', focus: 'pr-birth-date' })
    + pfRow('Пол', selectLabel('pr-sex', p.sex), { focus: 'pr-sex' })
    + pfRow('Рост и вес', [pfNum(p.height_cm, 'см'), pfNum(p.weight_kg, 'кг')].filter(Boolean).join(' · '),
            { note: d.bmi ? `ИМТ ${pfNum(d.bmi)}` : '', focus: p.height_cm ? 'pr-weight-kg' : 'pr-height-cm' });

  const zones = d.hr_zones || [];
  document.getElementById('pr-hr-max').placeholder =
    d.hr_max_estimated ? `оценка ~${d.hr_max_estimated}` : 'например, 185';
  document.getElementById('pf-hr-view').innerHTML =
    pfRow('Максимальный', pfNum(p.hr_max, 'уд/мин'),
          { note: d.hr_max_estimated ? `оценка по возрасту ~${d.hr_max_estimated}` : '', focus: 'pr-hr-max' })
    + pfRow('ПАНО', pfNum(p.hr_threshold, 'уд/мин'), { focus: 'pr-hr-threshold' })
    + pfRow('Пульс покоя', pfNum(p.hr_rest, 'уд/мин'), { focus: 'pr-hr-rest' })
    + pfRow('Зоны', zones.length ? (d.hr_zones_source === 'manual' ? 'заданы вручную' : 'от максимального пульса') : '',
            { missing: 'нет', note: zones.length ? '' : 'нужен максимальный пульс или дата рождения',
              focus: d.hr_zones_source === 'manual' ? 'pr-zone-1' : 'pr-hr-max' })
    + (zones.length ? `<div class="hr-zones">${hrZoneChips(zones, true)}</div>` : '');

  const basis = d.threshold_basis;
  const paceNote = d.threshold_source === 'manual' ? 'задан вручную'
    : d.threshold_source === 'races' && basis
      ? `оценка по забегу ${PB_LABELS[basis.dist_label] || basis.dist_label} ${basis.time} от ${pfDate(basis.date)}`
        + (basis.stale ? ', забег старше года' : '')
      : 'добавьте результат забега в «Стартах» — порог оценится сам';
  document.getElementById('pf-pace-view').innerHTML =
    pfRow('Пороговый темп', d.threshold_pace_sec ? `${secondsToTime(d.threshold_pace_sec)}/км` : '',
          { note: paceNote, focus: 'pr-threshold-pace' })
    + pfRow('МПК', pfNum(p.vo2max), { focus: 'pr-vo2max' });

  const sessions = Number(p.sessions_per_week);
  const days = checkedLabels(profileDayBoxes(), p.available_days).toLowerCase();
  const longDay = selectLabel('pr-long-run-day', p.long_run_day).toLowerCase();
  const years = Number(p.years_running);
  document.getElementById('pf-training-view').innerHTML =
    pfRow('В неделю', [p.sessions_per_week != null && p.sessions_per_week !== ''
                         ? `${sessions} ${ruPlural(sessions, 'тренировка', 'тренировки', 'тренировок')}` : '',
                       pfNum(p.weekly_km_typical, 'км')].filter(Boolean).join(' · '), { focus: 'pr-sessions' })
    + pfRow('Дни', days, { note: [days ? '' : 'можно в любой день', longDay ? `длительная — ${longDay}` : '']
                                   .filter(Boolean).join(' · '),
                           focus: 'pr-day-mon' })
    + pfRow('Стаж', p.years_running != null && p.years_running !== ''
                      ? `${pfNum(years)} ${ruPlural(years, 'год', 'года', 'лет')}` : '', { focus: 'pr-years-running' });

  const loc = p.location;
  const venues = checkedLabels(profileVenueBoxes(), p.venues);
  document.getElementById('pf-weather-view').innerHTML =
    pfRow('Город', loc ? loc.name : '', { note: loc ? '' : 'без него прогноза в плане не будет', focus: 'pr-city' })
    + pfRow('Обычно бегаю в', p.run_time, { note: p.run_time ? '' : 'прогноз — на 08:00', focus: 'pr-run-time' })
    + pfRow('Холод', p.cold_sensitivity ? selectLabel('pr-cold', p.cold_sensitivity) : '',
            { note: p.cold_sensitivity ? '' : 'одежда без поправки', focus: 'pr-cold' })
    + pfRow('Кроме улицы', venues, { note: venues ? '' : 'советы — только про улицу', focus: 'pr-venue-treadmill' });

  document.getElementById('pf-health-view').innerHTML =
    pfRow('Травмы', p.injuries, { focus: 'pr-injuries', clamp: true })
    + pfRow('Для тренера', p.notes, { focus: 'pr-notes', clamp: true });
}

function renderProfileHead() {
  const p = PROFILE_SAVED;
  const d = PROFILE_DERIVED || {};
  document.getElementById('pf-head-name').textContent = (p && p.full_name) || 'Профиль спортсмена';
  const meta = [];
  if (p && d.age != null) meta.push(`${d.age} ${ruPlural(d.age, 'год', 'года', 'лет')}`);
  if (p) meta.push(PROFILE_META.version
    ? `версия ${PROFILE_META.version}${PROFILE_META.updated_at ? ' от ' + pfDate(PROFILE_META.updated_at) : ''}`
    : 'профиль ещё не заполнен');
  document.getElementById('profile-version').textContent = meta.join(' · ');
  renderProfileHints();
}

// «Стоит заполнить» (#87): чего не хватает приложению — по ответу
// GET /profile, по важности. В шапке — первые две.
function profileHints() {
  const p = PROFILE_SAVED;
  if (!p) return [];
  const d = PROFILE_DERIVED || {};
  const hints = [];
  if (!d.hr_max_effective) hints.push({ block: 'hr', focus: 'pr-hr-max',
    text: 'Укажите максимальный пульс или дату рождения — появятся пульсовые зоны и нагрузка по пульсу.' });
  if (!d.threshold_source) hints.push({ block: 'pace', focus: 'pr-threshold-pace',
    text: 'Укажите пороговый темп или добавьте забег в «Стартах» — появится нагрузка по темпу.' });
  if (!p.location) hints.push({ block: 'weather', focus: 'pr-city',
    text: 'Выберите город — в плане появятся прогноз и советы, что надеть и где бежать.' });
  if (d.hr_max_estimated) hints.push({ block: 'hr', focus: 'pr-hr-max',
    text: `Максимальный пульс оценён по возрасту (~${d.hr_max_estimated}). Измеренный сделает зоны точнее.` });
  if (d.hr_max_effective && !p.hr_rest) hints.push({ block: 'hr', focus: 'pr-hr-rest',
    text: p.sex ? 'Укажите пульс покоя — нагрузка по пульсу посчитается точнее.'
                : 'Укажите пульс покоя и пол — нагрузка по пульсу посчитается точнее.' });
  else if (d.hr_max_effective && !p.sex) hints.push({ block: 'personal', focus: 'pr-sex',
    text: 'Укажите пол — нагрузка по пульсу посчитается точнее.' });
  return hints.slice(0, 2);
}

function renderProfileHints() {
  PROFILE_HINTS = profileHints();
  document.getElementById('pf-hints').innerHTML = PROFILE_HINTS.map((h, i) =>
    `<button class="pf-hint" onclick="openProfileHint(${i})"><span>💡 ${escapeHtml(h.text)}</span><b>Указать</b></button>`
  ).join('');
}

function openProfileHint(i) {
  const hint = PROFILE_HINTS[i];
  if (hint) openProfileBlock(hint.block, hint.focus);
}

function renderPersonalBests(bests) {
  const el = document.getElementById('profile-pb');
  if (!bests || !bests.length) {
    el.innerHTML = '<div class="empty">Пока пусто — добавьте результат в разделе «Старты».</div>';
    return;
  }
  el.innerHTML = '<table class="pb-table"><tbody>' + bests.map(b => `
    <tr>
      <td>${escapeHtml(PB_LABELS[b.dist_label] || b.dist_label || '')}</td>
      <td style="font-family:'DM Mono',monospace"><b>${escapeHtml(b.time || '')}</b></td>
      <td class="hint" style="margin:0">${escapeHtml(b.date || '')}</td>
    </tr>`).join('') + '</tbody></table>';
}

function applyProfileResponse(data) {
  PROFILE_SAVED = data.profile || {};
  PROFILE_META = { version: data.version || 0, updated_at: data.updated_at || null };
  fillProfileForm(PROFILE_SAVED);
  PROFILE_DERIVED = data.derived || null;
  renderProfileDerived();
  renderHrZones();
  renderThresholdHint();
  renderPersonalBests(data.personal_bests);
  renderProfileView();
  // Открытый неизменённый блок остаётся открытым — сверяем уже с новыми значениями
  if (profileEditKind() === 'profile') {
    PROFILE_EDIT.snapshot = blockSnapshot(PROFILE_EDIT.block);
    updateProfileBlockState();
  }
}

// Сообщение у блока профиля (по умолчанию — открытого), без него — в шапке
function flashProfileMsg(text, ok, sticky, block = PROFILE_EDIT.block) {
  const el = block && PROFILE_BLOCKS[block].kind === 'profile'
    ? blockEl(block).querySelector('.pf-msg') : document.getElementById('profile-msg');
  flashMsg(el, text, ok, sticky ? 0 : (ok ? 2500 : 6000));
}

// Без загруженного профиля блоки профиля не открываются: «Сохранить»
// затёрло бы заполненный профиль пустыми полями
function setProfileSaveEnabled(enabled) {
  document.querySelectorAll('.pf-block[data-kind="profile"] .pf-edit-btn').forEach(btn => {
    btn.disabled = !enabled;
    btn.title = enabled ? '' : 'Профиль не загружен — правка затёрла бы данные';
  });
}

async function loadProfile() {
  // #87: изменённый, но не сохранённый блок свежими данными не перезаполняем
  if (profileHeldOpen('profile')) { openPendingProfileBlock(); return; }
  const wasLoaded = PROFILE_LOADED;
  PROFILE_LOADED = false;
  setProfileSaveEnabled(false);
  try {
    const res = await fetch(API_URL + 'profile', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    if (profileHeldOpen('profile')) {           // пока шёл запрос, блок успели изменить
      PROFILE_LOADED = wasLoaded;
      setProfileSaveEnabled(wasLoaded);
      return;
    }
    applyProfileResponse(data);
    PROFILE_LOADED = true;
    setProfileSaveEnabled(true);
    flashMsg(document.getElementById('profile-msg'), '', true);
  } catch (e) {
    if (profileEditKind() === 'profile') closeProfileBlock();
    document.getElementById('profile-pb').innerHTML =
      '<div class="empty">Не удалось загрузить профиль</div>';
    if (!PROFILE_SAVED) {
      document.querySelectorAll('.pf-block[data-kind="profile"] .pf-view > div').forEach(el => {
        el.innerHTML = '<div class="hint">Не удалось загрузить профиль</div>';
      });
    }
    flashProfileMsg('⚠ Профиль не загрузился — правка отключена, чтобы не затереть данные. Обновите страницу.', false, true);
  }
  openPendingProfileBlock();
}

// Сохраняет открытый блок профиля. Уходит весь профиль (POST /profile
// заменяет его целиком), меняются только поля блока; в истории версий —
// причина с названием блока.
async function saveProfile() {
  if (!PROFILE_LOADED) {
    flashProfileMsg('⚠ Профиль не загружен — обновите страницу', false);
    return;
  }
  const block = PROFILE_EDIT.block;
  if (profileEditKind() !== 'profile' || !profileBlockDirty() || PROFILE_EDIT.saving) return;
  const btn = blockEl(block).querySelector('.pf-save');
  clearBlockErrors(block);
  setBlockSaving(true);
  btn.textContent = 'Сохраняем…';
  try {
    const res = await fetch(API_URL + 'profile', {
      method: 'POST',
      headers: authHeaders({'Content-Type':'application/json'}),
      body: JSON.stringify({ profile: collectProfileForm(), change_reason: profileChangeReason(block) }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    const data = await res.json().catch(() => ({}));
    if (res.status === 400 && data.error === 'validation_failed') {
      showProfileErrors(data.fields || {});
      return;
    }
    if (!res.ok) throw new Error(data.error || 'HTTP ' + res.status);
    closeProfileBlock();
    applyProfileResponse(data);
    flashProfileMsg('✓ Сохранено', true, false, block);
    loadTrainingLoad();   // зоны, пульс покоя и порог меняют нагрузку (#66)
    loadWeather();        // город, время и площадки меняют советы (#72)
  } catch (e) {
    flashProfileMsg('⚠ ' + e.message, false, false, block);
  } finally {
    btn.textContent = 'Сохранить';
    if (PROFILE_EDIT.block === block) setBlockSaving(false);
  }
}

const PROFILE_TAB = document.getElementById('tab-profile');
PROFILE_TAB.addEventListener('input', onProfileTabInput);
PROFILE_TAB.addEventListener('change', onProfileTabInput);
PROFILE_TAB.addEventListener('click', onProfileTabClick);

async function showLlmPreview() {
  const overlay = document.getElementById('llm-preview-overlay');
  const body = document.getElementById('llm-preview-body');
  body.textContent = 'Загрузка…';
  overlay.classList.add('active');
  try {
    const res = await fetch(API_URL + 'advise/preview', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    body.textContent = data.prompt || '(пусто)';
  } catch (e) {
    body.textContent = 'Не удалось получить контекст: ' + e.message;
  }
}

function closeLlmPreview(event) {
  if (event && event.target !== document.getElementById('llm-preview-overlay')) return;
  document.getElementById('llm-preview-overlay').classList.remove('active');
}

// Ответ GET /config/llm — по нему рисуются сводка блока «Настройки LLM» и
// форма (#87). Ключа в нём нет, только маска; { error: true } — не загрузился.
let LLM_CFG = null;

async function loadLlmSettings() {
  if (currentRole !== 'admin') return;  // не-админ не дёргает admin-only /config/llm
  if (profileHeldOpen('llm')) return;   // #87: введённое в открытую форму не затираем
  try {
    const res = await fetch(API_URL + 'config/llm', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    LLM_CFG = await res.json();
  } catch (e) {
    LLM_CFG = { error: true };
  }
  if (profileHeldOpen('llm')) return;   // пока шёл запрос, форму успели изменить
  fillLlmForm();
  renderLlmView();
}

// Форма — из сохранённого конфига. Поле ключа всегда пустое: сервер ключ не
// отдаёт, а требует при каждой записи.
function fillLlmForm() {
  const cfg = LLM_CFG && LLM_CFG.configured ? LLM_CFG : null;
  document.getElementById('s-provider').value = cfg ? cfg.provider : Object.keys(LLM_MODELS)[0];
  updateModelOptions();
  if (cfg) document.getElementById('s-model').value = cfg.model;
  document.getElementById('s-effort').value = (cfg && cfg.effort) || 'medium';
  document.getElementById('s-api-key').value = '';
  document.getElementById('s-key-current').textContent = cfg ? `(текущий: ${cfg.api_key_masked})` : '';
}

function renderLlmView() {
  const cfg = LLM_CFG;
  const el = document.getElementById('pf-llm-view');
  document.getElementById('llm-test-btn').disabled = !(cfg && cfg.configured);
  if (!cfg) { el.innerHTML = '<div class="hint">Загрузка…</div>'; return; }
  if (cfg.error) { el.innerHTML = '<div class="hint">Не удалось загрузить настройки модели</div>'; return; }
  if (!cfg.configured) {
    el.innerHTML = pfRow('Модель', '', { missing: 'не настроено', note: 'ИИ-тренер не ответит, пока модель не настроена' });
    return;
  }
  const model = (LLM_MODELS[cfg.provider] || []).find(m => m.id === cfg.model);
  el.innerHTML = pfRow('Провайдер', selectLabel('s-provider', cfg.provider) || cfg.provider)
    + pfRow('Модель', model ? model.label : cfg.model)
    + pfRow('Глубина рассуждения', selectLabel('s-effort', cfg.effort) || cfg.effort)
    + pfRow('Ключ', cfg.api_key_masked);
}

async function saveLlmConfig() {
  const provider = document.getElementById('s-provider').value;
  const model = document.getElementById('s-model').value;
  const keyInput = document.getElementById('s-api-key');
  const apiKeyInput = keyInput.value.trim();
  const effort = document.getElementById('s-effort').value;
  const msg = document.getElementById('settings-msg');
  if (PROFILE_EDIT.saving) return;
  clearBlockErrors('llm');

  // Если ключ не введён — берём текущий с бэка (нельзя — нет реального ключа на фронте).
  // Поэтому требуем ввод ключа; ошибка — под полем (#87).
  if (!apiKeyInput) {
    showFieldError(keyInput, 'Введите API-ключ');
    return;
  }

  setBlockSaving(true);
  try {
    const res = await fetch(API_URL + 'config/llm', {
      method: 'POST',
      headers: authHeaders({'Content-Type':'application/json'}),
      body: JSON.stringify({ provider, model, api_key: apiKeyInput, effort }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) {
      const err = await res.json().catch(() => ({error: 'HTTP ' + res.status}));
      throw new Error(err.error || `HTTP ${res.status}`);
    }
    keyInput.value = '';
    closeProfileBlock();
    flashMsg(msg, '✓ Сохранено', true, 2500);
    await loadLlmSettings();
  } catch (e) {
    flashMsg(msg, '⚠ ' + e.message, false, 5000);
  } finally {
    if (profileEditKind() === 'llm') setBlockSaving(false);
  }
}

async function testLlmKey() {
  const msg = document.getElementById('settings-msg');
  msg.style.display = 'inline'; msg.style.color = 'var(--text-muted)';
  msg.textContent = '⏳ Проверяю…';
  try {
    const res = await fetch(API_URL + 'config/llm/test', {
      method: 'POST',
      headers: authHeaders(),
    });
    if (res.status === 401) { handleAuthError(); return; }
    const data = await res.json();
    if (data.ok) {
      msg.style.color = 'var(--c-accent)';
      msg.textContent = `✓ Работает (latency ${data.latency_ms} мс, токенов ${data.input_tokens}+${data.output_tokens})`;
    } else {
      msg.style.color = 'var(--c-danger)';
      msg.textContent = '⚠ ' + (data.error || 'ошибка');
    }
    setTimeout(() => { msg.style.display = 'none'; msg.style.color = ''; }, 6000);
  } catch (e) {
    msg.style.color = 'var(--c-danger)';
    msg.textContent = '⚠ ' + e.message;
    setTimeout(() => { msg.style.display = 'none'; msg.style.color = ''; }, 5000);
  }
}

/// ── ИИ-тренер (#46) ───────────────────────────────────────────────────────────
// Разбор — отдельная ветка диалога с моделью. Состояние живёт только в
// памяти: источник истины — сервер. Опроса нет: ответ приходит на отправку.
const AI_REVIEW_TEXT = 'Разбери эту тренировку: что получилось, что нет и что это значит для ближайших тренировок.';
const AI_RUN_CHOICES = 30;    // столько последних пробежек в списке «прикрепить»
const AI_STARTERS = [
  { label: '🏃 Разобрать последнюю тренировку', latestRun: true, text: AI_REVIEW_TEXT },
  { label: '📊 Итоги недели', title: 'Итоги недели',
    text: 'Подведи итоги этой недели: что получилось, что нет и на что обратить внимание.' },
  { label: '🗓 Что поменять на следующей неделе', title: 'Корректировка следующей недели',
    text: 'Что стоит поменять в плане на следующую неделю, исходя из последних тренировок?' },
  { label: '🎯 Иду ли я к цели', title: 'Движение к цели',
    text: 'Иду ли я по графику к целевому результату? Что сейчас сдерживает больше всего?' },
  { label: '🗓 Составить новый план', plan: true, text: 'Хочу составить новый план.' },
];
// Разбор «Новый план» (#69): подтверждение брифа — обычная реплика.
const AI_BRIEF_OK_TEXT = 'Бриф верный — предложи каркас плана.';
// session растёт при смене разбора: ответ, пришедший уже в другой разбор,
// отбрасывается. pending — вопрос {text, runId}, на который модель ещё не
// ответила. Генерация недель привязана к разбору и каркасу, переживает
// переход в другой разбор и обратно. planAsk — id выбранного черновика.
const AICOACH = { threads: [], thread: null, messages: [], usage: null,
                  pending: null, loading: false, applying: false, session: 0,
                  generating: null, planAsk: null, creating: false,
                  failed: null, created: null, preset: null, deferredWeeks: new Map() };
let aiTimer = null;
// Память тренера (#80): data — ответ GET /ai-coach/memory, по его version
// идут правки; editing — id факта, который правится на месте.
const AIMEM = { data: null, pending: null, open: false, editing: null, showHidden: false, busy: false };
const AI_DAY_LABELS = Object.fromEntries(PLAN_DAYS);    // mon → «Пн»

function aiReset() {
  AICOACH.session++;
  Object.assign(AICOACH, { threads: [], thread: null, messages: [], usage: null,
                           pending: null, loading: false, applying: false,
                           generating: null, planAsk: null, creating: false,
                           failed: null, created: null, preset: null });
  AICOACH.deferredWeeks.clear();
  clearInterval(aiTimer);
  aiTimer = null;
  document.getElementById('ai-input').value = '';
  document.getElementById('ai-run').value = '';
  Object.assign(AIMEM, { data: null, pending: null, open: false, editing: null, showHidden: false, busy: false });
}

async function aiFetch(path, { method = 'GET', body = null } = {}) {
  const res = await fetch(API_URL + 'ai-coach/' + path, {
    method,
    headers: authHeaders(body ? { 'Content-Type': 'application/json' } : {}),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) { handleAuthError(); throw Object.assign(new Error('Unauthorized'), { handled: true }); }
  // Связь может оборваться уже после заголовков 200/201. Без тела нельзя
  // считать ход завершённым или разрешать повтор до чтения разбора.
  if (res.ok) return res.json();
  const data = await res.json().catch(() => ({}));
  throw Object.assign(new Error(data.error || `HTTP ${res.status}`),
                      { code: data.error, status: res.status, limit: data.limit, data });
}

function aiErrorText(e, op) {
  if (e.code === 'usage_busy') return 'Слишком много запросов сразу — повторите чуть позже.';
  if (e.status === 429) return `Дневной лимит сообщений исчерпан (${e.limit}). Счётчик сбрасывается раз в сутки.`;
  if (e.code === 'internal_error') return 'Ошибка на сервере — попробуйте ещё раз.';
  // Сбой модели сервер называет кодом причины (#53): текст провайдера остаётся
  // в логе. Настройки модели есть только у админа — ему и подсказка про них.
  const admin = currentRole === 'admin';
  if (e.code === 'llm_refused') return 'Модель отклонила этот запрос — попробуйте переформулировать вопрос.';
  if (e.code === 'llm_truncated') return 'Ответ не поместился в лимит токенов — '
    + (op === 'weeks' ? 'попробуйте ещё раз.' : 'попробуйте задать вопрос короче.')
    + (admin ? ' Понизьте глубину рассуждения в настройках.' : '');
  if (e.code === 'llm_provider_error') return 'Сервис модели ответил ошибкой — попробуйте позже.'
    + (admin ? ' Причину покажет «Проверить ключ» в настройках.' : '');
  if (e.code === 'llm_failed') return 'Не удалось связаться с моделью — попробуйте ещё раз.';
  if (e.code === 'llm_empty_reply') return 'Модель вернула пустой ответ — попробуйте ещё раз.';
  if (e.code === 'message_too_long') return 'Сообщение длиннее 2000 символов';
  if (e.code === 'proposal_stale') return 'План изменился после этого предложения — попросите тренера предложить правки заново';
  // #107: пробежку из Garmin модели отдавать нельзя; попытка не потрачена
  if (e.code === 'garmin_ai_not_allowed') return (e.data && e.data.reason === 'consent')
    ? 'Пробежку из Garmin можно разобрать только с согласием на обработку ИИ — включите его в профиле, блок Garmin Connect. Попытка не потрачена.'
    : 'Текущая модель ИИ не получает пробежки из Garmin — эту тренировку разобрать нельзя. Попытка не потрачена.';
  // Новый план с ИИ (#69)
  if (e.code === 'llm_bad_draft') return 'Модель расписала не все недели — попробуйте ещё раз. Попытка не потрачена.';
  if (e.code === 'no_outline') return 'У этого ответа нет каркаса — попросите тренера предложить каркас';
  if (e.code === 'no_plan_draft') return 'У этого ответа нет черновика плана';
  if (e.code === 'already_created') return 'План из этого черновика уже создан';
  if (e.code === 'validation_failed') return 'Проверьте недели черновика: ' +
    Object.values((e.data && e.data.fields) || {}).join('; ');
  if (e.code === 'plans_busy') return 'Список планов сейчас меняется — повторите чуть позже.';
  if (e.status === 404) return 'Разбор не найден — возможно, он скрыт в другой вкладке';
  if (!e.status || e.status >= 500) return 'Нет связи с сервером.';
  return 'Не удалось выполнить запрос. Проверьте данные и попробуйте позже.';
}

function aiFailure(e, op) {
  const weeks = op === 'weeks';
  const title = weeks ? 'Недели не расписаны' : 'Тренер не ответил';
  let text = aiErrorText(e, op);
  let retry = false;
  switch (e.code) {
    case 'llm_provider_error': case 'llm_failed': case 'llm_empty_reply':
    case 'llm_truncated': case 'llm_refused':
      retry = e.code !== 'llm_refused' && (weeks || e.code !== 'llm_truncated');
      text += ' Попытка не потрачена.';
      break;
    case 'llm_bad_draft':
      retry = weeks;  // о попытке уже сказано в aiErrorText
      break;
    case 'usage_busy': case 'internal_error':
      retry = true;
      break;
    case 'daily_limit_reached': case 'message_too_long': case 'garmin_ai_not_allowed':
      break;
    default:
      if (!e.status || e.status >= 500) {
        const refresh = weeks || !!AICOACH.thread;
        text = 'Нет связи с сервером.' + (refresh
          ? ' Ответ мог сохраниться — обновите разбор, чтобы не тратить вторую попытку.' : '');
        return { op, title, text, retry: !refresh, refresh };
      }
  }
  return { op, title, text, retry };
}

function aiQuestionChanged() {
  aiResizeInput();
  const failed = AICOACH.failed;
  if (failed?.op !== 'send' || failed.refresh || !failed.inField) return;
  if (!AICOACH.thread) AICOACH.preset = failed.preset;
  AICOACH.failed = null;
  aiRender(false);
}

function aiNote(text) {
  AICOACH.failed = text ? { op: 'note', text } : null;
  if (text) {
    aiRender(false);
    aiBringTalk();
  }
}

// Ответ модели — текст с лёгкой разметкой. Сначала экранируем, потом
// размечаем: HTML из ответа не исполняется ни при каких условиях.
function mdLite(text) {
  return escapeHtml(text)
    .replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
    .replace(/^#{1,4}\s+(.+)$/gm, '<b>$1</b>')
    .replace(/^[ \t]*[-*•]\s+/gm, '• ');
}

// Свои пробежки, от свежих к старым, — их можно разобрать или прикрепить.
function aiOwnRuns() {
  return runs.filter(r => !r.deleted).sort((a, b) => String(b.date).localeCompare(String(a.date)));
}

function aiRunLabel(r) {
  return `${RUN_TYPE_LABELS[r.type] || 'Тренировка'} ${r.dist} км · ${r.date}`;
}

// Метка прикреплённой пробежки. Подпись приходит с сервера снимком, поэтому
// видна и после того, как пробежку скрыли; тогда клик просто ничего не откроет.
function aiRunChipHtml(runId, title, attribution) {
  return `<span class="ai-chip" onclick="showRunDetail(${Number(runId)})">📎 ${escapeHtml(title)}${aiGarminBadgeHtml(attribution, runId)}</span>`;
}

// Подпись «Garmin [модель]» у пробежки у ИИ-тренера (garmin-attribution-
// coach-runs, решение 4): снимок run_attribution с сервера, а у старых записей
// без него — пробежка из журнала по run_id, пока она не скрыта. Пробел перед
// подписью — часть бейджа: название никогда не сливается с подписью.
// attribution='' — подписи нет и запасной путь не нужен (плашка «открыть
// тренировку» дублирует подпись из заголовка); undefined — старая запись без
// снимка, подпись берём из журнала.
function aiGarminBadgeHtml(attribution, runId) {
  if (attribution !== undefined) {
    return typeof attribution === 'string' && attribution.trim()
      ? ` <span class="garmin-badge" title="Данные получены из Garmin Connect">${escapeHtml(attribution)}</span>`
      : '';
  }
  const run = runId != null ? runs.find(r => r.id === Number(runId)) : null;
  return isGarminRun(run) ? ` ${garminBadgeHtml(run)}` : '';
}

// Карточка правок плана под ответом тренера. Сам план она не меняет: это
// делает кнопка, и только пока предложение относится к текущей версии плана.
function aiProposalHtml(m) {
  const rows = m.proposal.changes.map(c => {
    const iso = String(c.date ?? '');
    const date = iso ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}` : '';
    return `<tr><td class="ai-prop-when">Нед ${Number(c.week)} · ${escapeHtml(AI_DAY_LABELS[c.day] || c.day)} ${escapeHtml(date)}</td>`
      + `<td><span class="ai-prop-old">${escapeHtml(c.old || 'отдых')}</span> → <b>${escapeHtml(c.text || 'отдых')}</b>`
      + (c.reason ? `<div class="ai-prop-why">${escapeHtml(c.reason)}</div>` : '') + '</td></tr>';
  }).join('');
  const state = m.proposal_state || 'open';
  const footer = state === 'applied' ? '<div class="ai-prop-state done">✓ Применено к плану</div>'
    : state === 'stale' ? '<div class="ai-prop-state">План с тех пор изменился — попросите тренера предложить правки заново</div>'
    : `<button class="btn-primary" ${AICOACH.applying ? 'disabled' : ''} onclick="aiApplyProposal('${escapeHtml(m.id)}')">Применить к плану</button>`;
  return `<div class="ai-proposal"><div class="ai-prop-title">Правки плана: ${escapeHtml(m.proposal.summary)}</div>`
    + `<table>${rows}</table>${footer}</div>`;
}

// ── Разбор «Новый план» (#69): карточки брифа, каркаса и черновика ──
// Сервер проверил и сохранил их в реплике; карточки только показывают и
// ведут к следующему шагу. План создаётся лишь по кнопке спортсмена.
const AI_BRIEF_DAY = Object.fromEntries(PLAN_DAYS.map(([f, l]) => [f, l.toLowerCase()]));

function aiDdmm(iso) {
  const s = String(iso || '');
  return s.length >= 10 ? `${s.slice(8, 10)}.${s.slice(5, 7)}` : s;
}

function aiWarningsHtml(warnings) {
  return warnings && warnings.length
    ? `<div class="ai-plan-warn">${warnings.map(w => '⚠ ' + escapeHtml(w)).join('<br>')}</div>` : '';
}

function aiDraftWarnings(d) {
  return [...(d.outline?.warnings || []), ...(d.warnings || [])];
}

// Состояние полосы (#124). Если действие относится к реплике, её карточка
// не дублирует кнопку. Кнопки прежних черновиков работают со своей репликой.
function aiStep() {
  const { thread, messages, pending, generating, failed, planAsk, creating, created, loading } = AICOACH;
  const step = { status: null, warnings: [], note: '', actions: [], blocked: loading || creating };
  if (pending || generating) {
    step.blocked = true;
    let title = 'Тренер думает…', detail = '';
    if (!pending) {
      if (thread?.id === generating.threadId) {
        title = 'Тренер расписывает недели…';
        detail = 'Займёт до минуты. Можно открыть другой раздел: черновик появится здесь.';
        step.messageId = generating.messageId;
      } else {
        title = `Тренер расписывает недели в разборе «${generating.title}»`;
      }
    }
    step.status = { kind: 'waiting', title, detail };
    return step;
  }
  if (failed) {
    step.status = { kind: 'error', title: failed.title || '', detail: failed.text };
    if (failed.retry || failed.refresh) step.messageId = failed.messageId;
    if (failed.refresh) {
      step.blocked = true;
      step.actions.push({ label: 'Обновить разбор', refresh: true, run: () => aiOpenThread(thread.id) });
    } else if (failed.retry) {
      step.actions.push(failed.op === 'weeks'
        ? { label: 'Расписать по неделям', run: () => aiGenerateWeeks(failed.messageId) }
        : { label: 'Отправить ещё раз', run: () => aiSend(failed.preset, failed) });
    }
    return step;
  }
  const ask = planAsk && messages.find(m => m.id === planAsk);
  if (ask) {
    const draft = ask.plan_draft;
    step.messageId = ask.id;
    step.note = aiCreateQuestion(draft);
    step.warnings = aiDraftWarnings(draft);
    if (activePlanId()) {
      step.note += ` Текущий план «${planLabel(ACTIVE_PLAN)}» останется в списке.`;
      step.actions.push({ label: 'Сделать активным', run: () => aiCreatePlan(ask.id, true) },
                        { label: 'Активировать позже', run: () => aiCreatePlan(ask.id, false) });
    } else {
      step.note += ' Он станет активным планом.';
      step.actions.push({ label: 'Создать план', run: () => aiCreatePlan(ask.id, true) });
    }
    step.actions.push({ label: 'Отмена', run: aiCreateCancel });
    return step;
  }
  if (created) {
    const d = messages.find(m => m.id === created.messageId).plan_draft;
    const plan = PLANS.find(p => p.id === created.planId);
    let detail = `«${plan ? planLabel(plan) : d.brief.title}», ${d.weeks[0].start}–${d.weeks[d.weeks.length - 1].end}.`;
    if (created.active) step.actions.push({ label: 'Открыть план', run: () => showTab('plan') });
    else if (ACTIVE_PLAN) detail += ` Активным остался план «${planLabel(ACTIVE_PLAN)}».`;
    step.status = { kind: 'done', title: created.active ? 'План создан и стал активным' : 'План создан', detail };
    return step;
  }
  const last = [...messages].reverse().find(m => m.brief || m.outline || m.plan_draft);
  if (!last) return step;
  step.messageId = last.id;
  if (last.plan_draft) {
    if (last.plan_draft_state !== 'created') {
      step.warnings = aiDraftWarnings(last.plan_draft);
      step.actions.push({ label: 'Создать план…', run: () => aiCreatePlanAsk(last.id) },
                        { label: 'Посмотреть и поправить в конструкторе', desktop: true,
                          run: () => aiDraftPreview(last.id) });
    }
  } else if (last.outline) {
    step.warnings = last.outline.warnings || [];
    step.actions.push({ label: 'Расписать по неделям', run: () => aiGenerateWeeks(last.id) });
  } else {
    step.note = 'Проверьте даты, дни, цель и ограничения.';
    step.actions.push({ label: 'Всё верно — предложить каркас', run: aiConfirmBrief });
  }
  return step;
}

function aiDockWarnings(warnings) {
  if (!warnings.length) return '';
  const first = escapeHtml(warnings[0]);
  const body = warnings.length === 1 ? first :
    `<details><summary>${first} · ещё ${warnings.length - 1}</summary>`
    + warnings.slice(1).map(w => `<div>${escapeHtml(w)}</div>`).join('') + '</details>';
  return `<div class="ai-state warn"><span aria-hidden="true">⚠</span><div>${body}</div></div>`;
}

// Не пересоздаём живые области при загрузке списка разборов. Секунды
// обновляются отдельно, раскрытые предупреждения остаются раскрытыми.
function aiSetHtml(el, html) {
  if (el._aiHtml === html) return;
  el._aiHtml = html;
  el.innerHTML = html;
}

function aiRenderDock(step) {
  const { status, warnings, note, actions, blocked } = step;
  const waiting = status?.kind === 'waiting';
  const error = status?.kind === 'error';
  const icon = waiting ? '<span class="ai-spin" aria-hidden="true"></span>'
    : `<span aria-hidden="true">${error ? '⚠' : '✓'}</span>`;
  const clock = waiting ? '<span class="ai-timer" aria-hidden="true"></span>' : '';
  const state = status ? `<div class="ai-state ${escapeHtml(status.kind)}">${icon}<div>`
    + (status.title ? `<b>${escapeHtml(status.title)}</b>` : '')
    + `${escapeHtml(status.detail)}</div>${clock}</div>` : '';
  aiSetHtml(document.getElementById('ai-status'), error ? '' : state);
  aiSetHtml(document.getElementById('ai-alert'), error ? state : '');
  if (waiting) {
    aiTick();
    if (aiTimer === null) aiTimer = setInterval(aiTick, 1000);
  } else {
    clearInterval(aiTimer);
    aiTimer = null;
  }
  const area = document.getElementById('ai-step');
  const buttons = actions.map((a, i) => {
    const cls = i === 0 ? 'btn-primary' : a.desktop ? 'btn-sm desktop-only' : 'btn-sm';
    return `<button class="${cls}" ${blocked && !a.refresh ? 'disabled' : ''}>${escapeHtml(a.label)}</button>`;
  }).join('');
  aiSetHtml(area, (note ? `<div class="ai-step-note">${escapeHtml(note)}</div>` : '')
    + aiDockWarnings(warnings) + (buttons ? `<div class="ai-actions">${buttons}</div>` : ''));
  area.querySelectorAll('button').forEach((btn, i) => { btn.onclick = actions[i].run; });
  const send = document.getElementById('ai-send');
  send.disabled = blocked;
  send.classList.toggle('btn-primary', !buttons);
  send.classList.toggle('btn-sm', !!buttons);
}

function aiTick() {
  const timer = document.querySelector('#ai-status .ai-timer');
  const job = AICOACH.pending || AICOACH.generating;
  if (!timer || !job) return;
  const seconds = Math.floor((Date.now() - job.started) / 1000);
  timer.textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

function aiBriefHtml(m) {
  const b = m.brief;
  const rows = [['Тип', b.type === 'race' ? 'к старту' : 'общий, без старта'], ['Название', b.title]];
  if (b.type === 'race') {
    rows.push(['Старт', `${aiDdmm(b.race_date)}, ${Number(b.distance_km)} км`]);
    rows.push(['Цель', b.target_time || 'финишировать']);
  }
  rows.push(['Начало', aiDdmm(b.start_date)], ['Недель', String(b.weeks)]);
  rows.push(['Тренировок в неделю', String(b.sessions_per_week)]);
  rows.push(['Дни', b.days && b.days.length ? b.days.map(d => AI_BRIEF_DAY[d]).join(', ') : 'без ограничений']);
  if (b.long_run_day) rows.push(['Длительная', AI_BRIEF_DAY[b.long_run_day]]);
  if (b.notes) rows.push(['Ограничения', b.notes]);
  return `<div class="ai-plan-card"><div class="ai-prop-title">Бриф плана</div>`
    + `<table>${rows.map(([k, v]) => `<tr><td class="ai-prop-when">${escapeHtml(k)}</td><td>${escapeHtml(v)}</td></tr>`).join('')}</table>`
    + '</div>';
}

function aiOutlineHtml(m, step) {
  const o = m.outline;
  const max = Math.max(1, ...o.weeks.map(w => Number(w.km) || 0));
  const bars = o.weeks.map(w =>
    `<span class="ai-bar ${PLAN_BADGE[w.type] || ''}" style="height:${Math.max(4, Math.round((Number(w.km) || 0) / max * 100))}%"`
    + ` title="Нед ${Number(w.week)}: ${escapeHtml(PLAN_TYPE_LABEL[w.type] || w.type)}, ${Number(w.km)} км"></span>`).join('');
  const kms = o.weeks.map(w => Number(w.km) || 0);
  const weeks = o.weeks.map(w =>
    `<div class="ai-plan-week"><b>Нед ${Number(w.week)}</b> · <span class="badge ${PLAN_BADGE[w.type] || ''}">${escapeHtml(PLAN_TYPE_LABEL[w.type] || w.type)}</span> · ${Number(w.km)} км`
    + (w.accent ? ` — ${escapeHtml(w.accent)}` : '')
    + (w.key ? `<div class="ai-prop-why">${escapeHtml(w.key)}</div>` : '') + '</div>').join('');
  const paceList = o.paces || [];
  const paces = paceList.length
    ? `<div class="ai-prop-why">Темпы: ${paceList.map(p => `${escapeHtml(p.name)} ${escapeHtml(p.value)}`).join('; ')}</div>` : '';
  const button = step.messageId === m.id ? '' :
    `<button class="btn-sm" ${step.blocked ? 'disabled' : ''} onclick="aiGenerateWeeks('${escapeHtml(m.id)}')">Расписать по неделям</button>`;
  return `<div class="ai-plan-card"><div class="ai-prop-title">Каркас плана: ${Number(o.weeks.length)} нед., ${Math.min(...kms)}–${Math.max(...kms)} км в неделю</div>`
    + `<div class="ai-bars" aria-hidden="true">${bars}</div>`
    + aiWarningsHtml(o.warnings) + paces
    + `<details class="ai-plan-details"><summary>Недели каркаса</summary>${weeks}</details>`
    + button + '</div>';
}

function aiDraftWeeksHtml(weeks) {
  return weeks.map(w => {
    const days = PLAN_DAYS.filter(([f]) => String(w[f] || '').trim())
      .map(([f, l]) => `<div><span class="ai-prop-when">${l}</span> ${escapeHtml(w[f])}</div>`).join('');
    return `<div class="ai-plan-week"><b>Нед ${Number(w.w)}</b> · ${escapeHtml(w.start)}–${escapeHtml(w.end)} · `
      + `<span class="badge ${PLAN_BADGE[w.type] || ''}">${escapeHtml(PLAN_TYPE_LABEL[w.type] || w.type)}</span>`
      + (w.accent ? ` — ${escapeHtml(w.accent)}` : '') + (days || '<div class="ai-prop-why">отдых</div>') + '</div>';
  }).join('');
}

function aiDraftHtml(m, step) {
  const d = m.plan_draft;
  const first = d.weeks[0], last = d.weeks[d.weeks.length - 1];
  const head = `<div class="ai-prop-title">Черновик плана «${escapeHtml(d.brief.title)}»: ${Number(d.weeks.length)} нед., ${escapeHtml(first.start)}–${escapeHtml(last.end)}</div>`;
  let footer;
  if (m.plan_draft_state === 'created') {
    const plan = PLANS.find(p => p.id === m.plan_id);
    const name = plan ? planLabel(plan) : d.brief.title;
    footer = `<div class="ai-prop-state done">✓ План создан: «${escapeHtml(name)}»${plan && plan.archived ? ' (в архиве)' : ''}</div>`
      + (plan && !plan.archived && plan.id !== activePlanId()
        ? `<button class="btn-sm" onclick="aiActivatePlan('${escapeHtml(plan.id)}')">Сделать активным</button>` : '');
  } else if (step.messageId === m.id) {
    footer = '';
  } else {
    footer = `<div class="ai-plan-actions"><button class="btn-sm" ${step.blocked ? 'disabled' : ''} onclick="aiCreatePlanAsk('${escapeHtml(m.id)}')">Создать план…</button>`
      + `<button class="btn-sm desktop-only" ${step.blocked ? 'disabled' : ''} onclick="aiDraftPreview('${escapeHtml(m.id)}')">Посмотреть и поправить в конструкторе</button></div>`;
  }
  return `<div class="ai-plan-card">${head}${aiWarningsHtml(aiDraftWarnings(d))}`
    + `<details class="ai-plan-details"><summary>Показать недели</summary>${aiDraftWeeksHtml(d.weeks)}</details>`
    + footer + '</div>';
}

function aiMessageHtml(m, step) {
  const mine = m.role === 'athlete';
  const chip = m.run_id ? aiRunChipHtml(m.run_id, m.run_title || 'тренировка', m.run_attribution) : '';
  const proposal = m.proposal ? aiProposalHtml(m) : '';
  const memory = m.memory_changes && m.memory_changes.length ? aiMemoryChangesHtml(m.memory_changes) : '';
  const plan = (m.brief ? aiBriefHtml(m) : '') + (m.outline ? aiOutlineHtml(m, step) : '')
    + (m.plan_draft ? aiDraftHtml(m, step) : '')
    + (m.draft_rejected && m.draft_rejected.length
      ? `<div class="ai-prop-state">Тренер ошибся в ${m.draft_rejected.includes('brief') ? 'брифе' : 'каркасе'} — попросите его повторить.</div>` : '');
  const garmin = m.garmin_excluded ? aiGarminNoteHtml(m.garmin_excluded)
    : (!mine && m.garmin_data ? '<div class="ai-prop-state garmin-derived">Ответ учитывает данные с устройств Garmin</div>' : '');
  return `<div class="chat-msg${mine ? ' mine' : ''}">${mine ? escapeHtml(m.text) : mdLite(m.text)}${chip}${proposal}${plan}${memory}${garmin}<span class="chat-time">${chatTime(m.ts)}</span></div>`;
}

// Пробежки из Garmin не вошли в ход (#107): нет согласия — со ссылкой на блок
// Garmin в профиле; модель их не получает — без ссылки. Ход из Telegram при
// выключенном TELEGRAM_GARMIN — «в Telegram они пока не передаются», без
// ссылки (#43).
function aiGarminNoteHtml(reason) {
  if (reason === 'consent')
    return '<div class="ai-prop-state garmin-note">Пробежки из Garmin не учтены: нет согласия на их обработку ИИ. '
      + '<a href="#" onclick="event.preventDefault();showTab(\'profile\')">Включить в профиле, блок Garmin Connect</a></div>';
  if (reason === 'telegram')
    return '<div class="ai-prop-state garmin-note">Пробежки из Garmin не учтены: в Telegram они пока не передаются.</div>';
  return '<div class="ai-prop-state garmin-note">Пробежки из Garmin не учтены: текущая модель ИИ их не получает.</div>';
}

function aiRenderRunChoices() {
  const select = document.getElementById('ai-run');
  const chosen = select.value;
  select.innerHTML = '<option value="">— без тренировки —</option>' +
    aiOwnRuns().slice(0, AI_RUN_CHOICES).map(r =>
      `<option value="${Number(r.id)}">${escapeHtml(aiRunLabel(r))}</option>`).join('');
  select.value = chosen;
  if (select.selectedIndex < 0) select.value = '';
}

function aiRenderAttached() {
  const id = Number(document.getElementById('ai-run').value);
  const run = id && runs.find(r => r.id === id && !r.deleted);
  aiSetHtml(document.getElementById('ai-attached'), run
    ? `<span>📎 ${escapeHtml(aiRunLabel(run))}${aiGarminBadgeHtml(undefined, id)}</span>`
      + '<button class="btn-sm" aria-label="Убрать тренировку" onclick="aiDetach()">✕</button>'
    : '');
}

function aiDetach() {
  document.getElementById('ai-run').value = '';
  aiQuestionChanged();
  aiRenderAttached();
  document.getElementById('ai-input').focus({ preventScroll: true });
}

function aiResizeInput() {
  const input = document.getElementById('ai-input');
  if (!input.clientWidth) return;
  input.style.height = '44px';
  input.style.height = Math.min(96, input.scrollHeight + input.offsetHeight - input.clientHeight) + 'px';
}

function aiBringTalk() {
  if (document.body.dataset.tab !== 'aicoach') return;
  const talk = document.querySelector('.ai-talk');
  const focus = document.activeElement;
  if (!talk.contains(focus) && focus.matches('input, textarea, select, [contenteditable]')) return;
  const header = isMobile() ? document.querySelector('.header').getBoundingClientRect().height : 0;
  talk.style.setProperty('--ai-header', header + 'px');
  const top = window.scrollY + talk.getBoundingClientRect().top - header - 8;
  window.scrollTo({ top, behavior: 'instant' });
}

function aiKeyboard() {
  const view = window.visualViewport;
  if (!view) return;
  const kb = window.innerHeight - view.height - view.offsetTop;
  const typing = document.body.dataset.tab === 'aicoach' && isMobile() && view.scale === 1 &&
    document.activeElement === document.getElementById('ai-input') && kb > 120;
  const body = document.body;
  if (!typing && !body.classList.contains('ai-typing')) return;
  body.classList.toggle('ai-typing', typing);
  if (typing) body.style.setProperty('--kb', kb + 'px');
  else body.style.removeProperty('--kb');
  aiBringTalk();
}

if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', aiKeyboard);
  window.visualViewport.addEventListener('scroll', aiKeyboard);
  document.getElementById('ai-input').addEventListener('focus', aiKeyboard);
  document.getElementById('ai-input').addEventListener('blur', aiKeyboard);
}

// Лист дня над экранной клавиатурой (4.3): тот же приём, что у aiKeyboard,
// но для листа — в режиме правки, пока поле в фокусе.
function dayKeyboard() {
  const view = window.visualViewport;
  if (!view) return;
  const kb = window.innerHeight - view.height - view.offsetTop;
  const typing = dayEdit && dayEdit.mode === 'edit' && isMobile() && view.scale === 1
    && document.activeElement === document.getElementById('day-sheet-text') && kb > 120;
  const body = document.body;
  if (!typing && !body.classList.contains('day-typing')) return;
  body.classList.toggle('day-typing', typing);
  if (typing) body.style.setProperty('--day-kb', kb + 'px');
  else body.style.removeProperty('--day-kb');
}

if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', dayKeyboard);
  window.visualViewport.addEventListener('scroll', dayKeyboard);
}
document.getElementById('day-sheet-text').addEventListener('focus', dayKeyboard);
document.getElementById('day-sheet-text').addEventListener('blur', dayKeyboard);

function aiRenderThreads() {
  const el = document.getElementById('ai-threads');
  if (!AICOACH.threads.length) {
    el.innerHTML = '<div class="empty">Разборов пока нет. Задайте вопрос ниже или выберите подсказку.</div>';
    return;
  }
  const current = AICOACH.thread && AICOACH.thread.id;
  el.innerHTML = AICOACH.threads.map(t =>
    `<div class="run-item ai-thread${t.id === current ? ' active' : ''}" onclick="aiOpenThread('${escapeHtml(t.id)}')">
      <div class="run-date">${chatTime(t.last_ts)}</div>
      <div class="run-info">
        <div class="run-title">${t.kind === 'plan' ? '🗓 ' : ''}${t.channel === 'telegram' ? '✈ ' : ''}${escapeHtml(t.title)}${aiGarminBadgeHtml(t.run_attribution, t.run_id)}</div>
        <div class="run-meta">сообщений: ${Number(t.messages)}</div>
      </div>
      <button class="btn-sm" title="Скрыть разбор" onclick="event.stopPropagation();aiArchiveThread('${escapeHtml(t.id)}')" style="flex-shrink:0;color:var(--c-danger)">✕</button>
    </div>`).join('');
}

function aiRender(scrollToEnd = true) {
  const { thread, messages, pending, loading, usage } = AICOACH;
  // Активный план мог смениться в конструкторе или в переключателе планов.
  if (AICOACH.created) AICOACH.created.active = AICOACH.created.planId === activePlanId();
  const step = aiStep();
  const focus = document.activeElement;
  const hadButton = focus.matches('.ai-talk button');
  document.getElementById('ai-title').textContent = thread && thread.title ? thread.title : 'Новый разбор';
  // подпись Garmin у названия разбора, открытого у пробежки (решение 4)
  document.getElementById('ai-title-badge').innerHTML =
    thread ? aiGarminBadgeHtml(thread.run_attribution, thread.run_id) : '';
  document.getElementById('ai-usage').textContent =
    usage ? `сегодня ${usage.count} из ${usage.limit}` : '';
  document.getElementById('ai-focus').innerHTML = thread && thread.run_id
    ? aiRunChipHtml(thread.run_id, 'открыть тренировку', '') : '';
  // #82: краткое содержание разбора, которое модель ведёт в каждом ответе
  const remembered = [...messages].reverse().find(m => m.role === 'ai' && m.thread_summary);
  document.getElementById('ai-summary').style.display = remembered ? '' : 'none';
  document.getElementById('ai-summary-text').textContent = remembered ? remembered.thread_summary : '';

  let html = loading ? '<div class="empty">Загрузка…</div>' : messages.map(m => aiMessageHtml(m, step)).join('');
  if (pending) {
    const run = pending.runId && runs.find(r => r.id === pending.runId);
    html += `<div class="chat-msg mine">${escapeHtml(pending.text)}${run ? aiRunChipHtml(run.id, aiRunLabel(run)) : ''}</div>`;
  }
  const log = document.getElementById('ai-log');
  const oldTop = log.scrollTop;
  aiSetHtml(log, html);
  log.style.display = html ? '' : 'none';

  const hasRuns = aiOwnRuns().length > 0;
  document.getElementById('ai-starters').style.display = html ? 'none' : '';
  document.getElementById('ai-starter-list').innerHTML = AI_STARTERS
    .map((s, i) => (s.latestRun && !hasRuns) ? '' :
      `<button class="btn-sm" onclick="aiStarter(${i})">${escapeHtml(s.label)}</button>`).join('');
  aiRenderDock(step);
  aiRenderAttached();
  aiResizeInput();
  if (hadButton && !focus.isConnected) log.focus({ preventScroll: true });
  if (!scrollToEnd) {
    log.scrollTop = oldTop;
    return;
  }
  aiBringTalk();
  const last = log.lastElementChild;
  if (last?.matches('.chat-msg:not(.mine)') && last.offsetHeight > log.clientHeight) {
    log.scrollTop += last.getBoundingClientRect().top - log.getBoundingClientRect().top;
  } else {
    log.scrollTop = log.scrollHeight;
  }
}

function openAiCoachTab() {
  aiRenderRunChoices();
  aiRender(false);
  aiLoadThreads();
  aiMemoryRender();
  aiMemoryLoad();         // #80: число фактов видно и у свёрнутой карточки
}

async function aiLoadThreads() {
  const who = userSub;
  try {
    const data = await aiFetch('threads');
    if (userSub !== who) return;          // за время запроса вошёл другой человек
    AICOACH.threads = data.threads || [];
    AICOACH.usage = data.usage || AICOACH.usage;
    aiRenderThreads();
    aiRender(false);
  } catch (e) {
    if (!e.handled) document.getElementById('ai-threads').innerHTML =
      '<div class="empty">Не удалось загрузить разборы</div>';
  }
}

// После обрыва отличаем новый ход от прежних вопросов с тем же текстом.
function aiReconcileQuestion(failed) {
  const saved = AICOACH.messages.some(m => !failed.knownIds.has(m.id) &&
    m.role === 'athlete' && m.text === failed.question && (m.run_id ?? null) === failed.runId);
  if (!saved) return;
  const input = document.getElementById('ai-input');
  const select = document.getElementById('ai-run');
  if (input.value.trim() === failed.question) input.value = '';
  if (Number(select.value) === failed.runId) select.value = '';
}

// Сбой, пришедший в другом разборе, показываем один раз после успешного GET.
// После обрыва сам GET уже заменяет «Обновить разбор».
function aiRestoreWeeksFailure(id) {
  const failed = AICOACH.deferredWeeks.get(id);
  if (!failed) return;
  AICOACH.deferredWeeks.delete(id);
  if (failed.refresh) {
    const saved = AICOACH.messages.some(m => m.plan_draft && !failed.knownDrafts.has(m.id) &&
      (!m.plan_draft.outline_message_id || m.plan_draft.outline_message_id === failed.messageId));
    if (saved) return;
    failed.refresh = false;
    failed.text = 'Связь прервалась. Разбор обновлён, нового черновика пока нет.';
  }
  AICOACH.failed = failed;
}

async function aiOpenThread(id) {
  const session = ++AICOACH.session;
  const refreshing = AICOACH.thread?.id === id && AICOACH.failed?.refresh;
  const previous = refreshing ? AICOACH.failed : null;
  const listed = AICOACH.threads.find(t => t.id === id);
  Object.assign(AICOACH, { thread: listed || { id, title: '' }, messages: [],
                           pending: null, loading: true, planAsk: null, created: null, preset: null });
  aiNote('');
  aiRenderThreads();
  aiRender();
  try {
    const data = await aiFetch('threads/' + encodeURIComponent(id));
    if (AICOACH.session !== session) return;
    Object.assign(AICOACH, { thread: data.thread, messages: data.messages || [],
                             usage: data.usage || AICOACH.usage, loading: false });
    if (previous?.op === 'send') aiReconcileQuestion(previous);
    aiRestoreWeeksFailure(id);
    aiRender();
  } catch (e) {
    if (AICOACH.session !== session) return;
    if (refreshing && !e.handled && e.status !== 404) {
      AICOACH.loading = false;
      AICOACH.failed = previous;
      aiRender();
      return;
    }
    Object.assign(AICOACH, { thread: null, loading: false });
    aiRender();
    if (!e.handled) aiNote(aiErrorText(e));
    aiLoadThreads();
  }
}

function aiNewThread() {
  AICOACH.session++;
  Object.assign(AICOACH, { thread: null, messages: [], pending: null, loading: false,
                           planAsk: null, created: null, preset: null });
  aiNote('');
  aiRenderThreads();
  aiRender();
  document.getElementById('ai-input').focus();
}

// Отправка вопроса. Разбор заводится на первом вопросе, а не кнопкой
// «Новый разбор»: пустых веток в хранилище не остаётся.
//
// Без аргумента вопрос берётся из формы — с пробежкой, выбранной в списке
// «прикрепить». preset — готовый вопрос: {text, title} от подсказки или
// {text, threadRunId} для разбора, целиком посвящённого одной пробежке.
async function aiSend(preset = null, retry = null) {
  const input = document.getElementById('ai-input');
  const select = document.getElementById('ai-run');
  const text = retry ? retry.question : (preset ? preset.text : input.value).trim();
  if (!text || AICOACH.pending || AICOACH.loading || AICOACH.generating ||
      AICOACH.creating || AICOACH.failed?.refresh) return;
  const runId = retry ? retry.runId : preset ? null : (Number(select.value) || null);
  if (!preset) preset = AICOACH.preset || (AICOACH.failed?.inField ? AICOACH.failed.preset : null);
  AICOACH.preset = null;
  const session = AICOACH.session;
  AICOACH.pending = { text, runId, started: Date.now() };
  AICOACH.created = AICOACH.planAsk = null;
  if (input.value.trim() === text) input.value = '';
  if (runId && Number(select.value) === runId) select.value = '';
  aiNote('');
  aiRender();
  try {
    if (!AICOACH.thread) {
      const head = preset && preset.threadRunId
        ? { run_id: preset.threadRunId }            // заголовок сервер возьмёт из пробежки
        : preset && preset.kind === 'plan'
          ? { kind: 'plan' }                        // разбор нового плана (#69): «Новый план»
          : { title: (preset && preset.title) || text };
      const created = await aiFetch('threads', { method: 'POST', body: head });
      if (AICOACH.session !== session) return;
      AICOACH.thread = created.thread;
    }
    const data = await aiFetch(`threads/${encodeURIComponent(AICOACH.thread.id)}/messages`,
                               { method: 'POST', body: runId ? { text, run_id: runId } : { text } });
    if (AICOACH.session !== session) { aiLoadThreads(); return; }
    AICOACH.messages = AICOACH.messages.concat(data.messages || []);
    AICOACH.usage = data.usage || AICOACH.usage;
    AICOACH.pending = null;
    aiRender();
    aiLoadThreads();
    if ((data.messages || []).some(m => m.memory_changes)) aiMemoryLoad();   // тренер что-то запомнил
  } catch (e) {
    if (AICOACH.session !== session) return;
    AICOACH.pending = null;
    if (!input.value) input.value = text;       // вопрос не теряется — можно отправить снова
    if (runId && !select.value) select.value = String(runId);
    if (!e.handled) {
      AICOACH.failed = { ...aiFailure(e, 'send'), question: text, runId, preset,
                         inField: input.value.trim() === text };
      if (AICOACH.failed.refresh) AICOACH.failed.knownIds = new Set(AICOACH.messages.map(m => m.id));
    }
    aiRender();
  }
}

function aiStarter(index) {
  const starter = AI_STARTERS[index];
  if (!starter) return;
  if (starter.plan) { aiSend({ text: starter.text, kind: 'plan' }); return; }
  if (!starter.latestRun) { aiSend({ text: starter.text, title: starter.title }); return; }
  const latest = aiOwnRuns()[0];
  if (latest) aiSend({ text: starter.text, threadRunId: latest.id });
}

// Применение правок плана: сервер пишет новую версию плана, прежняя остаётся.
async function aiApplyProposal(messageId) {
  const thread = AICOACH.thread;
  const message = AICOACH.messages.find(m => m.id === messageId);
  if (!thread || !message || !message.proposal || AICOACH.applying) return;
  if (planEditMode) {
    // Иначе сохранение открытой правки записало бы план без этих изменений.
    aiNote('Сначала сохраните или отмените правку плана на вкладке «План»');
    return;
  }
  const count = message.proposal.changes.length;
  if (!confirm(`Применить правки к плану (${count})? Будет создана новая версия плана, прежняя сохранится.`)) return;
  const session = AICOACH.session;
  AICOACH.applying = true;
  aiNote('');
  aiRender(false);
  try {
    await aiFetch(`threads/${encodeURIComponent(thread.id)}/messages/${encodeURIComponent(messageId)}/apply`,
                  { method: 'POST' });
    message.proposal_state = 'applied';
    // Остальные предложения разбора относились к прежней версии плана.
    AICOACH.messages.forEach(m => {
      if (m !== message && m.proposal && (m.proposal_state || 'open') === 'open') m.proposal_state = 'stale';
    });
    await loadPlan();         // таблица плана и план/факт
  } catch (e) {
    if (e.code === 'proposal_stale') message.proposal_state = 'stale';
    if (e.code === 'already_applied') message.proposal_state = 'applied';
    else if (!e.handled) aiNote(aiErrorText(e));
  } finally {
    AICOACH.applying = false;
    if (AICOACH.session === session) aiRender(false);
  }
}

// ── Новый план с ИИ (#69): действия карточек ──

// Вход с вкладки «План»: новый разбор «Новый план», тренер начинает с вопросов.
function aiPlanBuilder() {
  showTab('aicoach');
  aiNewThread();
  aiSend({ text: AI_STARTERS.find(s => s.plan).text, kind: 'plan' });
}

function aiConfirmBrief() {
  if (AICOACH.thread && !AICOACH.pending) aiSend({ text: AI_BRIEF_OK_TEXT });
}

// Недели по каркасу: одна попытка лимита, до минуты ожидания.
async function aiGenerateWeeks(messageId) {
  const thread = AICOACH.thread;
  if (!thread || AICOACH.generating || AICOACH.pending || AICOACH.failed?.refresh) return;
  if (!confirm('Расписать план по неделям? Это займёт до минуты и одну попытку из дневного лимита.')) return;
  const job = { threadId: thread.id, title: thread.title, messageId, started: Date.now() };
  const knownDrafts = new Set(AICOACH.messages.filter(m => m.plan_draft).map(m => m.id));
  AICOACH.generating = job;
  AICOACH.planAsk = AICOACH.created = null;
  aiNote('');
  aiRender();
  try {
    const data = await aiFetch(`threads/${encodeURIComponent(thread.id)}/messages/${encodeURIComponent(messageId)}/weeks`,
                               { method: 'POST' });
    if (AICOACH.generating !== job) return;
    if (AICOACH.thread?.id === job.threadId) {
      // При возврате в разбор GET мог начаться раньше записи черновика.
      if (AICOACH.loading) await aiOpenThread(job.threadId);
      else {
        const seen = new Set(AICOACH.messages.map(m => m.id));
        AICOACH.messages.push(...data.messages.filter(m => !seen.has(m.id)));
      }
    }
    AICOACH.usage = data.usage || AICOACH.usage;
    aiLoadThreads();
  } catch (e) {
    if (AICOACH.generating !== job || e.handled) return;
    const failed = { ...aiFailure(e, 'weeks'), messageId };
    if (AICOACH.thread?.id === job.threadId && !AICOACH.loading) AICOACH.failed = failed;
    else AICOACH.deferredWeeks.set(job.threadId, { ...failed, knownDrafts });
  } finally {
    if (AICOACH.generating === job) {
      AICOACH.generating = null;
      aiRender(AICOACH.thread?.id === job.threadId);
    }
  }
}

function aiCreateQuestion(draft) {
  const n = draft.weeks.length;
  return `Создать план «${draft.brief.title}» (${n} ${ruPlural(n, 'неделя', 'недели', 'недель')}, с ${aiDdmm(draft.brief.start_date)})?`;
}

// Подтверждение и выбор активации остаются в полосе у выбранного черновика.
function aiCreatePlanAsk(messageId) {
  const message = AICOACH.messages.find(m => m.id === messageId);
  if (!message || !message.plan_draft || AICOACH.creating) return;
  AICOACH.failed = null;
  AICOACH.planAsk = messageId;
  aiRender(false);
  aiBringTalk();
}

function aiCreateCancel() {
  AICOACH.planAsk = null;
  aiRender(false);
}

function aiPostCreatePlan(threadId, messageId, makeActive, weeks = null) {
  return aiFetch(`threads/${encodeURIComponent(threadId)}/messages/${encodeURIComponent(messageId)}/create-plan`,
                 { method: 'POST', body: weeks ? { make_active: makeActive, weeks } : { make_active: makeActive } });
}

function aiMarkDraftCreated(threadId, messageId, planId) {
  if (!AICOACH.thread || AICOACH.thread.id !== threadId) return;
  const message = AICOACH.messages.find(m => m.id === messageId);
  if (message) {
    Object.assign(message, { plan_draft_state: 'created', plan_id: planId });
    AICOACH.created = { messageId, planId, active: planId === activePlanId() };
  }
  AICOACH.planAsk = null;
}

// Новый план в списке планов; стал активным — его недели, план/факт и
// погода, как при переключении плана.
async function aiAfterPlanCreated() {
  const before = activePlanId();
  await loadPlans();
  if (activePlanId() !== before) {
    COMPLIANCE = null;
    WEATHER = null;
    await loadPlan();
  }
  renderAll();
}

async function aiCreatePlan(messageId, makeActive) {
  const thread = AICOACH.thread;
  if (!thread || AICOACH.creating || AICOACH.planAsk !== messageId) return;
  if (makeActive && planEditMode) {
    // Иначе открытая правка осталась бы поверх недель другого плана.
    aiNote('Сначала сохраните или отмените правку плана на вкладке «План»');
    return;
  }
  AICOACH.creating = true;
  aiNote('');
  aiRender(false);
  try {
    const created = await aiPostCreatePlan(thread.id, messageId, makeActive);
    aiMarkDraftCreated(thread.id, messageId, created.plan.id);
    await aiAfterPlanCreated();
  } catch (e) {
    if (e.code === 'already_created') {
      aiMarkDraftCreated(thread.id, messageId, e.data.plan_id);
      await loadPlans();
    } else if (!e.handled && AICOACH.thread?.id === thread.id) aiNote(aiErrorText(e));
  } finally {
    AICOACH.creating = false;
    aiRender(false);
    if (AICOACH.thread?.id === thread.id) aiBringTalk();
  }
}

async function aiActivatePlan(planId) {
  await switchPlan(planId);
  aiRender(false);
}

// «Посмотреть и поправить в конструкторе»: черновик открывается как
// предпросмотр импорта, без записи на сервер. Даты считаются от начала
// черновика — его карточка подставляется на время предпросмотра.
function aiDraftPreview(messageId) {
  const thread = AICOACH.thread;
  const message = AICOACH.messages.find(m => m.id === messageId);
  if (!thread || !message || !message.plan_draft) return;
  if (planEditMode) { aiNote('Сначала сохраните или отмените правку плана на вкладке «План»'); return; }
  const d = message.plan_draft;
  const card = { race_name: d.brief.title, race_date: d.brief.race_date || '',
                 target_time: d.brief.target_time || '', plan_start: d.brief.start_date };
  showTab('plan');
  applyImportedPlan(JSON.parse(JSON.stringify(d.weeks)), d.brief.title, aiDraftWarnings(d), card,
                    { threadId: thread.id, messageId });
}

// Вход из журнала и карточки пробежки: новый разбор, посвящённый ей.
function aiReviewRun(id) {
  closeRunDetail();
  showTab('aicoach');
  aiNewThread();
  aiSend({ text: AI_REVIEW_TEXT, threadRunId: id });
}

function aiKey(event) {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); aiSend(); }
}

async function aiArchiveThread(id) {
  if (!confirm('Скрыть этот разбор? Переписка останется в хранилище.')) return;
  try {
    await aiFetch(`threads/${encodeURIComponent(id)}/archive`, { method: 'POST' });
  } catch (e) {
    if (e.handled) return;
    if (e.status !== 404) { aiNote(aiErrorText(e)); return; }   // 404 — уже скрыт
  }
  if (AICOACH.thread && AICOACH.thread.id === id) aiNewThread();
  aiLoadThreads();
}

// ── Память ИИ-тренера (#80) ──
// Общая для всех разборов: тренер пишет в неё сам, спортсмен правит, скрывает
// и добавляет своё. Каждая правка уходит с base_version — версией, которую
// спортсмен видел; разошлась — сервер отвечает memory_stale, и карточка
// перечитывается. Скрытый факт остаётся в истории и возвращается кнопкой.
const AI_MEMORY_CHANGE_LABELS = { add: '📝 Запомнил', edit: '✎ Уточнил', hide: '🗑 Забыл' };

function aiMemoryKindLabel(kind) {
  const found = ((AIMEM.data && AIMEM.data.kinds) || []).find(k => k.id === kind);
  const label = found ? found.label : 'прочее';
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function aiMemoryNote(text, ok) {
  flashMsg(document.getElementById('ai-mem-msg'), text, ok, ok ? 2500 : 0);
}

function aiMemoryErrorText(e) {
  if (e.code === 'memory_full') return 'Память заполнена — скройте лишние факты';
  if (e.code === 'invalid_fact') return 'Факт пустой или длиннее 300 символов';
  if (e.code === 'fact_not_found') return 'Этого факта уже нет — показана свежая память';
  return aiErrorText(e);
}

async function aiMemoryLoad() {
  const who = userSub;
  try {
    const data = await aiFetch('memory');
    if (userSub !== who || data.version < AIMEM.data?.version || data.version < AIMEM.pending?.version) return;
    // У открытой правки остаётся исходная base_version. Новую память
    // покажем после отмены или явного разрешения конфликта.
    if (AIMEM.editing) { AIMEM.pending = data; return; }
    AIMEM.data = data;
    aiMemoryRender();
  } catch (e) {
    if (!e.handled && AIMEM.open) aiMemoryNote('Не удалось загрузить память тренера');
  }
}

function aiMemoryToggle() {
  AIMEM.open = !AIMEM.open;
  aiMemoryRender();
  if (AIMEM.open && !AIMEM.data) aiMemoryLoad();
}

function aiMemoryToggleHidden() {
  AIMEM.showHidden = !AIMEM.showHidden;
  aiMemoryRender();
}

// Строка «Запомнил: …» под ответом тренера: карточка раскрывается и
// перечитывается — в ней уже есть то, что он только что записал.
function aiMemoryShow() {
  AIMEM.open = true;
  aiMemoryRender();
  aiMemoryLoad();
  document.getElementById('ai-mem-body').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function aiMemoryChangesHtml(changes) {
  return '<div class="ai-mem-changes" onclick="aiMemoryShow()" title="Открыть память тренера">'
    + changes.map(c => `<div>${AI_MEMORY_CHANGE_LABELS[c.op] || '📝 Запомнил'}: ${escapeHtml(c.text)}</div>`).join('')
    + '</div>';
}

function aiMemoryFactHtml(f) {
  const id = escapeHtml(f.id);
  const iso = String(f.updated_at || f.created_at || '');
  const date = iso.length >= 10 ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}.${iso.slice(0, 4)}` : '';
  if (AIMEM.editing === f.id) {
    return `<div class="ai-mem-fact editing">
      <input type="text" id="ai-mem-edit" data-id="${id}" maxlength="300" value="${escapeHtml(f.text)}" onkeydown="aiMemoryEditKey(event, '${id}')">
      <div class="ai-mem-actions">
        <button class="btn-primary" onclick="aiMemorySave('${id}')">Сохранить</button>
        <button class="btn-sm" onclick="aiMemoryEdit(null)">Отмена</button>
      </div>
    </div>`;
  }
  const who = f.source === 'athlete' ? 'вы' : 'тренер';
  return `<div class="ai-mem-fact">
    <div class="ai-mem-text">${escapeHtml(f.text)}<span class="ai-mem-meta">${who} · ${escapeHtml(date)}</span></div>
    <div class="ai-mem-actions">
      <button class="btn-sm" title="Поправить" aria-label="Поправить" onclick="aiMemoryEdit('${id}')">✎</button>
      <button class="btn-sm" title="Скрыть" aria-label="Скрыть" onclick="aiMemoryHide('${id}')" style="color:var(--c-danger)">✕</button>
    </div>
  </div>`;
}

function aiMemoryUsePending() {
  if (!AIMEM.pending) return;
  if (AIMEM.pending.version >= AIMEM.data.version) AIMEM.data = AIMEM.pending;
  AIMEM.pending = null;
}

function aiMemoryRender() {
  if (!AIMEM.editing) aiMemoryUsePending();
  const data = AIMEM.data;
  const facts = data ? data.facts || [] : [];
  const hidden = data ? data.hidden || [] : [];
  document.getElementById('ai-mem-count').textContent = data ? `· ${facts.length}` : '';
  const toggle = document.getElementById('ai-mem-toggle');
  toggle.textContent = AIMEM.open ? 'Свернуть' : 'Показать';
  toggle.setAttribute('aria-expanded', String(AIMEM.open));
  document.getElementById('ai-mem-body').style.display = AIMEM.open ? '' : 'none';
  if (!AIMEM.open) return;

  const list = document.getElementById('ai-mem-list');
  if (!data) { list.innerHTML = '<div class="empty">Загрузка…</div>'; return; }
  const edit = document.getElementById('ai-mem-edit');
  list.innerHTML = facts.length
    ? data.kinds.map(k => {
        const group = facts.filter(f => f.kind === k.id);
        return group.length
          ? `<div class="ai-mem-kind">${escapeHtml(aiMemoryKindLabel(k.id))}</div>` + group.map(aiMemoryFactHtml).join('')
          : '';
      }).join('')
    : '<div class="empty">Тренер пока ничего не запомнил. Расскажите ему о себе в разборе или добавьте факт сами.</div>';
  if (edit && edit.dataset.id === AIMEM.editing) {
    const field = document.getElementById('ai-mem-edit');
    if (field) field.value = edit.value;
  }

  const select = document.getElementById('ai-mem-kind');
  if (!select.options.length) {
    select.innerHTML = data.kinds.map(k =>
      `<option value="${escapeHtml(k.id)}">${escapeHtml(aiMemoryKindLabel(k.id))}</option>`).join('');
  }
  const full = facts.length >= data.limits.facts;
  const input = document.getElementById('ai-mem-text');
  input.disabled = full;
  input.placeholder = full ? `Память заполнена (${data.limits.facts}) — скройте лишнее` : 'Что тренеру стоит помнить';
  document.getElementById('ai-mem-add-btn').disabled = full || AIMEM.busy;

  document.getElementById('ai-mem-hidden').innerHTML = !hidden.length ? ''
    : `<button class="btn-sm" onclick="aiMemoryToggleHidden()">${AIMEM.showHidden ? 'Свернуть скрытые' : `Скрытые (${hidden.length})`}</button>`
      + (AIMEM.showHidden ? hidden.map(f => `<div class="ai-mem-fact is-hidden">
          <div class="ai-mem-text">${escapeHtml(f.text)}<span class="ai-mem-meta">${escapeHtml(aiMemoryKindLabel(f.kind))}</span></div>
          <div class="ai-mem-actions"><button class="btn-sm" ${full ? 'disabled title="Память заполнена"' : ''} onclick="aiMemoryRestore('${escapeHtml(f.id)}')">Вернуть</button></div>
        </div>`).join('') : '');
}

// Правка памяти → true, если сервер её принял. Ответ — уже новая память.
async function aiMemoryPost(body) {
  if (!AIMEM.data || AIMEM.busy) return false;
  AIMEM.busy = true;
  aiMemoryNote('');
  try {
    AIMEM.data = await aiFetch('memory', { method: 'POST',
                                           body: { ...body, base_version: AIMEM.data.version } });
    if (body.id && body.id === AIMEM.editing) AIMEM.editing = null;
    return true;
  } catch (e) {
    if (e.handled) return false;
    aiMemoryNote(e.code === 'memory_stale'
      ? 'Память успела измениться — показана свежая, повторите правку' : aiMemoryErrorText(e));
    if (e.code === 'memory_stale' || e.code === 'fact_not_found') {
      if (e.code === 'fact_not_found') AIMEM.editing = null;
      await aiMemoryLoad();
      aiMemoryUsePending();
      if (AIMEM.editing && !AIMEM.data.facts.some(f => f.id === AIMEM.editing)) AIMEM.editing = null;
    }
    return false;
  } finally {
    AIMEM.busy = false;
    aiMemoryRender();
  }
}

async function aiMemoryAdd() {
  const input = document.getElementById('ai-mem-text');
  const text = input.value.trim();
  if (!text) return;
  const kind = document.getElementById('ai-mem-kind').value;
  if (await aiMemoryPost({ op: 'add', kind, text })) {
    input.value = '';
    aiMemoryNote('Тренер будет это помнить', true);
  }
}

function aiMemoryKey(event) {
  if (event.key === 'Enter') { event.preventDefault(); aiMemoryAdd(); }
}

function aiMemoryEdit(id) {
  AIMEM.editing = id;
  aiMemoryRender();
  const input = document.getElementById('ai-mem-edit');
  if (input) input.focus();
}

function aiMemoryEditKey(event, id) {
  if (event.key === 'Enter') { event.preventDefault(); aiMemorySave(id); }
  if (event.key === 'Escape') aiMemoryEdit(null);
}

async function aiMemorySave(id) {
  const text = document.getElementById('ai-mem-edit').value.trim();
  if (!text) { aiMemoryNote('Пустой факт не сохранить — его можно скрыть'); return; }
  await aiMemoryPost({ op: 'edit', id, text });
}

async function aiMemoryHide(id) {
  if (await aiMemoryPost({ op: 'hide', id })) aiMemoryNote('Скрыто — вернуть можно из «Скрытых»', true);
}

async function aiMemoryRestore(id) {
  await aiMemoryPost({ op: 'restore', id });
}

// Кнопку не передаём: активные пункты ищутся по имени вкладки, потому что у
// неё их несколько — меню десктопа, нижняя панель и подменю телефона (#48).
function showTab(name){
  const group = TAB_GROUP[name];
  document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));
  document.getElementById('tab-'+name).classList.add('active');
  document.querySelectorAll('.nav-btn, .seg-btn').forEach(b=>b.classList.toggle('active', b.dataset.tab===name));
  document.querySelectorAll('.tabbar-btn').forEach(b=>b.classList.toggle('active', b.dataset.group===group));
  document.body.dataset.tab = name;       // по ним CSS решает, что показать на телефоне
  if (document.body.classList.contains('ai-typing')) aiKeyboard();
  document.body.dataset.group = group;
  if(group==='progress')progressTab = name;
  if(isMobile())window.scrollTo(0, 0);
  if(name==='stats')renderCharts();
  if(name==='aicoach')openAiCoachTab();   // #46
  if(name==='races'){renderRaces(); loadStarts();}   // #30: «Впереди» — свежие старты из планов
  if(name==='news')loadNews();
  if(name==='profile'){loadProfile(); loadLlmSettings(); loadMyCoach(); loadGarmin(); loadTelegram();}   // #32; loadLlmSettings сам пропустит не-админа; #107, #43
  if(name==='users')loadUsers();
  if(name==='today'||name==='plan')checkPlanFresh();   // #133: открыли «Сегодня» или «План» — сверяем
  // #44: открытого спортсмена перерисовываем (график в скрытой вкладке не имел размера)
  if(name==='coach')openCoachTab();
  if(name==='help')setHelpReturn(null);   // #64: из меню «‹ Назад» не нужен; showHelp поставит свой
}

// ── Справка (#64) ──
// Разделы и термины — id="help-<якорь>" в index.html. Справка — статика:
// ни открытие, ни переходы внутри не обращаются к API.
let helpReturnTab = null;            // вкладка, откуда пришли по «ⓘ»

function setHelpReturn(tab) {
  helpReturnTab = tab;
  // «‹ Назад» две: вверху справки и в закреплённых кнопках внизу
  ['help-back', 'help-float-back'].forEach(id => {
    document.getElementById(id).style.display = tab ? '' : 'none';
  });
  updateHelpFloat();
}

// Закреплённые «‹ Назад» и «↑ Оглавление» — только пока карточка оглавления
// за верхом экрана: иначе до них рукой подать. Неактивная вкладка прячет
// блок сама (он внутри #tab-help).
function updateHelpFloat() {
  const tab = document.getElementById('tab-help');
  if (!tab.classList.contains('active')) return;
  const head = tab.querySelector('.help-head');
  document.getElementById('help-float').classList.toggle('shown', head.getBoundingClientRect().bottom < 0);
}
window.addEventListener('scroll', updateHelpFloat, { passive: true });

function helpToTop() {
  window.scrollTo(0, 0);     // на широком экране видно и меню вкладок, на телефоне — «‹ Ещё»
  updateHelpFloat();
}

// Кнопка «ⓘ» и оглавление. С другой вкладки — запоминаем её для «‹ Назад»;
// внутри справки запомненное не трогаем. event — от «ⓘ», чтобы клик не
// раскрыл блок профиля и не свернул карточку под кнопкой.
function showHelp(anchor, event) {
  if (event) event.stopPropagation();
  const from = document.body.dataset.tab;
  if (from !== 'help') {
    showTab('help');
    setHelpReturn(from || null);
  }
  const target = document.getElementById('help-' + anchor);
  // Скрытое по роли или неизвестное — к началу справки
  if (target && target.offsetParent !== null) target.scrollIntoView({ block: 'start' });
  else window.scrollTo(0, 0);
  updateHelpFloat();
}

function helpBack() {
  const tab = helpReturnTab;
  if (tab) showTab(tab);
}

// ── Мобильная раскладка (#48) ──
// Вкладка → пункт нижней панели: на телефоне разделы сведены к четырём пунктам.
// Десктопу группа не нужна — у него своё меню со всеми вкладками.
const TAB_GROUP = {
  today: 'today', plan: 'plan', add: 'add',
  log: 'progress', stats: 'progress',
  more: 'more', aicoach: 'more', races: 'more', news: 'more', profile: 'more', coach: 'more', users: 'more',
  help: 'more',
};
const MOBILE_ONLY_TABS = ['today', 'more'];   // у десктопа в меню таких пунктов нет
const MOBILE_MQ = window.matchMedia('(max-width: 600px)');
function isMobile() { return MOBILE_MQ.matches; }
let progressTab = 'log';             // что открыть по «Прогресс»: журнал или аналитику

function openProgress() { showTab(progressTab); }
function homeTab() { return isMobile() ? 'today' : 'plan'; }

// Окно расширили (поворот, десктоп) — с вкладки без пункта в меню не выбраться.
MOBILE_MQ.addEventListener('change', () => {
  if (!isMobile() && MOBILE_ONLY_TABS.includes(document.body.dataset.tab)) showTab('plan');
});

function openAddSheet() {
  document.getElementById('add-sheet').classList.add('active');
}
function closeAddSheet(event) {
  if (event && event.target !== document.getElementById('add-sheet')) return;
  document.getElementById('add-sheet').classList.remove('active');
}
// Пункт листа «+». Выбор файла открываем прямо из обработчика клика: вне
// жеста пользователя браузер окно выбора не покажет.
function addSheetGo(kind) {
  closeAddSheet();
  endRunEdit(); endRaceEdit();       // лист «+» — новая запись, не правка старой (#76)
  if (kind === 'race') { showTab('races'); return; }
  showTab('add');
  if (kind === 'fit') document.getElementById('garmin-fit-file').click();
  if (kind === 'csv') document.getElementById('garmin-file').click();
  if (kind === 'calc') document.getElementById('calc-card').scrollIntoView();
}

// ── Admin: управление пользователями ──
async function loadUsers() {
  const el = document.getElementById('users-list');
  if (currentRole !== 'admin') { el.innerHTML = '<div class="empty">Нет доступа</div>'; return; }
  el.innerHTML = '<div class="empty">Загрузка…</div>';
  try {
    const res = await fetch(API_URL + 'admin/users', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) { el.innerHTML = `<div class="empty">Ошибка ${Number(res.status)}</div>`; return; }
    const data = await res.json();
    renderUsers(data.users || []);
  } catch (e) {
    el.innerHTML = '<div class="empty">Ошибка загрузки</div>';
  }
}

function renderUsers(users) {
  const el = document.getElementById('users-list');
  if (!users.length) { el.innerHTML = '<div class="empty">Пользователей пока нет</div>'; return; }
  const statusLabel = { pending: '⏳ На рассмотрении', approved: '✅ Одобрен', rejected: '⛔ Отклонён' };
  const order = { pending: 0, approved: 1, rejected: 2 };
  users.sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9));
  el.innerHTML = users.map(u => {
    const sub = escapeHtml(u.sub);
    const approveBtn = u.status !== 'approved'
      ? `<button class="btn-sm" onclick="userAction('approve','${sub}')" style="color:var(--c-accent)">Одобрить</button>` : '';
    const rejectBtn = (u.status !== 'rejected' && u.role !== 'admin')
      ? `<button class="btn-sm" onclick="userAction('reject','${sub}')" style="color:var(--c-danger)">Отклонить</button>` : '';
    // Тренером (#44) назначаем только одобренных: остальных всё равно нельзя выбрать.
    const coachBtn = u.status !== 'approved' ? ''
      : u.is_coach
        ? `<button class="btn-sm" onclick="coachAction('${sub}',false)">Снять тренера</button>`
        : `<button class="btn-sm" onclick="coachAction('${sub}',true)">Сделать тренером</button>`;
    return `<div class="run-item">
      <div class="run-info">
        <div class="run-title">${escapeHtml(u.name || u.email || u.sub)} ${u.role === 'admin' ? '<span class="badge badge-load">админ</span>' : ''} ${u.is_coach ? '<span class="badge badge-dev">тренер</span>' : ''}</div>
        <div class="run-meta">${escapeHtml(u.email || '')} · ${statusLabel[u.status] || escapeHtml(u.status)}</div>
      </div>
      <div style="display:flex;gap:6px;flex-shrink:0;flex-wrap:wrap;justify-content:flex-end">${coachBtn}${approveBtn}${rejectBtn}</div>
    </div>`;
  }).join('');
}

async function coachAction(sub, isCoach) {
  if (!isCoach && !confirm('Снять роль тренера? Его спортсмены останутся без тренера, и доступ к их данным закроется.')) return;
  try {
    const res = await fetch(API_URL + 'admin/users/coach', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ sub, is_coach: isCoach }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) { alert('Ошибка: ' + res.status); return; }
    loadUsers();
  } catch (e) { alert('Ошибка: ' + e.message); }
}

// ── Мой тренер (#44): выбор тренера в Профиле ──
let _coachMsgTimer = null;
function flashCoachMsg(text, ok, sticky) {
  const msg = document.getElementById('coach-msg');
  clearTimeout(_coachMsgTimer);
  msg.style.display = text ? 'inline' : 'none';
  msg.style.color = ok ? 'var(--text-muted)' : 'var(--c-danger)';
  msg.textContent = text;
  if (sticky || !text) return;   // пустой список сам не наполнится — подпись не прячем
  _coachMsgTimer = setTimeout(() => { msg.style.display = 'none'; }, ok ? 2500 : 6000);
}

function renderMyCoach(coaches) {
  const select = document.getElementById('coach-select');
  // Действующий тренер остаётся в списке, даже если его там почему-то нет:
  // иначе «Сохранить» молча сняло бы его.
  const options = coaches.slice();
  if (myCoach && !options.some(c => c.sub === myCoach.sub)) options.unshift(myCoach);
  select.innerHTML = '<option value="">— без тренера —</option>' + options.map(c =>
    `<option value="${escapeHtml(c.sub)}">${escapeHtml(c.name)}</option>`).join('');
  select.value = myCoach ? myCoach.sub : '';
  const empty = !options.length;
  select.disabled = empty;
  document.getElementById('mycoach-edit-btn').disabled = empty;   // #87: выбирать не из кого
  flashCoachMsg(empty ? 'Тренеров пока нет — их назначает администратор.' : '', true, true);
  renderCoachPlanEdit();
  renderCoachView();
  // Открытый неизменённый блок сверяем уже с перечитанным выбором
  if (profileEditKind() === 'coach') {
    PROFILE_EDIT.snapshot = blockSnapshot('coach');
    updateProfileBlockState();
  }
}

// Сводка блока «Мой тренер» (#87); выбор — по «Изменить»
function renderCoachView() {
  document.getElementById('pf-coach-view').innerHTML = pfRow('Тренер', myCoach ? myCoach.name : 'без тренера');
}

// Переключатель «тренер может менять мои планы» (#60) — только при выбранном тренере.
function renderCoachPlanEdit() {
  document.getElementById('coach-plan-edit-row').style.display = myCoach ? '' : 'none';
  document.getElementById('coach-plan-edit').checked = myCoachPlanEdit;
}

async function saveCoachPlanEdit(allow) {
  const box = document.getElementById('coach-plan-edit');
  box.disabled = true;
  try {
    const res = await fetch(API_URL + 'my/coach/plan-edit', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ allow }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) {
      // 409 — тренера уже нет (сняли роль или отказались в другой вкладке)
      flashCoachMsg(res.status === 409 ? '⚠ Тренер больше не назначен' : '⚠ Не удалось сохранить', false);
      loadMyCoach();
      return;
    }
    myCoachPlanEdit = (await res.json()).can_edit_plans !== false;
    flashCoachMsg(myCoachPlanEdit ? '✓ Тренер может менять ваши планы'
                                  : '✓ Тренер больше не может менять ваши планы — только смотреть', true);
  } catch (e) {
    flashCoachMsg('⚠ ' + e.message, false);
  } finally {
    box.disabled = false;
    renderCoachPlanEdit();
  }
}

// Сообщение тренера о правке плана (#60) в диалоге: «Открыть план».
// Спортсмену — к своему плану, тренеру — к этому плану на экране спортсмена.
async function openChangedPlan(key, index) {
  const m = CHATS[key].messages[index];
  if (!m || !m.plan_id) return;
  if (key === 'coach') {
    if (COACH.plans.some(p => p.id === m.plan_id)) coachPickPlan(m.plan_id);
    return;
  }
  await loadPlans();
  const plan = livePlans().find(p => p.id === m.plan_id);
  if (!plan) { alert('Этого плана нет в списке — возможно, он в архиве.'); return; }
  if (plan.id !== activePlanId()) {
    // Какой план вести, решает спортсмен: спрашиваем, а не переключаем молча.
    if (confirm(`Тренер изменил план «${planLabel(plan)}», а активный у вас другой. Сделать его активным?`))
      await switchPlan(plan.id);
  } else if (!planEditMode) {
    await loadPlan();
    renderAll();
  }
  showTab('plan');
}

// Правка тренера, которой нет в загруженных данных: такого плана в списке
// ещё нет, или у активного версия новее той, что на экране.
function planChangeUnseen(m) {
  if (m.kind !== 'plan_change') return false;
  if (!PLANS.some(p => p.id === m.plan_id)) return true;
  return m.plan_id === activePlanId() && !!PLAN_BASE && PLAN_BASE.plan_id === m.plan_id
    && Number(m.plan_version) > PLAN_BASE.version;
}

// В диалог пришло сообщение о правке: свой план перечитываем. Открытый
// конструктор не трогаем — его сохранение и так встретит plan_stale (#51).
async function onCoachChangedPlan() {
  if (planEditMode) return;
  await loadPlans();          // селекторы, заголовок, метрики
  await loadPlan();           // таблица, неделя, «Сегодня», план/факт
  renderLog();                // журнал зависит от активного плана
}

async function loadMyCoach() {
  if (profileHeldOpen('coach')) return;   // #87: выбранного, но не сохранённого тренера не сбрасываем
  try {
    const [coachesRes, mineRes] = await Promise.all([
      fetch(API_URL + 'coaches', { headers: authHeaders() }),
      // fresh=1: переключатель правки — мимо кэша реестра на сервере (#60)
      fetch(API_URL + 'my/coach?fresh=1', { headers: authHeaders() }),
    ]);
    if (coachesRes.status === 401 || mineRes.status === 401) { handleAuthError(); return; }
    if (!coachesRes.ok || !mineRes.ok) throw new Error('HTTP ' + (coachesRes.ok ? mineRes.status : coachesRes.status));
    const mine = await mineRes.json();
    const coaches = (await coachesRes.json()).coaches || [];
    if (profileHeldOpen('coach')) return;   // пока шёл запрос, выбор успели изменить
    myCoach = mine.coach || null;
    myCoachPlanEdit = mine.can_edit_plans !== false;
    renderMyCoach(coaches);
  } catch (e) {
    flashCoachMsg('⚠ Не удалось загрузить список тренеров', false);
  }
}

// Сохраняет открытый блок «Мой тренер» (#87). Подтверждения смены и снятия —
// прежние (#44); при отказе выбор остаётся в открытом блоке.
async function saveMyCoach() {
  const select = document.getElementById('coach-select');
  const coachSub = select.value || null;
  const current = myCoach ? myCoach.sub : null;
  if (PROFILE_EDIT.saving) return;
  if (coachSub === current) { closeProfileBlock(); return; }
  if (current && !confirm(coachSub
      ? 'Сменить тренера? Прежний потеряет доступ к вашим данным.'
      : 'Отказаться от тренера? Он потеряет доступ к вашим данным.')) {
    return;
  }
  setBlockSaving(true);
  try {
    const res = await fetch(API_URL + 'my/coach', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ coach_sub: coachSub }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    const data = await res.json();
    if (!res.ok) {
      flashCoachMsg(data.error === 'not_a_coach'
        ? '⚠ Этот пользователь больше не тренер' : '⚠ Не удалось сохранить', false);
      discardProfileBlock();     // список тренеров устарел — перечитываем его
      loadMyCoach();
      return;
    }
    myCoach = data.coach || null;
    myCoachPlanEdit = data.can_edit_plans !== false;   // у нового тренера — снова по умолчанию
    closeProfileBlock();
    renderCoachPlanEdit();
    renderCoachView();
    select.value = myCoach ? myCoach.sub : '';
    applyRole(currentRole);      // вкладка «Тренер» появляется и пропадает вместе с тренером
    refreshCoachBadge();
    flashCoachMsg(myCoach ? '✓ Тренер выбран' : '✓ Тренер снят', true);
  } catch (e) {
    flashCoachMsg('⚠ ' + e.message, false);
  } finally {
    if (profileEditKind() === 'coach') setBlockSaving(false);
  }
}

// ── Тренер (#44): спортсмены и их данные; правка планов — #60, на телефоне — #62 ──
// Всё состояние экрана живёт здесь. Свои runs / PLAN / COMPLIANCE и
// localStorage не трогаем: чужие пробежки не должны попасть ни в кэш, ни в
// офлайн-синхронизацию, а чужой план — в свой конструктор.
const COACH = { athletes: [], athlete: null, plans: [], activePlanId: null, planId: null,
                weeks: [], base: null, compliance: null, runs: [], runScope: 'plan', error: '',
                weather: null,    // погода к открытому плану (#72)
                // Правка плана (#60): черновик недель, загруженный файл, форма гонки.
                // draftToken меняется, когда черновик подменяют целиком (см. coachCollect).
                // draftClean — черновик сразу после открытия редактора, для coachDirty.
                editing: false, draft: null, draftToken: 0, draftClean: null, importInfo: null,
                raceForm: null,
                // План неделей на телефоне (#62): показанная неделя (null — текущая),
                // для какого плана она выбрана, и открытый в листе день.
                weekIdx: null, weekPlanId: null, dayEdit: null,
                // Таблица (#94): раскрыты ли прошедшие недели и для какого плана
                pastOpen: false, pastPlanId: null,
                // Нагрузка (#66): открытого спортсмена и отметки списка
                // {sub: {at, data, promise}}, см. coachCachedLoad.
                load: null, loadError: false, loads: {} };
let coachChart = null;
// Отметки нагрузки в списке живут столько, потом перечитываются (#66).
const COACH_LOAD_TTL_MS = 5 * 60 * 1000;

function coachUrl(tail) {
  return `${API_URL}coach/athletes/${encodeURIComponent(COACH.athlete.sub)}/${tail}`;
}

// GET данных открытого спортсмена. 403 значит, что он снял тренера, пока
// экран был открыт: возвращаемся к списку, ошибка помечается accessLost.
async function coachGet(tail) {
  const res = await fetch(coachUrl(tail), { headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (res.status === 403) throw coachAccessLost();
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// Запросы идут пачкой, и 403 приходит на каждый — сообщаем один раз.
function coachAccessLost() {
  if (COACH.athlete) {
    closeCoachAthlete();
    alert('Спортсмен закрыл доступ к своим данным.');
  }
  const err = new Error('forbidden');
  err.accessLost = true;
  return err;
}

const COACH_STALE_TEXT = 'Спортсмен успел изменить план, пока вы его правили. ' +
  'Загружена свежая версия, ваша правка не сохранена.';
const COACH_STALE_LOST_TEXT = 'Спортсмен успел изменить план, а загрузить свежую версию не удалось. ' +
  'Ваша правка не сохранена — обновите экран и внесите её заново.';
const COACH_EDIT_OFF_TEXT = 'Спортсмен выключил вам правку своих планов — остался только просмотр.';

// Запись в план спортсмена (#60). Отказы разные: спортсмен снял тренера
// (403 forbidden, как и при чтении), выключил правку (403 edit_not_allowed)
// или успел изменить план сам (409).
async function coachPost(tail, body) {
  const res = await fetch(coachUrl(tail), {
    method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (res.status === 403) {
    const data = await res.json().catch(() => ({}));
    throw data.error === 'edit_not_allowed' ? coachEditRevoked() : coachAccessLost();
  }
  if (res.status === 409) throw Object.assign(new Error(COACH_STALE_TEXT), { code: 'plan_stale' });
  if (!res.ok) throw await apiError(res);
  return res.json();
}

function coachEditRevoked() {
  let kept = false;
  if (COACH.athlete) {
    COACH.athlete.can_edit = false;
    coachCloseRaceForm();
    // Как и при сверке разрешения (coachSyncCanEdit): набранное не выбрасываем.
    kept = COACH.editing && coachDirty();
    if (!kept) coachStopEdit();
    renderCoachAthlete();
  }
  return Object.assign(new Error(COACH_EDIT_OFF_TEXT +
                                 (kept ? ' Несохранённые правки пока на экране, «Отмена» их уберёт.' : '')),
                       { editRevoked: true });
}

function coachFlash(text, ok) {
  flashMsg(document.getElementById('coach-plan-msg'), text, ok, ok ? 5000 : 8000);
}

// Сообщение после записи. Спортсмену о правке пишет сервер — в общий диалог.
function coachSaved(notified, text = '✓ Сохранено') {
  coachFlash(notified === false
    ? `${text}. Сообщение спортсмену не отправилось — напишите ему в диалоге.`
    : `${text}. Спортсмен увидит сообщение в диалоге.`, true);
  chatPull('coach');
}

// Ошибка записи, которую не обработал вызывающий. Потеря доступа уже показана.
function coachWriteFailed(e, flash) {
  if (e.accessLost) return;
  if (e.editRevoked) { alert(e.message); return; }
  flash('⚠ ' + e.message, false);
}

function coachCanEdit() { return !!(COACH.athlete && COACH.athlete.can_edit === true); }
// Править недели открытого плана можно, если разрешено и известна его версия.
function coachPlanEditable() { return coachCanEdit() && !!coachPlan() && !!COACH.base; }

// Разрешение правки могло измениться, пока экран спортсмена открыт: свежий
// список спортсменов приходит и со счётчиком непрочитанных (#60).
function coachSyncCanEdit(athletes) {
  const open = COACH.athlete;
  const fresh = open && athletes.find(a => a.sub === open.sub);
  if (!fresh || fresh.can_edit === open.can_edit) return;
  open.can_edit = fresh.can_edit;
  if (!coachCanEdit()) coachDayReadOnly(COACH_EDIT_OFF_TEXT);
  if (!coachCanEdit() && (COACH.editing || COACH.raceForm)) {
    coachCloseRaceForm();
    // Набранное молча не выбрасываем: сохранить его уже нельзя, но можно
    // скопировать или переслать спортсмену в диалоге.
    const kept = COACH.editing && coachDirty();
    if (!kept) coachStopEdit();
    coachFlash(COACH_EDIT_OFF_TEXT +
               (kept ? ' Несохранённые правки пока на экране, «Отмена» их уберёт.' : ''), false);
  }
  renderCoachAthlete();
}
function coachPlan() { return COACH.plans.find(p => p.id === COACH.planId) || null; }
function coachEnc(id) { return encodeURIComponent(id); }

// ── Правка недель (#60) ──

function coachSetDraft(weeks) {
  COACH.draft = weeks.map(w => ({ ...w }));
  COACH.draftToken += 1;
}

// Поля редактора → черновик. Только если на экране редактор именно этого
// черновика: после перечитывания плана старые поля не должны затереть свежие.
function coachCollect() {
  const body = document.getElementById('coach-plan-body');
  if (COACH.editing && COACH.draft && body.dataset.draft === String(COACH.draftToken))
    collectPlanEditsFrom(body, COACH.draft);
}

function coachDirty() {
  if (!COACH.editing) return false;
  coachCollect();
  return !!COACH.importInfo || JSON.stringify(COACH.draft) !== COACH.draftClean;
}

function coachConfirmDiscard() {
  return !coachDirty() || confirm('Несохранённые правки плана пропадут. Продолжить?');
}

function coachStartEdit() {
  if (!coachCanEdit() || !coachPlan() || !COACH.base) return;
  COACH.editing = true;
  COACH.importInfo = null;
  coachSetDraft(COACH.weeks);
  renderCoachAthlete();
  // Точка отсчёта — то, что редактор собрал из своих полей: он дописывает
  // недостающие дни и тип, и сравнение с COACH.weeks видело бы «правку»
  // в нетронутом плане.
  coachCollect();
  COACH.draftClean = JSON.stringify(COACH.draft);
}

function coachStopEdit() {
  Object.assign(COACH, { editing: false, draft: null, draftClean: null, importInfo: null });
  document.getElementById('coach-change-note').value = '';
  coachHideImportBar();
}

function coachToggleEdit() {
  if (!COACH.editing) { coachStartEdit(); return; }
  if (!coachConfirmDiscard()) return;
  coachStopEdit();
  renderCoachAthlete();
}

function coachAddWeek() {
  coachCollect();
  COACH.draft.push(newPlanWeek(COACH.draft.length + 1));
  COACH.draftToken += 1;          // строки на экране уже не соответствуют черновику
  renderCoachPlanTable();
}

function coachDeleteWeek(i) {
  coachCollect();
  COACH.draft.splice(i, 1);
  COACH.draft.forEach((r, idx) => { r.w = idx + 1; });
  COACH.draftToken += 1;
  renderCoachPlanTable();
}

function coachDraftWeeks() {
  coachCollect();
  return COACH.draft.map((r, i) => ({ ...r, w: i + 1 }));
}

function coachChangeNote() {
  const note = document.getElementById('coach-change-note').value.trim();
  return note || (COACH.importInfo ? `Загружен из файла ${COACH.importInfo.fileName}` : '');
}

async function coachSavePlan() {
  const plan = coachPlan();
  if (!COACH.editing || !plan || !COACH.base) return;
  // Без правок не пишем: пустая версия сделала бы устаревшими открытые
  // правки спортсмена и ИИ, а спортсмен получил бы «Тренер изменил план».
  if (!coachDirty()) {
    // Комментарий без правок — это сообщение, а не версия плана: не стираем его.
    if (document.getElementById('coach-change-note').value.trim()) {
      coachFlash('В неделях ничего не изменилось — комментарий напишите спортсмену в диалоге', false);
      return;
    }
    coachStopEdit();
    renderCoachAthlete();
    coachFlash('Изменений нет — сохранять нечего', true);
    return;
  }
  const athlete = COACH.athlete, planId = plan.id;
  const btn = document.getElementById('coach-plan-save-btn');
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = 'Сохранение…';
  try {
    const saved = await coachPost(`plans/${coachEnc(planId)}/weeks`, {
      weeks: coachDraftWeeks(), base_version: COACH.base.version, change_reason: coachChangeNote(),
    });
    if (COACH.athlete !== athlete) return;
    await selectCoachPlan(planId);      // свежие недели, факт и версия
    coachSaved(saved.notified);
  } catch (e) {
    if (e.code === 'plan_stale') { await coachStale(athlete, planId); return; }
    coachWriteFailed(e, coachFlash);
  } finally {
    btn.disabled = false; btn.textContent = label;
  }
}

// 409: план изменился. Правка недель продолжается уже поверх свежих;
// предпросмотр файла закрывается, как у спортсмена (#51).
async function coachStale(athlete, planId) {
  const importing = !!COACH.importInfo;
  const note = document.getElementById('coach-change-note').value;
  await selectCoachPlan(planId);
  if (COACH.athlete !== athlete || COACH.planId !== planId) return;
  if (!COACH.base) {
    // Свежий план не загрузился — о «загруженной свежей версии» не говорим.
    alert(COACH_STALE_LOST_TEXT + PLAN_STALE_HELP);
    return;
  }
  if (!importing) {
    coachStartEdit();
    document.getElementById('coach-change-note').value = note;
  }
  alert(COACH_STALE_TEXT + (importing
    ? ' Если план всё ещё нужно заменить, загрузите файл ещё раз.' : ' Внесите её заново.') + PLAN_STALE_HELP);
}

// ── Неделя и правка дня на телефоне (#62): как у спортсмена (#48) ──

function coachWeekStep(delta) {
  COACH.weekIdx = (COACH.weekIdx ?? COACH.compliance?.current_week ?? 0) + delta;
  renderCoachPlanWeek();
}
function coachWeekToday() { COACH.weekIdx = null; renderCoachPlanWeek(); }

function coachDayMsg(text, isError = false) { dayNote(text, isError, 'coach-day-msg'); }

function coachOpenDay(idx, field) {
  const r = COACH.weeks[idx];
  if (!r || COACH.editing || !coachPlanEditable()) return;
  COACH.dayEdit = { athlete: COACH.athlete, planId: COACH.planId, idx, field,
                    was: r[field] || '', readOnly: false };
  document.getElementById('coach-day-title').textContent = coachDayTitle(idx, field);
  document.getElementById('coach-day-text').value = COACH.dayEdit.was;
  document.getElementById('coach-day-note').value = '';
  const btn = document.getElementById('coach-day-save');
  btn.disabled = false; btn.textContent = 'Сохранить';
  coachDaySheetMode(false);
  document.getElementById('coach-day-wx').innerHTML = wxDetailHtml(coachDayWeather(idx, field));
  coachDayMsg('');
  document.getElementById('coach-day-sheet').classList.add('active');
}

// Прогноз на день плана спортсмена (#72); у плана без дат его нет.
function coachDayWeather(idx, field) {
  const c = COACH.compliance;
  return c && c.dated ? dayWeather(c.weeks, COACH.weather, idx, field) : null;
}

// Лист дня у тренера — правка или только просмотр.
function coachDaySheetMode(view) {
  document.getElementById('coach-day-text').readOnly = view;
  ['coach-day-note-row', 'coach-day-hint', 'coach-day-save'].forEach(id => {
    document.getElementById(id).style.display = view ? 'none' : '';
  });
}

// Заголовок листа дня у тренера — с датой, если план датирован (#94).
function coachDayTitle(idx, field) {
  const c = COACH.compliance;
  return daySheetTitle(c && c.dated ? c.weeks : null, idx, field, COACH.weeks[idx].w ?? idx + 1);
}

// Тренер без права правки открывает день только для чтения: ради погоды
// (#72) и, на широком экране, чтобы прочитать день целиком (#94) — поэтому
// и без прогноза. Сохранить из такого листа нечего.
function coachViewDay(idx, field) {
  const r = COACH.weeks[idx];
  if (!r) return;
  COACH.dayEdit = { athlete: COACH.athlete, planId: COACH.planId, idx, field,
                    was: r[field] || '', readOnly: true };
  document.getElementById('coach-day-title').textContent = coachDayTitle(idx, field);
  document.getElementById('coach-day-text').value = COACH.dayEdit.was;
  coachDaySheetMode(true);
  document.getElementById('coach-day-wx').innerHTML = wxDetailHtml(coachDayWeather(idx, field));
  coachDayMsg('');
  document.getElementById('coach-day-sheet').classList.add('active');
}

function coachCloseDay(event) {
  if (event && event.target !== document.getElementById('coach-day-sheet')) return;
  document.getElementById('coach-day-sheet').classList.remove('active');
  COACH.dayEdit = null;
}

// Правку выключили, пока лист открыт. Набранное не выбрасываем — его можно
// скопировать в диалог, — но сохранить уже нельзя.
function coachDayReadOnly(text) {
  if (!COACH.dayEdit) return;
  COACH.dayEdit.readOnly = true;
  document.getElementById('coach-day-save').disabled = true;
  coachDayMsg(text, true);
}

async function coachSaveDay() {
  const edit = COACH.dayEdit;
  if (!edit || edit.readOnly) return;
  // Иначе сохранение открытого конструктора записало бы план без этой правки.
  if (COACH.editing) { coachDayMsg('Сначала сохраните или отмените правку плана', true); return; }
  const row = COACH.athlete === edit.athlete && COACH.planId === edit.planId && COACH.base
    ? COACH.weeks[edit.idx] : null;
  if (!row) { coachCloseDay(); return; }
  const text = document.getElementById('coach-day-text').value.trim();
  const note = document.getElementById('coach-day-note').value.trim();
  // Без правок не пишем, как и coachSavePlan: пустая версия сделала бы
  // устаревшими открытые правки спортсмена и ИИ.
  if (text === edit.was.trim()) {
    if (note) { coachDayMsg('День не изменился — комментарий напишите спортсмену в диалоге', true); return; }
    coachCloseDay();
    return;
  }
  const btn = document.getElementById('coach-day-save');
  btn.disabled = true; btn.textContent = 'Сохранение…';
  const reason = `Правка дня: неделя ${row.w ?? edit.idx + 1}, ${Object.fromEntries(PLAN_DAYS)[edit.field]}` +
                 (note ? ` — ${note}` : '');
  try {
    // Недели той версии, что видел тренер, с одной изменённой ячейкой. Версию
    // сверит сервер (#51): правку спортсмена или ИИ молча не затрём.
    const weeks = COACH.weeks.map((w, i) => i === edit.idx ? { ...w, [edit.field]: text } : w);
    const saved = await coachPost(`plans/${coachEnc(edit.planId)}/weeks`, {
      weeks, base_version: COACH.base.version, change_reason: reason,
    });
    if (COACH.dayEdit === edit) coachCloseDay();
    if (COACH.athlete !== edit.athlete) return;
    await selectCoachPlan(edit.planId);    // свежие недели, факт и версия
    coachSaved(saved.notified);
  } catch (e) {
    if (e.code === 'plan_stale') { await coachDayStale(edit); return; }
    if (e.editRevoked) { coachDayReadOnly(e.message); return; }
    if (e.accessLost) return;              // экран спортсмена закрыт вместе с листом
    if (COACH.dayEdit === edit) coachDayMsg('Не удалось сохранить: ' + e.message, true);
  } finally {
    if (COACH.dayEdit === edit) { btn.disabled = edit.readOnly; btn.textContent = 'Сохранить'; }
  }
}

// 409: план изменился. Перечитываем и показываем, что теперь стоит в этом
// дне; повторное «Сохранить» пишет уже поверх свежей версии.
async function coachDayStale(edit) {
  await selectCoachPlan(edit.planId);
  if (COACH.dayEdit !== edit) return;      // лист закрыли, пока шёл запрос
  const row = COACH.athlete === edit.athlete && COACH.planId === edit.planId && COACH.base
    ? COACH.weeks[edit.idx] : null;
  if (!row) { coachCloseDay(); alert((COACH.base ? COACH_STALE_TEXT : COACH_STALE_LOST_TEXT) + PLAN_STALE_HELP); return; }
  edit.was = row[edit.field] || '';
  coachDayMsg(`План изменился: сейчас здесь «${edit.was || 'пусто'}». Сохраните ещё раз, чтобы заменить.` + PLAN_STALE_HELP, true);
}

// ── Новый план и карточка гонки (#60) ──

function coachRaceFlash(text, ok) {
  flashMsg(document.getElementById('coach-race-msg'), text, ok, 5000);
}

function coachOpenRaceForm(mode) {
  if (!coachCanEdit()) return;
  const plan = mode === 'edit' ? coachPlan() : null;
  if (mode === 'edit' && !plan) return;
  if (mode === 'create' && !coachConfirmDiscard()) return;
  if (mode === 'create' && COACH.editing) { coachStopEdit(); renderCoachAthlete(); }
  COACH.raceForm = mode;
  fillRaceFields('cp', plan);
  document.getElementById('coach-race-title').textContent =
    mode === 'create' ? 'Новый план для спортсмена' : 'Цель и даты плана';
  document.getElementById('coach-race-save').textContent = mode === 'create' ? 'Создать план' : 'Сохранить';
  document.getElementById('coach-race-hint').style.display = mode === 'create' ? '' : 'none';
  document.getElementById('coach-race-form').style.display = '';
  if (mode === 'create') document.getElementById('cp-race-name').focus();
}

function coachCloseRaceForm() {
  COACH.raceForm = null;
  document.getElementById('coach-race-form').style.display = 'none';
}

function coachToggleRaceForm() {
  if (COACH.raceForm === 'edit') coachCloseRaceForm();
  else coachOpenRaceForm('edit');
}

function coachNewPlan() { coachOpenRaceForm('create'); }

function coachCreatedText(planId) {
  return COACH.activePlanId === planId
    ? '✓ План создан и стал у спортсмена активным'
    : '✓ План создан. Сделать его активным может только спортсмен';
}

// План уже создан: сбой перечитывания — не повод думать, что создать не
// вышло (иначе повтор дал бы второй такой же план). false — список не обновился.
async function coachAfterCreate(res) {
  try {
    await coachReloadPlans(res.plan.id);
  } catch (e) {
    if (!e.accessLost) coachFlash('✓ План создан, но список планов не обновился — откройте спортсмена заново', true);
    return false;
  }
  coachSaved(res.notified, coachCreatedText(res.plan.id));
  return true;
}

// Перечитывает список планов спортсмена и открывает selectId.
async function coachReloadPlans(selectId) {
  const athlete = COACH.athlete;
  const index = await coachGet('plans');
  if (COACH.athlete !== athlete) return;
  COACH.plans = (index.plans || []).filter(p => !p.archived);
  COACH.activePlanId = index.active_plan_id || null;
  await selectCoachPlan(selectId);
}

async function coachSaveRace() {
  const mode = COACH.raceForm;
  if (!mode) return;
  const body = readRaceFields('cp');
  if (mode === 'create' && !body.race_name) { coachRaceFlash('⚠ Введите название гонки', false); return; }
  const athlete = COACH.athlete;
  const btn = document.getElementById('coach-race-save');
  btn.disabled = true;
  try {
    if (mode === 'create') {
      const res = await coachPost('plans', body);
      if (COACH.athlete !== athlete) return;
      coachCloseRaceForm();
      if (await coachAfterCreate(res)) coachStartEdit();   // недель нет — сразу конструктор
      return;
    }
    const planId = COACH.planId;
    const res = await coachPost(`plans/${coachEnc(planId)}/meta`, body);
    if (COACH.athlete !== athlete) return;
    if (res.changed === false) {         // сервер ничего не записал и спортсмену не писал
      coachCloseRaceForm();
      coachFlash('Без изменений', true);
      return;
    }
    COACH.plans = COACH.plans.map(p => p.id === res.plan.id ? res.plan : p);
    coachCloseRaceForm();
    renderCoachHeader();
    coachSaved(res.notified);
    // «Старт плана» двигает недели по датам — факт пересчитывается. Недели и
    // открытый черновик не трогаем.
    const compliance = await coachGet(`plans/${coachEnc(planId)}/compliance`);
    if (COACH.athlete !== athlete || COACH.planId !== planId) return;
    COACH.compliance = compliance;
    coachLoadWeather(athlete, planId);   // и тренировки по датам в советах (#72)
    renderCoachAthlete();
  } catch (e) {
    if (e.editRevoked) coachCloseRaceForm();
    coachWriteFailed(e, coachRaceFlash);
  } finally {
    btn.disabled = false;
  }
}

// ── Загрузка плана из файла (#60): тот же разбор, что у спортсмена (#28) ──

function coachImportBar({ fileName, count, warnings, errors }) {
  const bar = document.getElementById('coach-import-bar');
  const warnEl = document.getElementById('coach-import-warnings');
  bar.style.display = '';
  bar.classList.toggle('error', !!errors);
  document.getElementById('coach-import-close').style.display = errors ? '' : 'none';
  if (errors) {
    document.getElementById('coach-import-summary').textContent = `⚠ Не удалось загрузить «${fileName}»`;
    warnEl.style.display = '';
    warnEl.innerHTML = errors.map(escapeHtml).join('<br>');
    return;
  }
  document.getElementById('coach-import-summary').textContent =
    `✓ Загружено недель: ${count} из «${fileName}». Проверьте и сохраните в план или создайте новый.`;
  warnEl.style.display = warnings.length ? '' : 'none';
  warnEl.innerHTML = warnings.map(w => '⚠ ' + escapeHtml(w)).join('<br>');
}

function coachHideImportBar() {
  const bar = document.getElementById('coach-import-bar');
  bar.style.display = 'none';
  bar.classList.remove('error');
}

function coachImportFile(file) {
  const input = document.getElementById('coach-import-file');
  if (input) input.value = '';
  if (!file || !coachCanEdit() || !coachConfirmDiscard()) return;
  const athlete = COACH.athlete;
  readPlanFile(file, res => {
    if (COACH.athlete !== athlete) return;
    if (res.errors && res.errors.length) { coachImportBar({ fileName: file.name, errors: res.errors }); return; }
    coachCloseRaceForm();
    COACH.editing = true;
    COACH.importInfo = { fileName: file.name, race: res.race || null };
    coachSetDraft(res.weeks);
    renderCoachAthlete();
    coachImportBar({ fileName: file.name, count: res.weeks.length, warnings: res.warnings || [] });
  });
}

async function coachSaveAsNewPlan() {
  if (!COACH.editing || !COACH.importInfo) return;
  const athlete = COACH.athlete;
  const race = COACH.importInfo.race || {};
  const btn = document.getElementById('coach-save-new-btn');
  btn.disabled = true;
  try {
    const res = await coachPost('plans', {
      race_name: String(race.race_name || '').trim() || 'План от тренера',
      race_date: race.race_date || '', target_time: race.target_time || '',
      plan_start: race.plan_start || '',
      weeks: coachDraftWeeks(), change_reason: coachChangeNote(),
    });
    if (COACH.athlete !== athlete) return;
    // План уже создан: закрываем предпросмотр до перечитывания, иначе при его
    // сбое повторное «Создать новый план» дало бы второй такой же план.
    coachStopEdit();
    renderCoachAthlete();
    await coachAfterCreate(res);
  } catch (e) {
    coachWriteFailed(e, coachFlash);
  } finally {
    btn.disabled = false;
  }
}

function coachShowHistory() {
  const plan = coachPlan();
  if (!plan) return;
  showPlanHistory(coachUrl(`plans/${coachEnc(plan.id)}/history`), `История плана «${planLabel(plan)}»`);
}

async function loadCoachAthletes() {
  const el = document.getElementById('coach-athletes-list');
  el.innerHTML = '<div class="empty">Загрузка…</div>';
  try {
    const res = await fetch(API_URL + 'coach/athletes', { headers: authHeaders() });
    if (res.status === 401) { handleAuthError(); return; }
    if (res.status === 403) { el.innerHTML = '<div class="empty">Вы не назначены тренером</div>'; return; }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    COACH.athletes = (await res.json()).athletes || [];
    coachSyncCanEdit(COACH.athletes);
    el.innerHTML = COACH.athletes.length
      // В onclick идёт индекс, а не sub: так в разметку не попадает чужая строка.
      ? COACH.athletes.map((a, i) => `<div class="run-item" onclick="openCoachAthlete(${i})" style="cursor:pointer">
          <div class="run-info"><div class="run-title">${escapeHtml(a.name)} ${a.unread ? `<span class="nav-badge" title="Непрочитанные сообщения">${Number(a.unread)}</span>` : ''}<span class="coach-load-badges" id="coach-load-${i}"></span></div></div>
          <span class="btn-sm" style="flex-shrink:0">Открыть →</span>
        </div>`).join('')
      : '<div class="empty">Пока никто не выбрал вас тренером. Спортсмен делает это в своём Профиле.</div>';
  } catch (e) {
    el.innerHTML = '<div class="empty">Ошибка загрузки</div>';
    return;
  }
  coachLoadBadges();
}

// Отметки нагрузки за 7 дней (#66). Список показывается сразу, отметки
// догружаются по одной: ждать N запросов перед показом списка незачем.
function coachLoadBadges() {
  COACH.athletes.forEach((athlete, i) => {
    coachCachedLoad(athlete.sub)
      .then(data => coachShowLoadBadge(i, athlete, data))
      .catch(() => {});      // нет отметки — список от этого не ломается
  });
}

// Нагрузка спортсмена из COACH.loads, пока свежая, иначе — новый запрос.
// Промис кладётся в кэш сразу: список, открытый повторно, пока запрос в пути,
// ждёт его же. Упавший запрос из кэша убирается — следующий спросит заново.
function coachCachedLoad(sub) {
  const cached = COACH.loads[sub];
  if (cached && Date.now() - cached.at < COACH_LOAD_TTL_MS) return cached.promise;
  const entry = { at: Date.now(), data: null };
  entry.promise = coachFetchLoad(sub).then(data => {
    Object.assign(entry, { at: Date.now(), data });
    return data;
  }, e => {
    if (COACH.loads[sub] === entry) COACH.loads[sub] = null;
    throw e;
  });
  COACH.loads[sub] = entry;
  return entry.promise;
}

// Нагрузка спортсмена из списка: без coachGet, потому что спортсмен ещё не
// открыт, и без закрытия экрана при 403 — пропадёт только отметка.
async function coachFetchLoad(sub) {
  const res = await fetch(`${API_URL}coach/athletes/${encodeURIComponent(sub)}/load`, { headers: authHeaders() });
  if (res.status === 401) { handleAuthError(); throw new Error('Unauthorized'); }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function coachShowLoadBadge(i, athlete, data) {
  const el = document.getElementById(`coach-load-${i}`);
  if (el && COACH.athletes[i] === athlete) el.innerHTML = coachLoadBadgeHtml(data);
}

function coachLoadBadgeHtml(load) {
  const period = load && load.rolling;
  const key = loadMainAxis(period);
  if (!key) return '';
  const cost = period.cost;
  const costBand = cost && (cost.band === 'higher' || cost.band === 'lower') ? cost.band : null;
  const costPct = costBand ? `цена ${cost.dev_pct > 0 ? '+' : ''}${Number(cost.dev_pct)} %` : '';
  return loadVerdictHtml(period[key])
    + (costBand ? `<span class="load-pill cost-${costBand}">${costPct}</span>` : '');
}

// Что показывать на вкладке: спортсмену — диалог с тренером, тренеру — список
// или открытого спортсмена. Пользователь может быть и тем и другим сразу.
function syncCoachTab() {
  const viewing = !!COACH.athlete;
  document.getElementById('mychat-card').style.display = (myCoach && !viewing) ? '' : 'none';
  if (myCoach) document.getElementById('mychat-title').textContent = `Диалог с тренером — ${myCoach.name}`;
  document.getElementById('coach-list-card').style.display = (currentIsCoach && !viewing) ? '' : 'none';
  document.getElementById('coach-athlete-view').style.display = viewing ? '' : 'none';
}

function openCoachTab() {
  syncCoachTab();
  if (COACH.athlete) {
    renderCoachAthlete();     // график в скрытой вкладке не имел размера
    chatPull('coach');
    refreshCoachBadge();      // заодно сверит разрешение правки (#60)
    return;
  }
  if (currentIsCoach) loadCoachAthletes();
  if (myCoach) chatOpen('my');
}

async function openCoachAthlete(index) {
  const athlete = COACH.athletes[index];
  if (!athlete) return;
  coachStopEdit();
  coachCloseRaceForm();
  coachFlash('');
  const cachedLoad = COACH.loads[athlete.sub];
  Object.assign(COACH, { athlete, plans: [], activePlanId: null, planId: null, weeks: [],
                         base: null, compliance: null, runs: [], runScope: 'plan',
                         weekIdx: null, weekPlanId: null, pastOpen: false, pastPlanId: null,
                         error: 'Загрузка…',
                         load: cachedLoad ? cachedLoad.data : null, loadError: false });
  chatClose('my');
  syncCoachTab();
  document.getElementById('coach-athlete-name').textContent = athlete.name;
  renderCoachAthlete();
  chatOpen('coach');
  coachLoadOpen(athlete);     // #66: от плана не зависит — грузится отдельно
  try {
    const [index_, runs_] = await Promise.all([coachGet('plans'), coachGet('runs')]);
    if (COACH.athlete !== athlete) return;          // успели открыть другого
    COACH.plans = (index_.plans || []).filter(p => !p.archived);
    COACH.activePlanId = index_.active_plan_id || null;
    COACH.runs = (Array.isArray(runs_) ? runs_ : [])
      .sort((a, b) => String(b.date).localeCompare(String(a.date)));
    const active = COACH.plans.find(p => p.id === index_.active_plan_id) || COACH.plans[0];
    if (active) { await selectCoachPlan(active.id); return; }
    COACH.error = '';
  } catch (e) {
    if (e.accessLost) return;
    COACH.error = '⚠ Не удалось загрузить данные спортсмена';
  }
  renderCoachAthlete();
}

async function selectCoachPlan(planId) {
  const athlete = COACH.athlete;
  coachStopEdit();
  if (COACH.raceForm === 'edit') coachCloseRaceForm();
  Object.assign(COACH, { planId, weeks: [], base: null, compliance: null, weather: null,
                         error: 'Загрузка…' });
  renderCoachAthlete();
  try {
    const [state, compliance] = await Promise.all([
      coachGet(`plans/${coachEnc(planId)}/weeks?meta=1`),
      coachGet(`plans/${coachEnc(planId)}/compliance`),
    ]);
    // Пока грузилось, могли открыть другого спортсмена или другой план.
    if (COACH.athlete !== athlete || COACH.planId !== planId) return;
    // Бэкенд до #60 отдаёт голый массив: версии нет — правка недоступна.
    const bare = Array.isArray(state);
    COACH.weeks = bare ? state : (state.weeks || []);
    COACH.base = bare ? null : { plan_id: state.plan_id, version: state.version };
    COACH.compliance = compliance;
    COACH.error = '';
    coachLoadWeather(athlete, planId);
  } catch (e) {
    if (e.accessLost) return;
    COACH.error = '⚠ Не удалось загрузить план';
  }
  renderCoachAthlete();
}

// Погода к плану спортсмена (#72) — отдельным запросом: её сбой план не ломает.
async function coachLoadWeather(athlete, planId) {
  let weather = null;
  try {
    weather = await coachGet(`plans/${coachEnc(planId)}/weather`);
  } catch (e) {}
  if (COACH.athlete !== athlete || COACH.planId !== planId) return;
  COACH.weather = weather;
  renderCoachAthlete();
}

// Выбор плана в списке: несохранённую правку молча не бросаем.
function coachPickPlan(planId) {
  if (planId === COACH.planId) return;
  if (!coachConfirmDiscard()) { renderCoachHeader(); return; }
  selectCoachPlan(planId);
}

// Нагрузка открытого спортсмена (#66): из списка показана сразу, здесь — свежая.
async function coachLoadOpen(athlete) {
  try {
    const data = await coachGet('load');
    if (COACH.athlete !== athlete) return;              // успели открыть другого
    COACH.load = data;
    COACH.loads[athlete.sub] = { at: Date.now(), data, promise: Promise.resolve(data) };
  } catch (e) {
    if (e.accessLost || COACH.athlete !== athlete) return;
    COACH.loadError = !COACH.load;
  }
  renderCoachHeader();
  renderLoadCard('coach');
}

function closeCoachAthlete() {
  chatClose('coach');
  coachStopEdit();
  coachCloseRaceForm();
  coachCloseDay();
  COACH.athlete = null;
  COACH.load = null;
  destroyLoadChart('coach');
  if (coachChart) { coachChart.destroy(); coachChart = null; }
  openCoachTab();
}

// «← Спортсмены»: в отличие от потери доступа, уход — решение тренера.
function leaveCoachAthlete() {
  if (coachConfirmDiscard()) closeCoachAthlete();
}

function setCoachRunScope(scope) {
  COACH.runScope = scope;
  renderCoachRunLog();
}

// «нагрузка 7 дней: в норме ×1,12» — для сводки над планом (#66).
function coachLoadSummary() {
  const period = COACH.load && COACH.load.rolling;
  const key = loadMainAxis(period);
  const axis = key && period[key];
  if (!axis || !LOAD_BAND_LABELS[axis.band]) return '';
  return `нагрузка 7 дней: ${LOAD_BAND_LABELS[axis.band]} ${loadRatioText(axis.ratio)}`;
}

function coachSummaryText() {
  if (COACH.error) return COACH.error;
  const loadPart = coachLoadSummary();
  const plan = COACH.plans.find(p => p.id === COACH.planId);
  if (!plan) {
    const head = COACH.plans.length ? '' : 'У спортсмена пока нет плана.';
    return [head, loadPart].filter(Boolean).join(' · ');
  }
  const parts = [];
  if (plan.race_date) parts.push(`старт ${plan.race_date}`);
  if (plan.target_time) parts.push(`цель ${plan.target_time}`);
  const c = COACH.compliance;
  if (c && c.weeks.length) {
    parts.push(`неделя ${c.current_week + 1} из ${c.weeks.length}`);
    if (c.dated) {
      // Только завершённые недели: в текущей и будущих «нет пробежки» ещё не пропуск.
      const done = c.weeks.slice(0, c.current_week);
      const km = c.weeks.slice(0, c.current_week + 1).reduce((s, w) => s + w.actual_km, 0);
      parts.push(`набегано ${km1(km)} км`);
      const missed = done.reduce((s, w) => s + w.missed, 0);
      if (done.length) parts.push(`пропущено тренировок: ${missed}`);
    } else {
      parts.push('у плана нет дат — сравнение с фактом недоступно');
    }
  }
  if (loadPart) parts.push(loadPart);
  return parts.join(' · ');
}

function renderCoachAthlete() {
  if (!COACH.athlete) return;
  renderCoachHeader();
  renderCoachPlanTable();
  renderCoachPlanWeek();
  renderCoachChart();
  renderLoadCard('coach');
  renderCoachRunLog();
}

// Выбор плана, сводка и кнопки правки (#60). Кнопки записи — только если
// спортсмен разрешил правку; конструктор, как и у самого спортсмена, — на
// десктопе, на телефоне правится один день (#62).
function renderCoachHeader() {
  const sel = document.getElementById('coach-plan-select');
  sel.innerHTML = COACH.plans.map(p =>
    `<option value="${escapeHtml(p.id)}"${p.id === COACH.planId ? ' selected' : ''}>${escapeHtml(planLabel(p))}${p.id === COACH.activePlanId && COACH.plans.length > 1 ? ' · активный' : ''}</option>`).join('');
  sel.style.display = COACH.plans.length > 1 ? '' : 'none';
  document.getElementById('coach-summary').textContent = coachSummaryText();

  const canEdit = coachCanEdit();
  const hasPlan = !!coachPlan();
  const editable = coachPlanEditable();
  const show = (id, on) => { document.getElementById(id).style.display = on ? '' : 'none'; };
  show('coach-new-plan-btn', canEdit && !COACH.editing);
  show('coach-import-btn', canEdit && !COACH.editing);
  show('coach-race-btn', canEdit && hasPlan);
  show('coach-edit-btn', editable);
  show('coach-history-btn', hasPlan);
  document.getElementById('coach-edit-btn').textContent = COACH.editing ? '✕ Отмена' : 'Изменить недели';
  // Бэкенд до #60 поля can_edit не знает — тогда и отказа не показываем.
  show('coach-edit-note', COACH.athlete.can_edit === false);
  show('coach-save-bar', COACH.editing);
  show('coach-plan-save-btn', COACH.editing && editable);
  show('coach-save-new-btn', COACH.editing && !!COACH.importInfo && canEdit);
  document.getElementById('coach-plan-save-btn').textContent =
    COACH.importInfo ? 'Сохранить в этот план' : 'Сохранить изменения';
}

function coachEmptyPlanHtml() {
  const canEdit = coachCanEdit();
  const plan = coachPlan();
  const text = plan || COACH.error ? 'План пуст' : 'У спортсмена пока нет плана';
  const action = !canEdit || COACH.error ? ''
    : plan ? (COACH.base ? '<button class="btn-primary desktop-only" onclick="coachStartEdit()">Заполнить план</button>' : '')
    : '<button class="btn-primary desktop-only" onclick="coachNewPlan()">Создать план</button>';
  return `<tr><td colspan="${PLAN_COLSPAN}" style="text-align:center;padding:2rem">
      <div class="empty" style="padding:0${action ? ' 0 12px' : ''}">${text}</div>${action}</td></tr>`;
}

// Таблица плана — тем же кодом, что и своя: просмотр с план/фактом или
// конструктор (#60).
function renderCoachPlanTable() {
  const body = document.getElementById('coach-plan-body');
  const legend = document.getElementById('coach-plan-legend');
  const editing = !!(COACH.editing && COACH.draft);
  document.getElementById('coach-plan-head').innerHTML = planHeadHtml(editing);
  legend.innerHTML = !editing && COACH.weeks.length ? planLegendHtml(COACH.weather) : '';
  if (editing) {
    coachCollect();               // перерисовка не должна терять набранное
    body.innerHTML = planEditRowsHtml(COACH.draft, { onDelete: 'coachDeleteWeek', onAdd: 'coachAddWeek' });
    body.dataset.draft = String(COACH.draftToken);
    setGarminNote('coach-plan-garmin', []);
    return;
  }
  body.dataset.draft = '';
  const c = COACH.compliance;
  const dated = !!(c && c.dated);
  // Прошедшие недели свёрнуты (#94); раскрытие помнится до смены плана
  if (COACH.pastPlanId !== COACH.planId) { COACH.pastOpen = false; COACH.pastPlanId = COACH.planId; }
  // День по нажатию (#94): с правом правки — правка, без — просмотр
  body.innerHTML = COACH.weeks.length
    ? planViewRowsHtml(COACH.weeks, dated ? c.weeks : null, c ? c.current_week : -1, COACH.weather,
        { onDay: coachPlanEditable() ? 'coachOpenDay' : 'coachViewDay',
          pastOpen: COACH.pastOpen, onTogglePast: 'coachTogglePast' })
    : coachEmptyPlanHtml();
  setGarminNote('coach-plan-garmin', coachPlanRuns());
}

// Пробежки спортсмена в выбранном плане: по ним отметки и недельный график
function coachPlanRuns() {
  return (COACH.runs || []).filter(r => !r.deleted && r.plan_id === COACH.planId);
}

function coachTogglePast() {
  COACH.pastOpen = !COACH.pastOpen;
  renderCoachPlanTable();
}

// План неделей (#62): на телефоне вместо таблицы, тем же кодом, что у
// спортсмена. Конструктор и пустой план остаются в таблице: пустой список
// её и показывает. День открывается, только если план можно править.
function renderCoachPlanWeek() {
  const el = document.getElementById('coach-plan-week');
  const c = COACH.compliance;
  if (COACH.editing || !COACH.weeks.length || !c) { el.innerHTML = ''; return; }
  // Выбранная неделя переживает перечитывание после правки, но не смену плана
  if (COACH.weekPlanId !== COACH.planId) { COACH.weekIdx = null; COACH.weekPlanId = COACH.planId; }
  const cw = c.current_week;
  const idx = Math.max(0, Math.min(COACH.weeks.length - 1, COACH.weekIdx ?? cw));
  el.innerHTML = planWeekHtml(COACH.weeks, c.dated ? c.weeks : null, cw, idx,
    { onStep: 'coachWeekStep', onToday: 'coachWeekToday', onDay: coachPlanEditable() ? 'coachOpenDay' : '',
      onView: 'coachViewDay', weather: COACH.weather });
}

function renderCoachChart() {
  const c = COACH.compliance;
  const dated = !!(c && c.dated);
  if (coachChart) { coachChart.destroy(); coachChart = null; }
  document.getElementById('coach-chart-card').style.display = dated ? '' : 'none';
  if (dated) {
    coachChart = new Chart(document.getElementById('coachWeekChart').getContext('2d'),
      weekChartConfig(c.weeks.length, c.weeks.map(w => w.planned_km || null),
                      c.weeks.map(w => w.complete), c.weeks.map(w => w.actual_km)));
  }
  setGarminNote('coach-chart-garmin', dated ? coachPlanRuns() : []);
}

function renderCoachRunLog() {
  const byPlan = COACH.runScope === 'plan' && COACH.planId;
  document.getElementById('coach-scope-plan').classList.toggle('active', COACH.runScope === 'plan');
  document.getElementById('coach-scope-all').classList.toggle('active', COACH.runScope === 'all');
  const list = byPlan ? COACH.runs.filter(r => r.plan_id === COACH.planId) : COACH.runs;
  const planName = {};
  COACH.plans.forEach(p => { planName[p.id] = planLabel(p); });
  document.getElementById('coach-run-log').innerHTML = list.length
    ? list.map(r => runItemHtml(r, {
        onclick: `showCoachRunDetail(${Number(r.id)})`,
        planName: byPlan ? '' : planName[r.plan_id],
      })).join('')
    : `<div class="empty">${byPlan ? 'В этом плане пробежек пока нет' : 'Пробежек пока нет'}</div>`;
}

function showCoachRunDetail(id) {
  const run = COACH.runs.find(r => r.id === id);
  if (!run || !COACH.athlete) return;
  openRunDetail(run, { detailsUrl: coachUrl(`runs/${id}/details`),
                       load: COACH.load && COACH.load.runs ? COACH.load.runs[String(id)] : null });
}

// ── Чат тренера и спортсмена (#44) ──
// Два экземпляра одного и того же: 'my' — спортсмен со своим тренером,
// 'coach' — тренер с открытым спортсменом. Различаются адресом и ролью.
// Push-уведомлений нет: открытый диалог опрашивается, бейдж — тоже.
const CHAT_POLL_MS = 30000;
const COACH_BADGE_MS = 120000;
const CHATS = {
  my:    { prefix: 'mychat',    role: 'athlete', url: () => API_URL + 'my/coach/chat' },
  coach: { prefix: 'coachchat', role: 'coach',   url: () => coachUrl('chat') },
};
// session растёт при каждом открытии и закрытии: ответ, пришедший в уже
// другой диалог (сменили спортсмена, ушли со вкладки), отбрасывается.
Object.entries(CHATS).forEach(([key, chat]) =>
  Object.assign(chat, { key, messages: [], hasMore: false, open: false, session: 0 }));

function chatEl(chat, name) { return document.getElementById(`${chat.prefix}-${name}`); }

function chatNote(chat, text) {
  const el = chatEl(chat, 'msg');
  el.style.display = text ? 'inline' : 'none';
  el.style.color = 'var(--c-danger)';
  el.textContent = text;
  if (text) setTimeout(() => { if (el.textContent === text) el.style.display = 'none'; }, 6000);
}

// Запрос к ветке. Ошибки, которые уже показаны пользователю, помечены handled.
async function chatFetch(key, { suffix = '', query = '', method = 'GET', body = null } = {}) {
  const chat = CHATS[key];
  const res = await fetch(chat.url() + suffix + query, {
    method,
    headers: authHeaders(body ? { 'Content-Type': 'application/json' } : {}),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) { handleAuthError(); throw Object.assign(new Error('Unauthorized'), { handled: true }); }
  if (res.status === 403 && key === 'coach') throw Object.assign(coachAccessLost(), { handled: true });
  if (res.status === 409 && key === 'my') {
    // Тренера больше нет: сняли роль или отказались в другой вкладке.
    myCoach = null;
    chatClose('my');
    applyRole(currentRole);
    syncCoachTab();
    alert('Тренер больше не назначен — диалог закрыт.');
    throw Object.assign(new Error('no_coach'), { handled: true });
  }
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { code: data.error });
  return data;
}

function chatTime(ts) {
  const d = new Date(ts);
  return isNaN(d) ? '' : d.toLocaleString('ru-RU',
    { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

// Сообщение о правке плана (#60) пишет сервер от имени тренера: оно выделено и
// ведёт к плану. В обработчик уходит номер сообщения, а не id плана из данных.
function chatMessageHtml(chat, m, index) {
  const mine = m.from_role === chat.role ? ' mine' : '';
  const time = `<span class="chat-time">${chatTime(m.ts)}</span>`;
  const key = chat.key === 'coach' ? 'coach' : 'my';
  // Без переносов внутри: у сообщения white-space: pre-wrap, они стали бы пустыми строками.
  if (m.kind === 'plan_change' && m.plan_id)
    return `<div class="chat-msg plan-change${mine}">${escapeHtml(m.text)}` +
      `<button class="btn-sm" onclick="openChangedPlan('${key}',${Number(index)})">Открыть план</button>${time}</div>`;
  return `<div class="chat-msg${mine}">${escapeHtml(m.text)}${time}</div>`;
}

function chatRender(chat, scrollToEnd) {
  const log = chatEl(chat, 'log');
  chatEl(chat, 'earlier').style.display = chat.hasMore ? '' : 'none';
  log.innerHTML = chat.messages.length
    ? chat.messages.map((m, i) => chatMessageHtml(chat, m, i)).join('')
    : '<div class="empty">Сообщений пока нет</div>';
  if (scrollToEnd) log.scrollTop = log.scrollHeight;
}

async function chatOpen(key) {
  const chat = CHATS[key];
  const session = ++chat.session;
  Object.assign(chat, { open: true, messages: [], hasMore: false });
  chatEl(chat, 'log').innerHTML = '<div class="empty">Загрузка…</div>';
  chatEl(chat, 'earlier').style.display = 'none';
  try {
    const page = await chatFetch(key);
    if (chat.session !== session) return;
    chat.messages = page.messages || [];
    chat.hasMore = !!page.has_more;
    chatRender(chat, true);
    chatMarkRead(key);
    // Правки тренера, сделанные, пока диалог был закрыт (#60): план на экране
    // мог устареть ещё до открытия диалога.
    if (key === 'my' && chat.messages.some(planChangeUnseen)) onCoachChangedPlan();
  } catch (e) {
    if (!e.handled && chat.session === session)
      chatEl(chat, 'log').innerHTML = '<div class="empty">Не удалось загрузить диалог</div>';
  }
}

function chatClose(key) {
  const chat = CHATS[key];
  chat.open = false;
  chat.session++;
}

// Добирает сообщения новее последнего показанного — и по таймеру, и после
// отправки своего: между ними могло прийти чужое, порядок задаёт сервер.
async function chatPull(key) {
  const chat = CHATS[key];
  if (!chat.open) return;
  const session = chat.session;
  const last = chat.messages.length ? chat.messages[chat.messages.length - 1].id : '';
  let page;
  try {
    page = await chatFetch(key, { query: last ? `?after=${encodeURIComponent(last)}` : '' });
  } catch (e) { return; }
  if (chat.session !== session) return;
  const known = new Set(chat.messages.map(m => m.id));
  const fresh = (page.messages || []).filter(m => !known.has(m.id));
  if (!fresh.length) return;
  const log = chatEl(chat, 'log');
  const wasAtEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  if (!last) chat.hasMore = !!page.has_more;
  chat.messages = chat.messages.concat(fresh);
  // К новому прокручиваем, только если человек и так был внизу или написал сам.
  chatRender(chat, wasAtEnd || fresh.some(m => m.from_role === chat.role));
  if (fresh.some(m => m.from_role !== chat.role)) chatMarkRead(key);
  // Тренер поменял активный план или создал новый (#60) — спортсмен сразу
  // видит свежий. Правка другого плана на экране ничего не меняет.
  if (key === 'my' && fresh.some(m => m.kind === 'plan_change'
      && (m.plan_id === activePlanId() || planChangeUnseen(m)))) onCoachChangedPlan();
}

async function chatEarlier(key) {
  const chat = CHATS[key];
  if (!chat.open || !chat.messages.length) return;
  const session = chat.session;
  try {
    const page = await chatFetch(key, { query: `?before=${encodeURIComponent(chat.messages[0].id)}` });
    if (chat.session !== session) return;
    const log = chatEl(chat, 'log');
    const fromBottom = log.scrollHeight - log.scrollTop;
    chat.messages = (page.messages || []).concat(chat.messages);
    chat.hasMore = !!page.has_more;
    chatRender(chat, false);
    log.scrollTop = log.scrollHeight - fromBottom;     // остаёмся на том же сообщении
  } catch (e) {
    if (!e.handled) chatNote(chat, '⚠ Не удалось загрузить');
  }
}

async function chatSend(key) {
  const chat = CHATS[key];
  const input = chatEl(chat, 'input');
  const text = input.value.trim();
  if (!text || !chat.open) return;
  const button = chatEl(chat, 'send');
  const session = chat.session;
  button.disabled = true;
  try {
    await chatFetch(key, { method: 'POST', body: { text } });
    if (chat.session !== session) return;
    input.value = '';
    await chatPull(key);
  } catch (e) {
    if (!e.handled) chatNote(chat, e.code === 'message_too_long'
      ? '⚠ Сообщение длиннее 2000 символов' : '⚠ Не удалось отправить, попробуйте ещё раз');
  } finally {
    button.disabled = false;
  }
}

function chatKey(event, key) {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); chatSend(key); }
}

async function chatMarkRead(key) {
  const chat = CHATS[key];
  const last = chat.messages[chat.messages.length - 1];
  if (!last) return;
  try {
    await chatFetch(key, { suffix: '/read', method: 'POST', body: { last_id: last.id } });
    refreshCoachBadge();
  } catch (e) {}
}

function coachTabVisible() {
  return !document.hidden && document.getElementById('tab-coach').classList.contains('active');
}

// Число непрочитанных на кнопке «Тренер»: у спортсмена — от тренера,
// у тренера — сумма по спортсменам.
async function refreshCoachBadge() {
  // Счётчик стоит в трёх местах: меню десктопа, «Ещё» и строка «Тренер» (#48)
  const badges = document.querySelectorAll('.coach-unread');
  const show = n => badges.forEach(b => {
    b.textContent = n > 99 ? '99+' : n;
    b.style.display = n ? '' : 'none';
  });
  if (!idToken || (!myCoach && !currentIsCoach)) { show(0); return; }
  let total = 0;
  try {
    if (myCoach) {
      const res = await fetch(API_URL + 'my/coach', { headers: authHeaders() });
      if (res.ok) total += (await res.json()).unread || 0;
    }
    if (currentIsCoach) {
      const res = await fetch(API_URL + 'coach/athletes', { headers: authHeaders() });
      if (res.ok) {
        const athletes = (await res.json()).athletes || [];
        coachSyncCanEdit(athletes);
        total += athletes.reduce((s, a) => s + (a.unread || 0), 0);
      }
    }
  } catch (e) { return; }
  show(total);
}

setInterval(() => {
  if (!coachTabVisible()) return;
  Object.keys(CHATS).forEach(key => chatPull(key));
}, CHAT_POLL_MS);
setInterval(() => {
  if (!document.hidden) { refreshCoachBadge(); checkPlanFresh(); }   // #133: и сверка плана
}, COACH_BADGE_MS);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  refreshCoachBadge();
  if (coachTabVisible()) Object.keys(CHATS).forEach(key => chatPull(key));
  checkPlanFresh();             // #133: возврат на страницу
});
window.addEventListener('pageshow', (event) => {
  if (event.persisted) checkPlanFresh();   // #133: iOS вернул страницу из кэша браузера
});
window.addEventListener('online', checkPlanFresh);   // #133: связь вернулась

async function userAction(action, sub) {
  if (action === 'reject' && !confirm('Отклонить доступ этому пользователю?')) return;
  try {
    const res = await fetch(API_URL + 'admin/users/' + action, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ sub }),
    });
    if (res.status === 401) { handleAuthError(); return; }
    if (!res.ok) { alert('Ошибка: ' + res.status); return; }
    loadUsers();
  } catch (e) { alert('Ошибка: ' + e.message); }
}

function renderAll(){renderMetrics();renderLog();renderPlan();}

function initApp() {
  LOAD = readLoadCache();     // #66: пока сервер считает — прошлый ответ этого пользователя
  showTab(homeTab());
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById('f-date').value = today;
  document.getElementById('r-date').value = today;
  renderMetrics();
  renderLog();
  loadPlans().then(loadPlan);   // сначала реестр планов, потом недели активного
  loadRunsFromCloud();
  loadRacesFromCloud();
  loadNews();                   // #30: карточка главной новости на «Сегодня»
}

// ── Garmin Connect (#107) ──
// Подключение — OAuth2 PKCE: браузер уводит на страницу согласия Garmin с
// code_challenge и state, Garmin возвращает на корень приложения с code и
// state. Код меняет на токены сервер (с секретом приложения); браузер токенов
// Garmin не видит. state и code_verifier живут в sessionStorage этой вкладки.
const GARMIN_AUTH_URL = 'https://connect.garmin.com/oauth2Confirm';
const GARMIN_PKCE_KEY = 'rt_garmin_pkce';
const GARMIN_RETURN_KEY = 'rt_garmin_return';
let garminAvailable = false;
let GARMIN = null;
let garminBusy = false;

// Возврат со страницы согласия: параметры — в sessionStorage и сразу прочь из
// адреса (код одноразовый, в истории браузера ему не место). Обработка — после
// входа, в finishGarminReturn.
(function captureGarminReturn() {
  const params = new URLSearchParams(location.search);
  if (!params.has('state') || !(params.has('code') || params.has('error'))) return;
  sessionStorage.setItem(GARMIN_RETURN_KEY, JSON.stringify({
    code: params.get('code'), state: params.get('state'), error: params.get('error') }));
  history.replaceState(null, '', location.pathname + location.hash);
})();

function b64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function randomUrlSafe(bytes) {
  return b64url(crypto.getRandomValues(new Uint8Array(bytes)));
}
async function pkceChallenge(verifier) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  return b64url(new Uint8Array(digest));
}

function flashGarmin(text, ok) {
  flashMsg(document.getElementById('garmin-connect-msg'), text, ok, ok ? 4000 : 0);
}

async function garminFetch(path, body = null) {
  const res = await fetch(API_URL + 'garmin' + path, {
    method: body ? 'POST' : 'GET',
    headers: authHeaders(body ? { 'Content-Type': 'application/json' } : {}),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) { handleAuthError(); throw Object.assign(new Error('Unauthorized'), { handled: true }); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { code: data.error, status: res.status });
  return data;
}

// Блок в профиле и вопрос в справке видны, только когда Garmin доступен.
function applyGarminVisibility() {
  document.querySelectorAll('#garmin-card, .garmin-only')
    .forEach(el => { el.style.display = garminAvailable ? '' : 'none'; });
}

async function loadGarmin() {
  applyGarminVisibility();
  if (!garminAvailable) return;
  try {
    GARMIN = await garminFetch('');
    renderGarmin();
  } catch (e) {
    if (!e.handled) flashGarmin('⚠ Не удалось загрузить состояние Garmin', false);
  }
}

const GARMIN_STATUS_TEXT = {
  not_connected: 'Garmin Connect не подключён.',
  connected: 'Garmin Connect подключён',
  pending: 'Garmin Connect подключён. Garmin передаёт права доступа — это займёт несколько секунд.',
  paused:'Garmin Connect подключён, но передача тренировок выключена в Garmin Connect. Включите доступ для Running Tracker в настройках аккаунта Garmin Connect (раздел о подключённых приложениях и обмене данными).',
  needs_reconnect: 'Доступ к Garmin Connect истёк — подключите аккаунт заново.',
  disconnected: 'Garmin Connect отключён. Тренировки из Garmin, полученные раньше, остаются в журнале.',
};

// pending (права ещё не пришли от Garmin): несколько раз переспрашиваем статус
const GARMIN_PENDING_POLLS = 6;
const GARMIN_PENDING_POLL_MS = 5000;
let garminPendingPolls = 0;
let garminPendingTimer = null;

function scheduleGarminPendingPoll(status) {
  if (status !== 'pending') { garminPendingPolls = 0; return; }
  if (garminPendingTimer || garminPendingPolls >= GARMIN_PENDING_POLLS) return;
  garminPendingPolls += 1;
  garminPendingTimer = setTimeout(() => { garminPendingTimer = null; loadGarmin(); },
                                  GARMIN_PENDING_POLL_MS);
}

function renderGarmin() {
  const g = GARMIN || {};
  const status = g.status || 'not_connected';
  scheduleGarminPendingPoll(status);
  const since = g.connected_at && status === 'connected'
    ? ` с ${new Date(g.connected_at).toLocaleDateString('ru-RU')}` : '';
  const linked = ['connected', 'pending', 'paused', 'needs_reconnect'].includes(status);
  const buttons = [
    !linked || status === 'needs_reconnect'
      ? `<button class="btn-primary" onclick="garminConnect()" ${garminBusy ? 'disabled' : ''}>Подключить Garmin Connect</button>` : '',
    linked ? `<button class="btn-sm" onclick="garminDisconnect()" ${garminBusy ? 'disabled' : ''}>Отключить</button>` : '',
    status !== 'not_connected'
      ? `<button class="btn-sm" style="color:var(--c-danger)" onclick="garminErase()" ${garminBusy ? 'disabled' : ''}>Удалить данные из Garmin</button>` : '',
  ].filter(Boolean).join(' ');
  const consent = status === 'not_connected' ? '' :
    `<label class="check-row">
       <input type="checkbox" id="garmin-ai-consent" ${g.ai_consent ? 'checked' : ''} ${garminBusy ? 'disabled' : ''} onchange="garminSetConsent(this.checked)">
       <span>ИИ-тренер может использовать тренировки из Garmin
         <small>Без согласия ИИ-тренер их не видит. С согласием данные этих тренировок (дистанция, время, темп, пульс, круги) уходят модели ИИ (Anthropic или OpenAI), чтобы тренер мог их разобрать; модели на них не обучаются. Согласие можно снять в любой момент. <a href="privacy.html#garmin" target="_blank" rel="noopener">Политика конфиденциальности</a></small>
       </span>
     </label>`;
  document.getElementById('garmin-view').innerHTML =
    `<div class="garmin-status"><b>${escapeHtml(GARMIN_STATUS_TEXT[status] || status)}${escapeHtml(since)}</b></div>
     ${consent}
     <div class="pf-view-actions">${buttons}</div>
     <p class="hint garmin-legal">Garmin — в <a href="terms.html#garmin" target="_blank" rel="noopener">Пользовательском соглашении</a> и <a href="privacy.html#garmin" target="_blank" rel="noopener">Политике конфиденциальности</a>.</p>`;
}

async function garminConnect() {
  if (!GARMIN || !GARMIN.client_id || !GARMIN.redirect_uri) {
    flashGarmin('⚠ Подключение Garmin сейчас недоступно', false);
    return;
  }
  const verifier = randomUrlSafe(48);           // 64 символа — в пределах 43–128 по PKCE
  const state = randomUrlSafe(18);
  sessionStorage.setItem(GARMIN_PKCE_KEY, JSON.stringify({ verifier, state }));
  const query = new URLSearchParams({
    response_type: 'code', client_id: GARMIN.client_id,
    code_challenge: await pkceChallenge(verifier), code_challenge_method: 'S256',
    redirect_uri: GARMIN.redirect_uri, state,
  });
  garminNavigate(`${GARMIN_AUTH_URL}?${query}`);
}
// Отдельно, чтобы проверка в браузере могла перехватить переход.
function garminNavigate(url) { location.assign(url); }

async function finishGarminReturn() {
  const raw = sessionStorage.getItem(GARMIN_RETURN_KEY);
  if (!raw) return;
  sessionStorage.removeItem(GARMIN_RETURN_KEY);
  const back = JSON.parse(raw);
  const pkce = JSON.parse(sessionStorage.getItem(GARMIN_PKCE_KEY) || 'null');
  sessionStorage.removeItem(GARMIN_PKCE_KEY);
  showTab('profile');
  // Чужой или устаревший state — код серверу не уходит.
  if (!pkce || !back.state || back.state !== pkce.state) {
    flashGarmin('⚠ Возврат из Garmin не прошёл проверку — Garmin не подключён. Попробуйте ещё раз.', false);
    return;
  }
  if (back.error || !back.code) {
    flashGarmin('Garmin не подключён: доступ не был разрешён.', false);
    return;
  }
  garminBusy = true;
  renderGarmin();
  try {
    GARMIN = await garminFetch('/connect', { code: back.code, code_verifier: pkce.verifier });
    flashGarmin('✓ Garmin подключён', true);
  } catch (e) {
    if (!e.handled) flashGarmin(e.code === 'garmin_account_in_use'
      ? '⚠ Этот аккаунт Garmin уже подключён к другому пользователю'
      : '⚠ Garmin не подключён: не удалось завершить вход. Попробуйте ещё раз.', false);
  } finally {
    garminBusy = false;
    renderGarmin();
  }
}

async function garminAction(path, body, okText) {
  garminBusy = true;
  renderGarmin();
  try {
    GARMIN = await garminFetch(path, body);
    flashGarmin(okText(GARMIN), true);
    return GARMIN;
  } catch (e) {
    if (!e.handled) flashGarmin('⚠ Не удалось: ' + e.message, false);
    return null;
  } finally {
    garminBusy = false;
    renderGarmin();
  }
}

async function garminDisconnect() {
  if (!confirm('Отключить Garmin? Новые тренировки перестанут приходить, полученные останутся в журнале.')) return;
  await garminAction('/disconnect', {}, g => g.garmin_unreachable
    ? '✓ Отключено у нас. Garmin сейчас недоступен — уберите Running Tracker в настройках Garmin Connect.'
    : '✓ Garmin отключён');
}

async function garminErase() {
  if (!confirm('Удалить все данные, полученные из Garmin? Тренировки из Garmin исчезнут из журнала, скрытых и истории правок, а связанные с ними ответы и заметки ИИ-тренера будут удалены. Тренировки, добавленные вручную, останутся.')) return;
  if (!confirm('Это действие нельзя отменить. Удалить данные из Garmin?')) return;
  const result = await garminAction('/erase', { confirm: 'erase' },
    r => `✓ Данные из Garmin удалены (тренировок: ${Number((r.erased || {}).runs) || 0})`);
  if (!result) return;
  GARMIN = await garminFetch('').catch(() => GARMIN);
  renderGarmin();
  loadRunsFromCloud();
  loadTrainingLoad();
}

async function garminSetConsent(granted) {
  await garminAction('/ai-consent', { granted },
    g => g.ai_consent ? '✓ ИИ-тренер может использовать тренировки из Garmin'
                      : '✓ Согласие снято: ИИ-тренер не видит тренировки из Garmin');
}

// ── ИИ-тренер в Telegram (#43) ──────────────────────────────────────────────
// Привязка бота — в блоке профиля рядом с Garmin Connect: одноразовая ссылка
// с QR-кодом (рисуется на клиенте, чтобы ссылка с кодом не уходила стороннему
// сервису), отвязка с подтверждением, статус — по кнопке «Проверить».

let telegramAvailable = false;
let TELEGRAM = null;
let telegramBusy = false;

const THREAD_RETURN_KEY = 'rt_thread_return';

// Ссылка на разбор из бота: ?thread=<id> (design, решение 13). Значение — в
// sessionStorage, параметр сразу уходит из адреса: ссылку пересылают, и в
// истории браузера ей не место. Открываем после входа — как возврат из Garmin.
(function captureThreadLink() {
  const params = new URLSearchParams(location.search);
  if (!params.has('thread')) return;
  const id = params.get('thread') || '';
  if (!/^[\w-]{1,128}$/.test(id)) return;
  sessionStorage.setItem(THREAD_RETURN_KEY, id);
  history.replaceState(null, '', location.pathname + location.hash);
})();

async function finishThreadLink() {
  const raw = sessionStorage.getItem(THREAD_RETURN_KEY);
  if (!raw) return;
  sessionStorage.removeItem(THREAD_RETURN_KEY);
  showTab('aicoach');
  // Разбор скрыт или чужой — вкладка откроется списком разборов и сообщением
  // «Разбор не найден» (путь 404 в aiOpenThread).
  await aiOpenThread(raw);
}

// Блок в профиле и раздел справки — по флагу telegram из /me.
function applyTelegramVisibility() {
  document.querySelectorAll('#telegram-card, [data-telegram-only], .telegram-only')
    .forEach(el => { el.style.display = telegramAvailable ? '' : 'none'; });
}

function flashTelegram(text, ok) {
  flashMsg(document.getElementById('telegram-msg'), text, ok, ok ? 4000 : 0);
}

async function telegramFetch(path, body = null) {
  const res = await fetch(API_URL + 'telegram' + path, {
    method: body ? 'POST' : 'GET',
    headers: authHeaders(body ? { 'Content-Type': 'application/json' } : {}),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) { handleAuthError(); throw Object.assign(new Error('Unauthorized'), { handled: true }); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { code: data.error, status: res.status });
  return data;
}

async function loadTelegram() {
  applyTelegramVisibility();
  if (!telegramAvailable) return;
  try {
    TELEGRAM = await telegramFetch('');
    renderTelegram();
  } catch (e) {
    if (!e.handled) flashTelegram('⚠ Не удалось загрузить состояние Telegram', false);
  }
}

function renderTelegram() {
  const t = TELEGRAM || {};
  const busy = telegramBusy ? 'disabled' : '';
  const check = `<button class="btn-sm" onclick="loadTelegram()" ${busy}>Проверить</button>`;
  if (t.linked) {
    const since = t.linked_at ? ` с ${new Date(t.linked_at).toLocaleDateString('ru-RU')}` : '';
    const who = t.username ? escapeHtml(t.username) : 'без имени пользователя';
    document.getElementById('telegram-view').innerHTML =
      `<div class="garmin-status"><b>Подключён: ${who}${escapeHtml(since)}</b></div>
       <div class="pf-view-actions">
         <button class="btn-sm" style="color:var(--c-danger)" onclick="telegramUnlink()" ${busy}>Отключить</button>
         ${check}
       </div>`;
    return;
  }
  // строка про Garmin — по полю garmin из GET /telegram: о флаге стенда сайт
  // знает только от сервера (спека «Блок Telegram в профиле»)
  const garminNote = t.garmin === false
    ? ' Пробежки из Garmin в ответах бота не учитываются.' : '';
  document.getElementById('telegram-view').innerHTML =
    `<div class="garmin-status"><b>Не подключён</b></div>
     <p class="hint">Вопросы ИИ-тренеру можно задавать в Telegram, лимит общий с сайтом.${garminNote}</p>
     <div class="pf-view-actions">
       <button class="btn-primary" id="telegram-link-btn" onclick="telegramLink()" ${busy}>Подключить Telegram</button>
       ${check}
     </div>
     <div id="telegram-link-view"></div>`;
}

async function telegramLink() {
  const btn = document.getElementById('telegram-link-btn');
  if (btn) btn.disabled = true;
  try {
    const data = await telegramFetch('/link', {});
    document.getElementById('telegram-link-view').innerHTML =
      `<div class="tg-link-box">
         <a class="btn-primary" href="${escapeHtml(data.url)}" target="_blank" rel="noopener">Открыть Telegram</a>
         <canvas id="telegram-qr" width="120" height="120" aria-label="QR-код со ссылкой на бота"></canvas>
         <div class="hint">Ссылка действует 10 минут. Никому не пересылайте её: по ней ваш аккаунт сможет привязать кто угодно.</div>
       </div>`;
    telegramDrawQr(data.url);
  } catch (e) {
    if (!e.handled) flashTelegram('⚠ Не удалось получить ссылку. Попробуйте ещё раз.', false);
    if (btn) btn.disabled = false;
  }
}

// QR-код ссылки — на клиенте библиотекой из репозитория (MIT, без зависимостей):
// ссылка с одноразовым кодом не должна уходить сервису вида «QR по URL».
function telegramDrawQr(url) {
  const canvas = document.getElementById('telegram-qr');
  if (!canvas || typeof qrcode !== 'function') return;
  try {
    const qr = qrcode(0, 'M');       // 0 — подобрать размер автоматически
    qr.addData(url);
    qr.make();
    const count = qr.getModuleCount();
    const cell = 4, quiet = 2;       // модуль 4 px и поля по 2 модуля
    const size = (count + quiet * 2) * cell;
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, size, size);
    ctx.fillStyle = '#000';
    for (let r = 0; r < count; r += 1)
      for (let c = 0; c < count; c += 1)
        if (qr.isDark(r, c)) ctx.fillRect((c + quiet) * cell, (r + quiet) * cell, cell, cell);
  } catch (e) {
    // не вырисовался — остаётся кнопка «Открыть Telegram»
  }
}

async function telegramUnlink() {
  if (!confirm('Отключить Telegram? Бот перестанет отвечать, переписка останется на сайте.')) return;
  telegramBusy = true;
  try {
    await telegramFetch('/unlink', {});
    flashTelegram('✓ Аккаунт Telegram отвязан', true);
  } catch (e) {
    if (!e.handled) flashTelegram('⚠ Не удалось отвязать: ' + e.message, false);
  } finally {
    telegramBusy = false;
    await loadTelegram();
  }
}

// ── Запуск с авторизацией ──
// Свежий токен — заставка и статус через /me (approved/pending/rejected), без
// мелькания стартовой страницы (#65). Нет токена или истёк — стартовая страница.
if (idToken && tokenFresh(idToken)) {
  showAccessScreen('splash-screen');
  checkAccessAndInit();
} else {
  handleAuthError();
}
initGoogleAuth();

// ====================================================
// КАЛЬКУЛЯТОР
// ====================================================

// Переключение режима калькулятора
function switchCalc(mode, btn) {
  document.querySelectorAll('.calc-mode').forEach(el => el.style.display = 'none');
  document.querySelectorAll('.calc-tab-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('calc-' + mode).style.display = 'block';
  btn.classList.add('active');
}

// Парсинг времени в секунды: "54:30" → 3270, "1:04:30" → 3870
function parseTimeToSeconds(s) {
  if (!s) return null;
  const parts = String(s).trim().split(':').map(Number);
  if (parts.some(isNaN)) return null;
  if (parts.length === 2) return parts[0] * 60 + parts[1];       // мм:сс
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2]; // чч:мм:сс
  return null;
}

// Форматирование секунд в строку времени
function secondsToTime(sec) {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.round(sec % 60);
  if (h > 0) return `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
  return `${m}:${String(s).padStart(2,'0')}`;
}

// Режим 1: рассчитать ТЕМП по дистанции и времени
let _calcPaceResult = null;
function calcPace() {
  const dist = parseFloat(document.getElementById('c-dist-for-pace').value);
  const timeSec = parseTimeToSeconds(document.getElementById('c-time-for-pace').value);
  const el = document.getElementById('calc-pace-result');
  _calcPaceResult = null;

  if (!dist || dist <= 0 || !timeSec || timeSec <= 0) {
    el.className = 'calc-result empty';
    el.innerHTML = '— введите дистанцию и время';
    return;
  }

  const paceSec = timeSec / dist;          // секунд на км
  const paceStr = secondsToTime(paceSec);  // мм:сс
  const speedKmh = (dist / (timeSec / 3600)).toFixed(1); // км/ч

  _calcPaceResult = { pace: paceStr, time: secondsToTime(timeSec), dist };

  el.className = 'calc-result';
  el.innerHTML = `
    <div class="calc-item"><span class="calc-label">Темп</span><span class="calc-val">${paceStr} /км</span></div>
    <div style="color:var(--border)">│</div>
    <div class="calc-item"><span class="calc-label">Скорость</span><span class="calc-val">${speedKmh} км/ч</span></div>
    <div style="color:var(--border)">│</div>
    <div class="calc-item"><span class="calc-label">Время</span><span class="calc-val">${secondsToTime(timeSec)}</span></div>
    <div style="color:var(--border)">│</div>
    <div class="calc-item"><span class="calc-label">Дист.</span><span class="calc-val">${dist} км</span></div>
  `;
}

// Применить результат расчёта темпа к форме
function applyPaceCalc() {
  if (!_calcPaceResult) { alert('Сначала введите данные в калькулятор'); return; }
  const { pace, time, dist } = _calcPaceResult;
  document.getElementById('f-pace').value = pace;
  document.getElementById('f-time').value = time;
  if (!document.getElementById('f-dist').value) {
    document.getElementById('f-dist').value = dist;
  }
  // Подсветить поля
  ['f-pace','f-time'].forEach(id => {
    const el = document.getElementById(id);
    el.style.background = 'var(--c-accent-light)';
    setTimeout(() => el.style.background = '', 1500);
  });
}

// Режим 2: рассчитать ВРЕМЯ по дистанции и темпу
let _calcTimeResult = null;
function calcTime() {
  const dist = parseFloat(document.getElementById('c-dist-for-time').value);
  const paceSec = parseTimeToSeconds(document.getElementById('c-pace-for-time').value);
  const el = document.getElementById('calc-time-result');
  _calcTimeResult = null;

  if (!dist || dist <= 0 || !paceSec || paceSec <= 0) {
    el.className = 'calc-result empty';
    el.innerHTML = '— введите дистанцию и темп';
    return;
  }

  const totalSec = paceSec * dist;
  const timeStr = secondsToTime(totalSec);
  const paceStr = secondsToTime(paceSec);
  const speedKmh = (3600 / paceSec).toFixed(1);

  _calcTimeResult = { time: timeStr, pace: paceStr, dist };

  el.className = 'calc-result';
  el.innerHTML = `
    <div class="calc-item"><span class="calc-label">Время</span><span class="calc-val">${timeStr}</span></div>
    <div style="color:var(--border)">│</div>
    <div class="calc-item"><span class="calc-label">Скорость</span><span class="calc-val">${speedKmh} км/ч</span></div>
    <div style="color:var(--border)">│</div>
    <div class="calc-item"><span class="calc-label">Темп</span><span class="calc-val">${paceStr} /км</span></div>
    <div style="color:var(--border)">│</div>
    <div class="calc-item"><span class="calc-label">Дист.</span><span class="calc-val">${dist} км</span></div>
  `;
}

// Применить результат расчёта времени к форме
function applyTimeCalc() {
  if (!_calcTimeResult) { alert('Сначала введите данные в калькулятор'); return; }
  const { time, pace, dist } = _calcTimeResult;
  document.getElementById('f-time').value = time;
  document.getElementById('f-pace').value = pace;
  if (!document.getElementById('f-dist').value) {
    document.getElementById('f-dist').value = dist;
  }
  ['f-time','f-pace'].forEach(id => {
    const el = document.getElementById(id);
    el.style.background = 'var(--c-accent-light)';
    setTimeout(() => el.style.background = '', 1500);
  });
}
