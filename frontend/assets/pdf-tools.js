/*
 * Страница «PDF в Word и Excel».
 *
 * Загрузка PDF -> POST /workspace/tools/pdf/convert -> метаданные и ссылки на
 * два файла. Скачивание идёт через Api.downloadBlob: токен остаётся в
 * заголовке, а не в URL.
 */
var PdfTools = (function () {
  "use strict";

  var MAX_BYTES = 25 * 1024 * 1024; // зеркало settings.pdf_max_size
  var KIND_LABELS = {
    text: "обычный PDF (текстовый слой)",
    scanned: "сканы/изображения (OCR)",
    mixed: "смешанный (текст + сканы)"
  };

  var state = { me: null, result: null, busy: false };

  function el(id) {
    return document.getElementById(id);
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
    if (noticeTimer) {
      window.clearTimeout(noticeTimer);
    }
    noticeTimer = window.setTimeout(function () {
      box.classList.add("hidden");
    }, 6000);
  }

  function showGate(message) {
    show(el("gate"), true);
    show(el("converter-panel"), false);
    show(el("how-panel"), false);
    el("gate-error").textContent = message || "";
  }

  /*
   * Страница общая: её открывает и ИТ-отдел из рабочего места, и сотрудник из
   * портала заявок. Право одно на оба контура — can_convert_pdf из /auth/me,
   * ровно его проверяет гард маршрутов конвертера на сервере.
   */
  function requireAccess() {
    if (!Api.getToken()) {
      showGate(
        "Сессия не найдена. Сотрудник входит через домен на странице заявок, " +
        "ИТ-отдел — локальной учётной записью."
      );
      return Promise.resolve(null);
    }
    return Api.get("/auth/me").then(function (me) {
      if (!me) {
        showGate("Не удалось проверить личность и права.");
        return null;
      }
      if (!me.can_convert_pdf) {
        // Токен заявителя корректен: стирать его нельзя — человек работает
        // в портале заявок. Здесь просто нет права на этот инструмент.
        showGate(
          "Конвертер «PDF → Word/Excel» выдают отдельно: запросите доступ к " +
          "сервису у ИТ-отдела."
        );
        return null;
      }
      state.me = me;
      applyContour(me);
      show(el("gate"), false);
      show(el("converter-panel"), true);
      show(el("how-panel"), true);
      return me;
    }).catch(function (error) {
      showGate(error.message || "Не удалось проверить доступ к сервису");
      return null;
    });
  }

  // Шапка подстраивается под контур: ссылки рабочего места заявителю не нужны.
  function applyContour(me) {
    var staff = me.kind === "user";
    el("who").textContent = me.name;
    el("role").textContent = staff
      ? (me.role === "admin" ? "администратор" : "инженер")
      : "сотрудник";
    show(el("admin-link"), staff && me.role === "admin");
    show(el("link-pool"), staff);
    show(el("link-phonebook"), staff);
    show(el("link-portal"), !staff);
  }

  function validate(file) {
    if (!file) {
      return "Выберите PDF-файл";
    }
    if (file.size === 0) {
      return "Файл пустой";
    }
    if (file.size > MAX_BYTES) {
      return "Файл больше 25 МБ: " + (file.size / (1024 * 1024)).toFixed(1) + " МБ";
    }
    var name = String(file.name || "").toLowerCase();
    if (file.type !== "application/pdf" && name.slice(-4) !== ".pdf") {
      return "Нужен PDF-файл";
    }
    return null;
  }

  function setBusy(busy) {
    state.busy = busy;
    el("convert-submit").disabled = busy;
    el("pdf-file").disabled = busy;
  }

  function renderResult(result) {
    state.result = result;
    el("result-kind").textContent = KIND_LABELS[result.kind] || result.kind;
    el("result-pages").textContent = String(result.pages);
    el("result-text-pages").textContent = String(result.text_pages);
    el("result-image-pages").textContent = String(result.image_pages);
    el("result-ocr").textContent = result.ocr_used ? "выполнен" : "не потребовался";
    el("result-llm").textContent = result.llm_used ? "структура от модели" : "без модели";

    var list = el("result-warnings");
    while (list.firstChild) {
      list.removeChild(list.firstChild);
    }
    (result.warnings || []).forEach(function (text) {
      var item = document.createElement("li");
      item.textContent = text;
      list.appendChild(item);
    });
    show(list, Boolean(result.warnings && result.warnings.length));
    show(el("result"), true);
  }

  function convert(event) {
    event.preventDefault();
    if (state.busy) {
      return;
    }
    var file = el("pdf-file").files[0];
    var problem = validate(file);
    if (problem) {
      notice(problem, "error");
      return;
    }

    setBusy(true);
    show(el("result"), false);
    el("convert-status").textContent = "Загружаем и обрабатываем: OCR и модель могут занять минуту…";
    Api.postMultipart(
      "/workspace/tools/pdf/convert",
      { force_ocr: el("force-ocr").checked ? "true" : "false" },
      file,
      "file"
    )
      .then(function (result) {
        renderResult(result);
        el("convert-status").textContent = "";
        notice("Файлы готовы: Word и Excel", null);
      })
      .catch(function (error) {
        el("convert-status").textContent = "";
        notice(error.message || "Не удалось преобразовать PDF", "error");
      })
      .finally(function () {
        setBusy(false);
      });
  }

  function download(format) {
    if (!state.result) {
      return;
    }
    var url = format === "docx" ? state.result.docx_url : state.result.xlsx_url;
    Api.downloadBlob(url, null).then(function (file) {
      Api.saveBlob(file.blob, file.name);
    }).catch(function (error) {
      notice(error.message || "Не удалось скачать файл", "error");
    });
  }

  function bind() {
    el("convert-form").addEventListener("submit", convert);
    el("download-docx").addEventListener("click", function () {
      download("docx");
    });
    el("download-xlsx").addEventListener("click", function () {
      download("xlsx");
    });
    el("logout").addEventListener("click", function () {
      var staff = state.me && state.me.kind === "user";
      Api.clearToken();
      // Заявитель живёт доменной сессией: ему возвращаемся на страницу заявок,
      // инженер — на локальный вход.
      window.location.assign(staff ? "/workspace/login" : "/");
    });
  }

  Api.on("onUnauthorized", function () {
    showGate("Сессия истекла, войдите заново.");
  });

  function boot() {
    bind();
    requireAccess();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  return {
    state: function () {
      return state;
    }
  };
})();
