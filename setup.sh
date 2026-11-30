#!/usr/bin/env bash
# Bootstrap for a fresh Ubuntu server (Oracle Cloud Always Free or any VPS).
# Run on the server:  bash setup.sh
set -euo pipefail

REPO_URL="https://github.com/good-fix/tiktok-saver-bot.git"
DIR="tiktok-saver-bot"

if ! command -v docker >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y docker.io docker-compose-v2 git
fi

if [ ! -d "$DIR" ]; then
    git clone "$REPO_URL" "$DIR"
fi

cd "$DIR"

if [ ! -f .env ]; then
    cp .env.example .env
    echo
    echo "Файл $DIR/.env создан."
    echo "Впиши BOT_TOKEN и CHANNEL:"
    echo "  nano $(pwd)/.env"
    echo "Потом запусти:"
    echo "  sudo docker compose up -d --build"
    exit 0
fi

sudo docker compose up -d --build
echo
echo "Готово. Логи:  sudo docker compose logs -f"
echo "Обновить:      sudo docker compose build --pull && sudo docker compose up -d"
