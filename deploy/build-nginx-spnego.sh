#!/bin/bash
# Сборка динамического модуля SPNEGO для Debian-nginx.
#
# Проверено на: Debian 12 (bookworm), nginx 1.22.1-9+deb12u10, MIT Kerberos 1.20.1.
# Модуль: https://github.com/stnoonan/spnego-http-auth-nginx-module
#
# Скрипт:
#   1) ставит зависимости;
#   2) клонирует модуль;
#   3) копирует Debian-исходники nginx из nginx-dev;
#   4) конфигурирует с теми же аргументами, что у /usr/sbin/nginx, плюс --add-dynamic-module;
#   5) собирает только .so модуля;
#   6) устанавливает .so и конфиг load_module.
#
# Запуск: bash deploy/build-nginx-spnego.sh
set -euo pipefail

MODULE_SRC=/usr/local/src/spnego-http-auth-nginx-module
NGINX_SRC=/usr/local/src/nginx-1.22.1
MODULE_SO=ngx_http_auth_spnego_module.so

if [[ $EUID -ne 0 ]]; then
    echo "нужен root" >&2
    exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq \
    build-essential git pkg-config \
    nginx-dev libkrb5-dev libpcre3-dev zlib1g-dev libssl-dev

rm -rf "$MODULE_SRC"
git clone --depth 1 https://github.com/stnoonan/spnego-http-auth-nginx-module.git "$MODULE_SRC"

rm -rf "$NGINX_SRC"
cp -a /usr/share/nginx/src "$NGINX_SRC"
cd "$NGINX_SRC"

CONFIG_ARGS=$(/usr/sbin/nginx -V 2>&1 | sed -n 's/^configure arguments: //p')
eval "./configure $CONFIG_ARGS --add-dynamic-module=$MODULE_SRC" > /tmp/nginx-configure.log 2>&1

# В дереве из nginx-dev нет top-level Makefile, только objs/Makefile.
make -f objs/Makefile "objs/$MODULE_SO" -j"$(nproc)" > /tmp/nginx-spnego-build.log 2>&1

install -d /usr/lib/nginx/modules
install -m 755 "objs/$MODULE_SO" "/usr/lib/nginx/modules/$MODULE_SO"

cat > /etc/nginx/modules-enabled/50-mod-http-auth-spnego.conf <<'EOF'
load_module modules/ngx_http_auth_spnego_module.so;
EOF

/usr/sbin/nginx -t
systemctl reload nginx

echo "готово: /usr/lib/nginx/modules/$MODULE_SO"
