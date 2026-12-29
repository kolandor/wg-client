# AmneziaWG на Raspberry Pi

Инструкция разворачивает сервер AmneziaWG с нуля и настраивает управление через `awg-client`.

[← К описанию проекта](../README.md) · [Веб-панель](web-panel/README.md) · Нужен WireGuard? [Отдельная инструкция](../wireguard/README.md)

**Результат:** сервер `awg0` с автозапуском, клиенты выходят в интернет с домашнего IP.

## Содержание

1. [Требования](#1-требования)
2. [Подготовка системы](#2-подготовка-системы)
3. [Установка сервера](#3-установка-сервера)
4. [Роутер и DDNS](#4-роутер-и-ddns)
5. [Установка awg-client](#5-установка-awg-client)
6. [Работа с клиентами](#6-работа-с-клиентами)
7. [Подключение устройств](#7-подключение-устройств)
8. [Проверка](#8-проверка)
9. [Обслуживание](#9-обслуживание)
10. [Решение проблем](#10-решение-проблем)
11. [Отличия от WireGuard](#11-отличия-от-wireguard)

## 1. Требования

- Raspberry Pi 3B или новее с Ubuntu Server 22.04 LTS (arm64);
- стабильное питание и подключение по Ethernet (желательно);
- внешний IP-адрес, можно динамический с DDNS;
- доступ к настройкам роутера.

Примеры `vpn.example.com`, `192.168.1.92`, `42857` и другие [замените своими значениями](../README.md#обозначения-в-инструкциях).

## 2. Подготовка системы

Обновите систему и перезагрузитесь:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

Проверьте версию ОС и интерфейсы:

```bash
lsb_release -a
ip -br a
```

Установите утилиты:

```bash
sudo apt install -y curl git iptables qrencode
```

Узнайте, через какой интерфейс идёт интернет:

```bash
ip route get 1.1.1.1
```

В ответе будет `dev eth0` или `dev wlan0`. Это внешний (WAN) интерфейс, он понадобится установщику.

<details>
<summary>Необязательно: отключить Wi-Fi, если Raspberry Pi подключена по Ethernet</summary>

Не делайте этого, если вы подключены к Raspberry Pi по Wi-Fi: связь пропадёт.

```bash
sudo apt install -y rfkill
sudo rfkill block wifi
```

Включить обратно: `sudo rfkill unblock wifi`. В системах с NetworkManager можно использовать `sudo nmcli radio wifi off`.

</details>

## 3. Установка сервера

Используется сторонний установщик [Varckin/amneziawg-install](https://github.com/Varckin/amneziawg-install). Он запускается с правами root, поэтому просмотрите файл перед запуском.

```bash
cd ~
curl -fLO https://raw.githubusercontent.com/Varckin/amneziawg-install/main/amneziawg-install.sh
less amneziawg-install.sh
chmod +x amneziawg-install.sh
sudo ./amneziawg-install.sh
```

### 3.1. Ответы на вопросы установщика

| Вопрос | Что ввести |
|---|---|
| Public IPv4 or IPv6 address or domain | ваш DDNS-домен, например `vpn.example.com` |
| Public interface | WAN-интерфейс, например `eth0` |
| AmneziaWG interface name | `awg0` |
| Server AmneziaWG IPv4 | `10.66.66.1` |
| Server AmneziaWG IPv6 | предложенное значение |
| Server AmneziaWG port | предложенный случайный порт или свой, например `42857` |
| First / Second DNS resolver | например `9.9.9.9` и `1.0.0.1` |
| Allowed IPs list | `0.0.0.0/0,::/0` — весь трафик через VPN |
| Jc, Jmin, Jmax, S1, S2, H1–H4 | предложенные значения |
| Client name | имя первого клиента, например `phone` |

По умолчанию установщик подставляет в первый вопрос локальный адрес Raspberry Pi. Обязательно замените его доменом или внешним IP.

Имя клиента: до 15 символов, латиница, цифры, `_` и `-`.

**Запишите порт**, он нужен для настройки роутера.

### 3.2. Что установщик делает сам

- устанавливает `amneziawg` и `amneziawg-tools`;
- создаёт `/etc/amnezia/amneziawg/awg0.conf` и файл параметров `params`;
- включает пересылку IPv4 и IPv6 в `/etc/sysctl.d/awg.conf`;
- добавляет правила NAT и FORWARD в `PostUp`/`PostDown`;
- включает автозапуск `awg-quick@awg0`;
- создаёт первого клиента.

Отдельно настраивать forwarding и `iptables` не нужно.

### 3.3. Проверьте сервер

Замените `42857` своим портом:

```bash
sudo systemctl status awg-quick@awg0 --no-pager
ip -br a | grep awg0
sudo ss -lunp | grep 42857
sudo awg show
```

Статус `active (exited)` нормален: `awg-quick` настраивает интерфейс и завершается.

## 4. Роутер и DDNS

1. Закрепите за Raspberry Pi постоянный адрес (DHCP reservation), например `192.168.1.92`.
2. Пробросьте порт, выбранный при установке:

   ```text
   UDP 42857 → 192.168.1.92:42857
   ```

3. Проверьте, что DDNS указывает на текущий внешний IP.

## 5. Установка awg-client

```bash
cd ~
git clone https://github.com/kolandor/wg-client.git
sudo install -m 755 ~/wg-client/amneziawg/awg-client.sh /usr/local/bin/awg-client
sudo awg-client help
```

Настраивать скрипт не нужно: адрес, порт, ключи и параметры он берёт из `/etc/amnezia/amneziawg/params`.

### 5.1. Возьмите первого клиента под управление

> [!WARNING]
> Не пропускайте этот шаг. `awg-client` не видит клиентов, созданных установщиком, поэтому не сможет показать их конфиг, а команда `clean --unmanaged` **удалит их с сервера**.

Установщик сохраняет конфиг в домашней папке как `awg0-client-<имя>.conf`. Для клиента `phone`:

```bash
ls ~/awg0-client-*.conf
sudo install -d -m 700 /etc/amnezia/amneziawg/clients
sudo install -m 600 ~/awg0-client-phone.conf /etc/amnezia/amneziawg/clients/client-phone.conf
sudo awg-client list
```

Имя в `client-<имя>.conf` должно совпадать с именем, введённым в установщике. Если файла нет в вашей домашней папке, поищите его в `/root` и `/home/<имя клиента>`.

Когда клиент появится в списке, удалите исходную копию:

```bash
sudo rm ~/awg0-client-phone.conf
```

Следующих клиентов создавайте через `awg-client`, а не повторным запуском установщика.

## 6. Работа с клиентами

| Команда | Что делает |
|---|---|
| `sudo awg-client add phone` | создаёт клиента с маршрутами, выбранными при установке (обычно весь трафик) |
| `sudo awg-client add workpc --split 192.168.1.0/24` | через VPN идут только подсети VPN и домашняя сеть |
| `sudo awg-client add phone --home [user]` | создаёт клиента и сразу экспортирует конфиг |
| `sudo awg-client list` | показывает клиентов |
| `sudo awg-client status` | выводит состояние VPN и клиентов в JSON, его использует веб-панель |
| `sudo awg-client show phone` | показывает конфиг и QR-код |
| `sudo awg-client export phone [user]` | копирует конфиг в домашнюю папку пользователя |
| `sudo awg-client delete phone` | удаляет клиента и закрывает ему доступ |

- Имя: до 15 символов, латиница, цифры, `.`, `_` и `-`.
- Если `export` запущен без `sudo` прямо из-под root и пользователь не указан, конфиг попадёт в `/root`.

## 7. Подключение устройств

Нужно приложение Amnezia или другой клиент с поддержкой параметров AmneziaWG. Обычный WireGuard не подойдёт.

**Телефон:** выполните `sudo awg-client show phone` и отсканируйте QR-код в приложении.

**Компьютер:** экспортируйте конфиг на Raspberry Pi:

```bash
sudo awg-client export phone
```

Скачайте его в PowerShell на Windows:

```powershell
scp user@192.168.1.92:client-phone.conf ".\client-phone.conf"
```

Импортируйте файл в приложение, затем удалите копию на Raspberry Pi:

```bash
rm -f ~/client-phone.conf
```

## 8. Проверка

1. Подключите клиента, лучше из другой сети, например через мобильный интернет.
2. На сервере выполните `sudo awg show`: `latest handshake` должен обновляться, а `transfer` — расти.
3. Откройте на клиенте сайт проверки IP: он должен показать домашний внешний адрес.

## 9. Обслуживание

| Команда | Что делает |
|---|---|
| `sudo awg-client maint [--dry-run] [--yes] [--reboot]` | обновляет пакеты системы |
| `sudo awg-client reload` | применяет sysctl, перезапускает `awg0` и `netfilter-persistent` |
| `sudo awg-client restore list` | показывает резервные копии конфига сервера |
| `sudo awg-client restore <N> [--dry-run] [--yes]` | восстанавливает копию из списка по номеру или полному пути |
| `sudo awg-client clean [--dry-run] [--yes] [--unmanaged]` | удаляет экспортированные и лишние файлы конфигов |

`--dry-run` показывает действия без изменений, `--yes` отключает запрос подтверждения.

### Обновление системы

```bash
sudo awg-client maint
sudo reboot
```

То же вручную: `sudo apt update`, `sudo apt full-upgrade -y`, `sudo reboot`.

При обновлении ядра модуль AmneziaWG пересобирается через DKMS. После перезагрузки проверьте сервер:

```bash
sudo systemctl status awg-quick@awg0 --no-pager
sudo awg show
```

### Обновление awg-client

```bash
git -C ~/wg-client pull
sudo install -m 755 ~/wg-client/amneziawg/awg-client.sh /usr/local/bin/awg-client
```

### Очистка: прочитайте перед запуском

`clean` удаляет:

1. экспортированные конфиги с пометкой `# Exported by awg-client` в `/home/*` и `/root`;
2. файлы в `/etc/amnezia/amneziawg/clients`, для которых нет клиента в конфиге сервера.

Клиентов сервера, для которых нет файла в этой папке, команда только перечисляет в строке `Unmanaged clients found`. Это могут быть рабочие клиенты, созданные установщиком: [возьмите их под управление](#51-возьмите-первого-клиента-под-управление). Удаляет их только флаг `--unmanaged`.

Сначала посмотрите, что будет удалено, затем запускайте очистку:

```bash
sudo awg-client clean --dry-run
sudo awg-client clean
```

Чтобы удалить и неуправляемых клиентов, проверьте список и добавьте флаг:

```bash
sudo awg-client clean --unmanaged --dry-run
sudo awg-client clean --unmanaged
```

Перед удалением клиентов с сервера `delete` и `clean --unmanaged` сохраняют копию конфига, её можно вернуть через `restore`. Удалённые файлы клиентов `restore` не возвращает.

## 10. Решение проблем

### Нет handshake

- Проверьте на роутере проброс именно UDP и того порта, который выбран при установке.
- Проверьте, что DDNS указывает на текущий внешний IP.
- Проверьте, что сервер слушает порт: `sudo ss -lunp | grep 42857`.
- Проверьте `Endpoint` в конфиге клиента: там должен быть домен или внешний IP, а не локальный адрес.
- Провайдер может блокировать входящий UDP или использовать CGNAT.

### Handshake есть, интернета нет

```bash
sysctl net.ipv4.ip_forward
sudo iptables -t nat -S | grep MASQUERADE
sudo iptables -S FORWARD | grep awg0
```

- `ip_forward` должен быть равен `1`.
- Правило `MASQUERADE` должно указывать на WAN-интерфейс.
- Должна быть разрешена пересылка из `awg0`.
- Подсеть клиента не должна совпадать с подсетью VPN или домашней сетью.

Если правил нет, сначала выполните `sudo awg-client reload`.

<details>
<summary>Запасной вариант: добавить правила вручную</summary>

Нужен, только если в `awg0.conf` нет строк `PostUp`. Пример для WAN `eth0`:

```bash
sudo tee /etc/sysctl.d/99-amneziawg.conf >/dev/null <<'EOF'
net.ipv4.ip_forward=1
EOF
sudo sysctl --system

sudo apt install -y iptables-persistent
sudo iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
sudo iptables -A FORWARD -i awg0 -o eth0 -j ACCEPT
sudo iptables -A FORWARD -i eth0 -o awg0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
sudo netfilter-persistent save
sudo systemctl enable --now netfilter-persistent
```

</details>

### Правила iptables дублируются

Такое бывает, если правила добавлены и установщиком, и вручную через `iptables-persistent`. На работу VPN дубли не влияют, их можно оставить.

### Cannot find device awg0

Обычно модуль не загружен после обновления ядра. Перезагрузитесь, а если не помогло, проверьте сборку:

```bash
dkms status
sudo apt install -y linux-headers-$(uname -r)
sudo journalctl -u awg-quick@awg0 -n 50 --no-pager
```

### Params not found

`awg-client` не нашёл `/etc/amnezia/amneziawg/params`. Сервер не установлен или установлен другим способом, вернитесь к [разделу 3](#3-установка-сервера).

### Ключ клиента попал к посторонним

```bash
sudo awg-client delete phone
sudo awg-client add phone
```

Затем замените конфиг на устройстве.

## 11. Отличия от WireGuard

- В секции `[Interface]` есть параметры `Jc`, `Jmin`, `Jmax`, `S1`, `S2`, `H1`–`H4`. `awg-client` добавляет их сам, без них клиент не подключится.
- Вместо `wg` и `wg-quick` используются `awg` и `awg-quick`.
- Клиенты в конфиге сервера помечены строкой `### Client <имя>`. Этот формат общий для установщика и `awg-client`.
- Изменения применяются через `awg syncconf` без разрыва соединений. Если это не удалось, скрипт перезапускает сервис.
