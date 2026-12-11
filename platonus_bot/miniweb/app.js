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

async function load() {
  app?.ready();
  app?.expand();
  const view = new URLSearchParams(location.search).get("view");
  if (!app?.initData || !view) {
    status.textContent = "Открой оценки кнопкой в личном чате с ботом.";
    return;
  }
  try {
    const response = await fetch("api/snapshot", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({initData: app.initData, view}), cache: "no-store",
    });
    if (!response.ok) {
      status.textContent = response.status === 403 ? "Доступ к оценкам не подтверждён."
        : "Ссылка устарела. Открой /grades заново.";
      return;
    }
    render(await response.json());
  } catch {
    status.textContent = "Не удалось подключиться. Проверь Tailscale и открой страницу заново.";
  }
}

load();
