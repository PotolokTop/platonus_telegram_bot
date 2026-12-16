"use strict";

const app = window.Telegram?.WebApp;
const host = document.querySelector("#subjects");
const status = document.querySelector("#summary");
const points = new Intl.NumberFormat("ru", { maximumFractionDigits: 2, roundingMode: "trunc" });
function applyColorScheme() {
  if (app?.colorScheme === "light" || app?.colorScheme === "dark") {
    document.documentElement.style.colorScheme = app.colorScheme;
  }
}

applyColorScheme();
app?.onEvent("themeChanged", applyColorScheme);

const scale = [[95,"A"],[90,"A−"],[85,"B+"],[80,"B"],[75,"B−"],[70,"C+"],[65,"C"],[60,"C−"],[55,"D+"],[50,"D"],[25,"FX"],[0,"F"]];

function element(tag, text, style) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (style) node.className = style;
  return node;
}

function letter(score) {
  return score === null ? "—" : scale.find(([min]) => score >= min)[1];
}

function metric(label, score) {
  const root = element("div", undefined, "metric");
  const ring = element("div", undefined, "ring");
  const value = element("span", score === null ? "—" : points.format(score), "ring-value");
  ring.append(value);
  root.append(element("span", label), ring, element("span", score === null ? "" : letter(score), "grade"));
  if (score !== null) ring.style.setProperty("--arc", `hsl(${score * 1.22} 63% 48%)`);
  function play() {
    if (score === null || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      ring.style.setProperty("--progress", `${score ?? 0}%`);
      return;
    }
    const started = performance.now();
    function frame(now) {
      const t = Math.min((now - started) / 950, 1);
      ring.style.setProperty("--progress", `${score * (1 - (1 - t) ** 3)}%`);
      if (t < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }
  return {root, play};
}

function render(data) {
  host.replaceChildren();
  document.querySelector("#student").textContent = data.student;
  const finished = data.subjects.filter(item => item.final !== null).length;
  status.textContent = data.subjects.length
    ? `Итоги выставлены по ${finished} из ${data.subjects.length} предметов`
    : "В журнале пока нет оценок.";
  data.subjects.forEach((item) => {
    const subject = element("details", undefined, "subject");
    const heading = element("summary");
    const result = element("span", undefined, "subject-result");
    if (item.final !== null) result.append(element("b", `${points.format(item.final)} · ${letter(item.final)}`));
    else {
      result.append(element("span", "—"));
      result.setAttribute("aria-label", "Итог не выставлен");
    }
    heading.append(element("span", item.title, "subject-name"), result);
    const card = element("div", undefined, "card");
    const grid = element("div", undefined, "rings");
    const metrics = [["РК1", item.rk1], ["РК2", item.rk2], ["Экзамен", item.exam]].map(([label, value]) => metric(label, value));
    grid.append(...metrics.map(entry => entry.root));
    card.append(grid);
    if (item.history.length) {
      const history = element("details", undefined, "history");
      history.append(element("summary", "История оценок"));
      for (const rating of [1, 2, null]) {
        const entries = item.history.filter(record => (record.rating === 1 || record.rating === 2 ? record.rating : null) === rating);
        if (!entries.length) continue;
        history.append(element("h3", rating ? `РК${rating}` : "Без номера РК"));
        const list = element("ul");
        for (const record of entries) {
          const row = element("li");
          const date = element("time", record.date.slice(5).split("-").reverse().join("."));
          date.dateTime = record.date;
          row.append(date, element("b", record.mark), element("span", record.group));
          list.append(row);
        }
        history.append(list);
      }
      card.append(history);
    }
    subject.append(heading, card);
    let played = false;
    subject.addEventListener("toggle", () => {
      if (!subject.open || played) return;
      played = true;
      metrics.forEach(entry => entry.play());
    });
    host.append(subject);
  });
}


async function post(path, data) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({...data, initData: app.initData}),
    cache: "no-store"
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error ?? "Не удалось выполнить запрос. Попробуй ещё раз.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function accountRequest(action, data = {}) {
  return post("api/accounts", {...data, action});
}

let journalRequest = 0;
async function showJournal(path, data) {
  const request = ++journalRequest;
  host.replaceChildren();
  document.querySelector("#student").textContent = "";
  status.textContent = "Загружаем журнал…";
  try {
    const journal = await post(path, data);
    if (request === journalRequest) render(journal);
  } catch (error) {
    if (request !== journalRequest) return;
    status.textContent = error.status === 403 ? "Доступ к журналу недоступен."
      : error.status === 404 && data.view ? "Ссылка устарела. Открой /grades заново."
      : "Журнал временно недоступен. Попробуй открыть его ещё раз.";
  }
}

function accountField(label, name, type = "text") {
  const row = element("label", label);
  const input = element("input");
  input.name = name;
  input.type = type;
  input.required = true;
  row.append(input);
  return row;
}

function actionForm(fields, actions, feedback) {
  const form = element("form");
  for (const field of fields) form.append(field);
  for (const [name, label] of actions) {
    const button = element("button", label);
    button.type = "submit";
    button.value = name;
    form.append(button);
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    if (!button || button.disabled) return;
    const data = Object.fromEntries(new FormData(form));
    const password = form.querySelector('[type="password"]');
    if (password) password.value = "";
    for (const control of form.querySelectorAll("button")) control.disabled = true;
    feedback.textContent = "Сохраняем…";
    try {
      await accountRequest(button.value, data);
      feedback.textContent = "Готово.";
      form.reset();
      await loadAccounts();
    } catch (error) {
      feedback.textContent = error.status === 502 ? "Platonus не подтвердил вход." : error.message;
    } finally {
      for (const control of form.querySelectorAll("button")) control.disabled = false;
    }
  });
  return form;
}

async function loadAccounts() {
  const info = await accountRequest("list");
  const panel = document.querySelector("#accounts");
  panel.replaceChildren();
  const feedback = element("p");
  feedback.setAttribute("role", "status");

  if (info.owner) {
    if (info.students.length) {
      const selector = element("select");
      selector.setAttribute("aria-label", "Чей журнал открыть");
      const own = element("option", "Мои оценки");
      own.value = "";
      selector.append(own);
      for (const profile of info.students) {
        const option = element("option", profile.name);
        option.value = profile.telegram_id;
        selector.append(option);
      }
      selector.addEventListener("change", () => {
        if (selector.value) showJournal("api/accounts", {action: "journal", student: selector.value});
        else showJournal("api/snapshot", {view: null});
      });
      panel.append(selector);
    }
    const settings = element("details");
    settings.append(element("summary", "Доступ к журналам"));
    const invitationId = accountField("Telegram ID", "student");
    invitationId.lastChild.inputMode = "numeric";
    const blockId = accountField("Telegram ID для блокировки", "student");
    blockId.lastChild.inputMode = "numeric";
    settings.append(
      actionForm([invitationId, accountField("Имя", "name")], [["invite", "Пригласить"]], feedback),
      actionForm([blockId], [["block", "Заблокировать"]], feedback),
      feedback
    );
    panel.append(settings);
    await showJournal("api/snapshot", {view: null});
    return;
  }

  if (!info.linked) {
    const login = accountField("Логин Platonus", "login");
    login.lastChild.autocomplete = "username";
    const password = accountField("Пароль Platonus", "password", "password");
    password.lastChild.autocomplete = "current-password";
    panel.append(actionForm([login, password], [["link", "Привязать Platonus"]], feedback), feedback);
    status.textContent = "";
    return;
  }

  const share = element("button", info.shared ? "Отозвать доступ владельца" : "Разрешить владельцу просмотр");
  share.type = "button";
  share.addEventListener("click", async () => {
    share.disabled = true;
    try {
      await accountRequest("share", {enabled: !info.shared});
      await loadAccounts();
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      share.disabled = false;
    }
  });
  panel.append(share, feedback);
  await showJournal("api/accounts", {action: "journal"});
}

async function load() {
  app?.ready();
  app?.expand();
  const view = new URLSearchParams(location.search).get("view");
  if (!app?.initData) {
    status.textContent = "Открой оценки кнопкой в личном чате с ботом.";
    return;
  }
  if (view) {
    await showJournal("api/snapshot", {view});
    return;
  }
  try {
    await loadAccounts();
  } catch (error) {
    if (error.status === 404) await showJournal("api/snapshot", {view: null});
    else status.textContent = error.status === 403 ? "Доступ к журналу недоступен." : error.message;
  }
}

load();
