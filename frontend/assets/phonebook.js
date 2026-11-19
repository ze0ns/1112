/*
 * Телефонный справочник ИТ-отдела.
 *
 * Данные — активные сотрудники из справочника AD. Поиск и фильтр по отделу
 * выполняются на сервере: справочник может быть на тысячи записей, поэтому
 * браузер получает только текущую страницу.
 *
 * Слева — дерево отделов: в AD отдел хранится плоской строкой с разделителем
 * «/», поэтому иерархия собирается на сервере разбором сегментов. Клик по
 * узлу фильтрует справочник по всему поддереву.
 *
 * Карточку сотрудника правит только администратор. Изменённые поля сервер
 * «закрепляет» (manual_fields), и синхронизация с AD их больше не трогает.
 *
 * Пользовательские строки попадают в DOM исключительно через textContent.
 */
var Phonebook = (function () {
  "use strict";

  var PAGE_SIZE = 24;
  var SEARCH_DELAY_MS = 250;

  var state = {
    me: null,
    q: "",
    department: "",
    page: 1,
    total: 0,
    timer: null,
    request: 0,
    loading: false,
    tree: [],
    expanded: {},
    editing: null,
    saving: false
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
    noticeTimer = window.setTimeout(function () {
      box.classList.add("hidden");
    }, tone === "error" ? 12000 : 5000);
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

  function telHref(phone) {
    var value = String(phone || "").trim();
    var digits = value.replace(/[^\d]/g, "");
    if (!digits) {
      return "";
    }
    return "tel:" + (value.charAt(0) === "+" ? "+" : "") + digits;
  }

  /* Добавочный — абонент АТС: sip:НОМЕР@sip.ptgs.ru (мобильный остаётся tel:). */
  function sipHref(phone) {
    var value = String(phone || "").trim();
    var digits = value.replace(/[^\d]/g, "");
    if (!digits) {
      return "";
    }
    return "sip:" + (value.charAt(0) === "+" ? "+" : "") + digits + "@sip.ptgs.ru";
  }

  /* Формат демо-справочника: «telegram:login», «wa:+7…», «skype:login». */
  function messengerHref(value) {
    var text = String(value || "").trim();
    var divider = text.indexOf(":");
    if (divider < 0) {
      return "";
    }
    var scheme = text.slice(0, divider).trim().toLowerCase();
    var rest = text.slice(divider + 1).trim();
    if (!rest) {
      return "";
    }
    if (scheme === "telegram" || scheme === "tg") {
      return "https://t.me/" + rest.replace(/^@/, "");
    }
    if (scheme === "wa" || scheme === "whatsapp") {
      return "https://wa.me/" + rest.replace(/\D/g, "");
    }
    if (scheme === "viber") {
      return "viber://chat?number=" + rest.replace(/\D/g, "");
    }
    if (scheme === "skype") {
      return "skype:" + rest + "?chat";
    }
    return "";
  }

  function isAdmin() {
    return Boolean(state.me && state.me.role === "admin");
  }

  function departmentLabel(path) {
    return path === "__none__" ? "Без отдела" : path;
  }

  function setLoading(value) {
    state.loading = value;
    show(el("loading"), value);
  }

  /* -- URL: состояние справочника можно сохранить ссылкой ----------------- */
  function readUrl() {
    var params = new URLSearchParams(window.location.search);
    state.q = (params.get("q") || "").trim();
    state.department = (params.get("department") || "").trim();
    state.page = Math.max(1, parseInt(params.get("page") || "1", 10) || 1);
  }

  function writeUrl() {
    var params = new URLSearchParams();
    if (state.q) {
      params.set("q", state.q);
    }
    if (state.department) {
      params.set("department", state.department);
    }
    if (state.page > 1) {
      params.set("page", String(state.page));
    }
    var query = params.toString();
    window.history.replaceState(
      null,
      "",
      "/workspace/phonebook" + (query ? "?" + query : "")
    );
  }

  function requestUrl() {
    var params = new URLSearchParams();
    params.set("page", String(state.page));
    params.set("size", String(PAGE_SIZE));
    if (state.q) {
      params.set("q", state.q);
    }
    if (state.department) {
      params.set("department", state.department);
    }
    return "/workspace/phonebook?" + params.toString();
  }

  /* -- дерево отделов ------------------------------------------------------ */
  function expandAncestors(path) {
    var segments = String(path || "").split("/").filter(Boolean);
    var prefix = "";
    segments.forEach(function (segment) {
      prefix = prefix ? prefix + "/" + segment : segment;
      state.expanded[prefix] = true;
    });
  }

  function selectDepartment(path) {
    window.clearTimeout(state.timer);
    state.department = path;
    state.page = 1;
    el("department").value = path;
    expandAncestors(path);
    renderTree();
    load();
  }

  function treeNode(node, depth) {
    var li = tag("li", "min-w-0");
    var active = state.department === node.path;
    var hasChildren = node.children.length > 0;
    var row = tag("div", "flex items-center gap-1 rounded py-1 pr-1 " + (
      active ? "bg-blue-50 text-blue-800 font-medium" : "hover:bg-slate-50"
    ));
    row.style.paddingLeft = (4 + depth * 12) + "px";

    var toggle = tag("button", "w-5 h-5 shrink-0 text-xs text-slate-500 disabled:opacity-0",
      hasChildren ? (state.expanded[node.path] ? "▾" : "▸") : "·");
    toggle.type = "button";
    toggle.disabled = !hasChildren;
    toggle.setAttribute("aria-label", hasChildren ? "Развернуть отдел" : "");
    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      state.expanded[node.path] = !state.expanded[node.path];
      renderTree();
    });
    row.appendChild(toggle);

    var label = tag("button", "flex-1 min-w-0 text-left truncate", node.name);
    label.type = "button";
    label.title = node.path;
    label.addEventListener("click", function () {
      selectDepartment(node.path);
    });
    row.appendChild(label);
    row.appendChild(tag("span", "shrink-0 text-xs text-slate-400", String(node.count)));
    li.appendChild(row);

    if (hasChildren && state.expanded[node.path]) {
      var children = tag("ul", "space-y-0.5");
      node.children.forEach(function (child) {
        children.appendChild(treeNode(child, depth + 1));
      });
      li.appendChild(children);
    }
    return li;
  }

  function totalEmployees() {
    return state.tree.reduce(function (sum, node) {
      return sum + node.count;
    }, 0);
  }

  function renderTree() {
    var list = el("department-tree");
    clear(list);

    var all = tag("li");
    var allActive = state.department === "";
    var allRow = tag("div", "flex items-center gap-1 rounded py-1 pr-1 " + (
      allActive ? "bg-blue-50 text-blue-800 font-medium" : "hover:bg-slate-50"
    ));
    allRow.style.paddingLeft = "4px";
    allRow.appendChild(tag("span", "w-5 h-5 shrink-0"));
    var allLabel = tag("button", "flex-1 min-w-0 text-left truncate", "Все сотрудники");
    allLabel.type = "button";
    allLabel.addEventListener("click", function () {
      selectDepartment("");
    });
    allRow.appendChild(allLabel);
    allRow.appendChild(tag("span", "shrink-0 text-xs text-slate-400", String(totalEmployees())));
    all.appendChild(allRow);
    list.appendChild(all);

    state.tree.forEach(function (node) {
      list.appendChild(treeNode(node, 0));
    });
    show(el("tree-empty"), state.tree.length === 0);
  }

  function loadTree() {
    show(el("tree-loading"), true);
    return Api.get("/workspace/phonebook/tree").then(function (tree) {
      state.tree = tree;
      if (state.department) {
        expandAncestors(state.department);
      }
      // Верхний уровень раскрыт сразу: иначе дерево выглядит пустым списком.
      tree.forEach(function (node) {
        if (state.expanded[node.path] === undefined) {
          state.expanded[node.path] = true;
        }
      });
      renderTree();
      return tree;
    }).catch(function (error) {
      if (error.status !== 401) {
        notice(error.message, "error");
      }
      return null;
    }).finally(function () {
      show(el("tree-loading"), false);
    });
  }

  /* -- загрузка и отрисовка ---------------------------------------------- */
  function load() {
    var token = ++state.request;
    setLoading(true);
    return Api.get(requestUrl()).then(function (page) {
      if (token !== state.request) {
        return null;
      }
      // Номер страницы мог остаться в ссылке от прежнего объёма справочника.
      if (page.total > 0 && page.items.length === 0 && state.page > 1) {
        state.page = Math.max(1, Math.ceil(page.total / PAGE_SIZE));
        return load();
      }
      state.total = page.total;
      render(page);
      writeUrl();
      return page;
    }).catch(function (error) {
      if (token !== state.request) {
        return null;
      }
      if (error.status !== 401) {
        notice(error.message, "error");
      }
      return null;
    }).finally(function () {
      if (token === state.request) {
        setLoading(false);
      }
    });
  }

  function render(page) {
    var list = el("results");
    clear(list);
    groupByDepartment(page.items).forEach(function (group) {
      list.appendChild(section(group.department, group.people));
    });

    show(el("empty"), page.items.length === 0);
    var scope = state.department ? " · отдел: " + departmentLabel(state.department) : "";
    el("summary").textContent = page.total ? "Найдено: " + page.total + scope : "";
    var pages = Math.max(1, Math.ceil(page.total / PAGE_SIZE));
    el("page-info").textContent = page.total
      ? "Страница " + page.page + " из " + pages
      : "";
    el("prev").disabled = page.page <= 1;
    el("next").disabled = page.page >= pages;
  }

  function groupByDepartment(items) {
    var groups = {};
    var order = [];
    items.forEach(function (person) {
      var key = person.department || "Без отдела";
      if (!groups[key]) {
        groups[key] = [];
        order.push(key);
      }
      groups[key].push(person);
    });
    order.sort(function (left, right) {
      if (left === "Без отдела") {
        return 1;
      }
      if (right === "Без отдела") {
        return -1;
      }
      return left.localeCompare(right, "ru");
    });
    return order.map(function (key) {
      return { department: key, people: groups[key] };
    });
  }

  function section(department, people) {
    var block = tag("section", "phonebook-section");
    var head = tag("div", "flex items-baseline justify-between gap-3 border-b border-slate-200 pb-1");
    head.appendChild(tag("h2", "font-semibold text-slate-800", department));
    head.appendChild(tag("span", "shrink-0 text-xs text-slate-400", String(people.length)));
    block.appendChild(head);

    var list = tag("ul", "mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3");
    people.forEach(function (person) {
      list.appendChild(card(person));
    });
    block.appendChild(list);
    return block;
  }

  function card(person) {
    var item = tag(
      "li",
      "phonebook-card rounded-lg border border-slate-200 bg-white p-3 flex flex-col gap-2"
    );

    var head = tag("div", "flex items-start gap-3");
    head.appendChild(tag(
      "span",
      "shrink-0 w-10 h-10 rounded-full bg-slate-200 text-slate-700 flex items-center justify-center text-xs font-semibold",
      initials(person.display_name)
    ));
    var who = tag("div", "min-w-0");
    who.appendChild(tag("p", "font-medium truncate", person.display_name));
    who.appendChild(tag("p", "text-xs text-slate-500 truncate",
      person.position || "Должность не указана"));
    head.appendChild(who);
    item.appendChild(head);

    var phones = tag("div", "space-y-1");
    if (person.phone) {
      phones.appendChild(phoneLine("Добавочный", person.phone, true, sipHref(person.phone)));
    }
    if (person.mobile_phone) {
      phones.appendChild(phoneLine("Мобильный", person.mobile_phone, false, telHref(person.mobile_phone)));
    }
    if (!phones.firstChild) {
      phones.appendChild(tag("p", "text-sm text-slate-400", "Телефон не указан"));
    }
    item.appendChild(phones);

    var contacts = tag("div", "text-xs text-slate-500 flex flex-wrap items-center gap-x-2 gap-y-1");
    if (person.email) {
      var mail = tag("a", "hover:underline truncate", person.email);
      mail.href = "mailto:" + person.email;
      contacts.appendChild(mail);
    }
    if (person.messenger) {
      if (contacts.firstChild) {
        contacts.appendChild(tag("span", "text-slate-300", "·"));
      }
      var messenger = tag("a", "hover:underline truncate", person.messenger);
      messenger.href = messengerHref(person.messenger) || "#";
      if (messenger.href.indexOf("https:") === 0) {
        messenger.target = "_blank";
        messenger.rel = "noopener";
      }
      contacts.appendChild(messenger);
    }
    if (person.username) {
      if (contacts.firstChild) {
        contacts.appendChild(tag("span", "text-slate-300", "·"));
      }
      contacts.appendChild(tag("span", "font-mono", person.username));
    }
    if (contacts.firstChild) {
      item.appendChild(contacts);
    }

    if (person.note) {
      item.appendChild(tag("p", "text-xs text-amber-800 bg-amber-50 rounded px-2 py-1", person.note));
    }

    // Действия есть у всех: заявку заводит любой сотрудник ИТ-отдела,
    // карточку правит только администратор.
    var actions = tag(
      "div",
      "mt-auto pt-2 border-t border-slate-100 flex flex-wrap items-center gap-2 no-print"
    );

    // Прямой переход в форму заявки: id в ссылке нужен, чтобы инициатором
    // оказался именно этот человек, а не первый тёзка из поиска по ФИО.
    var ticket = tag(
      "a",
      "text-xs px-2 py-1 rounded border border-blue-300 text-blue-800 hover:bg-blue-50",
      "Создать заявку"
    );
    ticket.href = "/workspace?new=1&initiator=" + encodeURIComponent(person.id);
    ticket.title = "Открыть форму заявки с этим сотрудником в качестве инициатора";
    actions.appendChild(ticket);

    if (isAdmin()) {
      var edit = tag("button",
        "text-xs px-2 py-1 rounded border border-slate-300 text-slate-700 hover:bg-slate-50",
        "Изменить карточку");
      edit.type = "button";
      edit.addEventListener("click", function () {
        openEmployeeDialog(person);
      });
      actions.appendChild(edit);
    }
    item.appendChild(actions);
    return item;
  }

  function phoneLine(label, value, primary, href) {
    var row = tag("div", "flex items-center gap-2 min-w-0");
    row.appendChild(tag("span", "shrink-0 text-[11px] uppercase tracking-wide text-slate-400 w-20",
      label));
    var phone = tag(
      "a",
      (primary ? "text-base" : "text-sm") + " font-semibold text-blue-700 hover:underline truncate",
      value
    );
    phone.href = href;
    row.appendChild(phone);
    var copy = tag("button",
      "shrink-0 text-[11px] px-1.5 py-0.5 rounded border border-slate-300 text-slate-600 hover:bg-slate-50 no-print",
      "Копировать");
    copy.type = "button";
    copy.addEventListener("click", function () {
      copyText(value, label);
    });
    row.appendChild(copy);
    return row;
  }

  /* -- карточка сотрудника (только администратор) -------------------------- */
  function openEmployeeDialog(person) {
    if (!isAdmin()) {
      return;
    }
    state.editing = person;
    el("employee-id").value = person.id;
    el("employee-dialog-title").textContent = "Карточка: " + person.display_name;
    el("employee-last-name").value = person.last_name || "";
    el("employee-first-name").value = person.first_name || "";
    el("employee-position").value = person.position || "";
    el("employee-department").value = person.department || "";
    el("employee-phone").value = person.phone || "";
    el("employee-mobile-phone").value = person.mobile_phone || "";
    el("employee-email").value = person.email || "";
    el("employee-note").value = person.note || "";
    el("employee-messenger").value = person.messenger || "";
    el("employee-form-error").textContent = "";
    var dialog = el("employee-dialog");
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
    el("employee-last-name").focus();
  }

  function closeEmployeeDialog() {
    state.editing = null;
    var dialog = el("employee-dialog");
    if (typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    } else {
      dialog.removeAttribute("open");
    }
  }

  function formValues() {
    return {
      last_name: el("employee-last-name").value.trim(),
      first_name: el("employee-first-name").value.trim(),
      position: el("employee-position").value.trim(),
      department: el("employee-department").value.trim(),
      phone: el("employee-phone").value.trim(),
      mobile_phone: el("employee-mobile-phone").value.trim(),
      email: el("employee-email").value.trim(),
      note: el("employee-note").value.trim(),
      messenger: el("employee-messenger").value.trim()
    };
  }

  function submitEmployee(event) {
    event.preventDefault();
    var person = state.editing;
    if (!person || state.saving) {
      return Promise.resolve(null);
    }

    var values = formValues();
    var errorBox = el("employee-form-error");
    if (!values.last_name || !values.first_name) {
      errorBox.textContent = "Фамилия и имя обязательны";
      return Promise.resolve(null);
    }

    // Отправляем только изменённые поля: остальные не «закрепляются» зря.
    var payload = {};
    Object.keys(values).forEach(function (field) {
      if ((person[field] || "") !== values[field]) {
        payload[field] = values[field];
      }
    });
    if (!Object.keys(payload).length) {
      errorBox.textContent = "Изменений нет";
      return Promise.resolve(null);
    }

    state.saving = true;
    errorBox.textContent = "";
    el("employee-save").disabled = true;
    return Api.patchJson(
      "/admin/employees/" + encodeURIComponent(person.id),
      payload
    ).then(function () {
      closeEmployeeDialog();
      notice("Карточка обновлена", null);
      return Promise.all([loadTree(), load()]);
    }).catch(function (error) {
      errorBox.textContent = error.message;
      return null;
    }).finally(function () {
      state.saving = false;
      el("employee-save").disabled = false;
    });
  }

  function resetManualFields() {
    var person = state.editing;
    if (!person || state.saving) {
      return Promise.resolve(null);
    }
    if (!window.confirm(
      "Вернуть поля карточки под управление Active Directory? " +
      "Текущие значения сохранятся до следующей синхронизации."
    )) {
      return Promise.resolve(null);
    }

    state.saving = true;
    el("employee-reset").disabled = true;
    return Api.postJson(
      "/admin/employees/" + encodeURIComponent(person.id) + "/reset-manual",
      {}
    ).then(function () {
      closeEmployeeDialog();
      notice("Ручные правки сняты: следующий проход AD обновит поля", null);
    }).catch(function (error) {
      el("employee-form-error").textContent = error.message;
      return null;
    }).finally(function () {
      state.saving = false;
      el("employee-reset").disabled = false;
    });
  }

  /* -- копирование телефона ---------------------------------------------- */
  function copyText(value, label) {
    var text = String(value || "").trim();
    if (!text) {
      return;
    }
    function done() {
      notice(label + " скопирован", null);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () {
        fallbackCopy(text, done);
      });
      return;
    }
    fallbackCopy(text, done);
  }

  function fallbackCopy(text, done) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.className = "fixed opacity-0";
    document.body.appendChild(area);
    area.select();
    try {
      if (document.execCommand("copy")) {
        done();
      } else {
        notice("Не удалось скопировать", "error");
      }
    } catch (error) {
      notice("Не удалось скопировать", "error");
    }
    document.body.removeChild(area);
  }

  /* -- отделы для подсказки в форме --------------------------------------- */
  function loadDepartments() {
    return Api.get("/workspace/phonebook/departments").then(function (items) {
      var list = el("department-options");
      clear(list);
      items.forEach(function (name) {
        var option = document.createElement("option");
        option.value = name;
        list.appendChild(option);
      });
    }).catch(function (error) {
      notice(error.message, "error");
    });
  }

  /* -- вход --------------------------------------------------------------- */
  function showGate(message) {
    state.me = null;
    el("who").textContent = "";
    el("role").textContent = "";
    show(el("admin-link"), false);
    show(el("phonebook-panel"), false);
    show(el("tree-panel"), false);
    clear(el("results"));
    clear(el("department-tree"));
    el("summary").textContent = "";
    el("page-info").textContent = "";
    show(el("empty"), false);
    show(el("gate"), true);
    el("gate-error").textContent = message || "";
  }

  function requireStaff() {
    if (!Api.getToken()) {
      showGate("Войдите локальной учётной записью ИТ-отдела.");
      return Promise.resolve(null);
    }
    return Api.get("/auth/me").then(function (me) {
      if (!me || me.kind !== "user") {
        Api.clearToken();
        showGate("На этой странице работает только ИТ-отдел.");
        return null;
      }
      state.me = me;
      el("who").textContent = me.name;
      el("role").textContent = me.role === "admin" ? "администратор" : "инженер";
      show(el("admin-link"), me.role === "admin");
      show(el("gate"), false);
      show(el("phonebook-panel"), true);
      show(el("tree-panel"), true);
      return me;
    }).catch(function (error) {
      showGate(error.message || "Нужен локальный вход в ИТ-отдел");
      return null;
    });
  }

  /* -- фильтры ------------------------------------------------------------ */
  function resetFilters() {
    el("search").value = "";
    selectDepartment("");
  }

  function bindFilters() {
    var form = el("phonebook-filters");
    var search = el("search");

    search.value = state.q;
    el("department").value = state.department;

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      window.clearTimeout(state.timer);
      state.q = search.value.trim();
      state.page = 1;
      load();
    });

    search.addEventListener("input", function () {
      state.q = search.value.trim();
      state.page = 1;
      window.clearTimeout(state.timer);
      state.timer = window.setTimeout(load, SEARCH_DELAY_MS);
    });

    el("reset").addEventListener("click", resetFilters);
    el("tree-reset").addEventListener("click", function () {
      selectDepartment("");
    });
    el("prev").addEventListener("click", function () {
      if (state.page > 1) {
        state.page -= 1;
        load();
      }
    });
    el("next").addEventListener("click", function () {
      state.page += 1;
      load();
    });
    el("logout").addEventListener("click", function () {
      Api.clearToken();
      window.location.assign("/workspace/login");
    });
    el("print").addEventListener("click", function () {
      window.print();
    });

    el("employee-form").addEventListener("submit", submitEmployee);
    el("employee-cancel").addEventListener("click", closeEmployeeDialog);
    el("employee-reset").addEventListener("click", resetManualFields);
  }

  Api.on("onUnauthorized", function () {
    if (el("gate")) {
      showGate("Сессия истекла, войдите заново.");
    }
  });

  function boot() {
    readUrl();
    bindFilters();
    requireStaff().then(function (me) {
      if (!me) {
        return null;
      }
      return Promise.all([loadDepartments(), loadTree()]).then(load);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  return {
    PAGE_SIZE: PAGE_SIZE,
    state: function () {
      return state;
    },
    telHref: telHref,
    sipHref: sipHref,
    treeNode: treeNode
  };
})();
