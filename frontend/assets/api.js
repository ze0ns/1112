/*
 * Единая обёртка обращений к API.
 *
 * Токен лежит в localStorage и уходит только как `Authorization: Bearer …`.
 * Ключ выбирает страница через data-token-key: у заявителя и ИТ-отдела разные
 * сессии, хотя origin и localStorage общие. 401 трактуется однозначно: токен
 * недействителен, значит его надо стереть и попросить страницу перезапустить
 * вход, а не показывать «неверный пароль».
 *
 * Файлы отдаются и загружаются исключительно через fetch: ссылка <a href> не
 * приложит заголовок авторизации, а запрос без токена — 401.
 */
var Api = (function () {
  "use strict";

  var DEFAULT_TOKEN_KEY = "helpdesk_token";
  var BASE = "/api";

  /*
   * Страница сама объявляет, в каком ключе хранится её сессия:
   * data-token-key="helpdesk_staff_token" на <body> рабочего места.
   * Один origin и общий localStorage иначе переносили бы доменный токен
   * заявителя в сессию ИТ-отдела (и наоборот).
   *
   * Страница общего инструмента (PDF → Word/Excel) принимает обе сессии: для
   * неё объявляется и data-token-fallback. Чужой токен подхватывается только
   * когда своего нет, порядок фиксирован — своя всегда приоритетнее.
   */
  function tokenKeys() {
    var body = window.document.body;
    var primary = (body && body.getAttribute("data-token-key")) || DEFAULT_TOKEN_KEY;
    var fallback = body && body.getAttribute("data-token-fallback");
    return fallback ? [primary, fallback] : [primary];
  }

  function storedItem(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (e) {
      return null;
    }
  }

  function activeTokenKey() {
    var keys = tokenKeys();
    for (var i = 0; i < keys.length; i += 1) {
      if (storedItem(keys[i])) {
        return keys[i];
      }
    }
    return keys[0];
  }

  var MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
  // Зеркало серверного whitelist (infrastructure/storage/local.py): проверка на
  // клиенте — только про быстрый отклик, безопасность по-прежнему на сервере.
  var ALLOWED_MIME = [
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "application/pdf",
    "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
  ];

  function ApiError(message, status, detail, headers) {
    this.name = "ApiError";
    this.message = message;
    this.status = status;
    this.detail = detail;
    this.headers = headers || null;
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  function getToken() {
    return storedItem(activeTokenKey());
  }

  function setToken(token) {
    try {
      if (token) {
        window.localStorage.setItem(activeTokenKey(), token);
      } else {
        window.localStorage.removeItem(activeTokenKey());
      }
    } catch (e) {
      /* приватный режим: работаем без сохранения сессии */
    }
  }

  function clearToken() {
    setToken(null);
  }

  /* FastAPI отдаёт detail строкой (DomainError) или списком (422) — сводим к читаемому тексту. */
  function describeDetail(payload, fallback) {
    var detail = payload && payload.detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
    if (Array.isArray(detail) && detail.length) {
      var parts = detail.map(function (item) {
        var where = Array.isArray(item.loc) ? item.loc.filter(function (p) {
          return p !== "body" && p !== "query" && p !== "path";
        }).join(".") : "";
        return (where ? where + ": " : "") + (item.msg || "некорректное значение");
      });
      return parts.join("; ");
    }
    return fallback;
  }

  function isUnauthorized(status) {
    return status === 401;
  }

  function headersWithAuth(extra) {
    var headers = extra || {};
    var token = getToken();
    if (token) {
      headers.Authorization = "Bearer " + token;
    }
    return headers;
  }

  function handleUnauthorized() {
    clearToken();
    if (typeof hooks.onUnauthorized === "function") {
      hooks.onUnauthorized();
    }
  }

  /*
   * Низкий уровень: отдаёт статус и заголовки вместе с телом. Нужен условному
   * GET (ETag/304), где сам статус — часть контракта, а не деталь.
   */
  function rawRequest(path, options) {
    var opts = options || {};
    var init = {
      method: opts.method || "GET",
      headers: headersWithAuth(opts.headers),
      credentials: "same-origin"
    };
    if (opts.body !== undefined) {
      init.body = opts.body;
    }
    if (opts.signal) {
      init.signal = opts.signal;
    }

    return window.fetch(BASE + path, init).then(function (response) {
      // 204 и 304 тела не имеют: response.json() на них упал бы.
      var empty = response.status === 204 || response.status === 304;
      var isJson = (response.headers.get("content-type") || "").indexOf("application/json") >= 0;
      var parsed = empty
        ? Promise.resolve(null)
        : (isJson ? response.json() : response.text());
      return parsed.then(function (payload) {
        if (!response.ok) {
          if (isUnauthorized(response.status)) {
            handleUnauthorized();
          }
          throw new ApiError(
            describeDetail(payload, "Сервер ответил " + response.status),
            response.status,
            payload && payload.detail,
            response.headers
          );
        }
        return { status: response.status, headers: response.headers, payload: payload };
      });
    }, function (networkError) {
      throw new ApiError("Нет связи с сервером: " + networkError.message, 0, null);
    });
  }

  function request(path, options) {
    return rawRequest(path, options).then(function (result) {
      return result.payload;
    });
  }

  /*
   * Условный GET карточки: шлём If-None-Match и на 304 не получаем тела.
   * Ответ всегда {notModified, etag, data}; ETag берётся из заголовка и на 200,
   * и на 304 — иначе следующий опрос ушёл бы с устаревшей меткой.
   */
  function getConditional(path, etag) {
    var headers = {};
    if (etag) {
      headers["If-None-Match"] = etag;
    }
    return rawRequest(path, { headers: headers }).then(function (result) {
      var notModified = result.status === 304;
      return {
        notModified: notModified,
        etag: result.headers.get("etag") || etag || null,
        data: notModified ? null : result.payload
      };
    });
  }

  function jsonStringify(body, method, headers) {
    var merged = { "Content-Type": "application/json" };
    Object.keys(headers || {}).forEach(function (name) {
      merged[name] = headers[name];
    });
    return {
      method: method || "POST",
      headers: merged,
      body: JSON.stringify(body)
    };
  }

  function postJson(path, body, headers) {
    return request(path, jsonStringify(body, "POST", headers));
  }

  function putJson(path, body, headers) {
    return request(path, jsonStringify(body, "PUT", headers));
  }

  function patchJson(path, body, headers) {
    return request(path, jsonStringify(body, "PATCH", headers));
  }

  function deleteJson(path) {
    return request(path, { method: "DELETE" });
  }

  /* OAuth2 password-форма ждёт x-www-form-urlencoded, не JSON. */
  function postForm(path, fields) {
    var form = new URLSearchParams();
    Object.keys(fields).forEach(function (key) {
      form.append(key, fields[key] == null ? "" : String(fields[key]));
    });
    return request(path, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form.toString()
    });
  }

  function postMultipart(path, fields, file, fieldName, headers) {
    var form = new FormData();
    Object.keys(fields).forEach(function (key) {
      form.append(key, fields[key] == null ? "" : String(fields[key]));
    });
    if (file) {
      // Имя поля по умолчанию — историческое «attachment»; логотипы шапок
      // шлются полем «file» (контракт их роутов).
      form.append(fieldName || "attachment", file, file.name);
    }
    // Content-Type не ставим вручную: boundary подставляет браузер.
    return request(path, { method: "POST", body: form, headers: headers || {} });
  }

  /*
   * Черновики форм живут только в браузере: сервер о них не знает. Ключ всегда
   * содержит id принципала — на общей машине черновики разных учёток не
   * смешиваются, а без сессии ключа не существует вовсе.
   */
  function draftKey(scope, principalId, ticketId) {
    if (!principalId) {
      return null;
    }
    var key = "helpdesk.draft." + scope + "." + principalId;
    return ticketId ? key + "." + ticketId : key;
  }

  function readDraft(key) {
    if (!key) {
      return null;
    }
    try {
      var raw = window.localStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  function writeDraft(key, value) {
    if (!key) {
      return;
    }
    try {
      window.localStorage.setItem(key, JSON.stringify(value));
    } catch (e) {
      /* приватный режим или переполнение: черновик не критичен */
    }
  }

  function clearDraft(key) {
    if (!key) {
      return;
    }
    try {
      window.localStorage.removeItem(key);
    } catch (e) {
      /* нечего очищать */
    }
  }

  /* Отложенное сохранение: keystroke не должен писать в localStorage каждый раз. */
  function debounce(fn, delay) {
    var timer = null;
    return function () {
      var args = arguments;
      var self = this;
      window.clearTimeout(timer);
      timer = window.setTimeout(function () {
        fn.apply(self, args);
      }, delay);
    };
  }

  /*
   * Ключ идемпотентности: один на попытку отправки. Повторный запрос с тем же
   * ключом сервер не превращает во второе сообщение.
   */
  function idempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    // Небезопасный контекст (http без localhost): UUID v4 из Math.random.
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (char) {
      var random = (Math.random() * 16) | 0;
      var value = char === "x" ? random : (random & 0x3) | 0x8;
      return value.toString(16);
    });
  }

  /* Скачивание с авторизацией: fetch -> blob -> временная ссылка. */
  function downloadBlob(path, suggestedName) {
    return window.fetch(BASE + path, {
      method: "GET",
      headers: headersWithAuth({}),
      credentials: "same-origin"
    }).then(function (response) {
      if (!response.ok) {
        if (isUnauthorized(response.status)) {
          handleUnauthorized();
        }
        return response.json().then(function (payload) {
          throw new ApiError(
            describeDetail(payload, "Файл недоступен"),
            response.status,
            null,
            response.headers
          );
        }, function () {
          throw new ApiError(
            "Файл недоступен (" + response.status + ")",
            response.status,
            null,
            response.headers
          );
        });
      }
      var name = suggestedName || filenameFromDisposition(response.headers.get("content-disposition"));
      return response.blob().then(function (blob) {
        return { blob: blob, name: name || "attachment" };
      });
    });
  }

  function filenameFromDisposition(header) {
    if (!header) {
      return null;
    }
    var star = /filename\*=(?:utf-8'')?([^;]+)/i.exec(header);
    if (star) {
      try {
        return decodeURIComponent(star[1].trim());
      } catch (e) {
        /* падаем на обычное имя ниже */
      }
    }
    var plain = /filename="?([^";]+)"?/i.exec(header);
    return plain ? plain[1].trim() : null;
  }

  function saveBlob(blob, name) {
    var url = window.URL.createObjectURL(blob);
    var link = window.document.createElement("a");
    link.href = url;
    link.download = name;
    window.document.body.appendChild(link);
    link.click();
    window.document.body.removeChild(link);
    window.setTimeout(function () {
      window.URL.revokeObjectURL(url);
    }, 1000);
  }

  /* Клиентская валидация файла: то же, что проверит сервер, но без round-trip. */
  function validateFile(file) {
    if (!file) {
      return null;
    }
    if (file.size === 0) {
      return "Файл пустой";
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      return "Файл больше 10 МБ: " + mebibytes(file.size);
    }
    if (ALLOWED_MIME.indexOf(file.type) < 0) {
      return "Неподдерживаемый тип файла: " + (file.type || "неизвестный");
    }
    return null;
  }

  function mebibytes(bytes) {
    return (bytes / (1024 * 1024)).toFixed(1) + " МБ";
  }

  var hooks = { onUnauthorized: null };

  return {
    TOKEN_KEY: DEFAULT_TOKEN_KEY,
    tokenKeys: tokenKeys,
    MAX_UPLOAD_BYTES: MAX_UPLOAD_BYTES,
    ALLOWED_MIME: ALLOWED_MIME,
    ApiError: ApiError,
    getToken: getToken,
    setToken: setToken,
    clearToken: clearToken,
    describeDetail: describeDetail,
    get: function (path) { return request(path); },
    getConditional: getConditional,
    postJson: postJson,
    putJson: putJson,
    patchJson: patchJson,
    deleteJson: deleteJson,
    postForm: postForm,
    postMultipart: postMultipart,
    draftKey: draftKey,
    readDraft: readDraft,
    writeDraft: writeDraft,
    clearDraft: clearDraft,
    debounce: debounce,
    idempotencyKey: idempotencyKey,
    downloadBlob: downloadBlob,
    saveBlob: saveBlob,
    validateFile: validateFile,
    formatSize: mebibytes,
    on: function (name, handler) { hooks[name] = handler; }
  };
})();
