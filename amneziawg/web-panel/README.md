# Веб-панель AmneziaWG

Панель на Streamlit для управления клиентами AmneziaWG и обслуживания сервера из браузера. Все действия выполняет через `awg-client`.

[← К инструкции AmneziaWG](../README.md) · [К описанию проекта](../../README.md)

**Результат:** панель `http://192.168.1.92:8501` работает от отдельного пользователя `awgweb` и запускается вместе с системой.

> [!WARNING]
> Панель рассчитана только на доверенную локальную сеть или VPN. Она работает по HTTP без шифрования, а вошедший в неё управляет VPN-сервером и видит ключи всех клиентов. **Не пробрасывайте порт 8501 на роутере.**

## Содержание

1. [Требования](#1-требования)
2. [Пользователь и права](#2-пользователь-и-права)
3. [Python и зависимости](#3-python-и-зависимости)
4. [Пароль и настройки Streamlit](#4-пароль-и-настройки-streamlit)
5. [Установка панели](#5-установка-панели)
6. [Пробный запуск](#6-пробный-запуск)
7. [Автозапуск](#7-автозапуск)
8. [Доступ и firewall](#8-доступ-и-firewall)
9. [Работа с панелью](#9-работа-с-панелью)
10. [Обновление](#10-обновление)
11. [Решение проблем](#11-решение-проблем)

## 1. Требования

- [Работающий сервер AmneziaWG с установленным `awg-client`](../README.md);
- репозиторий в `~/wg-client` на Raspberry Pi;
- Python 3.10 или новее (в Ubuntu 22.04 — 3.10).

Проверьте `awg-client`:

```bash
sudo /usr/local/bin/awg-client list
```

Если он установлен в другом месте, найдите путь:

```bash
which awg-client || sudo find / -name awg-client -type f 2>/dev/null
```

Другой путь нужно указать и в `sudoers`, и в `AWG_CLIENT_BIN` в начале `awg_web.py`.

## 2. Пользователь и права

Создайте пользователя без пароля:

```bash
sudo adduser --disabled-password --gecos "" awgweb
```

Разрешите ему запускать через `sudo` только `awg-client`:

```bash
sudo visudo -f /etc/sudoers.d/awgweb-awgclient
```

```text
awgweb ALL=(root) NOPASSWD: /usr/local/bin/awg-client
```

Проверьте, команда должна отработать без запроса пароля:

```bash
sudo -u awgweb -H sudo /usr/local/bin/awg-client list
```

> [!NOTE]
> `awg-client` проверяет аргументы и восстанавливает только собственные резервные копии. Но через него `awgweb` всё равно управляет VPN и обновлением системы, поэтому берегите доступ к панели.

## 3. Python и зависимости

```bash
sudo apt update
sudo apt install -y python3-pip python3-venv
```

Создайте виртуальное окружение и установите зависимости. Выполняйте команды по одной:

```bash
sudo install -o awgweb -g awgweb -m 600 ~/wg-client/amneziawg/web-panel/requirements.txt /home/awgweb/requirements.txt
sudo -u awgweb -H python3 -m venv /home/awgweb/venv
sudo -u awgweb -H /home/awgweb/venv/bin/pip install --upgrade pip
sudo -u awgweb -H /home/awgweb/venv/bin/pip install -r /home/awgweb/requirements.txt
sudo -u awgweb -H /home/awgweb/venv/bin/streamlit --version
```

Версия Streamlit закреплена в [`requirements.txt`](requirements.txt): 1.65.0 — последняя с поддержкой Python 3.10.

## 4. Пароль и настройки Streamlit

```bash
sudo install -d -o awgweb -g awgweb -m 700 /home/awgweb/.streamlit
sudo -u awgweb touch /home/awgweb/.streamlit/secrets.toml
sudo chmod 600 /home/awgweb/.streamlit/secrets.toml
sudo nano /home/awgweb/.streamlit/secrets.toml
```

Задайте логин и свой надёжный пароль. Пока их нет, войти в панель нельзя:

```toml
[auth]
username = "admin"
password = "ваш-надёжный-пароль"
```

Установите готовый [`config.toml`](config.toml): в нём цвета панели и отключённый сбор статистики.

```bash
sudo install -o awgweb -g awgweb -m 600 ~/wg-client/amneziawg/web-panel/config.toml /home/awgweb/.streamlit/config.toml
```

## 5. Установка панели

```bash
sudo install -o awgweb -g awgweb -m 600 ~/wg-client/amneziawg/web-panel/awg_web.py /home/awgweb/awg_web.py
```

## 6. Пробный запуск

```bash
sudo -u awgweb -H bash -lc 'cd /home/awgweb && /home/awgweb/venv/bin/streamlit run /home/awgweb/awg_web.py --server.address 0.0.0.0 --server.port 8501 --server.headless true'
```

Откройте `http://192.168.1.92:8501` и войдите. Остановить панель: `Ctrl+C`.

Запускайте её именно из `/home/awgweb`: Streamlit ищет папку `.streamlit` в текущей директории.

## 7. Автозапуск

Установите готовый [`awgweb.service`](awgweb.service):

```bash
sudo install -m 644 ~/wg-client/amneziawg/web-panel/awgweb.service /etc/systemd/system/awgweb.service
sudo systemctl daemon-reload
sudo systemctl enable --now awgweb
sudo systemctl status awgweb --no-pager
```

Проверьте запуск после `sudo reboot`:

```bash
sudo systemctl status awgweb --no-pager
ss -lntp | grep 8501
```

## 8. Доступ и firewall

Если `ufw` включён, откройте порт только для локальной сети и клиентов VPN:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8501 proto tcp
sudo ufw allow from 10.66.66.0/24 to any port 8501 proto tcp
sudo ufw status
```

Если раньше вы выполняли `sudo ufw allow 8501/tcp`, удалите это правило: `sudo ufw delete allow 8501/tcp`.

Чтобы открыть панель вне дома, подключитесь к VPN и перейдите на `http://10.66.66.1:8501`.

## 9. Работа с панелью

| Раздел | Что в нём |
|---|---|
| **Обзор** | состояние VPN и сервера, устройства в сети, трафик, предупреждения |
| **Устройства** | поиск, добавление, QR-код, файл настроек, удаление |
| **Сервер** | перезапуск VPN, обновление системы, резервные копии, очистка |

- «В сети» означает, что устройство выходило на связь за последние 3 минуты. Состояние обновляется каждые 10 секунд.
- Трафик считается с последнего запуска VPN.
- Перед обновлением, восстановлением и очисткой панель показывает, что изменится. Для удаления устройства нужно ввести его название.
- Восстановление из копии возвращает удалённому устройству доступ, но не его QR-код и файл настроек.
- Очистка не трогает устройства без файла настроек, пока вы не отметите это отдельно, [подробнее об очистке](../README.md#очистка-прочитайте-перед-запуском).
- Обновление и перезапуск идут в фоне, вкладку можно закрыть.

После 5 неверных паролей подряд вход с этого адреса приостанавливается на минуту, дальше паузы растут до 15 минут. Через 30 минут бездействия панель завершает вход. Эти значения задаются в начале `awg_web.py`.

## 10. Обновление

```bash
git -C ~/wg-client pull
sudo install -m 755 ~/wg-client/amneziawg/awg-client.sh /usr/local/bin/awg-client
sudo install -o awgweb -g awgweb -m 600 ~/wg-client/amneziawg/web-panel/awg_web.py /home/awgweb/awg_web.py
sudo install -o awgweb -g awgweb -m 600 ~/wg-client/amneziawg/web-panel/config.toml /home/awgweb/.streamlit/config.toml
sudo install -m 644 ~/wg-client/amneziawg/web-panel/awgweb.service /etc/systemd/system/awgweb.service
sudo systemctl daemon-reload
sudo systemctl restart awgweb
```

Пароль хранится отдельно и при обновлении не меняется. Если раньше он был записан в самом `awg_web.py`, сначала перенесите его в `secrets.toml`, как в [разделе 4](#4-пароль-и-настройки-streamlit).

Если изменился `requirements.txt`, скопируйте его и повторите установку зависимостей из [раздела 3](#3-python-и-зависимости).

## 11. Решение проблем

Начните с журнала:

```bash
sudo journalctl -u awgweb -n 200 --no-pager
```

### No module named pip

```bash
sudo apt install -y python3-pip python3-venv
```

### PermissionError: /home/user/.streamlit/secrets.toml

Панель запущена не из `/home/awgweb`. Используйте команду из [раздела 6](#6-пробный-запуск), а в unit-файле проверьте строку `WorkingDirectory=/home/awgweb`.

### Терминал ждёт закрытия кавычки

Многострочная команда вставилась не полностью. Нажмите `Ctrl+C` и вставьте команды по одной.

### Вход не настроен

В `/home/awgweb/.streamlit/secrets.toml` нет секции `[auth]` с `username` и `password`. Заполните файл по [разделу 4](#4-пароль-и-настройки-streamlit) и перезапустите панель: `sudo systemctl restart awgweb`.

### Не удалось получить состояние VPN

Повторите проверку `sudo` из [раздела 2](#2-пользователь-и-права). Если запрашивается пароль, путь в `sudoers` не совпадает с `AWG_CLIENT_BIN`.

### QR-код не отображается

Проверьте, что установлен `qrencode`: `sudo apt install -y qrencode`. Без него панель строит QR-код сама, но большой конфиг может не поместиться. Тогда скачайте конфиг и импортируйте файл.

### Состояние VPN неизвестно

На сервере старая версия `awg-client` без команды `status`. [Обновите](#10-обновление) его вместе с панелью.

### Слишком много неверных попыток

Подождите указанное время или перезапустите панель: `sudo systemctl restart awgweb`.

### В списке клиентов появились INFO, WARN или Managed

Это ошибка старой версии панели, [обновите её](#10-обновление).
