/*
 * Страница «Моё оборудование» заявителя.
 *
 * Сессия — та же доменная, что и на странице заявок (токен в localStorage):
 * Auth.bootstrap переиспользует её или прозрачно проходит SSO. Данные
 * приходят с /api/me/equipment; сервер сам берёт email из учётной записи
 * заявителя, поэтому параметр-идентификатор здесь не нужен.
 *
 * Страница CMDB отдаёт максимум 100 записей за запрос: если equipment больше,
 * список дочитывается постранично (с запасом по числу страниц — защита от
 * цикла при сходящемся total).
 */
var Equipment = (function () {
  "use strict";

  var PAGE_SIZE = 100;
  var MAX_PAGES = 20;

  var state = { items: [], total: 0, loaded: false };

  var STATUS_LABELS = {
    purchased: "Куплено",
    deployment: "Внедряется",
    in_service: "В эксплуатации",
    repair: "В ремонте",
    archive: "Архив"
  };

  function el(id) {
    return document.getElementById(id);
  }

  function show(node, visible) {
    node.classList.toggle("hidden", !visible);
  }

  function notice(text, kind) {
    var node = el("notice");
    node.textContent = text || "";
    node.className = text
      ? "text-sm " + (kind === "error" ? "text-red-700" : "text-green-700")
      : "hidden";
    if (text) {
      show(node, true);
    }
  }

  function statusLabel(status) {
    return STATUS_LABELS[status] || status;
  }

  function tag(name, className, text) {
    var node = document.createElement(name);
    node.className = className;
    node.textContent = text == null ? "" : String(text);
    return node;
  }

  function statusClasses(status) {
    if (status === "in_service") {
      return "bg-green-100 text-green-800";
    }
    if (status === "repair") {
      return "bg-amber-100 text-amber-800";
    }
    if (status === "archive") {
      return "bg-slate-200 text-slate-600";
    }
    return "bg-sky-100 text-sky-800";
  }

  function renderRows() {
    var body = el("equipment-rows");
    body.textContent = "";
    state.items.forEach(function (item) {
      var row = document.createElement("tr");
      row.className = "border-b border-slate-100 align-top";
      row.appendChild(tag("td", "py-2 pr-4 font-medium", item.name && item.name.trim()));
      row.appendChild(tag("td", "py-2 pr-4 text-slate-600", item.type));
      var statusCell = document.createElement("td");
      statusCell.className = "py-2 pr-4";
      statusCell.appendChild(
        tag("span", "px-2 py-0.5 rounded-full text-xs " + statusClasses(item.status), statusLabel(item.status))
      );
      row.appendChild(statusCell);
      row.appendChild(tag("td", "py-2 pr-4 text-slate-600", item.inv || "—"));
      row.appendChild(tag("td", "py-2 pr-4 text-slate-600", item.location || "—"));
      row.appendChild(tag("td", "py-2 pr-4 text-slate-600", item.ip || "—"));
      body.appendChild(row);
    });
    el("count").textContent = state.total ? "всего: " + state.total : "";
    show(el("equipment-empty"), state.items.length === 0);
  }

  function fetchPage(page) {
    return Api.get(
      "/me/equipment?page=" + page + "&page_size=" + PAGE_SIZE
    ).then(function (payload) {
      state.items = state.items.concat(payload.items || []);
      state.total = payload.total || 0;
      if (
        (payload.items || []).length === PAGE_SIZE &&
        state.items.length < state.total &&
        page < MAX_PAGES
      ) {
        return fetchPage(page + 1);
      }
      return null;
    });
  }

  function load() {
    state.items = [];
    state.total = 0;
    return fetchPage(1).then(function () {
      state.loaded = true;
      notice("", null);
      renderRows();
    });
  }

  function render(session) {
    var authenticated = session.status === "authenticated";
    var applicant = authenticated && session.me && session.me.kind === "employee";
    el("who").textContent = authenticated && session.me ? session.me.name : "";
    show(el("gate"), !authenticated || !applicant);
    show(el("equipment"), applicant);
    if (!authenticated) {
      el("gate-error").textContent =
        session.error || "Выполняется доменный вход…";
      return;
    }
    if (!applicant) {
      el("gate-error").textContent =
        "Вы вошли как сотрудник ИТ-отдела — эта страница доступна заявителям.";
      return;
    }
    if (!state.loaded) {
      load().catch(function (error) {
        notice(error && error.message ? error.message : "Не удалось загрузить оборудование", "error");
      });
    }
  }

  function start() {
    el("refresh").addEventListener("click", function () {
      load().catch(function (error) {
        notice(error && error.message ? error.message : "Не удалось загрузить оборудование", "error");
      });
    });
    el("gate-retry").addEventListener("click", function () {
      Auth.retry();
    });
    Auth.subscribe(render);
    Auth.bootstrap();
  }

  return { start: start };
})();

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", function () {
    Equipment.start();
  });
} else {
  Equipment.start();
}