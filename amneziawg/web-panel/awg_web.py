import hmac
import html
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import streamlit as st

# ========= AUTH (NO DB) =========
# Логин и пароль задаются в /home/awgweb/.streamlit/secrets.toml:
#   [auth]
#   username = "admin"
#   password = "..."

# ========= SETTINGS =========
AWG_CLIENT_BIN = "/usr/local/bin/awg-client"
SUDO_BIN = "/usr/bin/sudo"

REFRESH_SECONDS = 10  # как часто обновляется состояние на странице
ONLINE_SECONDS = 180  # устройство «в сети», если связь была не позже этого времени
IDLE_SECONDS = 30 * 60  # автоматический выход при бездействии
LOGIN_ATTEMPTS = 5  # неверных паролей подряд до паузы
LOGIN_PAUSE_SECONDS = 60  # первая пауза, каждая следующая вдвое дольше
LOGIN_PAUSE_MAX_SECONDS = 15 * 60
UPDATES_CHECK_SECONDS = 60 * 60

NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


@dataclass
class CmdResult:
    ok: bool
    code: int
    out: str
    err: str
    argv: List[str]


def valid_client_name(name: str) -> Tuple[bool, str]:
    name = (name or "").strip()
    if not name:
        return False, "Введите название устройства."
    if name.startswith("-"):
        return False, "Название не может начинаться с дефиса."
    if not NAME_RE.match(name):
        return False, "В названии можно использовать латинские буквы, цифры, точку, дефис и подчёркивание."
    if len(name) > 15:
        return False, "Название слишком длинное: можно не больше 15 символов."
    return True, ""


def valid_networks(text: str) -> Optional[str]:
    """Проверяет подсети через запятую и возвращает их в едином виде."""
    try:
        nets = [ipaddress.ip_network(part.strip(), strict=False) for part in text.split(",")]
    except ValueError:
        return None
    return ", ".join(str(n) for n in nets)


def run_awg(args: List[str], timeout: int = 60) -> CmdResult:
    argv = [SUDO_BIN, AWG_CLIENT_BIN] + args
    try:
        p = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return CmdResult(
            ok=(p.returncode == 0),
            code=p.returncode,
            out=p.stdout or "",
            err=p.stderr or "",
            argv=argv,
        )
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return CmdResult(False, 124, out, "ERROR: команда не завершилась вовремя", argv)
    except OSError as e:
        return CmdResult(False, 127, "", f"ERROR: {e}", argv)


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def show_details(res: CmdResult, label: str = "Технические подробности"):
    with st.expander(label):
        st.caption(f"{' '.join(res.argv)} · код {res.code}")
        text = "\n".join(t.strip() for t in (strip_ansi(res.out), strip_ansi(res.err)) if t.strip())
        st.code(text or "Команда ничего не вывела.", language="text")


def show_error(message: str, res: CmdResult):
    st.error(message, icon=":material/error:")
    show_details(res)


# ---------- LIST parsing ----------
def parse_client_rows_from_list(out: str) -> List[Dict[str, str]]:
    """
    Надёжно парсим `awg-client list`.
    Берём только строки, где есть .../client-<name>.conf
    """
    rows: List[Dict[str, str]] = []
    for line in out.splitlines():
        m = re.search(r"(\/\S*client-([a-zA-Z0-9._-]{1,15})\.conf)\b", line)
        if not m:
            continue

        path = m.group(1)
        name = m.group(2)

        addr = ""
        m2 = re.match(rf"^\s*{re.escape(name)}\s+(.*?)\s+{re.escape(path)}\s*$", line)
        if m2:
            addr = m2.group(1).strip()

        rows.append({"name": name, "addr": addr, "path": path})

    uniq = {r["name"]: r for r in rows}
    return [uniq[k] for k in sorted(uniq.keys())]


# ---------- SHOW parsing ----------
def extract_config_from_show(out: str) -> str:
    """
    Вытаскиваем конфиг из вывода `awg-client show`:
    берём строки начиная с [Interface] до линии из дефисов.
    """
    lines = out.splitlines()
    collecting = False
    buf: List[str] = []

    for line in lines:
        s = line.rstrip("\n")
        if not collecting:
            if s.strip() == "[Interface]":
                collecting = True
                buf.append("[Interface]")
            continue

        if s.strip() == "------------------------------------------------------------":
            break
        if s.strip().startswith(("INFO:", "WARN:", "ERROR:")):
            break
        buf.append(s)

    return "\n".join(buf).strip()


def extract_qr_ansi_lines_from_show(out: str) -> List[str]:
    """
    Вытаскиваем ANSI QR (qrencode -t ansiutf8) из вывода `awg-client show`.
    """
    lines = out.splitlines()
    start = -1
    for i, line in enumerate(lines):
        if "QR" in line and ("scan" in line.lower() or "amnezia" in line.lower() or "QR (" in line):
            start = i + 1
            break

    if start == -1:
        return []

    qr_lines: List[str] = []
    for line in lines[start:]:
        clean = strip_ansi(line)
        if any(ch in clean for ch in ("█", "▀", "▄")):
            qr_lines.append(line)
            continue
        if qr_lines:
            break

    return qr_lines


def qr_ansi_to_png_bytes(qr_lines: List[str], scale: int = 6) -> bytes:
    """
    Конвертируем ANSI UTF-8 QR (qrencode -t ansiutf8) в PNG.
    Важно: в таком QR часто фон чёрный, символы белые — конвертируем в обычный ч/б.
    """
    from PIL import Image

    stripped = [strip_ansi(l) for l in qr_lines]
    if not stripped:
        raise ValueError("Empty QR")

    width = max(len(l) for l in stripped)
    height = len(stripped) * 2  # ▀/▄ кодируют 2 вертикальных модуля

    grid = [[255 for _ in range(width)] for _ in range(height)]  # 0=black, 255=white

    def set_cell(x: int, y: int, is_white: bool):
        grid[y][x] = 255 if is_white else 0

    for y_line, line in enumerate(stripped):
        line = line.ljust(width, " ")
        for x, ch in enumerate(line):
            top_y = y_line * 2
            bot_y = top_y + 1

            if ch == "█":
                set_cell(x, top_y, True)
                set_cell(x, bot_y, True)
            elif ch == " ":
                set_cell(x, top_y, False)
                set_cell(x, bot_y, False)
            elif ch == "▀":
                set_cell(x, top_y, True)
                set_cell(x, bot_y, False)
            elif ch == "▄":
                set_cell(x, top_y, False)
                set_cell(x, bot_y, True)
            else:
                set_cell(x, top_y, True)
                set_cell(x, bot_y, True)

    img = Image.new("L", (width, height), 255)
    px = img.load()
    for y in range(height):
        for x in range(width):
            px[x, y] = grid[y][x]

    img = img.resize((width * scale, height * scale), resample=Image.NEAREST)
    bio = BytesIO()
    img.save(bio, format="PNG")
    return bio.getvalue()


def config_to_qr_png_bytes_fallback(config_text: str, scale: int = 6) -> bytes:
    """
    Фоллбек: генерируем QR из текста конфига (может не влезть -> ValueError).
    """
    import qrcode
    from qrcode.constants import ERROR_CORRECT_L

    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_L,
        box_size=scale,
        border=2,
    )
    qr.add_data(config_text)
    qr.make(fit=True)
    img = qr.make_image()
    bio = BytesIO()
    img.save(bio, format="PNG")
    return bio.getvalue()


def fetch_client_show(name: str) -> Tuple[Optional[str], Optional[bytes], CmdResult]:
    res = run_awg(["show", name], timeout=45)
    if not res.ok:
        return None, None, res

    config_text = extract_config_from_show(res.out)
    qr_png = None

    qr_lines = extract_qr_ansi_lines_from_show(res.out)
    if qr_lines:
        try:
            qr_png = qr_ansi_to_png_bytes(qr_lines, scale=6)
        except Exception:
            qr_png = None

    if qr_png is None and config_text:
        try:
            qr_png = config_to_qr_png_bytes_fallback(config_text, scale=6)
        except Exception:
            qr_png = None

    return config_text, qr_png, res


# ---------- Состояние VPN и сервера ----------
@dataclass
class Device:
    name: str
    address: str = ""
    mode: str = ""  # full, split или пусто, если неизвестно
    has_file: bool = True
    on_server: bool = True
    handshake: int = 0
    rx: int = 0  # сервер получил, то есть устройство отправило
    tx: int = 0  # сервер отправил, то есть устройство скачало

    @property
    def online(self) -> bool:
        return self.handshake > 0 and time.time() - self.handshake < ONLINE_SECONDS


@dataclass
class Status:
    ok: bool
    res: CmdResult
    live: bool = False  # False: старый awg-client без команды status
    vpn_up: bool = False
    autostart: bool = False
    updating: bool = False
    throttled: Optional[int] = None
    lan_cidr: str = ""
    devices: List[Device] = field(default_factory=list)


def parse_status(res: CmdResult) -> Optional[Status]:
    try:
        data = json.loads(res.out)
        devices = [
            Device(
                name=c["name"],
                address=c["address"],
                mode=c["mode"],
                has_file=c["has_file"],
                on_server=c["on_server"],
                handshake=int(c["handshake"]),
                rx=int(c["rx"]),
                tx=int(c["tx"]),
            )
            for c in data["clients"]
        ]
        return Status(
            ok=True,
            res=res,
            live=True,
            vpn_up=data["service_active"] and data["interface_up"],
            autostart=data["service_enabled"],
            updating=data["updating"],
            throttled=int(data["throttled"], 16) if data["throttled"] else None,
            lan_cidr=data["lan_cidr"],
            devices=sorted(devices, key=lambda d: d.name.lower()),
        )
    except (ValueError, KeyError, TypeError):
        return None


# Общий кеш для всех вкладок: команда выполняется не чаще раза в 5 секунд.
# Хранит кортеж, а не CmdResult: классы из скрипта Streamlit кешировать не умеет.
@st.cache_data(ttl=5, show_spinner=False)
def cached_awg(command: str) -> tuple:
    res = run_awg([command], timeout=30)
    return res.ok, res.code, res.out, res.err, res.argv


def fetch_status() -> Status:
    res = CmdResult(*cached_awg("status"))
    status = parse_status(res) if res.ok else None
    if status:
        return status
    if "Unknown command" not in res.err:
        return Status(ok=False, res=res)

    res = CmdResult(*cached_awg("list"))
    rows = parse_client_rows_from_list(res.out) if res.ok else []
    return Status(ok=res.ok, res=res, devices=[Device(name=r["name"], address=r["addr"]) for r in rows])


def read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


@dataclass
class Health:
    temperature: Optional[float]
    memory: Optional[int]
    disk: Optional[int]
    uptime: Optional[float]


def read_health() -> Health:
    temp = read_text("/sys/class/thermal/thermal_zone0/temp").strip()
    uptime = read_text("/proc/uptime").split()
    mem = {m[0]: int(m[1]) for m in re.findall(r"^(\w+):\s+(\d+)", read_text("/proc/meminfo"), re.M)}
    memory = None
    if mem.get("MemTotal") and "MemAvailable" in mem:
        memory = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]))
    usage = shutil.disk_usage("/")
    return Health(
        temperature=int(temp) / 1000 if temp.lstrip("-").isdigit() else None,
        memory=memory,
        disk=round(100 * usage.used / (usage.used + usage.free)),
        uptime=float(uptime[0]) if uptime else None,
    )


class Updates:
    """Список доступных обновлений. На Raspberry Pi он считается несколько секунд, поэтому в фоне."""

    def __init__(self):
        self.lock = threading.Lock()
        self.packages: Optional[List[Tuple[str, bool]]] = None  # (название, закрывает уязвимость)
        self.checked = 0.0
        self.running = False

    def get(self) -> Optional[List[Tuple[str, bool]]]:
        with self.lock:
            stale = not self.checked or time.time() - self.checked > UPDATES_CHECK_SECONDS
            if stale and not self.running:
                self.running = True
                threading.Thread(target=self._check, daemon=True).start()
            return self.packages

    def reset(self):
        with self.lock:
            self.checked = 0.0

    def _check(self):
        packages = None
        try:
            p = subprocess.run(
                ["/usr/bin/apt", "list", "--upgradable"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
            )
            if p.returncode == 0:
                found = re.findall(r"^([^/\s]+)/(\S+) .*\[upgradable", p.stdout, re.M)
                packages = [(name, "-security" in origin) for name, origin in found]
        except (OSError, subprocess.SubprocessError):
            pass
        with self.lock:
            self.packages = packages
            self.checked = time.time()
            self.running = False


@st.cache_resource(show_spinner=False)
def updates() -> Updates:
    return Updates()


# ---------- Долгие операции ----------
class Job:
    """
    Одна операция обслуживания на всю панель. Идёт в фоне, поэтому не прерывается,
    если закрыть вкладку. Вывод пишется в файл: операция переживёт и перезапуск панели.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.title = ""
        self.done_text = ""
        self.argv: List[str] = []
        self.proc: Optional[subprocess.Popen] = None
        self.log = None
        self.started = 0.0
        self.finished = 0.0

    @property
    def running(self) -> bool:
        return self.proc is not None and not self.finished

    def start(self, title: str, done_text: str, args: List[str]) -> bool:
        with self.lock:
            if self.running:
                return False
            log = tempfile.TemporaryFile()
            argv = [SUDO_BIN, AWG_CLIENT_BIN] + args
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            except OSError:
                log.close()
                return False
            if self.log:
                self.log.close()
            self.title, self.done_text, self.argv, self.log, self.proc = title, done_text, argv, log, proc
            self.started, self.finished = time.time(), 0.0
        threading.Thread(target=self._wait, args=(proc,), daemon=True).start()
        return True

    def _wait(self, proc: subprocess.Popen):
        proc.wait()
        cached_awg.clear()
        updates().reset()
        self.finished = time.time()

    def result(self) -> CmdResult:
        out = ""
        with self.lock:
            if self.log:
                # Отдельное чтение через pread не сдвигает позицию записи дочернего процесса
                out = read_log(self.log)
            code = self.proc.returncode if self.proc and self.finished else 0
        return CmdResult(code == 0, code or 0, out, "", self.argv)

    def dismiss(self):
        with self.lock:
            if not self.running:
                self.proc = None


def read_log(log) -> str:
    size = os.fstat(log.fileno()).st_size
    start = max(0, size - 60_000)
    return os.pread(log.fileno(), size - start, start).decode("utf-8", "replace")


@st.cache_resource(show_spinner=False)
def job() -> Job:
    return Job()


# ---------- Резервные копии ----------
@dataclass
class Backup:
    path: str
    created: datetime
    reason: str


def parse_backups(out: str) -> List[Backup]:
    """Дата берётся из имени файла: время изменения у копии остаётся от исходного конфига."""
    found = []
    for line in strip_ansi(out).splitlines():
        m = re.match(r"^\s*\d+\)\s+(\S+)\s+\(\S+ bytes, ([\d-]+ [\d:]+)", line)
        if not m:
            continue
        path = m.group(1)
        stamp = re.search(r"\.bak\.(?:(clean|restore)\.)?(\d{8}-\d{6})$", path)
        if stamp:
            created = datetime.strptime(stamp.group(2), "%Y%m%d-%H%M%S")
            reason = {"clean": "перед очисткой", "restore": "перед восстановлением"}.get(
                stamp.group(1), "перед удалением устройства"
            )
        else:
            created = datetime.strptime(m.group(2), "%Y-%m-%d %H:%M:%S")
            reason = "создана вручную"
        found.append(Backup(path, created, reason))
    return sorted(found, key=lambda b: b.created, reverse=True)


# ---------- Тексты ----------
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def fmt_bytes(n: int) -> str:
    value = float(n)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1000 or unit == "ТБ":
            digits = 1 if unit in ("ГБ", "ТБ") and value < 100 else 0
            return f"{value:.{digits}f}".replace(".", ",") + f" {unit}"
        value /= 1000
    return ""


def fmt_date(d: datetime) -> str:
    now = datetime.now()
    clock = d.strftime("%H:%M")
    days = (now.date() - d.date()).days
    if days == 0:
        return f"сегодня, {clock}"
    if days == 1:
        return f"вчера, {clock}"
    year = "" if d.year == now.year else f" {d.year}"
    return f"{d.day} {MONTHS[d.month - 1]}{year}, {clock}"


def fmt_seen(d: Device) -> str:
    if d.online:
        return "сейчас"
    if not d.handshake:
        return "не было с запуска VPN"
    minutes = int((time.time() - d.handshake) // 60)
    if minutes < 60:
        return f"{minutes} мин назад"
    return fmt_date(datetime.fromtimestamp(d.handshake))


def fmt_duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} мин"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч"
    days = hours // 24
    return f"{days} {plural(days, 'день', 'дня', 'дней')}"


MODE_TEXT = {"full": "весь интернет", "split": "только домашняя сеть"}

# ---------- Оформление ----------
# Цвета фона и текста задаёт тема из config.toml, поэтому здесь только полупрозрачные оттенки.
CSS = """
<style>
.stMainBlockContainer {max-width: 1120px; padding-top: 1.5rem; padding-bottom: 3rem}
.stAppHeader {background: transparent; height: 0}
.stApp {--awg-card: #ffffff; --awg-warn: #8a5200}
.stApp button {min-height: 44px}
.stApp h1 {white-space: nowrap}
[data-testid="stMetric"], [class*="st-key-card_"], [class*="st-key-dev_"] {background: var(--awg-card)}
[data-testid="stCaptionContainer"] {color: inherit; opacity: .78}
.stApp [data-testid="stTooltipIcon"] button {min-height: 0}
.st-key-danger_delete button, .st-key-danger_clean button:not(:disabled) {background: #b3261e; border-color: #b3261e}
.awg-brand {font-size: 1.15rem; font-weight: 700; white-space: nowrap}
[class*="st-key-hero_"] {border-radius: 18px; padding: 26px 30px; background: #0f6b62}
.st-key-hero_bad {background: #b3261e}
.st-key-hero_off {background: #4d5956}
[class*="st-key-hero_"] button {background: #fff; border-color: #fff; color: #0f6b62}
[class*="st-key-hero_"] button:hover {background: #e3f1ee; color: #0f6b62}
.awg-hero {color: #fff}
.awg-hero h1 {margin: 0; padding: 0; font-size: 2.1rem; line-height: 1.15; font-weight: 700; color: #fff}
.awg-hero p {margin: 6px 0 0; font-size: 1.05rem; line-height: 1.45; color: #fff}
.awg-muted {opacity: .72}
.awg-badge {display: inline-flex; align-items: center; gap: 7px; padding: 3px 11px; border-radius: 99px;
  font-size: .875rem; font-weight: 600; white-space: nowrap; background: color-mix(in srgb, currentColor 10%, transparent)}
.awg-badge i {width: 8px; height: 8px; border-radius: 50%; box-shadow: inset 0 0 0 2px currentColor}
.awg-badge.on {background: #0f6b62; color: #fff}
.awg-badge.on i {background: #fff}
.awg-warn {color: var(--awg-warn)}
.awg-badge.warn {background: #fdf0d9; color: #5c3700}
.awg-row {display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 10px 0;
  border-top: 1px solid color-mix(in srgb, currentColor 14%, transparent)}
.awg-row:first-child {border-top: 0}
.awg-row strong {font-weight: 600; text-align: right; overflow-wrap: anywhere}
.awg-row .side {display: flex; align-items: center; gap: 12px}
.awg-meter {height: 8px; border-radius: 8px; margin: 2px 0 10px; overflow: hidden;
  background: color-mix(in srgb, currentColor 12%, transparent)}
.awg-meter div {height: 100%; background: #14857a}
.awg-meter.warn div {background: #d98a1c}
.awg-dev {display: grid; grid-template-columns: 1.3fr 1fr 1.4fr 1.1fr 1.3fr; gap: 4px 14px; align-items: center}
.awg-dev b {font-weight: 600; overflow-wrap: anywhere}
.awg-dev small {display: block; font-size: .8rem; opacity: .72}
@media (max-width: 760px) {
  [class*="st-key-hero_"] {padding: 20px}
  .awg-hero h1 {font-size: 1.7rem}
  .awg-dev {grid-template-columns: 1fr auto}
  .awg-dev .wide {display: none}
  .awg-dev .seen {grid-column: 1 / -1}
}
</style>
"""
DARK_CSS = """
<style>
.stApp {--awg-card: #1d2624; --awg-warn: #f0b35a}
[data-testid="stBaseButton-segmented_controlActive"] {color: #8fe0d5}
</style>
"""


def badge(d: Device) -> str:
    if not d.on_server:
        return '<span class="awg-badge warn">Отключено</span>'
    if d.online:
        return '<span class="awg-badge on"><i></i>В сети</span>'
    return '<span class="awg-badge"><i></i>Не в сети</span>'


def row_html(label: str, value: str) -> str:
    """value вставляется как HTML: чужой текст экранирует вызывающий."""
    return f'<div class="awg-row"><span>{html.escape(label)}</span><strong>{value}</strong></div>'


def meter_html(label: str, text: str, percent: float, warn: bool) -> str:
    width = min(100, max(0, round(percent)))
    cls = "awg-meter warn" if warn else "awg-meter"
    return row_html(label, html.escape(text)) + f'<div class="{cls}"><div style="width:{width}%"></div></div>'


# ---------- Вход ----------
class LoginGuard:
    """Пауза после нескольких неверных паролей подряд, отдельно для каждого адреса."""

    def __init__(self):
        self.lock = threading.Lock()
        self.fails: Dict[str, Tuple[int, float]] = {}  # адрес -> (ошибок подряд, время последней)

    def wait(self, addr: str) -> int:
        with self.lock:
            count, last = self.fails.get(addr, (0, 0.0))
        if count < LOGIN_ATTEMPTS:
            return 0
        pause = min(LOGIN_PAUSE_SECONDS * 2 ** min(count - LOGIN_ATTEMPTS, 10), LOGIN_PAUSE_MAX_SECONDS)
        return max(0, int(last + pause - time.time() + 0.999))

    def fail(self, addr: str):
        now = time.time()
        with self.lock:
            # Забываем адреса, с которых час не было попыток
            self.fails = {a: v for a, v in self.fails.items() if now - v[1] < 3600}
            self.fails[addr] = (self.fails.get(addr, (0, 0.0))[0] + 1, now)

    def success(self, addr: str):
        with self.lock:
            self.fails.pop(addr, None)


@st.cache_resource(show_spinner=False)
def login_guard() -> LoginGuard:
    return LoginGuard()


def load_credentials() -> Tuple[str, str]:
    try:
        auth = st.secrets["auth"]
        return str(auth["username"]), str(auth["password"])
    except (FileNotFoundError, KeyError):
        return "", ""


def logout(reason: str = ""):
    st.session_state.clear()
    if reason:
        st.session_state.logout_reason = reason


def session_expired() -> bool:
    return time.time() - st.session_state.get("last_action", 0) > IDLE_SECONDS


def login_view():
    username, password = load_credentials()
    _, middle, _ = st.columns([1, 1.4, 1])
    with middle, st.container(border=True, key="card_login"):
        st.title("Домашний VPN")
        if not username or not password:
            st.error("Вход не настроен: задайте username и password в секции [auth] файла .streamlit/secrets.toml.")
            return
        st.write("Войдите, чтобы управлять устройствами и сервером.")
        if st.session_state.get("logout_reason"):
            st.info(st.session_state.logout_reason)

        with st.form("login_form", border=False):
            u = st.text_input("Логин", autocomplete="username")
            p = st.text_input("Пароль", type="password", autocomplete="current-password")
            submitted = st.form_submit_button("Войти", type="primary", width="stretch")
        if not submitted:
            return

        guard, addr = login_guard(), st.context.ip_address or "local"
        wait = guard.wait(addr)
        if wait:
            st.error(f"Слишком много неверных попыток. Повторите через {wait} с.")
            return
        user_ok = hmac.compare_digest(u.encode("utf-8"), username.encode("utf-8"))
        pass_ok = hmac.compare_digest(p.encode("utf-8"), password.encode("utf-8"))
        if user_ok and pass_ok:
            guard.success(addr)
            st.session_state.auth = True
            st.session_state.pop("logout_reason", None)
            st.rerun()
        guard.fail(addr)
        st.error("Неверный логин или пароль.")


# ---------- Окна ----------
def open_dialog(kind: str, arg: str = ""):
    """Окно откроется при следующем запуске страницы: вложенные окна Streamlit не поддерживает."""
    st.session_state.pending_dialog = (kind, arg)


@st.dialog("Новое устройство")
def add_dialog(_: str = ""):
    status = fetch_status()
    name = st.text_input(
        "Название устройства",
        placeholder="olga-phone",
        help="До 15 символов: латинские буквы, цифры, точка, дефис и подчёркивание.",
    )
    mode = st.radio(
        "Что отправлять через VPN",
        ["full", "split"],
        format_func={"full": "Весь интернет", "split": "Только домашнюю сеть"}.get,
        captions=[
            "Сайты видят ваш домашний адрес. Подходит для большинства.",
            "Доступ к домашним устройствам, остальной интернет идёт напрямую.",
        ],
    )
    lan = ""
    if mode == "split":
        lan = st.text_input(
            "Адрес домашней сети",
            value=status.lan_cidr,
            placeholder="192.168.1.0/24",
            help="Диапазон адресов домашней сети. Обычно панель определяет его сама. Несколько сетей укажите через запятую.",
        )

    if st.button("Создать и показать QR-код", type="primary", width="stretch"):
        ok, msg = valid_client_name(name)
        if not ok:
            st.error(msg)
            return
        name = name.strip()
        if any(d.name == name for d in status.devices):
            st.error("Устройство с таким названием уже есть.")
            return
        args = ["add", name]
        if mode == "split":
            nets = valid_networks(lan)
            if not nets:
                st.error("Проверьте адрес домашней сети. Пример: 192.168.1.0/24")
                return
            args += ["--split", nets]
        with st.spinner("Создаю устройство…"):
            res = run_awg(args, timeout=90)
        cached_awg.clear()
        if not res.ok:
            show_error("Не удалось создать устройство.", res)
            return
        open_dialog("device", name)
        st.rerun()


@st.dialog("Устройство")
def device_dialog(name: str):
    device = next((d for d in fetch_status().devices if d.name == name), None)
    if not device:
        st.info("Этого устройства уже нет.")
        return
    st.html(f'<div class="awg-row"><strong style="font-size:1.4rem">{html.escape(name)}</strong>{badge(device)}</div>')

    if not device.on_server:
        st.warning(
            "Сервер не знает это устройство, подключиться оно не сможет. Обычно так бывает после восстановления "
            "из копии. Лишний файл удалит «Очистка» в разделе «Сервер»."
        )
    if device.has_file:
        view = st.session_state.get("device_view")
        if not view or view["name"] != name:
            with st.spinner("Готовлю QR-код…"):
                cfg, png, res = fetch_client_show(name)
            view = {"name": name, "config": cfg, "png": png, "res": res}
            if res.ok:
                st.session_state.device_view = view
        cfg = view["config"]
        if not cfg:
            show_error("Не удалось получить настройки устройства.", view["res"])
        else:
            if view["png"]:
                with st.container(horizontal_alignment="center"):
                    st.image(view["png"], width=300)
                st.markdown(
                    "1. Установите приложение AmneziaWG.\n"
                    "2. Нажмите «+» и отсканируйте код.\n"
                    "3. Включите подключение."
                )
            else:
                st.info("QR-код не поместился. Скачайте файл и откройте его в приложении AmneziaWG.")
            st.caption("Код и файл дают доступ к вашему VPN. Не пересылайте их посторонним.")
            st.download_button(
                "Скачать файл настроек",
                data=cfg.encode("utf-8"),
                file_name=f"client-{name}.conf",
                mime="text/plain",
                type="primary",
                icon=":material/download:",
                width="stretch",
                on_click="ignore",
            )
    else:
        st.info(
            "На сервере нет файла настроек этого устройства, поэтому показать QR-код нельзя. "
            "Само подключение при этом работает."
        )

    rows = row_html("Последняя связь", html.escape(fmt_seen(device)))
    rows += row_html("Скачано", fmt_bytes(device.tx)) + row_html("Отправлено", fmt_bytes(device.rx))
    if device.mode:
        rows += row_html("Через VPN идёт", MODE_TEXT[device.mode])
    address = html.escape(device.address.split(",")[0].split("/")[0])
    rows += row_html("Адрес внутри VPN", address or "нет")
    st.html(rows)

    if device.has_file and cfg and st.toggle("Показать текст настроек", help="Содержит секретный ключ устройства."):
        st.code(cfg, language="ini")

    if device.on_server and st.button(
        "Удалить устройство", icon=":material/delete:", width="stretch", key="ask_delete"
    ):
        open_dialog("delete", name)
        st.rerun()


@st.dialog("Удалить устройство?")
def delete_dialog(name: str):
    st.markdown(
        f"**{name}** сразу потеряет доступ к VPN, его QR-код и файл настроек перестанут работать.\n\n"
        "Перед удалением сохранится резервная копия. Из неё можно вернуть доступ, но не QR-код и файл."
    )
    with st.form("delete_form", border=False):
        typed = st.text_input(f"Чтобы подтвердить, введите название: {name}", autocomplete="off")
        with st.container(horizontal=True):
            cancel = st.form_submit_button("Отмена", width="stretch")
            submitted = st.form_submit_button("Удалить", type="primary", width="stretch", key="danger_delete")
    if cancel:
        st.rerun()
    if submitted:
        if typed.strip() != name:
            st.error("Название не совпадает.")
            return
        with st.spinner("Удаляю…"):
            res = run_awg(["delete", name], timeout=90)
        cached_awg.clear()
        if not res.ok:
            show_error("Не удалось удалить устройство.", res)
            return
        st.session_state.pop("device_view", None)
        st.session_state.notice = f"Устройство {name} удалено."
        st.rerun()


def start_job(title: str, done_text: str, args: List[str]):
    if job().start(title, done_text, args):
        st.rerun()
    st.error("Не удалось начать: возможно, уже идёт другая операция.")


def confirm_buttons(label: str, key: str, disabled: bool = False) -> bool:
    with st.container(horizontal=True):
        if st.button("Отмена", width="stretch", key=f"cancel_{key}"):
            st.rerun()
        return st.button(label, type="primary", width="stretch", key=key, disabled=disabled)


@st.dialog("Перезапустить VPN?")
def reload_dialog():
    st.write("Все устройства отключатся примерно на 10 секунд, затем подключатся сами. Настройки не изменятся.")
    if confirm_buttons("Перезапустить", "do_reload"):
        start_job("Перезапуск VPN", "VPN перезапущен.", ["reload"])


@st.dialog("Обновить систему?")
def update_dialog():
    packages = updates().get()
    st.markdown(
        "- Займёт до 20 минут, иногда дольше.\n"
        "- VPN может прерваться, устройства подключатся снова сами.\n"
        "- Не выключайте плату до конца обновления."
    )
    power = fetch_status().throttled
    if power is not None and power & 0x1:
        st.warning("Плате не хватает питания. Она может выключиться во время обновления и повредить систему.")
    if packages:
        with st.expander(f"Что обновится: {len(packages)}"):
            st.markdown("\n".join(f"- `{n}`{' — закрывает уязвимость' if sec else ''}" for n, sec in packages))
    if st.toggle("Показать команды без запуска"):
        res = run_awg(["maint", "--dry-run"], timeout=60)
        st.code(strip_ansi(res.out + res.err).strip(), language="text")
    reboot = st.checkbox(
        "Перезагрузить сервер после обновления",
        help="Нужно после обновления ядра. Сервер и панель будут недоступны несколько минут.",
    )
    if confirm_buttons("Обновить", "do_update"):
        args = ["maint", "--yes"] + (["--reboot"] if reboot else [])
        start_job("Обновление системы", "Система обновлена.", args)


def preview_names(out: str, label: str) -> Optional[List[str]]:
    m = re.search(rf"^INFO: {re.escape(label)}:(.*)$", strip_ansi(out), re.M)
    return m.group(1).split() if m else None


@st.dialog("Восстановить из копии?")
def restore_dialog(path: str):
    res = run_awg(["restore", path, "--dry-run"], timeout=60)
    if not res.ok:
        show_error("Не удалось прочитать резервную копию.", res)
        return
    added = preview_names(res.out, "Clients to be added")
    removed = preview_names(res.out, "Clients to be removed")
    if added is None or removed is None:
        st.warning("Список устройств вернётся к моменту создания копии. Добавленные позже потеряют доступ.")
    else:
        if added:
            st.markdown("**Снова получат доступ:** " + ", ".join(f"`{n}`" for n in added))
        if removed:
            st.warning("Потеряют доступ: " + ", ".join(f"`{n}`" for n in removed))
        if not added and not removed:
            st.info("Список устройств не изменится. Могут измениться настройки сервера.")
    st.caption("Текущее состояние сохранится в новую копию, поэтому восстановление можно отменить.")
    show_details(res)
    if confirm_buttons("Восстановить", "do_restore"):
        start_job("Восстановление из копии", "Настройки восстановлены.", ["restore", path, "--yes"])


@st.dialog("Очистка лишних файлов")
def clean_dialog():
    res = run_awg(["clean", "--dry-run"], timeout=60)
    if not res.ok:
        show_error("Не удалось найти лишние файлы.", res)
        return
    text = strip_ansi(res.out)
    files = re.findall(r"Would remove (?:exported temp file|orphan local config): (.+)", text)
    found = re.search(r"Unmanaged clients found: (.+)", text)
    unmanaged = found.group(1).split() if found else []

    if files:
        st.write("Будут удалены файлы:")
        st.code("\n".join(files), language="text")
    else:
        st.success("Лишних файлов нет.")

    drop = False
    if unmanaged:
        st.write("Устройства, для которых на сервере нет файла настроек: " + ", ".join(f"`{n}`" for n in unmanaged))
        drop = st.checkbox(
            "Удалить и эти устройства",
            help="Они могут работать: например, это клиенты, созданные установщиком или возвращённые из копии.",
        )
        if drop:
            st.warning("Эти устройства сразу потеряют доступ к VPN. Перед удалением сохранится резервная копия.")
    show_details(res)
    if (files or unmanaged) and confirm_buttons("Удалить", "danger_clean", disabled=not files and not drop):
        args = ["clean", "--yes"] + (["--unmanaged"] if drop else [])
        start_job("Очистка", "Лишнее удалено.", args)


DIALOGS = {"add": add_dialog, "device": device_dialog, "delete": delete_dialog, "restore": restore_dialog}


def show_pending_dialog():
    pending = st.session_state.pop("pending_dialog", None)
    if not pending:
        st.session_state.pop("device_view", None)
        return
    kind, arg = pending
    DIALOGS[kind](arg)


# ---------- Общие части страниц ----------
def leave_if_expired():
    """Автообновление не считается действием пользователя."""
    if session_expired():
        logout("Вы долго ничего не делали, поэтому панель завершила вход.")
        st.rerun(scope="app")


def status_problem(status: Status) -> bool:
    if not status.ok:
        show_error("Не удалось получить состояние VPN.", status.res)
        return True
    if not status.live:
        st.info("Чтобы видеть, кто в сети, обновите awg-client на сервере по инструкции панели.")
    return False


def show_warnings(status: Status, health: Health):
    bits = status.throttled or 0
    if bits & 0x1:
        st.warning(
            "**Плате не хватает питания.** Сервер работает медленнее и может внезапно выключиться. "
            "Замените блок питания на 5,1 В / 2,5 А и кабель.",
            icon=":material/power:",
        )
    elif bits & 0x10000:
        st.warning(
            "**Были перебои с питанием** с последнего включения платы. Проверьте блок питания и кабель.",
            icon=":material/power:",
        )
    if health.temperature is not None and health.temperature >= 75:
        st.warning("**Плата перегревается.** Проверьте охлаждение.", icon=":material/thermostat:")
    if health.disk is not None and health.disk >= 90:
        st.warning("**Заканчивается место на диске.** VPN может перестать сохранять настройки.", icon=":material/storage:")
    if status.live and not status.autostart:
        st.warning("**VPN не включится сам** после перезагрузки сервера.", icon=":material/restart_alt:")
    if Path("/var/run/reboot-required").exists():
        st.info("Чтобы завершить обновление, перезагрузите сервер.", icon=":material/restart_alt:")


# ---------- Обзор ----------
def hero(status: Status, health: Health):
    total = len(status.devices)
    if not status.live:
        kind, title, text = "off", "Состояние VPN неизвестно", f"Устройств: {total}."
    elif not status.vpn_up:
        kind, title, text = "bad", "VPN не работает", "Откройте раздел «Сервер» и нажмите «Перезапустить VPN»."
    else:
        kind, title = "ok", "VPN работает"
        online = sum(d.online for d in status.devices)
        text = f"Сейчас в сети {online} из {total}." if total else "Добавьте первое устройство."
        if health.uptime is not None:
            text += f" Сервер включён {fmt_duration(health.uptime)}."
    with st.container(horizontal=True, vertical_alignment="center", key=f"hero_{kind}"):
        st.html(f'<div class="awg-hero"><h1>{title}</h1><p>{text}</p></div>')
        if st.button("Добавить устройство", icon=":material/add:", key="add_overview"):
            open_dialog("add")
            st.rerun(scope="app")


@st.fragment(run_every=REFRESH_SECONDS)
def overview_live():
    leave_if_expired()
    status, health = fetch_status(), read_health()
    if status_problem(status):
        return
    hero(status, health)
    show_warnings(status, health)

    packages = updates().get()
    since = "Считается с последнего запуска VPN. После перезапуска начинается с нуля."
    downloaded = fmt_bytes(sum(d.tx for d in status.devices)) if status.live else "—"
    uploaded = fmt_bytes(sum(d.rx for d in status.devices)) if status.live else "—"
    with st.container(horizontal=True):
        st.metric("Скачано", downloaded, help=f"Сколько скачали все устройства. {since}", border=True)
        st.metric("Отправлено", uploaded, help=f"Сколько отправили все устройства. {since}", border=True)
        st.metric(
            "Обновления",
            "—" if packages is None else len(packages),
            help="Доступные обновления программ сервера. Установить их можно в разделе «Сервер».",
            border=True,
        )

    left, right = st.columns([1.4, 1])
    with left, st.container(border=True, key="card_devices"):
        st.subheader("Устройства", help="«В сети» — устройство выходило на связь за последние 3 минуты.", anchor=False)
        if status.devices:
            devices = sorted(status.devices, key=lambda d: (not d.online, -d.handshake, d.name.lower()))
            rows = "".join(
                f'<div class="awg-row"><strong>{html.escape(d.name)}</strong><span class="side">'
                f'<span class="awg-muted">{fmt_bytes(d.rx + d.tx)}</span>{badge(d)}</span></div>'
                for d in devices[:8]
            )
            if len(devices) > 8:
                rows += f'<div class="awg-row awg-muted">и ещё {len(devices) - 8}</div>'
            st.html(rows)
        else:
            st.write("Пока нет ни одного устройства.")

    with right, st.container(border=True, key="card_health"):
        st.subheader("Состояние сервера", help="Показатели самой платы Raspberry Pi.", anchor=False)
        rows = ""
        if health.temperature is not None:
            t = health.temperature
            note = "норма" if t < 65 else "тепло" if t < 75 else "перегрев"
            rows += meter_html("Температура", f"{t:.0f} °C, {note}", t / 85 * 100, t >= 65)
        if health.memory is not None:
            rows += meter_html("Память", f"занято {health.memory}%", health.memory, health.memory >= 90)
        if health.disk is not None:
            rows += meter_html("Диск", f"занято {health.disk}%", health.disk, health.disk >= 80)
        if status.throttled is not None:
            rows += row_html(
                "Питание", '<span class="awg-warn">недостаточное</span>' if status.throttled & 1 else "в норме"
            )
        if status.live:
            rows += row_html("Запуск после перезагрузки", "включён" if status.autostart else "выключен")
        st.html(rows)


# ---------- Устройства ----------
@st.fragment(run_every=REFRESH_SECONDS)
def devices_live(query: str, show: str):
    leave_if_expired()
    status = fetch_status()
    if status_problem(status):
        return
    devices = [d for d in status.devices if query in d.name.lower()]
    if show == "online":
        devices = [d for d in devices if d.online]
    elif show == "offline":
        devices = [d for d in devices if not d.online]

    if not status.devices:
        st.info("Пока нет ни одного устройства. Нажмите «Добавить устройство».")
        return
    if not devices:
        st.info("Ничего не найдено.")
        return
    for d in devices:
        with st.container(border=True, horizontal=True, vertical_alignment="center", key=f"dev_{d.name}"):
            mode = MODE_TEXT.get(d.mode, "—")
            st.html(
                f'<div class="awg-dev"><b>{html.escape(d.name)}</b><span>{badge(d)}</span>'
                f'<span class="seen"><small>Последняя связь</small>{html.escape(fmt_seen(d))}</span>'
                f'<span class="wide"><small>Трафик</small>{fmt_bytes(d.rx + d.tx)}</span>'
                f'<span class="wide"><small>Через VPN идёт</small>{mode}</span></div>'
            )
            if st.button("Открыть", key=f"open_{d.name}"):
                st.session_state.last_action = time.time()
                open_dialog("device", d.name)
                st.rerun(scope="app")


def devices_view():
    with st.container(horizontal=True, vertical_alignment="center"):
        st.title("Устройства", anchor=False)
        if st.button("Добавить устройство", type="primary", icon=":material/add:", key="add_devices"):
            add_dialog()
    st.caption("Телефоны и компьютеры, которым разрешён доступ к вашему VPN.")
    with st.container(horizontal=True, vertical_alignment="center"):
        query = st.text_input(
            "Поиск", placeholder="Найти устройство", label_visibility="collapsed", icon=":material/search:"
        )
        show = st.segmented_control(
            "Показать",
            ["all", "online", "offline"],
            default="all",
            required=True,
            format_func={"all": "Все", "online": "В сети", "offline": "Не в сети"}.get,
            label_visibility="collapsed",
        )
    devices_live(query.strip().lower(), show)
    st.caption("Добавляйте каждое устройство отдельно: одни настройки на двух устройствах мешают друг другу.")


# ---------- Сервер ----------
@st.fragment(run_every=3)
def job_running():
    leave_if_expired()
    j = job()
    if not j.running:
        st.rerun(scope="app")
    st.info(
        f"**{j.title}: выполняется {fmt_duration(time.time() - j.started)}.** "
        "Вкладку можно закрыть, операция продолжится.",
        icon=":material/hourglass_top:",
    )
    show_details(j.result(), "Ход выполнения")


def job_view():
    j = job()
    if j.proc is None:
        return
    if j.running:
        job_running()
        return
    res = j.result()
    if res.ok:
        st.success(j.done_text, icon=":material/check_circle:")
        show_details(res)
    else:
        show_error(f"{j.title}: произошла ошибка.", res)
    if st.button("Скрыть сообщение", type="tertiary"):
        j.dismiss()
        st.rerun()


def action_card(title: str, help_text: str, about: str, effect: str, button: str, key: str, disabled: bool,
                primary: bool = False) -> bool:
    with st.container(border=True, height="stretch", key=f"card_{key}"):
        st.subheader(title, help=help_text, anchor=False)
        st.write(about)
        st.caption(f"**Что произойдёт:** {effect}")
        return st.button(button, key=key, disabled=disabled, type="primary" if primary else "secondary")


def backups_card(busy: bool):
    with st.container(border=True, height="stretch", key="card_backups"):
        st.subheader(
            "Резервные копии",
            help="Копия списка устройств и настроек сервера. Создаётся сама перед удалением устройства, "
            "восстановлением и удалением устройств при очистке.",
            anchor=False,
        )
        st.write("Возвращают список устройств на выбранный момент. Добавленные позже потеряют доступ.")
        res = run_awg(["restore", "list"], timeout=60)
        if not res.ok:
            show_error("Не удалось получить список копий.", res)
            return
        backups = parse_backups(res.out)
        if not backups:
            st.info("Копий пока нет.")
            return
        labels = {b.path: f"{fmt_date(b.created)}, {b.reason}" for b in backups}
        chosen = st.selectbox("Копия", list(labels), format_func=labels.get)
        if st.button("Восстановить", key="ask_restore", disabled=busy):
            open_dialog("restore", chosen)
            st.rerun()


def server_view():
    st.title("Сервер", anchor=False)
    st.caption("Обслуживание и восстановление. Для обычной работы сюда заходить не нужно.")
    job_view()

    status = fetch_status()
    busy = job().running or status.updating
    if status.updating and not job().running:
        st.info("Сейчас на сервере устанавливаются обновления. Действия станут доступны, когда они закончатся.")

    packages = updates().get()
    if packages is None:
        about = "Устанавливает новые версии программ сервера и AmneziaWG."
    elif not packages:
        about = "Новых обновлений нет."
    else:
        n, sec = len(packages), sum(s for _, s in packages)
        about = f"Доступно {n} {plural(n, 'обновление', 'обновления', 'обновлений')}"
        about += f", закрывают уязвимости: {sec}." if sec else "."

    left, right = st.columns(2)
    with left:
        if action_card(
            "Перезапуск VPN",
            "Заново применяет сетевые настройки и правила защиты сети, затем запускает AmneziaWG.",
            "Помогает, если устройства подключаются, но интернет не работает.",
            "VPN прервётся примерно на 10 секунд, затем устройства подключатся сами.",
            "Перезапустить VPN", "ask_reload", busy,
        ):
            reload_dialog()
    with right:
        if action_card(
            "Обновление системы",
            "Обновляет программы Ubuntu и AmneziaWG. Настройки и устройства сохраняются.",
            about,
            "установка займёт до 20 минут, VPN может прерваться.",
            "Обновить", "ask_update", busy, primary=bool(packages),
        ):
            update_dialog()

    left, right = st.columns(2)
    with left:
        backups_card(busy)
    with right:
        if action_card(
            "Очистка лишних файлов",
            "Удаляет экспортированные копии настроек и файлы устройств, которых уже нет на сервере.",
            "Находит забытые копии файлов настроек. Рабочие устройства не трогает.",
            "сначала вы увидите список, удаление начнётся только после подтверждения.",
            "Найти лишние файлы", "ask_clean", busy,
        ):
            clean_dialog()


# ================== APP START ==================
SECTIONS = {"Обзор": overview_live, "Устройства": devices_view, "Сервер": server_view}


def main():
    st.set_page_config(page_title="Домашний VPN", page_icon=":material/vpn_lock:", layout="wide")
    st.html(CSS)
    if st.context.theme.type == "dark":
        st.html(DARK_CSS)

    if st.session_state.get("auth") and "last_action" in st.session_state and session_expired():
        logout("Вы долго ничего не делали, поэтому панель завершила вход.")
    if not st.session_state.get("auth"):
        login_view()
        return
    st.session_state.last_action = time.time()

    with st.container(horizontal=True, vertical_alignment="center", key="topbar"):
        st.html('<div class="awg-brand">Домашний VPN</div>', width="content")
        section = st.segmented_control(
            "Раздел", list(SECTIONS), default="Обзор", required=True, key="section", label_visibility="collapsed"
        )
        st.space("stretch")
        if st.button("Выйти", type="tertiary"):
            logout()
            st.rerun()

    if st.session_state.get("notice"):
        st.toast(st.session_state.pop("notice"), icon=":material/check:")

    SECTIONS[section]()
    show_pending_dialog()


main()
