"use strict";

const app = window.Telegram?.WebApp;
const host = document.querySelector("#subjects");
const status = document.querySelector("#summary");
function applyColorScheme() {
  if (app?.colorScheme === "light" || app?.colorScheme === "dark") {
    document.documentElement.style.colorScheme = app.colorScheme;
  }
}

applyColorScheme();
app?.onEvent("themeChanged", applyColorScheme);

function element(tag, text, style) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (style) node.className = style;
  return node;
}

function score(value) {
  return Number.isFinite(value) ? value.toFixed(2) : "—";
}

function gauge(value) {
  const ring = element("div", undefined, "gauge");
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 120 120");
  svg.setAttribute("aria-hidden", "true");
  for (const part of ["track", "progress"]) {
    const circle = document.createElementNS(ns, "circle");
    for (const [key, val] of Object.entries({cx:60,cy:60,r:54,pathLength:100,class:part})) {
      circle.setAttribute(key, val);
    }
    if (part === "progress") {
      const n = Math.max(0, Math.min(100, value || 0));
      circle.setAttribute("stroke-dasharray", n + " 100");
      if (!n) circle.setAttribute("visibility", "hidden");
    }
    svg.append(circle);
  }
  ring.append(svg, element("strong", score(value)));
  if (Number.isFinite(value)) ring.append(element("small", "%"));
  return ring;
}

const modal = element("dialog", undefined, "journal");
modal.setAttribute("aria-labelledby", "journal-title");
document.body.append(modal);
function dismiss() { modal.close(); }
modal.addEventListener("click", event => {
  if (event.target === modal) dismiss();
});
modal.addEventListener("close", () => {
  modal.replaceChildren();
  app?.BackButton?.offClick(dismiss);
  app?.BackButton?.hide();
});

function lessonName(group) {
  const code = (group || "").split("(")[0].trim().split("-").pop().toUpperCase();
  return ({L:"Лекция", LAB:"Лабораторная работа", P:"Практика", S:"Семинар",
    SRSP:"СРСП", SRСP:"СРСП"})[code] || group || "Занятие";
}

function openHistory(item) {
  const panel = element("div", undefined, "sheet");
  const top = element("div", undefined, "sheet-top");
  const title = element("h3", item.title);
  title.id = "journal-title";
  const close = element("button", "×", "close");
  close.setAttribute("aria-label", "Закрыть");
  close.onclick = dismiss;
  top.append(title, close);
  panel.append(top);
  if (item.tutors) panel.append(element("p",item.tutors,"byline"));
  const stats = element("div", undefined, "stats");
  for (const [name,value] of [["Рейтинг",item.rating],["Экзамен",item.exam],["Итог",item.final]]) {
    const part = element("div", name);
    part.append(element("strong", score(value)));
    stats.append(part);
  }
  panel.append(stats);
  const list = element("div", undefined, "records");
  for (const rating of [1,2,null]) {
    const rows = item.history.filter(r => ([1,2].includes(r.rating) ? r.rating : null) === rating);
    if (!rows.length) continue;
    const section = element("section");
    const heading = element("h4", rating ? "РК " + rating : "Другие оценки");
    if (rating) heading.append(element("span",score(item["rk"+rating])));
    section.append(heading);
    for (const record of rows) {
      const row = element("div",undefined,"record");
      const date = element("time",record.date.split("-").reverse().join("."));
      date.dateTime = record.date;
      const label = lessonName(record.group);
      const kind = element("span",label);
      const teacher = record.group?.match(/\(([^()]*)\)\s*$/)?.[1];
      if (teacher && label !== record.group) kind.append(element("small",teacher));
      row.append(date,kind,element("b",record.mark));
      section.append(row);
    }
    list.append(section);
  }
  if (!item.history.length) list.append(element("p","Оценок с датами пока нет."));
  panel.append(list);
  modal.replaceChildren(panel);
  modal.showModal();
  panel.scrollTop = 0;
  app?.BackButton?.onClick(dismiss);
  app?.BackButton?.show();
}

function render(data) {
  host.replaceChildren();
  document.querySelector("#student").textContent = data.student;
  const finished = data.subjects.filter(item => item.final !== null).length;
  status.textContent = data.subjects.length
    ? `Итоги выставлены по ${finished} из ${data.subjects.length} предметов`
    : "В журнале пока нет оценок.";
  data.subjects.forEach((item, index) => {
    const subject = element("article", undefined, "subject");
    subject.style.setProperty("--delay", Math.min(index, 5) * 45 + "ms");
    const value = item.center ?? item.final ?? item.rating;
    const tone = value == null ? "#80909d" : value >= 90 ? "#2ecc71" :
      value >= 75 ? "#22ae83" : value >= 50 ? "#cc8315" : "#d74444";
    subject.style.setProperty("--tone", tone);
    const heading = element("h2");
    heading.append(element("span", item.title));
    subject.append(heading);
    if (item.tutors) subject.append(element("p", item.tutors, "tutors"));
    const card = element("div", undefined, "card");
    card.append(gauge(value));
    const grid = element("dl");
    for (const [key, name] of [["avg1","Ср. тек. 1"],["avg2","Ср. тек. 2"],["rk1","РК 1"],
                                ["rk2","РК 2"],["rating","Рейтинг"],["exam","Экзамен"]]) {
      const cell = element("div");
      cell.append(element("dt", name), element("dd", score(item[key])));
      grid.append(cell);
    }
    card.append(grid);
    const open = element("button", "История оценок", "open-history");
    open.setAttribute("aria-label", "История оценок · " + item.title);
    open.setAttribute("aria-haspopup", "dialog");
    open.onclick = () => openHistory(item);
    card.append(open);
    subject.append(card);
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
