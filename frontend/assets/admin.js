/*
 * Админ-панель Helpdesk.
 *
 * Один скрипт на пять вкладок. Общие правила:
 *   * пароли никогда не попадают в value — только placeholder и флаг
 *     «задан/не задан». Пустое поле при сохранении означает «не менять»;
 *   * все данные из API печатаются через textContent: ФИО инженера или
 *     описание категории может содержать угловые скобки;
 *   * после каждого изменения список перечитывается с сервера, а не
 *     правится в памяти — так видны ограничения вроде «последний админ».
 */
var Admin = (function () {
  "use strict";

  var PAGE_SIZE = 20;
  var TABS = ["ldap", "smtp", "categories", "users", "employees"];

  var state = {
    me: null,
    tab: null,
    loaded: {},
    users: { page: 1, total: 0 },
    employees: { page: 1, total: 0 }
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

  function button(label, className) {
    var node = tag("button", className, label);
    node.type = "button";
    return node;
  }

  function submitButton(label, className) {
    var node = tag("button", className, label);
    node.type = "submit";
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
    }, tone === "error" ? 15000 : 5000);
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

  function roleLabel(role) {
    return role === "admin" ? "администратор" : "инженер";
  }

  function textValue(id, label) {
    var value = el(id).value.trim();
    if (!value) {
      throw new Error("Заполните поле «" + label + "»");
    }
    return value;
  }

  function numberValue(id, label, fallback, min, max) {
    var raw = el(id).value.trim();
    if (!raw) {
      return fallback;
    }
    var value = Number(raw);
    if (!Number.isInteger(value) || value < min || value > max) {
      throw new Error("Поле «" + label + "»: нужно целое число от " + min + " до " + max);
    }
    return value;
  }

  /* Выполнить запрос, показать ошибку и вернуть кнопку в строй. */
  function run(trigger, promise, successText) {
    if (trigger) {
      trigger.disabled = true;
    }
    return promise.then(function (result) {
      if (successText) {
        notice(successText);
      }
      return result;
    }).catch(function (error) {
      notice(error.message || "Не удалось выполнить действие", "error");
      return null;
    }).finally(function () {
      if (trigger) {
        trigger.disabled = false;
      }
    });
  }

  /* -- доступ ----------------------------------------------------------- */
  function showGate(message) {
    state.me = null;
    show(el("gate"), true);
    el("gate-error").textContent = message;
    var who = el("who");
    var role = el("role");
    if (who) {
      who.textContent = "";
    }
    if (role) {
      role.textContent = "";
    }
  }

  function requireAdmin() {
    return Api.get("/auth/me").then(function (me) {
      if (!me || me.kind !== "user" || me.role !== "admin") {
        showGate("Эта страница доступна только администратору ИТ-отдела.");
        return null;
      }
      state.me = me;
      el("who").textContent = me.name;
      el("role").textContent = "администратор";
      show(el("gate"), false);
      return me;
    }).catch(function (error) {
      showGate(error.status === 401
        ? "Сессия истекла: войдите локальной учётной записью администратора."
        : (error.message || "Нужен вход в ИТ-отдел"));
      return null;
    });
  }

  /* -- вкладки ---------------------------------------------------------- */
  function renderTabs() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-admin-tab]"), function (tab) {
      var active = tab.getAttribute("data-admin-tab") === state.tab;
      tab.className = "admin-tab px-3 py-1.5 rounded text-sm border " + (
        active ? "bg-slate-900 text-white border-slate-900" : "border-slate-300 hover:bg-slate-100"
      );
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });

    Array.prototype.forEach.call(document.querySelectorAll("[data-panel]"), function (panel) {
      show(panel, panel.getAttribute("data-panel") === state.tab);
    });
  }

  function setTab(name, force) {
    if (TABS.indexOf(name) < 0) {
      name = "ldap";
    }
    state.tab = name;
    renderTabs();
    if (!state.loaded[name] || force) {
      loadTab(name);
    }
  }

  function loadTab(name) {
    if (name === "ldap") {
      return loadLdap();
    }
    if (name === "smtp") {
      return loadSmtp();
    }
    if (name === "categories") {
      return loadCategories();
    }
    if (name === "users") {
      return loadUsers();
    }
    if (name === "employees") {
      return loadEmployees();
    }
    return Promise.resolve(null);
  }

  /* -- Active Directory ------------------------------------------------- */
  function renderSync(cfg) {
    el("ldap-sync-at").textContent = cfg.last_sync_at ? formatDate(cfg.last_sync_at) : "ещё не запускалась";
    var status = cfg.last_sync_status;
    el("ldap-sync-status").textContent = status === "ok" ? "успешно" : status === "error" ? "ошибка" : "—";
    var failed = status === "error" && Boolean(cfg.last_sync_error);
    show(el("ldap-sync-error-row"), failed);
    el("ldap-sync-error").textContent = failed ? cfg.last_sync_error : "";
  }

  function applyLdap(cfg) {
    el("ldap-host").value = cfg.host || "";
    el("ldap-port").value = cfg.port;
    el("ldap-ssl").checked = Boolean(cfg.use_ssl);
    el("ldap-base").value = cfg.base_dn || "";
    el("ldap-bind").value = cfg.bind_dn || "";
    el("ldap-filter").value = cfg.user_filter || "";
    el("ldap-password").value = "";
    el("ldap-password-hint").textContent = cfg.bind_password_set
      ? "Пароль задан. Пустое поле — не менять."
      : "Пароль не задан.";
    renderSync(cfg);
  }

  function loadLdap() {
    return Api.get("/admin/config/ldap").then(function (cfg) {
      applyLdap(cfg);
      state.loaded.ldap = true;
      return cfg;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function reloadSyncStatus() {
    return Api.get("/admin/config/ldap").then(renderSync).catch(function () {
      /* статус — вспомогательная информация */
    });
  }

  function saveLdap(event) {
    event.preventDefault();
    var payload;
    try {
      payload = {
        host: el("ldap-host").value.trim(),
        port: numberValue("ldap-port", "Порт", 389, 1, 65535),
        use_ssl: el("ldap-ssl").checked,
        base_dn: el("ldap-base").value.trim(),
        bind_dn: el("ldap-bind").value.trim(),
        user_filter: el("ldap-filter").value.trim()
      };
    } catch (error) {
      notice(error.message, "error");
      return;
    }
    var password = el("ldap-password").value;
    if (password) {
      payload.bind_password = password;
    }
    run(el("ldap-save"), Api.putJson("/admin/config/ldap", payload), "Параметры AD сохранены")
      .then(function (cfg) {
        if (cfg) {
          applyLdap(cfg);
        }
      });
  }

  function syncEmployees() {
    run(el("ldap-sync"), Api.postJson("/admin/employees/sync", {}), null).then(function (result) {
      if (!result) {
        return;
      }
      notice(result.detail || "Синхронизация запущена");
      // Задание фоновое: первый статус появится через несколько секунд.
      window.setTimeout(reloadSyncStatus, 3000);
    });
  }

  /* -- SMTP ------------------------------------------------------------- */
  function applySmtp(cfg) {
    el("smtp-host").value = cfg.host || "";
    el("smtp-port").value = cfg.port;
    el("smtp-encryption").value = cfg.encryption;
    el("smtp-timeout").value = cfg.timeout;
    el("smtp-username").value = cfg.username || "";
    el("smtp-from").value = cfg.from_email || "";
    el("smtp-it").value = cfg.it_email || "";
    el("smtp-password").value = "";
    el("smtp-password-hint").textContent = cfg.password_set
      ? "Пароль задан. Пустое поле — не менять."
      : "Пароль не задан.";
  }

  function loadSmtp() {
    return Api.get("/admin/config/smtp").then(function (cfg) {
      applySmtp(cfg);
      state.loaded.smtp = true;
      return cfg;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function saveSmtp(event) {
    event.preventDefault();
    var payload;
    try {
      payload = {
        host: el("smtp-host").value.trim(),
        port: numberValue("smtp-port", "Порт", 25, 1, 65535),
        encryption: el("smtp-encryption").value,
        timeout: numberValue("smtp-timeout", "Таймаут", 10, 1, 120),
        username: el("smtp-username").value.trim(),
        from_email: el("smtp-from").value.trim(),
        it_email: el("smtp-it").value.trim()
      };
    } catch (error) {
      notice(error.message, "error");
      return;
    }
    var password = el("smtp-password").value;
    if (password) {
      payload.password = password;
    }
    run(el("smtp-save"), Api.putJson("/admin/config/smtp", payload), "Параметры SMTP сохранены")
      .then(function (cfg) {
        if (cfg) {
          applySmtp(cfg);
        }
      });
  }

  function testSmtp(event) {
    event.preventDefault();
    var to = el("smtp-test-to").value.trim();
    if (!to) {
      notice("Укажите адрес получателя тестового письма", "error");
      return;
    }
    el("smtp-test-result").textContent = "";
    run(
      el("smtp-test-submit"),
      Api.postJson("/admin/config/smtp/test", { to_email: to }),
      null
    ).then(function (result) {
      if (!result) {
        return;
      }
      el("smtp-test-result").textContent = "Письмо принято для " + result.to +
        (result.message_id ? " (id: " + result.message_id + ")" : "");
      notice("Тестовое письмо отправлено");
    });
  }

  /* -- категории -------------------------------------------------------- */
  function renderCategoryView(row, cat) {
    clear(row);
    var line = tag("div", "flex flex-wrap items-start gap-3 py-1");
    var body = tag("div", "min-w-0 flex-1");
    body.appendChild(tag("p", "font-medium", cat.name + (cat.is_active ? "" : " — выключена")));
    if (cat.description) {
      body.appendChild(tag("p", "text-xs text-slate-500 whitespace-pre-wrap", cat.description));
    }
    line.appendChild(body);

    var edit = button("Изменить", "px-2 py-1 rounded border border-slate-300 text-sm");
    edit.addEventListener("click", function () {
      renderCategoryEditor(row, cat);
    });
    line.appendChild(edit);

    var toggle = button(
      cat.is_active ? "Выключить" : "Включить",
      "px-2 py-1 rounded border border-slate-300 text-sm"
    );
    toggle.addEventListener("click", function () {
      // Выключение — мягкое удаление (DELETE), включение — обычный PATCH.
      var action = cat.is_active
        ? Api.deleteJson("/admin/categories/" + encodeURIComponent(cat.id))
        : Api.patchJson("/admin/categories/" + encodeURIComponent(cat.id), { is_active: true });
      run(
        toggle,
        action,
        cat.is_active ? "Категория выключена" : "Категория включена"
      ).then(function (updated) {
        if (updated) {
          loadCategories();
        }
      });
    });
    line.appendChild(toggle);
    row.appendChild(line);
  }

  function renderCategoryEditor(row, cat) {
    clear(row);
    var form = tag("form", "flex flex-wrap items-end gap-2 py-1");

    var nameLabel = tag("label", "text-sm flex-1 min-w-48");
    nameLabel.appendChild(tag("span", "block text-slate-600", "Название"));
    var name = tag("input", "mt-1 w-full rounded border border-slate-300 px-2 py-1");
    name.maxLength = 100;
    name.required = true;
    name.value = cat.name;
    nameLabel.appendChild(name);

    var descLabel = tag("label", "text-sm flex-1 min-w-56");
    descLabel.appendChild(tag("span", "block text-slate-600", "Описание"));
    var description = tag("input", "mt-1 w-full rounded border border-slate-300 px-2 py-1");
    description.maxLength = 500;
    description.value = cat.description || "";
    descLabel.appendChild(description);

    var save = submitButton("Сохранить", "px-3 py-1.5 rounded bg-blue-700 text-white text-sm");
    var cancel = button("Отмена", "px-3 py-1.5 rounded border border-slate-300 text-sm");
    cancel.addEventListener("click", function () {
      renderCategoryView(row, cat);
    });

    form.appendChild(nameLabel);
    form.appendChild(descLabel);
    form.appendChild(save);
    form.appendChild(cancel);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var value = name.value.trim();
      if (!value) {
        notice("Название категории не может быть пустым", "error");
        return;
      }
      run(
        save,
        Api.patchJson("/admin/categories/" + encodeURIComponent(cat.id), {
          name: value,
          description: description.value.trim(),
          is_active: cat.is_active
        }),
        "Категория сохранена"
      ).then(function (updated) {
        if (updated) {
          loadCategories();
        }
      });
    });
    row.appendChild(form);
  }

  function renderCategories(items) {
    var list = el("category-list");
    clear(list);
    items.forEach(function (cat) {
      var row = tag("li", "py-1");
      renderCategoryView(row, cat);
      list.appendChild(row);
    });
    show(el("categories-empty"), items.length === 0);
  }

  function loadCategories() {
    return Api.get("/admin/categories").then(function (items) {
      renderCategories(items);
      state.loaded.categories = true;
      return items;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function createCategory(event) {
    event.preventDefault();
    var name = el("category-new-name").value.trim();
    if (!name) {
      notice("Название категории не может быть пустым", "error");
      return;
    }
    run(
      el("category-create-submit"),
      Api.postJson("/admin/categories", {
        name: name,
        description: el("category-new-description").value.trim()
      }),
      "Категория добавлена"
    ).then(function (created) {
      if (created) {
        el("category-create-form").reset();
        loadCategories();
      }
    });
  }

  /* -- инженеры --------------------------------------------------------- */
  function usersQuery() {
    var parts = [
      "page=" + encodeURIComponent(state.users.page),
      "size=" + encodeURIComponent(PAGE_SIZE),
      "include_inactive=" + (el("users-include-inactive").checked ? "true" : "false")
    ];
    var q = el("users-q").value.trim();
    if (q) {
      parts.push("q=" + encodeURIComponent(q));
    }
    var role = el("users-role").value;
    if (role) {
      parts.push("role=" + encodeURIComponent(role));
    }
    return parts.join("&");
  }

  function renderUserView(row, user) {
    clear(row);
    var line = tag("div", "flex flex-wrap items-start gap-3 py-1");
    var body = tag("div", "min-w-0 flex-1");
    body.appendChild(tag("p", "font-medium",
      user.full_name + (user.is_active ? "" : " — выключен")));
    body.appendChild(tag("p", "text-xs text-slate-500", [
      user.login,
      roleLabel(user.role),
      user.email || "без e-mail"
    ].join(" · ")));
    line.appendChild(body);

    var edit = button("Изменить", "px-2 py-1 rounded border border-slate-300 text-sm");
    edit.addEventListener("click", function () {
      renderUserEditor(row, user);
    });
    line.appendChild(edit);
    row.appendChild(line);
  }

  function roleSelect(current, className) {
    var select = tag("select", className);
    [["engineer", "Инженер"], ["admin", "Администратор"]].forEach(function (pair) {
      var option = tag("option", null, pair[1]);
      option.value = pair[0];
      option.selected = current === pair[0];
      select.appendChild(option);
    });
    return select;
  }

  function renderUserEditor(row, user) {
    clear(row);
    var form = tag("form", "grid gap-2 md:grid-cols-2 rounded border border-slate-200 bg-slate-50 p-2 my-1");

    var nameLabel = tag("label", "text-sm");
    nameLabel.appendChild(tag("span", "block text-slate-600", "ФИО"));
    var fullName = tag("input", "mt-1 w-full rounded border border-slate-300 px-2 py-1");
    fullName.maxLength = 255;
    fullName.required = true;
    fullName.value = user.full_name;
    nameLabel.appendChild(fullName);
    form.appendChild(nameLabel);

    var emailLabel = tag("label", "text-sm");
    emailLabel.appendChild(tag("span", "block text-slate-600", "E-mail"));
    var email = tag("input", "mt-1 w-full rounded border border-slate-300 px-2 py-1");
    email.type = "email";
    email.maxLength = 255;
    email.value = user.email || "";
    emailLabel.appendChild(email);
    form.appendChild(emailLabel);

    var roleLabelNode = tag("label", "text-sm");
    roleLabelNode.appendChild(tag("span", "block text-slate-600", "Роль"));
    var role = roleSelect(user.role, "mt-1 w-full rounded border border-slate-300 px-2 py-1 bg-white");
    roleLabelNode.appendChild(role);
    form.appendChild(roleLabelNode);

    var passwordLabel = tag("label", "text-sm");
    passwordLabel.appendChild(tag("span", "block text-slate-600", "Новый пароль (необязательно)"));
    var password = tag("input", "mt-1 w-full rounded border border-slate-300 px-2 py-1");
    password.type = "password";
    password.autocomplete = "new-password";
    password.minLength = 10;
    password.maxLength = 72;
    password.placeholder = "Пусто — не менять";
    passwordLabel.appendChild(password);
    form.appendChild(passwordLabel);

    var activeLabel = tag("label", "text-sm flex items-center gap-2 md:col-span-2");
    var active = tag("input", "rounded border-slate-300");
    active.type = "checkbox";
    active.checked = Boolean(user.is_active);
    activeLabel.appendChild(active);
    activeLabel.appendChild(tag("span", null, "Учётная запись активна"));
    form.appendChild(activeLabel);

    var actions = tag("div", "flex gap-2 md:col-span-2");
    var save = submitButton("Сохранить", "px-3 py-1.5 rounded bg-blue-700 text-white text-sm");
    var cancel = button("Отмена", "px-3 py-1.5 rounded border border-slate-300 text-sm");
    cancel.addEventListener("click", function () {
      renderUserView(row, user);
    });
    actions.appendChild(save);
    actions.appendChild(cancel);
    form.appendChild(actions);

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var name = fullName.value.trim();
      if (!name) {
        notice("ФИО не может быть пустым", "error");
        return;
      }
      var payload = {
        full_name: name,
        email: email.value.trim(),
        role: role.value,
        is_active: active.checked
      };
      if (password.value) {
        if (password.value.length < 10) {
          notice("Пароль должен быть не короче 10 символов", "error");
          return;
        }
        payload.password = password.value;
      }
      run(
        save,
        Api.patchJson("/admin/users/" + encodeURIComponent(user.id), payload),
        "Учётная запись сохранена"
      ).then(function (updated) {
        if (updated) {
          loadUsers();
        }
      });
    });
    row.appendChild(form);
  }

  function renderUsers(items) {
    var list = el("user-list");
    clear(list);
    items.forEach(function (user) {
      var row = tag("li", "py-1");
      renderUserView(row, user);
      list.appendChild(row);
    });
    show(el("users-empty"), items.length === 0);

    var pages = Math.max(1, Math.ceil(state.users.total / PAGE_SIZE));
    el("users-page-info").textContent =
      "Страница " + state.users.page + " из " + pages + ", всего " + state.users.total;
    el("users-prev").disabled = state.users.page <= 1;
    el("users-next").disabled = state.users.page >= pages;
  }

  function loadUsers() {
    return Api.get("/admin/users?" + usersQuery()).then(function (page) {
      state.users.page = page.page;
      state.users.total = page.total;
      renderUsers(page.items);
      state.loaded.users = true;
      return page;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function createUser(event) {
    event.preventDefault();
    var login = el("user-new-login").value.trim();
    var password = el("user-new-password").value;
    var fullName = el("user-new-full-name").value.trim();
    if (!login || !password || !fullName) {
      notice("Логин, пароль и ФИО обязательны", "error");
      return;
    }
    if (password.length < 10) {
      notice("Пароль должен быть не короче 10 символов", "error");
      return;
    }
    run(
      el("user-create-submit"),
      Api.postJson("/admin/users", {
        login: login,
        password: password,
        full_name: fullName,
        email: el("user-new-email").value.trim(),
        role: el("user-new-role").value
      }),
      "Учётная запись создана"
    ).then(function (created) {
      if (created) {
        el("user-create-form").reset();
        state.users.page = 1;
        loadUsers();
      }
    });
  }

  /* -- сотрудники ------------------------------------------------------- */
  function employeesQuery() {
    var parts = [
      "page=" + encodeURIComponent(state.employees.page),
      "size=" + encodeURIComponent(PAGE_SIZE)
    ];
    var q = el("employees-q").value.trim();
    if (q) {
      parts.push("q=" + encodeURIComponent(q));
    }
    return parts.join("&");
  }

  function renderEmployees(items) {
    var list = el("employee-list");
    clear(list);
    items.forEach(function (employee) {
      var row = tag("li", "py-1");
      var body = tag("div", "min-w-0");
      body.appendChild(tag("p", "font-medium",
        employee.display_name + (employee.is_active ? "" : " — неактивен")));
      body.appendChild(tag("p", "text-xs text-slate-500", [
        employee.username,
        employee.department || "без подразделения",
        employee.email || "без e-mail",
        employee.phone || "без телефона"
      ].join(" · ")));
      body.appendChild(tag("p", "text-xs text-slate-400",
        employee.last_synced_at
          ? "синхронизирован " + formatDate(employee.last_synced_at)
          : "ещё не синхронизирован"));
      row.appendChild(body);
      list.appendChild(row);
    });
    show(el("employees-empty"), items.length === 0);

    var pages = Math.max(1, Math.ceil(state.employees.total / PAGE_SIZE));
    el("employees-page-info").textContent =
      "Страница " + state.employees.page + " из " + pages +
      ", всего " + state.employees.total;
    el("employees-prev").disabled = state.employees.page <= 1;
    el("employees-next").disabled = state.employees.page >= pages;
  }

  function loadEmployees() {
    return Api.get("/admin/employees?" + employeesQuery()).then(function (page) {
      state.employees.page = page.page;
      state.employees.total = page.total;
      renderEmployees(page.items);
      state.loaded.employees = true;
      return page;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  /* -- обработчики ------------------------------------------------------ */
  function bindEvents() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-admin-tab]"), function (tab) {
      tab.addEventListener("click", function () {
        var name = tab.getAttribute("data-admin-tab");
        window.history.replaceState(null, "", "#" + name);
        setTab(name, false);
      });
    });

    el("logout").addEventListener("click", function () {
      Api.clearToken();
      window.location.assign("/workspace/login");
    });

    el("ldap-form").addEventListener("submit", saveLdap);
    el("ldap-reload").addEventListener("click", function () {
      loadLdap().then(function (cfg) {
        if (cfg) {
          notice("Параметры обновлены");
        }
      });
    });
    el("ldap-sync").addEventListener("click", syncEmployees);

    el("smtp-form").addEventListener("submit", saveSmtp);
    el("smtp-reload").addEventListener("click", function () {
      loadSmtp().then(function (cfg) {
        if (cfg) {
          notice("Параметры обновлены");
        }
      });
    });
    el("smtp-test-form").addEventListener("submit", testSmtp);

    el("category-create-form").addEventListener("submit", createCategory);
    el("categories-reload").addEventListener("click", loadCategories);

    el("user-create-form").addEventListener("submit", createUser);
    el("users-filter-form").addEventListener("submit", function (event) {
      event.preventDefault();
      state.users.page = 1;
      loadUsers();
    });
    el("users-reload").addEventListener("click", loadUsers);
    el("users-prev").addEventListener("click", function () {
      if (state.users.page > 1) {
        state.users.page -= 1;
        loadUsers();
      }
    });
    el("users-next").addEventListener("click", function () {
      state.users.page += 1;
      loadUsers();
    });

    el("employees-filter-form").addEventListener("submit", function (event) {
      event.preventDefault();
      state.employees.page = 1;
      loadEmployees();
    });
    el("employees-reload").addEventListener("click", loadEmployees);
    el("employees-prev").addEventListener("click", function () {
      if (state.employees.page > 1) {
        state.employees.page -= 1;
        loadEmployees();
      }
    });
    el("employees-next").addEventListener("click", function () {
      state.employees.page += 1;
      loadEmployees();
    });
  }

  Api.on("onUnauthorized", function () {
    showGate("Сессия истекла: войдите локальной учётной записью администратора.");
  });

  function boot() {
    if (document.body.getAttribute("data-workspace-page") !== "admin") {
      return;
    }
    bindEvents();
    requireAdmin().then(function (me) {
      if (!me) {
        return null;
      }
      var hash = window.location.hash.replace(/^#/, "");
      setTab(hash || "ldap", false);
      return null;
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  return {
    PAGE_SIZE: PAGE_SIZE,
    roleLabel: roleLabel,
    state: function () {
      return state;
    }
  };
})();
