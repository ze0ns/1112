/*
 * Публичный телефонный справочник (страница /phonebook).
 *
 * Страница полностью открыта без авторизации: структура — это значения поля
 * «организация» (вкладки слева), экран раздела собирается одним запросом
 * /phonebook/page и группируется по «отделу» уже на сервере. Поиск в шапке
 * идёт по всему справочнику (/phonebook/entries) и на время поиска заменяет
 * экран раздела плоским списком находок.
 *
 * Правила:
 *   - порядок карточек решает сервер («порядок 1–100», потом алфавит);
 *   - «Без организации» — псевдо-раздел без шапки (organization: null);
 *   - заявка «об ошибке в карточке» уходит в общий конвейер Helpdesk
 *     вместе с card_id, чтобы инженер видел, о какой записи речь;
 *   - пользовательские строки попадают в DOM исключительно через textContent.
 */
var Directory = (function () {
  "use strict";

  var SEARCH_DELAY_MS = 250;
  var SEARCH_PAGE_SIZE = 100; // зеркало MAX_PAGE_SIZE на сервере

  var state = {
    sections: [],      // [{organization: string|null, count}]
    current: null,     // organization текущего раздела: "" — «Без организации»
    q: "",
    timer: null,
    request: 0,
    feedbackCard: null // {id, name, department} — карточка из кнопки «ошибка»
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

  function show(node, visible) {
    if (node) {
      node.classList.toggle("hidden", !visible);
    }
  }

  function notice(message, kind) {
    var box = el("notice");
    if (!message) {
      show(box, false);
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

  function displayName(entry) {
    var name = [entry.last_name, entry.first_name, entry.middle_name].filter(Boolean).join(" ");
    return name || entry.id;
  }

  function initials(entry) {
    var first = (entry.first_name || "").charAt(0);
    var last = (entry.last_name || "").charAt(0);
    var mark = (first + last).toUpperCase();
    return mark || "?";
  }

  // --- вкладки разделов ------------------------------------------------------

  async function loadSections() {
    show(el("sections-loading"), true);
    try {
      state.sections = await Api.get("/phonebook/sections");
    } catch (error) {
      fail(error);
      return;
    } finally {
      show(el("sections-loading"), false);
    }
    renderSections();
  }

  function renderSections() {
    var nav = el("sections-nav");
    nav.textContent = "";
    show(el("sections-empty"), state.sections.length === 0);
    state.sections.forEach(function (item) {
      var key = item.organization === null ? "" : item.organization;
      var active = state.current !== null && state.current === key;
      var tab = tag(
        "button",
        "text-left px-3 py-2 rounded text-sm border " + (
          active
            ? "bg-slate-900 text-white border-slate-900"
            : "border-slate-200 hover:bg-slate-100"
        ) + (item.organization === null ? " text-slate-500 italic" : "")
      );
      tab.type = "button";
      tab.setAttribute("aria-selected", active ? "true" : "false");
      tab.appendChild(tag("span", "block truncate", item.organization || "Без организации"));
      tab.appendChild(tag("span", "block text-xs " + (active ? "text-slate-300" : "text-slate-400"),
        item.count + " чел."));
      tab.addEventListener("click", function () {
        selectSection(key);
      });
      nav.appendChild(tab);
    });
  }

  function selectSection(key) {
    state.current = key;
    state.q = "";
    el("search").value = "";
    state.feedbackCard = null;
    renderSections();
    // Раздел закладывается в адрес: ссылку на вкладку можно отправить коллеге.
    window.history.replaceState(null, "", "?organization=" + encodeURIComponent(key));
    loadPage();
  }

  // --- экран раздела ---------------------------------------------------------

  async function loadPage() {
    var token = ++state.request;
    show(el("loading"), true);
    el("org-header").textContent = "";
    el("groups").textContent = "";
    try {
      var page = await Api.get("/phonebook/page?organization=" + encodeURIComponent(state.current));
      if (token !== state.request) {
        return;
      }
      renderPage(page);
    } catch (error) {
      if (token === state.request) {
        fail(error);
      }
    } finally {
      if (token === state.request) {
        show(el("loading"), false);
      }
    }
  }

  function renderPage(page) {
    renderHeader(page.header);
    var box = el("groups");
    box.textContent = "";
    var total = 0;
    page.groups.forEach(function (group) {
      box.appendChild(renderGroup(group));
      total += group.entries.length;
    });
    show(el("org-header"), true);
    show(el("search-results"), false);
    show(el("search-summary"), false);
    show(el("empty"), total === 0);
  }

  function renderHeader(header) {
    var box = el("org-header");
    box.textContent = "";

    var logoUrl = header.logo_url;
    if (logoUrl) {
      var image = document.createElement("img");
      image.src = logoUrl;
      image.alt = "Логотип " + header.organization;
      image.className = "h-16 w-16 rounded-lg object-contain border border-slate-200 bg-white p-1";
      box.appendChild(image);
    } else {
      box.appendChild(tag("div",
        "h-16 w-16 rounded-lg bg-slate-800 text-white flex items-center justify-center text-xl font-semibold",
        header.organization.charAt(0).toUpperCase()));
    }

    var nameBlock = tag("div", "min-w-0");
    nameBlock.appendChild(tag("h2", "text-lg font-semibold", header.organization));
    var lines = [];
    if (header.phone) {
      lines.push(["☎", header.phone, "tel:" + header.phone.replace(/[^\d+]/g, "")]);
    }
    if (header.email) {
      lines.push(["✉", header.email, "mailto:" + header.email]);
    }
    if (header.site) {
      lines.push(["🌐", header.site, siteHref(header.site)]);
    }
    if (header.address) {
      lines.push(["📍", header.address, null]);
    }
    lines.forEach(function (line) {
      var row = tag("div", "flex items-center gap-2 text-sm text-slate-600");
      row.appendChild(tag("span", "w-5 text-center", line[0]));
      if (line[2]) {
        var link = tag("a", "underline hover:text-blue-700 break-all", line[1]);
        link.href = line[2];
        row.appendChild(link);
      } else {
        row.appendChild(tag("span", "break-all", line[1]));
      }
      nameBlock.appendChild(row);
    });
    box.appendChild(nameBlock);
  }

  /* Сайт пользователь может вписать без схемы: «javascript:» наружу не уйдёт. */
  function siteHref(site) {
    var value = String(site).trim();
    if (/^https?:\/\//i.test(value)) {
      return value;
    }
    return "https://" + value.replace(/^\/+/, "");
  }

  function renderGroup(group) {
    var block = tag("section", "group-block");
    var title = group.department || "Без отдела";
    var head = tag("div", "flex items-baseline gap-3 border-b border-slate-200 pb-1");
    head.appendChild(tag("h3", "text-base font-semibold", title));
    head.appendChild(tag("span", "text-xs text-slate-400", group.entries.length + " чел."));
    block.appendChild(head);

    var grid = tag("div", "mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3");
    group.entries.forEach(function (entry) {
      grid.appendChild(renderPersonCard(entry));
    });
    block.appendChild(grid);
    return block;
  }

  // --- карточка сотрудника ---------------------------------------------------

  function detailRow(icon, value, href) {
    var row = tag("div", "flex items-center gap-2 text-sm");
    row.appendChild(tag("span", "w-5 text-center text-slate-400", icon));
    if (href) {
      var link = tag("a", "underline hover:text-blue-700 break-all", value);
      link.href = href;
      row.appendChild(link);
    } else {
      row.appendChild(tag("span", "break-all", value));
    }
    return row;
  }

  function telHref(value) {
    return "tel:" + String(value).replace(/[^\d+]/g, "");
  }

  /* Рабочий номер — абонент АТС: sip:НОМЕР@sip.ptgs.ru (сотовый остаётся tel:). */
  function sipHref(value) {
    var digits = String(value || "").replace(/[^\d+]/g, "");
    return digits ? "sip:" + digits + "@sip.ptgs.ru" : "";
  }

  /* «telegram:имя», «tg:имя», «wa:+7…», «skype:логин», «viber:+7…» */
  function messengerHref(token) {
    var idx = token.indexOf(":");
    if (idx <= 0) {
      return null;
    }
    var scheme = token.slice(0, idx).toLowerCase();
    var rest = token.slice(idx + 1);
    if (scheme === "telegram" || scheme === "tg") {
      return "https://t.me/" + encodeURIComponent(rest);
    }
    if (scheme === "wa" || scheme === "whatsapp") {
      var digits = rest.replace(/[^\d]/g, "");
      return digits ? "https://wa.me/" + digits : null;
    }
    if (scheme === "skype") {
      return "skype:" + rest + "?action=call";
    }
    if (scheme === "viber") {
      return "viber://chat?number=%2B" + rest.replace(/[^\d]/g, "");
    }
    return null;
  }

  function renderPersonCard(entry) {
    var card = tag("article", "person-card rounded-lg border border-slate-200 bg-white shadow-sm p-3 flex flex-col gap-2");

    var head = tag("div", "flex items-start gap-3");
    head.appendChild(tag("div",
      "h-10 w-10 shrink-0 rounded-full bg-slate-800 text-white flex items-center justify-center text-sm font-semibold",
      initials(entry)));
    var nameBlock = tag("div", "min-w-0 flex-1");
    nameBlock.appendChild(tag("h4", "font-semibold text-sm truncate", displayName(entry)));
    if (entry.position) {
      nameBlock.appendChild(tag("p", "text-xs text-slate-500 truncate", entry.position));
    }
    if (entry.department) {
      nameBlock.appendChild(tag("p", "text-xs text-slate-400 truncate", entry.department));
    }
    head.appendChild(nameBlock);
    card.appendChild(head);

    var details = tag("div", "space-y-0.5");
    if (entry.phone) {
      details.appendChild(detailRow("☎", entry.phone, sipHref(entry.phone)));
    }
    if (entry.mobile_phone) {
      details.appendChild(detailRow("✆", entry.mobile_phone, telHref(entry.mobile_phone)));
    }
    if (entry.email) {
      details.appendChild(detailRow("✉", entry.email, "mailto:" + entry.email));
    }
    if (entry.messenger) {
      var row = tag("div", "flex items-center gap-2 text-sm");
      row.appendChild(tag("span", "w-5 text-center text-slate-400", "💬"));
      var links = tag("span", "flex flex-wrap gap-2");
      String(entry.messenger).split(/[\s,;]+/).forEach(function (token) {
        var href = messengerHref(token);
        var link = tag("a", "underline hover:text-blue-700", token);
        if (href) {
          link.href = href;
        }
        links.appendChild(link);
      });
      row.appendChild(links);
      details.appendChild(row);
    }
    if (details.childNodes.length) {
      card.appendChild(details);
    }
    if (entry.note) {
      card.appendChild(tag("p", "text-xs text-slate-600 border-t border-slate-100 pt-2", entry.note));
    }

    card.appendChild(renderCardActions(entry));
    return card;
  }

  function renderCardActions(entry) {
    var actions = tag("div", "mt-auto pt-2 border-t border-slate-100 flex flex-wrap gap-2 no-print");
    var copy = tag("button", "px-2 py-1 rounded border border-slate-300 text-xs hover:bg-slate-50", "Скопировать контакт");
    copy.type = "button";
    copy.title = "ФИО и контакты в буфер обмена";
    copy.addEventListener("click", function () {
      copyContact(copy, entry);
    });
    actions.appendChild(copy);

    var report = tag("button", "px-2 py-1 rounded border border-amber-300 text-xs text-amber-800 hover:bg-amber-50",
      "Сообщить об ошибке");
    report.type = "button";
    report.addEventListener("click", function () {
      openFeedback(entry);
    });
    actions.appendChild(report);
    return actions;
  }

  function copyContact(button, entry) {
    var parts = [displayName(entry)];
    if (entry.phone) {
      parts.push(entry.phone);
    }
    if (entry.mobile_phone) {
      parts.push(entry.mobile_phone);
    }
    if (entry.email) {
      parts.push(entry.email);
    }
    var text = parts.join(", ");

    function done() {
      notice("Скопировано: " + text);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () {
        fallbackCopy(text);
        done();
      });
      return;
    }
    // Не-HTTPS окружения (тестовые стенды): буфер через скрытое поле.
    fallbackCopy(text);
    done();
  }

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "readonly");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
    } catch (error) {
      /* без буфера остаётся только ручное копирование */
    }
    document.body.removeChild(area);
  }

  // --- поиск -----------------------------------------------------------------

  function scheduleSearch() {
    if (state.timer) {
      clearTimeout(state.timer);
    }
    state.timer = setTimeout(function () {
      var q = el("search").value.trim();
      if (q === state.q) {
        return;
      }
      state.q = q;
      if (q) {
        loadSearch();
      } else if (state.current !== null) {
        loadPage();
      }
    }, SEARCH_DELAY_MS);
  }

  async function loadSearch() {
    var token = ++state.request;
    show(el("loading"), true);
    el("org-header").textContent = "";
    el("groups").textContent = "";
    el("search-results").textContent = "";
    try {
      var data = await Api.get(
        "/phonebook/entries?q=" + encodeURIComponent(state.q) +
        "&page=1&size=" + SEARCH_PAGE_SIZE
      );
      if (token !== state.request) {
        return;
      }
      renderSearch(data);
    } catch (error) {
      if (token === state.request) {
        fail(error);
      }
    } finally {
      if (token === state.request) {
        show(el("loading"), false);
      }
    }
  }

  function renderSearch(data) {
    var box = el("search-results");
    box.textContent = "";
    show(el("org-header"), false);
    show(el("search-results"), true);

    var summary = "Найдено: " + data.total + " по запросу «" + state.q + "»";
    if (data.total > data.items.length) {
      summary += " — показаны первые " + data.items.length + ", уточните запрос";
    }
    el("search-summary").textContent = summary;
    show(el("search-summary"), true);

    data.items.forEach(function (entry) {
      box.appendChild(renderPersonCard(entry));
    });
    show(el("empty"), data.items.length === 0);
  }

  // --- обратная связь --------------------------------------------------------

  function openDialog(dialog) {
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

  function openFeedback(entry) {
    state.feedbackCard = entry
      ? {
        id: entry.id,
        name: displayName(entry),
        department: entry.department
      }
      : null;
    var context = el("fb-context");
    if (state.feedbackCard) {
      context.textContent = "О карточке: " + state.feedbackCard.name +
        (state.feedbackCard.department ? " (" + state.feedbackCard.department + ")" : "");
      show(context, true);
    } else {
      show(context, false);
    }
    el("fb-error").textContent = "";
    openDialog(el("feedback-dialog"));
  }

  async function submitFeedback(event) {
    event.preventDefault();
    var button = event.target.querySelector('button[type="submit"]');
    var message = el("fb-message").value.trim();
    if (message.length < 10) {
      el("fb-error").textContent = "Сообщение должно быть не короче 10 символов";
      return;
    }
    var payload = {
      name: el("fb-name").value.trim() || null,
      contact: el("fb-contact").value.trim() || null,
      message: message
    };
    if (state.feedbackCard) {
      payload.card_id = state.feedbackCard.id;
    }
    button.disabled = true;
    try {
      var accepted = await Api.postJson("/phonebook/feedback", payload);
      closeDialog(el("feedback-dialog"));
      el("feedback-form").reset();
      state.feedbackCard = null;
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

  // --- инициализация ---------------------------------------------------------

  function init() {
    el("search").addEventListener("input", scheduleSearch);
    el("search-form").addEventListener("submit", function (event) {
      event.preventDefault();
      if (state.timer) {
        clearTimeout(state.timer);
      }
      state.q = el("search").value.trim();
      if (state.q) {
        loadSearch();
      } else if (state.current !== null) {
        loadPage();
      }
    });
    el("print").addEventListener("click", function () {
      window.print();
    });

    el("feedback-open").addEventListener("click", function () {
      openFeedback(null);
    });
    el("fb-close").addEventListener("click", function () {
      closeDialog(el("feedback-dialog"));
    });
    el("feedback-form").addEventListener("submit", submitFeedback);

    loadSections().then(function () {
      // Раздел берём из адреса (?organization=), иначе первый по списку.
      var wanted = new URLSearchParams(window.location.search).get("organization");
      var keys = state.sections.map(function (item) {
        return item.organization === null ? "" : item.organization;
      });
      var initial = null;
      if (wanted !== null && keys.indexOf(wanted) >= 0) {
        initial = wanted;
      } else if (keys.length) {
        initial = keys[0];
      }
      if (initial === null) {
        // Разделов нет — показываем пустое состояние и выходим.
        show(el("empty"), true);
        return null;
      }
      selectSection(initial);
      return null;
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  return { state: state };
})();
