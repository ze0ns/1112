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
  var TABS = ["ldap", "smtp", "categories", "users", "employees", "sections", "pdf"];
  var LOGO_MAX_BYTES = 1024 * 1024; // зеркало LOGO_MAX_SIZE на сервере
  var LOGO_MIME = ["image/png", "image/jpeg", "image/webp"];

  var state = {
    me: null,
    tab: null,
    loaded: {},
    users: { page: 1, total: 0 },
    employees: { page: 1, total: 0 },
    access: { mode: "all", granted: 0, active_total: 0 },
    sections: { items: [], current: null } // current: null = ничего не выбрано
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
      // Режим доступа и список людей читаются вместе: подсказка над таблицей
      // должна соответствовать тем же карточкам.
      loadAccessPolicy();
      return loadEmployees();
    }
    if (name === "sections") {
      return loadSections();
    }
    if (name === "pdf") {
      return loadPdf();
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

  /* -- PDF -> Word/Excel ------------------------------------------------ */
  function applyPdf(cfg) {
    el("pdf-enabled").checked = Boolean(cfg.enabled);
    el("pdf-base-url").value = cfg.llm_base_url || "";
    el("pdf-model").value = cfg.llm_model || "";
    el("pdf-temperature").value = cfg.llm_temperature;
    el("pdf-timeout").value = cfg.llm_timeout;
    el("pdf-system-prompt").value = cfg.llm_system_prompt || "";
    el("pdf-api-key").value = "";
    el("pdf-api-key-hint").textContent = cfg.llm_api_key_set
      ? "Ключ задан. Пустое поле — не менять."
      : "Ключ не задан.";
  }

  function loadPdf() {
    return Api.get("/admin/config/pdf-converter").then(function (cfg) {
      applyPdf(cfg);
      state.loaded.pdf = true;
      return cfg;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function temperatureValue() {
    var raw = el("pdf-temperature").value.trim();
    if (!raw) {
      return 0.2;
    }
    var value = Number(raw.replace(",", "."));
    if (!isFinite(value) || value < 0 || value > 2) {
      throw new Error("Поле «Температура»: число от 0 до 2");
    }
    return value;
  }

  function savePdf(event) {
    event.preventDefault();
    var payload;
    try {
      payload = {
        enabled: el("pdf-enabled").checked,
        llm_base_url: el("pdf-base-url").value.trim(),
        llm_model: el("pdf-model").value.trim(),
        llm_temperature: temperatureValue(),
        llm_timeout: numberValue("pdf-timeout", "Таймаут", 60, 5, 300),
        llm_system_prompt: el("pdf-system-prompt").value.trim()
      };
    } catch (error) {
      notice(error.message, "error");
      return;
    }
    var key = el("pdf-api-key").value.trim();
    if (key) {
      payload.llm_api_key = key;
    }
    run(
      el("pdf-save"),
      Api.putJson("/admin/config/pdf-converter", payload),
      "Настройки конвертера сохранены"
    ).then(function (cfg) {
      if (cfg) {
        applyPdf(cfg);
      }
    });
  }

  function testPdf() {
    var trigger = el("pdf-test");
    var box = el("pdf-test-result");
    trigger.disabled = true;
    box.className = "hidden text-sm rounded px-3 py-2";
    box.textContent = "";
    Api.postJson("/admin/config/pdf-converter/test", {}).then(function (result) {
      box.className = "text-sm rounded px-3 py-2 bg-emerald-50 text-emerald-800 border border-emerald-200";
      box.textContent = "Модель «" + result.model + "» ответила за " + result.latency_ms +
        " мс: " + result.reply;
    }).catch(function (error) {
      box.className = "text-sm rounded px-3 py-2 bg-red-50 text-red-800 border border-red-200";
      box.textContent = error.message || "Модель недоступна";
    }).finally(function () {
      trigger.disabled = false;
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
    var access = el("employees-access-filter").value;
    if (access) {
      parts.push("access=" + encodeURIComponent(access));
    }
    return parts.join("&");
  }

  /* -- доступ заявителей к сервису --------------------------------------- */
  function accessHint(policy) {
    if (policy.mode === "selected") {
      return "Закрытый список: из " + policy.active_total + " активных сотрудников " +
        "доступ выдан " + policy.granted + ". Остальные получат отказ при входе.";
    }
    return "Сейчас входит любой активный сотрудник (доступ выдан вручную " +
      policy.granted + " из " + policy.active_total + " — в этом режиме флаг ни на что " +
      "не влияет).";
  }

  function applyAccessPolicy(policy) {
    state.access = policy;
    el("access-mode").value = policy.mode;
    el("access-hint").textContent = accessHint(policy);
  }

  function loadAccessPolicy() {
    return Api.get("/admin/config/access").then(function (policy) {
      applyAccessPolicy(policy);
      state.loaded.access = true;
      return policy;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function saveAccessMode() {
    var mode = el("access-mode").value;
    var selectedCount = mode === "selected" ? state.access.granted : 0;
    if (mode === "selected" && selectedCount === 0) {
      if (!window.confirm(
        "Ни одному сотруднику не выдан доступ: с закрытым списком в сервис " +
        "не войдёт ни один заявитель. Продолжить?"
      )) {
        el("access-mode").value = state.access.mode;
        return Promise.resolve(null);
      }
    }
    return run(
      el("access-save"),
      Api.putJson("/admin/config/access", { mode: mode }),
      "Режим доступа сохранён"
    ).then(function (policy) {
      if (policy) {
        applyAccessPolicy(policy);
      }
      return policy;
    });
  }

  // Пустое поле формы = «очистить» (сервер приводит пустую строку к null).
  function blankToNull(raw) {
    var value = raw.trim();
    return value || null;
  }

  function renderEmployees(items) {
    var list = el("employee-list");
    clear(list);
    items.forEach(function (employee) {
      var row = tag("li", "py-1");
      renderEmployeeView(row, employee);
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

  function renderEmployeeView(row, employee) {
    clear(row);
    var line = tag("div", "flex flex-wrap items-start gap-3 py-1");
    var body = tag("div", "min-w-0 flex-1");
    body.appendChild(tag("p", "font-medium",
      employee.display_name + (employee.is_active ? "" : " — неактивен")));
    var facts = [
      employee.username,
      employee.department || "без подразделения",
      employee.organization || "без организации",
      employee.email || "без e-mail",
      employee.phone || "без телефона"
    ];
    if (employee.sort_order > 0) {
      facts.push("порядок " + employee.sort_order);
    }
    facts.push(employee.service_access ? "доступ к сервису выдан" : "доступа к сервису нет");
    body.appendChild(tag("p", "text-xs text-slate-500", facts.join(" · ")));
    body.appendChild(tag("p", "text-xs text-slate-400",
      employee.last_synced_at
        ? "синхронизирован " + formatDate(employee.last_synced_at)
        : "ещё не синхронизирован"));
    line.appendChild(body);

    var edit = button("Изменить", "px-2 py-1 rounded border border-slate-300 text-sm");
    edit.addEventListener("click", function () {
      renderEmployeeEditor(row, employee);
    });
    line.appendChild(edit);

    if (employee.is_active) {
      // Личное разрешение: отзывов применяется сразу, без ожидания токена.
      var granted = Boolean(employee.service_access);
      var access = button(
        granted ? "Отозвать доступ" : "Выдать доступ",
        granted
          ? "px-2 py-1 rounded border border-amber-300 text-amber-800 text-sm hover:bg-amber-50"
          : "px-2 py-1 rounded border border-emerald-300 text-emerald-700 text-sm hover:bg-emerald-50"
      );
      access.title = granted
        ? "Перестать пускать сотрудника в сервис; заявки и карточка сохранятся"
        : "Разрешить вход в сервис; работает в режиме «только с доступом»";
      access.addEventListener("click", function () {
        run(
          access,
          Api.putJson(
            "/admin/employees/" + encodeURIComponent(employee.id) + "/access",
            { granted: !granted }
          ),
          granted ? "Доступ отозван" : "Доступ выдан"
        ).then(function (updated) {
          if (updated) {
            renderEmployeeView(row, updated);
          }
          return loadAccessPolicy();
        });
      });
      line.appendChild(access);
    }

    if (employee.is_active) {
      var remove = button(
        "Удалить",
        "px-2 py-1 rounded border border-red-300 text-red-700 text-sm hover:bg-red-50"
      );
      remove.title = "Скрыть из всех разделов справочника; вернуть — кнопка «Вернуть»";
      remove.addEventListener("click", function () {
        run(
          remove,
          Api.deleteJson("/admin/employees/" + encodeURIComponent(employee.id)),
          "Сотрудник скрыт из справочника"
        ).then(function (result) {
          loadEmployees();
        });
      });
      line.appendChild(remove);
    } else {
      var restore = button(
        "Вернуть",
        "px-2 py-1 rounded border border-emerald-300 text-emerald-700 text-sm hover:bg-emerald-50"
      );
      restore.title = "Вернуть карточку в разделы справочника";
      restore.addEventListener("click", function () {
        run(
          restore,
          Api.postJson("/admin/employees/" + encodeURIComponent(employee.id) + "/restore", {}),
          "Сотрудник возвращён в справочник"
        ).then(function (result) {
          loadEmployees();
        });
      });
      line.appendChild(restore);
    }

    row.appendChild(line);
  }

  function labeledInput(labelText, input, hint) {
    var label = tag("label", "text-sm");
    label.appendChild(tag("span", "block text-slate-600", labelText));
    input.className = "mt-1 w-full rounded border border-slate-300 px-2 py-1";
    label.appendChild(input);
    if (hint) {
      label.appendChild(tag("span", "block text-xs text-slate-400 mt-0.5", hint));
    }
    return label;
  }

  function renderEmployeeEditor(row, employee) {
    clear(row);
    var form = tag("form", "grid gap-2 md:grid-cols-2 rounded border border-slate-200 bg-slate-50 p-2 my-1");

    function inputOf(maxLength, value, type) {
      var node = tag("input", "");
      if (type) {
        node.type = type;
      }
      node.maxLength = maxLength;
      node.value = value || "";
      return node;
    }

    // ФИО и отдел по умолчанию из AD; правка закрепляется в manual_fields,
    // галочка «Не обновлять из AD» ниже закрепляет их даже без изменения.
    var lastName = inputOf(100, employee.last_name);
    form.appendChild(labeledInput("Фамилия", lastName));

    var firstName = inputOf(100, employee.first_name);
    form.appendChild(labeledInput("Имя", firstName));

    // Отчество необязательное; пустое значение — просто "" (колонка NOT NULL).
    var middleName = inputOf(100, employee.middle_name);
    form.appendChild(labeledInput("Отчество", middleName));

    var department = inputOf(255, employee.department);
    form.appendChild(labeledInput("Отдел", department,
      "Группа справа в публичном справочнике; по умолчанию из AD"));

    var position = inputOf(150, employee.position);
    form.appendChild(labeledInput("Должность", position));

    var email = inputOf(255, employee.email, "email");
    form.appendChild(labeledInput("E-mail", email));

    var phone = inputOf(50, employee.phone);
    form.appendChild(labeledInput("Телефон", phone, "добавочный или внутренний"));

    var mobile = inputOf(50, employee.mobile_phone, "tel");
    form.appendChild(labeledInput("Мобильный телефон", mobile));

    var messenger = inputOf(100, employee.messenger);
    form.appendChild(labeledInput("Мессенджеры", messenger, "через пробел: tg:login, wa:+7…, skype:login"));

    // Разделы публичного справочника — это значения этого поля.
    var organization = inputOf(255, employee.organization);
    form.appendChild(labeledInput("Организация", organization,
      "Раздел-вкладка публичного справочника; пусто — «Без организации»"));

    // «Порядок 1–100» — приоритет перед алфавитом в своём отделе.
    var order = inputOf(3, employee.sort_order > 0 ? String(employee.sort_order) : "", "number");
    order.min = "1";
    order.max = "100";
    form.appendChild(labeledInput("Порядок (1–100)", order,
      "Пусто — по алфавиту. Виден только администраторам"));

    var note = tag("textarea", "mt-1 w-full rounded border border-slate-300 px-2 py-1");
    note.rows = 2;
    note.maxLength = 500;
    note.value = employee.note || "";
    form.appendChild(labeledInput("Заметка", note, "показывается в карточке справочника"));

    // Закрепление от AD: галочка отправляет ФИО и отдел даже без изменения
    // значений — сервер записывает их в manual_fields. Снять закрепление —
    // кнопка «Сбросить ручные поля» ниже.
    var pinFromAd = tag("input", "");
    pinFromAd.type = "checkbox";
    var pinLabel = tag("label", "md:col-span-2 text-sm");
    pinLabel.appendChild(pinFromAd);
    pinLabel.appendChild(tag("span", "inline-block ml-1 align-middle text-slate-600",
      "Не обновлять из AD"));
    pinLabel.appendChild(tag("span", "block text-xs text-slate-400 mt-0.5",
      "Закрепит ФИО и отдел: синхронизация с каталогом их не перезапишет; снять закрепление — «Сбросить ручные поля»"));
    form.appendChild(pinLabel);

    var actions = tag("div", "flex flex-wrap gap-2 md:col-span-2");
    var save = submitButton("Сохранить", "px-3 py-1.5 rounded bg-blue-700 text-white text-sm");
    var cancel = button("Отмена", "px-3 py-1.5 rounded border border-slate-300 text-sm");
    cancel.addEventListener("click", function () {
      renderEmployeeView(row, employee);
    });
    actions.appendChild(save);
    actions.appendChild(cancel);

    var pinned = employee.manual_fields || [];
    if (pinned.length) {
      var reset = button(
        "Сбросить ручные поля (" + pinned.length + ")",
        "px-3 py-1.5 rounded border border-amber-400 text-amber-800 text-sm hover:bg-amber-50"
      );
      reset.title = "Вернуть поля под управление синхронизации: " + pinned.join(", ");
      reset.addEventListener("click", function () {
        run(
          reset,
          Api.postJson(
            "/admin/employees/" + encodeURIComponent(employee.id) + "/reset-manual",
            {}
          ),
          "Ручные поля сброшены — синхронизация снова будет их обновлять"
        ).then(function (updated) {
          if (updated) {
            loadEmployees();
          }
        });
      });
      actions.appendChild(reset);
    }
    form.appendChild(actions);

    form.addEventListener("submit", function (event) {
      event.preventDefault();

      var next = {
        first_name: (firstName.value || "").trim(),
        last_name: (lastName.value || "").trim(),
        middle_name: (middleName.value || "").trim(),
        department: blankToNull(department.value),
        position: blankToNull(position.value),
        email: blankToNull(email.value),
        phone: blankToNull(phone.value),
        mobile_phone: blankToNull(mobile.value),
        messenger: blankToNull(messenger.value),
        organization: blankToNull(organization.value),
        note: blankToNull(note.value),
        sort_order: 0
      };
      if (!next.first_name || !next.last_name) {
        notice("Фамилия и имя не могут быть пустыми", "error");
        return;
      }
      var rawOrder = order.value.trim();
      if (rawOrder) {
        var parsed = Number(rawOrder);
        if (!Number.isInteger(parsed) || parsed < 1 || parsed > 100) {
          notice("Порядок: целое число от 1 до 100 или пустое поле", "error");
          return;
        }
        next.sort_order = parsed;
      }

      // Отправляем только изменённое: сервер закрепляет присланные поля
      // (manual_fields), и лишний ключ навсегда отключил бы синхронизацию
      // этого поля из AD. Галочка «Не обновлять из AD» отправляет ФИО и
      // отдел даже без изменения значений, чтобы закрепить их от каталога.
      var pinnedFromAd = ["first_name", "last_name", "middle_name", "department"];
      var payload = {};
      Object.keys(next).forEach(function (key) {
        if (next[key] !== employee[key] ||
            (pinFromAd.checked && pinnedFromAd.indexOf(key) >= 0)) {
          payload[key] = next[key];
        }
      });
      if (!Object.keys(payload).length) {
        renderEmployeeView(row, employee);
        return;
      }

      run(
        save,
        Api.patchJson("/admin/employees/" + encodeURIComponent(employee.id), payload),
        "Карточка сохранена"
      ).then(function (updated) {
        if (updated) {
          loadEmployees();
        }
      });
    });
    row.appendChild(form);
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

  /* -- шапки разделов справочника --------------------------------------- */
  function sectionPath(name) {
    return "/admin/phonebook/organizations/" + encodeURIComponent(name);
  }

  function loadSections() {
    return Api.get("/phonebook/sections").then(function (items) {
      state.sections.items = items;
      renderSectionList();
      state.loaded.sections = true;
      return items;
    }).catch(function (error) {
      notice(error.message, "error");
      return null;
    });
  }

  function renderSectionList() {
    var list = el("section-list");
    clear(list);
    var editable = state.sections.items.filter(function (item) {
      return item.organization !== null;
    });
    show(el("sections-empty"), editable.length === 0);
    editable.forEach(function (item) {
      var row = tag("li", "");
      var pick = button(
        item.organization + " (" + item.count + ")",
        "w-full text-left px-2 py-1.5 rounded text-sm " + (
          state.sections.current === item.organization
            ? "bg-slate-900 text-white"
            : "hover:bg-slate-100"
        )
      );
      pick.addEventListener("click", function () {
        selectSection(item.organization);
      });
      row.appendChild(pick);
      list.appendChild(row);
    });
    // Раздел «Без организации» существует, но шапки у него нет.
    var orphan = state.sections.items.filter(function (item) {
      return item.organization === null;
    });
    if (orphan.length) {
      var row = tag("li", "text-xs text-slate-400 px-2 py-1.5",
        "Без организации (" + orphan[0].count + ") — шапки нет");
      list.appendChild(row);
    }
  }

  function selectSection(name) {
    state.sections.current = name;
    renderSectionList();
    Api.get("/phonebook/page?organization=" + encodeURIComponent(name))
      .then(function (page) {
        applySectionHeader(page.header);
      })
      .catch(function (error) {
        notice(error.message, "error");
      });
  }

  function applySectionHeader(header) {
    show(el("section-editor"), true);
    el("section-title").textContent = header.organization;
    el("section-phone").value = header.phone || "";
    el("section-email").value = header.email || "";
    el("section-site").value = header.site || "";
    el("section-address").value = header.address || "";
    renderLogoPreview(header.logo_url);
  }

  function renderLogoPreview(logoUrl) {
    var image = el("logo-preview");
    show(el("logo-empty"), !logoUrl);
    show(image, Boolean(logoUrl));
    if (logoUrl) {
      image.src = logoUrl;
    } else {
      image.removeAttribute("src");
    }
    el("logo-remove").disabled = !logoUrl;
  }

  function saveSectionHeader(event) {
    event.preventDefault();
    var name = state.sections.current;
    if (!name) {
      notice("Сначала выберите раздел", "error");
      return;
    }
    run(
      el("section-save"),
      Api.patchJson(sectionPath(name), {
        phone: el("section-phone").value.trim(),
        email: el("section-email").value.trim(),
        site: el("section-site").value.trim(),
        address: el("section-address").value.trim()
      }),
      "Шапка раздела сохранена"
    ).then(function (header) {
      if (header) {
        applySectionHeader(header);
      }
    });
  }

  function uploadLogo() {
    var name = state.sections.current;
    var file = el("logo-file").files[0];
    if (!name || !file) {
      return;
    }
    if (LOGO_MIME.indexOf(file.type) < 0) {
      notice("Логотип: PNG, JPEG или WebP", "error");
      return;
    }
    if (file.size > LOGO_MAX_BYTES) {
      notice("Логотип не должен превышать 1 МБ", "error");
      return;
    }
    run(
      el("logo-upload"),
      Api.postMultipart(sectionPath(name) + "/logo", {}, file, "file"),
      "Логотип загружен"
    ).then(function (header) {
      if (header) {
        el("logo-file").value = "";
        el("logo-upload").disabled = true;
        applySectionHeader(header);
      }
    });
  }

  function removeLogo() {
    var name = state.sections.current;
    if (!name) {
      return;
    }
    run(
      el("logo-remove"),
      Api.deleteJson(sectionPath(name) + "/logo"),
      "Логотип удалён"
    ).then(function (header) {
      if (header) {
        applySectionHeader(header);
      }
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

    el("pdf-form").addEventListener("submit", savePdf);
    el("pdf-reload").addEventListener("click", function () {
      loadPdf().then(function (cfg) {
        if (cfg) {
          notice("Параметры обновлены");
        }
      });
    });
    el("pdf-test").addEventListener("click", testPdf);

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
    el("employees-access-filter").addEventListener("change", function () {
      state.employees.page = 1;
      loadEmployees();
    });
    el("access-save").addEventListener("click", saveAccessMode);
    el("employees-reload").addEventListener("click", function () {
      loadAccessPolicy();
      return loadEmployees();
    });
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

    el("sections-reload").addEventListener("click", loadSections);
    el("section-form").addEventListener("submit", saveSectionHeader);
    el("logo-file").addEventListener("change", function () {
      el("logo-upload").disabled = !el("logo-file").files.length;
    });
    el("logo-upload").addEventListener("click", uploadLogo);
    el("logo-remove").addEventListener("click", removeLogo);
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
