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

  /*
   * Резервный вход заявителя для локальной разработки. Сервер принимает
   * ?username= только вне production и только пока не задан SSO_SHARED_SECRET.
   * Поэтому форма показывается лишь тогда, когда сервер сам прислал
   * X-Dev-Login в ответе на настоящий SSO; в боевом контуре заголовка нет.
   */
  function devLogin(username) {
    return Api.get("/auth/sso?username=" + encodeURIComponent(username)).then(function (payload) {
      Api.setToken(payload.access_token);
      return me();
    }).catch(function (error) {
      setSession({
        me: null,
        status: "error",
        error: error && error.message ? error.message : "Не удалось войти по логину",
        devLogin: true
      });
      return null;
    });
  }

  function failedSso(error) {
    var devLogin = Boolean(
      error &&
      error.status === 401 &&
      error.headers &&
      typeof error.headers.get === "function" &&
      error.headers.get("X-Dev-Login") === "1"
    );
    setSession({
      me: null,
      status: "error",
      error: error && error.message ? error.message : "Доменный вход не удался",
      devLogin: devLogin
    });
    return null;
  }

  /* Стартовый вход: сначала сохранённый токен, затем прозрачный SSO. */
  function bootstrap() {
    setSession({ me: null, status: "pending", error: null });
    var restore = Api.getToken() ? me() : Promise.reject(new Api.ApiError("нет токена", 401, null));
    return restore.catch(function () {
      Api.clearToken();
      return viaSso();
    }).catch(failedSso);
  }

  function retry() {
    Api.clearToken();
    setSession({ me: null, status: "pending", error: null });
    return viaSso().catch(failedSso);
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
    devLogin: devLogin,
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
