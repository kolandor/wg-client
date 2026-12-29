# WireGuard на Raspberry Pi

Инструкция разворачивает сервер WireGuard с нуля и настраивает управление клиентами через `wg-client`.

[← К описанию проекта](../README.md) · Нужен AmneziaWG? [Отдельная инструкция](../amneziawg/README.md)

**Результат:** сервер `wg0` с автозапуском, клиенты выходят в интернет с домашнего IP.

## Содержание

1. [Требования](#1-требования)
2. [Подготовка системы](#2-подготовка-системы)
3. [Настройка сервера](#3-настройка-сервера)
4. [Роутер и DDNS](#4-роутер-и-ddns)
5. [Установка wg-client](#5-установка-wg-client)
6. [Работа с клиентами](#6-работа-с-клиентами)
7. [Подключение устройств](#7-подключение-устройств)
8. [Проверка](#8-проверка)
9. [Обслуживание](#9-обслуживание)
10. [Решение проблем](#10-решение-проблем)

## 1. Требования

- Raspberry Pi 3B или новее с Raspberry Pi OS Lite (64-bit);
- подключение по Ethernet (желательно);
- внешний IP-адрес, можно динамический с DDNS;
- доступ к настройкам роутера.

Примеры `vpn.example.com`, `192.168.1.92` и другие [замените своими значениями](../README.md#обозначения-в-инструкциях).

## 2. Подготовка системы

Обновите систему и перезагрузитесь:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

Установите пакеты:

```bash
sudo apt install -y wireguard wireguard-tools iptables qrencode git
wg --version
iptables --version
```

Узнайте, через какой интерфейс идёт интернет:

```bash
ip route get 1.1.1.1
```

В ответе должно быть `dev eth0`. Если имя другое, подставляйте его вместо `eth0` дальше.

## 3. Настройка сервера

### 3.1. Включите IP forwarding

```bash
echo 'net.ipv4.ip_forward=1' | sudo tee /etc/sysctl.d/99-wireguard.conf
sudo sysctl --system
sudo sysctl net.ipv4.ip_forward
```

Последняя команда должна вывести `net.ipv4.ip_forward = 1`.

### 3.2. Создайте ключи сервера

> [!WARNING]
> Выполняйте этот шаг только при первой установке. Повторный запуск заменит ключи, и все существующие клиенты перестанут подключаться.

```bash
sudo mkdir -p /etc/wireguard
sudo chmod 700 /etc/wireguard

umask 077
wg genkey | sudo tee /etc/wireguard/server.key > /dev/null
sudo cat /etc/wireguard/server.key | wg pubkey | sudo tee /etc/wireguard/server.pub > /dev/null
sudo cat /etc/wireguard/server.pub
```

Файл `server.pub` нужен скрипту `wg-client`, не переименовывайте его.

### 3.3. Создайте конфиг

Команда перезаписывает `/etc/wireguard/wg0.conf`. NAT в строках `PostUp` и `PostDown` выпускает клиентов в интернет.

```bash
SERVER_PRIV=$(sudo cat /etc/wireguard/server.key)

sudo tee /etc/wireguard/wg0.conf > /dev/null <<EOF
[Interface]
Address = 10.8.0.1/24
ListenPort = 51820
PrivateKey = $SERVER_PRIV

# NAT: клиенты выходят в интернет через домашнее подключение
PostUp   = iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
PostDown = iptables -t nat -D POSTROUTING -o eth0 -j MASQUERADE
EOF

sudo chmod 600 /etc/wireguard/wg0.conf
```

### 3.4. Запустите сервер

```bash
sudo systemctl enable --now wg-quick@wg0
sudo systemctl status wg-quick@wg0 --no-pager -l
sudo wg show
ip a show wg0
```

Статус `active (exited)` нормален: `wg-quick` настраивает интерфейс и завершается.

## 4. Роутер и DDNS

1. Узнайте MAC-адрес Raspberry Pi:

   ```bash
   cat /sys/class/net/eth0/address
   ```

2. Закрепите за ним постоянный адрес на роутере (DHCP reservation), например `192.168.1.92`.
3. Пробросьте порт:

   ```text
   UDP 51820 → 192.168.1.92:51820
   ```

4. Проверьте в панели DDNS или роутера, что домен указывает на текущий внешний IP.

## 5. Установка wg-client

Скачайте репозиторий на Raspberry Pi и установите скрипт:

```bash
cd ~
git clone https://github.com/kolandor/wg-client.git
sudo install -m 755 ~/wg-client/wireguard/wg-client.sh /usr/local/bin/wg-client
```

**Обязательно** укажите адрес своего сервера, он попадёт в конфиги клиентов. Без него `wg-client add` не создаст клиента:

```bash
echo 'SERVER_ENDPOINT="vpn.example.com:51820"' | sudo tee /etc/default/wg-client
```

Настройки из `/etc/default/wg-client` сохраняются при обновлении скрипта. Там же можно задать `CLIENT_DNS`. Остальные параметры менять не нужно, если вы следовали инструкции:

| Параметр | Значение | Назначение |
|---|---|---|
| `WG_IFACE` | `wg0` | интерфейс сервера |
| `WG_CLIENT_DIR` | `/etc/wireguard/clients` | папка с ключами и конфигами клиентов |
| `WG_NET_PREFIX` | `10.8.0` | первые три числа подсети VPN |
| `WG_SERVER_PUB` | `/etc/wireguard/server.pub` | публичный ключ сервера |
| `CLIENT_DNS` | `1.1.1.1` | DNS для клиентов |

Проверьте установку:

```bash
sudo wg-client help
sudo wg-client list
```

## 6. Работа с клиентами

| Команда | Что делает |
|---|---|
| `sudo wg-client add phone` | создаёт клиента, весь IPv4-трафик идёт через VPN |
| `sudo wg-client add workpc --split 192.168.1.0/24` | через VPN идут только подсеть VPN и домашняя сеть |
| `sudo wg-client list` | показывает клиентов |
| `sudo wg-client show phone` | показывает конфиг и QR-код |
| `sudo wg-client export phone [user]` | копирует конфиг в домашнюю папку пользователя |
| `sudo wg-client delete phone` | удаляет клиента и закрывает ему доступ |
| `sudo wg-client help` | показывает справку |

- В имени используйте латиницу, цифры, `.`, `_` и `-`.
- `add` и `delete` перезапускают `wg0`, соединения остальных клиентов ненадолго прервутся.
- Если `export` запущен без `sudo` прямо из-под root и пользователь не указан, конфиг попадёт в `/root`.

## 7. Подключение устройств

### Android

1. Установите приложение WireGuard.
2. На сервере выполните `sudo wg-client show phone`.
3. В приложении выберите добавление туннеля по QR-коду и отсканируйте его.

### Windows

Сначала получите файл конфига одним из способов.

**Через буфер обмена:** выполните `sudo wg-client show phone`, скопируйте текст от `[Interface]` до строки `PersistentKeepalive` и сохраните его как `client-phone.conf`.

**Через scp:** на Raspberry Pi выполните

```bash
sudo wg-client export phone
```

Затем в PowerShell на Windows:

```powershell
scp user@192.168.1.92:client-phone.conf ".\client-phone.conf"
```

После скачивания удалите копию на Raspberry Pi:

```bash
rm -f ~/client-phone.conf
```

Установите WireGuard for Windows, импортируйте файл через **Import tunnel(s) from file** и активируйте туннель.

## 8. Проверка

1. Подключите клиента, лучше из другой сети, например через мобильный интернет.
2. На сервере выполните `sudo wg show`: у клиента должен появиться `latest handshake`.
3. Откройте на клиенте сайт проверки IP: он должен показать домашний внешний адрес.

## 9. Обслуживание

Обновление системы:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

Обновление скрипта:

```bash
git -C ~/wg-client pull
sudo install -m 755 ~/wg-client/wireguard/wg-client.sh /usr/local/bin/wg-client
```

> [!IMPORTANT]
> Если раньше вы меняли `SERVER_ENDPOINT` в самом скрипте, перед обновлением перенесите его в `/etc/default/wg-client`, как в [разделе 5](#5-установка-wg-client).

Перед удалением клиента скрипт сохраняет копию конфига сервера в `/etc/wireguard/wg0.conf.bak.<дата>`.

## 10. Решение проблем

### Нет handshake

- Проверьте проброс UDP `51820` и адрес Raspberry Pi на роутере.
- Проверьте, что DDNS указывает на текущий внешний IP.
- Проверьте `Endpoint` в конфиге клиента. Если там `vpn.example.com`, клиент создан старой версией скрипта без настройки адреса: задайте `SERVER_ENDPOINT` и пересоздайте клиента.
- Если внешний IP на роутере отличается от показанного сайтом проверки IP, вероятен CGNAT. Прямое подключение снаружи тогда невозможно, запросите у провайдера публичный IP.

### Handshake есть, интернета нет

```bash
sudo sysctl net.ipv4.ip_forward
sudo iptables -t nat -S | grep MASQUERADE
sudo iptables -S FORWARD
```

- `ip_forward` должен быть равен `1`.
- Правило `MASQUERADE` должно указывать на интерфейс с интернетом.
- Если политика `FORWARD` — `DROP`, пересылку для `wg0` нужно разрешить отдельно.

### Клиент не удаляется

Скрипт ищет клиента по комментарию `# <имя>` в блоке `[Peer]`. Проверьте, что он есть:

```bash
sudo grep -n "phone" /etc/wireguard/wg0.conf
```

### Ключ клиента попал к посторонним

```bash
sudo wg-client delete phone
sudo wg-client add phone
```

Затем замените конфиг на устройстве.
