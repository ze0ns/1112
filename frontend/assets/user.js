/*
 * Логика страницы заявителя: список своих заявок, создание, карточка с
 * перепиской и вложениями, опрос обновлений каждые 5 секунд.
 *
 * Все данные из API попадают в DOM только через textContent: присваивание
 * внутреннего HTML пользовательским строкам запрещено (тема и сообщения — ввод
 * человека), иначе заявка «<img src=x onerror=…>» станет кодом на странице.
 */
var HelpdeskUser = (function () {
  "use strict";

  var POLL_INTERVAL_MS = 5000;
  var PAGE_SIZE = 20;

  var state = {
    me: null,
    categories: [],
    tickets: [],
    total: 0,
    page: 1,
    status: "",
    selected: null,
    pollTimer: null,
    loading: false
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
    noticeTimer = window.setTimeout(function () {
      box.classList.add("hidden");
    }, text && tone === "error" ? 12000 : 6000);
  }

  var STATUS_LABELS = { new: "Новая", in_progress: "В работе", closed: "Закрыта" };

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

  function meName() {
    return state.me ? state.me.name : "";
  }

  /* -- список заявок ---------------------------------------------------- */
  function renderList() {
    var list = el("ticket-list");
    clear(list);
    state.tickets.forEach(function (ticket) {
      var row = tag("li", "py-2");
      var button = tag("button", "w-full text-left flex items-start gap-3 hover:bg-slate-50 rounded px-2 py-1");
      button.type = "button";

      var badge = tag("span", "shrink-0 mt-0.5 text-xs px-2 py-0.5 rounded-full " + statusClasses(ticket.status),
        statusLabel(ticket.status));
      var body = tag("span", "min-w-0 flex-1");
      body.appendChild(tag("span", "block font-medium truncate", ticket.subject));
      var meta = tag("span", "block text-xs text-slate-500");
      meta.textContent = [
        ticket.category ? ticket.category.name : "без категории",
        formatDate(ticket.created_at),
        ticket.assignee ? "исполнитель: " + ticket.assignee.full_name : "исполнитель не назначен"
      ].join(" · ");
      body.appendChild(meta);

      button.appendChild(badge);
      button.appendChild(body);
      button.addEventListener("click", function () {
        openTicket(ticket.id);
      });
      row.appendChild(button);
      list.appendChild(row);
    });

    el("tickets-empty").classList.toggle("hidden", state.tickets.length > 0);
    var pages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
    el("page-info").textContent = "Страница " + state.page + " из " + pages + ", всего " + state.total;
    el("page-prev").disabled = state.page <= 1;
    el("page-next").disabled = state.page >= pages;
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
        refreshSelected();
      }
    });
  }

  /* -- карточка --------------------------------------------------------- */
  function renderDetail(ticket) {
    el("detail-placeholder").classList.toggle("hidden", Boolean(ticket));
    el("detail-body").classList.toggle("hidden", !ticket);
    if (!ticket) {
      return;
    }

    el("detail-subject").textContent = ticket.subject;

    var meta = el("detail-meta");
    clear(meta);
    [
      ["Статус", statusLabel(ticket.status)],
      ["Категория", ticket.category ? ticket.category.name : "—"],
      ["Создана", formatDate(ticket.created_at)],
      ["Обновлена", formatDate(ticket.updated_at)],
      ["Исполнитель", ticket.assignee ? ticket.assignee.full_name : "не назначен"],
      ["Закрыта", ticket.closed_at ? formatDate(ticket.closed_at) : "—"]
    ].forEach(function (pair) {
      var line = tag("div", "flex gap-2");
      line.appendChild(tag("span", "text-slate-500 w-28 shrink-0", pair[0]));
      line.appendChild(tag("span", "text-slate-800", pair[1]));
      meta.appendChild(line);
    });

    el("detail-description").textContent = ticket.description;

    var logs = el("detail-logs");
    clear(logs);
    (ticket.logs || []).forEach(function (entry) {
      logs.appendChild(tag("li", null, formatDate(entry.created_at) + " — " + entry.text));
    });

    var messages = el("detail-messages");
    clear(messages);
    (ticket.messages || []).forEach(function (message) {
      var row = tag("li", "rounded border border-slate-200 p-2");
      var mine = message.author_kind !== "employee";
      row.className += mine ? " bg-blue-50" : " bg-slate-50";
      var head = tag("div", "text-xs text-slate-500 flex flex-wrap gap-2");
      head.appendChild(tag("span", "font-medium", message.author_name || "—"));
      head.appendChild(tag("span", null, formatDate(message.created_at)));
      head.appendChild(tag("span", mine ? "text-blue-700" : "text-slate-500",
        mine ? "ИТ-отдел" : "вы"));
      row.appendChild(head);
      row.appendChild(tag("p", "text-sm mt-1 whitespace-pre-wrap", message.body));
      messages.appendChild(row);
    });
    el("messages-empty").classList.toggle("hidden", (ticket.messages || []).length > 0);

    renderAttachments(ticket);
    el("reply-body").disabled = false;
    el("reply-submit").disabled = false;
  }

  function renderAttachments(ticket) {
    var list = el("detail-attachments");
    clear(list);
    var files = ticket.attachments || [];
    el("attachments-empty").classList.toggle("hidden", files.length > 0);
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

  function fetchDetail(ticketId) {
    return Api.get("/tickets/" + encodeURIComponent(ticketId)).then(function (ticket) {
      if (state.selected !== ticketId) {
        return null;
      }
      renderDetail(ticket);
      syncPolling(ticket);
      return ticket;
    });
  }

  function refreshSelected() {
    if (state.selected) {
      return fetchDetail(state.selected).catch(function (error) {
        if (error.status === 404) {
          state.selected = null;
          renderDetail(null);
        }
      });
    }
    return Promise.resolve(null);
  }

  function openTicket(ticketId) {
    state.selected = ticketId;
    el("create-status").textContent = "";
    return fetchDetail(ticketId).catch(function (error) {
      notice(error.message, "error");
      stopPolling();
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
      loadTickets().catch(function () {
        /* временная потеря связи: следующий цикл всё равно обновит */
      });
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
      state.page = 1;
      el("create-status").textContent = "Заявка " + (ticket.subject || "") + " создана";
      notice("Заявка отправлена, ИТ-отдел уведомлён.", null);
      state.selected = ticket.id;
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

    var button = el("reply-submit");
    button.disabled = true;
    el("reply-status").textContent = "Отправляем…";

    return Api.postJson("/tickets/" + encodeURIComponent(state.selected) + "/messages", { body: body })
      .then(function () {
        el("reply-body").value = "";
        el("reply-status").textContent = "Отправлено";
        return refreshSelected().then(function () {
          return loadTickets();
        });
      })
      .catch(function (error) {
        notice(error.message, "error");
      })
      .finally(function () {
        button.disabled = false;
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
  }

  function applySession(session) {
    el("who").textContent = session.me ? session.me.name : "";
    var isApplicant = session.me && session.me.kind === "employee";
    var staff = Boolean(session.me && session.me.kind === "user");
    el("gate").classList.toggle("hidden", session.status === "authenticated" && isApplicant);
    el("to-workspace").classList.toggle("hidden", !staff);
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
    el("file").addEventListener("change", onFileChange);
    el("status-filter").addEventListener("change", function (event) {
      state.status = event.target.value;
      state.page = 1;
      loadTickets().catch(function (error) {
        notice(error.message, "error");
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
      } else if (state.me) {
        loadTickets().catch(function () { /* догоним на следующем цикле */ });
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
        stopPolling();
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
    return Promise.all([fillCategories(), loadTickets()]).catch(function (error) {
      started = false;
      notice(error.message, "error");
      return null;
    });
  }

  return {
    start: start,
    state: function () { return state; },
    POLL_INTERVAL_MS: POLL_INTERVAL_MS,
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
