#!/data/data/com.termux/files/usr/bin/bash
# install.sh — установка зависимостей для export.py в Termux (Android).
# Запуск: bash install.sh

set -e

echo "[1/4] Обновляю пакеты Termux..."
pkg update -y

echo "[2/4] Ставлю Python..."
pkg install -y python

echo "[3/4] Ставлю Telethon (официальная библиотека Telegram API)..."
pip install --upgrade pip
pip install "telethon>=1.36,<2"

echo "[4/4] Запрашиваю доступ к хранилищу (для копирования результата в Downloads)..."
termux-setup-storage || true

echo
echo "Готово. Далее:"
echo "  termux-wake-lock        # перед долгим экспортом (не даёт Android уснуть)"
echo "  python export.py        # мастер: вход -> список чатов -> выбор -> экспорт"
echo "  python export.py --help # флаги для опытных"
