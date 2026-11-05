/*
 * Сессия заявителя.
 *
 * Порядок входа: есть токен — спрашиваем /auth/me; токена нет или он просрочен
 * — один раз пробуем GET /auth/sso (Nginx по Kerberos отдаст X-Remote-User).
 * Никаких паролей на этой стороне: заявитель входит доменной учётной записью.
 */
var Auth = (function () {
  "use strict";

  var listeners = [];
  var session = { me: null, status: "anonymous", error: null };

  function emit() {
    listeners.forEach(function (fn) {
      try {
        fn(session);
      } catch (e) {
        /* подписчик не должен ронять вход */
      }
    });
  }

  function subscribe(fn) {
    listeners.push(fn);
    fn(session);
    return function () {
      listeners = listeners.filter(function (item) {
        return item !== fn;
      });
    };
  }

  function setSession(next) {
    session = next;
    emit();
  }

  function me() {
    return Api.get("/auth/me").then(function (payload) {
      setSession({ me: payload, status: "authenticated", error: null });
      return payload;
    });
  }

  function viaSso() {
    return Api.get("/auth/sso").then(function (payload) {
      Api.setToken(payload.access_token);
      return me();
    });
  }

  /* Стартовый вход: сначала сохранённый токен, затем прозрачный SSO. */
  function bootstrap() {
    setSession({ me: null, status: "pending", error: null });
    var restore = Api.getToken() ? me() : Promise.reject(new Api.ApiError("нет токена", 401, null));
    return restore.catch(function () {
      Api.clearToken();
      return viaSso();
    }).catch(function (error) {
      setSession({
        me: null,
        status: "error",
        error: error && error.message ? error.message : "Доменный вход не удался"
      });
      return null;
    });
  }

  function retry() {
    Api.clearToken();
    return viaSso().catch(function (error) {
      setSession({
        me: null,
        status: "error",
        error: error && error.message ? error.message : "Доменный вход не удался"
      });
      return null;
    });
  }

  /* «Выйти» при SSO = стереть токен: свежий билет запросится заново. */
  function logout() {
    Api.clearToken();
    setSession({ me: null, status: "anonymous", error: null });
    return bootstrap();
  }

  function isStaff(sessionMe) {
    return sessionMe && sessionMe.kind === "user";
  }

  /* 401 из любого запроса: токен уже стёрт, пересобираем доменный вход. */
  Api.on("onUnauthorized", function () {
    setSession({ me: null, status: "expired", error: "Сессия истекла, обновите страницу" });
  });

  return {
    bootstrap: bootstrap,
    retry: retry,
    logout: logout,
    subscribe: subscribe,
    current: function () {
      return session.me;
    },
    state: function () {
      return session;
    },
    isStaff: isStaff
  };
})();
