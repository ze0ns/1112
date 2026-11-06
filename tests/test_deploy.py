"""Контракты развёртывания: Nginx/SPNEGO, образ и README.

Проверяем то, что нельзя проверить запуском приложения: конфиг обратного
прокси должен очищать заголовки личности везде, кроме одной точки SSO.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NGINX = ROOT / "deploy" / "nginx.conf.example"


class TestNginxConfig:
    def setup_method(self) -> None:
        self.config = NGINX.read_text(encoding="utf-8")

    def test_sso_is_enabled_on_one_exact_location(self) -> None:
        assert self.config.count("location = /api/auth/sso") == 1
        assert self.config.count("auth_gssapi on;") == 1
        assert "proxy_set_header X-Remote-User $remote_user;" in self.config
        assert "proxy_set_header X-SSO-Secret $helpdesk_sso_secret;" in self.config

    def test_identity_headers_are_cleared_by_default(self) -> None:
        assert 'proxy_set_header X-Remote-User "";' in self.config
        assert 'proxy_set_header X-SSO-Secret "";' in self.config

        # Очистка объявлена на уровне server и поэтому наследуется всеми
        # location, где не переопределена (API, health, статика).
        cleanup = self.config.index('proxy_set_header X-Remote-User "";')
        sso = self.config.index("location = /api/auth/sso")
        assert cleanup < sso

    def test_api_and_static_are_routed(self) -> None:
        assert "location /api/" in self.config
        assert "proxy_pass http://helpdesk_app;" in self.config
        assert "location /assets/" in self.config
        assert "try_files $uri =404;" in self.config
        # Страницы отдаёт FastAPI: /workspace/config -> admin.html.
        assert "location / {" in self.config

    def test_secret_is_not_committed(self) -> None:
        assignments = [
            line.strip()
            for line in self.config.splitlines()
            if line.strip().startswith("set $helpdesk_sso_secret")
        ]
        assert assignments == ['set $helpdesk_sso_secret "";']
        assert "include /etc/nginx/helpdesk-sso-secret.conf;" in self.config

    def test_keytab_is_not_committed(self) -> None:
        assert "auth_gssapi_keytab" in self.config
        assert "/etc/nginx/helpdesk.keytab" in self.config
        assert not (ROOT / "deploy" / "helpdesk.keytab").exists()


class TestImage:
    def test_frontend_and_migrations_are_inside_the_image(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

        assert "COPY frontend ./frontend" in dockerfile
        assert "COPY alembic ./alembic" in dockerfile
        assert "COPY alembic.ini ./alembic.ini" in dockerfile

    def test_app_port_is_bound_to_localhost(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        assert '"127.0.0.1:8000:8000"' in compose


class TestReadme:
    def setup_method(self) -> None:
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")

    def test_walks_through_a_clean_install(self) -> None:
        for command in (
            "alembic upgrade head",
            "python -m app.cli seed-admin",
            "python -m app.cli sync-employees",
            "uvicorn app.main:app",
        ):
            assert command in self.readme, command

    def test_documents_the_sso_contract(self) -> None:
        for fragment in (
            "libnginx-mod-http-auth-spnego",
            "auth_gssapi",
            "SSO_SHARED_SECRET",
            "X-Remote-User",
            "X-SSO-Secret",
        ):
            assert fragment in self.readme, fragment

    def test_documents_security_and_polling(self) -> None:
        assert "## Безопасность" in self.readme
        assert "Fernet" in self.readme
        assert "5 секунд" in self.readme
        assert "APP_SECRET_KEY" in self.readme
