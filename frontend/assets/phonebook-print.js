(function () {
  "use strict";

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

  /* «Фамилия Имя Отчество» — как на карточках публичного справочника. */
  function fullName(entry) {
    return [entry.last_name, entry.first_name, entry.middle_name].filter(Boolean).join(" ");
  }

  /* Телефон для печати: добавочный; при его отсутствии — мобильный. */
  function phoneValue(entry) {
    return entry.phone || entry.mobile_phone || "";
  }

  function renderSection(page) {
    var section = tag("section", "print-section");
    section.appendChild(tag("h2", "text-xl font-semibold mb-1", page.header.organization));

    var contacts = [];
    if (page.header.phone) contacts.push("Тел.: " + page.header.phone);
    if (page.header.email) contacts.push(page.header.email);
    if (page.header.site) contacts.push(page.header.site);
    if (page.header.address) contacts.push(page.header.address);
    if (contacts.length) {
      section.appendChild(tag("p", "text-sm text-slate-600 mb-2", contacts.join(" · ")));
    }

    var table = tag("table");
    var headRow = tag("tr");
    ["ФИО", "Должность", "Адрес эл.почты", "Телефон"].forEach(function (title) {
      headRow.appendChild(tag("th", "border border-slate-300 bg-slate-100 px-2 py-1 text-left text-sm", title));
    });
    var head = tag("thead");
    head.appendChild(headRow);
    table.appendChild(head);

    var body = tag("tbody");
    page.groups.forEach(function (group) {
      if (group.department) {
        var deptRow = tag("tr", "dept-row");
        deptRow.appendChild(tag("td", "border border-slate-300 px-2 py-1 font-semibold", group.department));
        body.appendChild(deptRow);
      }
      group.entries.forEach(function (entry) {
        var row = tag("tr");
        [fullName(entry), entry.position || "", entry.email || "", phoneValue(entry)].forEach(function (value) {
          row.appendChild(tag("td", "border border-slate-300 px-2 py-1 text-sm", value));
        });
        body.appendChild(row);
      });
    });
    table.appendChild(body);
    section.appendChild(table);
    return section;
  }

  function fail(error) {
    var box = el("error");
    box.textContent = (error && error.message) ? error.message : "Не удалось загрузить справочник";
    box.classList.remove("hidden");
    el("loading").classList.add("hidden");
  }

  async function loadAll() {
    var sections;
    try {
      sections = await Api.get("/phonebook/sections");
    } catch (error) {
      fail(error);
      return;
    }
    var documentBox = el("document");
    documentBox.textContent = "";
    for (var i = 0; i < sections.length; i++) {
      /* organization: null — раздел «Без организации», пустая строка в URL. */
      var key = sections[i].organization === null ? "" : sections[i].organization;
      try {
        var page = await Api.get("/phonebook/page?organization=" + encodeURIComponent(key));
        documentBox.appendChild(renderSection(page));
      } catch (error) {
        fail(error);
        return;
      }
    }
    el("loading").classList.add("hidden");
  }

  el("print").addEventListener("click", function () {
    window.print();
  });

  loadAll();
})();
