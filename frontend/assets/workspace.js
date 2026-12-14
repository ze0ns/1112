/*
 * Рабочее место ИТ-отдела: локальный вход и работа с пулом заявок.
 *
 * Два входа на один файл: страница помечена атрибутом data-workspace-page
 * (login|pool), остальное общий код — запросы, формат дат, безопасный вывод.
 *
 * Как и на странице заявителя, пользовательские строки попадают в DOM только
 * через textContent: тема заявки или ответ коллеги могут содержать теги.
 */
var Workspace = (function () {
  "use strict";

  var POLL_INTERVAL_MS = 5000;
  var LIST_EVERY_TICKS = 3;
  var PAGE_SIZE = 20;
  var REDIRECT_MS = 400;

  var state = {
    me: null,
    status: "",
    onlyMine: false,
    onlyUnassigned: false,
    // Поиск и фильтры пула; живут и в адресной строке, чтобы ссылкой можно
    // было поделиться («свободные новые по сети»).
    q: "",
    categoryId: "",
    assigneeId: "",
    sort: "created_desc",
    categories: [],
    tickets: [],
    total: 0,
    page: 1,
    selected: null,
    // Последняя отрисованная карточка: нужна, чтобы вернуть кнопки после
    // действия, не дожидаясь следующего опроса.
    ticket: null,
    // ETag открытой карточки: опрос шлёт If-None-Match и на 304 не перерисовывает.
    detailEtag: null,
    tick: 0,
    timer: null,
    busy: false,
    assignees: null,
    detailTab: "ticket",
    // Ключ идемпотентности ответа: живёт до успешной отправки, смена
    // тикета — новый ключ (иначе сервер ответит 409 «ключ другой заявки»).
    replyKey: null,
    replyKeyTicket: null
  };

  function el(id) {
    return document.getElementById(id);
  }

  function tag(name, className, text) {
    var node = document.createElement(name);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = text;
    }
    return node;
  }

  function clear(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function show(node, visible) {
    if (node) {
      node.classList.toggle("hidden", !visible);
    }
  }

  var noticeTimer = null;
  function notice(text, tone) {
    var box = el("notice");
    if (!box) {
      return;
    }
    box.textContent = text;
    box.className = "text-sm rounded px-3 py-2 " + (
      tone === "error"
        ? "bg-red-50 text-red-800 border border-red-200"
        : "bg-emerald-50 text-emerald-800 border border-emerald-200"
    );
    box.classList.remove("hidden");
    window.clearTimeout(noticeTimer);
    noticeTimer = null;
    // Ошибка остаётся до следующего сообщения: инженер должен успеть её
    // прочитать, а не ловить исчезнувший текст через 12 секунд.
    if (text && tone === "error") {
      return;
    }
    noticeTimer = window.setTimeout(function () {
      box.classList.add("hidden");
    }, 5000);
  }

  var STATUS_LABELS = {
    new: "Новая",
    in_progress: "В работе",
    waiting: "Ждёт заявителя",
    closed: "Закрыта"
  };

  function statusLabel(status) {
    return STATUS_LABELS[status] || status;
  }

  function statusClasses(status) {
    if (status === "closed") {
      return "bg-slate-200 text-slate-700";
    }
    if (status === "in_progress") {
      return "bg-blue-100 text-blue-800";
    }
    if (status === "waiting") {
      // Отличается и от «новой» (amber), и от «в работе» (blue): заявка висит
      // на заявителе, а не на ИТ-отделе.
      return "bg-orange-100 text-orange-800";
    }
    return "bg-amber-100 text-amber-800";
  }

  function formatDate(value) {
    if (!value) {
      return "—";
    }
    var date = new Date(value);
    if (isNaN(date.getTime())) {
      return String(value);
    }
    return date.toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
  }

  function formatAge(value) {
    var date = new Date(value);
    if (isNaN(date.getTime())) {
      return "";
    }
    var hours = Math.max(0, (Date.now() - date.getTime()) / 3600000);
    if (hours < 1) {
      return "меньше часа";
    }
    if (hours < 48) {
      return Math.round(hours) + " ч";
    }
    return Math.round(hours / 24) + " дн";
  }

  function initials(name) {
    var parts = String(name || "").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) {
      return "?";
    }
    var first = parts[0].charAt(0);
    var second = parts.length > 1 ? parts[1].charAt(0) : "";
    return (first + second).toUpperCase();
  }

  function sipHref(phone) {
    var value = String(phone || "").trim();
    var digits = value.replace(/[^\d]/g, "");
    if (!digits) {
      return "";
    }
    // Рабочий номер открывается в телефонии как SIP-абонент АТС.
    return "sip:" + (value.charAt(0) === "+" ? "+" : "") + digits + "@sip.ptgs.ru";
  }

  function isAdmin() {
    return Boolean(state.me && state.me.role === "admin");
  }

  /* -- правила доступности кнопок --------------------------------------- */
  function canTake(ticket) {
    return Boolean(ticket) && ticket.status === "new" && !ticket.assignee_id;
  }

  function canClose(ticket) {
    if (!ticket || (ticket.status !== "in_progress" && ticket.status !== "waiting")) {
      return false;
    }
    return isAdmin() || ticket.assignee_id === state.me.id;
  }

  /* Отложить = «я ответил и жду заявителя». Заявка остаётся за исполнителем,
     поэтому кнопка видна только ему (или администратору) и только в работе. */
  function canWait(ticket) {
    if (!ticket || ticket.status !== "in_progress") {
      return false;
    }
    return isAdmin() || ticket.assignee_id === state.me.id;
  }

  function canAnswer(ticket) {
    if (!ticket || ticket.status === "closed") {
      return false;
    }
    if (isAdmin()) {
      return true;
    }
    return ticket.assignee_id === state.me.id &&
      (ticket.status === "in_progress" || ticket.status === "waiting");
  }

  function canAssign(ticket) {
    if (!ticket || ticket.status === "closed") {
      return false;
    }
    if (isAdmin()) {
      return true;
    }
    return Boolean(ticket.assignee_id) && ticket.assignee_id === state.me.id;
  }

  function assignHint(ticket) {
    if (!ticket) {
      return "";
    }
    if (ticket.status === "closed") {
      return "Закрытую заявку передать нельзя.";
    }
    if (isAdmin() || ticket.assignee_id === state.me.id) {
      return "";
    }
    if (!ticket.assignee_id) {
      return "Сначала возьмите заявку в работу.";
    }
    return "Передать заявку может только её исполнитель.";
  }

  function takeHint(ticket) {
    if (!ticket) {
      return "";
    }
    if (canTake(ticket)) {
      return "";
    }
    if (ticket.status === "closed") {
      return "Закрытую заявку возвращает в работу только сообщение заявителя.";
    }
    if (ticket.assignee_id && ticket.assignee_id !== state.me.id) {
      return "Заявку уже взял " + (ticket.assignee ? ticket.assignee.full_name : "другой исполнитель") + ".";
    }
    if (ticket.assignee_id === state.me.id) {
      return "Заявка уже ваша.";
    }
    return "Кнопка активна только для новой заявки без исполнителя.";
  }

  function closeHint(ticket) {
    if (!ticket) {
      return "";
    }
    if (canClose(ticket)) {
      return "";
    }
    if (ticket.status === "closed") {
      return "Заявка закрыта.";
    }
    if (ticket.status === "new") {
      return "Закрыть можно только заявку в работе.";
    }
    return "Закрыть может исполнитель заявки или администратор.";
  }

  function waitHint(ticket) {
    if (!ticket) {
      return "";
    }
    if (canWait(ticket)) {
      return "";
    }
    if (ticket.status === "waiting") {
      return "Заявка уже ждёт заявителя: её вернёт в работу его сообщение.";
    }
    if (ticket.status === "closed") {
      return "Закрытую заявку отложить нельзя.";
    }
    if (ticket.status === "new") {
      return "Сначала возьмите заявку в работу.";
    }
    return "Отложить может исполнитель заявки или администратор.";
  }

  function answerHint(ticket) {
    if (!ticket) {
      return "";
    }
    if (canAnswer(ticket)) {
      return ticket.status === "waiting"
        ? "Заявка ждёт заявителя: уточнение можно отправить, статус не изменится."
        : "";
    }
    if (ticket.status === "closed") {
      return "Ответ по закрытой заявке не принимается: заявка снова в работе после сообщения заявителя.";
    }
    if (ticket.status === "new") {
      return "Сначала возьмите заявку в работу.";
    }
    return "Отвечать может исполнитель заявки или администратор.";
  }

  /* -- пул -------------------------------------------------------------- */
  function query() {
    var parts = [
      "page=" + encodeURIComponent(state.page),
      "size=" + encodeURIComponent(PAGE_SIZE)
    ];
    if (state.status) {
      parts.push("status=" + encodeURIComponent(state.status));
    }
    if (state.onlyMine) {
      parts.push("mine=true");
    }
    if (state.onlyUnassigned) {
      parts.push("unassigned=true");
    }
    if (state.q) {
      parts.push("q=" + encodeURIComponent(state.q));
    }
    if (state.categoryId) {
      parts.push("category_id=" + encodeURIComponent(state.categoryId));
    }
    if (state.assigneeId) {
      parts.push("assignee_id=" + encodeURIComponent(state.assigneeId));
    }
    if (state.sort && state.sort !== "created_desc") {
      parts.push("sort=" + encodeURIComponent(state.sort));
    }
    return parts.join("&");
  }

  /* Фильтры в адресной строке: ссылку на «свободные новые» можно передать
     коллеге, а кнопка «назад» возвращает прежний срез. Пишем replaceState,
     чтобы не плодить записи истории на каждый keystroke. */
  var FILTER_PARAMS = ["status", "mine", "unassigned", "q", "category_id", "assignee_id", "sort"];

  function writeFiltersUrl() {
    var params = new URLSearchParams(window.location.search);
    FILTER_PARAMS.forEach(function (key) { params.delete(key); });
    if (state.status) { params.set("status", state.status); }
    if (state.onlyMine) { params.set("mine", "true"); }
    if (state.onlyUnassigned) { params.set("unassigned", "true"); }
    if (state.q) { params.set("q", state.q); }
    if (state.categoryId) { params.set("category_id", state.categoryId); }
    if (state.assigneeId) { params.set("assignee_id", state.assigneeId); }
    if (state.sort && state.sort !== "created_desc") { params.set("sort", state.sort); }
    var query = params.toString();
    window.history.replaceState(null, "",
      window.location.pathname + (query ? "?" + query : "") + window.location.hash);
  }

  function readFiltersUrl() {
    var params = new URLSearchParams(window.location.search);
    var status = params.get("status") || "";
    state.status = ["new", "in_progress", "waiting", "closed"].indexOf(status) >= 0 ? status : "";
    state.onlyMine = params.get("mine") === "true";
    state.onlyUnassigned = params.get("unassigned") === "true";
    if (state.onlyMine && state.onlyUnassigned) {
      // Взаимоисключающие флаги: оставляем «мои», как и в обработчике чекбокса.
      state.onlyUnassigned = false;
    }
    state.q = (params.get("q") || "").slice(0, 100);
    state.categoryId = params.get("category_id") || "";
    state.assigneeId = params.get("assignee_id") || "";
    var sort = params.get("sort") || "created_desc";
    state.sort = ["created_desc", "created_asc", "updated_desc"].indexOf(sort) >= 0
      ? sort
      : "created_desc";
  }

  function syncFilterControls() {
    el("only-mine").checked = state.onlyMine;
    el("only-unassigned").checked = state.onlyUnassigned;
    el("pool-q").value = state.q;
    el("pool-category").value = state.categoryId;
    el("pool-assignee").value = state.assigneeId;
    el("pool-sort").value = state.sort;
    renderTabs();
  }

  function reloadPool() {
    state.page = 1;
    writeFiltersUrl();
    return loadPool().catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function renderTabs() {
    var tabs = document.querySelectorAll("[data-tab]");
    Array.prototype.forEach.call(tabs, function (button) {
      var active = button.getAttribute("data-tab") === state.status;
      button.className = "tab px-3 py-1.5 rounded text-sm border " + (
        active ? "bg-slate-900 text-white border-slate-900" : "border-slate-300 hover:bg-slate-100"
      );
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
  }

  function renderList() {
    var list = el("ticket-list");
    clear(list);

    state.tickets.forEach(function (ticket) {
      var row = tag("li", "py-1");
      var button = tag("button", "w-full text-left flex items-start gap-3 rounded px-2 py-1.5 hover:bg-slate-50");
      button.type = "button";

      button.appendChild(tag("span", "shrink-0 mt-0.5 text-xs px-2 py-0.5 rounded-full " +
        statusClasses(ticket.status), statusLabel(ticket.status)));

      var body = tag("span", "min-w-0 flex-1");
      body.appendChild(tag("span", "block font-medium truncate", "№" + ticket.number + " · " + ticket.subject));

      var meta = tag("span", "block text-xs text-slate-500");
      var applicant = ticket.employee || {};
      var assignee = ticket.assignee ? ticket.assignee.full_name : "не назначен";
      meta.textContent = [
        ticket.category ? ticket.category.name : "—",
        applicant.display_name || applicant.username || "—",
        formatDate(ticket.created_at) + (ticket.status === "new" ? " (" + formatAge(ticket.created_at) + ")" : ""),
        "исполнитель: " + assignee
      ].join(" · ");
      body.appendChild(meta);

      button.appendChild(body);
      button.addEventListener("click", function () {
        openTicket(ticket.id);
      });
      if (state.selected === ticket.id) {
        row.className += " bg-blue-50";
        button.insertBefore(tag("span", "shrink-0 text-blue-700 mt-0.5 text-xs", "→"), body);
      }
      row.appendChild(button);
      list.appendChild(row);
    });

    show(el("tickets-empty"), state.tickets.length === 0);
    var pages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
    el("page-info").textContent = "Страница " + state.page + " из " + pages + ", всего " + state.total;
    el("page-prev").disabled = state.page <= 1;
    el("page-next").disabled = state.page >= pages;
    renderTabs();
  }

  function loadPool() {
    return Api.get("/workspace/tickets?" + query()).then(function (page) {
      state.tickets = page.items;
      state.total = page.total;
      renderList();
      if (state.selected) {
        return refreshSelected();
      }
      return null;
    });
  }

  /* -- карточка --------------------------------------------------------- */
  function renderMeta(ticket) {
    var meta = el("detail-meta");
    clear(meta);
    [
      ["Статус", statusLabel(ticket.status)],
      ["Категория", ticket.category ? ticket.category.name : "—"],
      ["Создана", formatDate(ticket.created_at)],
      ["Обновлена", formatDate(ticket.updated_at)],
      ["Закрыта", ticket.closed_at ? formatDate(ticket.closed_at) : "—"],
      ["Отработано", ticket.worked_hours != null ? ticket.worked_hours + " ч" : "—"]
    ].forEach(function (pair) {
      var line = tag("div", "flex gap-2");
      line.appendChild(tag("span", "text-slate-500 w-28 shrink-0", pair[0]));
      line.appendChild(tag("span", "text-slate-800", pair[1]));
      meta.appendChild(line);
    });

    var applicant = el("applicant-details");
    clear(applicant);
    var person = ticket.employee || {};
    [
      ["Сотрудник", person.display_name || person.username || "—", null],
      ["Логин домена", person.username || "—", null],
      ["E-mail", person.email || "не указан", person.email ? "mailto:" + person.email : null],
      ["Телефон", person.phone || "не указан", person.phone ? sipHref(person.phone) : null],
      ["Подразделение", person.department || "—", null]
    ].forEach(function (pair) {
      var line = tag("div", "flex gap-2");
      line.appendChild(tag("span", "text-slate-500 w-36 shrink-0", pair[0]));
      if (pair[2]) {
        var link = tag("a", "text-blue-700 hover:underline", pair[1]);
        link.href = pair[2];
        line.appendChild(link);
      } else {
        line.appendChild(tag("span", "text-slate-800", pair[1]));
      }
      applicant.appendChild(line);
    });
  }

  function renderAssigneeInfo(ticket) {
    var box = el("assignee-current");
    if (!box) {
      return;
    }
    clear(box);
    var person = ticket.assignee || null;
    [
      ["ФИО", person ? person.full_name : "не назначен"],
      ["Логин", person ? person.login : "—"]
    ].forEach(function (pair) {
      var line = tag("div", "flex gap-2");
      line.appendChild(tag("span", "text-slate-500 w-28 shrink-0", pair[0]));
      line.appendChild(tag("span", "text-slate-800", pair[1]));
      box.appendChild(line);
    });
  }

  function renderMessages(ticket) {
    var list = el("detail-messages");
    clear(list);
    var items = ticket.messages || [];

    items.forEach(function (message) {
      var fromStaff = message.author_kind === "user";
      var row = tag("li", "flex items-end gap-2 " + (
        fromStaff ? "justify-end" : "justify-start"
      ));

      var avatar = tag("span", "shrink-0 w-8 h-8 rounded-full flex items-center justify-center text-xs font-semibold " + (
        fromStaff ? "bg-blue-100 text-blue-800" : "bg-slate-200 text-slate-700"
      ), initials(message.author_name));

      var bubble = tag("div", "max-w-[85%] min-w-0");
      var head = tag("div", "text-xs text-slate-500 mb-1 flex flex-wrap gap-2 " + (
        fromStaff ? "justify-end" : "justify-start"
      ));
      head.appendChild(tag("span", "font-medium text-slate-700", message.author_name || "—"));
      head.appendChild(tag("span", null, formatDate(message.created_at)));
      bubble.appendChild(head);
      bubble.appendChild(tag("p", "rounded-2xl px-3 py-2 text-sm whitespace-pre-wrap break-words " + (
        fromStaff ? "bg-blue-600 text-white" : "bg-white border border-slate-200 text-slate-800"
      ), message.body));

      // Файлы сообщения живут в пузыре: скриншот относится к реплике.
      var files = message.attachments || [];
      if (files.length) {
        var attached = tag("div", "mt-1 space-y-1");
        files.forEach(function (file) {
          var line = tag("div", "flex items-center gap-2 text-xs");
          var link = tag("button", "underline hover:no-underline " + (
            fromStaff ? "text-white" : "text-blue-700"
          ), file.filename);
          link.type = "button";
          link.addEventListener("click", function () {
            downloadFile(ticket.id, file.id, file.filename);
          });
          line.appendChild(link);
          line.appendChild(tag("span", fromStaff ? "text-blue-100" : "text-slate-500",
            Api.formatSize(file.size_bytes)));
          attached.appendChild(line);
        });
        bubble.appendChild(attached);
      }

      // Заявитель слева, ИТ-отдел справа — как в обычном чате.
      if (fromStaff) {
        row.appendChild(bubble);
        row.appendChild(avatar);
      } else {
        row.appendChild(avatar);
        row.appendChild(bubble);
      }
      list.appendChild(row);
    });

    var count = el("messages-count");
    if (count) {
      count.textContent = String(items.length);
      show(count, items.length > 0);
    }
    show(el("messages-empty"), items.length === 0);
  }

  function renderDetailTabs() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-detail-tab]"), function (button) {
      var name = button.getAttribute("data-detail-tab") || "ticket";
      var active = name === state.detailTab;
      button.className = "detail-tab px-3 py-1.5 rounded-t text-sm border-b-2 " + (
        active
          ? "border-blue-700 text-blue-800 font-medium"
          : "border-transparent text-slate-500 hover:text-slate-800"
      );
      button.setAttribute("aria-selected", active ? "true" : "false");
      show(document.querySelector('[data-detail-panel="' + name + '"]'), active);
    });
  }

  function renderDetail(ticket) {
    state.ticket = ticket || null;
    show(el("detail-placeholder"), !ticket);
    show(el("detail-body"), Boolean(ticket));
    if (!ticket) {
      return;
    }

    el("detail-subject").textContent = "№" + ticket.number + " · " + ticket.subject;
    renderMeta(ticket);
    el("detail-description").textContent = ticket.description;

    var logs = el("detail-logs");
    clear(logs);
    (ticket.logs || []).forEach(function (entry) {
      logs.appendChild(tag("li", null, formatDate(entry.created_at) + " — " + entry.text));
    });
    show(el("history-empty"), (ticket.logs || []).length === 0);

    renderMessages(ticket);

    var files = el("detail-attachments");
    clear(files);
    var list = ticket.attachments || [];
    show(el("attachments-empty"), list.length === 0);
    list.forEach(function (file) {
      var row = tag("li", "flex items-center gap-2");
      row.appendChild(tag("span", "truncate", file.filename));
      row.appendChild(tag("span", "text-xs text-slate-500 shrink-0", Api.formatSize(file.size_bytes)));
      var button = tag("button", "text-xs px-2 py-1 rounded border border-slate-300 hover:bg-slate-50 shrink-0", "Скачать");
      button.type = "button";
      button.addEventListener("click", function () {
        downloadFile(ticket.id, file.id, file.filename);
      });
      row.appendChild(button);
      files.appendChild(row);
    });

    applyActionState(ticket);
    renderAssigneeInfo(ticket);
    renderAssignees(ticket);
    renderDetailTabs();
  }

  function applyActionState(ticket) {
    var take = el("take");
    var close = el("close");
    var wait = el("wait");
    var reply = el("reply-submit");
    var hours = el("close-hours");

    take.disabled = !canTake(ticket) || state.busy;
    close.disabled = !canClose(ticket) || state.busy;
    if (wait) {
      wait.disabled = !canWait(ticket) || state.busy;
    }
    if (hours) {
      // Часы теперь в диалоге закрытия; прежнее значение подставляем, чтобы
      // при переоткрытии исполнитель видел его и мог поправить. Пока диалог
      // открыт, поле не трогаем: опрос карточки раз в 5 секунд иначе стирал бы
      // уже введённое значение.
      var dialog = el("close-dialog");
      hours.disabled = state.busy;
      if (!dialog || !dialog.open) {
        hours.value = ticket.worked_hours != null
          ? String(ticket.worked_hours).replace(".", ",")
          : "";
      }
    }
    el("reply-body").disabled = !canAnswer(ticket);
    reply.disabled = !canAnswer(ticket) || state.busy;

    var hints = [takeHint(ticket), closeHint(ticket), waitHint(ticket)].filter(function (text) {
      return text;
    });
    var actionsHint = hints.join(" ");
    var replyHint = answerHint(ticket);
    el("actions-hint").textContent = actionsHint;
    el("reply-hint").textContent = replyHint;
    show(el("actions-hint"), Boolean(actionsHint));
    show(el("reply-hint"), Boolean(replyHint));
  }

  function loadAssignees() {
    if (state.assignees) {
      // Список мог быть загружен раньше фильтра пула — наполняем и его.
      fillPoolAssignees(state.assignees);
      return Promise.resolve(state.assignees);
    }
    return Api.get("/workspace/assignees").then(function (items) {
      state.assignees = items;
      // Тот же список нужен фильтру пула «очередь исполнителя».
      fillPoolAssignees(items);
      return items;
    });
  }

  function renderAssignees(ticket) {
    var select = el("assignee-select");
    var button = el("assign");
    if (!select || !button) {
      return;
    }

    clear(select);
    var allowed = canAssign(ticket);
    select.dataset.assigneeId = ticket.assignee_id || "";
    select.disabled = !allowed || state.busy;
    button.disabled = true;
    el("assign-hint").textContent = assignHint(ticket);
    if (!allowed) {
      return;
    }

    loadAssignees().then(function (items) {
      // Пока шёл запрос, инженер мог открыть другую заявку.
      if (state.selected !== ticket.id) {
        return;
      }
      clear(select);
      items.forEach(function (user) {
        var option = document.createElement("option");
        option.value = user.id;
        option.textContent = user.full_name + " (" + user.login + ")";
        if (ticket.assignee_id === user.id) {
          option.selected = true;
        }
        select.appendChild(option);
      });
      select.disabled = state.busy;
      button.disabled = state.busy || !select.value || select.value === select.dataset.assigneeId;
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  function assignTicket() {
    if (!state.selected) {
      return Promise.resolve(null);
    }
    var select = el("assignee-select");
    var assigneeId = select.value;
    if (!assigneeId) {
      return Promise.resolve(null);
    }

    var button = el("assign");
    button.disabled = true;
    return Api.postJson(
      "/workspace/tickets/" + encodeURIComponent(state.selected) + "/assign",
      { assignee_id: assigneeId }
    ).then(function (ticket) {
      state.selected = ticket.id;
      state.detailEtag = null;
      renderDetail(ticket);
      syncPolling(ticket);
      notice("Заявка передана исполнителю", null);
      return loadPool();
    }).catch(function (error) {
      notice(error.message, "error");
      return refreshSelected();
    });
  }

  /* -- создание заявки от имени сотрудника ----------------------------- */
  var initiatorSearchTimer = null;
  // Номер последнего запроса: ответы приходят не по порядку, устаревший
  // не должен перезаписывать свежий список (и сбрасывать выбор).
  var initiatorRequestSeq = 0;

  function loadCreateCategories() {
    return Api.get("/categories").then(function (categories) {
      state.categories = categories;
      var select = el("create-category");
      clear(select);
      var placeholder = tag("option", null, "Выберите категорию");
      placeholder.value = "";
      select.appendChild(placeholder);
      categories.forEach(function (category) {
        var option = tag("option", null, category.name);
        option.value = category.id;
        select.appendChild(option);
      });
      fillPoolCategories(categories);
      syncCreateSubmit();
      syncCreateCategoryHint();
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  /* -- счётчики и подсказки формы создания -------------------------------- */
  function syncCreateCounters() {
    var subject = el("create-subject");
    var description = el("create-description");
    if (subject) {
      el("create-subject-count").textContent = subject.value.length + " / 200";
    }
    if (description) {
      el("create-description-count").textContent = description.value.length + " / 10000";
    }
  }

  function syncCreateCategoryHint() {
    var hint = el("create-category-hint");
    if (!hint) {
      return;
    }
    var id = el("create-category").value;
    var category = (state.categories || []).filter(function (item) {
      return item.id === id;
    })[0];
    var text = category && category.description ? category.description : "";
    hint.textContent = text;
    show(hint, Boolean(text));
  }

  /* -- фильтры пула: те же справочники, что и в форме --------------------- */
  function fillPoolCategories(categories) {
    var select = el("pool-category");
    if (!select) {
      return;
    }
    clear(select);
    var all = tag("option", null, "Все категории");
    all.value = "";
    select.appendChild(all);
    categories.forEach(function (category) {
      var option = tag("option", null, category.name);
      option.value = category.id;
      select.appendChild(option);
    });
    select.value = state.categoryId;
  }

  function fillPoolAssignees(items) {
    var select = el("pool-assignee");
    if (!select) {
      return;
    }
    clear(select);
    var all = tag("option", null, "Любой исполнитель");
    all.value = "";
    select.appendChild(all);
    items.forEach(function (user) {
      var option = tag("option", null, user.full_name);
      option.value = user.id;
      select.appendChild(option);
    });
    select.value = state.assigneeId;
  }

  function searchInitiators(query) {
    var path = "/workspace/initiators";
    if (query) {
      path += "?q=" + encodeURIComponent(query);
    }
    var seq = ++initiatorRequestSeq;
    return Api.get(path).then(function (items) {
      if (seq !== initiatorRequestSeq) {
        return;
      }
      var select = el("initiator-select");
      // Селект наполняется по мере поиска: держать его disabled нельзя.
      select.disabled = false;
      clear(select);
      var placeholder = tag("option", null, "Выберите сотрудника");
      placeholder.value = "";
      select.appendChild(placeholder);
      items.forEach(function (employee) {
        var option = tag("option", null, employee.display_name + " (" + employee.username + ")");
        option.value = employee.id;
        select.appendChild(option);
      });
      if (!items.length) {
        var empty = tag("option", null, "Никого не нашли");
        empty.value = "";
        select.appendChild(empty);
      }
      syncCreateSubmit();
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  function onInitiatorSearchInput() {
    window.clearTimeout(initiatorSearchTimer);
    initiatorSearchTimer = window.setTimeout(function () {
      var query = el("initiator-search").value.trim();
      searchInitiators(query);
    }, 300);
  }

  function syncCreateSubmit() {
    var submit = el("create-submit");
    if (!submit) {
      return;
    }
    var ready = Boolean(
      el("initiator-select").value &&
        el("create-subject").value.trim() &&
        el("create-description").value.trim() &&
        el("create-category").value
    );
    submit.disabled = state.busy || !ready;
  }

  function submitCreateTicket(event) {
    event.preventDefault();
    var employeeId = el("initiator-select").value;
    var subject = el("create-subject").value.trim();
    var description = el("create-description").value.trim();
    var categoryId = el("create-category").value;
    var file = el("create-file").files[0] || null;

    if (!employeeId || !subject || !description || !categoryId) {
      notice("Заполните инициатора, тему, описание и категорию.", "error");
      return Promise.resolve(null);
    }

    var problem = Api.validateFile(file);
    if (problem) {
      el("create-status").textContent = problem;
      return Promise.resolve(null);
    }

    var button = el("create-submit");
    button.disabled = true;
    el("create-status").textContent = "Отправляем…";

    return Api.postMultipart("/workspace/tickets", {
      employee_id: employeeId,
      subject: subject,
      description: description,
      category_id: categoryId
    }, file).then(function (ticket) {
      el("create-form").reset();
      syncCreateCounters();
      syncCreateCategoryHint();
      // Список инициаторов возвращаем к полному, чтобы следующую заявку
      // можно было создать без повторного поиска.
      searchInitiators("");
      el("create-status").textContent = "Заявка №" + ticket.number + " создана";
      notice("Заявка от имени сотрудника отправлена.", null);
      // Карточку открываем сразу: инженер обычно отвечает на неё же, а не
      // ищет созданную заявку в пуле (как уже делает портал заявителя).
      state.selected = ticket.id;
      state.detailTab = "ticket";
      state.detailEtag = null;
      renderDetail(ticket);
      syncPolling(ticket);
      updateTicketUrl(ticket.id);
      return loadPool();
    }).catch(function (error) {
      el("create-status").textContent = "";
      notice(error.message, "error");
      return null;
    }).finally(function () {
      button.disabled = false;
      syncCreateSubmit();
    });
  }

  function fetchDetail(ticketId) {
    // Условный GET: если карточка не менялась, сервер отвечает 304 без тела,
    // и мы не перерисовываем ни переписку, ни поля формы.
    return Api.getConditional(
      "/workspace/tickets/" + encodeURIComponent(ticketId),
      state.selected === ticketId ? state.detailEtag : null
    ).then(function (result) {
      if (state.selected !== ticketId) {
        return null;
      }
      state.detailEtag = result.etag;
      if (result.notModified) {
        syncPolling(state.ticket);
        return state.ticket;
      }
      renderDetail(result.data);
      syncPolling(result.data);
      return result.data;
    });
  }

  /* -- прямая ссылка ?ticket= и ?new=1&initiator= ------------------------- */
  var UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

  function ticketIdFromUrl() {
    var id = new URLSearchParams(window.location.search).get("ticket");
    return id && UUID_PATTERN.test(id) ? id : null;
  }

  // Текущая заявка живёт в адресной строке, чтобы ссылку можно было скопировать:
  // replaceState не создаёт записи истории, кнопки «назад/вперёд» не трогает.
  function updateTicketUrl(ticketId) {
    var params = new URLSearchParams(window.location.search);
    if (ticketId) {
      params.set("ticket", ticketId);
    } else {
      params.delete("ticket");
    }
    var query = params.toString();
    window.history.replaceState(null, "",
      window.location.pathname + (query ? "?" + query : "") + window.location.hash);
  }

  /*
   * Переход из телефонного справочника: ссылка вида
   * /workspace?new=1&initiator=<uuid> открывает форму заявки с уже выбранным
   * инициатором. Инженер нашёл человека в справочнике и сразу заводит заявку
   * от его имени — вместо ручного поиска по ФИО (где легко взять тёзку).
   */
  function newTicketRequest() {
    var params = new URLSearchParams(window.location.search);
    var initiator = (params.get("initiator") || "").trim();
    if (params.get("new") !== "1" || !UUID_PATTERN.test(initiator)) {
      return null;
    }
    return initiator;
  }

  // Параметры разовые: форма уже заполнена, и обновление страницы не должно
  // снова выставлять выбор или скроллить к форме.
  function clearNewTicketRequest() {
    var params = new URLSearchParams(window.location.search);
    params.delete("new");
    params.delete("initiator");
    var query = params.toString();
    window.history.replaceState(null, "",
      window.location.pathname + (query ? "?" + query : "") + window.location.hash);
  }

  function showInitiator(person) {
    el("initiator-search").value = person.display_name || person.username;
    var select = el("initiator-select");
    select.disabled = false;
    clear(select);
    var placeholder = tag("option", null, "Выберите сотрудника");
    placeholder.value = "";
    select.appendChild(placeholder);
    var option = tag("option", null, person.display_name + " (" + person.username + ")");
    option.value = person.id;
    select.appendChild(option);
    select.value = person.id;
    syncCreateSubmit();

    var form = el("create-form");
    if (form && form.scrollIntoView) {
      form.scrollIntoView({ block: "start", behavior: "smooth" });
    }
    el("create-subject").focus();
    notice("Инициатор: " + person.display_name + ". Заполните тему и описание.");
  }

  function applyNewTicketRequest() {
    var id = newTicketRequest();
    if (!id) {
      return Promise.resolve(null);
    }
    clearNewTicketRequest();
    return Api.get("/workspace/initiators?employee_id=" + encodeURIComponent(id)).then(function (items) {
      var person = items && items.length ? items[0] : null;
      if (!person) {
        // Карточку могли деактивировать, пока ссылка была открыта.
        notice("Сотрудник не найден в активном справочнике — выберите инициатора вручную.", "error");
        return null;
      }
      showInitiator(person);
      return person;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function refreshSelected() {
    if (!state.selected) {
      return Promise.resolve(null);
    }
    return fetchDetail(state.selected).catch(function (error) {
      // Удалённая заявка: закрываем карточку и убираем мёртвую ссылку.
      if (error.status === 404 || error.status === 403) {
        state.selected = null;
        state.detailEtag = null;
        renderDetail(null);
        updateTicketUrl(null);
      }
    });
  }

  function openTicket(ticketId) {
    if (state.selected !== ticketId) {
      // Другая заявка открывается на первом разделе, а не там, где остался
      // предыдущий тикет.
      state.detailTab = "ticket";
      // Метка прежней карточки не годится: иначе первый запрос ушёл бы с чужим
      // If-None-Match и мог получить 304 вместо тела.
      state.detailEtag = null;
    }
    state.selected = ticketId;
    updateTicketUrl(ticketId);
    return fetchDetail(ticketId).catch(function (error) {
      notice(error.message, "error");
      stopPolling();
      if (error.status === 403 || error.status === 404) {
        state.selected = null;
        state.detailEtag = null;
        renderDetail(null);
        updateTicketUrl(null);
      }
    });
  }

  /* -- опрос ------------------------------------------------------------ */
  function syncPolling(ticket) {
    if (ticket && ticket.status !== "closed") {
      startPolling();
    } else {
      stopPolling();
    }
  }

  function startPolling() {
    if (state.timer || document.hidden) {
      return;
    }
    state.timer = window.setInterval(function () {
      if (document.hidden) {
        return;
      }
      state.tick += 1;
      refreshSelected().catch(function () { /* догоним следующим циклом */ });
      if (state.tick % LIST_EVERY_TICKS === 0) {
        loadPool().catch(function () { /* список не критичен для чата */ });
      }
    }, POLL_INTERVAL_MS);
  }

  function stopPolling() {
    if (state.timer) {
      window.clearInterval(state.timer);
      state.timer = null;
    }
  }

  /* -- действия --------------------------------------------------------- */
  function runAction(promise, successText) {
    state.busy = true;
    ["take", "close", "wait", "close-hours", "reply-submit", "assign"].forEach(function (id) {
      var node = el(id);
      if (node) {
        node.disabled = true;
      }
    });
    return promise.then(function (ticket) {
      state.selected = ticket.id;
      // Ответ на мутацию не несёт ETag: следующий опрос обязан получить тело.
      state.detailEtag = null;
      renderDetail(ticket);
      // Закрытая заявка больше не опрашивается, даже если список не догрузится.
      syncPolling(ticket);
      notice(successText, null);
      return loadPool();
    }).catch(function (error) {
      notice(error.message, "error");
      return refreshSelected();
    }).finally(function () {
      state.busy = false;
      // Карточка отрисована, пока busy был true; без повторного применения
      // состояния кнопки остались бы заблокированными до следующего опроса.
      if (state.ticket) {
        applyActionState(state.ticket);
      }
    });
  }

  function takeTicket() {
    if (!state.selected) {
      return Promise.resolve(null);
    }
    return runAction(
      Api.postJson("/workspace/tickets/" + encodeURIComponent(state.selected) + "/take", {}),
      "Заявка взята в работу"
    );
  }

  /* -- ожидание заявителя -------------------------------------------------- */
  function waitTicket() {
    if (!state.selected) {
      return Promise.resolve(null);
    }
    return runAction(
      Api.postJson("/workspace/tickets/" + encodeURIComponent(state.selected) + "/waiting", {}),
      "Заявка отмечена как ожидающая заявителя"
    );
  }

  /* -- закрытие с подтверждением ----------------------------------------- */
  function openCloseDialog() {
    if (!state.selected) {
      return;
    }
    var dialog = el("close-dialog");
    el("close-dialog-ticket").textContent = el("detail-subject").textContent;
    el("close-dialog-error").textContent = "";
    // Часы уже подставлены в applyActionState (прежнее значение при переоткрытии).
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
    el("close-hours").focus();
  }

  function hideCloseDialog() {
    var dialog = el("close-dialog");
    if (typeof dialog.close === "function") {
      dialog.close();
    } else {
      dialog.removeAttribute("open");
    }
  }

  function closeTicket(withHours) {
    if (!state.selected) {
      return Promise.resolve(null);
    }
    var body = {};
    if (withHours) {
      // Допускаем «1,5» и «1.5»; целое и до двух знаков после запятой —
      // серверный лимит NUMERIC(6,2) (до 9999.99).
      var raw = el("close-hours").value.trim().replace(",", ".");
      if (raw) {
        if (!/^\d+(\.\d{1,2})?$/.test(raw) || Number(raw) > 9999.99) {
          el("close-dialog-error").textContent =
            "Часы: число от 0 до 9999,99, не более двух знаков после запятой";
          return Promise.resolve(null);
        }
        body.worked_hours = Number(raw);
      }
    }
    hideCloseDialog();
    return runAction(
      Api.postJson("/workspace/tickets/" + encodeURIComponent(state.selected) + "/close", body),
      "Заявка закрыта"
    );
  }

  function sendReply(event) {
    event.preventDefault();
    var ticketId = state.selected;
    if (!ticketId) {
      return Promise.resolve(null);
    }
    var body = el("reply-body").value.trim();
    if (!body) {
      notice("Введите текст ответа", "error");
      return Promise.resolve(null);
    }
    var fileInput = el("reply-file");
    var file = (fileInput && fileInput.files[0]) || null;
    var fileProblem = Api.validateFile(file);
    if (fileProblem) {
      notice(fileProblem, "error");
      return Promise.resolve(null);
    }

    var button = el("reply-submit");
    button.disabled = true;
    var path = "/workspace/tickets/" + encodeURIComponent(ticketId) + "/messages";
    // Ключ идемпотентности: один на попытку отправки, живёт до успеха —
    // ретрай после таймаута вернёт то же сообщение вместо дубля.
    if (!state.replyKey || state.replyKeyTicket !== ticketId) {
      state.replyKey = Api.idempotencyKey();
      state.replyKeyTicket = ticketId;
    }
    var idempotency = { "Idempotency-Key": state.replyKey };
    // С файлом — multipart, без файла — прежний JSON: сервер принимает оба.
    var request = file
      ? Api.postMultipart(path, { body: body }, file, undefined, idempotency)
      : Api.postJson(path, { body: body }, idempotency);

    return request
      .then(function () {
        state.replyKey = null;
        state.replyKeyTicket = null;
        el("reply-body").value = "";
        clearReplyFile();
        notice("Ответ отправлен заявителю", null);
        return refreshSelected().then(function () {
          return loadPool();
        });
      })
      .catch(function (error) {
        notice(error.message, "error");
        return refreshSelected();
      })
      .finally(function () {
        button.disabled = false;
      });
  }

  /* -- файл к ответу ------------------------------------------------------ */
  function clearReplyFile() {
    var input = el("reply-file");
    if (input) {
      input.value = "";
    }
    show(el("reply-file-info"), false);
    var name = el("reply-file-name");
    if (name) {
      name.textContent = "";
    }
  }

  function onReplyFileChange() {
    var input = el("reply-file");
    var file = (input && input.files[0]) || null;
    if (!file) {
      clearReplyFile();
      return;
    }
    var problem = Api.validateFile(file);
    if (problem) {
      notice(problem, "error");
      clearReplyFile();
      return;
    }
    el("reply-file-name").textContent = file.name + " · " + Api.formatSize(file.size);
    show(el("reply-file-info"), true);
  }

  function downloadFile(ticketId, attachmentId, name) {
    return Api.downloadBlob(
      "/tickets/" + encodeURIComponent(ticketId) + "/attachments/" + encodeURIComponent(attachmentId),
      name
    ).then(function (payload) {
      Api.saveBlob(payload.blob, payload.name);
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  /* -- сессия ----------------------------------------------------------- */
  function requireStaff() {
    return Api.get("/auth/me").then(function (me) {
      if (!me || me.kind !== "user") {
        Api.clearToken();
        return showGate("На этой странице работает только ИТ-отдел. Войдите локальной учётной записью.");
      }
      state.me = me;
      el("who").textContent = me.name;
      el("role").textContent = me.role === "admin" ? "администратор" : "инженер";
      show(el("admin-link"), me.role === "admin");
      show(el("gate"), false);
      return me;
    }).catch(function (error) {
      showGate(error.message || "Нужен локальный вход в ИТ-отдел");
      return null;
    });
  }

  function showGate(message) {
    stopPolling();
    state.me = null;
    state.selected = null;
    state.detailEtag = null;
    updateTicketUrl(null);
    renderDetail(null);
    var list = el("ticket-list");
    if (list) {
      clear(list);
    }
    if (el("who")) {
      el("who").textContent = "";
    }
    show(el("admin-link"), false);
    show(el("gate"), true);
    var gateError = el("gate-error");
    if (gateError) {
      gateError.textContent = message;
    }
  }

  /* -- страница входа --------------------------------------------------- */
  function startLoginPage() {
    var form = el("login-form");
    var errorBox = el("login-error");
    var noteBox = el("login-note");

    function showBox(node, text) {
      node.textContent = text || "";
      show(node, Boolean(text));
    }

    function redirect() {
      window.location.replace("/workspace");
    }

    showBox(noteBox, "");
    if (Api.getToken()) {
      Api.get("/auth/me").then(function (me) {
        if (me && me.kind === "user") {
          showBox(noteBox, "Вы уже вошли как " + me.name + ", переходим…");
          window.setTimeout(redirect, REDIRECT_MS);
        } else {
          Api.clearToken();
        }
      }).catch(function () {
        Api.clearToken();
      });
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var login = el("login").value.trim();
      var password = el("password").value;
      if (!login || !password) {
        showBox(errorBox, "Заполните логин и пароль");
        return Promise.resolve(null);
      }

      var button = el("login-submit");
      button.disabled = true;
      showBox(errorBox, "");

      return Api.postForm("/auth/login", { username: login, password: password }).then(function (token) {
        Api.setToken(token.access_token);
        return Api.get("/auth/me");
      }).then(function (me) {
        if (!me || me.kind !== "user") {
          // Доменный токен заявителя не годится: права проверяются локальной базой.
          Api.clearToken();
          throw new Api.ApiError("Эта учётная запись не относится к ИТ-отделу", 403, null);
        }
        showBox(noteBox, "Вход выполнен, открываем рабочее место…");
        window.setTimeout(redirect, REDIRECT_MS);
      }).catch(function (error) {
        showBox(errorBox, error.message || "Не удалось войти");
        el("password").value = "";
      }).finally(function () {
        button.disabled = false;
      });
    });
  }

  /* -- страница пула ---------------------------------------------------- */
  function startPoolPage() {
    // Срез пула мог прийти в ссылке: восстанавливаем его до первой загрузки.
    readFiltersUrl();
    syncFilterControls();

    Array.prototype.forEach.call(document.querySelectorAll("[data-tab]"), function (button) {
      button.addEventListener("click", function () {
        state.status = button.getAttribute("data-tab") || "";
        reloadPool();
      });
    });

    Array.prototype.forEach.call(document.querySelectorAll("[data-detail-tab]"), function (button) {
      button.addEventListener("click", function () {
        state.detailTab = button.getAttribute("data-detail-tab") || "ticket";
        renderDetailTabs();
      });
    });

    var mine = el("only-mine");
    var unassigned = el("only-unassigned");
    // Комбинация «мои» + «свободные» пуста по определению, поэтому флаги
    // взаимоисключающие: иначе инженер видит пустой список без объяснений.
    mine.addEventListener("change", function () {
      state.onlyMine = mine.checked;
      if (mine.checked) {
        unassigned.checked = false;
        state.onlyUnassigned = false;
      }
      reloadPool();
    });
    unassigned.addEventListener("change", function () {
      state.onlyUnassigned = unassigned.checked;
      if (unassigned.checked) {
        mine.checked = false;
        state.onlyMine = false;
      }
      reloadPool();
    });

    el("page-prev").addEventListener("click", function () {
      if (state.page > 1) {
        state.page -= 1;
        loadPool().catch(function (error) { notice(error.message, "error"); });
      }
    });
    el("page-next").addEventListener("click", function () {
      state.page += 1;
      loadPool().catch(function (error) { notice(error.message, "error"); });
    });
    el("refresh").addEventListener("click", function () {
      loadPool().then(function () { notice("Список обновлён", null); })
        .catch(function (error) { notice(error.message, "error"); });
    });
    el("logout").addEventListener("click", function () {
      stopPolling();
      Api.clearToken();
      window.location.assign("/workspace/login");
    });
    el("take").addEventListener("click", takeTicket);
    el("wait").addEventListener("click", waitTicket);
    el("close").addEventListener("click", openCloseDialog);
    el("close-form").addEventListener("submit", function (event) {
      event.preventDefault();
      closeTicket(true);
    });
    el("close-without-hours").addEventListener("click", function () {
      closeTicket(false);
    });
    el("close-cancel").addEventListener("click", hideCloseDialog);
    el("assign").addEventListener("click", assignTicket);
    el("assignee-select").addEventListener("change", function () {
      var select = el("assignee-select");
      el("assign").disabled = state.busy || !select.value || select.value === select.dataset.assigneeId;
    });
    el("reply-form").addEventListener("submit", sendReply);
    el("reply-file").addEventListener("change", onReplyFileChange);
    el("reply-file-clear").addEventListener("click", clearReplyFile);
    el("create-form").addEventListener("submit", submitCreateTicket);
    el("initiator-search").addEventListener("input", onInitiatorSearchInput);
    el("initiator-select").addEventListener("change", syncCreateSubmit);
    ["create-subject", "create-description"].forEach(function (id) {
      el(id).addEventListener("input", function () {
        syncCreateSubmit();
        syncCreateCounters();
      });
    });
    el("create-category").addEventListener("change", function () {
      syncCreateSubmit();
      syncCreateCategoryHint();
    });
    syncCreateCounters();

    /* -- поиск и фильтры пула ------------------------------------------- */
    var poolSearchTimer = null;
    el("pool-filters").addEventListener("submit", function (event) {
      event.preventDefault();
      state.q = el("pool-q").value.trim();
      reloadPool();
    });
    el("pool-q").addEventListener("input", function () {
      window.clearTimeout(poolSearchTimer);
      poolSearchTimer = window.setTimeout(function () {
        state.q = el("pool-q").value.trim();
        reloadPool();
      }, 300);
    });
    el("pool-category").addEventListener("change", function () {
      state.categoryId = el("pool-category").value;
      reloadPool();
    });
    el("pool-assignee").addEventListener("change", function () {
      state.assigneeId = el("pool-assignee").value;
      reloadPool();
    });
    el("pool-sort").addEventListener("change", function () {
      state.sort = el("pool-sort").value;
      reloadPool();
    });
    el("pool-reset").addEventListener("click", function () {
      state.q = "";
      state.categoryId = "";
      state.assigneeId = "";
      state.sort = "created_desc";
      state.status = "";
      state.onlyMine = false;
      state.onlyUnassigned = false;
      syncFilterControls();
      reloadPool();
    });

    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        stopPolling();
        return;
      }
      if (!state.me) {
        return;
      }
      // Возврат на вкладку: и список, и открытая карточка могли устареть.
      loadPool().catch(function () { /* догоним */ });
      if (state.selected) {
        refreshSelected().catch(function () { /* догоним */ });
      }
    });
    window.addEventListener("pagehide", stopPolling);

    requireStaff().then(function (me) {
      if (!me) {
        return null;
      }
      // Справочники формы — только после проверки сессии: на гейте
      // лишний 401 не нужен. Ждём их целиком: автоподстановка инициатора из
      // ссылки обязана идти после searchInitiators(""), иначе ответ списка
      // перезаписал бы выбор.
      return Promise.all([
        loadCreateCategories(),
        searchInitiators(""),
        // Список исполнителей нужен и фильтру пула, и передаче заявки.
        loadAssignees().catch(function () { return null; })
      ]).then(function () {
        return loadPool().catch(function (error) {
          notice(error.message, "error");
          return null;
        });
      }).then(function () {
        // Прямая ссылка из письма: после входа сразу открываем заявку.
        var id = ticketIdFromUrl();
        if (id && state.selected !== id) {
          return openTicket(id);
        }
        return null;
      }).then(applyNewTicketRequest);
    });
  }

  Api.on("onUnauthorized", function () {
    stopPolling();
    if (el("gate")) {
      showGate("Сессия истекла, войдите заново.");
    }
  });

  function boot() {
    var page = document.body.getAttribute("data-workspace-page");
    if (page === "login") {
      startLoginPage();
    } else {
      startPoolPage();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  return {
    POLL_INTERVAL_MS: POLL_INTERVAL_MS,
    LIST_EVERY_TICKS: LIST_EVERY_TICKS,
    canTake: canTake,
    canClose: canClose,
    canWait: canWait,
    canAnswer: canAnswer,
    takeHint: takeHint,
    closeHint: closeHint,
    waitHint: waitHint,
    answerHint: answerHint,
    statusLabel: statusLabel,
    state: function () {
      return state;
    }
  };
})();
