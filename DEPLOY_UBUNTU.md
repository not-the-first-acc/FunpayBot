# Развёртывание на Ubuntu Server 26.04 LTS

Бот запускается в Docker Compose. Контейнер автоматически поднимется после перезагрузки сервера, а база SQLite останется в каталоге `data` на диске хоста.

## 1. Установить Docker Engine и Compose

Команды ниже используют официальный APT-репозиторий Docker:

```bash
sudo apt update
sudo apt install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker compose version
```

Официальная инструкция Docker подтверждает поддержку Ubuntu 26.04 и устанавливает Compose как `docker-compose-plugin`.

## 2. Загрузить проект

После создания GitHub-репозитория подставь его адрес вместо примера:

```bash
sudo mkdir -p /opt/funpay-bot
sudo chown "$USER":"$USER" /opt/funpay-bot
git clone https://github.com/OWNER/REPOSITORY.git /opt/funpay-bot
cd /opt/funpay-bot
```

Для приватного репозитория настрой SSH-ключ на сервере и используй SSH-адрес GitHub. Не встраивай токены в URL репозитория.

## 3. Заполнить секреты и проверить тестовый запуск

```bash
cp .env.example .env
nano .env
chmod 600 .env
```

Минимально заполни `TELEGRAM_BOT_TOKEN` и числовой `TELEGRAM_ADMIN_ID`. Оставь `BOT_MODE=test` для первого запуска. Не добавляй `.env` в GitHub.

```bash
sudo docker compose config -q
sudo docker compose up -d --build
sudo docker compose ps
sudo docker compose logs -f funpay-bot
```

Остановить просмотр логов: `Ctrl+C`. Контейнер при этом продолжит работать. Для остановки сервиса:

```bash
sudo docker compose down
```

Данные SQLite находятся в `/opt/funpay-bot/data`. Логи контейнера ограничены ротацией в Compose.

## 4. Включить боевую работу FunPay

Сначала проверь, что Telegram-панель доступна только твоему `TELEGRAM_ADMIN_ID`, а команды работают в тестовом режиме. До переключения на live привяжи и проверь лоты, цены и настройки автофункций: автодамп по умолчанию включён и в live может менять цены активных лотов. Затем останови контейнер, открой `.env`, укажи `FUNPAY_GOLDEN_KEY` и переключи `BOT_MODE=live`:

```bash
sudo docker compose down
nano .env
sudo docker compose up -d
sudo docker compose logs -f funpay-bot
```

Ключ FunPay не публикуй и не отправляй в чат. Привязку настоящих лотов и поведение команд сначала проверь на одном лоте.

## Обновить версию после push в GitHub

```bash
cd /opt/funpay-bot
git pull --ff-only
sudo docker compose up -d --build
sudo docker compose logs --tail=100 funpay-bot
```

`BOT_MODE`, Telegram и FunPay секреты остаются в локальном `.env` и при обновлении не меняются.

## Важно по модулю Valorant

В этой сборке `!qr` принимает скриншот, вырезает QR и отправляет его администратору. Riot API остаются заглушками; контейнер не подключает ADB, FFmpeg или устройство виртуальной камеры и не нажимает кнопки в Riot Mobile.
