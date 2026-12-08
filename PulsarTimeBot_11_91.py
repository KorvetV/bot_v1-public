import os
import threading
from time import monotonic
import logging
import httpx
import requests
from urllib3.exceptions import ReadTimeoutError
import json
import sqlite3
import html
import asyncio
import concurrent.futures
import calendar
import re
import urllib.parse
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.error import BadRequest, Forbidden, NetworkError
from telegram.ext import Application, CommandHandler, ContextTypes, CallbackQueryHandler, MessageHandler, filters

# ================= КОНФИГ =================
load_dotenv()
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GOLOVA_API_TOKEN = os.getenv("GOLOVA_API_TOKEN")
MAIN_CHAT_ID = os.getenv("MAIN_CHAT_ID")
DISPATCH_CHAT_ID = os.getenv("DISPATCH_CHAT_ID")
ADMIN_IDS_STR = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = set(x.strip() for x in ADMIN_IDS_STR.split(",") if x.strip()) if ADMIN_IDS_STR else set()
DB_PATH = os.getenv("DB_PATH", "/root/golova_v1/golova_v1.db")
MSK_TZ = ZoneInfo("Europe/Moscow")

MERC_ALLOWED_STR = os.getenv("MERC_ALLOWED_IDS", "")
MERC_ALLOWED_IDS = set(x.strip() for x in MERC_ALLOWED_STR.split(",") if x.strip())
if not MERC_ALLOWED_IDS:
    MERC_ALLOWED_IDS = {"359671726", "1624522460", "1776148294", "5451537206"}

# Доступы
REPORT_ADMIN_IDS = {"359671726", "1624522460"}
SCHEDULE_ADMIN_IDS = ADMIN_IDS | REPORT_ADMIN_IDS
POST_ADMIN_IDS = {"359671726", "1624522460"}
TIME_ALLOWED_IDS = {"359671726", "1624522460", "5451537206", "1776148294"}

PROJECT_ICONS = ("🎬", "🎭", "🎪", "🎡", "🎈", "🎸", "🥁", "🎹", "🎤", "🎧", "🪩", "🎨", "🎟️", "🏆", "🎯")


def project_icon(pid, name):
    title = norm(name)
    if "настроение" in title or "нстр" in title:
        return "🌅"
    if "твц" in title or "тв центр" in title:
        return "📺"
    if "пхд" in title:
        return "🧰"
    return PROJECT_ICONS[int(pid) % len(PROJECT_ICONS)]

GOLOVA_API_BASE_URL = "https://pulsarpro.golova.io/api/v1"
POS_ICONS = {
    "без специальности": "❓", "грузчик": "🦫", "пультовик наемный": "🎛",
    "менеджер проекта": "👔", "ремонтник": "🪛", "инженер телестудии нстр": "📡",
    "техник": "🔧", "стажер": "🎓", "техник минимонтаж": "🔩", "бригадир": "📢",
    "шеф монтаж": "🛠", "инженер": "⚙️", "2ой инженер": "🔌", "высотные работы": "🪜",
    "сложный монтаж": "🧩", "пультовик": "🎛", "пхд": "🧰", "проверка диода": "💡"
}

TELEGRAM_MAPPING = {
    2: ("359671726", "korvetv"), 4: ("1204243563", "kkpopov"), 5: ("1624522460", None),
    6: ("1776148294", "gudini1807"), 9: ("366242562", "imperatormiron"), 10: ("904080028", None),
    12: ("262655636", "snegme"), 13: ("5451537206", "vlad_i_mir_1975"), 15: (None, "NpavelA"),
    16: ("226207058", "v1sual7err0r"), 18: ("1171742427", None), 21: ("376311808", "kirujka"),
    26: ("1323315513", "naudisan"), 27: ("7212162970", "Mars_grib"), 28: ("282385866", "Dark_Dukc"),
}

MONTHS_RU = {
    1: "Январь", 2: "Февраль", 3: "Март", 4: "Апрель", 5: "Май", 6: "Июнь",
    7: "Июль", 8: "Август", 9: "Сентябрь", 10: "Октябрь", 11: "Ноябрь", 12: "Декабрь"
}

PROJECT_EXPECTED = {}
PROJECT_NAMES = {}
PROJECT_VACANCIES = {}
PROJECT_IS_CLOSED = {}
CLOSED_NOTIFIED = set()
DISPATCH_ALARM_SENT = set()
VACANCIES_SENT = False
SCHEDULE_PUBLISH_LOCK = asyncio.Lock()

# ================= ВСПОМОГАТЕЛЬНАЯ ЛОГИКА ДАТ =================
PLAN_ALLOWED_IDS = REPORT_ADMIN_IDS | {TELEGRAM_MAPPING[6][0]}  # Ненашев, Голова ID 6
STOP_ALLOWED_IDS = {"359671726", "1624522460"}

def get_active_date():
    now = datetime.now(MSK_TZ)
    if now.hour < 16:
        return now.date(), "СЕГОДНЯ", now.date().strftime("%d.%m.%Y")
    else:
        tmr = now.date() + timedelta(days=1)
        return tmr, "ЗАВТРА", tmr.strftime("%d.%m.%Y")

def is_autopost_disabled():
    now = datetime.now(MSK_TZ)
    with sqlite3.connect(DB_PATH) as conn:
        c = conn.cursor()
        c.execute("SELECT value FROM bot_flags WHERE key='stop_until'")
        row = c.fetchone()
        if row:
            try:
                stop_until = datetime.fromisoformat(row[0])
                if now < stop_until:
                    return True
                else:
                    c.execute("DELETE FROM bot_flags WHERE key='stop_until'")
                    conn.commit()
            except: pass
    return False

async def stop_all_cmd(update, context):
    user_id = str(update.effective_user.id).strip()
    if user_id not in STOP_ALLOWED_IDS:
        await update.message.reply_text("⛔ У вас нет прав на экстренную остановку."); return
    
    kb=panel([[("Да, стоп",f"halt|yes|{user_id}"),("Отмена",f"halt|no|{user_id}")]])
    prompt=await menu_text(update, context, "Точно остановить авторассылки до 16:00 следующего дня?",reply_markup=kb)
    context.user_data["halt_prompt"]=(prompt.chat_id,prompt.message_id)
    return

async def apply_stop(query):
    now = datetime.now(MSK_TZ)
    stop_until = (now + timedelta(days=1)).replace(hour=16, minute=0, second=0, microsecond=0)
    
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT OR REPLACE INTO bot_flags (key, value) VALUES ('stop_until', ?)", (stop_until.isoformat(),))
        conn.commit()
        
    await query.edit_message_text(f"🛑 <b>ВСЕ АВТОРАССЫЛКИ ОСТАНОВЛЕНЫ</b>\nДо {stop_until.strftime('%d.%m.%Y %H:%M')} (MSK).\n\nРучные команды и кнопки работают.", parse_mode="HTML")

async def stop_off_cmd(update, context):
    user_id = str(update.effective_user.id).strip()
    if user_id not in STOP_ALLOWED_IDS:
        await update.effective_message.reply_text("⛔ У вас нет прав."); return
    
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM bot_flags WHERE key='stop_until'")
        conn.commit()
        
    await menu_text(update, context, "✅ <b>АВТОРАССЫЛКИ ВОЗОБНОВЛЕНЫ.</b>", parse_mode="HTML")

def is_past_date(date_str):
    if not date_str: return False
    now = datetime.now(MSK_TZ)
    allowed_date = now.date() if now.hour < 16 else now.date() + timedelta(days=1)
    try:
        d = datetime.strptime(date_str.strip(), "%d.%m.%Y").date()
        return d < allowed_date
    except:
        return False

# ================= БЕЗОПАСНАЯ РАЗБИВКА ТЕКСТА =================
def split_text_safely(text, limit=3900):
    # Count visible UTF-16 units and preserve complete HTML tags and entities.
    parts, chunk, tags = [], [], []
    used = 0
    for token in re.findall(r"<[^>]+>|&(?:#\d+|#x[0-9a-fA-F]+|\w+);|.", text, re.S):
        if token.startswith("<") and token.endswith(">"):
            if token.startswith("</"):
                if tags:
                    tags.pop()
            else:
                tags.append((token, token[1:-1].split()[0]))
            chunk.append(token)
            continue
        units = len(html.unescape(token).encode("utf-16-le")) // 2
        if used + units > limit:
            parts.append("".join(chunk) + "".join(f"</{name}>" for _, name in reversed(tags)))
            chunk = [opening for opening, _ in tags]
            used = 0
        chunk.append(token)
        used += units
    if used or not parts:
        parts.append("".join(chunk))
    return parts

# ================= БАЗА ДАННЫХ =================
def track_message(kind, message, group_key=""):
    with sqlite3.connect(DB_PATH) as db:
        db.execute("INSERT OR REPLACE INTO personal_messages VALUES(?,?,?,?,strftime('%s','now'))",
                   (message.chat_id, message.message_id, kind, group_key))

async def retire_message(bot, chat, mid):
    try:
        await bot.delete_message(chat_id=chat, message_id=mid)
    except Exception:
        try:
            await bot.edit_message_text(chat_id=chat, message_id=mid, text="⌛️ Сообщение отработало", reply_markup=None)
        except BadRequest as exc:
            if not any(x in str(exc).lower() for x in ("not found", "not modified")):
                logging.warning("Не удалось убрать сообщение %s/%s: %s", chat, mid, exc)
                return
        except Exception:
            logging.exception("Ошибка уборки сообщения")
            return
    with sqlite3.connect(DB_PATH) as db:
        db.execute("DELETE FROM personal_messages WHERE chat=? AND mid=?", (chat, mid))

async def cleanup_personal(context, group_key=None):
    with sqlite3.connect(DB_PATH) as db:
        if group_key is None:
            rows = db.execute("SELECT chat,mid FROM personal_messages WHERE created <= strftime('%s','now')-21600").fetchall()
        else:
            rows = db.execute("SELECT chat,mid FROM personal_messages WHERE group_key=?", (group_key,)).fetchall()
    for chat, mid in rows:
        await retire_message(context.bot, chat, mid)

WEEKDAYS_RU = (("Понедельник", "пн"), ("Вторник", "вт"), ("Среда", "ср"),
               ("Четверг", "чт"), ("Пятница", "пт"), ("Суббота", "сб"), ("Воскресенье", "вс"))

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS day_off_requests (id INTEGER PRIMARY KEY, tg_id TEXT NOT NULL,
                 date_from TEXT NOT NULL, date_to TEXT NOT NULL, status TEXT NOT NULL, decided_by TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS absorbed_mercs(project_id INTEGER,date TEXT,position TEXT,name TEXT,absorbed_at TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS claimed_offers(alert_id INTEGER PRIMARY KEY)")
    c.execute("CREATE TABLE IF NOT EXISTS personal_messages(chat INTEGER,mid INTEGER,kind TEXT,group_key TEXT,created INTEGER,PRIMARY KEY(chat,mid))")
    c.execute("CREATE TABLE IF NOT EXISTS refusal_notes(project_id INTEGER,tg_id TEXT,date TEXT,reason TEXT,PRIMARY KEY(project_id,tg_id,date))")
    c.execute("CREATE TABLE IF NOT EXISTS bot_flags (key TEXT PRIMARY KEY, value TEXT)")
    c.execute('''CREATE TABLE IF NOT EXISTS confirmations
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, tg_id TEXT, date TEXT, UNIQUE(project_id, tg_id, date))''')
    c.execute('''CREATE TABLE IF NOT EXISTS refusals
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, tg_id TEXT, date TEXT, UNIQUE(project_id, tg_id, date))''')
    c.execute('''CREATE TABLE IF NOT EXISTS project_status
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, date TEXT, status TEXT, UNIQUE(project_id, date))''')
    c.execute('''CREATE TABLE IF NOT EXISTS mercenaries
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, date TEXT, position TEXT, names TEXT, UNIQUE(project_id, date, position))''')
    c.execute('''CREATE TABLE IF NOT EXISTS transports
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, date TEXT, raw_text TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS time_acknowledgements
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, tg_id TEXT, date TEXT, time_str TEXT, UNIQUE(project_id, tg_id, date))''')
    c.execute('''CREATE TABLE IF NOT EXISTS report_log
                 (period TEXT PRIMARY KEY, sent_at TEXT)''')
    init_roster_db(conn)
    c.execute("CREATE TABLE IF NOT EXISTS schedule_pins(chat_id INTEGER, message_id INTEGER, PRIMARY KEY(chat_id,message_id))")
    c.execute("""CREATE TABLE IF NOT EXISTS fix_publications (
        chat_id INTEGER, message_id INTEGER, project_ids TEXT NOT NULL, PRIMARY KEY(chat_id,message_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS schedule_messages (
                 chat_id INTEGER, date TEXT, part INTEGER, message_id INTEGER,
                 PRIMARY KEY (chat_id, date, part))""")
    c.execute("""CREATE TABLE IF NOT EXISTS vacancy_responses (
                 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, date TEXT, position TEXT, tg_id TEXT, user_name TEXT, response TEXT,
                 UNIQUE(project_id, date, position, tg_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS vacancy_alerts (
                 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, date TEXT, position TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS annotations (
                 id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, project_id INTEGER, text TEXT, admin_id TEXT, created_at TEXT)""")
    conn.commit()
    conn.close()

# ================= API ГОЛОВЫ =================
class GolovaError(RuntimeError):
    """Safe diagnostic for the person requesting a schedule."""


def golova_read_timeout(exc):
    # Requests wraps urllib3 body-read timeouts in ConnectionError.
    pending = [exc]
    seen = set()
    while pending:
        error = pending.pop()
        if id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, (requests.ReadTimeout, ReadTimeoutError)):
            return True
        pending.extend(item for item in (error.__cause__, error.__context__, *error.args)
                       if isinstance(item, BaseException))
    return False


GOLOVA_CONNECTIONS = threading.local()


def golova_session():
    session = getattr(GOLOVA_CONNECTIONS, "session", None)
    if session is None:
        session = requests.Session()
        GOLOVA_CONNECTIONS.session = session
    return session


def usable_personnel(data):
    """Exclude summary positions from every consumer of personnel data."""
    return [shift for shift in data.get("personnel", [])
            if not re.search(r"(?<!\w)итого(?!\w)", str(shift.get("position") or ""), re.IGNORECASE)]


def get_golova_data(endpoint, params=None):
    token = (GOLOVA_API_TOKEN or "").strip()
    if not token:
        raise GolovaError("Бот не получил GOLOVA_API_TOKEN при запуске.")
    started = monotonic()
    try:
        for attempt in (1, 2):
            try:
                response = golova_session().get(f"{GOLOVA_API_BASE_URL}/{endpoint}",
                                        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                                        params=params, timeout=(15, 45))
                break
            except (requests.Timeout, requests.ConnectionError) as exc:
                if not golova_read_timeout(exc):
                    raise
                logging.warning("Голова: таймаут чтения %s, страница %s, попытка %d/2",
                                endpoint, (params or {}).get("page", "—"), attempt)
                if attempt == 2:
                    raise GolovaError("Голова дважды не передала данные за 45 секунд ожидания чтения. Повтори позже.") from exc
        response.raise_for_status()
        payload = response.json()
    except requests.HTTPError as exc:
        raise GolovaError(f"Голова вернула HTTP {exc.response.status_code}.") from exc
    except requests.Timeout as exc:
        raise GolovaError("Голова не ответила за отведённое время.") from exc
    except requests.RequestException as exc:
        if isinstance(exc, ValueError):
            raise GolovaError("Голова вернула ответ не в формате JSON.") from exc
        raise GolovaError("Не удалось установить соединение с Головой.") from exc
    except ValueError as exc:
        raise GolovaError("Голова вернула ответ не в формате JSON.") from exc
    expected = list if endpoint in ("projects", "users") else dict
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), expected):
        raise GolovaError("Формат ответа Головы отличается от ожидаемого.")
    logging.info("Голова: %s страница %s получена за %.1f с", endpoint, (params or {}).get("page", "—"), monotonic()-started)
    if isinstance(payload["data"], dict) and isinstance(payload["data"].get("personnel"), list):
        payload["data"]["personnel"] = usable_personnel(payload["data"])
    return payload


def request_failure(task, exc):
    logging.exception("%s", task)
    if telegram_connect_timeout(exc):
        return f"{task}. Истекло время подключения к Telegram. Повтори позже."
    reason = str(exc) if isinstance(exc, GolovaError) else "Подробности записаны в журнал бота."
    return f"{task}. {reason}"


def get_icon(position):
    if not position: return "🔹"
    for key, icon in POS_ICONS.items():
        if key in position.lower(): return icon
    return "🔹"

def get_user_tg_link(user):
    u_id = user.get('id')
    if u_id is not None:
        try:
            if int(u_id) in TELEGRAM_MAPPING:
                tg_id_dict, tg_nick_dict = TELEGRAM_MAPPING[int(u_id)]
                if tg_nick_dict: return f"https://t.me/{tg_nick_dict.replace('@', '')}"
        except (ValueError, TypeError): pass
    tg_id_api = user.get('telegram_id')
    if tg_id_api:
        tg_id_api = str(tg_id_api).strip()
        if not tg_id_api.isdigit(): return f"https://t.me/{tg_id_api.replace('@', '')}"
        return f"tg://user?id={tg_id_api}"
    if u_id is not None:
        try:
            if int(u_id) in TELEGRAM_MAPPING:
                tg_id_dict, _ = TELEGRAM_MAPPING[int(u_id)]
                if tg_id_dict: return f"tg://user?id={tg_id_dict}"
        except (ValueError, TypeError): pass
    return None

def format_name(user):
    surname = html.escape((user.get('surname') or '').strip())
    name = html.escape((user.get('name') or '').strip())
    patronymic = html.escape((user.get('patronymic') or '').strip())
    if surname:
        short = surname
        if name: short += f" {name[0]}."
        if patronymic: short += f"{patronymic[0]}."
    else:
        short = html.escape(user.get('full_name') or 'Сотрудник')
    link = get_user_tg_link(user)
    return f'<a href="{link}">{short}</a>' if link else short

def get_weather(city_name, day_index):
    try:
        geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={city_name}&count=1&language=ru&format=json"
        geo_resp = requests.get(geo_url, timeout=10).json()
        if not geo_resp.get('results'): return ""
        lat, lon = geo_resp['results'][0]['latitude'], geo_resp['results'][0]['longitude']
        tz_name = geo_resp['results'][0]['timezone']
        w_url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&daily=temperature_2m_max,temperature_2m_min,weathercode&timezone={tz_name}&forecast_days=3"
        w_resp = requests.get(w_url, timeout=10).json()
        t_max, t_min = w_resp['daily']['temperature_2m_max'][day_index], w_resp['daily']['temperature_2m_min'][day_index]
        code = w_resp['daily']['weathercode'][day_index]
        w_desc = {0: "ясно ☀️", 1: "малооблачно 🌤", 2: "облачно ⛅", 3: "пасмурно ☁️", 45: "туман 🌫", 61: "дождь 🌧", 71: "снег 🌨", 95: "гроза ⛈"}.get(code, "переменно 🌥")
        return f"🌤 {html.escape(city_name)}: от {t_min:+.0f} до {t_max:+.0f}°C, {w_desc}"
    except Exception: return ""

def extract_city(venue):
    if not venue: return "Москва"
    addr = ((venue.get('address') or '') + " " + (venue.get('name') or '')).lower()
    if "питер" in addr or "санкт-петербург" in addr: return "Санкт-Петербург"
    if "сочи" in addr: return "Сочи"
    return "Москва"

def generate_vacancy_text(vacancies):
    text = ""
    for pos, count in vacancies.items():
        pl = pos.lower()
        if "инженер" in pl: text += f"• <b>{html.escape(pos)} ({count} чел.)</b> — Экран сам себя не настроит, нужен наемный инженер! 🦾\n"
        elif "техник" in pl: text += f"• <b>{html.escape(pos)} ({count} чел.)</b> — Экраны сами себя не соберут, нужен техник! 🔧\n"
        elif "пульт" in pl: text += f"• <b>{html.escape(pos)} ({count} чел.)</b> — Медиасервер ждет своего героя, нужен пультовик! 🎛\n"
        elif "грузчик" in pl: text += f"• <b>{html.escape(pos)} ({count} чел.)</b> — Кейсы сами себя не поднимут, нужен грузчик! 📦\n"
        else: text += f"• <b>{html.escape(pos)} ({count} чел.)</b> — Нужен наемный специалист!\n"
    return text

# ================= ОТЧЁТ =================
def staff_short_name(user):
    surname = (user.get("surname") or "").strip()
    given = (user.get("name") or "").strip()
    middle = (user.get("patronymic") or "").strip()
    if surname:
        parts = [surname, given, middle]
    else:
        parts = (user.get("full_name") or given).replace(".", ". ").split()
    if not parts:
        return ""
    return " ".join([parts[0]] + [p[0].upper() + "." for p in parts[1:3] if p])


def generate_custom_report(year, month=None):
    if month:
        _, last_day = calendar.monthrange(year, month)
        start_date, end_date = datetime(year, month, 1).date(), datetime(year, month, last_day).date()
        period_name = f"{MONTHS_RU.get(month, month)} {year}"
    else:
        start_date, end_date = datetime(year, 1, 1).date(), datetime(year, 12, 31).date()
        period_name = f"за {year} год"

    all_p, page = [], 1
    while page <= 100:
        resp = get_golova_data("projects", params={"page": page}).get('data', [])
        if not resp: break
        all_p.extend(resp); page += 1

    filtered = []
    for p in all_p:
        p_name = (p.get('name') or '').lower()
        if not any(tag in p_name for tag in ("твц","тв центр","настроение","нстр")): continue
        s, e = p.get('start_date_time'), p.get('end_date_time')
        if not s or not e: continue
        try:
            ps, pe = datetime.strptime(s[:10], "%Y-%m-%d").date(), datetime.strptime(e[:10], "%Y-%m-%d").date()
            if ps <= end_date and pe >= start_date: filtered.append(p)
        except: pass

    report = {"ТВЦ": {}, "Настроение": {}}

    def process(p):
        pid = p.get('id')
        group = "Настроение" if any(tag in norm(p.get("name")) for tag in ("настроение","нстр")) else "ТВЦ"
        data = get_golova_data(f"projects/{pid}").get('data', {})
        out = {}
        for shift in usable_personnel(data):
            s_str = shift.get('start')
            if not s_str: continue
            try:
                sd = datetime.strptime(s_str[:10], "%Y-%m-%d").date()
                if start_date <= sd <= end_date:
                    user = shift.get('user')
                    n = (' '.join(filter(None, (user.get('surname'), user.get('name'), user.get('patronymic')))) if user.get('surname') else user.get('full_name') or user.get('name') or "Сотрудник") if user else f"Вакансия ({shift.get('position') or 'Без должности'})"
                    key = (n, norm(shift.get("position") or "Без должности"))
                    out[key] = out.get(key, 0) + 1
            except: pass
        return group, out

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(process, p) for p in filtered]
        for f in concurrent.futures.as_completed(futures):
            g, shifts = f.result()
            for n, cnt in shifts.items(): report[g][n] = report[g].get(n, 0) + cnt

    if not report["ТВЦ"] and not report["Настроение"]: return f"📊 <b>Отчет {period_name}</b>\n\nНет смен в проектах ТВЦ или Настроение."

    msg = f"📊 <b>ИТОГИ ({period_name})</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for group, records in report.items():
        people = {}
        for (name, role), count in records.items():
            people.setdefault(name, {})[role] = count
        if people:
            msg += f"📁 <b>{group}</b>\n"
        for name, roles in sorted(people.items(), key=lambda item: (-sum(item[1].values()), item[0])):
            label = name if name.startswith("Вакансия (") else staff_short_name({"full_name": name})
            msg += f"{html.escape(label)} — {sum(roles.values())} см.\n"
            if len(roles) > 1:
                for role, count in sorted(roles.items()):
                    msg += f"  {html.escape(role)} — {count}\n"
            msg += "\n"
    return msg

DATE_HINT = "Проверь дату. Расписание: ДД.ММ.ГГ или ДД.ММ.ГГГГ, от сегодня до 366 дней вперёд. Отчёт: ММ.ГГ, ММ.ГГГГ или год."

def parse_period(value, report=False):
    today = datetime.now(MSK_TZ).date()
    parts = value.strip().split(".")
    if not all(re.fullmatch(r"[0-9]+", p) for p in parts):
        raise ValueError(DATE_HINT)
    if report or len(parts)==3:
        if len(parts[-1]) not in (2,4): raise ValueError(DATE_HINT)
        year = int(parts[-1]) + (2000 if len(parts[-1])==2 else 0)
    else:
        year = today.year
    if report:
        if len(parts)>2 or not 2000 <= year <= today.year: raise ValueError(DATE_HINT)
        month = int(parts[0]) if len(parts)==2 else None
        if month is not None and not 1 <= month <= (today.month if year==today.year else 12): raise ValueError(DATE_HINT)
        return year,month
    if len(parts)>3: raise ValueError(DATE_HINT)
    date = datetime(year,int(parts[1]) if len(parts)>1 else today.month,int(parts[0])).date()
    if not today <= date <= today + timedelta(days=366): raise ValueError(DATE_HINT)
    return date

async def resync_mercs(update,context):
    if str(update.effective_user.id) not in ADMIN_IDS:
        await update.message.reply_text("Только для администратора.")
        return
    try:
        date = parse_period(context.args[0]) if context.args else get_active_date()[0]
    except ValueError:
        await update.message.reply_text(DATE_HINT)
        return
    ds = date.strftime("%d.%m.%Y")
    try:
        texts = await asyncio.to_thread(generate_schedule,date,update_state=False)
    except Exception:
        logging.exception("Неполная сверка %s", ds)
        await update.message.reply_text("Сверка не завершена. Проверь доступность Головы и повтори.")
        return
    updated = await refresh_published_schedule(context,MAIN_CHAT_ID,ds,texts)
    await update.message.reply_text("Сверка завершена. " + ("Расписание обновлено." if updated else "Публикация не обновлена."))

async def report_cmd(update, context):
    if str(update.effective_user.id).strip() not in REPORT_ADMIN_IDS:
        await update.message.reply_text("⛔ У вас нет прав на просмотр отчета."); return
    today = datetime.now(MSK_TZ).date()
    year, month = today.year, None
    if context.args:
        arg = context.args[0]
        try:
            year, month = parse_period(arg, report=True)
        except ValueError:
            await update.message.reply_text(DATE_HINT)
            return
    period_name = f"за {MONTHS_RU.get(month, month)} {year}" if month else f"за {year} год"
    msg = await update.message.reply_text(f"⏳ Собираю данные по ТВЦ и Настроению {period_name}...")
    try:
        text = await asyncio.to_thread(generate_custom_report, year, month)
    except Exception as exc:
        await msg.edit_text(request_failure("Не удалось собрать отчёт", exc))
        return
    for i, part in enumerate(split_text_safely(text, 4000)):
        if i == 0: await msg.edit_text(text=part, parse_mode="HTML")
        else: await update.message.reply_text(text=part, parse_mode="HTML")

async def _send_monthly_report(context, year, month):
    text = await asyncio.to_thread(generate_custom_report, year, month)
    for part in split_text_safely(text, 4000):
        for admin_id in REPORT_ADMIN_IDS:
            try: await context.bot.send_message(chat_id=admin_id, text=part, parse_mode="HTML")
            except Exception as e: logging.error(f"Ошибка отправки отчёта {admin_id}: {e}")
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO report_log (period, sent_at) VALUES (?, ?)", (f"{year}-{month:02d}", datetime.now(MSK_TZ).isoformat()))
    conn.commit(); conn.close()

async def auto_monthly_report(context):
    if is_autopost_disabled(): return
    today = datetime.now(MSK_TZ).date()
    if (today + timedelta(days=1)).day == 1: await _send_monthly_report(context, today.year, today.month)

async def catchup_monthly_report(context):
    if is_autopost_disabled(): return
    today = datetime.now(MSK_TZ).date()
    prev_year, prev_month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    period = f"{prev_year}-{prev_month:02d}"
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT 1 FROM report_log WHERE period=?", (period,))
    if c.fetchone(): conn.close(); return
    conn.close()
    await _send_monthly_report(context, prev_year, prev_month)

# ================= СБОРКА РАСПИСАНИЯ =================
ROLES = ("грузчик", "техник", "техник минимонтаж", "техник монтажа", "пультовик", "пультовик наемный",
         "инженер", "2-й инженер", "инженер телестудии НСТР", "шеф монтаж", "бригадир", "ремонтник",
         "стажер", "менеджер проекта", "высотные работы", "сложный монтаж", "проверка диода", "ПХД")

def norm(value):
    return " ".join((value or "").casefold().replace("ё", "е").split())

def position_key(value):
    words = norm(value).split()
    return " ".join("монтаж" if w in ("монтажа", "монтаже") else w for w in words)

def schedule_stage_order(name):
    name = norm(name)
    for fragments, rank in (
        (("демонтаж",), 4), (("разгруз", "выгруз"), 5),
        (("погруз",), 0), (("монтаж",), 1), (("репетиц",), 2),
        (("мероприят", "съемк", "эфир", "концерт", "показ", "выступлен"), 3),
    ):
        if any(fragment in name for fragment in fragments):
            return rank
    return 6


class PublishedSchedule(list):
    def __init__(self, pages, roster):
        super().__init__(pages)
        self.roster = roster


def init_roster_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS published_roster(day TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS home_roster(day TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS replacements(
            id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, slot TEXT, before_list TEXT, after_list TEXT,
            revision INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS replacement_history(
            batch INTEGER, day TEXT, slot TEXT, displaced TEXT, substitute TEXT, reason TEXT, admin TEXT);
        CREATE TABLE IF NOT EXISTS replacement_prompt(owner TEXT PRIMARY KEY, message INTEGER);
    """)


def slot_key(row):
    return json.dumps([row["pid"], row["stage"], position_key(row["role"]), row["time"]], ensure_ascii=False)


def record_publication(db, day, roster):
    previous = db.execute("SELECT body FROM published_roster WHERE day=?", (day,)).fetchone()
    def grouped(rows):
        result = {}
        for row in rows:
            result.setdefault(slot_key(row), {})[row["id"]] = row
        return result
    current = grouped(roster)
    if previous:
        old = grouped(json.loads(previous[0]))
        for slot in old.keys() & current.keys():
            gone = sorted(old[slot].keys() - current[slot].keys())
            added = sorted(current[slot].keys() - old[slot].keys())
            if gone and added:
                db.execute("INSERT INTO replacements(day,slot,before_list,after_list) VALUES(?,?,?,?)",
                           (day, slot, json.dumps([old[slot][i] for i in gone]), json.dumps([current[slot][i] for i in added])))
        # Invalidate obsolete choices if the dispatcher edits the same shift again.
        for bid, slot, left, right in db.execute("SELECT id,slot,before_list,after_list FROM replacements WHERE day=?", (day,)).fetchall():
            people = current.get(slot, {})
            before = [r for r in json.loads(left) if r["id"] not in people]
            after = [r for r in json.loads(right) if r["id"] in people]
            if not before or not after:
                db.execute("DELETE FROM replacements WHERE id=?", (bid,))
            elif before != json.loads(left) or after != json.loads(right):
                db.execute("UPDATE replacements SET before_list=?,after_list=?,revision=revision+1 WHERE id=?",
                           (json.dumps(before),json.dumps(after),bid))
    payload = json.dumps(roster, ensure_ascii=False)
    for table in ("published_roster","home_roster"):
        db.execute(f"INSERT OR REPLACE INTO {table}(day,body) VALUES(?,?)",(day,payload))
    db.commit()


REPLACEMENT_LOCK = asyncio.Lock()


async def replacement_screen(context, owner, *, edit=False, selection=()):
    with sqlite3.connect(DB_PATH) as db:
        batches = db.execute("SELECT id,day,before_list,after_list,revision FROM replacements ORDER BY id").fetchall()
        prior = db.execute("SELECT message FROM replacement_prompt WHERE owner=?", (owner,)).fetchone()
    if not batches:
        if prior:
            await retire_message(context.bot, int(owner), prior[0])
            with sqlite3.connect(DB_PATH) as db:
                db.execute("DELETE FROM replacement_prompt WHERE owner=?", (owner,))
        return
    bid, day, left, right, rev = batches[0]
    before, after = json.loads(left), json.loads(right)
    remaining = sum(min(len(json.loads(b[2])),len(json.loads(b[3]))) for b in batches)
    info = before[0]
    text = f"Замен к проверке: {remaining} · {day}\n{info['project']} · {info['label']} · {info['time'][11:16]}\n{info['role']}"
    prefix = f"swap|{bid}|{rev}"
    i = selection[0] if selection else (0 if len(before)==1 else None)
    j = selection[1] if len(selection)>1 else (0 if len(after)==1 else None)
    if i is None:
        text += "\nКого заменили?"
        buttons = [[(r["name"], f"{prefix}|old|{k}")] for k,r in enumerate(before)]
    elif j is None:
        text += f"\nВместо {before[i]['name']} кто вышел?"
        buttons = [[(r["name"], f"{prefix}|new|{i}|{k}")] for k,r in enumerate(after)]
    else:
        text += f"\nБыл: {before[i]['name']}\nВместо него: {after[j]['name']}"
        buttons = [[("🤝 Согласовано",f"{prefix}|agreed|{i}|{j}"),("❌ Не вышел",f"{prefix}|absent|{i}|{j}")]]
    if selection:
        buttons.append([("‹ Выбрать заново",prefix+"|reset")])
    options = dict(text=text,reply_markup=panel(buttons))
    if prior:
        if not edit:
            return
        try:
            await context.bot.edit_message_text(chat_id=int(owner),message_id=prior[0],**options)
            return
        except BadRequest as exc:
            if "not modified" in str(exc).lower(): return
            if "not found" not in str(exc).lower(): raise
    sent = await context.bot.send_message(chat_id=int(owner),**options)
    with sqlite3.connect(DB_PATH) as db:
        db.execute("INSERT OR REPLACE INTO replacement_prompt VALUES(?,?)",(owner,sent.message_id))


async def decide_replacement(update, context, parts):
    q = update.callback_query
    uid = str(q.from_user.id)
    if q.message.chat.type != "private" or uid not in SCHEDULE_ADMIN_IDS:
        await q.answer("Доступно диспетчеру в личке.",show_alert=True)
        return
    await q.answer()
    async with REPLACEMENT_LOCK:
        with sqlite3.connect(DB_PATH) as db:
            prior = db.execute("SELECT message FROM replacement_prompt WHERE owner=?", (uid,)).fetchone()
            if prior != (q.message.message_id,): return
            bid, revision, action = int(parts[1]), int(parts[2]), parts[3]
            batch = db.execute("SELECT day,slot,before_list,after_list FROM replacements WHERE id=? AND revision=?", (bid, revision)).fetchone()
            if batch:
                day, slot, left, right = batch
                before, after = json.loads(left), json.loads(right)
                indexes = tuple(map(int,parts[4:]))
                if action in ("old","new","reset"):
                    await replacement_screen(context,uid,edit=True,selection=indexes)
                    return
                if action not in ("absent","agreed") or len(indexes)!=2: return
                old, new = before.pop(indexes[0]), after.pop(indexes[1])
                db.execute("INSERT INTO replacement_history VALUES(?,?,?,?,?,?,?)",
                           (bid,day,slot,json.dumps(old),json.dumps(new),action,uid))
                if before and after:
                    db.execute("UPDATE replacements SET before_list=?,after_list=?,revision=revision+1 WHERE id=?",
                               (json.dumps(before),json.dumps(after),bid))
                else:
                    db.execute("DELETE FROM replacements WHERE id=?", (bid,))
        if batch and action == "absent":
            try:
                pages = await asyncio.to_thread(generate_schedule,datetime.strptime(day,"%d.%m.%Y").date(),update_state=False)
                if not await refresh_published_schedule(context, MAIN_CHAT_ID, day, pages):
                    raise RuntimeError("Обновление не подтверждено")
            except Exception:
                logging.exception("Не обновлена публикация после замены")
                await q.message.reply_text("Невыход записан. Нажми «Обновить» в основном расписании.")
        await replacement_screen(context,uid,edit=True)


HOME_LOADS = {}


async def warm_home(day, date):
    pages = await asyncio.to_thread(generate_schedule,date,update_state=False)
    with sqlite3.connect(DB_PATH) as db:
        db.execute("INSERT OR IGNORE INTO home_roster VALUES(?,?)",(day,json.dumps(pages.roster)))


async def clear_home_marker(update, context):
    context.user_data.pop("home_marker",None)


async def finish_home_load(update, context, uid, day, date, marker):
    try:
        job = HOME_LOADS.get(day)
        if job is None or job.done():
            job = HOME_LOADS[day] = asyncio.create_task(warm_home(day,date))
        await job
        if context.user_data.get("home_marker") is marker and get_active_date()[2] == day:
            await private_home(update,context,uid)
    except Exception:
        logging.exception("Не удалось загрузить назначения для меню")



def early_shift_rows(data, day):
    stages = {str(st.get("id")): st.get("name") or "Без этапа" for st in data.get("stages", [])}
    rows = set()
    for shift in usable_personnel(data):
        user = shift.get("user")
        if not user:
            continue
        stage = stages.get(str(shift.get("stage_id")), "Без этапа")
        if "итого" in norm(stage):
            continue
        try:
            start = datetime.fromisoformat(str(shift.get("start")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if start.tzinfo:
            start = start.astimezone(MSK_TZ)
        if start.date() == day and 1 <= start.hour * 60 + start.minute < 420:
            rows.add((start.strftime("%H:%M"), stage, format_name(user), shift.get("position") or "Без должности"))
    return sorted(rows)


def append_early_shifts(pages, projects, day, limit):
    heading = (f"🌙 <b>Ранние смены · {day:%d.%m.%Y}, {WEEKDAYS_RU[day.weekday()][0].lower()}</b>\n"
               "Для ознакомления. Подтверждать сейчас не нужно.")
    for p in sorted(projects, key=lambda p: (p["early"][0][0], p["name"], p["pid"])):
        title = f'{project_icon(p["pid"], html.unescape(p["name"]))} <b><a href="{p["url"]}">{p["name"]}</a></b>'
        lines = [f"{title} · ID {p['pid']}", p["venue_text"]]
        previous = None
        for clock, stage, person, role in p["early"]:
            if (clock, stage) != previous:
                lines.append(f"<b>{clock}</b> · {html.escape(stage)}")
                previous = clock, stage
            lines.append(f"  └ {person} — {html.escape(role)}")
        block = "<blockquote>" + "\n".join(lines) + "</blockquote>"
        append_schedule_block(pages, (heading + "\n\n" if heading else "") + block, limit)
        heading = ""


def process_project(project, tmr_date, confirmed_ids, refused_ids, preview_only=False):
    pid = project.get('id')
    if not pid: return {}
    data = get_golova_data(f"projects/{pid}").get('data', {})
    if not isinstance(data, dict) or "personnel" not in data:
        raise RuntimeError(f"Нет данных о персонале проекта {pid}")
    raw_p_name = data.get('name') or project.get('name') or f"Проект #{pid}"
    p_name = html.escape(raw_p_name)
    city = extract_city(data.get('venue'))
    p_url = f"https://pulsarpro.golova.io/zayavka/edit/id/{pid}#main_tab_5"

    date_str = target_date_local = None
    date_str = tmr_date.strftime("%d.%m.%Y")

    venue = data.get('venue')
    venue_address = (venue.get('address') or '').strip() if venue else ''
    if venue_address:
        enc = urllib.parse.quote(venue_address, safe='')
        venue_text = f'📍 <b>Площадка:</b> <a href="https://yandex.ru/maps/?text={enc}">{html.escape(venue_address)}</a>\n'
    else:
        venue_text = "📍 <b>Площадка:</b> Локация засекречена. Ищем бригадира — он знает всё! 🕵️‍♂️\n"

    early_venue = venue_text.rstrip() if venue_address else "📍 <b>Площадка:</b> адрес не указан"
    early = early_shift_rows(data, tmr_date + timedelta(days=1))
    if preview_only:
        return {"early": early, "venue_text": early_venue, "pid": pid, "url": p_url, "name": p_name, "t": ""}

    stages_dict = {s['id']: s.get('name', 'Без названия') for s in data.get('stages', []) if s.get('id')}
    stages_end = {}
    ignored_stage_ids = set()

    for s in data.get('stages', []):
        sid, name, e_str = s.get('id'), s.get('name', ''), s.get('end')
        if sid:
            if "итого" in name.lower():
                ignored_stage_ids.add(sid)
            if e_str:
                try: stages_end[sid] = datetime.strptime(e_str, "%Y-%m-%d %H:%M:%S")
                except: pass

    res_t = ""
    expected_users = {}
    project_vacancies = {}

    target_date = tmr_date
    stages_content = {}
    def get_stage_block(stage_id):
        s_name = stages_dict.get(stage_id, "Без этапа" if not stage_id else f"Этап #{stage_id}")
        if s_name not in stages_content:
            stages_content[s_name] = {"tasks": "", "shifts": {}, "vacancies": {}, "stage_times": []}
        return stages_content[s_name]

    def add_stage_time(block, dt):
        if dt is None: return
        t_str = dt.strftime('%H:%M')
        if t_str not in block["stage_times"]: block["stage_times"].append(t_str)

    for task in data.get('tasks', []):
        if task.get('stage_id') in ignored_stage_ids: continue
        t_s, t_e = task.get('start'), task.get('end')
        if not t_s: continue
        try:
            try: sdt = datetime.strptime(t_s, "%Y-%m-%d %H:%M:%S")
            except: sdt = datetime.strptime(t_s[:10], "%Y-%m-%d")
            sd = sdt.date()
            ed = datetime.strptime(t_e[:10], "%Y-%m-%d").date() if t_e else sd
            if sd <= target_date <= ed:
                block = get_stage_block(task.get('stage_id'))
                tl = html.escape(task.get('timeline') or '')
                t_name = html.escape(task.get('task') or 'Задача')
                s_lower = stages_dict.get(task.get('stage_id'), "").lower()
                if "погрузка" in s_lower or "выгрузка" in s_lower or "разгрузка" in s_lower:
                    add_stage_time(block, sdt)
                block["tasks"] += f"▪ {t_name}" + (f" ({tl})\n" if tl else "\n")
        except: pass

    roster_rows = []
    with sqlite3.connect(DB_PATH) as db:
        history = db.execute("SELECT slot,displaced,substitute FROM replacement_history WHERE day=? AND reason='absent' AND json_extract(displaced,'$.pid')=? ORDER BY rowid",
                             (date_str,str(pid))).fetchall()
    absences = {}
    for slot, old, new in history:
        absences.setdefault((slot,json.loads(new)["id"]),{})[json.loads(old)["id"]] = json.loads(old)["name"]
    for shift in usable_personnel(data):
        if shift.get('stage_id') in ignored_stage_ids: continue
        s_str = shift.get('start')
        if not s_str: continue
        try:
            sd = datetime.strptime(s_str, "%Y-%m-%d %H:%M:%S")
            if sd.date() != target_date: continue
            stage_id = shift.get('stage_id')
            block = get_stage_block(stage_id)
            user, pos = shift.get('user'), (shift.get('position') or '').strip()

            u_id = user.get('id') if user else None
            actual_tg_id = TELEGRAM_MAPPING.get(int(u_id), (None, None))[0] if u_id is not None else None
            if not actual_tg_id and user: actual_tg_id = user.get('telegram_id')

            tg_key_now = str(actual_tg_id).strip() if actual_tg_id else None
            row = None
            if user and (u_id or actual_tg_id):
                row = dict(pid=str(pid), project=raw_p_name, stage=str(stage_id or ""), label=stages_dict.get(stage_id) or "Без этапа",
                           time=sd.isoformat(), role=pos, id=str(u_id or actual_tg_id), tg=tg_key_now or "", name=staff_short_name(user))
                roster_rows.append(row)
            if tg_key_now and tg_key_now in refused_ids and tg_key_now not in confirmed_ids and target_date == tmr_date:
                user = None

            if not user:
                block["vacancies"][pos] = block["vacancies"].get(pos, 0) + 1
                if target_date == tmr_date: project_vacancies[pos] = project_vacancies.get(pos, 0) + 1
                continue

            s_name = stages_dict.get(stage_id, "")
            s_lower = s_name.lower()
            if "погрузка" in s_lower or "выгрузка" in s_lower or "разгрузка" in s_lower:
                add_stage_time(block, sd)

            full_name = user.get('full_name') or ''
            is_merc_name = "наемник" in full_name.lower()
            check_mark = "✅ " if is_merc_name or (actual_tg_id and str(actual_tg_id).strip() in confirmed_ids and target_date == tmr_date) else ""

            shift_key = (u_id, pos, is_merc_name)
            if shift_key not in block["shifts"]:
                block["shifts"][shift_key] = {"name": format_name(user), "pos": pos, "is_merc": is_merc_name, "count": 0, "check": check_mark, "from_db": False}
            block["shifts"][shift_key]["count"] += 1
            if row:
                replaced = absences.get((slot_key(row),row["id"]))
                if replaced:
                    block["shifts"][shift_key].setdefault("absent",{}).update(replaced)

            if target_date == tmr_date and not is_merc_name and actual_tg_id:
                tg_key = str(actual_tg_id).strip()
                if tg_key not in expected_users:
                    expected_users[tg_key] = {"name": format_name(user), "raw_name": user.get('full_name', 'Сотрудник'), "pos": pos, "shifts": []}

                s_end = stages_end.get(stage_id)
                if s_end is None or s_end <= sd: s_end = sd + timedelta(hours=12)
                expected_users[tg_key]["shifts"].append({"pid": pid, "start": sd, "end": s_end, "stage": s_name, "pos": pos})
        except: pass

    if target_date == tmr_date:
        raw_open = {position_key(sh.get("position")) for sh in usable_personnel(data)
                    if not sh.get("user") and str(sh.get("start",""))[:10] == target_date.isoformat()
                    and sh.get("stage_id") not in ignored_stage_ids}
        def fill_slot(position):
            for content in stages_content.values():
                for pos in list(content["vacancies"]):
                    if position_key(pos) not in raw_open or position_key(pos) != position_key(position):
                        continue
                    for counts in (content["vacancies"], project_vacancies):
                        counts[pos] -= 1
                        if counts[pos] == 0:
                            del counts[pos]
                    return content
            return None

        api_names = {(position_key(shift.get("position")), norm(shift["user"].get("full_name")))
                     for shift in usable_personnel(data) if shift.get("user") and
                     str(shift.get("start", ""))[:10] == target_date.isoformat() and
                     shift.get("stage_id") not in ignored_stage_ids}
        occupied = {role for role, name in api_names}
        with sqlite3.connect(DB_PATH) as db:
            db.execute("BEGIN IMMEDIATE")
            for m_pos, m_names in db.execute("SELECT position,names FROM mercenaries WHERE project_id=? AND date=?", (pid,date_str)).fetchall():
                pending = []
                role = position_key(m_pos)
                for name in (n.strip() for n in m_names.split(",") if n.strip()):
                    matched = (role, norm(name)) in api_names
                    content = None if matched else fill_slot(m_pos)
                    if matched or (content is None and role in occupied and role not in raw_open):
                        db.execute("INSERT INTO absorbed_mercs VALUES(?,?,?,?,CURRENT_TIMESTAMP)", (pid,date_str,m_pos,name))
                        logging.info("Поглощено Головой: проект %s дата %s позиция %s наёмник %s",pid,date_str,m_pos,name)
                        continue
                    pending.append(name)
                    if content:
                        key = (name,m_pos,True)
                        entry = content["shifts"].setdefault(key, {"name":html.escape(name),"pos":m_pos,"is_merc":True,
                                                                  "count":0,"check":"✅ ","from_db":False})
                        entry["count"] += 1
                if len(pending) != len([n for n in m_names.split(",") if n.strip()]):
                    db.execute("UPDATE mercenaries SET names=? WHERE project_id=? AND date=? AND position=?",
                               (", ".join(pending),pid,date_str,m_pos))
            rows = db.execute("SELECT position,user_name,tg_id FROM vacancy_responses WHERE project_id=? AND date=? AND response='yes'", (pid,date_str)).fetchall()
            for pos,name,uid in rows:
                role = position_key(pos)
                matched = (role,norm(name)) in api_names or any(position_key(sh["pos"]) == role for sh in expected_users.get(str(uid),{}).get("shifts",[]))
                content = None if matched else fill_slot(pos)
                if matched or (content is None and role in occupied and role not in raw_open):
                    db.execute("UPDATE vacancy_responses SET response='replaced_by_api' WHERE project_id=? AND date=? AND position=? AND tg_id=?", (pid,date_str,pos,uid))
                    logging.info("Отклик поглощён Головой: %s %s %s %s",pid,date_str,pos,uid)
                elif content:
                    expected_users.setdefault(str(uid), {"name":html.escape(name),"raw_name":name,"pos":pos,"shifts":[]})
                    content["shifts"][(uid,pos,False)] = {"name":html.escape(name),"pos":pos,"is_merc":False,
                                                         "count":1,"check":"✅ ","from_db":True}

    day_text = ""
    for stage_name, content in sorted(stages_content.items(), key=lambda item: schedule_stage_order(item[0])):
        stage_text = ""

        if stage_name == "Доп. персонал":
            stage_text += "⚠️ <b>Внимание: в Голове нет вакансий для этих людей!</b>\n"

        if content["tasks"]: stage_text += content["tasks"]

        lines = []
        for _, s_data in content["shifts"].items():
            cnt_s = f" — <b>{s_data['count']} см.</b>" if s_data['count'] > 1 else ""
            merc_s = " (Наемный)" if s_data['is_merc'] else ""

            add_note = " <b>⚠️ (ДОБАВИТЬ СМЕНУ В ГОЛОВУ!)</b>" if s_data.get('from_db') else ""

            is_brig = "бригадир" in s_data['pos'].lower() or "шеф" in s_data['pos'].lower()
            shown_name = f"<u>{s_data['name']}</u>" if is_brig else s_data['name']
            mark = s_data["check"] + get_icon(s_data["pos"])
            if s_data.get("absent"):
                for old_name in s_data["absent"].values():
                    lines.append(f"<s>{html.escape(old_name)} — {html.escape(s_data['pos'])}</s> · не вышел")
                mark = "✅ " + get_icon(s_data["pos"])
                add_note += " · вышел на замену"
            lines.append(f"{mark} <b>{shown_name}</b> — {html.escape(s_data['pos'])}{merc_s}{cnt_s}{add_note}")

        if lines:
            for i, line in enumerate(lines):
                connector = "┗ " if i == len(lines) - 1 else "┣ "
                stage_text += f"  {connector}{line}\n"

        short = "Погрузка" if norm(stage_name) == "погрузка на складе в проекте" else stage_name
        header = f"📌 <b>{html.escape(short)}</b>"
        if content.get("stage_times"):
            header += f" — ⏰ {', '.join(sorted(content['stage_times']))}"

        if stage_text: day_text += f"{header}\n{stage_text}\n"

    vac_text = ""
    for v_pos, v_count in project_vacancies.items():
        vac_text += f"🚨 <b>ТРЕБУЕТСЯ:</b> {html.escape(v_pos)} — {v_count} чел.\n"

    has_shifts_tmr = any(c["shifts"] for c in stages_content.values())
    total_vacs_tmr = sum(project_vacancies.values())

    # Аннотации админа к этому проекту
    ann_conn = sqlite3.connect(DB_PATH)
    ann_c = ann_conn.cursor()
    ann_c.execute("SELECT text FROM annotations WHERE date=? AND project_id=?", (date_str, pid))
    pid_anns = [r[0] for r in ann_c.fetchall()]
    ann_conn.close()
    ann_text = "".join(f"❗️ <b>ПРАВКА АДМИНА:</b> {html.escape(a)}\n" for a in pid_anns)

    if day_text or vac_text:
        title_prefix = "❗️ " if pid_anns else ""
        res_t += f'{title_prefix}{project_icon(pid, raw_p_name)} <a href="{p_url}"><b><u>{p_name}</u></b></a> (ID: {pid})\n{venue_text}{day_text}{ann_text}\n'
    elif has_shifts_tmr and total_vacs_tmr == 0:
        res_t += f'{title_prefix if pid_anns else ""}{project_icon(pid, raw_p_name)} <a href="{p_url}"><b><u>{p_name}</u></b></a> (ID: {pid})\n{venue_text}📌 <b>Информация о персонале скрыта</b>\n{ann_text}\n'

    confirmed_in_project = [uid for uid in expected_users if uid in confirmed_ids]
    is_closed = has_shifts_tmr and total_vacs_tmr == 0 and len(confirmed_in_project) == len(expected_users)

    return {"early": early, "venue_text": early_venue, "roster": roster_rows, "staffed_day": bool(has_shifts_tmr or total_vacs_tmr), "vac_text":vac_text, "people":len({entry["name"] for stage in stages_content.values() for entry in stage["shifts"].values()}),
            "hired":len({entry["name"] for stage in stages_content.values() for entry in stage["shifts"].values() if entry["is_merc"] or entry.get("from_db")}), "t": res_t, "city": city, "name": p_name, "url": p_url, "pid": pid, "expected": expected_users, "vacancies": project_vacancies, "is_closed": is_closed}

def generate_schedule(target_date, *, update_state=True, snapshot=None):
    global PROJECT_EXPECTED, PROJECT_NAMES, PROJECT_VACANCIES, PROJECT_IS_CLOSED, VACANCIES_SENT
    local_expected, local_names, local_vacancies, local_closed = {}, {}, {}, {}

    today = datetime.now(MSK_TZ).date()
    date_str = target_date.strftime("%d.%m.%Y").strip()

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    def users_by_project(table):
        rows = c.execute(f"SELECT project_id, tg_id FROM {table} WHERE date=?", (date_str,))
        groups = {}
        for project_id, tg_id in rows:
            groups.setdefault(str(project_id), set()).add(str(tg_id).strip())
        return groups

    confirmed_ids = users_by_project("confirmations")
    refused_ids = users_by_project("refusals")
    c.execute("SELECT text FROM annotations WHERE date=? AND project_id IS NULL", (date_str,))
    general_anns = [r[0] for r in c.fetchall()]
    conn.close()

    all_p, page = [], 1
    while page <= 100:
        payload = get_golova_data("projects", params={"page": page})
        if not isinstance(payload.get("data"), list):
            raise RuntimeError("Голова не вернула список проектов. Повторите позже.")
        resp = payload["data"]
        if not resp: break
        all_p.extend(resp); page += 1

    following = target_date + timedelta(days=1)
    filtered = []
    for project in all_p:
        try:
            start = datetime.fromisoformat(project["start_date_time"][:10]).date()
            end = datetime.fromisoformat(project["end_date_time"][:10]).date()
        except (KeyError, TypeError, ValueError):
            filtered.append((project, False))
            continue
        if start <= following and end >= target_date:
            filtered.append((project, start > target_date))

    results, early_projects = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(process_project, p, target_date, confirmed_ids.get(str(p.get("id")), set()),
                                   refused_ids.get(str(p.get("id")), set()), only): p for p, only in filtered}
        for f in concurrent.futures.as_completed(futures):
            try:
                res = f.result()
                if res and res["early"]:
                    early_projects.append(res)
                if res and res["t"]:
                    results.append(res)
                    local_expected[res["pid"]] = res["expected"]
                    local_names[res["pid"]] = res["name"]
                    local_closed[res["pid"]] = res["is_closed"]
                    if res["vacancies"]: local_vacancies[res["pid"]] = res["vacancies"]
            except Exception:
                logging.exception("Ошибка обработки проекта %s", futures[f].get("id"))
                raise

    if snapshot is not None:
        snapshot.update(expected=local_expected, names=local_names, vacancies=local_vacancies)
    if update_state:
        PROJECT_EXPECTED, PROJECT_NAMES, PROJECT_VACANCIES, PROJECT_IS_CLOSED = local_expected, local_names, local_vacancies, local_closed
    if not results and not early_projects: return PublishedSchedule(["На эти дни смен нет."], [])

    if target_date == today: title_t = f"📅 <b>Расписание на СЕГОДНЯ ({date_str}, {WEEKDAYS_RU[target_date.weekday()][0].lower()})</b>"
    elif target_date == today + timedelta(days=1): title_t = f"📅 <b>Расписание на ЗАВТРА ({date_str}, {WEEKDAYS_RU[target_date.weekday()][0].lower()})</b>"
    else: title_t = f"📅 <b>Расписание на {date_str}, {WEEKDAYS_RU[target_date.weekday()][0].lower()}</b>"

    relevant = [p for p in results if p["staffed_day"] or "Информация о персонале скрыта" in p["t"]]
    if relevant and all(p["is_closed"] and "Информация о персонале скрыта" not in p["t"] for p in relevant):
        title_t = "✅ " + title_t
    msg_t = title_t + "\n\n"
    for a in general_anns:
        msg_t += f"❗️ <b>ПРАВКА АДМИНА:</b> {html.escape(a)}\n"
    if general_anns:
        msg_t += "\n"

    limit = 3900
    pages = split_text_safely(msg_t.rstrip(), limit)
    previous_city = None
    for project in sorted(results, key=lambda item: (item["city"], item["pid"])):
        city = project["city"]
        if city != previous_city:
            weather = get_weather(city, 1 if target_date in (today, today + timedelta(days=1)) else 2)
            if weather:
                append_schedule_block(pages, f"📍 <b>{html.escape(city)}</b>\n{weather}\n━━━━━━━━━━━━━━━━━━━━", limit)
            previous_city = city
        body = project["t"].strip()
        footer = project["vac_text"].strip()
        if project["is_closed"]:
            body = "✅ " + body
        if footer:
            body += "\n\n" + footer
        block = f"<blockquote>{body}</blockquote>"
        if schedule_length(block) <= limit:
            append_schedule_block(pages, block, limit)
            continue

        name = html.unescape(project["name"])
        label = html.escape(name if len(name) <= 180 else name[:179] + "…")
        continuation = (f'{project_icon(project["pid"], name)} <b><a href="{project["url"]}">{label}</a></b> · № {project["pid"]}'
                        ' · <i>продолжение</i>\n')
        section = ""
        for line in body.splitlines(keepends=True):
            if section and schedule_length(section + line) > limit:
                append_schedule_block(pages, f"<blockquote>{section.rstrip()}</blockquote>", limit)
                section = continuation
            if schedule_length(section + line) > limit:
                for index, fragment in enumerate(split_text_safely(line, limit - schedule_length(continuation))):
                    if index:
                        append_schedule_block(pages, f"<blockquote>{section.rstrip()}</blockquote>", limit)
                        section = continuation
                    section += fragment
            else:
                section += line
        if section.strip():
            append_schedule_block(pages, f"<blockquote>{section.rstrip()}</blockquote>", limit)
    document = PublishedSchedule(pages, [row for project in results for row in project["roster"]])
    document.day_project_ids = {str(project["pid"]) for project in results}
    if not results:
        append_schedule_block(document, "На этот день смен нет.", limit)
    append_early_shifts(document, early_projects, following, limit)
    return document


def schedule_length(markup):
    visible = html.unescape(re.sub(r"<[^>]+>", "", markup))
    return len(visible.encode("utf-16-le")) // 2


def append_schedule_block(pages, block, limit):
    candidate = pages[-1] + "\n\n" + block
    if schedule_length(candidate) <= limit:
        pages[-1] = candidate
    else:
        pages.extend(split_text_safely(block, limit))


# ================= /TIME =================
def schedule_keyboard(date_str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ ПОДТВЕРДИТЬ СМЕНЫ", callback_data=f"confirm|{date_str}"),
         InlineKeyboardButton("❌ НЕ СМОГУ", callback_data=f"cannot|{date_str}")],
        [InlineKeyboardButton("📋 Мой план", callback_data="my_plan")],
        [InlineKeyboardButton("➕ Добавить наемника", callback_data=f"add_merc|{date_str}")],
        [InlineKeyboardButton("🔄 Обновить", callback_data=f"refresh|{date_str}")],
    ])


class ScheduleDeliveryUnknown(RuntimeError):
    """Telegram may have accepted the part without returning its message ID."""


def telegram_connect_timeout(error):
    while error is not None:
        if isinstance(error, httpx.ConnectTimeout):
            return True
        error = error.__cause__
    return False


async def schedule_request(method, **kwargs):
    for attempt in range(1, 4):
        try:
            return await method(connect_timeout=10, read_timeout=45, **kwargs)
        except NetworkError as exc:
            if not telegram_connect_timeout(exc) or attempt == 3:
                raise
            logging.warning("Расписание: таймаут соединения с Telegram, повтор %d/2", attempt)
            await asyncio.sleep(attempt)


async def update_schedule_pin(bot, db, chat_id, first_id):
    previous = {r[0] for r in db.execute("SELECT message_id FROM schedule_pins WHERE chat_id=?", (chat_id,))}
    try:
        if first_id not in previous:
            await bot.pin_chat_message(chat_id, first_id, disable_notification=True)
            db.execute("INSERT OR IGNORE INTO schedule_pins VALUES(?,?)", (chat_id, first_id))
            db.commit()
        for old in previous - {first_id}:
            try:
                await bot.unpin_chat_message(chat_id, old)
            except BadRequest as exc:
                if "not pinned" not in str(exc).lower() and "not found" not in str(exc).lower():
                    raise
            db.execute("DELETE FROM schedule_pins WHERE chat_id=? AND message_id=?", (chat_id, old))
            db.commit()
    except Exception:
        logging.exception("Расписание опубликовано, но не удалось обновить закреп")


async def sync_schedule(bot, chat_id, date_str, texts, *, publish=False, private=False):
    if not chat_id:
        return False
    chat_id = int(chat_id)
    if private:
        for index, text in enumerate(texts, 1):
            try:
                await schedule_request(bot.send_message, chat_id=chat_id, text=text, parse_mode="HTML", disable_web_page_preview=True)
            except NetworkError as exc:
                raise ScheduleDeliveryUnknown(
                    f"Доставка части {index}/{len(texts)} не подтверждена. "
                    f"Проверь сообщения: Telegram мог принять эту часть. "
                    f"Успешно подтверждены предыдущие части: {index - 1}."
                ) from exc
        logging.info("Личное расписание: отправлено %d частей", len(texts))
        return True
    async with SCHEDULE_PUBLISH_LOCK:
        with sqlite3.connect(DB_PATH) as conn:
            parts = dict(conn.execute(
                "SELECT part, message_id FROM schedule_messages WHERE chat_id=? AND date=?",
                (chat_id, date_str),
            ).fetchall())
            if not parts and not publish:
                logging.warning("Расписание для чата %s на %s ещё не зарегистрировано", chat_id, date_str)
                return False

            for part, text in enumerate(texts):
                options = dict(text=text, parse_mode="HTML", disable_web_page_preview=True,
                               reply_markup=schedule_keyboard(date_str) if part == 0 else None)
                message_id = parts.get(part)

                if message_id is not None:
                    try:
                        await schedule_request(bot.edit_message_text, chat_id=chat_id, message_id=message_id, **options)
                    except BadRequest as exc:
                        error = str(exc).lower()
                        if "message is not modified" in error:
                            continue
                        if "message to edit not found" not in error:
                            logging.exception("Чат %s, дата %s, часть %s/%s", chat_id, date_str, part + 1, len(texts))
                            raise
                    else:
                        continue

                try:
                    message = await schedule_request(bot.send_message, chat_id=chat_id, **options)
                except NetworkError as exc:
                    raise ScheduleDeliveryUnknown(
                        f"Доставка части {part + 1}/{len(texts)} не подтверждена. "
                        "Проверь чат: Telegram мог принять сообщение, но его ID не получен. "
                        "Эта часть пока не зарегистрирована для обновления. "
                        "Повторная публикация может создать дубль."
                    ) from exc
                conn.execute(
                    "INSERT OR REPLACE INTO schedule_messages (chat_id, date, part, message_id) VALUES (?, ?, ?, ?)",
                    (chat_id, date_str, part, message.message_id),
                )
                conn.commit()

            for part in sorted(parts, reverse=True):
                if part < len(texts):
                    break
                try:
                    await schedule_request(bot.delete_message, chat_id=chat_id, message_id=parts[part])
                except BadRequest as exc:
                    error = str(exc).lower()
                    if "message can't be deleted" in error:
                        try:
                            await schedule_request(bot.edit_message_text, chat_id=chat_id, message_id=parts[part],
                                                        text=f"Расписание на {date_str} обновлено в первой части.")
                        except BadRequest as edit_exc:
                            if "message is not modified" not in str(edit_exc).lower():
                                raise
                    elif "message to delete not found" not in error:
                        raise
                conn.execute("DELETE FROM schedule_messages WHERE chat_id=? AND date=? AND part=?",
                             (chat_id, date_str, part))
                conn.commit()
            stored = conn.execute("SELECT part FROM schedule_messages WHERE chat_id=? AND date=? ORDER BY part",
                                  (chat_id, date_str)).fetchall()
            if stored != [(i,) for i in range(len(texts))]:
                raise RuntimeError(f"Чат {chat_id}: зарегистрированы части {stored}, ожидалось {len(texts)}")
            if chat_id == int(MAIN_CHAT_ID or 0):
                first_id = conn.execute("SELECT message_id FROM schedule_messages WHERE chat_id=? AND date=? AND part=0",
                                        (chat_id, date_str)).fetchone()[0]
                ids = {pid for text in texts for pid in re.findall(r'href="https://pulsarpro\.golova\.io/zayavka/edit/id/(\d+)#main_tab_5"', text)}
                ids = getattr(texts, "day_project_ids", ids)
                conn.execute("INSERT OR REPLACE INTO fix_publications VALUES(?,?,?)",
                             (chat_id, first_id, " ".join(sorted(ids))))
                conn.commit()
            if chat_id == int(MAIN_CHAT_ID or 0) and isinstance(texts, PublishedSchedule):
                record_publication(conn, date_str, texts.roster)
            if publish and chat_id == int(MAIN_CHAT_ID or 0):
                await update_schedule_pin(bot, conn, chat_id, first_id)
            logging.info("Расписание %s, чат %s: опубликовано и зарегистрировано %d/%d частей",
                         date_str, chat_id, len(stored), len(texts))
    return True


async def refresh_published_schedule(context, chat_id, date_str, texts, *, callback_message=None,
                                     selection_menu=False):
    try:
        updated = await sync_schedule(context.bot, chat_id, date_str, texts)
    except Exception:
        logging.exception("Ошибка обновления расписания в чате %s на %s", chat_id, date_str)
        updated = False

    if selection_menu and callback_message:
        try:
            await retire_message(context.bot, callback_message.chat_id, callback_message.message_id)
        except Exception as e:
            logging.warning(f"Не удалось удалить меню (callback_message): {e}")

    return updated


def generate_time_message(pid, time_str, date_str):
    project_name = PROJECT_NAMES.get(pid, f"Проект #{pid}")
    expected_users = PROJECT_EXPECTED.get(pid, {})
    if not expected_users: return "⚠️ На этот проект еще никто не назначен (или расписание не собиралось)."
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT tg_id FROM time_acknowledgements WHERE project_id=? AND date=? AND time_str=?", (pid, date_str, time_str))
    acked_ids = {row[0] for row in c.fetchall()}; conn.close()
    text = f"🕒 <b>Сбор на завтра в {time_str}</b>\n📁 Проект: <b>{project_name}</b> (ID: {pid})\n\n<b>Статус ознакомления:</b>\n"
    all_ok = True
    for tg_id, info in expected_users.items():
        if tg_id in acked_ids: text += f"✅ {info['name']}\n"
        else: text += f"⏳ {info['name']}\n"; all_ok = False
    return text + ("\n🟢 <b>Все в курсе! Можно выезжать.</b>" if all_ok and expected_users else "\n⏳ Ожидаем подтверждения остальных...")

async def time_cmd(update, context):
    user_id = str(update.effective_user.id).strip()
    is_brigadier = any(user_id in expected and ("бригадир" in expected[user_id]['pos'].lower() or "шеф" in expected[user_id]['pos'].lower()) for expected in PROJECT_EXPECTED.values())

    if not (user_id in ADMIN_IDS or user_id in TIME_ALLOWED_IDS or is_brigadier):
        await update.message.reply_text("⛔ Только бригадир, шеф монтажа или админ могут назначать время сбора."); return

    if not context.args and update.effective_chat.type=="private":
        await update.message.reply_text("Выбери дату сбора.",reply_markup=date_panel("time"))
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Формат: `/time [ID проекта] [Время]`\nПример: `/time 1131 08:00`", parse_mode="Markdown"); return
    try: pid, time_str = int(context.args[0].strip()), context.args[1].strip()
    except ValueError:
        await update.message.reply_text("⚠️ ID проекта должен быть числом."); return

    now = datetime.now(MSK_TZ)
    target_date = now.date() if now.hour < 16 else now.date() + timedelta(days=1)
    await publish_time(update,context,pid,time_str,target_date)

async def publish_time(update,context,pid,time_str,target_date):
    date_str = target_date.strftime("%d.%m.%Y")

    text = generate_time_message(pid, time_str, date_str).replace("Сбор на завтра",f"Сбор {date_str}")
    if "не назначен" in text: await update.effective_message.reply_text("⚠️ В этом проекте нет людей на завтра."); return
    keyboard = [[InlineKeyboardButton("✅ Я В КУРСЕ", callback_data=f"ack_time|{pid}|{time_str}|{date_str}")]]
    try:
        sent = await context.bot.send_message(chat_id=MAIN_CHAT_ID, text=text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(keyboard))
        track_message("time", sent, f"time:{pid}:{date_str}:{time_str}")
        await update.effective_message.reply_text("✅ Сообщение о сборе отправлено в общий чат!")
    except Exception as e: await update.effective_message.reply_text(f"Ошибка: {e}")

async def handle_ack_time(update, context):
    query = update.callback_query
    user_id = str(query.from_user.id).strip()
    parts = query.data.split("|")
    pid, time_str, date_str = int(parts[1]), parts[2], parts[3]
    if is_past_date(date_str):
        await query.answer("❌ Это архивное расписание. Действия недоступны.", show_alert=True); return
    if user_id not in PROJECT_EXPECTED.get(pid, {}): await query.answer("❌ Вас нет в списке участников этого проекта.", show_alert=True); return
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute("INSERT OR REPLACE INTO time_acknowledgements (project_id, tg_id, date, time_str) VALUES (?, ?, ?, ?)", (pid, user_id, date_str, time_str))
        conn.commit(); is_new = True
    except sqlite3.IntegrityError: is_new = False
    conn.close()
    if is_new:
        await query.answer("✅ Ознакомление принято!", show_alert=False)
        status = generate_time_message(pid, time_str, date_str)
        if "🟢 <b>Все в курсе!" in status:
            track_message("time", query.message, f"time:{pid}:{date_str}:{time_str}")
            await cleanup_personal(context, f"time:{pid}:{date_str}:{time_str}")
            return
        try: await query.message.edit_text(text=status, parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Я В КУРСЕ", callback_data=query.data)]]))
        except: pass
        try: await context.bot.send_message(chat_id=user_id, text=f"✅ Вы подтвердили, что в курсе времени сбора на {time_str}.")
        except: pass
    else: await query.answer("Вы уже подтвердили время ранее.", show_alert=True)

# ================= /UNDO и /FORCE_ACCEPT =================
async def undo_cmd(update, context):
    if update.effective_chat.type != "private":
        await update.message.reply_text("⚠️ Команда /undo работает только в личке у бота.")
        return
    user_id = str(update.effective_user.id).strip()

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT id, project_id, date FROM refusals WHERE tg_id=? ORDER BY id DESC", (user_id,))
    rows = c.fetchall()

    target = None
    for r_id, r_pid, r_date in rows:
        if not is_past_date(r_date):
            target = (r_id, r_pid, r_date)
            break

    if not target:
        conn.close()
        await update.message.reply_text("✅ Активных отказов нет — отменять нечего.")
        return

    r_id, pid, date_str = target
    c.execute("DELETE FROM refusals WHERE id=?", (r_id,))
    conn.commit(); conn.close()

    p_name = PROJECT_NAMES.get(pid, f"Проект #{pid}")
    logging.info(f"/undo: {user_id} отменил отказ по проекту {pid} на {date_str}")
    await update.message.reply_text(
        f"↩️ <b>Отказ отменен.</b>\n📁 Проект: <b>{p_name}</b> (ID: {pid})\n📅 Дата: {date_str}\n\nНажми кнопку, чтобы подтвердить смену:",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ ПОДТВЕРДИТЬ СМЕНЫ", callback_data=f"confirm|{date_str}")]])
    )

async def force_accept_cmd(update, context):
    user_id = str(update.effective_user.id).strip()
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("⛔ Только админ может возвращать сотрудников на смену.")
        return

    if len(context.args) < 2:
        await update.message.reply_text("⚠️ Формат: `/force_accept <tg_id> <ID проекта> [дата дд.мм.гггг]`\nПример: `/force_accept 123456789 1131 19.11.2026`", parse_mode="Markdown")
        return

    try:
        target_user_id = str(int(context.args[0]))
        pid = int(context.args[1])
    except ValueError:
        await update.message.reply_text("⚠️ tg_id и ID проекта должны быть числами.")
        return

    now = datetime.now(MSK_TZ)
    if len(context.args) >= 3:
        try:
            target_date = parse_period(context.args[2])
        except ValueError:
            await update.message.reply_text(DATE_HINT)
            return
    else:
        target_date = now.date() if now.hour < 16 else now.date() + timedelta(days=1)
    date_str = target_date.strftime("%d.%m.%Y")

    if is_past_date(date_str):
        await update.message.reply_text("❌ Это архивная дата, действия недоступны.")
        return

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM refusals WHERE project_id=? AND tg_id=? AND date=?", (pid, target_user_id, date_str))
    refusal_removed = c.rowcount > 0
    try:
        c.execute("INSERT INTO confirmations (project_id, tg_id, date) VALUES (?, ?, ?)", (pid, target_user_id, date_str))
        confirmed_now = True
    except sqlite3.IntegrityError:
        confirmed_now = False
    conn.commit(); conn.close()

    if not refusal_removed and not confirmed_now:
        await update.message.reply_text("ℹ️ Отказа не было, подтверждение уже стоит — менять нечего.")
        return

    texts = await asyncio.to_thread(generate_schedule, target_date)
    for p_id, is_closed in PROJECT_IS_CLOSED.items():
        if is_closed: await check_and_notify_closure(context, p_id, date_str)
    await refresh_published_schedule(context, MAIN_CHAT_ID, date_str, texts)

    p_name = PROJECT_NAMES.get(pid, f"Проект #{pid}")
    admin_msg = f"✅ Сотрудник (tg_id {target_user_id}) возвращен на смену в проекте <b>{p_name}</b> (ID: {pid}) на {date_str}.\nОтказ удален, смена подтверждена. Уведомление отправлено в личку."
    await update.message.reply_text(admin_msg, parse_mode="HTML")
    logging.info(f"/force_accept: админ {user_id} вернул {target_user_id} на проект {pid} ({date_str})")

    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text=f"👑 <b>Администратор вернул вас на смену.</b>\n📁 Проект: <b>{p_name}</b> (ID: {pid})\n📅 Дата: {date_str}\n\nСмена подтверждена за вас. Если это ошибка — свяжитесь с админом.",
            parse_mode="HTML"
        )
    except Exception as e:
        logging.warning(f"Не удалось уведомить {target_user_id} о force_accept: {e}")
        await update.message.reply_text("⚠️ Смена оформлена, но в личку сотруднику написать не удалось (он не запускал бота).")

# ================= /FIX и /UNFIX — аннотации админа =================
FIX_HELP = "Напиши в личке /fix 1175 Текст правки. Номер проекта — из последнего расписания в основном чате. Снять все его правки: /unfix 1175."


async def fix_cmd(update, context):
    await edit_annotation(update, context, remove=False)


async def unfix_cmd(update, context):
    await edit_annotation(update, context, remove=True)


async def edit_annotation(update, context, *, remove):
    uid = update.effective_user.id
    msg = update.message
    private = update.effective_chat.type == "private"

    async def receipt(text):
        try:
            await context.bot.send_message(chat_id=uid, text=text)
        except Exception:
            logging.exception("Не удалось отправить личное уведомление /fix")

    if str(uid) not in ADMIN_IDS:
        await receipt("Правки расписания доступны администраторам.")
        return
    chat = MAIN_CHAT_ID
    if not chat:
        await receipt("Основной чат не настроен.")
        return
    if not private:
        await receipt(FIX_HELP)
        return
    fields = (msg.text or "").split(maxsplit=2)
    if len(fields) != (2 if remove else 3) or not re.fullmatch(r"[1-9][0-9]{0,14}", fields[1]):
        await receipt(FIX_HELP)
        return
    pid = int(fields[1])
    note = "" if remove else fields[2].strip()
    if not remove and not 1 <= len(note) <= 300:
        await receipt("Текст правки должен содержать от 1 до 300 символов.")
        return
    with sqlite3.connect(DB_PATH) as db:
        publication = db.execute(
            "SELECT date, message_id FROM schedule_messages WHERE chat_id=? AND part=0 ORDER BY message_id DESC LIMIT 1",
            (int(chat),)).fetchone()
    if not publication:
        await receipt("В основном чате ещё нет опубликованного расписания.")
        return
    ds, message_id = publication
    target = datetime.strptime(ds, "%d.%m.%Y").date()
    with sqlite3.connect(DB_PATH) as db:
        listing = db.execute("SELECT project_ids FROM fix_publications WHERE chat_id=? AND message_id=?",
                             (int(chat), message_id)).fetchone()
    if listing is None:
        # Publications created before 11.86 only have a date and message ID in the registry.
        snapshot = {}
        try:
            await asyncio.to_thread(generate_schedule, target, update_state=False, snapshot=snapshot)
        except Exception:
            logging.exception("Не удалось проверить состав расписания для /fix")
            await receipt("Не удалось проверить состав расписания. Попробуй позже.")
            return
        known = {str(key) for key in snapshot.get("names", {})}
    else:
        known = set(listing[0].split())
    if str(pid) not in known:
        await receipt(f"В последнем расписании на {ds} нет проекта {pid}.")
        return
    with sqlite3.connect(DB_PATH) as db:
        if remove:
            deleted = db.execute("DELETE FROM annotations WHERE date=? AND project_id=?", (ds, pid)).rowcount
        else:
            saved = db.execute("INSERT INTO annotations (date,project_id,text,admin_id,created_at) VALUES (?,?,?,?,?)",
                               (ds, pid, note, str(uid), datetime.now(MSK_TZ).isoformat())).lastrowid
    if remove and not deleted:
        await receipt(f"У проекта {pid} на {ds} нет правок.")
        return

    scope = f"проект {pid}" if pid is not None else "расписание"
    try:
        snapshot = {}
        texts = await asyncio.to_thread(generate_schedule, target, update_state=False, snapshot=snapshot)
        if not remove and str(pid) not in {str(key) for key in snapshot.get("names", {})}:
            with sqlite3.connect(DB_PATH) as db:
                db.execute("DELETE FROM annotations WHERE rowid=?", (saved,))
            await receipt(f"Проекта {pid} нет в расписании на {ds}. Проверь номер проекта.")
            return
        updated = await refresh_published_schedule(context, chat, ds, texts)
    except Exception:
        logging.exception("Не удалось применить правку к публикации на %s", ds)
        updated = False
    if not updated:
        status = "Правки сняты в базе." if remove else "Правка сохранена."
        await receipt(f"{status} Обновление расписания на {ds} не подтверждено. Проверь публикацию и нажми «Обновить».")
        return
    if remove:
        return
    try:
        await context.bot.send_message(chat_id=chat, text=f"❗ Обратите внимание: обновлён проект {pid} на {ds}.")
    except Exception:
        await receipt(f"✅ Расписание обновлено на {ds} ({scope}). Доставка короткого уведомления группе не подтверждена.")
        return
    await receipt(f"✅ Правка внесена в основное расписание на {ds} ({scope}).")


# ================= ЗАЯВКИ =================
async def handle_text_request(update, context):
    if not update.message or not update.message.text: return
    text, user_id = update.message.text.strip(), str(update.effective_user.id).strip()
    if await custompoll_text(update, context):
        return
    if await task_text(update, context):
        return

    wizard_date_override=None
    w=context.user_data.get("wizard",{}) if update.effective_chat.type=="private" else {}
    if w.get("input")=="date":
        try: chosen=parse_period(text)
        except ValueError:
            await update.message.reply_text(DATE_HINT)
            return
        context.user_data.pop("wizard",None)
        await wizard_date(update,context,w["flow"],chosen)
        return
    if w.get("input")=="reason":
        await finish_unavailable(update,context,w,text)
        return
    if w.get("input")=="names":
        wizard_date_override=w["date"]
        text=f"{w['pid']} {w['role']} - {text}"
        context.user_data.pop("wizard",None)
        await asyncio.to_thread(generate_schedule,wizard_date_override)

    if context.user_data.get('admin_post'):
        context.user_data['admin_post'] = False
        m = re.match(r'^(\d+)\s+(.+)$', text, re.DOTALL)
        if m:
            try: pid = int(m.group(1))
            except ValueError: await update.message.reply_text("⚠️ Неверный ID проекта."); return
            post_text = m.group(2)
            if pid not in PROJECT_EXPECTED: await update.message.reply_text("⚠️ Проект не найден в текущем расписании."); return
            users = PROJECT_EXPECTED[pid]
            success = 0
            for uid in users:
                try:
                    await context.bot.send_message(chat_id=uid, text=f"📢 <b>Сообщение от администратора:</b>\nПроект <b>{PROJECT_NAMES.get(pid, pid)}</b>\n\n{post_text}", parse_mode="HTML")
                    success += 1
                except: pass
            await update.message.reply_text(f"✅ Отправлено {success} участникам проекта {pid}.")
        else:
            try:
                await context.bot.send_message(chat_id=MAIN_CHAT_ID, text=f"📢 <b>Сообщение от администратора:</b>\n\n{text}", parse_mode="HTML")
                await update.message.reply_text("✅ Отправлено в общую группу.")
            except Exception as e: await update.message.reply_text(f"Ошибка: {e}")
        return

    allowed = user_id in ADMIN_IDS or user_id in MERC_ALLOWED_IDS or any(user_id in exp and ("бригадир" in exp[user_id].get('pos', '').lower() or "шеф" in exp[user_id].get('pos', '').lower()) for exp in PROJECT_EXPECTED.values())
    if not allowed: return

    m_t = re.match(r'^(\d+)\s+(Транспорт|транспорт|Машина|машина)\s*-\s*(.+)$', text, re.DOTALL)
    if m_t:
        try: pid = int(m_t.group(1))
        except ValueError: return
        raw_text = m_t.group(3).strip()
        if pid not in PROJECT_NAMES: await update.message.reply_text("⚠️ Проект с таким ID не найден."); return
        if "пхд" in PROJECT_NAMES[pid].lower(): await update.message.reply_text("⚠️ На проектах ПХД транспорт отключен."); return
        now = datetime.now(MSK_TZ)
        target_date = now.date() if now.hour < 16 else now.date() + timedelta(days=1)
        date_str = target_date.strftime("%d.%m.%Y")
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("INSERT INTO transports (project_id, date, raw_text) VALUES (?, ?, ?)", (pid, date_str, raw_text))
        conn.commit(); conn.close()
        await update.message.reply_text(f"✅ Транспорт добавлен на {date_str}.")
        texts = await asyncio.to_thread(generate_schedule, target_date)
        for p_id, is_closed in PROJECT_IS_CLOSED.items():
            if is_closed: await check_and_notify_closure(context, p_id, date_str)
        await refresh_published_schedule(context, MAIN_CHAT_ID, date_str, texts)
        return

    if context.user_data.get("merc_role") and re.fullmatch(r"\d+\s+.+", text) and not re.search(r"\s[-–—]\s", text):
        pid_text, names_text = text.split(maxsplit=1)
        text = f"{pid_text} {context.user_data.pop('merc_role')} - {names_text}"
    m_m = re.match(r'^(\d+)\s+(.+?)\s+[-–—]\s*(.+)$', text, re.DOTALL)
    if not m_m:
        if text.lower().startswith("транспорт") or text.lower().startswith("машина"):
             await update.message.reply_text("⚠️ Логист, добавь номер проекта в начало сообщения.")
        return

    try: pid = int(m_m.group(1))
    except ValueError: return
    pos, names = m_m.group(2).strip(), m_m.group(3).strip()

    names_list_to_add = [n.strip() for n in names.split(',') if n.strip()]
    if not names_list_to_add:
        await update.message.reply_text("⚠️ Укажи хотя бы одну фамилию."); return

    num_new_mercs = len(names_list_to_add)

    if pid not in PROJECT_NAMES: await update.message.reply_text("⚠️ Проект с таким ID не найден."); return

    now = datetime.now(MSK_TZ)
    target_date = wizard_date_override or get_active_date()[0]
    date_str = target_date.strftime("%d.%m.%Y")

    data = get_golova_data(f"projects/{pid}").get('data', {})
    open_roles = [sh.get("position","") for sh in usable_personnel(data) if not sh.get("user")
                  and str(sh.get("start",""))[:10] == target_date.isoformat()]
    by_key = {position_key(role): role for role in open_roles}
    key = position_key(pos)
    if key not in by_key:
        from difflib import get_close_matches
        choices = get_close_matches(key, by_key, n=1, cutoff=0.52)
        if choices:
            suggestion = by_key[choices[0]]
            await update.message.reply_text(f"Ты имел в виду «{suggestion}»? Для подтверждения отправь:\n{pid} {suggestion} - {names}")
        else:
            await update.message.reply_text("Нет подходящей вакансии. Свободные позиции: " + (", ".join(by_key.values()) or "нет"))
        return
    pos = next((r for r in ROLES if position_key(r)==key), by_key[key])
    api_vacancies_for_pos = sum(position_key(role)==key for role in open_roles)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("BEGIN IMMEDIATE")
    c.execute("SELECT names FROM mercenaries WHERE project_id=? AND date=? AND position=?", (pid, date_str, pos))
    row = c.fetchone()

    cached = sum(len([n for n in values.split(",") if n.strip()]) for role, values in
                 c.execute("SELECT position,names FROM mercenaries WHERE project_id=? AND date=?", (pid,date_str))
                 if position_key(role)==key)
    replies = sum(position_key(role)==key for role, in c.execute("SELECT position FROM vacancy_responses WHERE project_id=? AND date=? AND response='yes'", (pid,date_str)))
    total_available = max(0, api_vacancies_for_pos - cached - replies)
    if num_new_mercs > total_available:
        conn.close()
        await update.message.reply_text(f"⚠️ Отказано. В Голове осталось только {total_available} свободных мест на должность '{pos}', а вы пытаетесь добавить {num_new_mercs} человек.")
        return

    names = row[0] + ", " + names if row and row[0] else names
    c.execute("INSERT OR REPLACE INTO mercenaries (project_id, date, position, names) VALUES (?, ?, ?, ?)", (pid, date_str, pos, names))
    conn.commit(); conn.close()

    msg_admin = f"🚨 <b>ЗАЯВКА НА НАЕМ ОТ БРИГАДИРА</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 От кого: {html.escape(update.message.from_user.full_name)}\n🆔 Проект ID: {pid}\n📊 Должность: {html.escape(pos)}\n🧑 Кандидаты: {html.escape(names)}\n📅 Дата: {date_str}\n━━━━━━━━━━━━━━━━━━━━\n<i>Бот автоматически добавил их в расписание!</i>"
    for admin_id in ADMIN_IDS:
        try: await context.bot.send_message(chat_id=admin_id, text=msg_admin, parse_mode="HTML")
        except: pass
    if DISPATCH_CHAT_ID:
        try: await context.bot.send_message(chat_id=DISPATCH_CHAT_ID, text=msg_admin, parse_mode="HTML")
        except: pass

    await update.message.reply_text("✅ Наемники добавлены в расписание.")
    texts = await asyncio.to_thread(generate_schedule, target_date)
    for p_id, is_closed in PROJECT_IS_CLOSED.items():
        if is_closed: await check_and_notify_closure(context, p_id, date_str)
    await refresh_published_schedule(context, MAIN_CHAT_ID, date_str, texts)

# ================= ЗАКРЫТИЕ / НАПОМИНАНИЯ / АЛАРМЫ =================
async def check_and_notify_closure(context, project_id, date_str):
    if not DISPATCH_CHAT_ID or is_autopost_disabled(): return
    if is_past_date(date_str): return

    key = (project_id, date_str)
    if key in CLOSED_NOTIFIED: return
    with sqlite3.connect(DB_PATH) as conn:
        if conn.execute("SELECT 1 FROM project_status WHERE project_id=? AND date=? AND status='closed'", key).fetchone():
            return

    has_vacancies = project_id in PROJECT_VACANCIES and len(PROJECT_VACANCIES[project_id]) > 0
    if has_vacancies: return

    expected = PROJECT_EXPECTED.get(project_id, {})

    if not expected:
        if not PROJECT_IS_CLOSED.get(project_id, False): return
        if project_id in PROJECT_VACANCIES and len(PROJECT_VACANCIES[project_id]) > 0: return

        msg = f"✅ <b>НА ЗАВТРА ПЕРСОНАЛ ГОТОВ!</b>\n📁 <b>{PROJECT_NAMES.get(project_id, f'Проект #{project_id}')}</b> (ID: {project_id})\nСвоих нема — работаем наемниками. Бригадира нет - анархия на площадке. 🦫"
        try:
            await context.bot.send_message(chat_id=DISPATCH_CHAT_ID, text=msg, parse_mode="HTML")
            CLOSED_NOTIFIED.add(key)
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("INSERT OR REPLACE INTO project_status (project_id, date, status) VALUES (?, ?, 'closed')", (project_id, date_str))
            conn.commit(); conn.close()
        except Exception as e:
            logging.error(f"Ошибка отправки закрытия (только наемники): {e}")
        return

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT tg_id FROM confirmations WHERE project_id=? AND date=?", (project_id, date_str))
    confirmed = {str(row[0]).strip() for row in c.fetchall()}

    if not set(expected).issubset(confirmed):
        conn.close(); return

    conn.close()

    p_name = PROJECT_NAMES.get(project_id, f"Проект #{project_id}")
    main_name = next((info['raw_name'] for tg_id, info in expected.items() if "бригадир" in info['pos'].lower() or "шеф" in info['pos'].lower()), None)

    msg = f"✅ <b>НА ЗАВТРА ПЕРСОНАЛ ГОТОВ!</b>\n📁 <b>{p_name}</b> (ID: {project_id})\nЛюди собраны ({len(confirmed)} из {len(expected)})."
    if main_name: msg += f" Бригадир <b>{html.escape(main_name)}</b> на связи."
    msg += " Кейсы ждут. Работаем, господа!"

    try:
        await context.bot.send_message(chat_id=DISPATCH_CHAT_ID, text=msg, parse_mode="HTML")
        CLOSED_NOTIFIED.add(key)
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("INSERT OR REPLACE INTO project_status (project_id, date, status) VALUES (?, ?, 'closed')", (project_id, date_str))
        conn.commit(); conn.close()
    except Exception as e:
        logging.error(f"Ошибка отправки закрытия DISPATCH: {e}")
        return


async def remind_unconfirmed(context):
    if is_autopost_disabled(): return
    date_str = (datetime.now(MSK_TZ) + timedelta(days=1)).strftime("%d.%m.%Y")
    all_expected = {tg_id: info['raw_name'] for users in PROJECT_EXPECTED.values() for tg_id, info in users.items()}
    if not all_expected: return
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT tg_id FROM confirmations WHERE date=?", (date_str,))
    confirmed = {row[0] for row in c.fetchall()}; conn.close()
    for tg_id, name in all_expected.items():
        if tg_id not in confirmed:
            try: await context.bot.send_message(chat_id=tg_id, text=f"📢 <b>Напоминание о смене</b>\n\n{html.escape(name)}, вы еще не подтвердили смену на {date_str}. Пожалуйста, нажмите кнопку «✅ ПОДТВЕРДИТЬ СМЕНЫ» в общем чате!\n\nСлучайно отказались? Отмените отказ командой /undo")
            except Exception as e: logging.warning(f"Не удалось отправить напоминание {tg_id}: {e}")

async def send_vacancy_offers(context, date_str, snapshot=None):
    if is_autopost_disabled(): return
    if not (8 <= datetime.now(MSK_TZ).hour < 22): return
    active, label, active_str = get_active_date()
    if date_str != active_str: return
    if snapshot is None:
        snapshot = {}
        await asyncio.to_thread(generate_schedule, active, update_state=False, snapshot=snapshot)
    if not snapshot["vacancies"]: return

    all_known = set(v[0] for v in TELEGRAM_MAPPING.values() if v[0])
    busy_users = set()
    for pid, users in snapshot["expected"].items():
        busy_users.update(users.keys())

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT tg_id, project_id FROM refusals WHERE date=?", (date_str,))
    refused_map = {}
    for tg, r_pid in c.fetchall():
        refused_map.setdefault(str(tg).strip(), set()).add(r_pid)
    conn.close()

    free_users = all_known - busy_users
    if not free_users: return

    for pid, vacs in snapshot["vacancies"].items():
        p_name = snapshot["names"].get(pid, f"Проект #{pid}")
        for pos, cnt in vacs.items():
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("INSERT INTO vacancy_alerts (project_id, date, position) VALUES (?, ?, ?)", (pid, date_str, pos))
            alert_id = c.lastrowid
            conn.commit()
            conn.close()

            for uid in free_users:
                if pid in refused_map.get(uid, set()): continue
                # A reply may arrive while this round is delivering earlier offers.
                with sqlite3.connect(DB_PATH) as db:
                    replies = db.execute(
                        "SELECT position,response FROM vacancy_responses "
                        "WHERE project_id=? AND date=? AND tg_id=?",
                        (pid, date_str, str(uid).strip()),
                    )
                    skip = any(role == pos or (answer == "no" and position_key(role) == position_key(pos))
                               for role, answer in replies)
                if skip:
                    continue

                v_text = f"🚨 <b>ОСВОБОДИЛАСЬ СМЕНА НА {label}!</b>\nКто хочет взять?\n\n"
                v_text += f"📁 <b>{p_name}</b>\n• <b>{html.escape(pos)}</b> — {cnt} чел.\n"
                v_text += "👉 Если готовы — жмите кнопку ниже!"

                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ Смогу", callback_data=f"vac_ans|yes|{alert_id}"),
                     InlineKeyboardButton("❌ Не смогу", callback_data=f"vac_ans|no|{alert_id}")]
                ])
                try:
                    sent = await context.bot.send_message(chat_id=uid, text=v_text, parse_mode="HTML", reply_markup=kb)
                    track_message("vacancy", sent, f"offer:{alert_id}")
                except: pass

async def hourly_vacancy_check(context):
    if is_autopost_disabled(): return
    now = datetime.now(MSK_TZ)
    if now.hour < 8 or now.hour >= 22: return

    active, label, date_str = get_active_date()
    snapshot = {}
    await asyncio.to_thread(generate_schedule, active, snapshot=snapshot)
    if not snapshot["vacancies"]: return

    if now.hour == 19:
        for pid, vacs in snapshot["vacancies"].items():
            key = (pid, date_str)
            if key not in DISPATCH_ALARM_SENT:
                DISPATCH_ALARM_SENT.add(key)
                msg = f"🚨 <b>АЛАРМ! ТРЕБУЮТСЯ НАЕМНИКИ!</b>\n📁 <b>{snapshot['names'].get(pid, pid)}</b>\nНа {label.lower()} не хватает людей:\n{generate_vacancy_text(vacs)}"
                if DISPATCH_CHAT_ID:
                    try: await context.bot.send_message(chat_id=DISPATCH_CHAT_ID, text=msg, parse_mode="HTML")
                    except: pass
        return

    if now.hour < 19:
        await send_vacancy_offers(context, date_str, snapshot)

async def auto_cleanup_db(context):
    cutoff_date = (datetime.now(MSK_TZ) - timedelta(days=90)).date()

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("SELECT DISTINCT date FROM confirmations")
    dates = {row[0] for row in c.fetchall()}
    c.execute("SELECT DISTINCT date FROM annotations")
    dates.update(row[0] for row in c.fetchall())

    to_delete = []
    for d_str in dates:
        try:
            d = datetime.strptime(d_str, "%d.%m.%Y").date()
            if d < cutoff_date:
                to_delete.append(d_str)
        except: pass

    if to_delete:
        placeholders = ','.join('?' for _ in to_delete)
        c.execute(f"DELETE FROM confirmations WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM refusals WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM mercenaries WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM transports WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM time_acknowledgements WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM vacancy_responses WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM vacancy_alerts WHERE date IN ({placeholders})", to_delete)
        c.execute(f"DELETE FROM annotations WHERE date IN ({placeholders})", to_delete)
        conn.commit()
        logging.info(f"База очищена от записей старше {cutoff_date.strftime('%d.%m.%Y')}. Удалено {len(to_delete)} дат.")
    else:
        logging.info("Нет устаревших записей для очистки.")

    conn.close()

# ================= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ДЛЯ КНОПОК =================
def get_overlap_keyboard(sels_list, alls_list, date_short, target_user_id):
    kb = []
    for pid_str in alls_list:
        pid = int(pid_str)
        mark = "✅" if pid_str in sels_list else "⬜"
        p_name = PROJECT_NAMES.get(pid, f"Проект #{pid}")
        if len(p_name) > 25: p_name = p_name[:23] + "..."
        kb.append([InlineKeyboardButton(f"{mark} {p_name}", callback_data=f"t|{pid_str}|{date_short}|{target_user_id}")])

    kb.append([InlineKeyboardButton("👉 ПОДТВЕРДИТЬ ВЫБОР", callback_data=f"c_sel|{date_short}|{target_user_id}")])
    kb.append([InlineKeyboardButton("🚨 Я УСПЕЮ НА ВСЕ", callback_data=f"confirm_force|{date_short[:2]}.{date_short[2:4]}.{date_short[4:]}|{target_user_id}")])
    return InlineKeyboardMarkup(kb)

async def _do_confirm_all(context, query, user_id, date_str, user_projects, success_msg="✅ Кнопка нажата, смена твоя. Главное — выспись перед сменой!"):
    date_str = date_str.strip()
    sent_any = False
    is_past = is_past_date(date_str)

    for pid, info in user_projects:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        is_new = False
        try:
            c.execute("INSERT INTO confirmations (project_id, tg_id, date) VALUES (?, ?, ?)", (pid, user_id, date_str))
            conn.commit(); is_new = True
        except sqlite3.IntegrityError: pass
        c.execute("DELETE FROM refusals WHERE project_id=? AND tg_id=? AND date=?", (pid, user_id, date_str))
        conn.commit(); conn.close()

        if is_new:
            sent_any = True
            if DISPATCH_CHAT_ID and not is_past:
                positions = set()
                for sh in info.get('shifts', []):
                    if sh['pid'] == pid and sh.get('pos'):
                        positions.add(sh['pos'])
                pos_str = ", ".join(positions) if positions else info.get('pos', 'Не указана')

                try:
                    await context.bot.send_message(
                        chat_id=DISPATCH_CHAT_ID,
                        text=f"✅ <b>Подтверждение смены</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                             f"👤 Сотрудник: {html.escape(info['raw_name'])}\n"
                             f"📁 Проект: {html.escape(PROJECT_NAMES.get(pid, f'ID {pid}'))} (ID: {pid})\n"
                             f"📊 Позиция: {html.escape(pos_str)}\n"
                             f"📅 Дата: {date_str}",
                        parse_mode="HTML"
                    )
                except Exception as e: logging.error(f"Ошибка отправки в DISPATCH: {e}")

    selection = query.data.startswith(("c_sel|", "confirm_force|"))
    state = context.user_data.get(f"overlap_{user_id}_{date_str.replace('.', '')}", {})
    if sent_any or selection:
        await query.answer(success_msg, show_alert=False)
        target_date = datetime.strptime(date_str, "%d.%m.%Y").date()
        texts = await asyncio.to_thread(generate_schedule, target_date)

        if not is_past:
            for p_id, is_closed in PROJECT_IS_CLOSED.items():
                if is_closed: await check_and_notify_closure(context, p_id, date_str)

        await refresh_published_schedule(
            context, state["origin"] if selection else (MAIN_CHAT_ID if query.message.chat.type=="private" else query.message.chat_id), date_str, texts,
            callback_message=query.message, selection_menu=selection,
        )
        if selection:
            context.user_data.pop(f"overlap_{user_id}_{date_str.replace('.', '')}", None)
    else:
        await query.answer("✅ Вы уже подтвердили смену ранее.", show_alert=True)

async def _do_refuse(context, query, user_id, date_str, pid):
    date_str = date_str.strip()
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO refusals (project_id, tg_id, date) VALUES (?, ?, ?)", (pid, user_id, date_str))
    c.execute("DELETE FROM confirmations WHERE project_id=? AND tg_id=? AND date=?", (pid, user_id, date_str))
    conn.commit(); conn.close()

    await query.answer("❌ Вы отказались от смены. Вакансия открыта.", show_alert=True)
    texts = await asyncio.to_thread(generate_schedule, datetime.strptime(date_str, "%d.%m.%Y").date(),
                                    update_state=date_str == get_active_date()[2])

    await refresh_published_schedule(
        context, MAIN_CHAT_ID if query.message.chat.type=="private" else query.message.chat_id, date_str, texts, callback_message=query.message,
        selection_menu=query.data.startswith("cannot_confirm|"),
    )

    await send_vacancy_offers(context, date_str)

# ================= ОБРАБОТЧИК КНОПОК =================
async def button_handler(update, context):
    query = update.callback_query
    user_id = str(query.from_user.id).strip()
    parts = query.data.split("|")
    action = parts[0]

    context.user_data.pop("home_marker",None)
    if action == "swap":
        await decide_replacement(update, context, parts)
        return
    if action == "idle":
        await query.answer()
        return
    if action in ("cal", "navhome"):
        if query.message.chat.type != "private":
            await query.answer("Открой личку.", show_alert=True)
            return
        await query.answer()
        if action == "cal":
            await query.edit_message_reply_markup(reply_markup=date_panel(parts[1], datetime.strptime(parts[2], "%Y%m").date()))
        else:
            for key in ("wizard", "task_draft", "custompoll_draft", "admin_post"):
                context.user_data.pop(key, None)
            await private_home(update, context, user_id)
        return
    if action in ("monthly", "tvmonth"):
        await monthly_report_menu(query, user_id, parts)
        return
    if action == "staffpoll":
        await staff_poll_answer(update, context, parts)
        return
    if action == "task":
        await task_buttons(update, context, parts)
        return
    if action == "companyplan":
        await show_period_plan(query, user_id, parts[1])
        return
    if action == "leave":
        await decide_leave(update, context, parts)
        return
    if action == "planref":
        pid, ds = int(parts[1]), parts[2]
        if query.message.chat.type != "private" or is_past_date(ds):
            await query.answer("Отказ недоступен.", show_alert=True)
            return
        date = datetime.strptime(ds, "%d.%m.%Y").date()
        try:
            roster = await asyncio.to_thread(api_roster, date, 1)
        except Exception:
            logging.exception("Не удалось проверить назначение")
            await query.answer("Голова недоступна. Повтори позже.", show_alert=True)
            return
        if not any(str(r[2]) == str(pid) and r[6] == user_id for r in roster):
            await query.answer("Назначение изменилось.", show_alert=True)
            return
        with sqlite3.connect(DB_PATH) as db:
            already = db.execute("SELECT 1 FROM refusals WHERE project_id=? AND tg_id=? AND date=?",
                                 (pid, user_id, ds)).fetchone()
        if already:
            await query.answer("Отказ уже записан.", show_alert=True)
            return
        await _do_refuse(context, query, user_id, ds, pid)
        return
    if action == "home":
        section = parts[1]
        rows = []
        title = ""
        if query.message.chat.type != "private":
            await query.answer("Открой меню в личке.", show_alert=True)
            return
        if section == "project":
            rows = project_actions(user_id, context.user_data.get("home_lead", False))
            title = "Выбери действие. После выбора даты появятся доступные проекты."
        elif section == "reports" and user_id in ADMIN_IDS | REPORT_ADMIN_IDS:
            title = "Другие отчеты"
            rows = [[("📊 Смены за месяц / год", "monthly")]]
            if user_id in ADMIN_IDS:
                rows += [[("📊 Статистика ответов", "stat|месяц")], [("🧑‍🏭 Наёмники на дату", "begin|mercs")]]
        elif section == "posts":
            title = "Публикации и рассылки"
            if user_id in POST_ADMIN_IDS:
                rows.append([("📢 Создать пост", "admin_post")])
            if user_id in STOP_ALLOWED_IDS:
                rows.append([("🛑 Стоп", "stop_prompt"), ("▶️ Возобновить", "home|resume")])
        elif section == "fix" and user_id in ADMIN_IDS:
            await query.answer()
            await menu_text(update, context, FIX_HELP, reply_markup=panel([[("‹ Назад","home|project")]]))
            return
        elif section == "resume" and user_id in STOP_ALLOWED_IDS:
            await query.answer()
            await stop_off_cmd(update, context)
            return
        if not rows:
            await query.answer("Нет доступных действий.", show_alert=True)
            return
        await query.answer()
        await menu_text(update, context, title, reply_markup=panel(rows + [[("‹ Назад","navhome")]]))
        return
    if action in ("begin", "pick") and parts[1] in ("schedule", "mercs") and user_id not in (SCHEDULE_ADMIN_IDS if parts[1] == "schedule" else ADMIN_IDS):
        await query.answer("Доступно только администраторам.", show_alert=True)
        return

    if action=="stop_prompt":
        if user_id not in STOP_ALLOWED_IDS:
            await query.answer("Нет прав.",show_alert=True)
            return
        await query.answer()
        await stop_all_cmd(update,context)
        return
    if action=="halt":
        prompt=context.user_data.get("halt_prompt")
        if user_id not in STOP_ALLOWED_IDS or parts[2]!=user_id or prompt!=(query.message.chat_id,query.message.message_id):
            await query.answer("Подтверждение недоступно.",show_alert=True)
            return
        context.user_data.pop("halt_prompt")
        await query.answer()
        if parts[1]=="yes": await apply_stop(query)
        else: await query.edit_message_text("Отменено.")
        return
    if action in ("self","period","begin","pick","wproj","wtime","wrole","wreason","stat"):
        if query.message.chat.type!="private":
            await query.answer("Напиши мне в личку.",show_alert=True)
            return
        if action=="self":
            if not employee(user_id): return
            active,_,ds=get_active_date()
            if len(parts) > 2 and parts[2] != ds:
                await query.answer("Расписание уже сменилось. Открой /start заново.", show_alert=True)
                return
            await asyncio.to_thread(generate_schedule,active)
            action=parts[1]
            parts=[action,ds]
        else:
            await query.answer()
            if action=="period":
                own=parts[1]=="own"
                term=user_id if own else context.user_data.get("busy_search")
                if term: await display_shifts(update,context,term,int(parts[2]),own,private_message=query.message)
            elif action=="stat": await stat_cmd(update,context,parts[1])
            elif action=="begin":
                await menu_text(update, context, "Выбери первый день выходного." if parts[1]=="off" else "Выбери дату.",reply_markup=date_panel(parts[1]))
            elif action=="pick":
                if parts[2]=="manual":
                    await menu_text(update, context, "Выбери дату.", reply_markup=date_panel(parts[1]))
                else: await wizard_date(update,context,parts[1],datetime.now(MSK_TZ).date()+timedelta(days=int(parts[2])) if not parts[2].startswith("d") else datetime.strptime(parts[2][1:],"%Y%m%d").date())
            else:
                w=context.user_data.get("wizard",{})
                if action=="wproj" and int(parts[1]) in w.get("ids",[]):
                    w["pid"]=int(parts[1])
                    if w["flow"]=="time": opts=[(f"{h:02}:00",f"wtime|{h:02}:00") for h in range(24)]
                    elif w["flow"]=="hire": opts=[(r,f"wrole|{i}") for i,r in enumerate(ROLES)]
                    else: opts=[(r,f"wreason|{i}") for i,r in enumerate(("Занят на другой смене","Не подходит время","Указать время или причину"))]
                    await query.message.edit_text("Выбери вариант.",reply_markup=panel([opts[i:i+3] for i in range(0,len(opts),3)] + [[("‹ Назад",f"pick|{w['flow']}|d{w['date']:%Y%m%d}")]]))
                    w["menu"]=(query.message.chat_id,query.message.message_id)
                elif w.get("menu") == (query.message.chat_id,query.message.message_id):
                    if action=="wrole" and w["flow"]=="hire":
                        w.update(role=ROLES[int(parts[1])],input="names")
                        await query.edit_message_text("Отправь фамилии через запятую.")
                    elif action=="wtime" and w["flow"]=="time":
                        await asyncio.to_thread(generate_schedule,w["date"])
                        await publish_time(update,context,w["pid"],parts[1],w["date"])
                        context.user_data.pop("wizard",None)
                        await query.edit_message_text("Выбор времени завершён.")
                    elif action=="wreason" and w["flow"]=="unable":
                        if parts[1]=="2":
                            w["input"]="reason"
                            await query.edit_message_text("Напиши причину или недоступное время.")
                        else:
                            await finish_unavailable(update,context,w,("Занят на другой смене","Не подходит время")[int(parts[1])])
                else: await query.message.reply_text("Открой мастер заново через /start.")
            return

    if action in ("t", "c_sel", "confirm_force"):
        short = parts[2] if action == "t" else parts[1].replace(".", "")
        state = context.user_data.get(f"overlap_{user_id}_{short}", {})
        if query.message.chat.type != "private" or state.get("menu") != query.message.message_id:
            await query.answer("Открой выбор заново кнопкой подтверждения в расписании.", show_alert=True)
            return

    if action == "ack_time": await handle_ack_time(update, context); return

    if action == "vac_ans":
        answer = parts[1]
        alert_id = int(parts[2])

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT project_id, date, position FROM vacancy_alerts WHERE id=?", (alert_id,))
        row = c.fetchone()
        conn.close()

        if not row:
            await query.answer("⌛️ Вакансия уже неактуальна.", show_alert=True)
            return

        pid, date_str, pos = row
        date_str = date_str.strip()

        if is_past_date(date_str):
            await query.answer("❌ Это архивное расписание. Действия недоступны.", show_alert=True); return

        if answer == "yes":
            try:
                fresh = await asyncio.to_thread(process_project, {"id":pid}, datetime.strptime(date_str,"%d.%m.%Y").date(), set(), set())
            except Exception:
                await query.answer("Не удалось проверить вакансию. Повтори позже.",show_alert=True)
                return
            if not any(position_key(role)==position_key(pos) and count for role,count in fresh["vacancies"].items()):
                await query.answer("Вакансия уже закрыта.",show_alert=True)
                await cleanup_personal(context,f"offer:{alert_id}")
                return
        user_name = query.from_user.full_name or "Сотрудник"
        with sqlite3.connect(DB_PATH) as db:
            db.execute("BEGIN IMMEDIATE")
            taken = db.execute("SELECT 1 FROM claimed_offers WHERE alert_id=?", (alert_id,)).fetchone()
            previous = db.execute("SELECT response FROM vacancy_responses WHERE project_id=? AND date=? AND position=? AND tg_id=?",
                                  (pid,date_str,pos,user_id)).fetchone()
            stale = bool((taken and answer == "yes") or (previous and previous[0] in ("yes","replaced_by_api")))
            if not stale:
                if answer == "yes":
                    db.execute("INSERT INTO claimed_offers VALUES (?)",(alert_id,))
                db.execute("INSERT OR REPLACE INTO vacancy_responses(project_id,date,position,tg_id,user_name,response) VALUES(?,?,?,?,?,?)",
                           (pid,date_str,pos,user_id,user_name,answer))
                if answer=="yes":
                    db.execute("INSERT OR IGNORE INTO confirmations(project_id,tg_id,date) VALUES(?,?,?)",(pid,user_id,date_str))
        if stale:
            await query.answer("Предложение уже обработано.",show_alert=True)
            return
        if answer == "yes":
            await query.answer("Смена подтверждена.")
            track_message("vacancy", query.message, f"offer:{alert_id}")
            await cleanup_personal(context, f"offer:{alert_id}")

            p_name = PROJECT_NAMES.get(pid, f"Проект #{pid}")
            msg_alert = f"🚨 <b>СОТРУДНИК СОГЛАСИЛСЯ НА ВАКАНСИЮ!</b>\n━━━━━━━━━━━━━━━━━━━━\n👤 Сотрудник: {html.escape(user_name)}\n📁 Проект: <b>{p_name}</b> (ID: {pid})\n📊 Должность: {html.escape(pos)}\n📅 Дата: {date_str}\n⚠️ <b>(ДОБАВИТЬ СМЕНУ В ГОЛОВУ!)</b>"

            expected = PROJECT_EXPECTED.get(pid, {})
            brigadier_id = None
            for tg_id, info in expected.items():
                if "бригадир" in info['pos'].lower() or "шеф" in info['pos'].lower():
                    brigadier_id = tg_id
                    break

            if brigadier_id:
                try: await context.bot.send_message(chat_id=brigadier_id, text=msg_alert, parse_mode="HTML")
                except: pass

            if DISPATCH_CHAT_ID:
                try: await context.bot.send_message(chat_id=DISPATCH_CHAT_ID, text=msg_alert, parse_mode="HTML")
                except: pass

            target_date = datetime.strptime(date_str, "%d.%m.%Y").date()
            texts = await asyncio.to_thread(generate_schedule, target_date)
            for p_id, is_closed in PROJECT_IS_CLOSED.items():
                if is_closed: await check_and_notify_closure(context, p_id, date_str)
            await refresh_published_schedule(context, MAIN_CHAT_ID, date_str, texts)

        else:
            await query.answer("Отказ сохранён.")
            await query.edit_message_text(text=f"Вы выбрали: ❌ Не смогу\nСпасибо, больше не будем беспокоить по этой вакансии.")

        return

    date_str = parts[1].strip() if len(parts) > 1 and action not in ["t", "c_sel", "menu_time", "menu_report"] else ""
    if action not in ["t", "c_sel", "menu_time", "menu_report"]:
        if not date_str: date_str = (datetime.now(MSK_TZ) + timedelta(days=1)).strftime("%d.%m.%Y").strip()
        try: target_date = datetime.strptime(date_str, "%d.%m.%Y").date()
        except ValueError: target_date = (datetime.now(MSK_TZ) + timedelta(days=1)).date()

    if action in ["confirm", "cannot", "cannot_confirm", "c_sel", "confirm_force", "add_merc"]:
        if action == "c_sel":
            d_short = parts[1]
            check_date_str = f"{d_short[:2]}.{d_short[2:4]}.{d_short[4:]}"
        elif action == "cannot_confirm":
            check_date_str = parts[2]
        else:
            check_date_str = date_str

        if is_past_date(check_date_str):
            await query.answer("❌ Это архивное расписание. Действия недоступны.", show_alert=True)
            return

    if action == "menu_time":
        await query.answer()
        await context.bot.send_message(chat_id=user_id, text="Чтобы назначить время сбора, напиши в чат:\n`/time [ID проекта] [Время]`\nНапример: `/time 1131 08:00`", parse_mode="Markdown")

    elif action == "menu_report":
        if user_id not in REPORT_ADMIN_IDS:
            await query.answer("Нет прав.", show_alert=True)
            return
        if query.message.chat.type == "private":
            await monthly_report_menu(query, user_id, ["tvmonth"])
        else:
            await query.answer()
            await context.bot.send_message(chat_id=user_id, text="Отчёт ТВЦ-Нстр", reply_markup=panel([[("Выбрать период","tvmonth")]]))

    elif action == "admin_post":
        if user_id not in POST_ADMIN_IDS: await query.answer("⛔ Нет прав.", show_alert=True); return
        context.user_data['admin_post'] = True
        if query.message.chat.type == "private":
            await menu_text(update, context, "Отправь текст: [ID] Текст (в личку) или просто текст (в группу).", reply_markup=panel([[("‹ Назад","navhome")]]))
        else:
            await context.bot.send_message(chat_id=user_id, text="Отправь текст: [ID] Текст (в личку) или просто текст (в группу).")
        await query.answer("Жду текст", show_alert=False)

    elif action == "cannot":
        user_projects = [(pid, exp[user_id]) for pid, exp in PROJECT_EXPECTED.items() if user_id in exp]
        if not user_projects:
            await query.answer("❌ Вас нет в списке.", show_alert=True); return

        if len(user_projects) == 1:
            await _do_refuse(context, query, user_id, date_str, user_projects[0][0])
        else:
            kb = []
            for pid, info in user_projects:
                kb.append([InlineKeyboardButton(f"❌ Отказаться: {PROJECT_NAMES.get(pid, pid)}", callback_data=f"cannot_confirm|{pid}|{date_str}")])
            await query.answer("Выбери, от какого проекта отказаться", show_alert=True)

            try:
                await context.bot.send_message(
                    chat_id=query.message.chat_id,
                    text="У тебя несколько смен. От какой отказываешься?",
                    reply_markup=InlineKeyboardMarkup(kb),
                    reply_to_message_id=query.message.message_id, allow_sending_without_reply=True
                )
            except: pass

    elif action == "cannot_confirm":
        pid = int(parts[1])
        await _do_refuse(context, query, user_id, parts[2].strip(), pid)

    elif action == "t":
        pid_to_toggle = parts[1]
        date_short = parts[2]
        target_user_id = parts[3] if len(parts) > 3 else ""

        if user_id != target_user_id:
            await query.answer("❌ Это меню не для вас. Нажмите свою кнопку в расписании.", show_alert=True)
            return

        state_key = f'overlap_{target_user_id}_{date_short}'
        state = context.user_data.get(state_key)
        if not state:
            await query.answer("⌛️ Сессия истекла. Нажмите Подтвердить еще раз.", show_alert=True)
            return

        sels = state['sel']
        alls = state['all']

        if pid_to_toggle in sels:
            sels.remove(pid_to_toggle)
        else:
            sels.append(pid_to_toggle)

        kb = get_overlap_keyboard(sels, alls, date_short, target_user_id)
        try: await query.edit_message_reply_markup(reply_markup=kb)
        except Exception as e: logging.error(f"Ошибка обновления кнопок: {e}")
        await query.answer()

    elif action == "c_sel":
        date_short = parts[1]
        target_user_id = parts[2] if len(parts) > 2 else ""

        if user_id != target_user_id:
            await query.answer("❌ Это меню не для вас.", show_alert=True)
            return

        date_str = f"{date_short[:2]}.{date_short[2:4]}.{date_short[4:]}".strip()
        target_date = datetime.strptime(date_str, "%d.%m.%Y").date()

        state_key = f'overlap_{target_user_id}_{date_short}'
        state = context.user_data.get(state_key)
        if not state:
            await query.answer("⌛️ Сессия истекла. Нажмите Подтвердить еще раз.", show_alert=True)
            return

        sels = state['sel']
        alls = state['all']

        if not sels:
            await query.answer("Вы ничего не выбрали. Используйте кнопку 'НЕ СМОГУ'.", show_alert=True)
            return

        unselected = [int(p) for p in alls if p not in sels]
        selected = [int(p) for p in sels]

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        for pid in unselected:
            c.execute("INSERT OR IGNORE INTO refusals (project_id, tg_id, date) VALUES (?, ?, ?)", (pid, user_id, date_str))
            c.execute("DELETE FROM confirmations WHERE project_id=? AND tg_id=? AND date=?", (pid, user_id, date_str))
        for pid in selected:
            c.execute("DELETE FROM refusals WHERE project_id=? AND tg_id=? AND date=?", (pid, user_id, date_str))
        conn.commit(); conn.close()

        user_projects = [(pid, state["projects"][pid]) for pid in selected]

        if not user_projects:
            await query.answer("Ошибка. Смены не найдены.", show_alert=True)
            return

        await _do_confirm_all(context, query, user_id, date_str, user_projects, success_msg="✅ Выбор сохранен. Остальные смены отклонены.")
        await send_vacancy_offers(context, date_str)

    elif action == "confirm":
        user_projects = [(pid, exp[user_id]) for pid, exp in PROJECT_EXPECTED.items() if user_id in exp]
        if not user_projects:
            await query.answer("❌ Вас нет в списке.", show_alert=True); return

        all_shifts = [{**sh, "pid": pid_} for pid_, info in user_projects for sh in info.get('shifts', [])]
        overlaps = [(a, b) for i, a in enumerate(all_shifts) for b in all_shifts[i+1:] if a['pid'] != b['pid'] and a['start'] < b['end'] and b['start'] < a['end']]

        if overlaps:
            user_name = user_projects[0][1].get('raw_name', 'Сотрудник')
            lines = [f"🚨 <b>{html.escape(user_name)}</b>, ты как вообще собираешься везде успеть? Смены накладываются друг на друга!"]
            for a, b in overlaps:
                lines += [f"• Проект {a['pid']} — {a['start'].strftime('%d.%m %H:%M')}–{a['end'].strftime('%H:%M')}", f"• Проект {b['pid']} — {b['start'].strftime('%d.%m %H:%M')}–{b['end'].strftime('%H:%M')}"]
            lines.append("\nОтметь галочками те мероприятия, на которые точно успеваешь:")

            all_ids_str = sorted([str(p) for p, _ in user_projects])
            date_short = date_str.replace('.', '')

            state_key = f'overlap_{user_id}_{date_short}'
            previous = context.user_data.get(state_key, {})
            kb = get_overlap_keyboard([], all_ids_str, date_short, user_id)
            try:
                menu = await context.bot.send_message(chat_id=user_id, text="\n".join(lines),
                                                      parse_mode="HTML", reply_markup=kb)
            except (BadRequest, Forbidden):
                await query.answer("Открой личку бота, нажми /start и повтори.", show_alert=True)
                return
            track_message("overlap", menu)
            context.user_data[state_key] = {"all": all_ids_str, "sel": [], "origin": MAIN_CHAT_ID if query.message.chat.type=="private" else query.message.chat_id,
                                            "menu": menu.message_id, "projects": dict(user_projects)}
            if previous.get("menu"):
                try:
                    await retire_message(context.bot, user_id, previous["menu"])
                except BadRequest:
                    pass
            await query.answer("Выбор смен отправлен в личку.")
            return
        await _do_confirm_all(context, query, user_id, date_str, user_projects)

    elif action == "confirm_force":
        target_user_id = parts[2] if len(parts) > 2 else user_id

        if user_id != target_user_id:
            await query.answer("❌ Это меню не для вас.", show_alert=True)
            return

        user_projects = list(state["projects"].items())
        await _do_confirm_all(context, query, user_id, date_str, user_projects)

    elif action == "refresh":
        if user_id not in SCHEDULE_ADMIN_IDS: await query.answer("⛔ Нет прав.", show_alert=True); return
        await query.answer("⏳ Обновляю...", show_alert=False)
        private = query.message.chat.type == "private"
        texts = await asyncio.to_thread(generate_schedule, target_date, update_state=not private)
        if private:
            for part in texts:
                await query.message.reply_text(part, parse_mode="HTML", disable_web_page_preview=True)
            return
        if not await refresh_published_schedule(context, query.message.chat_id, date_str, texts):
            await query.message.reply_text(f"Расписание не обновилось. Для повторной публикации: /schedule {date_str}")
        elif int(query.message.chat_id) == int(MAIN_CHAT_ID):
            async with REPLACEMENT_LOCK:
                await replacement_screen(context,user_id,edit=True)

    elif action == "add_merc":
        if not (user_id in ADMIN_IDS or user_id in MERC_ALLOWED_IDS or any(user_id in exp and ("бригадир" in exp[user_id].get('pos', '').lower() or "шеф" in exp[user_id].get('pos', '').lower()) for exp in PROJECT_EXPECTED.values())):
            await query.answer("⛔ Нет прав.", show_alert=True); return
        buttons = [InlineKeyboardButton(role, callback_data=f"merc_role|{i}|{user_id}") for i,role in enumerate(ROLES)]
        try:
            await context.bot.send_message(chat_id=user_id,text="Выбери должность наёмника.",
                reply_markup=InlineKeyboardMarkup([buttons[i:i+2] for i in range(0,len(buttons),2)]))
        except (Forbidden,BadRequest):
            await query.answer("Открой личку бота и нажми /start.",show_alert=True)
            return
        await query.answer("Справочник отправлен в личку.")
    elif action == "merc_role":
        if parts[2] != user_id or query.message.chat.type != "private": return
        role = ROLES[int(parts[1])]
        context.user_data["merc_role"] = role
        await query.answer()
        await query.edit_message_text(text=f"{role}. Отправь ID проекта и фамилии через запятую, например: 123 Иванов, Петров.")

    elif action == "my_plan":
        try:
            progress = await context.bot.send_message(chat_id=user_id, text="Собираю ваш график…")
        except (BadRequest, Forbidden):
            await query.answer("Открой личку бота, нажми /start и повтори.", show_alert=True)
            return
        await query.answer("План придёт в личку.")
        await display_shifts(update, context, user_id, 7, own=True, private_message=progress)
        return

# ================= КОМАНДЫ =================
async def finish_unavailable(update,context,w,reason):
    uid=str(update.effective_user.id)
    date=w["date"]; ds=date.strftime("%d.%m.%Y"); pid=w["pid"]
    snapshot={}
    await asyncio.to_thread(generate_schedule,date,update_state=False,snapshot=snapshot)
    if uid not in snapshot["expected"].get(pid,{}):
        await update.effective_message.reply_text("Назначение уже изменилось.")
        return
    with sqlite3.connect(DB_PATH) as db:
        db.execute("INSERT OR IGNORE INTO refusals(project_id,tg_id,date) VALUES(?,?,?)",(pid,uid,ds))
        db.execute("DELETE FROM confirmations WHERE project_id=? AND tg_id=? AND date=?",(pid,uid,ds))
        db.execute("INSERT OR REPLACE INTO refusal_notes VALUES(?,?,?,?)",(pid,uid,ds,reason))
    context.user_data.pop("wizard",None)
    await update.effective_message.reply_text(f"Отказ записан. Проект {pid}, {ds}.")
    texts=await asyncio.to_thread(generate_schedule,date)
    await refresh_published_schedule(context,MAIN_CHAT_ID,ds,texts)
    await send_vacancy_offers(context,ds)

def panel(rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label,data in row] for row in rows])

def date_panel(flow, month=None):
    today = datetime.now(MSK_TZ).date()
    earliest = datetime.strptime(flow[3:], "%Y%m%d").date() if flow.startswith("to_") else today
    latest = today + timedelta(days=366)
    first = (month or earliest).replace(day=1)
    def pick(day):
        return f"pick|{flow}|d{day:%Y%m%d}"
    previous = first - timedelta(days=1)
    following = first + timedelta(days=calendar.monthrange(first.year, first.month)[1])
    rows = [[("◀️", f"cal|{flow}|{previous:%Y%m}" if previous >= earliest else "idle"),
             (f"{MONTHS_RU[first.month]} {first.year}", "idle"),
             ("▶️", f"cal|{flow}|{following:%Y%m}" if following <= latest else "idle")],
            [(d,"idle") for d in ("Пн","Вт","Ср","Чт","Пт","Сб","Вс")]]
    for week in calendar.Calendar().monthdatescalendar(first.year, first.month):
        rows.append([(str(day.day), pick(day)) if day.month == first.month and earliest <= day <= latest
                     else ("·", "idle") for day in week])
    quick = [(label,pick(day)) for label,day in (("Сегодня",today),("Завтра",today+timedelta(days=1))) if day >= earliest]
    if quick:
        rows.append(quick)
    back = "begin|off" if flow.startswith("to_") else "task|menu" if flow=="task" else "home|project" if flow in ("time","hire") else "home|reports" if flow=="mercs" else "navhome"
    rows.append([("‹ Назад",back)])
    return panel(rows)


async def menu_text(update, context, text, **options):
    context.user_data.pop("home_marker",None)
    msg = update.effective_message
    if update.effective_chat.type != "private":
        return await msg.reply_text(text, **options)
    mid = msg.message_id if update.callback_query else context.user_data.get("nav_message")
    if mid:
        try:
            result = await context.bot.edit_message_text(chat_id=msg.chat_id, message_id=mid, text=text, **options)
            context.user_data["nav_message"] = mid
            return result
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return msg
            if "not found" not in str(exc).lower() and "can't be edited" not in str(exc).lower():
                raise
    result = await msg.reply_text(text, **options)
    context.user_data["nav_message"] = result.message_id
    return result


def employee(uid):
    return any(str(value[0]) == uid for value in TELEGRAM_MAPPING.values())

def api_roster(start, days, *, monthly=False):
    end = start + timedelta(days=days)
    rows = []
    for page in range(1,101):
        projects = get_golova_data("projects",params={"page":page}).get("data")
        if projects is None: raise RuntimeError("Голова недоступна")
        if not projects: break
        for project in projects:
            if (project.get("end_date_time") or "9999")[:10] < start.isoformat() or (project.get("start_date_time") or "")[:10] >= end.isoformat(): continue
            pid = project["id"]
            data = get_golova_data(f"projects/{pid}").get("data")
            if not isinstance(data, dict): raise RuntimeError("Не удалось загрузить проект")
            stages = {st["id"]:st for st in data.get("stages",[])}
            for sh in usable_personnel(data):
                st = stages.get(sh.get("stage_id"),{})
                if "итого" in norm(st.get("name")): continue
                try: begin = datetime.fromisoformat(sh["start"])
                except (KeyError,TypeError,ValueError): continue
                if not start <= begin.date() < end: continue
                try: finish = datetime.fromisoformat(sh.get("end") or st.get("end_date_time") or st.get("end") or "")
                except ValueError: finish = None
                finish = finish if finish and finish>begin else None
                person = sh.get("user") or {}
                uid = TELEGRAM_MAPPING.get(int(person.get("id") or 0),(None,None))[0] or person.get("telegram_id")
                if monthly:
                    if person:
                        identity = person.get("id") or person.get("telegram_id") or person.get("full_name") or staff_short_name(person)
                        if identity:
                            rows.append((begin, str(pid), str(identity), staff_short_name(person) or f"Сотрудник {identity}",
                                         str(sh.get("stage_id") or ""), st.get("name") or "Без этапа",
                                         " ".join(str(sh.get("position") or "Без должности").split())))
                    continue
                rows.append((begin,finish,pid,data.get("name") or str(pid),st.get("name") or "Без этапа",
                             sh.get("position") or "—",str(uid or ""),person.get("full_name") or ""))
    return sorted(rows,key=lambda r:r[0])

def monthly_shift_report(year, month=None):
    from collections import Counter, defaultdict
    start = datetime(year, month or 1, 1).date()
    days = calendar.monthrange(year, month)[1] if month else 365 + calendar.isleap(year)
    groups = defaultdict(lambda: defaultdict(set))
    names = {}
    rows = api_roster(start, days, monthly=True)
    # A recorded attendance decision survives later edits to the assignment in Golova.
    with sqlite3.connect(DB_PATH) as db:
        history = db.execute("SELECT day,displaced,substitute FROM replacement_history WHERE reason='absent' AND substr(day,7,4)=? ORDER BY rowid",
                             (str(year),)).fetchall()
    assignments = {}
    for begin, pid, uid, name, sid, stage, role in rows:
        key = (begin, pid, sid, position_key(role), uid)
        assignments[key] = (begin, pid, uid, name, sid, stage, role)
    for day, old_data, new_data in history:
        if month and int(day[3:5]) != month:
            continue
        old, new = json.loads(old_data), json.loads(new_data)
        begin = datetime.fromisoformat(new["time"])
        slot = (begin,new["pid"],new["stage"],position_key(new["role"]))
        assignments.pop((*slot,old["id"]),None)
        assignments[(*slot,new["id"])] = (begin,new["pid"],new["id"],new["name"],
                                           new["stage"],new["label"],new["role"])
    for begin, pid, uid, name, sid, stage, role in assignments.values():
        names[uid] = name
        groups[uid, pid, begin.date()][begin, sid, stage].add(norm(role))
    counts = defaultdict(Counter)
    for (uid, _, _), stages in groups.items():
        ranks = defaultdict(list)
        for (_, _, stage), roles in sorted(stages.items()):
            ranks[schedule_stage_order(stage)].append(roles)
        shifts = list(ranks[3]) + list(ranks[6])
        for primary, companions in ((1, (0, 2)), (4, (5,))):
            combined = [set(roles) for roles in ranks[primary]]
            for rank in companions:
                for index, roles in enumerate(ranks[rank]):
                    if index < len(combined):
                        combined[index].update(roles)
                    else:
                        shifts.append(roles)
            shifts.extend(combined)
        for roles in shifts:
            counts[uid][" + ".join(sorted(roles))] += 1
    totals = {uid: sum(roles.values()) for uid, roles in counts.items()}
    period = f"{month:02d}.{year}" if month else str(year)
    blocks = [f"📊 Смены за {period}"]
    for uid in sorted(totals, key=lambda k: (-totals[k], names[k], k)):
        lines = [f"{names[uid]} — {totals[uid]}"]
        lines.extend(f"  {role} — {n}" for role, n in sorted(counts[uid].items()))
        blocks.append("\n".join(lines))
    blocks.append(f"Всего смен — {sum(totals.values())}")
    return "\n\n".join(blocks)


async def monthly_report_menu(query, user_id, parts):
    tv = parts[0] == "tvmonth"
    allowed = REPORT_ADMIN_IDS if tv else ADMIN_IDS | REPORT_ADMIN_IDS
    if query.message.chat.type != "private" or user_id not in allowed:
        await query.answer("Отчёт доступен администраторам в личке.", show_alert=True)
        return
    await query.answer()
    year = int(parts[1]) if len(parts) > 1 else datetime.now(MSK_TZ).year
    if not 2 <= year <= 9998:
        return
    if len(parts) < 3:
        buttons = [(MONTHS_RU.get(m, str(m)), f"{parts[0]}|{year}|{m}") for m in range(1, 13)]
        rows = [buttons[i:i+3] for i in range(0, 12, 3)]
        rows.append([(f"Весь {year} год", f"{parts[0]}|{year}|0")])
        rows.append([("‹ Назад","navhome" if tv else "home|reports")])
        rows.append([(str(y), f"{parts[0]}|{y}") for y in (year-1, year+1)])
        await query.edit_message_text(f"{'ТВЦ-Нстр' if tv else 'Смены'} · {year}", reply_markup=panel(rows))
        return
    progress = await query.edit_message_text("Собираю отчёт…")
    try:
        body = await asyncio.to_thread(generate_custom_report if tv else monthly_shift_report, year, int(parts[2]) or None)
        for i, chunk in enumerate(split_text_safely(body if tv else html.escape(body), 3900)):
            if i:
                await query.message.reply_text(chunk, parse_mode="HTML")
            else:
                await progress.edit_text(chunk, parse_mode="HTML", reply_markup=panel([[("‹ Назад",f"{parts[0]}|{year}")]]))
    except Exception as exc:
        logging.exception("Ошибка месячного отчёта")
        await progress.edit_text(request_failure("Не удалось собрать отчёт", exc))


async def display_shifts(update,context,term,days,own=False,private_message=None):
    msg = private_message or update.effective_message
    if msg.chat.type != "private":
        await msg.reply_text("Напиши мне в личку.")
        return
    uid = str(update.effective_user.id)
    if (own and term != uid) or (not own and uid not in ADMIN_IDS): return
    today = datetime.now(MSK_TZ).date()
    try:
        rows = await asyncio.to_thread(api_roster,today,days)
    except Exception as exc:
        await msg.reply_text(request_failure("Не удалось получить смены из Головы", exc))
        return
    rows = [r for r in rows if (r[6]==term if term.isdigit() else norm(term) in norm(r[7]))]
    lines = [f"<b>Смены на {days} дней</b>"]
    refusal_buttons = {}
    with sqlite3.connect(DB_PATH) as db:
        leave = db.execute("SELECT date_from,date_to FROM day_off_requests WHERE tg_id=? AND status='approved'", (uid,)).fetchall() if own else []
        for begin,finish,pid,name,stage,pos,tg,person in rows:
            params = (pid,tg,begin.strftime("%d.%m.%Y"))
            mark = "⏳"
            for table,icon in (("refusals","❌"),("confirmations","✅")):
                if db.execute(f"SELECT 1 FROM {table} WHERE project_id=? AND tg_id=? AND date=?",params).fetchone(): mark=icon
            intervals = [r for r in rows if (r[6] or r[7])==(tg or person) and r[2]!=pid and finish and r[1] and begin<r[1] and r[0]<finish]
            day = begin.date().isoformat()
            if any(first <= day <= last for first,last in leave):
                mark += " 🌴 выходной"
            if own and not mark.startswith("❌") and not is_past_date(params[2]):
                refusal_buttons[(pid,params[2])] = (f"❌ {begin:%d.%m} · {name[:40]} · ID {pid}", f"planref|{pid}|{params[2]}")
            hours = f"{begin:%d.%m} ({WEEKDAYS_RU[begin.weekday()][1]}) {begin:%H:%M}" + (finish.strftime("–%H:%M") if finish else "")
            lines.append(f'{mark} {hours} · {html.escape(person)}\n<a href="https://pulsarpro.golova.io/zayavka/edit/id/{pid}#main_tab_5">{html.escape(name)}</a> · {html.escape(stage)} · {html.escape(pos)}')
            for r in intervals: lines.append(f"⚠️ {html.escape(r[3])} {r[0]:%H:%M}–{r[1]:%H:%M}")
    if not rows: lines.append("Смен нет.")
    mode = "own" if own else "busy"
    if not own: context.user_data["busy_search"] = term
    periods = [("Неделя",f"period|{mode}|7"),("Показать месяц",f"period|{mode}|30")]
    for chunk in split_text_safely("\n".join(lines)):
        if private_message is not None:
            await private_message.edit_text(chunk, parse_mode="HTML", reply_markup=panel([periods,[("‹ Назад","navhome")]]))
            private_message = None
        else:
            await msg.reply_text(chunk, parse_mode="HTML", reply_markup=panel([periods,[("‹ Назад","navhome")]]))
    choices = list(refusal_buttons.values())
    for offset in range(0, len(choices), 50):
        await msg.reply_text("Отказаться от смены по проекту", reply_markup=panel([[item] for item in choices[offset:offset+50]]))

async def myshifts_cmd(update,context):
    await display_shifts(update,context,str(update.effective_user.id),7,True)

async def busy_cmd(update,context):
    if str(update.effective_user.id) not in ADMIN_IDS: return
    if not context.args:
        await update.effective_message.reply_text("Укажи фамилию или Telegram ID после /busy.")
        return
    await display_shifts(update,context," ".join(context.args),7)

async def merc_summary(update,context,date):
    if str(update.effective_user.id) not in ADMIN_IDS: return
    rows = await asyncio.to_thread(api_roster,date,1)
    groups = {}
    names = {r[2]:r[3] for r in rows}
    for r in rows:
        if "наем" in norm(r[7]) or (r[7] and "наем" in norm(r[5])):
            groups.setdefault((r[2],position_key(r[5])),{}).setdefault("в Голове",[]).append(r[7])
    with sqlite3.connect(DB_PATH) as db:
        for pid,pos,people in db.execute("SELECT project_id,position,names FROM mercenaries WHERE date=?",(date.strftime("%d.%m.%Y"),)):
            if people.strip(): groups.setdefault((pid,position_key(pos)),{}).setdefault("через бота",[]).extend(n.strip() for n in people.split(",") if n.strip())
    blocks=[]
    for pid in sorted({k[0] for k in groups}):
        lines=[f"<b>{html.escape(names.get(pid,str(pid)))}</b> · № {pid}"]
        for (project,pos),sources in groups.items():
            if project!=pid: continue
            lines.append(("⚠️ " if len(sources)>1 else "")+html.escape(pos))
            lines.extend(f"{src} ({len(people)}): {html.escape(', '.join(people))}" for src,people in sources.items())
        blocks.append("<blockquote expandable>"+"\n".join(lines)+"</blockquote>")
    chunks = split_text_safely(f"Наёмники · {date:%d.%m.%Y}\n"+("\n".join(blocks) or "Записей нет."))
    await menu_text(update,context,chunks[0],parse_mode="HTML",reply_markup=date_panel("mercs", date))
    for chunk in chunks[1:]:
        await update.effective_message.reply_text(chunk,parse_mode="HTML")


async def mercs_cmd(update,context):
    if str(update.effective_user.id) not in ADMIN_IDS: return
    if update.effective_chat.type!="private":
        await update.effective_message.reply_text("Напиши мне в личку.")
        return
    try: date=parse_period(context.args[0]) if context.args else get_active_date()[0]
    except ValueError:
        await update.effective_message.reply_text(DATE_HINT)
        return
    await merc_summary(update,context,date)

async def stat_cmd(update,context,period=None):
    from collections import Counter
    if str(update.effective_user.id) not in ADMIN_IDS: return
    if update.effective_chat.type!="private":
        await update.effective_message.reply_text("Напиши мне в личку.")
        return
    period = period or (context.args or ["месяц"])[0]
    today=datetime.now(MSK_TZ).date()
    starts={"неделя":today-timedelta(days=today.weekday()),"месяц":today.replace(day=1),"год":today.replace(month=1,day=1)}
    if period not in starts:
        await update.effective_message.reply_text("/stat неделя, месяц или год")
        return
    bounds=(starts[period].isoformat(),today.isoformat())
    where="substr(date,7,4)||'-'||substr(date,4,2)||'-'||substr(date,1,2) BETWEEN ? AND ?"
    counts=Counter(); totals=[]; hired=Counter()
    with sqlite3.connect(DB_PATH) as db:
        for table in ("confirmations","refusals"):
            records=db.execute(f"SELECT tg_id FROM {table} WHERE "+where,bounds).fetchall()
            counts.update(v for v, in records); totals.append(len(records))
        for people, in db.execute("SELECT names FROM mercenaries WHERE "+where,bounds):
            hired.update(n.strip() for n in people.split(",") if n.strip())
    total=sum(totals)
    labels={str(uid):alias or str(uid) for uid,alias in TELEGRAM_MAPPING.values()}
    lines=[f"Статистика ответов · {period}", f"Ответов по проектам: {total}"]
    lines += [f"{label}: {n} ({100*n/max(total,1):.0f}%)" for label,n in zip(("Подтверждений","Отказов"),totals)]
    lines+=["Топ по ответам"]+[f"{labels.get(k,k)} — {v}" for k,v in counts.most_common(10)]
    lines+=["Наёмники в текущих заявках"]+[f"{k} — {v}" for k,v in hired.most_common(10)]
    await menu_text(update, context, "\n".join(lines),reply_markup=panel([[(k,f"stat|{k}") for k in starts],[("‹ Назад","home|reports")]]))

async def day_off_date(update, context, flow, chosen):
    msg = update.effective_message
    uid = str(update.effective_user.id)
    if update.effective_chat.type != "private" or not employee(uid):
        return
    today = datetime.now(MSK_TZ).date()
    start = chosen if flow == "off" else datetime.strptime(flow[3:], "%Y%m%d").date()
    if start < today or chosen < start:
        await menu_text(update, context, "Проверь даты: начало — сегодня или позже, конец — в день начала или позже.",
                             reply_markup=date_panel("off" if start < today else flow))
        return
    if flow == "off":
        await menu_text(update, context, f"Выходной с {start:%d.%m.%Y}. Выбери последний день включительно.",
                             reply_markup=date_panel(f"to_{start:%Y%m%d}"))
        return
    period = f"{start:%d.%m.%Y} — {chosen:%d.%m.%Y}"
    values = (uid, start.isoformat(), chosen.isoformat())
    with sqlite3.connect(DB_PATH) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT id,status FROM day_off_requests WHERE tg_id=? AND date_from=? "
                              "AND date_to=? AND status IN ('pending','approved')", values).fetchone()
        if existing:
            request_id, status = existing
        else:
            request_id = db.execute("INSERT INTO day_off_requests(tg_id,date_from,date_to,status) "
                                    "VALUES(?,?,?,'pending')", values).lastrowid
            status = "pending"
    if status == "approved":
        await menu_text(update, context, f"Выходной уже одобрен · {period}")
        return
    kb = panel([[("✅ Одобрить", f"leave|approved|{request_id}"),
                 ("❌ Отклонить", f"leave|rejected|{request_id}")]])
    delivered = False
    for admin in REPORT_ADMIN_IDS:
        try:
            await context.bot.send_message(admin, f"🌴 Заявка №{request_id} · {update.effective_user.full_name} "
                                           f"(ID {uid})\n{period}", reply_markup=kb)
            delivered = True
        except Exception:
            logging.exception("Ошибка доставки заявки %s администратору %s", request_id, admin)
    await menu_text(update, context, f"Заявка №{request_id} · {period}\n" + ("Передана на одобрение." if delivered else
                         "Сохранена. Доставка не удалась. Выбери тот же период для повторной отправки."))


async def decide_leave(update, context, parts):
    query = update.callback_query
    admin = str(query.from_user.id)
    if admin not in REPORT_ADMIN_IDS or query.message.chat.type != "private":
        await query.answer("Нет прав.", show_alert=True)
        return
    status, request_id = parts[1:]
    if status not in ("approved", "rejected"):
        await query.answer("Неизвестное решение.")
        return
    await query.answer()
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("SELECT tg_id,date_from,date_to,status FROM day_off_requests WHERE id=?",
                         (request_id,)).fetchone()
    if not row or row[3] != "pending":
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text("Заявка уже обработана или недоступна.")
        return
    uid, first, last, _ = row
    start, end = (datetime.fromisoformat(value).date() for value in (first, last))
    details = []
    if status == "approved":
        try:
            roster = await asyncio.to_thread(api_roster, start, (end - start).days + 1)
        except Exception:
            logging.exception("Ошибка сверки заявки %s с Головой", request_id)
            await query.message.reply_text("Голова недоступна. Заявка ждёт решения. Повтори одобрение позже.")
            return
        details = [f"{r[0]:%d.%m %H:%M} · {r[3]} (ID {r[2]}) · {r[4]} · {r[5]}" for r in roster if r[6] == uid]
        if details:
            for part in split_text_safely("⚠️ На период выходного в Голове назначены смены:\n" + "\n".join(details)):
                await query.message.reply_text(part)
    with sqlite3.connect(DB_PATH) as db:
        changed = db.execute("UPDATE day_off_requests SET status=?,decided_by=? WHERE id=? AND status='pending'",
                             (status, admin, request_id)).rowcount
    if not changed:
        await query.message.reply_text("Другой администратор уже обработал заявку.")
        return
    decision = "одобрен" if status == "approved" else "отклонён"
    result = f"🌴 Выходной {start:%d.%m.%Y} — {end:%d.%m.%Y} {decision}."
    try:
        await context.bot.send_message(uid, result)
    except Exception:
        logging.exception("Ошибка уведомления сотрудника по заявке %s", request_id)
        result += "\nУведомление сотруднику доставить не удалось."
    await query.edit_message_text(f"{query.message.text}\n{result}")


async def wizard_date(update,context,flow,date):
    msg=update.effective_message
    if flow == "task":
        draft = context.user_data.get("task_draft", {})
        if str(update.effective_user.id) in REPORT_ADMIN_IDS and draft.get("step") == "date":
            draft.update(day=date.strftime("%d.%m.%Y"), step="clock")
            await menu_text(update, context, "Введи время по Москве (ЧЧ:ММ).", reply_markup=task_cancel_panel())
        return
    if flow == "off" or flow.startswith("to_"):
        await day_off_date(update, context, flow, date)
        return
    if flow in ("schedule", "mercs") and str(update.effective_user.id) not in (SCHEDULE_ADMIN_IDS if flow == "schedule" else ADMIN_IDS):
        await menu_text(update, context, "Доступно только администраторам.")
        return
    if flow=="schedule":
        if update.effective_chat.type!="private": return
        await deliver_schedule(update, context, date)
        return
    if flow=="mercs":
        await merc_summary(update,context,date)
        return
    uid=str(update.effective_user.id)
    snapshot={}
    await asyncio.to_thread(generate_schedule,date,update_state=False,snapshot=snapshot)
    choices=[]
    for pid,name in snapshot["names"].items():
        item=snapshot["expected"].get(pid,{}).get(uid,{})
        lead=any(s in norm(item.get("pos")) for s in ("шеф","бригадир"))
        allowed=(flow=="time" and uid in TIME_ALLOWED_IDS) or (flow=="hire" and uid in MERC_ALLOWED_IDS) or uid in ADMIN_IDS or lead
        if (flow=="unable" and item) or (flow in ("time","hire") and allowed): choices.append((pid,html.unescape(name)))
    context.user_data["wizard"]={"flow":flow,"date":date,"ids":[p for p,_ in choices]}
    await menu_text(update, context, f"{date:%d.%m.%Y} · выбери проект" if choices else "Нет доступных проектов.",
                         reply_markup=panel([[(n,f"wproj|{pid}")] for pid,n in choices] + [[("‹ Назад",f"begin|{flow}")]]))


def project_actions(uid, lead):
    rows = []
    if lead or uid in ADMIN_IDS or uid in MERC_ALLOWED_IDS:
        rows.append([("➕ Добавить наёмника", "begin|hire")])
    if lead or uid in ADMIN_IDS or uid in TIME_ALLOWED_IDS:
        rows.append([("🕐 Назначить сбор", "begin|time")])
    if uid in ADMIN_IDS:
        rows.append([("✏️ Правка расписания", "home|fix")])
    return rows


# План на период — самостоятельный обзор. Использует только чтение API и подтверждений.
def period_stamp(row, side):
    for field in (side + "_date_time", side, side + "_date"):
        value = row.get(field)
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value[:10])
            except ValueError:
                continue
            return value
    return ""


PLAN_ESTIMATE_STATUSES = {
    "смету утвердили": "✅ подтверждено",
    "документы подписаны": "✅ подтверждено",
    "бронь на оборудование": "🌫 условная бронь",
}


def estimate_status(detail, summary):
    def status_name(value):
        if isinstance(value, dict):
            for key in ("name", "title", "label"):
                name = status_name(value.get(key))
                if name:
                    return name
        if isinstance(value, str) and not value.strip().isdigit():
            return norm(value)
        return ""

    # Both responses can describe a project. Prefer the estimate's own
    # status over legacy top-level fields in either response.
    for row in (detail, summary):
        estimate = row.get("estimate")
        if isinstance(estimate, dict):
            name = status_name(estimate.get("status"))
            if name:
                return name
    for key in ("estimate_status", "estimate_status_name", "project_status", "status_name", "status"):
        for row in (detail, summary):
            name = status_name(row.get(key))
            if name:
                return name
    return ""


PLAN_EXCLUDED_NAMES = ("твц", "настроение", "пхд", "самовывоз", "нстр")


def excluded_from_period_plan(name):
    return any(fragment in norm(name) for fragment in PLAN_EXCLUDED_NAMES)


def period_plan(start, days):
    from collections import Counter, defaultdict

    end = start + timedelta(days=days - 1)
    dates = [start + timedelta(days=i) for i in range(days)]
    keys = [day.strftime("%d.%m.%Y") for day in dates]
    with sqlite3.connect(DB_PATH) as db:
        confirmed = set(db.execute(
            "SELECT project_id,tg_id,date FROM confirmations WHERE date IN (" +
            ",".join("?" for _ in keys) + ")", keys))
    pages = [f"🗓 <b>План на {days} дней · {start:%d.%m}–{end:%d.%m.%Y}</b>"]
    projects = {}
    for page in range(1, 101):
        batch = get_golova_data("projects", params={"page": page}).get("data")
        if not isinstance(batch, list):
            raise RuntimeError("Не получен список проектов")
        if not batch:
            break
        for project in batch:
            if (period_stamp(project, "end") or "9999")[:10] >= start.isoformat() and period_stamp(project, "start")[:10] <= end.isoformat():
                projects[project["id"]] = project
    else:
        raise RuntimeError("Список проектов получен не полностью")

    total = 0
    cards = []
    missing = []
    for pid, project in projects.items():
        if excluded_from_period_plan(project.get("name")):
            continue
        data = get_golova_data(f"projects/{pid}").get("data")
        if not isinstance(data, dict) or not isinstance(data.get("personnel"), list):
            raise RuntimeError(f"Не получен состав проекта {pid}")
        if excluded_from_period_plan(data.get("name")):
            continue
        first_stamp = period_stamp(data, "start") or period_stamp(project, "start")
        last_stamp = period_stamp(data, "end") or period_stamp(project, "end")
        first_date, last_date = first_stamp[:10], last_stamp[:10]
        if (last_date and last_date < start.isoformat()) or (first_date and first_date > end.isoformat()):
            continue
        status = estimate_status(data, project)
        if status and not any(phrase in status for phrase in PLAN_ESTIMATE_STATUSES):
            continue
        stages = {str(s["id"]): s for s in data.get("stages", [])}
        stage_days = defaultdict(set)
        for task in data.get("tasks", []):
            sid = str(task.get("stage_id"))
            stamp = period_stamp(task, "start")
            until = period_stamp(task, "end") or stamp
            if stamp and sid in stages and "итого" not in norm(stages[sid].get("name")):
                stage_days[sid].update(day for day in dates if stamp[:10] <= day.isoformat() <= until[:10])
        by_day = defaultdict(dict)
        project_total = 0
        shift_times = defaultdict(set)
        for day in dates:
            for sid, stage in stages.items():
                if "итого" in norm(stage.get("name")):
                    continue
                begins = period_stamp(stage, "start")
                ends = period_stamp(stage, "end") or begins
                if day in stage_days[sid] or (begins or ends) and (begins or ends)[:10] <= day.isoformat() <= ends[:10]:
                    by_day[day][sid] = Counter()
        for shift in usable_personnel(data):
            stamp = period_stamp(shift, "start")
            if not start.isoformat() <= stamp[:10] <= end.isoformat():
                continue
            day = datetime.fromisoformat(stamp[:10]).date()
            sid = str(shift.get("stage_id"))
            if "итого" in norm(stages.get(sid, {}).get("name")):
                continue
            counts = by_day[day].setdefault(sid, Counter())
            if stamp[11:16]:
                shift_times[(day, sid)].add(stamp[11:16])
            pos = position_key(shift.get("position")) or "без специальности"
            person = shift.get("user")
            if person:
                uid = TELEGRAM_MAPPING.get(int(person.get("id") or 0), (None, None))[0] or person.get("telegram_id")
                mark = "✅" if (pid, str(uid), day.strftime("%d.%m.%Y")) in confirmed else "⏳"
                label = person.get("full_name") or person.get("name") or "Сотрудник"
                counts[(pos, label, mark, str(person.get("id") or uid or label))] += 1
            else:
                counts[(pos, "", "🚨", "")] += 1
                project_total += 1
        if not by_day and not (first_date and last_date) and not any(
            start.isoformat() <= value <= end.isoformat() for value in (first_date, last_date)
        ):
            continue
        if not status:
            missing.append(str(pid))
            logging.warning("План: не получен текст статуса сметы, проект %s; поля статуса списка=%s, карточки=%s",
                            pid, [k for k in project if "status" in k], [k for k in data if "status" in k])
            continue
        category = next(label for phrase, label in PLAN_ESTIMATE_STATUSES.items() if phrase in status)
        runs = []
        for day, groups in sorted(by_day.items()):
            sections = []
            for sid, counts in groups.items():
                if not counts:
                    continue
                stage = stages.get(sid, {})
                name = stage.get("name") or "Без этапа"
                stamp = period_stamp(stage, "start")
                clock = stamp[11:16] if stamp[:10] == day.isoformat() else ""
                clock = clock or ", ".join(sorted(shift_times[(day, sid)]))
                title = html.escape(name) + (f", {clock}" if clock else "")
                sections.append((title, tuple(sorted(counts.items()))))
            if not sections:
                continue
            signature = tuple(sorted(sections, key=lambda item: (schedule_stage_order(html.unescape(item[0])), item[0])))
            if runs and runs[-1][1] + timedelta(days=1) == day and runs[-1][2] == signature:
                runs[-1][1] = day
            else:
                runs.append([day, day, signature])
        name = html.escape(data.get("name") or project.get("name") or str(pid))
        heading = f'{project_icon(pid, html.unescape(name))} <b><a href="https://pulsarpro.golova.io/zayavka/edit/id/{pid}#main_tab_5">{name}</a></b> · ID {pid}'
        def date_label(value):
            return datetime.fromisoformat(value).strftime("%d.%m.%Y")

        if first_date and last_date:
            period = date_label(first_date)
            if first_date != last_date:
                period += " — " + date_label(last_date)
        elif first_date:
            period = "с " + date_label(first_date) + " · окончание не указано"
        elif last_date:
            period = "по " + date_label(last_date) + " · начало не указано"
        else:
            period = "Даты мероприятия не указаны"
        body = [heading + " · " + category, f"📅 {period}"]
        if first_date and first_date < start.isoformat():
            body.append(f"В плане с {start:%d.%m.%Y}")
        for first, last, sections in runs:
            label = f"{first:%d.%m} ({WEEKDAYS_RU[first.weekday()][1]})"
            if last != first:
                label = f"{first:%d.%m}–{last:%d.%m} ({WEEKDAYS_RU[first.weekday()][1]}–{WEEKDAYS_RU[last.weekday()][1]})"
            body.extend(["", f"<b>{label}</b>"])
            for title, entries in sections:
                body.append(f"<b>{title}</b>")
                for (pos, person, mark, _), count in entries:
                    desc = html.escape(pos)
                    if person:
                        desc = f"{html.escape(person)} · {desc}" + (f" ×{count}" if count > 1 else "")
                    else:
                        desc += f" ×{count}" + (" в день" if last != first else "")
                    body.append(f"{mark} {get_icon(pos)} {desc}")
        if category == "🌫 условная бронь":
            body.append("Забронировано оборудование, персонал не утверждён: может не состояться.")
            body = [f"<i>{line}</i>" if line else "" for line in body]
        effective_start = max(first_date or min(by_day, default=start).isoformat(), start.isoformat())
        cards.append((effective_start, int(pid), "<blockquote>" + "\n".join(body) + "</blockquote>"))
        total += project_total
    for _, _, block in sorted(cards):
        append_schedule_block(pages, block, 3900)
    if missing:
        examples = ", ".join(missing[:5])
        append_schedule_block(pages, f"⚠️ План неполный. Голова не вернула название статуса сметы "
                              f"для проектов: {len(missing)} (ID: {examples}). Они пропущены.", 3900)
    append_schedule_block(pages, f"🚨 Всего вакансий на период: {total}", 3900)
    return pages


async def show_period_plan(query, uid, choice):
    if uid not in PLAN_ALLOWED_IDS or query.message.chat.type != "private":
        await query.answer("План доступен уполномоченным сотрудникам в личке.", show_alert=True)
        return
    await query.answer()
    if choice == "menu":
        await query.edit_message_text("План на период", reply_markup=panel([
            [("7 дней", "companyplan|7"), ("14 дней", "companyplan|14")],[("‹ Назад","navhome")]]))
        return
    if choice not in ("7", "14"):
        return
    try:
        pages = await asyncio.to_thread(period_plan, get_active_date()[0], int(choice))
    except Exception as exc:
        await query.message.reply_text(request_failure("Не удалось собрать полный план из Головы", exc))
        return
    for index, page in enumerate(pages):
        send = query.message.reply_text if index else query.edit_message_text
        await send(page, parse_mode="HTML", disable_web_page_preview=True, reply_markup=panel([[("‹ Назад","companyplan|menu")]]) if not index else None)


async def private_home(update, context, uid):
    missing = False
    marker = object()
    rows = []
    text = ["Диспетчер расписания"]
    lead = False
    if employee(uid):
        rows.append([("📋 Мой план", "period|own|7")])
        active, _, ds = get_active_date()
        try:
            with sqlite3.connect(DB_PATH) as db:
                record = db.execute("SELECT body FROM home_roster WHERE day=?", (ds,)).fetchone()
                missing = record is None
                shifts = sorted((r for r in json.loads(record[0]) if r["tg"]==uid),key=lambda r:r["time"]) if record else []
                lead = any(any(role in norm(r["role"]) for role in ("бригадир","шеф")) for r in shifts)
                answered = {str(pid) for pid, in db.execute(
                    "SELECT project_id FROM confirmations WHERE date=? AND tg_id=? "
                    "UNION SELECT project_id FROM refusals WHERE date=? AND tg_id=?",
                    (ds, uid, ds, uid))}
            pending = [r for r in shifts if r["pid"] not in answered]
            if pending:
                first = pending[0]
                text.append(f"Ждёт ответа · {ds}\n{first['time'][11:16]} · {first['project'][:180]}")
                if len(pending) > 1:
                    text.append(f"Смен ожидают ответа: {len(pending)}")
                rows.append([("✅ Подтвердить смены", f"self|confirm|{ds}")])
        except Exception:
            logging.exception("Не удалось собрать сводку для личного меню")
            text.append("Сводка смен временно недоступна.")
        rows.insert(1, [("🌴 Выходной", "begin|off")])
    if uid in SCHEDULE_ADMIN_IDS:
        rows.append([("📅 Расписание на дату", "begin|schedule")])
    if uid in PLAN_ALLOWED_IDS:
        rows.append([("🗓 План на период", "companyplan|menu")])
    context.user_data["home_lead"] = lead
    if project_actions(uid, lead):
        rows.append([("🧭 Управление проектом", "home|project")])
    if uid in REPORT_ADMIN_IDS:
        rows.append([("📊 Отчет ТВЦ-Нстр", "menu_report")])
        rows.append([("📋 Задания", "task|menu")])
    if uid in ADMIN_IDS | REPORT_ADMIN_IDS:
        rows.append([("📈 Другие отчеты", "home|reports")])
    if uid in POST_ADMIN_IDS or uid in STOP_ALLOWED_IDS:
        rows.append([("📢 Публикации и рассылки", "home|posts")])
    await menu_text(update, context, "\n\n".join(text), reply_markup=panel(rows) if rows else None)
    if missing:
        context.user_data["home_marker"] = marker
        context.application.create_task(finish_home_load(update,context,uid,ds,active,marker))


async def start(update, context):
    context.user_data.pop("custompoll_draft", None)
    context.user_data.pop("task_draft", None)
    uid = str(update.effective_user.id)
    if update.effective_chat.type == "private":
        await private_home(update, context, uid)
        return
    rows = []
    if uid in POST_ADMIN_IDS:
        rows.append([("📢 Создать пост", "admin_post")])
    if uid in REPORT_ADMIN_IDS:
        rows.append([("📊 Отчет ТВЦ-Нстр", "menu_report")])
    await update.message.reply_text("Диспетчер расписания. Личное меню открывается командой /start в личке.",
                                    reply_markup=panel(rows) if rows else None)

async def schedule_cmd(update, context):
    if str(update.effective_user.id) not in SCHEDULE_ADMIN_IDS:
        await update.effective_message.reply_text("Полное расписание доступно администраторам. Свои смены можно посмотреть в личке через «Мой план».")
        return
    is_private = update.effective_chat.type == "private"

    now = datetime.now(MSK_TZ)
    target_date = now.date() if now.hour < 16 else now.date() + timedelta(days=1)
    if context.args:
        try:
            target_date = parse_period(context.args[0])
        except ValueError:
            await update.message.reply_text(DATE_HINT)
            return

    await deliver_schedule(update, context, target_date)


async def deliver_schedule(update, context, target_date):
    private = update.effective_chat.type == "private"
    ds = target_date.strftime("%d.%m.%Y")
    progress = await menu_text(update, context, f"⏳ Собираю расписание на {ds}…")
    try:
        texts = await asyncio.to_thread(generate_schedule, target_date, update_state=not private)
        if private and update.callback_query:
            await progress.edit_text(texts[0], parse_mode="HTML", disable_web_page_preview=True,
                                     reply_markup=panel([[("‹ Назад","begin|schedule")]]))
            if len(texts) > 1:
                await sync_schedule(context.bot, update.effective_chat.id, ds, texts[1:], private=True)
            return
        await sync_schedule(context.bot, update.effective_chat.id, ds, texts, private=private, publish=not private)
        await progress.edit_text(f"✅ Расписание на {ds} отправлено.")
    except ScheduleDeliveryUnknown as exc:
        logging.warning("Расписание %s: %s", ds, exc, exc_info=True)
        await progress.edit_text(str(exc))
    except Exception as exc:
        await progress.edit_text(request_failure(f"Не удалось вывести расписание на {ds}", exc))


async def send_daily_schedule(context):
    if is_autopost_disabled(): return
    tmr = (datetime.now(MSK_TZ) + timedelta(days=1)).date()
    date_str = tmr.strftime("%d.%m.%Y")
    texts = await asyncio.to_thread(generate_schedule, tmr)

    for p_id, is_closed in PROJECT_IS_CLOSED.items():
        if is_closed: await check_and_notify_closure(context, p_id, date_str)
    try:
        await sync_schedule(context.bot, MAIN_CHAT_ID, date_str, texts, publish=True)
    except Exception:
        logging.exception("Ошибка автоматической публикации расписания на %s", date_str)

# ================= MAIN =================
async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("poll", "Создать опрос сотрудников"),
        BotCommand("tasks", "Задания сотрудникам"),
        BotCommand("myshifts","Мои смены на неделю или месяц"),
        BotCommand("mercs","Сводка наёмников"),
        BotCommand("busy","Занятость сотрудника"),
        BotCommand("stat","Статистика ответов"),
        BotCommand("start", "Запустить бота / Админ-меню"),
        BotCommand("schedule", "Расписание на дату"),
        BotCommand("report", "Отчет ТВЦ-Нстр"),
        BotCommand("stop_all", "Приостановить авторассылки"),
        BotCommand("stop_off", "Возобновить авторассылки"),
        BotCommand("undo", "Отменить случайный отказ от смены"),
        BotCommand("unfix", "Снять правку расписания"),
        BotCommand("resync_mercs", "Сверить наёмников за дату"),
        BotCommand("force_accept", "Подтвердить назначение вручную"),
        BotCommand("fix", "Правка расписания (ответом на сообщение бота)")
    ])

# Задания: отдельные таблицы и обработчики, время хранится по Москве.
TASK_REPEATS = {"once": "Один раз", "daily": "Каждый день",
                "weekly": "Каждую неделю", "monthly": "Каждый месяц"}


def init_tasks_db():
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS staff_tasks (
            id INTEGER PRIMARY KEY, creator TEXT NOT NULL, employee TEXT NOT NULL,
            employee_name TEXT NOT NULL, body TEXT NOT NULL, repeat TEXT NOT NULL,
            anchor TEXT NOT NULL, next_due TEXT, active INTEGER NOT NULL DEFAULT 1)""")
        db.execute("""CREATE TABLE IF NOT EXISTS staff_task_runs (
            id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL, due TEXT NOT NULL,
            state TEXT NOT NULL, message_id INTEGER, completed_at TEXT,
            notified INTEGER NOT NULL DEFAULT 0, UNIQUE(task_id,due))""")


def task_next(anchor, repeat, after):
    if repeat == "once":
        return None
    if repeat in ("daily", "weekly"):
        step = timedelta(days=1 if repeat == "daily" else 7)
        count = max(1, (after - anchor) // step + 1)
        return anchor + count * step
    month = max(0, (after.year - anchor.year) * 12 + after.month - anchor.month)
    for offset in (month, month + 1):
        year, index = divmod(anchor.year * 12 + anchor.month - 1 + offset, 12)
        candidate = anchor.replace(year=year, month=index + 1,
                                   day=min(anchor.day, calendar.monthrange(year, index + 1)[1]))
        if candidate > after:
            return candidate
    raise ValueError("Не удалось рассчитать дату задания")


def find_task_staff(surname, *, initials=False):
    matches = {}
    for page in range(1, 101):
        batch = get_golova_data("users", params={"page": page})["data"]
        if not isinstance(batch, list):
            raise GolovaError("Не получен список сотрудников.")
        if not batch:
            return matches
        for person in batch:
            name = person.get("full_name") or person.get("name") or ""
            if norm(surname) not in norm(name):
                continue
            tg = TELEGRAM_MAPPING.get(int(person.get("id") or 0), (None, None))[0] or person.get("telegram_id")
            if tg:
                matches[str(tg)] = staff_short_name(person) if initials else name
    raise GolovaError("Список сотрудников получен не полностью.")


def task_cancel_panel():
    return panel([[("❌ Отмена", "task|cancel")]])


async def tasks_cmd(update, context):
    if str(update.effective_user.id) not in REPORT_ADMIN_IDS:
        await update.effective_message.reply_text("Создание заданий доступно администраторам.")
        return
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Открой /tasks в личке с ботом.")
        return
    context.user_data.pop("task_draft", None)
    context.user_data.pop("wizard", None)
    await menu_text(update, context, "📋 Задания", reply_markup=panel([
        [("➕ Создать", "task|new"), ("Созданные задания", "task|list")],[("‹ Назад","navhome")]]))


async def task_preview(update, context, draft):
    moment = datetime.fromisoformat(draft["anchor"])
    await menu_text(update, context,
        f"📋 {draft['employee_name']}\n\n{draft['body']}\n\n"
        f"{TASK_REPEATS[draft['repeat']]} · с {moment:%d.%m.%Y %H:%M} МСК",
        reply_markup=panel([[("✅ Сохранить", f"task|save|{draft['token']}")],
                            [("✏️ Изменить текст", "task|text"), ("❌ Отмена", "task|cancel")]]))


async def task_text(update, context):
    draft = context.user_data.get("task_draft")
    if not draft:
        return False
    if update.effective_chat.type != "private" or str(update.effective_user.id) not in REPORT_ADMIN_IDS:
        return False
    msg = update.effective_message
    text = msg.text.strip()
    step = draft["step"]
    if step == "surname":
        if len(text) < 2:
            await menu_text(update, context, "Введи минимум две буквы фамилии.")
            return True
        try:
            matches = await asyncio.to_thread(find_task_staff, text)
        except Exception as exc:
            await menu_text(update, context, request_failure("Не удалось найти сотрудника", exc))
            return True
        if not matches:
            await menu_text(update, context, "Нет совпадений с Telegram ID. Проверь фамилию или привязку сотрудника в Голове.")
            return True
        draft["choices"] = matches
        await menu_text(update, context, "Выбери сотрудника.", reply_markup=panel(
            [[(name[:80], f"task|employee|{tg}")] for tg, name in list(matches.items())[:40]] +
            [[("❌ Отмена", "task|cancel")]]))
    elif step == "body":
        if len(text.encode("utf-16-le")) // 2 > 2500:
            await menu_text(update, context, "Сократи текст до 2500 символов.")
            return True
        draft["body"] = text
        draft["step"] = "repeat"
        await menu_text(update, context, "Как часто отправлять?", reply_markup=panel(
            [[(label, f"task|repeat|{key}")] for key, label in TASK_REPEATS.items()] +
            [[("❌ Отмена", "task|cancel")]]))
    elif step in ("date","clock"):
        try:
            date_text, clock = (draft["day"], text) if step == "clock" else text.rsplit(maxsplit=1)
            if not re.fullmatch(r"\d{2}:\d{2}", clock):
                raise ValueError()
            moment = datetime.combine(parse_period(date_text), datetime.strptime(clock, "%H:%M").time(), MSK_TZ)
            if moment <= datetime.now(MSK_TZ):
                raise ValueError()
        except ValueError:
            draft["step"] = "date"
            await menu_text(update, context, "Выбери будущую дату и время.", reply_markup=date_panel("task"))
            return True
        draft["anchor"] = moment.isoformat()
        draft["step"] = "review"
        await task_preview(update, context, draft)
    else:
        await menu_text(update, context, "Продолжи кнопками или отмени создание.", reply_markup=task_cancel_panel())
    return True


async def task_buttons(update, context, parts):
    query = update.callback_query
    uid = str(query.from_user.id)
    action = parts[1]
    if query.message.chat.type != "private":
        await query.answer("Открой личку с ботом.", show_alert=True)
        return
    if action == "done":
        run_id = int(parts[2])
        with sqlite3.connect(DB_PATH) as db:
            row = db.execute("""SELECT r.state,t.employee FROM staff_task_runs r
                JOIN staff_tasks t ON t.id=r.task_id WHERE r.id=?""", (run_id,)).fetchone()
            if not row or row[1] != uid:
                await query.answer("Это задание другого сотрудника.", show_alert=True)
                return
            changed = db.execute("""UPDATE staff_task_runs SET state='done',completed_at=?
                WHERE id=? AND state IN ('sending','sent','unknown')""",
                (datetime.now(MSK_TZ).isoformat(), run_id)).rowcount
        await query.answer("Выполнение сохранено." if changed else "Выполнение уже отмечено.")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except BadRequest:
            pass
        await task_notify_done(context)
        return
    if uid not in REPORT_ADMIN_IDS:
        await query.answer("Нет прав.", show_alert=True)
        return
    await query.answer()
    msg = query.message
    if action == "menu":
        await tasks_cmd(update, context)
        return
    if action == "cancel":
        context.user_data.pop("task_draft", None)
        await menu_text(update, context, "Создание отменено.")
        return
    if action == "new":
        context.user_data.pop("wizard", None)
        context.user_data["task_draft"] = {"step": "surname", "token": os.urandom(8).hex()}
        await menu_text(update, context, "Введи фамилию сотрудника.", reply_markup=task_cancel_panel())
        return
    if action == "list":
        page = max(0, int(parts[2])) if len(parts) == 3 else 0
        with sqlite3.connect(DB_PATH) as db:
            rows = db.execute("SELECT id,employee_name,active FROM staff_tasks ORDER BY id DESC LIMIT 21 OFFSET ?",
                              (page*20,)).fetchall()
        buttons = [[(f"{'▶️' if active else '⏸'} №{tid} · {name}"[:80], f"task|view|{tid}")]
                   for tid, name, active in rows[:20]]
        if page:
            buttons.append([("◀️",f"task|list|{page-1}")])
        if len(rows)>20:
            buttons.append([("▶️",f"task|list|{page+1}")])
        buttons.append([("‹ Назад","task|menu")])
        await menu_text(update, context, "Созданные задания" if rows else "Созданных заданий пока нет.", reply_markup=panel(buttons))
        return
    if action in ("view", "pause", "resume", "delete", "edit"):
        tid = int(parts[2])
        with sqlite3.connect(DB_PATH) as db:
            row = db.execute("SELECT * FROM staff_tasks WHERE id=?", (tid,)).fetchone()
            if not row:
                await msg.reply_text("Задание не найдено.")
                return
            if action == "pause":
                db.execute("UPDATE staff_tasks SET active=0 WHERE id=?", (tid,))
            elif action == "resume" and row[5] != "cancelled":
                now = datetime.now(MSK_TZ)
                anchor = datetime.fromisoformat(row[6])
                due = row[7]
                if not due or datetime.fromisoformat(due) <= now:
                    next_date = task_next(anchor, row[5], now)
                    due = next_date.isoformat() if next_date else None
                db.execute("UPDATE staff_tasks SET active=?,next_due=? WHERE id=?", (int(bool(due)), due, tid))
            elif action == "delete":
                db.execute("UPDATE staff_tasks SET active=0,repeat='cancelled' WHERE id=?", (tid,))
        if action == "edit":
            context.user_data["task_draft"] = {
                "step": "body", "token": os.urandom(8).hex(), "edit_id": tid,
                "employee": row[2], "employee_name": row[3]}
            await menu_text(update, context, "Введи новый текст, затем выбери периодичность и дату начала.",
                                 reply_markup=task_cancel_panel())
            return
        with sqlite3.connect(DB_PATH) as db:
            row = db.execute("SELECT * FROM staff_tasks WHERE id=?", (tid,)).fetchone()
            runs = db.execute("""SELECT due,state,completed_at FROM staff_task_runs
                WHERE task_id=? ORDER BY due DESC LIMIT 5""", (tid,)).fetchall()
        due = datetime.fromisoformat(row[7]).strftime("%d.%m.%Y %H:%M") if row[7] else "—"
        state = "Включено" if row[8] else "Приостановлено или завершено"
        lines = [f"📋 №{tid} · {row[3]}", row[4],
                 f"{TASK_REPEATS.get(row[5], 'Отменено')} · {state}", f"Следующая отправка: {due} МСК"]
        labels = {"done": "✅ Выполнено", "sent": "⏳ Ждёт выполнения",
                  "unknown": "⚠️ Доставка не подтверждена", "sending": "Отправляется", "failed": "❌ Не доставлено"}
        for due_at, status, completed in runs:
            line = f"{datetime.fromisoformat(due_at):%d.%m %H:%M} · {labels.get(status,status)}"
            if completed:
                line += f" · {datetime.fromisoformat(completed):%d.%m %H:%M}"
            lines.append(line)
        buttons = [] if row[5] == "cancelled" else [
            [("✏️ Изменить", f"task|edit|{tid}"), ("⏸ Пауза", f"task|pause|{tid}")],
            [("▶️ Возобновить", f"task|resume|{tid}"), ("Отменить задание", f"task|delete|{tid}")]]
        buttons.append([("‹ Назад","task|list")])
        for i,chunk in enumerate(split_text_safely(html.escape("\n\n".join(lines)))):
            if i:
                await msg.reply_text(chunk, parse_mode="HTML")
            else:
                await menu_text(update,context,chunk,parse_mode="HTML",reply_markup=panel(buttons))
        return
    draft = context.user_data.get("task_draft")
    if not draft:
        await msg.reply_text("Открой /tasks и начни создание заново.")
        return
    if action == "employee" and draft["step"] == "surname":
        tg = parts[2]
        if tg not in draft.get("choices", {}):
            return
        draft.update(employee=tg, employee_name=draft["choices"][tg], step="body")
        await menu_text(update, context, "Введи текст задания.", reply_markup=task_cancel_panel())
    elif action == "repeat" and draft["step"] == "repeat" and parts[2] in TASK_REPEATS:
        draft.update(repeat=parts[2], step="date")
        await menu_text(update, context, "Выбери дату начала.", reply_markup=date_panel("task"))
    elif action == "text" and draft["step"] == "review":
        draft["step"] = "body"
        await menu_text(update, context, "Введи новый текст задания.", reply_markup=task_cancel_panel())
    elif action == "save" and draft["step"] == "review" and parts[2] == draft["token"]:
        if datetime.fromisoformat(draft["anchor"]) <= datetime.now(MSK_TZ):
            draft["step"] = "date"
            await menu_text(update, context, "Выбери будущую дату.", reply_markup=date_panel("task"))
            return
        with sqlite3.connect(DB_PATH) as db:
            values = (draft["employee"], draft["employee_name"], draft["body"], draft["repeat"],
                      draft["anchor"], draft["anchor"])
            if draft.get("edit_id"):
                db.execute("""UPDATE staff_tasks SET employee=?,employee_name=?,body=?,repeat=?,
                    anchor=?,next_due=?,active=1 WHERE id=?""", (*values, draft["edit_id"]))
                tid = draft["edit_id"]
            else:
                tid = db.execute("""INSERT INTO staff_tasks
                    (creator,employee,employee_name,body,repeat,anchor,next_due) VALUES(?,?,?,?,?,?,?)""",
                    (uid, *values)).lastrowid
        context.user_data.pop("task_draft", None)
        await menu_text(update, context, f"✅ Задание №{tid} сохранено.", reply_markup=panel([[("Открыть", f"task|view|{tid}")]]))


async def task_notify_done(context):
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("""SELECT r.id,t.creator,t.employee_name,r.due,r.completed_at,t.id
            FROM staff_task_runs r JOIN staff_tasks t ON t.id=r.task_id
            WHERE r.state='done' AND r.notified=0""").fetchall()
    for rid, creator, name, due, completed, tid in rows:
        try:
            await context.bot.send_message(chat_id=creator,
                text=f"✅ {name} выполнил задание №{tid}.\nОтправка: {datetime.fromisoformat(due):%d.%m.%Y %H:%M}"
                     f"\nВыполнено: {datetime.fromisoformat(completed):%d.%m.%Y %H:%M} МСК")
        except Exception:
            logging.exception("Не доставлено уведомление о выполнении задания %s", rid)
            continue
        with sqlite3.connect(DB_PATH) as db:
            db.execute("UPDATE staff_task_runs SET notified=1 WHERE id=?", (rid,))


async def task_tick(context):
    if is_autopost_disabled():
        return
    now = datetime.now(MSK_TZ)
    # An interrupted send cannot safely be repeated: Telegram might have received it.
    with sqlite3.connect(DB_PATH) as db:
        interrupted = db.execute("""SELECT r.id,t.creator FROM staff_task_runs r
            JOIN staff_tasks t ON t.id=r.task_id WHERE r.state='sending'""").fetchall()
        db.execute("UPDATE staff_task_runs SET state='unknown' WHERE state='sending'")
    for rid, creator in interrupted:
        try:
            await context.bot.send_message(chat_id=creator,
                text=f"⚠️ Доставка задания, отправка №{rid}, не подтверждена после перезапуска. Проверь сотрудника.")
        except Exception:
            logging.exception("Не доставлено предупреждение о задании %s", rid)
    await task_notify_done(context)
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("""SELECT * FROM staff_tasks WHERE active=1 AND next_due<=?
            ORDER BY next_due,id""", (now.isoformat(),)).fetchall()
    for row in rows:
        tid, creator, employee_id, name, body, repeat, anchor_text, due, active = row
        anchor = datetime.fromisoformat(anchor_text)
        next_date = task_next(anchor, repeat, now)
        with sqlite3.connect(DB_PATH) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT active,next_due FROM staff_tasks WHERE id=?", (tid,)).fetchone()
            if not current or current != (1, due):
                continue
            inserted = db.execute("""INSERT OR IGNORE INTO staff_task_runs(task_id,due,state)
                VALUES(?,?,'sending')""", (tid, due))
            if not inserted.rowcount:
                continue
            run_id = inserted.lastrowid
            db.execute("UPDATE staff_tasks SET next_due=?,active=? WHERE id=?",
                       (next_date.isoformat() if next_date else None, int(next_date is not None), tid))
        try:
            sent = await context.bot.send_message(chat_id=employee_id,
                text=f"📋 Задание №{tid}\n{body}\n\nЗа {datetime.fromisoformat(due):%d.%m.%Y %H:%M} МСК",
                reply_markup=panel([[("✅ Выполнено", f"task|done|{run_id}")]]))
        except Exception as exc:
            state = "failed" if isinstance(exc, (Forbidden, BadRequest)) else "unknown"
            with sqlite3.connect(DB_PATH) as db:
                db.execute("UPDATE staff_task_runs SET state=? WHERE id=? AND state='sending'", (state, run_id))
            logging.exception("Ошибка доставки задания %s", tid)
            try:
                await context.bot.send_message(chat_id=creator,
                    text=f"⚠️ Задание №{tid} для {name}: " +
                    ("не доставлено. Попроси сотрудника открыть бота и нажать /start." if state == "failed"
                     else "доставка не подтверждена. Проверь личку сотрудника перед повторной отправкой."))
            except Exception:
                logging.exception("Не доставлено предупреждение создателю задания %s", tid)
            continue
        with sqlite3.connect(DB_PATH) as db:
            db.execute("""UPDATE staff_task_runs SET message_id=?,state=CASE WHEN state='done'
                THEN state ELSE 'sent' END WHERE id=?""", (sent.message_id, run_id))



# Самостоятельные опросы: отвечают сотрудники из TELEGRAM_MAPPING.
POLL_LOCK = asyncio.Lock()


def init_staff_polls():
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS staff_polls (
            id INTEGER PRIMARY KEY, creator TEXT NOT NULL, chat_id INTEGER NOT NULL,
            message_id INTEGER, question TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS staff_poll_answers (
            poll_id INTEGER NOT NULL, tg_id TEXT NOT NULL, name TEXT NOT NULL,
            PRIMARY KEY(poll_id,tg_id))""")

        for table, column, definition in (
            ("staff_polls", "done_label", "TEXT NOT NULL DEFAULT 'Сдал'"),
            ("staff_polls", "pending_label", "TEXT"),
            ("staff_polls", "month_key", "TEXT"),
            ("staff_polls", "custom", "INTEGER NOT NULL DEFAULT 0"),
            ("staff_poll_answers", "answer", "TEXT NOT NULL DEFAULT 'done'"),
        ):
            if column not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS staff_poll_month ON staff_polls(month_key)")


def poll_view(pid, question, done, pending, answers, *, custom=False):
    lines = [f"<b>{html.escape(question)}</b>"]
    buttons = []
    for state, icon, label in (("done", "✅", done), ("pending", "🔴" if custom else "⏳", pending)):
        if not label:
            continue
        names = sorted(name for name, status in answers if status == state)
        heading = "Сдали" if not custom and state == "done" and label == "Сдал" else label
        lines.extend(["", f"{icon} {html.escape(heading)} · {len(names)}"])
        lines.extend(html.escape(name) for name in names)
        buttons.append([(f"{icon} {label}", f"staffpoll|{pid}|{state}")])
    return dict(text="\n".join(lines), parse_mode="HTML", reply_markup=panel(buttons))


async def publish_staff_poll(bot, chat, creator, question, done, pending, month=None, *, custom=False):
    with sqlite3.connect(DB_PATH) as db:
        cur = db.execute("""INSERT INTO staff_polls(chat_id,creator,question,done_label,pending_label,month_key,custom)
                            VALUES(?,?,?,?,?,?,?) ON CONFLICT(month_key) DO NOTHING""",
                         (chat, creator, question, done, pending, month, int(custom)))
        if not cur.rowcount:
            return
        pid = cur.lastrowid
    sent = await bot.send_message(chat_id=chat, **poll_view(pid, question, done, pending, [], custom=custom))
    with sqlite3.connect(DB_PATH) as db:
        db.execute("UPDATE staff_polls SET message_id=? WHERE id=?", (sent.message_id, pid))


async def monthly_staff_poll(context):
    now = datetime.now(MSK_TZ)
    if now.day != calendar.monthrange(now.year, now.month)[1] - 2 or now.hour < 10:
        return
    if not MAIN_CHAT_ID or is_autopost_disabled():
        return
    await publish_staff_poll(context.bot, MAIN_CHAT_ID, "auto", "А ты сдал?", "Сдал",
                             "Не сдал, но скоро сдам", now.strftime("%Y-%m"))


async def custompoll_cmd(update, context):
    if str(update.effective_user.id) != "359671726":
        await update.effective_message.reply_text("Команда доступна только Соколову.")
        return
    private = update.effective_chat.type == "private"
    chat = MAIN_CHAT_ID if private else update.effective_chat.id
    destination = "основной чат" if private else (update.effective_chat.title or "группу")
    if context.args:
        # Keep the previous command syntax for existing callers.
        fields = [part.strip() for part in " ".join(context.args).split("|")]
        if len(fields) != 3 or not all(fields) or any(len(f.encode("utf-16-le")) // 2 > limit
                                                      for f, limit in zip(fields, (500, 60, 60))):
            await update.effective_message.reply_text("Введи /custompoll без параметров для пошагового создания.")
            return
        context.user_data.pop("custompoll_draft", None)
        await finish_custompoll(update, context, chat, fields)
        return
    prompt = f"Куда отправлю опрос: {destination}.\n1/3. Введи текст сообщения. Для отмены — /start."
    try:
        if private:
            await menu_text(update,context,prompt)
        else:
            sent = await context.bot.send_message(chat_id=update.effective_user.id, text=prompt)
            context.user_data["nav_message"] = sent.message_id
    except (BadRequest, Forbidden):
        await update.effective_message.reply_text("Открой личку с ботом, нажми /start и повтори команду.")
        return
    context.user_data["custompoll_draft"] = {"chat": chat, "fields": []}
    if not private:
        await update.effective_message.reply_text("Продолжи создание опроса в личке с ботом.")


async def custompoll_text(update, context):
    draft = context.user_data.get("custompoll_draft")
    if draft is None or update.effective_chat.type != "private" or str(update.effective_user.id) != "359671726":
        return False
    fields = draft["fields"]
    value = update.message.text.strip()
    limit = 60 if fields else 500
    if not value or len(value.encode("utf-16-le")) // 2 > limit:
        await menu_text(update,context,f"Введи текст длиной от 1 до {limit} символов.")
        return True
    fields.append(value)
    if len(fields) == 1:
        await menu_text(update,context,"2/3. Введи текст первой кнопки ✅.")
    elif len(fields) == 2:
        await menu_text(update,context,"3/3. Введи текст второй кнопки 🔴. После этого опрос появится в чате.")
    else:
        context.user_data.pop("custompoll_draft")
        await finish_custompoll(update, context, draft["chat"], fields)
    return True


async def finish_custompoll(update, context, chat, fields):
    try:
        await publish_staff_poll(context.bot, chat, str(update.effective_user.id), *fields, custom=True)
    except Exception:
        logging.exception("Не подтверждена публикация пользовательского опроса")
        await menu_text(update,context,"Проверь чат перед повторной отправкой.")
        return
    if update.effective_chat.type == "private":
        await menu_text(update,context,"Опрос опубликован.")


async def poll_cmd(update, context):
    uid = str(update.effective_user.id)
    if uid not in REPORT_ADMIN_IDS:
        await update.effective_message.reply_text("Создать опрос может только администратор.")
        return
    if update.effective_chat.type not in ("group", "supergroup"):
        await update.effective_message.reply_text("Отправь /poll в общий чат. Можно добавить свой вопрос: /poll А ты сдал?")
        return
    question = " ".join(context.args).strip() or "А ты сдал?"
    if len(question.encode("utf-16-le")) // 2 > 500:
        await update.effective_message.reply_text("Сократи вопрос до 500 символов.")
        return
    try:
        await publish_staff_poll(context.bot, update.effective_chat.id, uid, question, "Сдал", "Не сдал, но скоро сдам")
    except Exception:
        logging.exception("Не подтверждена публикация опроса")
        await update.effective_message.reply_text("Проверь чат перед повторной отправкой.")


async def staff_poll_answer(update, context, parts):
    query = update.callback_query
    uid = str(query.from_user.id)
    if not employee(uid):
        await query.answer("Опрос для сотрудников. Твой Telegram ID должен быть в списке бота.", show_alert=True)
        return
    state = parts[2] if len(parts) == 3 else "done"
    if len(parts) not in (2, 3) or state not in ("done", "pending") or not parts[1].isdigit():
        await query.answer("Опрос недоступен.")
        return
    poll_id = int(parts[1])
    async with POLL_LOCK:
        cache = context.bot_data.get("poll_directory")
        if not cache or cache[0] < monotonic() or uid not in cache[1]:
            try:
                directory = await asyncio.to_thread(find_task_staff, "", initials=True)
            except Exception:
                logging.exception("Не удалось загрузить справочник сотрудников для опроса")
                if not cache or uid not in cache[1]:
                    await query.answer("Справочник недоступен. Попробуй ещё раз.", show_alert=True)
                    return
            else:
                cache = (monotonic() + 3600, directory)
                context.bot_data["poll_directory"] = cache
        directory = cache[1]
        if not directory.get(uid):
            await query.answer("Для твоего ID в справочнике нет ФИО.", show_alert=True)
            return
        with sqlite3.connect(DB_PATH) as db:
            row = db.execute("SELECT chat_id,message_id,question,done_label,pending_label,custom FROM staff_polls WHERE id=?", (poll_id,)).fetchone()
            if not row or row[0] != query.message.chat_id or row[1] not in (None, query.message.message_id) or (state == "pending" and not row[4]):
                await query.answer("Опрос недоступен.", show_alert=True)
                return
            if row[1] is None:
                db.execute("UPDATE staff_polls SET message_id=? WHERE id=?", (query.message.message_id, poll_id))
            db.execute("""INSERT INTO staff_poll_answers(poll_id,tg_id,name,answer) VALUES(?,?,?,?)
                          ON CONFLICT(poll_id,tg_id) DO UPDATE SET name=excluded.name, answer=excluded.answer""",
                       (poll_id, uid, directory[uid], state))
            answers = [(directory.get(tg) or f"Сотрудник ID {tg}", status) for tg, status in db.execute(
                "SELECT tg_id,answer FROM staff_poll_answers WHERE poll_id=?", (poll_id,))]
        await query.answer("Отметка сохранена.")
        try:
            await query.edit_message_text(**poll_view(poll_id, *row[2:5], answers, custom=bool(row[5])))
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():
                logging.exception("Не обновлён опрос %s", poll_id)
                await query.message.reply_text("Ответ сохранён. Список пока не обновился — нажми «Сдал» ещё раз.")
        except Exception:
            logging.exception("Не обновлён опрос %s", poll_id)
            await query.message.reply_text("Ответ сохранён. Список пока не обновился — нажми «Сдал» ещё раз.")



def main():
    if not TELEGRAM_BOT_TOKEN: logging.error("❌ Токен не найден!"); return
    init_db()
    init_tasks_db()
    init_staff_polls()
    logging.info(f"✅ База данных готова: {DB_PATH}")
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()

    for command,handler in (("busy",busy_cmd),("myshifts",myshifts_cmd),("stat",stat_cmd),("mercs",mercs_cmd)):
        app.add_handler(CommandHandler(command,handler))
    app.add_handler(MessageHandler(filters.COMMAND, clear_home_marker), group=-1)
    app.add_handler(CommandHandler("custompoll", custompoll_cmd))
    app.add_handler(CommandHandler("poll", poll_cmd))
    app.add_handler(CommandHandler("tasks", tasks_cmd))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("schedule", schedule_cmd))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("time", time_cmd))
    app.add_handler(CommandHandler("resync_mercs", resync_mercs))
    app.add_handler(CommandHandler("stop_all", stop_all_cmd))
    app.add_handler(CommandHandler("stop_off", stop_off_cmd))
    app.add_handler(CommandHandler("undo", undo_cmd))
    app.add_handler(CommandHandler("force_accept", force_accept_cmd))
    app.add_handler(CommandHandler("fix", fix_cmd))
    app.add_handler(CommandHandler("unfix", unfix_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_request))

    app.job_queue.run_daily(send_daily_schedule, time=time(hour=16, minute=0, tzinfo=MSK_TZ))

    app.job_queue.run_daily(remind_unconfirmed, time=time(hour=17, minute=0, tzinfo=MSK_TZ))
    app.job_queue.run_daily(remind_unconfirmed, time=time(hour=19, minute=0, tzinfo=MSK_TZ))
    app.job_queue.run_daily(remind_unconfirmed, time=time(hour=21, minute=0, tzinfo=MSK_TZ))

    for h in range(8, 22):
        app.job_queue.run_daily(hourly_vacancy_check, time=time(hour=h, minute=0, tzinfo=MSK_TZ))

    app.job_queue.run_repeating(monthly_staff_poll, interval=60, first=5)
    app.job_queue.run_daily(auto_monthly_report, time=time(hour=11, minute=0, tzinfo=MSK_TZ))
    app.job_queue.run_repeating(catchup_monthly_report, interval=3600, first=300)

    app.job_queue.run_repeating(cleanup_personal, interval=3600, first=30)
    app.job_queue.run_daily(auto_cleanup_db, time=time(hour=3, minute=0, tzinfo=MSK_TZ))

    app.job_queue.run_repeating(task_tick, interval=30, first=10,
                                job_kwargs={"max_instances": 1, "coalesce": True})
    logging.info("Бот v11.91 запущен.")
    app.run_polling()

if __name__ == "__main__":
    main()