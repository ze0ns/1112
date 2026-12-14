/*
 * Логика страницы заявителя: список своих заявок, создание, карточка с
 * перепиской и вложениями, опрос обновлений каждые 5 секунд.
 *
 * Карточка заявки повторяет рабочее место ИТ-отдела: вкладки «Заявка |
 * Заявитель | Исполнитель | История», выделенное описание и переписка
 * в виде чата. Отличия только в правах: заявитель не берёт заявку в работу,
 * не закрывает её и не передаёт исполнителю.
 *
 * Все данные из API попадают в DOM только через textContent: присваивание
 * внутреннего HTML пользовательским строкам запрещено (тема и сообщения — ввод
 * человека), иначе заявка «<img src=x onerror=…>» станет кодом на странице.
 */
var HelpdeskUser = (function () {
  "use strict";

  var POLL_INTERVAL_MS = 5000;
  var LIST_EVERY_TICKS = 3;
  var PAGE_SIZE = 20;

  var state = {
    me: null,
    categories: [],
    tickets: [],
    total: 0,
    page: 1,
    status: "",
    selected: null,
    // Последняя отрисованная карточка: на 304 тело не приходит, а состояние
    // (в том числе признак «опрашивать ли дальше») нужно сохранить.
    ticket: null,
    // ETag открытой карточки: опрос шлёт If-None-Match и на 304 не перерисовывает.
    detailEtag: null,
    tick: 0,
    pollTimer: null,
    busy: false,
    detailTab: "ticket",
    // Ключ идемпотентности черновика ответа: живёт до успешной отправки,
    // чтобы ретрай после таймаута не создал дубль. Смена тикета — новый ключ.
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
    clear(box);
    box.textContent = text;
    box.className = "text-sm rounded px-3 py-2 " + (
      tone === "error"
        ? "bg-red-50 text-red-800 border border-red-200"
        : "bg-emerald-50 text-emerald-800 border border-emerald-200"
    );
    box.classList.remove("hidden");
    window.clearTimeout(noticeTimer);
    noticeTimer = null;
    // Ошибка не прячется по таймеру: её нужно успеть прочитать и понять, что
    // делать. Успех — короткое подтверждение, оно исчезает само.
    if (text && tone === "error") {
      return;
    }
    noticeTimer = window.setTimeout(function () {
      box.classList.add("hidden");
    }, 6000);
  }

  var STATUS_LABELS = {
    new: "Новая",
    in_progress: "В работе",
    waiting: "Ждёт вашего ответа",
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

  function meName() {
    return state.me ? state.me.name : "";
  }

  /* -- список заявок ---------------------------------------------------- */
  function renderTabs() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-tab]"), function (button) {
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

      var badge = tag("span", "shrink-0 mt-0.5 text-xs px-2 py-0.5 rounded-full " + statusClasses(ticket.status),
        statusLabel(ticket.status));
      var body = tag("span", "min-w-0 flex-1");
      body.appendChild(tag("span", "block font-medium truncate", "№" + ticket.number + " · " + ticket.subject));
      var meta = tag("span", "block text-xs text-slate-500");
      meta.textContent = [
        ticket.category ? ticket.category.name : "без категории",
        formatDate(ticket.created_at) + (ticket.status === "new" ? " (" + formatAge(ticket.created_at) + ")" : ""),
        ticket.assignee ? "исполнитель: " + ticket.assignee.full_name : "исполнитель не назначен"
      ].join(" · ");
      body.appendChild(meta);

      button.appendChild(badge);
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

  function loadTickets() {
    var query = "/tickets/my?page=" + encodeURIComponent(state.page) +
      "&size=" + encodeURIComponent(PAGE_SIZE);
    if (state.status) {
      query += "&status=" + encodeURIComponent(state.status);
    }
    return Api.get(query).then(function (page) {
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
      ["Закрыта", ticket.closed_at ? formatDate(ticket.closed_at) : "—"]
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

    el("assign-hint").textContent = person
      ? "Заявку ведёт ИТ-отдел. Передать её другому исполнителю может инженер или администратор."
      : "Исполнитель ещё не назначен: заявку возьмёт свободный инженер ИТ-отдела.";
    show(el("assign-hint"), true);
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

      // Файлы сообщения — здесь же, в пузыре: скриншот относится к реплике,
      // а не к общему списку вложений заявки.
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

      // ИТ-отдел справа, заявитель слева — как в обычном чате.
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

  function renderAttachments(ticket) {
    var list = el("detail-attachments");
    clear(list);
    var files = ticket.attachments || [];
    show(el("attachments-empty"), files.length === 0);
    files.forEach(function (file) {
      var row = tag("li", "flex items-center gap-2");
      row.appendChild(tag("span", "truncate", file.filename));
      row.appendChild(tag("span", "text-xs text-slate-500 shrink-0", Api.formatSize(file.size_bytes)));
      var button = tag("button", "text-xs px-2 py-1 rounded border border-slate-300 hover:bg-slate-50 shrink-0",
        "Скачать");
      button.type = "button";
      button.addEventListener("click", function () {
        downloadFile(ticket.id, file.id, file.filename);
      });
      row.appendChild(button);
      list.appendChild(row);
    });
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

  function applyActionState(ticket) {
    var reply = el("reply-submit");
    var reload = el("reload");
    el("reply-body").disabled = state.busy;
    reply.disabled = state.busy;
    if (reload) {
      reload.disabled = state.busy;
    }

    // Заявитель может писать всегда: сообщение по закрытой заявке возвращает
    // её в работу (правило сервиса сообщений), поэтому кнопка не блокируется.
    var hint = "";
    if (ticket.status === "closed") {
      hint = "Заявка закрыта. Новое сообщение вернёт её в работу.";
    } else if (ticket.status === "waiting") {
      hint = "ИТ-отдел ждёт вашего ответа: сообщение вернёт заявку в работу.";
    }
    el("reply-hint").textContent = hint;
    show(el("reply-hint"), Boolean(hint));
    show(el("actions-hint"), false);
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
    renderAttachments(ticket);
    renderAssigneeInfo(ticket);
    applyActionState(ticket);
    renderDetailTabs();
  }

  function fetchDetail(ticketId) {
    // Условный GET: неизменившаяся карточка приходит как 304 без тела.
    return Api.getConditional(
      "/tickets/" + encodeURIComponent(ticketId),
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

  /* -- прямая ссылка ?ticket= --------------------------------------------- */
  var TICKET_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

  function ticketIdFromUrl() {
    var id = new URLSearchParams(window.location.search).get("ticket");
    return id && TICKET_ID_PATTERN.test(id) ? id : null;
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

  function refreshSelected() {
    if (state.selected) {
      return fetchDetail(state.selected).catch(function (error) {
        // Заявка удалена или чужая: закрываем карточку и убираем мёртвую
        // ссылку из адресной строки.
        if (error.status === 404 || error.status === 403) {
          state.selected = null;
          state.detailEtag = null;
          renderDetail(null);
          updateTicketUrl(null);
        }
      });
    }
    return Promise.resolve(null);
  }

  function openTicket(ticketId) {
    if (state.selected !== ticketId) {
      state.detailTab = "ticket";
      // Метка прежней карточки не годится для новой заявки.
      state.detailEtag = null;
    }
    state.selected = ticketId;
    updateTicketUrl(ticketId);
    el("create-status").textContent = "";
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

  /* -- опрос обновлений ------------------------------------------------- */
  function syncPolling(ticket) {
    // Закрытая заявка не меняется сама: опрос нужен, только пока в работе.
    if (ticket && ticket.status !== "closed") {
      startPolling();
    } else {
      stopPolling();
    }
  }

  function startPolling() {
    if (state.pollTimer || document.hidden) {
      return;
    }
    state.pollTimer = window.setInterval(function () {
      if (document.hidden) {
        return;
      }
      state.tick += 1;
      refreshSelected().catch(function () { /* догоним следующим циклом */ });
      if (state.tick % LIST_EVERY_TICKS === 0) {
        loadTickets().catch(function () { /* список не критичен для чата */ });
      }
    }, POLL_INTERVAL_MS);
  }

  function stopPolling() {
    if (state.pollTimer) {
      window.clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  /* -- создание и ответ ------------------------------------------------- */
  function validateForm(subject, description, file) {
    if (!subject || subject.trim().length < 3) {
      return "Тема должна содержать минимум 3 символа";
    }
    if (subject.trim().length > 200) {
      return "Тема не длиннее 200 символов";
    }
    if (!description || !description.trim()) {
      return "Опишите проблему";
    }
    if (!el("category").value) {
      return "Выберите категорию";
    }
    var fileError = Api.validateFile(file);
    if (fileError) {
      return fileError;
    }
    return null;
  }

  function submitTicket(event) {
    event.preventDefault();
    var subject = el("subject").value;
    var description = el("description").value;
    var file = el("file").files[0] || null;
    var problem = validateForm(subject, description, file);
    el("file-error").textContent = problem && file ? problem : "";

    if (problem) {
      notice(problem, "error");
      return Promise.resolve(null);
    }

    var button = el("create-submit");
    button.disabled = true;
    el("create-status").textContent = "Отправляем…";

    return Api.postMultipart("/tickets", {
      subject: subject.trim(),
      description: description.trim(),
      category_id: el("category").value
    }, file).then(function (ticket) {
      el("create-form").reset();
      el("category").value = "";
      syncCounters();
      syncCategoryHint();
      state.page = 1;
      state.status = "";
      el("create-status").textContent = "Заявка №" + ticket.number + " «" + (ticket.subject || "") + "» создана";
      notice("Заявка отправлена, ИТ-отдел уведомлён.", null);
      state.selected = ticket.id;
      state.detailTab = "ticket";
      state.detailEtag = null;
      renderDetail(ticket);
      syncPolling(ticket);
      return loadTickets();
    }).catch(function (error) {
      el("create-status").textContent = "";
      notice(error.message, "error");
      return null;
    }).finally(function () {
      button.disabled = false;
    });
  }

  function submitReply(event) {
    event.preventDefault();
    if (!state.selected) {
      return Promise.resolve(null);
    }
    var body = el("reply-body").value.trim();
    if (!body) {
      notice("Введите текст сообщения", "error");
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
    state.busy = true;
    applyActionState({ status: "in_progress" });
    el("reply-hint").textContent = "Отправляем…";
    show(el("reply-hint"), true);

    // Ключ идемпотентности: один на попытку отправки. Не сбрасываем до
    // успеха — повторный клик или ретрай после таймаута уйдёт с тем же
    // ключом, и сервер вернёт уже созданное сообщение вместо дубля.
    if (!state.replyKey || state.replyKeyTicket !== state.selected) {
      state.replyKey = Api.idempotencyKey();
      state.replyKeyTicket = state.selected;
    }
    var idempotency = { "Idempotency-Key": state.replyKey };

    // С файлом — multipart, без файла — прежний JSON: контракт сервера оба принимает.
    var request = file
      ? Api.postMultipart(
          "/tickets/" + encodeURIComponent(state.selected) + "/messages",
          { body: body },
          file,
          undefined,
          idempotency
        )
      : Api.postJson(
          "/tickets/" + encodeURIComponent(state.selected) + "/messages",
          { body: body },
          idempotency
        );

    return request
      .then(function () {
        state.replyKey = null;
        state.replyKeyTicket = null;
        state.busy = false;
        el("reply-body").value = "";
        clearReplyFile();
        notice("Сообщение отправлено", null);
        return refreshSelected().then(function () {
          return loadTickets();
        });
      })
      .catch(function (error) {
        state.busy = false;
        notice(error.message, "error");
        return refreshSelected();
      })
      .finally(function () {
        state.busy = false;
        button.disabled = false;
        el("reply-body").disabled = false;
        var reload = el("reload");
        if (reload) {
          reload.disabled = false;
        }
      });
  }

  function reloadTicket() {
    if (!state.selected) {
      return Promise.resolve(null);
    }
    return refreshSelected().then(function () {
      notice("Заявка обновлена", null);
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  /* -- вспомогательное -------------------------------------------------- */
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

  function fillCategories() {
    return Api.get("/categories").then(function (categories) {
      state.categories = categories;
      var select = el("category");
      var previous = select.value;
      clear(select);
      var placeholder = tag("option", null, "Выберите категорию");
      placeholder.value = "";
      select.appendChild(placeholder);
      categories.forEach(function (category) {
        var option = tag("option", null, category.name);
        option.value = category.id;
        select.appendChild(option);
      });
      select.value = previous && categories.some(function (c) { return c.id === previous; })
        ? previous
        : "";
      syncCategoryHint();
      if (!categories.length) {
        notice("Категории ещё не заведены — обратитесь в ИТ-отдел.", "error");
      }
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  function onFileChange() {
    var file = el("file").files[0] || null;
    var error = Api.validateFile(file);
    el("file-error").textContent = error || "";
    syncCounters();
  }

  /* -- файл к сообщению --------------------------------------------------- */
  function clearReplyFile() {
    var input = el("reply-file");
    if (input) {
      input.value = "";
    }
    show(el("reply-file-info"), false);
    el("reply-file-name").textContent = "";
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

  /* -- счётчики и подсказка категории ------------------------------------- */
  function syncCounters() {
    var subject = el("subject");
    var description = el("description");
    if (subject) {
      el("subject-count").textContent = subject.value.length + " / 200";
    }
    if (description) {
      el("description-count").textContent = description.value.length + " / 10000";
    }
  }

  function syncCategoryHint() {
    var hint = el("category-hint");
    if (!hint) {
      return;
    }
    var id = el("category").value;
    var category = (state.categories || []).filter(function (item) {
      return item.id === id;
    })[0];
    var text = category && category.description ? category.description : "";
    hint.textContent = text;
    show(hint, Boolean(text));
  }

  function applySession(session) {
    el("who").textContent = session.me ? session.me.name : "";
    var isApplicant = session.me && session.me.kind === "employee";
    var staff = Boolean(session.me && session.me.kind === "user");
    el("gate").classList.toggle("hidden", session.status === "authenticated" && isApplicant);
    el("to-workspace").classList.toggle("hidden", !staff);
    // Конвертер «PDF → Word/Excel» виден ровно тем, кому его разрешает сервер
    // (то же поле отдаёт и гард маршрутов) — кнопка не обещает лишнего.
    var pdfLink = el("pdf-link");
    if (pdfLink) {
      pdfLink.classList.toggle(
        "hidden",
        !(isApplicant && session.me.can_convert_pdf)
      );
    }
    var devForm = el("gate-dev-form");
    if (devForm) {
      devForm.classList.toggle("hidden", !session.devLogin);
    }

    var gateError = el("gate-error");
    if (session.status === "error" || session.status === "expired") {
      gateError.textContent = session.error || "Проверьте, что вы в домене, и повторите вход.";
    } else if (session.me && session.me.kind === "user") {
      gateError.textContent = "Вы вошли как сотрудник ИТ-отдела — рабочие заявки на странице /workspace.";
      stopPolling();
    } else if (session.status === "pending") {
      gateError.textContent = "Выполняется доменный вход…";
    } else {
      gateError.textContent = "";
    }
  }

  function start() {
    el("create-form").addEventListener("submit", submitTicket);
    el("reply-form").addEventListener("submit", submitReply);
    el("reload").addEventListener("click", reloadTicket);
    el("file").addEventListener("change", onFileChange);
    el("subject").addEventListener("input", syncCounters);
    el("description").addEventListener("input", syncCounters);
    el("category").addEventListener("change", syncCategoryHint);
    el("reply-file").addEventListener("change", onReplyFileChange);
    el("reply-file-clear").addEventListener("click", clearReplyFile);
    syncCounters();

    Array.prototype.forEach.call(document.querySelectorAll("[data-tab]"), function (button) {
      button.addEventListener("click", function () {
        state.status = button.getAttribute("data-tab") || "";
        state.page = 1;
        loadTickets().catch(function (error) {
          notice(error.message, "error");
        });
      });
    });

    Array.prototype.forEach.call(document.querySelectorAll("[data-detail-tab]"), function (button) {
      button.addEventListener("click", function () {
        state.detailTab = button.getAttribute("data-detail-tab") || "ticket";
        renderDetailTabs();
      });
    });

    el("page-prev").addEventListener("click", function () {
      if (state.page > 1) {
        state.page -= 1;
        loadTickets().catch(function (error) { notice(error.message, "error"); });
      }
    });
    el("page-next").addEventListener("click", function () {
      state.page += 1;
      loadTickets().catch(function (error) { notice(error.message, "error"); });
    });
    el("refresh").addEventListener("click", function () {
      loadTickets().then(function () {
        notice("Список обновлён", null);
      }).catch(function (error) { notice(error.message, "error"); });
    });
    el("logout").addEventListener("click", function () {
      stopPolling();
      Auth.logout();
    });
    el("gate-retry").addEventListener("click", function () {
      // Успешный вход сам вызовет afterLogin через подписку на сессию.
      // Вызывать его здесь безусловно нельзя: при 401 категории и заявки
      // уйдут без токена и покажут «Требуется Bearer-токен» вместо причины.
      Auth.retry();
    });
    el("gate-dev-form").addEventListener("submit", function (event) {
      event.preventDefault();
      var username = el("gate-username").value.trim();
      if (!username) {
        el("gate-error").textContent = "Укажите доменный логин";
        return;
      }
      var button = el("gate-dev-submit");
      button.disabled = true;
      Auth.devLogin(username).then(function () {
        button.disabled = false;
      });
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        stopPolling();
        return;
      }
      if (!state.me) {
        return;
      }
      loadTickets().catch(function () { /* догоним на следующем цикле */ });
      if (state.selected) {
        refreshSelected().catch(function () { /* догоним */ });
      }
    });
    window.addEventListener("pagehide", stopPolling);

    Auth.subscribe(function (session) {
      applySession(session);
      if (session.status === "authenticated" && session.me) {
        state.me = session.me;
        if (session.me.kind !== "employee") {
          el("gate").classList.remove("hidden");
          stopPolling();
          return;
        }
        afterLogin();
      } else {
        state.me = null;
        state.selected = null;
        state.detailEtag = null;
        stopPolling();
        updateTicketUrl(null);
      }
    });

    Auth.bootstrap();
  }

  var started = false;
  function afterLogin() {
    if (!Api.getToken() || !state.me || state.me.kind !== "employee") {
      return Promise.resolve(null);
    }
    if (started) {
      return Promise.resolve(null);
    }
    started = true;
    return Promise.all([fillCategories(), loadTickets()])
      .then(function () {
        // Прямая ссылка из письма: после входа сразу открываем заявку.
        var id = ticketIdFromUrl();
        if (id && state.selected !== id) {
          return openTicket(id);
        }
        return null;
      })
      .catch(function (error) {
        started = false;
        notice(error.message, "error");
        return null;
      });
  }

  return {
    start: start,
    state: function () { return state; },
    POLL_INTERVAL_MS: POLL_INTERVAL_MS,
    LIST_EVERY_TICKS: LIST_EVERY_TICKS,
    validateForm: validateForm,
    statusLabel: statusLabel,
    formatDate: formatDate
  };
})();

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", function () {
    HelpdeskUser.start();
  });
} else {
  HelpdeskUser.start();
}
