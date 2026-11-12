/*
 * Публичный телефонный справочник (страница /phonebook).
 *
 * Страница открыта всем: дерево и карточки читаются без авторизации,
 * администратор заходит по локальной учётной записи ИТ-отдела
 * (POST /api/auth/login) и получает панель правки структуры. Токен лежит
 * в отдельном ключе localStorage (data-token-key на <body>), чтобы не
 * смешиваться с сессией заявителя на том же origin.
 *
 * Правила, повторяющие сервер:
 *   - поиск и фильтр по узлу выполняются на сервере (/api/phonebook/entries);
 *   - «Без отдела» — псевдо-узел без id: по нему нельзя править структуру;
 *   - филиал всегда корень, подразделение обязано иметь родителя;
 *   - порядок сотрудников узла применяется целиком списком идентификаторов.
 *
 * Пользовательские строки попадают в DOM исключительно через textContent.
 */
var Directory = (function () {
  "use strict";

  var PAGE_SIZE = 24;
  var FULL_PAGE_SIZE = 100; // зеркало MAX_PAGE_SIZE на сервере
  var SEARCH_DELAY_MS = 250;

  var state = {
    tree: [],
    selected: null,   // id узла (строка) | "unassigned" | null
    expanded: {},     // id -> bool, по умолчанию раскрыто всё
    q: "",
    page: 1,
    total: 0,
    timer: null,
    request: 0,
    loading: false,
    admin: false,
    orderIds: []      // ручной порядок сотрудников выбранного узла (админ)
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

  function notice(message, kind) {
    var box = el("notice");
    if (!message) {
      box.classList.add("hidden");
      box.textContent = "";
      return;
    }
    box.textContent = message;
    box.className = "text-sm rounded px-3 py-2 no-print " +
      (kind === "error" ? "bg-red-100 text-red-800" : "bg-emerald-100 text-emerald-800");
  }

  function fail(error) {
    var detail = error && error.detail;
    notice(detail || (error && error.message) || "Не удалось загрузить данные", "error");
  }

  // --- дерево -------------------------------------------------------------

  async function loadTree() {
    el("tree-loading").classList.remove("hidden");
    try {
      state.tree = await Api.get("/phonebook/tree");
    } catch (error) {
      fail(error);
      return;
    } finally {
      el("tree-loading").classList.add("hidden");
    }
    renderTree();
  }

  function nodeKey(node) {
    return node.id || "unassigned";
  }

  function findNode(nodes, key) {
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodeKey(nodes[i]) === key) {
        return nodes[i];
      }
      var found = findNode(nodes[i].children || [], key);
      if (found) {
        return found;
      }
    }
    return null;
  }

  function descendantIds(node, out) {
    out = out || {};
    (node.children || []).forEach(function (child) {
      out[nodeKey(child)] = true;
      descendantIds(child, out);
    });
    return out;
  }

  function flatten(nodes, out, parentName) {
    nodes.forEach(function (node) {
      out.push({ node: node, parentName: parentName || "" });
      flatten(node.children || [], out, node.name);
    });
    return out;
  }

  function renderTree() {
    var root = el("node-tree");
    root.textContent = "";
    if (!state.tree.length) {
      el("tree-empty").classList.remove("hidden");
      return;
    }
    el("tree-empty").classList.add("hidden");
    state.tree.forEach(function (node) {
      root.appendChild(renderNodeRow(node, 0));
    });
  }

  function renderNodeRow(node, depth) {
    var key = nodeKey(node);
    var li = document.createElement("li");
    var row = tag(
      "div",
      "group flex items-center gap-1 rounded px-2 py-1 cursor-pointer hover:bg-slate-100" +
        (state.selected === key ? " bg-indigo-50 ring-1 ring-indigo-300" : "")
    );
    row.style.paddingLeft = (8 + depth * 14) + "px";

    var hasChildren = (node.children || []).length > 0;
    var isOpen = state.expanded[key] !== false;
    var toggle = tag(
      "button",
      "w-5 shrink-0 text-slate-400 hover:text-slate-700" + (hasChildren ? "" : " opacity-0"),
      hasChildren ? (isOpen ? "▾" : "▸") : "·"
    );
    toggle.type = "button";
    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      if (!hasChildren) {
        return;
      }
      state.expanded[key] = !isOpen;
      renderTree();
    });

    var label = tag("span", "flex-1 truncate", node.name);
    var count = tag("span", "text-xs text-slate-400", String(node.count));
    row.appendChild(toggle);
    row.appendChild(label);
    row.appendChild(count);
    row.addEventListener("click", function () {
      selectNode(state.selected === key ? null : key);
    });

    li.appendChild(row);
    if (hasChildren && isOpen) {
      var sub = document.createElement("ul");
      sub.className = "space-y-0.5";
      node.children.forEach(function (child) {
        sub.appendChild(renderNodeRow(child, depth + 1));
      });
      li.appendChild(sub);
    }
    return li;
  }

  function selectNode(key) {
    state.selected = key;
    state.page = 1;
    state.orderIds = [];
    renderTree();
    renderNodeCard();
    loadEntries();
  }

  // Контакты выбранного узла (филиал/отдел).
  function renderNodeCard() {
    var box = el("node-card");
    box.textContent = "";
    if (!state.selected) {
      box.classList.add("hidden");
      return;
    }
    var node = findNode(state.tree, state.selected);
    if (!node) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    var title = tag("div", "font-semibold", node.name + (node.id ? "" : ""));
    box.appendChild(title);

    var lines = [];
    if (node.phone) {
      lines.push(["Телефон", node.phone, "tel:" + node.phone.replace(/[^\d+]/g, "")]);
    }
    if (node.email) {
      lines.push(["E-mail", node.email, "mailto:" + node.email]);
    }
    if (node.site) {
      lines.push(["Сайт", node.site, null]);
    }
    if (node.address) {
      lines.push(["Адрес", node.address, null]);
    }
    lines.forEach(function (line) {
      var row = tag("div", "pt-1");
      row.appendChild(tag("span", "text-slate-500", line[0] + ": "));
      if (line[2]) {
        var link = tag("a", "underline hover:text-blue-700", line[1]);
        link.href = line[2];
        row.appendChild(link);
      } else {
        row.appendChild(tag("span", "", line[1]));
      }
      box.appendChild(row);
    });
  }

  // --- карточки сотрудников ----------------------------------------------

  async function loadEntries() {
    var token = ++state.request;
    state.loading = true;
    el("loading").classList.remove("hidden");

    var allAtOnce = state.admin && state.selected && state.selected !== "unassigned";
    try {
      var items = [];
      var total = 0;
      if (allAtOnce) {
        // Админ переставляет карточки: нужен весь узел целиком, а не страница.
        var page = 1;
        for (;;) {
          var part = await fetchEntries(page, FULL_PAGE_SIZE);
          if (token !== state.request) {
            return;
          }
          items = items.concat(part.items);
          total = part.total;
          if (items.length >= total || !part.items.length) {
            break;
          }
          page += 1;
        }
      } else {
        var data = await fetchEntries(state.page, PAGE_SIZE);
        if (token !== state.request) {
          return;
        }
        items = data.items;
        total = data.total;
      }
      state.total = total;
      renderEntries(items, allAtOnce);
    } catch (error) {
      if (token === state.request) {
        fail(error);
      }
    } finally {
      if (token === state.request) {
        el("loading").classList.add("hidden");
        state.loading = false;
      }
    }
  }

  function entryParams(page, size) {
    var params = new URLSearchParams();
    if (state.q) {
      params.set("q", state.q);
    }
    if (state.selected === "unassigned") {
      params.set("unassigned", "true");
    } else if (state.selected) {
      params.set("node_id", state.selected);
    }
    params.set("page", String(page));
    params.set("size", String(size));
    return params;
  }

  function fetchEntries(page, size) {
    return Api.get("/phonebook/entries?" + entryParams(page, size).toString());
  }

  function renderEntries(items, orderedMode) {
    var box = el("results");
    box.textContent = "";
    var pages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));

    if (orderedMode) {
      state.orderIds = items.map(function (item) { return item.id; });
    }

    el("empty").classList.toggle("hidden", items.length > 0);

    items.forEach(function (entry, index) {
      box.appendChild(renderEntryCard(entry, orderedMode ? index : -1));
    });

    var summaryParts = ["Найдено: " + state.total];
    if (state.q) {
      summaryParts.push("по запросу «" + state.q + "»");
    }
    el("summary").textContent = summaryParts.join(" ");

    var pagerVisible = !orderedMode;
    el("prev").classList.toggle("invisible", !pagerVisible);
    el("next").classList.toggle("invisible", !pagerVisible);
    el("page-info").textContent = pagerVisible ? state.page + " / " + pages : "";
    el("prev").disabled = state.page <= 1;
    el("next").disabled = state.page >= pages;
  }

  function contactRow(label, value, href) {
    var row = tag("div", "flex gap-2 text-sm");
    row.appendChild(tag("span", "w-28 shrink-0 text-slate-500", label));
    if (href) {
      var link = tag("a", "underline hover:text-blue-700 break-all", value);
      link.href = href;
      row.appendChild(link);
    } else {
      row.appendChild(tag("span", "break-all", value));
    }
    return row;
  }

  function renderEntryCard(entry, orderIndex) {
    var card = tag("article", "entry-card rounded-lg border border-slate-200 p-3");

    var head = tag("div", "flex items-start gap-2");
    var nameBlock = tag("div", "min-w-0 flex-1");
    nameBlock.appendChild(tag("h3", "font-semibold text-sm truncate", entry.display_name));
    if (entry.position) {
      nameBlock.appendChild(tag("p", "text-xs text-slate-500 truncate", entry.position));
    }
    head.appendChild(nameBlock);

    if (orderIndex >= 0 && state.admin) {
      var up = tag("button", "px-1.5 py-0.5 rounded border border-slate-300 text-xs hover:bg-slate-50", "↑");
      var down = tag("button", "px-1.5 py-0.5 rounded border border-slate-300 text-xs hover:bg-slate-50", "↓");
      up.type = down.type = "button";
      up.title = "Выше";
      down.title = "Ниже";
      up.disabled = orderIndex === 0;
      down.disabled = orderIndex === state.orderIds.length - 1;
      up.addEventListener("click", function () { moveEntry(orderIndex, -1); });
      down.addEventListener("click", function () { moveEntry(orderIndex, +1); });
      head.appendChild(up);
      head.appendChild(down);
    }
    card.appendChild(head);

    var contacts = tag("div", "mt-2 space-y-0.5");
    if (entry.phone) {
      contacts.appendChild(contactRow("Добавочный", entry.phone, "tel:" + entry.phone.replace(/[^\d+]/g, "")));
    }
    if (entry.mobile_phone) {
      contacts.appendChild(contactRow("Мобильный", entry.mobile_phone, "tel:" + entry.mobile_phone.replace(/[^\d+]/g, "")));
    }
    if (entry.email) {
      contacts.appendChild(contactRow("E-mail", entry.email, "mailto:" + entry.email));
    }
    var messenger = messengerLinks(entry.messenger);
    if (messenger) {
      var row = tag("div", "flex gap-2 text-sm");
      row.appendChild(tag("span", "w-28 shrink-0 text-slate-500", "Мессенджеры"));
      row.appendChild(messenger);
      contacts.appendChild(row);
    }
    if (contacts.childNodes.length) {
      card.appendChild(contacts);
    }
    if (entry.note) {
      card.appendChild(tag("p", "mt-2 text-xs text-slate-600 border-t border-slate-100 pt-2", entry.note));
    }
    return card;
  }

  /* «tg:login», «wa:+7…», «skype:login» — кликабельные ссылки. */
  function messengerLinks(value) {
    if (!value) {
      return null;
    }
    var wrap = tag("span", "flex flex-wrap gap-2");
    String(value).split(/[\s,;]+/).forEach(function (token) {
      var idx = token.indexOf(":");
      if (idx <= 0) {
        return;
      }
      var scheme = token.slice(0, idx).toLowerCase();
      var rest = token.slice(idx + 1);
      var href = null;
      if (scheme === "tg") {
        href = "https://t.me/" + encodeURIComponent(rest);
      } else if (scheme === "wa") {
        var digits = rest.replace(/[^\d]/g, "");
        if (digits) {
          href = "https://wa.me/" + digits;
        }
      } else if (scheme === "skype") {
        href = "skype:" + rest + "?action=call";
      }
      var link = tag("a", "underline hover:text-blue-700", token);
      if (href) {
        link.href = href;
      }
      wrap.appendChild(link);
    });
    return wrap.childNodes.length ? wrap : null;
  }

  // --- поиск --------------------------------------------------------------

  function scheduleSearch() {
    if (state.timer) {
      clearTimeout(state.timer);
    }
    state.timer = setTimeout(function () {
      state.q = el("search").value.trim();
      state.page = 1;
      loadEntries();
    }, SEARCH_DELAY_MS);
  }

  // --- обратная связь ------------------------------------------------------

  function openFeedback() {
    var dialog = el("feedback-dialog");
    el("fb-error").textContent = "";
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.classList.remove("hidden");
    }
  }

  function closeDialog(dialog) {
    if (typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    } else {
      dialog.classList.add("hidden");
    }
  }

  async function submitFeedback(event) {
    event.preventDefault();
    var button = event.target.querySelector('button[type="submit"]');
    var payload = {
      name: el("fb-name").value.trim() || null,
      contact: el("fb-contact").value.trim() || null,
      message: el("fb-message").value.trim()
    };
    if (payload.message.length < 10) {
      el("fb-error").textContent = "Сообщение должно быть не короче 10 символов";
      return;
    }
    button.disabled = true;
    try {
      var accepted = await Api.postJson("/phonebook/feedback", payload);
      closeDialog(el("feedback-dialog"));
      el("feedback-form").reset();
      notice("Спасибо! Заявка №" + accepted.number + " передана в ИТ-отдел.");
    } catch (error) {
      var retry = error && error.headers && error.headers.get
        ? error.headers.get("Retry-After")
        : null;
      el("fb-error").textContent =
        (error && (error.detail || error.message)) +
        (retry ? " Повторите через " + Math.ceil(Number(retry) / 60) + " минут." : "");
    } finally {
      button.disabled = false;
    }
  }

  // --- админ-режим ---------------------------------------------------------

  function isAdmin() {
    return Api.getToken() !== null;
  }

  async function enterAdmin() {
    var dialog = el("admin-dialog");
    el("admin-error").textContent = "";
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.classList.remove("hidden");
    }
  }

  async function submitAdminLogin(event) {
    event.preventDefault();
    var button = event.target.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      var token = await Api.postForm("/auth/login", {
        username: el("admin-login").value.trim(),
        password: el("admin-password").value
      });
      Api.setToken(token.access_token);
      closeDialog(el("admin-dialog"));
      el("admin-form").reset();
      state.admin = true;
      renderAdminBar();
      notice("Режим администратора включён.");
      loadEntries(); // показать кнопки перестановки, если выбран узел
    } catch (error) {
      el("admin-error").textContent =
        error && error.detail ? error.detail : "Неверный логин или пароль";
    } finally {
      button.disabled = false;
    }
  }

  function exitAdmin() {
    Api.clearToken();
    state.admin = false;
    state.orderIds = [];
    renderAdminBar();
    loadEntries();
  }

  function renderAdminBar() {
    var bar = el("admin-bar");
    bar.classList.toggle("hidden", !state.admin);
    if (!state.admin) {
      return;
    }
    el("admin-who").textContent = "Администратор";
    var node = state.selected ? findNode(state.tree, state.selected) : null;
    var editable = !!(node && node.id);
    ["rename", "move", "delete"].forEach(function (action) {
      var button = document.querySelector('[data-admin="' + action + '"]');
      if (button) {
        button.disabled = !editable;
      }
    });
    el("admin-hint").textContent = editable
      ? (node.name + (node.node_type === "branch" ? " (филиал)" : ""))
      : "выберите узел в дереве";
  }

  function adminAction(action) {
    var node = state.selected ? findNode(state.tree, state.selected) : null;
    if (!node || !node.id) {
      notice("Сначала выберите узел в дереве", "error");
      return;
    }
    if (action === "add-node") {
      openAddNodeDialog();
    } else if (action === "rename") {
      doRename(node);
    } else if (action === "move") {
      openMoveDialog(node);
    } else if (action === "delete") {
      doDelete(node);
    } else if (action === "logout") {
      exitAdmin();
    }
  }

  function doRename(node) {
    var name = window.prompt("Новое имя узла", node.name);
    if (name === null) {
      return;
    }
    name = name.trim();
    if (!name || name === node.name) {
      return;
    }
    Api.patchJson("/admin/phonebook/nodes/" + node.id, { name: name })
      .then(function () {
        notice("Узел переименован.");
        loadTree().then(renderAdminBar);
      })
      .catch(fail);
  }

  function parentOptions(excludeKey) {
    var options = flatten(state.tree, []);
    var excluded = excludeKey ? descendantIds(findNode(state.tree, excludeKey), {}) : {};
    if (excludeKey) {
      excluded[excludeKey] = true;
    }
    return options.filter(function (item) {
      return !excluded[nodeKey(item.node)];
    });
  }

  function openMoveDialog(node) {
    var dialog = el("move-dialog");
    var select = el("move-parent");
    select.textContent = "";
    if (node.node_type === "branch") {
      notice("Филиал всегда находится в корне — переносить некуда.", "error");
      return;
    }
    parentOptions(nodeKey(node)).forEach(function (item) {
      var option = tag("option", "", item.node.name);
      option.value = nodeKey(item.node);
      select.appendChild(option);
    });
    if (!select.options.length) {
      notice("Нет доступных узлов для переноса.", "error");
      return;
    }
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.classList.remove("hidden");
    }
  }

  function submitMove(event) {
    event.preventDefault();
    var node = state.selected ? findNode(state.tree, state.selected) : null;
    if (!node || !node.id) {
      return;
    }
    var target = el("move-parent").value;
    closeDialog(el("move-dialog"));
    Api.patchJson("/admin/phonebook/nodes/" + node.id, { parent_id: target })
      .then(function () {
        notice("Узел перенесён.");
        loadTree().then(renderAdminBar);
      })
      .catch(fail);
  }

  function doDelete(node) {
    var ok = window.confirm(
      "Удалить узел «" + node.name + "»? Сначала нужно перенести его сотрудников и дочерние узлы."
    );
    if (!ok) {
      return;
    }
    Api.deleteJson("/admin/phonebook/nodes/" + node.id)
      .then(function () {
        state.selected = null;
        notice("Узел удалён.");
        loadTree().then(function () {
          renderNodeCard();
          loadEntries();
        });
      })
      .catch(fail);
  }

  function openAddNodeDialog() {
    var dialog = el("add-dialog");
    var parentSelect = el("add-parent");
    parentSelect.textContent = "";
    var rootOption = tag("option", "", "— корень (филиал) —");
    rootOption.value = "";
    parentSelect.appendChild(rootOption);
    flatten(state.tree, []).forEach(function (item) {
      var option = tag("option", "", item.node.name);
      option.value = nodeKey(item.node);
      parentSelect.appendChild(option);
    });
    el("add-form").reset();
    syncAddTypeUi();
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.classList.remove("hidden");
    }
  }

  function syncAddTypeUi() {
    var isBranch = el("add-type").value === "branch";
    el("add-parent-wrap").classList.toggle("hidden", isBranch);
  }

  function submitAddNode(event) {
    event.preventDefault();
    var payload = {
      node_type: el("add-type").value,
      name: el("add-name").value.trim()
    };
    if (!payload.name) {
      return;
    }
    if (payload.node_type === "department") {
      var parentId = el("add-parent").value;
      if (!parentId) {
        notice("Подразделение должно быть вложено в филиал или отдел", "error");
        return;
      }
      payload.parent_id = parentId;
    }
    ["phone", "email", "site", "address"].forEach(function (field) {
      var value = el("add-" + field).value.trim();
      payload[field] = value || null;
    });
    closeDialog(el("add-dialog"));
    Api.postJson("/admin/phonebook/nodes", payload)
      .then(function (created) {
        notice("Узел «" + created.name + "» создан.");
        state.selected = created.id;
        loadTree().then(function () {
          renderNodeCard();
          loadEntries();
        });
      })
      .catch(fail);
  }

  // --- порядок сотрудников узла -------------------------------------------

  function moveEntry(index, direction) {
    var target = index + direction;
    if (target < 0 || target >= state.orderIds.length) {
      return;
    }
    var ids = state.orderIds.slice();
    var moved = ids[index];
    ids[index] = ids[target];
    ids[target] = moved;
    state.orderIds = ids;

    // Перерисовать без запроса: порядок уже в состоянии.
    renderEntriesFromCache();

    var node = state.selected ? findNode(state.tree, state.selected) : null;
    if (!node || !node.id) {
      return;
    }
    Api.postJson("/admin/phonebook/nodes/" + node.id + "/employees/order", {
      employee_ids: ids
    }).catch(function (error) {
      fail(error);
      loadEntries(); // вернуть серверный порядок
    });
  }

  var cachedItems = null;

  function renderEntriesFromCache() {
    if (!cachedItems) {
      return;
    }
    // Кэш хранит серверный порядок; перестановка живёт в state.orderIds.
    var pos = {};
    state.orderIds.forEach(function (id, index) {
      pos[id] = index;
    });
    var items = cachedItems.slice().sort(function (a, b) {
      var pa = pos[a.id] === undefined ? 0 : pos[a.id];
      var pb = pos[b.id] === undefined ? 0 : pos[b.id];
      return pa - pb;
    });
    renderEntries(items, true);
  }

  // --- инициализация -------------------------------------------------------

  function init() {
    el("search-form").addEventListener("submit", function (event) {
      event.preventDefault();
      if (state.timer) {
        clearTimeout(state.timer);
      }
      state.q = el("search").value.trim();
      state.page = 1;
      loadEntries();
    });
    el("search").addEventListener("input", scheduleSearch);
    el("reset").addEventListener("click", function () {
      el("search").value = "";
      state.q = "";
      state.page = 1;
      if (state.selected) {
        state.selected = null;
        renderTree();
        renderNodeCard();
      }
      loadEntries();
    });
    el("tree-reset").addEventListener("click", function () {
      selectNode(null);
    });
    el("prev").addEventListener("click", function () {
      if (state.page > 1) {
        state.page -= 1;
        loadEntries();
      }
    });
    el("next").addEventListener("click", function () {
      state.page += 1;
      loadEntries();
    });
    el("print").addEventListener("click", function () {
      window.print();
    });

    el("feedback-open").addEventListener("click", openFeedback);
    el("fb-close").addEventListener("click", function () {
      closeDialog(el("feedback-dialog"));
    });
    el("feedback-form").addEventListener("submit", submitFeedback);

    el("admin-toggle").addEventListener("click", function () {
      if (state.admin) {
        exitAdmin();
      } else {
        enterAdmin();
      }
    });
    el("admin-cancel").addEventListener("click", function () {
      closeDialog(el("admin-dialog"));
    });
    el("admin-form").addEventListener("submit", submitAdminLogin);

    document.querySelectorAll("[data-admin]").forEach(function (button) {
      button.addEventListener("click", function () {
        adminAction(button.getAttribute("data-admin"));
      });
    });
    el("add-type").addEventListener("change", syncAddTypeUi);
    el("add-form").addEventListener("submit", submitAddNode);
    el("move-form").addEventListener("submit", submitMove);
    el("move-cancel").addEventListener("click", function () {
      closeDialog(el("move-dialog"));
    });

    // Токен мог остаться с прошлой сессии.
    state.admin = isAdmin();
    if (state.admin) {
      renderAdminBar();
    }
    Api.on("onUnauthorized", function () {
      if (state.admin) {
        state.admin = false;
        renderAdminBar();
        notice("Сессия администратора истекла.", "error");
        loadEntries();
      }
    });

    loadTree().then(function () {
      renderNodeCard();
      return loadEntries();
    });
  }

  // Кэширование карточек для мгновенной перерисовки при перестановке.
  var originalRender = renderEntries;
  renderEntries = function (items, orderedMode) {
    cachedItems = items.slice();
    return originalRender(items, orderedMode);
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  return { state: state };
})();
