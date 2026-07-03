#!/usr/bin/env bash
#
# Подготовка VPS (Ubuntu 22.04/24.04) и установка панели 3x-ui.
# Запускать ОТ ROOT на свежем сервере:
#
#   ssh root@ВАШ_IP
#   bash <(curl -Ls https://raw.githubusercontent.com/.../install_3xui.sh)
#   # или скопируйте файл на сервер и: bash install_3xui.sh
#
# Скрипт: обновляет систему, ставит утилиты, включает BBR (ускорение),
# затем запускает ОФИЦИАЛЬНЫЙ установщик 3x-ui (он спросит логин/пароль/порт).
#
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Запустите от root:  sudo bash $0" >&2
  exit 1
fi

echo "==> Обновление системы и базовые пакеты"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y curl wget tar socat ca-certificates ufw

echo "==> Включаем BBR (ускорение TCP)"
if ! grep -q "tcp_congestion_control=bbr" /etc/sysctl.conf; then
  {
    echo "net.core.default_qdisc=fq"
    echo "net.ipv4.tcp_congestion_control=bbr"
  } >> /etc/sysctl.conf
  sysctl -p || true
fi
echo "    Текущий congestion control: $(sysctl -n net.ipv4.tcp_congestion_control || echo '?')"

echo "==> Базовый файрвол (SSH остаётся открыт!)"
# ВНИМАНИЕ: порты VPN откроем после создания инбаундов (см. setup_inbounds.md).
ufw allow 22/tcp        >/dev/null 2>&1 || true   # SSH — не потерять доступ
ufw --force enable      >/dev/null 2>&1 || true
echo "    UFW включён, открыт только SSH (22). Порты VPN добавим позже."

echo "==> Установка панели 3x-ui (официальный установщик MHSanaei)"
echo "    Дальше установщик задаст вопросы: задайте СВОЙ логин, пароль и порт панели."
echo "-------------------------------------------------------------------------"
bash <(curl -Ls https://raw.githubusercontent.com/mhsanaei/3x-ui/master/install.sh)

echo "-------------------------------------------------------------------------"
echo "==> Готово."
echo "    Управление панелью:  x-ui   (меню: показать настройки, сменить порт/логин и т.п.)"
echo "    Дальше откройте setup_inbounds.md и создайте инбаунды Reality + Hysteria2."
echo
echo "    Узнать адрес/порт/путь панели:  x-ui  -> пункт 'View Current Settings'."
