/*
 * Телефонный справочник ИТ-отдела.
 *
 * Данные — активные сотрудники из справочника AD. Поиск и фильтр по отделу
 * выполняются на сервере: справочник может быть на тысячи записей, поэтому
 * браузер получает только текущую страницу. Пользовательские строки попадают
 * в DOM исключительно через textContent.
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
    page.items.forEach(function (person) {
      list.appendChild(card(person));
    });

    show(el("empty"), page.items.length === 0);
    el("summary").textContent = page.total ? "Найдено: " + page.total : "";
    var pages = Math.max(1, Math.ceil(page.total / PAGE_SIZE));
    el("page-info").textContent = page.total
      ? "Страница " + page.page + " из " + pages
      : "";
    el("prev").disabled = page.page <= 1;
    el("next").disabled = page.page >= pages;
  }

  function card(person) {
    var item = tag("li", "rounded-lg border border-slate-200 bg-white p-3 flex flex-col gap-2");

    var head = tag("div", "flex items-start gap-2");
    head.appendChild(tag(
      "span",
      "shrink-0 w-9 h-9 rounded-full bg-slate-200 text-slate-700 flex items-center justify-center text-xs font-semibold",
      initials(person.display_name)
    ));
    var who = tag("div", "min-w-0");
    who.appendChild(tag("p", "font-medium truncate", person.display_name));
    who.appendChild(tag("p", "text-xs text-slate-500 truncate",
      person.department || "Отдел не указан"));
    head.appendChild(who);
    item.appendChild(head);

    if (person.phone) {
      var phoneRow = tag("div", "flex items-center gap-2 min-w-0");
      var phone = tag("a", "text-lg font-semibold text-blue-700 hover:underline truncate", person.phone);
      phone.href = telHref(person.phone);
      phoneRow.appendChild(phone);
      var copy = tag("button",
        "shrink-0 text-xs px-2 py-0.5 rounded border border-slate-300 text-slate-600 hover:bg-slate-50",
        "Копировать");
      copy.type = "button";
      copy.addEventListener("click", function () {
        copyText(person.phone, "Телефон");
      });
      phoneRow.appendChild(copy);
      item.appendChild(phoneRow);
    } else {
      item.appendChild(tag("p", "text-sm text-slate-400", "Телефон не указан"));
    }

    var contacts = tag("div", "text-xs text-slate-500 flex flex-wrap items-center gap-x-2 gap-y-1");
    if (person.email) {
      var mail = tag("a", "hover:underline truncate", person.email);
      mail.href = "mailto:" + person.email;
      contacts.appendChild(mail);
    }
    if (person.username) {
      if (person.email) {
        contacts.appendChild(tag("span", "text-slate-300", "·"));
      }
      contacts.appendChild(tag("span", "font-mono", person.username));
    }
    if (contacts.firstChild) {
      item.appendChild(contacts);
    }
    return item;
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

  /* -- отделы ------------------------------------------------------------- */
  function loadDepartments() {
    return Api.get("/workspace/phonebook/departments").then(function (items) {
      var select = el("department");
      var current = state.department;
      clear(select);
      var all = document.createElement("option");
      all.value = "";
      all.textContent = "Все отделы";
      select.appendChild(all);
      items.forEach(function (name) {
        var option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        select.appendChild(option);
      });
      select.value = current;
      if (current && select.value !== current) {
        // Отдел из ссылки больше не существует — показываем весь справочник.
        state.department = "";
        select.value = "";
      }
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
    clear(el("results"));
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
      return me;
    }).catch(function (error) {
      showGate(error.message || "Нужен локальный вход в ИТ-отдел");
      return null;
    });
  }

  /* -- фильтры ------------------------------------------------------------ */
  function resetFilters() {
    state.q = "";
    state.department = "";
    state.page = 1;
    el("search").value = "";
    el("department").value = "";
    load();
  }

  function bindFilters() {
    var form = el("phonebook-filters");
    var search = el("search");
    var department = el("department");

    search.value = state.q;
    department.value = state.department;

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

    department.addEventListener("change", function () {
      window.clearTimeout(state.timer);
      state.department = department.value;
      state.page = 1;
      load();
    });

    el("reset").addEventListener("click", resetFilters);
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
      return loadDepartments().then(load);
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
    telHref: telHref
  };
})();
