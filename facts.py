import os
import json
import time
import uuid
import base64
import io
import hashlib
import random
import re
import traceback

import requests
from collections import Counter
from datetime import datetime, timedelta, date

from flask import Flask, request, jsonify, render_template, Response
from dotenv import load_dotenv

# Локальная база фактов: если файла facts.py нет — сервер всё равно стартует
try:
    from facts import find_fact
except Exception:
    def find_fact(_key):
        return None
    print("⚠️ facts.py не найден — локальная база отключена")


# ============================================================
# БАЗОВАЯ НАСТРОЙКА
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, '.env'))

CERT_PATH = os.path.join(BASE_DIR, 'russia_trusted_root.pem')

app = Flask(__name__)
# Секретный ключ — нужен, чтобы сервер запоминал, кто админ
app.secret_key = os.getenv("SECRET_KEY", "pomenyay-eto-na-sluchainuyu-stroku-2026")

# Список логинов, которым разрешено писать посты в Блог Веры
ADMIN_USERS = {"admin"}  # сюда впиши свои админ-логины, например {"admin", "vera"}


def current_user():
    """Возвращает имя пользователя из сессии (или None для гостя)."""
    return (request.cookies.get('pp_user') or '').strip()[:50] or None


def is_admin(username):
    """Проверяет, входит ли пользователь в список админов."""
    return bool(username) and username.lower() in {a.lower() for a in ADMIN_USERS}


GIGACHAT_CLIENT_ID = os.getenv("GIGACHAT_CLIENT_ID", "").strip().strip('"').strip("'")
GIGACHAT_CLIENT_SECRET = os.getenv("GIGACHAT_CLIENT_SECRET", "").strip().strip('"').strip("'")
GIGACHAT_AUTH_KEY = os.getenv("GIGACHAT_AUTH_KEY", "").strip().strip('"').strip("'")
GIGACHAT_AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
GIGACHAT_API_URL = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions"

PROXY_URL = os.getenv("PROXY_URL", "").strip()
proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None

print("✅ Сервер стартует...")
if PROXY_URL:
    print("✅ Прокси включён")
else:
    print("ℹ️ Прокси не задан — запросы к GigaChat пойдут напрямую")

if GIGACHAT_AUTH_KEY or (GIGACHAT_CLIENT_ID and GIGACHAT_CLIENT_SECRET):
    print("✅ Ключи GigaChat найдены")
else:
    print("⚠️ Ключи GigaChat не найдены — ИИ будет отключён")

ALLOWED_VERDICTS = ("МИФ", "ПРАВДА", "СПОРНО", "НЕЗНАЮ")

AMBULANCE_NOTE = ("Немедленно вызовите скорую помощь: 103 (с мобильного) "
                  "или 112 (единый номер экстренных служб).")
DANGER_WORDS = ("скорую", "скорая", "срочно", "немедленно", "угрожает жизни",
                "критическ", "экстренн")


# ============================================================
# GOOGLE SHEETS (подключение с защитой от падения)
# ============================================================
try:
    import gspread
    from google.oauth2.service_account import Credentials
    SHEETS_OK = True
except ImportError:
    SHEETS_OK = False
    print("⚠️ gspread не установлен — таблицы отключены")

GOOGLE_SPREADSHEET_ID = os.getenv("GOOGLE_SPREADSHEET_ID", "").strip()
GOOGLE_CREDENTIALS = os.getenv("GOOGLE_CREDENTIALS", "")
GOOGLE_CREDENTIALS_B64 = os.getenv("GOOGLE_CREDENTIALS_B64", "").strip()
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")

GS_CLIENT = None
if SHEETS_OK and GOOGLE_SPREADSHEET_ID:
    try:
        if GOOGLE_CREDENTIALS_B64:
            info = json.loads(base64.b64decode(GOOGLE_CREDENTIALS_B64).decode('utf-8'))
        elif GOOGLE_CREDENTIALS:
            info = json.loads(GOOGLE_CREDENTIALS)
        elif os.path.exists(CREDENTIALS_FILE):
            with open(CREDENTIALS_FILE, encoding='utf-8') as f:
                info = json.load(f)
        else:
            info = None

        if info:
            scopes = [
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive",
            ]
            creds = Credentials.from_service_account_info(info, scopes=scopes)
            GS_CLIENT = gspread.authorize(creds)
            print("✅ Google Таблицы подключены")
        else:
            print("⚠️ Нет ключа Google — таблицы отключены")
    except Exception:
        print("❌ Ошибка подключения к Google Sheets:")
        traceback.print_exc()
        GS_CLIENT = None
else:
    print("ℹ️ Таблицы отключены")


def get_sheet():
    try:
        return GS_CLIENT.open_by_key(GOOGLE_SPREADSHEET_ID) if GS_CLIENT else None
    except Exception:
        return None


def ensure_worksheet(sheet, title):
    try:
        return sheet.worksheet(title)
    except Exception:
        try:
            return sheet.add_worksheet(title=title, rows=100, cols=10)
        except Exception:
            return None


def sheet_append(sheet_title, row):
    """Безопасно дописывает строку в лист. Никогда не падает."""
    try:
        sheet = get_sheet()
        if sheet is None:
            return
        ws = ensure_worksheet(sheet, sheet_title)
        if ws is None:
            return
        ws.append_row(row)
    except Exception:
        pass


def ensure_headers(ws, headers):
    """Гарантирует, что в листе есть строка заголовков и нужные колонки."""
    try:
        first = ws.row_values(1)
        if not first or not any(str(c).strip() for c in first):
            ws.insert_row(headers, 1)
            return
        existing = [str(c).strip() for c in first]
        for h in headers:
            if h not in existing:
                ws.update_cell(1, len(existing) + 1, h)
                existing.append(h)
    except Exception:
        pass


def append_row_by_headers(ws, data_map):
    """Пишет строку по заголовкам — колонки не перепутаются."""
    try:
        header = [str(c).strip() for c in ws.row_values(1)]
        row = [data_map.get(h, "") for h in header]
        ws.append_row(row)
    except Exception:
        pass


def _prune_rate_dict(rate_dict, now, limit=500):
    """Чистит словарь лимитов «на месте» — без переприсваивания."""
    if len(rate_dict) > limit:
        cutoff = now - 3600
        for key in [k for k, v in rate_dict.items() if v <= cutoff]:
            rate_dict.pop(key, None)


# ============================================================
# КЭШ ОТВЕТОВ (экономия токенов)
# ============================================================
_answer_cache = {}
CACHE_MAX_SIZE = 500


def normalize_text(text):
    text = str(text).lower().strip()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def cache_get(key):
    record = _answer_cache.get(key)
    if record is None:
        return None
    if time.time() - record["ts"] > 3 * 3600:
        _answer_cache.pop(key, None)
        return None
    return record


def cache_put(key, verdict, explanation):
    if len(_answer_cache) >= CACHE_MAX_SIZE:
        oldest = min(_answer_cache, key=lambda k: _answer_cache[k]["ts"])
        _answer_cache.pop(oldest, None)
    _answer_cache[key] = {"verdict": verdict, "explanation": explanation,
                          "ts": time.time()}


# ============================================================
# КАЧЕСТВО ОТВЕТОВ (защита от нерелевантных фактов)
# ============================================================
def _relevant(explanation, user_text):
    """Грубая проверка: объяснение хоть как-то пересекается с запросом."""
    try:
        q = set(_stem(w) for w in normalize_text(user_text).split() if len(w) > 3)
        e = set(_stem(w) for w in normalize_text(explanation).split() if len(w) > 3)
        return bool(q & e)
    except Exception:
        return True


def _usable(result, user_text):
    """Гейт качества: объяснение должно быть достаточно длинным
    и хоть как-то относиться к запросу."""
    if not result:
        return False
    expl = str(result.get("explanation", "")).strip()
    if len(expl) < 40:
        return False
    return _relevant(expl, user_text)


# ============================================================
# GIGACHAT
# ============================================================
_token_cache = {"token": None, "time": 0}


def _gigachat_verify():
    return CERT_PATH if os.path.exists(CERT_PATH) else False


def _auth_header_value():
    if GIGACHAT_AUTH_KEY:
        return 'Basic ' + GIGACHAT_AUTH_KEY
    auth_string = f"{GIGACHAT_CLIENT_ID}:{GIGACHAT_CLIENT_SECRET}"
    return 'Basic ' + base64.b64encode(auth_string.encode('utf-8')).decode('utf-8')


def get_gigachat_token():
    if _token_cache["token"] and time.time() - _token_cache["time"] < 1500:
        return _token_cache["token"]
    if not (GIGACHAT_AUTH_KEY or (GIGACHAT_CLIENT_ID and GIGACHAT_CLIENT_SECRET)):
        return None
    try:
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept': 'application/json',
            'RqUID': str(uuid.uuid4()),
            'Authorization': _auth_header_value(),
        }
        response = requests.post(
            GIGACHAT_AUTH_URL,
            headers=headers,
            data={'scope': 'GIGACHAT_API_PERS'},
            verify=_gigachat_verify(),
            proxies=proxies,
            timeout=15,
        )
        response.raise_for_status()
        token = response.json().get('access_token')
        if token:
            _token_cache["token"] = token
            _token_cache["time"] = time.time()
            print("✅ Токен GigaChat получен")
            return token
        return None
    except Exception as e:
        print(f"❌ Ошибка авторизации GigaChat: {e!r}")
        return None


def _extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
    if text.lower().startswith("json"):
        text = text[4:]
    text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start:end + 1]
    return text


def _strip_markdown(text):
    """Убирает markdown-звёздочки и решётки из ответа модели."""
    text = str(text)
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"(?m)^#+\s*", "", text)
    return text.strip()


def _normalize_verdict(raw):
    v = str(raw).upper().strip()
    if v in ALLOWED_VERDICTS:
        return v
    if "ПРАВДА" in v or "ИСТИНА" in v:
        return "ПРАВДА"
    if "МИФ" in v:
        return "МИФ"
    if "СПОРН" in v:
        return "СПОРНО"
    return "НЕЗНАЮ"


def _add_ambulance_if_needed(explanation, verdict):
    explanation = str(explanation)
    expl_low = explanation.lower()
    if verdict in ("ПРАВДА", "МИФ") and any(w in expl_low for w in DANGER_WORDS) \
            and "103" not in expl_low:
        explanation = explanation.rstrip(".") + ". " + AMBULANCE_NOTE
    return explanation


CHECK_PROMPT = """Ты — строгий медицинский фактчекер. Проверь утверждение пользователя и дай вердикт.

Утверждение: "{user_text}"

ПРАВИЛА:
1. Отвечай строго по теме утверждения.
2. «МИФ» — только если утверждение научно опровергнуто или физически невозможно. Если данные противоречивы или эффект не доказан — ставь «СПОРНО».
3. Опирайся на доказательную медицину, без назначений и советов по лечению.
4. Не добавляй списки источников и ссылки — только объяснение.
5. Если утверждение касается экстренного состояния и оно верно — ставь «ПРАВДА» и добавь фразу: «{ambulance}».
6. Разрешены ТОЛЬКО вердикты: МИФ, ПРАВДА, СПОРНО, НЕЗНАЮ.

Верни СТРОГО чистый JSON без разметки:
{{ "verdict": "МИФ" | "ПРАВДА" | "СПОРНО" | "НЕЗНАЮ", "explanation": "Лаконичное научное объяснение (максимум 3-4 предложения). Если нужна консультация врача — напиши: 'Я не компетентна в этом вопросе, пожалуйста, обратитесь к специалисту.'" }}"""


def ask_gigachat(user_text):
    token = get_gigachat_token()
    if not token:
        return None
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Authorization': f'Bearer {token}',
    }
    payload = {
        "model": "GigaChat",
        "messages": [{"role": "user",
                      "content": CHECK_PROMPT.format(user_text=user_text,
                                                     ambulance=AMBULANCE_NOTE)}],
        "temperature": 0.1,
        "max_tokens": 400,
    }
    try:
        response = requests.post(
            GIGACHAT_API_URL,
            headers=headers,
            json=payload,
            verify=_gigachat_verify(),
            proxies=proxies,
            timeout=30,
        )
        response.raise_for_status()
        content = _extract_json(response.json()['choices'][0]['message']['content'])
        result = json.loads(content)
        verdict = _normalize_verdict(result.get("verdict", "НЕЗНАЮ"))
        explanation = _strip_markdown(result.get("explanation", ""))
        return {"source": "gigachat", "verdict": verdict,
                "explanation": _add_ambulance_if_needed(explanation, verdict)}
    except Exception as e:
        print(f"❌ Ошибка запроса к GigaChat: {e!r}")
        return None


CHALLENGE_PROMPT = """Ты — Вера, фактчекер проекта «Перепроверим».

Утверждение: {claim}
Твой прежний вердикт: {verdict}
Пользователь не согласен и пишет: {reason}

Перепроверь утверждение. Если ты ошиблась — признай это в объяснении.
Опирайся на доказательную медицину (ВОЗ, Минздрав, крупные исследования).
Не добавляй списки источников, ссылки и заголовки — только объяснение.
Отвечай по-русски, тепло и КРАТКО: максимум 3 коротких предложения.
Если утверждение касается экстренного состояния — добавь: «{ambulance}»

Верни СТРОГО чистый JSON без разметки:
{{ "verdict": "МИФ" | "ПРАВДА" | "СПОРНО", "explanation": "краткое объяснение" }}"""


def ask_gigachat_challenge(claim, verdict, reason):
    token = get_gigachat_token()
    if not token:
        return None
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Authorization': f'Bearer {token}',
    }
    payload = {
        "model": "GigaChat",
        "messages": [{"role": "user",
                      "content": CHALLENGE_PROMPT.format(claim=claim[:300],
                                                         verdict=verdict[:300],
                                                         reason=reason[:400],
                                                         ambulance=AMBULANCE_NOTE)}],
        "temperature": 0.2,
        "max_tokens": 200,
    }
    try:
        response = requests.post(
            GIGACHAT_API_URL,
            headers=headers,
            json=payload,
            verify=_gigachat_verify(),
            proxies=proxies,
            timeout=30,
        )
        response.raise_for_status()
        content = _extract_json(response.json()['choices'][0]['message']['content'])
        result = json.loads(content)
        v = _normalize_verdict(result.get("verdict", ""))
        expl = _strip_markdown(result.get("explanation", ""))
        if v not in ("МИФ", "ПРАВДА", "СПОРНО") or not expl:
            return None
        return {"verdict": v, "answer": _add_ambulance_if_needed(expl, v)}
    except Exception as e:
        print(f"❌ Ошибка запроса «Оспорить»: {e!r}")
        return None


_challenge_times = {}
CHALLENGE_COOLDOWN = 60


# ============================================================
# ПОИСК В ТАБЛИЦЕ
# ============================================================
def _stem(word):
    for suf in ("ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими",
                "ой", "ый", "ий", "ая", "яя", "ую", "юю", "ом", "ем",
                "ах", "ях", "ей", "ов", "ев", "у", "ю", "а", "я", "ы",
                "и", "е", "ь"):
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            return word[:-len(suf)]
    return word


STOPWORDS = {"это", "правда", "или", "миф", "на", "самом", "деле", "вредно",
             "полезно", "есть", "что", "если", "так", "как", "про", "для",
             "можно", "нужно", "надо", "все", "очень"}


def search_sheets(user_text):
    if not GS_CLIENT:
        return None
    try:
        sheet = get_sheet()
        if sheet is None:
            return None
        ws = ensure_worksheet(sheet, "Facts")
        if ws is None:
            return None
        records = ws.get_all_records()
        if not records:
            return None

        query_words = [w for w in user_text.lower().split()
                       if len(w) > 3 and w not in STOPWORDS]
        query_stems = [_stem(w) for w in query_words]
        if not query_stems:
            return None

        best_row, best_score, best_overlap = None, 0, 0.0
        for row in records:
            if str(row.get('Источник', '')).strip().lower() == "ai":
                continue
            claim = str(row.get('Утверждение', '')).lower()
            claim_stems = [_stem(w) for w in claim.split()]
            score = sum(1 for qs in query_stems
                        if any(cs.startswith(qs) or qs.startswith(cs)
                               for cs in claim_stems))
            if user_text in claim:
                score += 10
            if score > best_score:
                best_score = score
                best_row = row
                best_overlap = score / max(1, len(query_stems))

        if best_row is None:
            return None
        threshold = 0.99 if len(query_stems) <= 3 else 0.8
        if best_score >= 2 and best_overlap >= threshold:
            return {"source": "google_sheets",
                    "verdict": _normalize_verdict(best_row.get('Вердикт', '')),
                    "explanation": str(best_row.get('Объяснение', ''))}
    except Exception:
        print("⚠️ Ошибка чтения Google Sheets:")
        traceback.print_exc()
    return None


def _fact_lookup(claim):
    """Ищет факт в таблице по почти точному совпадению (для мифа дня)."""
    sheet = get_sheet()
    if sheet is None:
        return None
    try:
        ws = ensure_worksheet(sheet, "Facts")
        if ws is None:
            return None
        target = normalize_text(claim)
        for r in ws.get_all_records():
            if normalize_text(str(r.get('Утверждение', ''))) == target:
                return {"verdict": _normalize_verdict(r.get('Вердикт', '')),
                        "explanation": str(r.get('Объяснение', ''))}
    except Exception:
        pass
    return None


def add_fact_to_sheet(user_text, verdict, explanation):
    sheet_append("Facts", [user_text, verdict, explanation,
                           datetime.now().strftime("%Y-%m-%d %H:%M"), "ai"])


def log_to_sheet(user_text, verdict, username=None):
    sheet_append("Logs", [user_text, verdict,
                          datetime.now().strftime("%Y-%m-%d %H:%M"),
                          username or "гость"])


# ============================================================
# ПОЛЬЗОВАТЕЛИ
# ============================================================
def hash_password(password):
    return hashlib.sha256(password.encode('utf-8')).hexdigest()


USER_HEADERS = ["Логин", "Пароль (хэш)", "Дата регистрации"]
USER_EXTRA_HEADERS = ["Последний визит", "Серия", "Лучшая серия",
                      "Всего дней", "Аватар (base64)"]


def _users_colmap(ws):
    try:
        values = ws.get_all_values()
        header = values[0] if values else []
        colmap = {}
        for i, name in enumerate(header):
            colmap[str(name).strip()] = i + 1
        for extra in USER_EXTRA_HEADERS:
            if extra not in colmap:
                new_idx = len(header) + 1
                ws.update_cell(1, new_idx, extra)
                colmap[extra] = new_idx
                header.append(extra)
        return colmap
    except Exception:
        return None


def _find_user(ws, colmap, username):
    try:
        values = ws.get_all_values()
        target = username.strip().lower()
        for i, row in enumerate(values[1:]):
            if row and str(row[0]).strip().lower() == target:
                return i + 2, row
        return None, None
    except Exception:
        return None, None


def _cell_int(row, col_idx, default=0):
    try:
        raw = str(row[col_idx - 1]).strip()
        return int(float(raw)) if raw else default
    except (ValueError, IndexError):
        return default


def _cell_str(row, col_idx):
    try:
        return str(row[col_idx - 1]).strip()
    except IndexError:
        return ""


def avatar_url_for(username):
    return f"/api/avatar/{username}"


def update_streak_in_sheet(username):
    if not GS_CLIENT or not username:
        return None
    try:
        sheet = get_sheet()
        if sheet is None:
            return None
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return None
        colmap = _users_colmap(ws)
        if not colmap:
            return None
        row_idx, row = _find_user(ws, colmap, username)
        if row_idx is None:
            return None

        today = date.today().isoformat()
        yesterday = (date.today() - timedelta(days=1)).isoformat()

        c_last = colmap.get("Последний визит", 2)
        c_streak = colmap.get("Серия", 3)
        c_best = colmap.get("Лучшая серия", 4)
        c_total = colmap.get("Всего дней", 5)

        last_visit = _cell_str(row, c_last)
        streak = _cell_int(row, c_streak)
        best = _cell_int(row, c_best)
        total = _cell_int(row, c_total)

        if last_visit != today:
            streak = streak + 1 if last_visit == yesterday else 1
            total += 1
            best = max(best, streak)
            ws.update_cell(row_idx, c_last, today)
            ws.update_cell(row_idx, c_streak, streak)
            ws.update_cell(row_idx, c_best, best)
            ws.update_cell(row_idx, c_total, total)

        avatar_cell = _cell_str(row, colmap.get("Аватар (base64)", 6))
        return {"streak": streak, "best_streak": best, "total_days": total,
                "avatar": avatar_url_for(username) if avatar_cell else None}
    except Exception:
        traceback.print_exc()
        return None


def read_streak(username):
    """Читает серию БЕЗ изменений — для ачивок и рейтинга."""
    empty = {"streak": 0, "best_streak": 0}
    if not GS_CLIENT or not username:
        return empty
    try:
        sheet = get_sheet()
        if sheet is None:
            return empty
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return empty
        colmap = _users_colmap(ws)
        if not colmap:
            return empty
        _idx, row = _find_user(ws, colmap, username)
        if row is None:
            return empty
        return {"streak": _cell_int(row, colmap.get("Серия", 3)),
                "best_streak": _cell_int(row, colmap.get("Лучшая серия", 4))}
    except Exception:
        return empty


def user_exists(username):
    if not GS_CLIENT or not username:
        return False
    try:
        sheet = get_sheet()
        if sheet is None:
            return False
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return False
        _idx, row = _find_user(ws, None, username)
        return row is not None
    except Exception:
        return False


# ============================================================
# АВАТАРЫ
# ============================================================
try:
    from PIL import Image
    PIL_OK = True
except ImportError:
    PIL_OK = False

AVATAR_MAX_UPLOAD = 2 * 1024 * 1024
AVATAR_SIDE = 256
AVATAR_JPEG_QUALITY = 80
_avatar_cache = {}


def _shrink_image(raw_bytes):
    if not PIL_OK:
        return None
    try:
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        img.thumbnail((AVATAR_SIDE, AVATAR_SIDE))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=AVATAR_JPEG_QUALITY)
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return None


def _save_avatar_b64(username, data_bytes, mime):
    try:
        sheet = get_sheet()
        if sheet is None:
            return False
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return False
        colmap = _users_colmap(ws)
        if not colmap:
            return False
        row_idx, _row = _find_user(ws, colmap, username)
        if row_idx is None:
            return False
        encoded = base64.b64encode(data_bytes).decode('ascii')
        if len(encoded) > 45000:
            return False
        ws.update_cell(row_idx, colmap.get("Аватар (base64)", 6), encoded)
        _avatar_cache[username.lower()] = (
            data_bytes, mime, hashlib.md5(data_bytes).hexdigest()[:8])
        return True
    except Exception:
        traceback.print_exc()
        return False


def _load_avatar_bytes(username):
    key = (username or "").strip().lower()
    if not key:
        return None
    if key in _avatar_cache:
        return _avatar_cache[key]
    try:
        sheet = get_sheet()
        if sheet is None:
            return None
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return None
        colmap = _users_colmap(ws)
        if not colmap:
            return None
        row_idx, row = _find_user(ws, colmap, key)
        if row_idx is None:
            return None
        encoded = _cell_str(row, colmap.get("Аватар (base64)", 6))
        if not encoded:
            return None
        data = base64.b64decode(encoded)
        record = (data, "image/jpeg", hashlib.md5(data).hexdigest()[:8])
        _avatar_cache[key] = record
        return record
    except Exception:
        return None


# ============================================================
# МАРШРУТЫ — ОСНОВА
# ============================================================
@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/check', methods=['POST'])
def check_claim():
    data = request.get_json() or {}
    user_text = str(data.get('text', '')).strip()
    username = str(data.get('username', '')).strip()[:50] or None

    if not user_text:
        return jsonify({"error": "Пустой запрос"}), 400

    text_lower = user_text.lower()
    norm_key = normalize_text(text_lower)

    # 1. Локальная база -> 2. Кэш -> 3. Google Sheets -> 4. GigaChat
    result = None
    try:
        result = find_fact(norm_key)
        if not _usable(result, text_lower):
            print("⚠️ facts.py: слабый или нерелевантный ответ — пропускаю")
            result = None
    except Exception:
        result = None

    if not result:
        cached = cache_get(norm_key)
        if cached:
            result = {"source": "cache", "verdict": cached["verdict"],
                      "explanation": cached["explanation"]}
            if not _usable(result, text_lower):
                result = None

    if not result:
        result = search_sheets(norm_key)
        if not _usable(result, text_lower):
            result = None

    if not result:
        result = ask_gigachat(text_lower)
        if result and result.get("verdict") not in ("НЕЗНАЮ", None):
            add_fact_to_sheet(text_lower, result["verdict"],
                              result.get("explanation", ""))
            cache_put(norm_key, result["verdict"], result.get("explanation", ""))

    if not result:
        result = {
            "source": "none",
            "verdict": "НЕЗНАЮ",
            "explanation": ("Я не нашла этот факт в проверенной базе, и сейчас не могу "
                            "подключить нейросеть. Не верьте домыслам — проверьте "
                            "утверждение на первоисточниках, например на сайтах "
                            "Минздрава или ВОЗ, или попробуйте позже."),
        }

    result["verdict"] = _normalize_verdict(result.get("verdict", "НЕЗНАЮ"))
    result["explanation"] = _strip_markdown(_add_ambulance_if_needed(
        result.get("explanation", ""), result["verdict"]))

    log_to_sheet(text_lower, result["verdict"], username)
    print(f"[LOG] '{text_lower}' -> {result['verdict']} ({result.get('source')})")
    return jsonify(result)


@app.route('/api/visit', methods=['POST'])
def api_visit():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()[:50]
    if not username:
        return jsonify({"error": "Серия копится только у зарегистрированных"}), 400
    info = update_streak_in_sheet(username)
    if info is None:
        return jsonify({"error": "Пользователь не найден"}), 404
    return jsonify({"status": "ok", **info})


@app.route('/api/avatar', methods=['POST'])
def upload_avatar():
    username = str(request.form.get('username', '')).strip()[:50]
    if not username:
        return jsonify({"error": "Сначала войдите в аккаунт"}), 400

    file = request.files.get('avatar')
    if not file or not file.filename:
        return jsonify({"error": "Файл не выбран"}), 400

    raw = file.read()
    if len(raw) > AVATAR_MAX_UPLOAD:
        return jsonify({"error": "Файл больше 2 МБ"}), 400

    if PIL_OK:
        processed = _shrink_image(raw)
        if not processed:
            return jsonify({"error": "Это не похоже на изображение"}), 400
        data_bytes, mime = processed
    else:
        if len(raw) > 40000:
            return jsonify({"error": "Выберите картинку поменьше (до 40 КБ)"}), 400
        data_bytes, mime = raw, file.mimetype or "image/png"

    if not _save_avatar_b64(username, data_bytes, mime):
        return jsonify({"error": "Не удалось сохранить аватар"}), 500

    version = hashlib.md5(data_bytes).hexdigest()[:8]
    return jsonify({"status": "ok", "avatar": f"{avatar_url_for(username)}?v={version}"})


@app.route('/api/avatar/<username>')
def get_avatar(username):
    record = _load_avatar_bytes(username)
    if record is None:
        return jsonify({"error": "Аватар не найден"}), 404
    data, mime, version = record
    resp = Response(data, mimetype=mime)
    resp.headers["Cache-Control"] = "public, max-age=86400"
    resp.headers["ETag"] = version
    return resp


@app.route('/api/challenge', methods=['POST'])
def challenge():
    data = request.get_json() or {}
    claim = str(data.get('claim', '')).strip()
    verdict = str(data.get('verdict', '')).strip()
    reason = str(data.get('reason', '')).strip()

    if not reason or len(reason) < 5:
        return jsonify({"error": "Опишите причину чуть подробнее"}), 400
    if len(reason) > 500:
        return jsonify({"error": "Слишком длинное сообщение"}), 400

    ip = request.remote_addr or "?"
    now = time.time()
    last = _challenge_times.get(ip, 0)
    if now - last < CHALLENGE_COOLDOWN:
        wait = int(CHALLENGE_COOLDOWN - (now - last))
        return jsonify({"error": f"Подождите {wait} сек."}), 429
    _challenge_times[ip] = now
    _prune_rate_dict(_challenge_times, now)

    sheet_append("Disputes", [claim[:200], reason[:500], "новый", "",
                              datetime.now().strftime("%Y-%m-%d %H:%M")])

    answer = ask_gigachat_challenge(claim, verdict, reason)
    if not answer:
        return jsonify({"error": "Не удалось перепроверить ответ. Попробуйте позже"}), 503
    return jsonify({"verdict": answer["verdict"], "answer": answer["answer"]})


@app.route('/api/suggest', methods=['POST'])
def suggest():
    data = request.get_json() or {}
    name = str(data.get('name', '') or 'Аноним').strip()[:50] or 'Аноним'
    myth = str(data.get('myth', '')).strip()[:300]

    if not myth:
        return jsonify({"error": "Опишите миф"}), 400
    if len(myth) < 10:
        return jsonify({"error": "Опишите миф чуть подробнее (от 10 символов)"}), 400

    sheet_append("Suggestions", [name, myth, "новое", "",
                                 datetime.now().strftime("%Y-%m-%d %H:%M")])
    return jsonify({"status": "ok", "message": "Спасибо! Миф ушёл на проверку 💜"})


# ============================================================
# ВОПРОСЫ ИГРЫ (с кэшем пула и фильтром сложности)
# ============================================================
_q_cache = {"data": None, "ts": 0}
Q_CACHE_TTL = 300  # 5 минут — не читаем таблицу на каждый вопрос


@app.route('/api/game/questions')
def game_questions():
    now = time.time()
    if _q_cache["data"] is None or now - _q_cache["ts"] > Q_CACHE_TTL:
        _q_cache["data"] = None
        if GS_CLIENT:
            try:
                sheet = get_sheet()
                if sheet is not None:
                    ws = ensure_worksheet(sheet, "Facts")
                    if ws is not None:
                        items = []
                        for row in ws.get_all_records():
                            if str(row.get('Источник', '')).strip().lower() == "ai":
                                continue
                            claim = str(row.get('Утверждение', '')).strip()
                            verdict = _normalize_verdict(row.get('Вердикт', ''))
                            if not claim or verdict not in ("МИФ", "ПРАВДА"):
                                continue
                            try:
                                difficulty = int(row.get('Сложность') or 1)
                            except (TypeError, ValueError):
                                difficulty = 1
                            items.append({
                                "statement": claim,
                                "truth": verdict == "ПРАВДА",
                                "explain": str(row.get('Объяснение', ''))[:300],
                                "difficulty": max(1, min(3, difficulty)),
                            })
                        if items:
                            _q_cache["data"] = items
                            _q_cache["ts"] = now
            except Exception:
                traceback.print_exc()

    if _q_cache["data"] is None:
        return jsonify({"questions": []})

    try:
        max_diff = max(1, min(3, int(request.args.get('max_difficulty', 3))))
    except (TypeError, ValueError):
        max_diff = 3

    items = [q for q in _q_cache["data"] if q["difficulty"] <= max_diff]
    random.shuffle(items)
    return jsonify({"questions": items[:60]})


# ============================================================
# РЕЗУЛЬТАТЫ ИГРЫ (для ачивок и рейтинга)
# ============================================================
@app.route('/api/game/result', methods=['POST'])
def game_result():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()[:50]
    try:
        score = max(0, int(data.get('score', 0) or 0))
        total = max(0, int(data.get('total', 0) or 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Некорректный счёт"}), 400

    if not username:
        return jsonify({"error": "Результат сохраняется только у зарегистрированных"}), 400

    sheet = get_sheet()
    if sheet is None:
        return jsonify({"error": "База недоступна"}), 503
    ws = ensure_worksheet(sheet, "GameScores")
    if ws is None:
        return jsonify({"error": "Лист недоступен"}), 503
    ensure_headers(ws, ["Логин", "Счёт", "Всего", "Дата"])
    append_row_by_headers(ws, {"Логин": username, "Счёт": score, "Всего": total,
                               "Дата": datetime.now().strftime("%Y-%m-%d %H:%M")})
    return jsonify({"status": "ok"})


# ============================================================
# УРОВНИ И ИГРОВЫЕ РАНГИ (строгие)
# ============================================================
LEVELS = [(0, "🌱 Новичок"), (100, "🔍 Доказатель"),
          (300, "🛡 Страж правды"), (700, "👑 Хранитель истины")]

GAME_RANKS = [(0, "🌱 Новичок"), (50, "🧪 Знаток"), (120, "🔬 Исследователь"),
              (250, "🧠 Профессор"), (500, "🏆 Легенда")]


def level_name(points):
    current = LEVELS[0][1]
    for threshold, name in LEVELS:
        if points >= threshold:
            current = name
    return current


def game_rank(score):
    current = GAME_RANKS[0][1]
    for threshold, name in GAME_RANKS:
        if score >= threshold:
            current = name
    return current


def count_user_rows(ws, username, column_index=0):
    if ws is None or not username:
        return 0
    try:
        values = ws.get_all_values()
        return sum(1 for row in values[1:]
                   if len(row) > column_index
                   and str(row[column_index]).strip().lower() == username.strip().lower())
    except Exception:
        return 0


@app.route('/api/profile')
def profile():
    username = request.args.get('username', '').strip()
    if not username:
        return jsonify({"error": "Не передано имя пользователя"}), 400

    base = {"checked": 0, "suggested": 0, "points": 0, "level": "🌱 Новичок",
            "activity": [0] * 7, "streak": 0, "best_streak": 0, "total_days": 0,
            "avatar": None, "game_best": 0, "game_level": "🌱 Новичок"}

    if not GS_CLIENT:
        return jsonify(base)
    try:
        sheet = get_sheet()
        if sheet is None:
            return jsonify(base)
        logs_ws = ensure_worksheet(sheet, "Logs")
        suggest_ws = ensure_worksheet(sheet, "Suggestions")

        checked = count_user_rows(logs_ws, username, column_index=3)
        suggested = count_user_rows(suggest_ws, username, column_index=0)

        activity = [0] * 7
        try:
            today = datetime.now().date()
            values = logs_ws.get_all_values() if logs_ws else []
            for row in values[1:]:
                if len(row) < 4:
                    continue
                if str(row[3]).strip().lower() != username.strip().lower():
                    continue
                try:
                    row_date = datetime.strptime(str(row[2])[:10], "%Y-%m-%d").date()
                except ValueError:
                    continue
                days_ago = (today - row_date).days
                if 0 <= days_ago < 7:
                    activity[6 - days_ago] += 1
        except Exception:
            pass

        points = checked * 2 + suggested * 5

        # Лучший результат в игре — для игрового ранга
        best_game = 0
        try:
            game_ws = ensure_worksheet(sheet, "GameScores")
            if game_ws:
                for row in game_ws.get_all_values()[1:]:
                    if len(row) >= 2 and \
                            str(row[0]).strip().lower() == username.strip().lower():
                        best_game = max(best_game, int(float(row[1] or 0)))
        except Exception:
            best_game = 0

        streak_info = update_streak_in_sheet(username) or \
            {"streak": 0, "best_streak": 0, "total_days": 0, "avatar": None}

        return jsonify({
            "checked": checked,
            "suggested": suggested,
            "points": points,
            "level": level_name(points),
            "activity": activity,
            "streak": streak_info.get("streak", 0),
            "best_streak": streak_info.get("best_streak", 0),
            "total_days": streak_info.get("total_days", 0),
            "avatar": streak_info.get("avatar"),
            "game_best": best_game,
            "game_level": game_rank(best_game),
        })
    except Exception:
        traceback.print_exc()
        return jsonify(base)


@app.route('/api/rate', methods=['POST'])
def rate_answer():
    data = request.get_json() or {}
    claim = data.get('claim')
    rating = data.get('rating')
    username = str(data.get('username', '')).strip()[:50] or None
    if not claim or rating is None:
        return jsonify({"error": "Нужны поля 'claim' и 'rating'"}), 400
    sheet_append("Ratings", [claim, rating, username or "гость",
                             datetime.now().strftime("%Y-%m-%d %H:%M")])
    return jsonify({"status": "ok"})


# ============================================================
# ОТЗЫВЫ СО ЗВЁЗДАМИ
# ============================================================
@app.route('/api/review', methods=['POST'])
def submit_review():
    data = request.get_json() or {}
    name = str(data.get('name', 'Аноним') or 'Аноним').strip()[:50] or 'Аноним'
    review_text = str(data.get('review', '')).strip()
    try:
        rating = max(1, min(5, int(data.get('rating', 5))))
    except (TypeError, ValueError):
        rating = 5

    if not review_text:
        return jsonify({"error": "Пустой отзыв"}), 400
    if len(review_text) > 1000:
        return jsonify({"error": "Отзыв слишком длинный (до 1000 символов)"}), 400

    sheet = get_sheet()
    if sheet is not None:
        ws = ensure_worksheet(sheet, "Reviews")
        if ws is not None:
            ensure_headers(ws, ["Имя", "Отзыв", "Оценка", "Дата"])
            append_row_by_headers(ws, {"Имя": name, "Отзыв": review_text,
                                       "Оценка": rating,
                                       "Дата": datetime.now().strftime("%Y-%m-%d %H:%M")})
    return jsonify({"status": "ok"})


@app.route('/api/error', methods=['POST'])
def submit_error():
    data = request.get_json() or {}
    error_text = str(data.get('text', '')).strip()
    if not error_text:
        return jsonify({"error": "Пустое сообщение"}), 400
    sheet_append("Errors", [error_text, datetime.now().strftime("%Y-%m-%d %H:%M")])
    return jsonify({"status": "ok"})


@app.route('/api/reviews')
def get_reviews():
    if not GS_CLIENT:
        return jsonify({"reviews": []})
    try:
        sheet = get_sheet()
        if sheet is None:
            return jsonify({"reviews": []})
        ws = ensure_worksheet(sheet, "Reviews")
        if ws is None:
            return jsonify({"reviews": []})
        records = ws.get_all_records()
        reviews = []
        for r in records[-10:]:
            name = str(r.get('Имя', 'Аноним') or 'Аноним')
            try:
                rating = max(1, min(5, int(float(r.get('Оценка') or 5))))
            except (TypeError, ValueError):
                rating = 5
            avatar = None
            if _load_avatar_bytes(name):
                avatar = avatar_url_for(name)
            reviews.append({"name": name, "text": str(r.get('Отзыв', '')),
                            "rating": rating, "date": str(r.get('Дата', '')),
                            "avatar": avatar})
        return jsonify({"reviews": reviews})
    except Exception:
        return jsonify({"reviews": []})


# ============================================================
# КОММЕНТАРИИ (ОБСУЖДЕНИЯ С ОТВЕТАМИ)
# ============================================================
_comment_times = {}
COMMENT_COOLDOWN = 15


@app.route('/api/comments', methods=['GET'])
def get_comments():
    if not GS_CLIENT:
        return jsonify({"comments": []})
    try:
        sheet = get_sheet()
        if sheet is None:
            return jsonify({"comments": []})
        ws = ensure_worksheet(sheet, "Comments")
        if ws is None:
            return jsonify({"comments": []})
        ensure_headers(ws, ["ID", "Ответ на", "Логин", "Текст", "Дата"])
        records = ws.get_all_records()
        comments = []
        for r in records:
            text = str(r.get('Текст', '')).strip()
            if not text:
                continue
            author = str(r.get('Логин', 'Аноним') or 'Аноним')
            avatar = None
            if _load_avatar_bytes(author):
                avatar = avatar_url_for(author)
            comments.append({"id": str(r.get('ID', '')),
                             "parent": str(r.get('Ответ на', '') or ''),
                             "author": author, "text": text,
                             "date": str(r.get('Дата', '')), "avatar": avatar})
        comments.reverse()  # свежие сверху
        return jsonify({"comments": comments[:200]})
    except Exception:
        traceback.print_exc()
        return jsonify({"comments": []})


@app.route('/api/comments', methods=['POST'])
def add_comment():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()[:50] or 'Аноним'
    text = str(data.get('text', '')).strip()
    parent = str(data.get('parent', '')).strip()[:40]

    if not text:
        return jsonify({"error": "Пустой комментарий"}), 400
    if len(text) > 500:
        return jsonify({"error": "Комментарий слишком длинный (до 500 символов)"}), 400

    # защита от спама: не чаще раза в 15 секунд с одного IP
    ip = request.remote_addr or "?"
    now = time.time()
    if now - _comment_times.get(ip, 0) < COMMENT_COOLDOWN:
        wait = int(COMMENT_COOLDOWN - (now - _comment_times[ip]))
        return jsonify({"error": f"Подождите {wait} сек."}), 429
    _comment_times[ip] = now
    _prune_rate_dict(_comment_times, now)

    cid = uuid.uuid4().hex[:10]
    sheet = get_sheet()
    if sheet is None:
        return jsonify({"error": "База недоступна"}), 503
    ws = ensure_worksheet(sheet, "Comments")
    if ws is None:
        return jsonify({"error": "Лист недоступен"}), 503
    ensure_headers(ws, ["ID", "Ответ на", "Логин", "Текст", "Дата"])
    append_row_by_headers(ws, {"ID": cid, "Ответ на": parent, "Логин": username,
                               "Текст": text,
                               "Дата": datetime.now().strftime("%Y-%m-%d %H:%M")})
    return jsonify({"status": "ok", "id": cid})


# ============================================================
# ДРУЗЬЯ
# ============================================================
@app.route('/api/friends', methods=['GET'])
def get_friends():
    username = request.args.get('username', '').strip()[:50]
    if not username or not GS_CLIENT:
        return jsonify({"friends": []})
    try:
        sheet = get_sheet()
        if sheet is None:
            return jsonify({"friends": []})
        ws = ensure_worksheet(sheet, "Friends")
        if ws is None:
            return jsonify({"friends": []})
        ensure_headers(ws, ["Логин", "Друг", "Дата"])

        me = username.strip().lower()
        friends = {}
        for row in ws.get_all_values()[1:]:
            if len(row) < 2:
                continue
            a, b = str(row[0]).strip().lower(), str(row[1]).strip().lower()
            if a == me and b != me:
                friends[b] = True
            elif b == me and a != me:
                friends[a] = True

        result = []
        for name in sorted(friends):
            avatar = None
            if _load_avatar_bytes(name):
                avatar = avatar_url_for(name)
            result.append({"username": name, "avatar": avatar})
        return jsonify({"friends": result})
    except Exception:
        traceback.print_exc()
        return jsonify({"friends": []})


@app.route('/api/friends/add', methods=['POST'])
def add_friend():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()[:50]
    friend = str(data.get('friend', '')).strip()[:50]

    if not username:
        return jsonify({"error": "Войдите в аккаунт"}), 400
    if not friend:
        return jsonify({"error": "Укажите имя друга"}), 400
    if friend.lower() == username.lower():
        return jsonify({"error": "Нельзя добавить в друзья самого себя 🙂"}), 400
    if not user_exists(friend):
        return jsonify({"error": "Пользователь с таким именем не найден"}), 404

    sheet = get_sheet()
    if sheet is None:
        return jsonify({"error": "База недоступна"}), 503
    ws = ensure_worksheet(sheet, "Friends")
    if ws is None:
        return jsonify({"error": "Лист недоступен"}), 503
    ensure_headers(ws, ["Логин", "Друг", "Дата"])

    me, fr = username.lower(), friend.lower()
    for row in ws.get_all_values()[1:]:
        if len(row) >= 2 and \
                {str(row[0]).strip().lower(), str(row[1]).strip().lower()} == {me, fr}:
            return jsonify({"error": "Вы уже друзья"}), 400

    append_row_by_headers(ws, {"Логин": username, "Друг": friend,
                               "Дата": datetime.now().strftime("%Y-%m-%d %H:%M")})
    return jsonify({"status": "ok"})


@app.route('/api/friends/remove', methods=['POST'])
def remove_friend():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()[:50]
    friend = str(data.get('friend', '')).strip()[:50]

    if not username or not friend:
        return jsonify({"error": "Нужны имена обоих"}), 400

    sheet = get_sheet()
    if sheet is None:
        return jsonify({"error": "База недоступна"}), 503
    ws = ensure_worksheet(sheet, "Friends")
    if ws is None:
        return jsonify({"error": "Лист недоступен"}), 503

    try:
        me, fr = username.lower(), friend.lower()
        values = ws.get_all_values()
        to_delete = []
        for i, row in enumerate(values[1:], start=2):
            if len(row) >= 2 and \
                    {str(row[0]).strip().lower(), str(row[1]).strip().lower()} == {me, fr}:
                to_delete.append(i)
        for i in sorted(to_delete, reverse=True):
            ws.delete_rows(i)
        return jsonify({"status": "ok"})
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Не удалось удалить"}), 500


# ============================================================
# МИФ ДНЯ (самый популярный)
# ============================================================
def _compute_myth_of_day():
    fallback = {"claim": None, "verdict": None, "explanation": "",
                "count": 0, "period": ""}
    if not GS_CLIENT:
        return fallback
    try:
        sheet = get_sheet()
        if sheet is None:
            return fallback
        ws = ensure_worksheet(sheet, "Logs")
        if ws is None:
            return fallback

        values = ws.get_all_values()
        today_str = datetime.now().strftime("%Y-%m-%d")
        week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        counts_today, counts_week = Counter(), Counter()
        verdicts = {}
        for row in values[1:]:
            if len(row) < 3 or not str(row[0]).strip():
                continue
            claim = str(row[0]).strip()
            day = str(row[2])[:10]
            if day == today_str:
                counts_today[claim] += 1
            if week_ago <= day <= today_str:
                counts_week[claim] += 1
            verdicts[claim] = _normalize_verdict(row[1])

        counts, period = (counts_today, "сегодня") if counts_today \
            else (counts_week, "за неделю")
        if not counts:
            return fallback

        claim = counts.most_common(1)[0][0]
        info = _fact_lookup(claim) or {}
        return {"claim": claim,
                "verdict": info.get("verdict") or verdicts.get(claim),
                "explanation": info.get("explanation", ""),
                "count": counts[claim], "period": period}
    except Exception:
        traceback.print_exc()
        return fallback


@app.route('/api/myth-of-day')
def myth_of_day():
    return jsonify(_compute_myth_of_day())


# ============================================================
# СТАТИСТИКА ПЛАТФОРМЫ (полоска над вкладками)
# ============================================================
_stats_cache = {"data": None, "ts": 0}
STATS_CACHE_TTL = 120  # секунды — не дёргаем Google Sheets на каждый чих


@app.route('/api/stats')
def platform_stats():
    now = time.time()
    if _stats_cache["data"] is not None and now - _stats_cache["ts"] < STATS_CACHE_TTL:
        return jsonify(_stats_cache["data"])

    result = {"rating": None, "best_player": None,
              "best_player_points": None, "myth_of_day": None}

    if GS_CLIENT:
        try:
            sheet = get_sheet()
            if sheet is not None:
                # Средняя оценка по сердечкам (лист Ratings: [claim, rating, ...])
                ratings_ws = ensure_worksheet(sheet, "Ratings")
                if ratings_ws:
                    vals = []
                    for r in ratings_ws.get_all_values()[1:]:
                        try:
                            vals.append(float(str(r[1]).replace(',', '.')))
                        except (TypeError, ValueError, IndexError):
                            pass
                    if vals:
                        result["rating"] = round(sum(vals) / len(vals), 1)

                # Лучший игрок — №1 из рейтинга
                leaders = _compute_leaders()
                if leaders:
                    result["best_player"] = leaders[0]["username"]
                    result["best_player_points"] = leaders[0]["points"]

                # Миф дня — самый проверяемый
                myth = _compute_myth_of_day()
                if myth.get("claim"):
                    result["myth_of_day"] = myth["claim"]
        except Exception:
            traceback.print_exc()

    _stats_cache["data"] = result
    _stats_cache["ts"] = now
    return jsonify(result)


# ============================================================
# РЕЙТИНГ ПОЛЬЗОВАТЕЛЕЙ
# ============================================================
def _compute_leaders():
    """Возвращает топ-10 игроков: [{username, points, level}]."""
    if not GS_CLIENT:
        return []
    try:
        sheet = get_sheet()
        if sheet is None:
            return []

        logs_ws = ensure_worksheet(sheet, "Logs")
        sugg_ws = ensure_worksheet(sheet, "Suggestions")
        game_ws = ensure_worksheet(sheet, "GameScores")
        users_ws = ensure_worksheet(sheet, "Users")

        checked_map, suggested_map, best_score_map = Counter(), Counter(), {}

        if logs_ws:
            for row in logs_ws.get_all_values()[1:]:
                if len(row) >= 4 and str(row[3]).strip() and \
                        str(row[3]).strip().lower() != "гость":
                    checked_map[str(row[3]).strip().lower()] += 1

        if sugg_ws:
            for row in sugg_ws.get_all_values()[1:]:
                if len(row) >= 1 and str(row[0]).strip() and \
                        str(row[0]).strip().lower() != "аноним":
                    suggested_map[str(row[0]).strip().lower()] += 1

        if game_ws:
            for row in game_ws.get_all_values()[1:]:
                if len(row) >= 2 and str(row[0]).strip():
                    name = str(row[0]).strip().lower()
                    try:
                        sc = int(float(row[1] or 0))
                    except (TypeError, ValueError):
                        sc = 0
                    best_score_map[name] = max(best_score_map.get(name, 0), sc)

        leaders = []
        if users_ws:
            for r in users_ws.get_all_records():
                name = str(r.get('Логин', '')).strip()
                if not name:
                    continue
                key = name.lower()
                points = checked_map.get(key, 0) * 2 \
                    + suggested_map.get(key, 0) * 5 \
                    + best_score_map.get(key, 0)
                leaders.append({"username": name, "points": points,
                                "level": level_name(points)})

        leaders.sort(key=lambda x: -x["points"])
        return leaders[:10]
    except Exception:
        traceback.print_exc()
        return []


@app.route('/api/leaderboard')
def leaderboard():
    return jsonify({"leaders": _compute_leaders()})


# ============================================================
# АЧИВКИ
# ============================================================
def _user_stats_for_achievements(username):
    stats = {"checked": 0, "suggested": 0, "games": 0, "best_score": 0,
             "comments": 0, "streak": 0, "best_streak": 0}
    if not GS_CLIENT or not username:
        return stats
    try:
        sheet = get_sheet()
        if sheet is None:
            return stats
        stats["checked"] = count_user_rows(
            ensure_worksheet(sheet, "Logs"), username, 3)
        stats["suggested"] = count_user_rows(
            ensure_worksheet(sheet, "Suggestions"), username, 0)

        game_ws = ensure_worksheet(sheet, "GameScores")
        if game_ws:
            for row in game_ws.get_all_values()[1:]:
                if len(row) >= 4 and row[0].strip().lower() == username.lower():
                    stats["games"] += 1
                    try:
                        stats["best_score"] = max(stats["best_score"],
                                                  int(float(row[1] or 0)))
                    except (TypeError, ValueError):
                        pass

        comm_ws = ensure_worksheet(sheet, "Comments")
        if comm_ws:
            stats["comments"] = count_user_rows(comm_ws, username, 2)

        stats.update(read_streak(username))
    except Exception:
        traceback.print_exc()
    return stats


ACHIEVEMENTS = [
    {"id": "first_check", "emoji": "🌱", "name": "Первый шаг",
     "desc": "Проверить первый миф", "check": lambda s: s["checked"] >= 1},
    {"id": "ten_checks", "emoji": "🔍", "name": "Доказатель",
     "desc": "10 проверок фактов", "check": lambda s: s["checked"] >= 10},
    {"id": "fifty_checks", "emoji": "⭐", "name": "Эксперт",
     "desc": "50 проверок фактов", "check": lambda s: s["checked"] >= 50},
    {"id": "first_suggest", "emoji": "💡", "name": "Идея",
     "desc": "Предложить свой миф", "check": lambda s: s["suggested"] >= 1},
    {"id": "first_game", "emoji": "🎮", "name": "Игрок",
     "desc": "Сыграть первый раунд в игру", "check": lambda s: s["games"] >= 1},
    {"id": "game_master", "emoji": "🏆", "name": "Мастер игры",
     "desc": "Набрать 50+ очков за игру", "check": lambda s: s["best_score"] >= 50},
    {"id": "streak_3", "emoji": "🔥", "name": "Огонь",
     "desc": "Серия входов 3 дня", "check": lambda s: s["best_streak"] >= 3},
    {"id": "streak_7", "emoji": "🚀", "name": "Неделя силы",
     "desc": "Серия входов 7 дней", "check": lambda s: s["best_streak"] >= 7},
    {"id": "chatter", "emoji": "💬", "name": "Собеседник",
     "desc": "Оставить комментарий в обсуждениях", "check": lambda s: s["comments"] >= 1},
]


@app.route('/api/achievements')
def achievements():
    username = request.args.get('username', '').strip()[:50]
    stats = _user_stats_for_achievements(username)
    result = [{"id": a["id"], "emoji": a["emoji"], "name": a["name"],
               "desc": a["desc"], "unlocked": bool(a["check"](stats))}
              for a in ACHIEVEMENTS]
    return jsonify({"achievements": result, "stats": stats})


# ============================================================
# ДОКАЗАТЕЛЬНАЯ МЕДИЦИНА (тексты Веры)
# ============================================================
EVIDENCE_CONTENT = {
    "intro": ("Привет! Я Вера. Ты наверняка слышал фразу «бабушка всегда лечила этим», "
              "и в ней есть своя теплота. Но когда речь заходит о здоровье, нам нужен "
              "не просто опыт поколений, а уверенность в том, что лечение действительно "
              "работает и не навредит. Давай расскажу, как наука помогает отделять "
              "правду от мифов."),
    "sections": [
        {"title": "Когда появилась доказательная медицина",
         "text": ("Хотя люди лечили друг друга тысячи лет, доказательная медицина "
                  "(Evidence-Based Medicine) как строгий подход оформилась только "
                  "в 1990-х годах. Но корни уходят гораздо глубже: ещё в 1747 году "
                  "шотландский врач Джеймс Линд провёл первый в истории контролируемый "
                  "эксперимент — доказал, что цитрусовые спасают моряков от цинги. "
                  "Он разделил больных на группы и давал им разное лечение. Это и есть "
                  "основа науки: сравнить и посмотреть, что реально работает.")},
        {"title": "В чём суть научного подхода",
         "text": ("Доказательная медицина опирается на три кита:\n"
                  "1. Научные исследования — смотрим не на один случай («соседу "
                  "помогло»), а на сотни и тысячи пациентов.\n"
                  "2. Клинический опыт врача — цифры важны, но врач должен уметь "
                  "применять их к конкретному человеку.\n"
                  "3. Ценности пациента — учитываем твои желания, но всегда в рамках "
                  "безопасности.")},
        {"title": "Почему «народное» не значит «безопасное»",
         "text": ("Не всё натуральное — безопасное. В растениях содержатся мощные "
                  "вещества: например, в наперстянке есть дигоксин, лекарство для "
                  "сердца, — но в неправильной дозе это яд. Народные методы обычно не "
                  "проходят проверку на дозировку, побочные эффекты и стандартизацию: "
                  "в одной чашке отвара концентрация веществ может быть в десять раз "
                  "выше, чем в другой.")},
        {"title": "Зачем мы играем в «Миф vs Правда»",
         "text": ("Наша игра — тренировка критического мышления. Мы берём популярные "
                  "убеждения и смотрим на них через призму науки. Это не значит, что "
                  "мы отрицаем традиции, но мы хотим, чтобы ты знал факты. Метод прошёл "
                  "клинические испытания и рекомендован врачами — «Правда». Красивая "
                  "легенда без доказательств — «Миф».")},
    ],
}


@app.route('/api/evidence')
def evidence():
    return jsonify(EVIDENCE_CONTENT)


# ============================================================
# РЕГИСТРАЦИЯ И ВХОД
# ============================================================
@app.route('/api/register', methods=['POST'])
def register():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()
    password = str(data.get('password', ''))

    if not username or len(password) < 4:
        return jsonify({"error": "Имя не пустое, пароль от 4 символов"}), 400
    if not GS_CLIENT:
        return jsonify({"error": "База пользователей недоступна"}), 500

    try:
        sheet = get_sheet()
        if sheet is None:
            return jsonify({"error": "Таблица недоступна"}), 500
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return jsonify({"error": "Лист 'Users' недоступен"}), 500
        ensure_headers(ws, USER_HEADERS)

        records = ws.get_all_records()
        existing = [str(r.get('Логин', '')).lower() for r in records if r.get('Логин')]
        if username.lower() in existing:
            return jsonify({"error": "Такое имя уже занято"}), 400

        ws.append_row([username, hash_password(password),
                       datetime.now().strftime("%Y-%m-%d %H:%M")])
        try:
            _users_colmap(ws)
            update_streak_in_sheet(username)
        except Exception:
            pass

        print(f"👤 Новый пользователь: {username}")
        return jsonify({"status": "ok", "username": username})
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Ошибка регистрации"}), 500


@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json() or {}
    username = str(data.get('username', '')).strip()
    password = str(data.get('password', ''))

    if not GS_CLIENT:
        return jsonify({"error": "База пользователей недоступна"}), 500

    try:
        sheet = get_sheet()
        if sheet is None:
            return jsonify({"error": "Таблица недоступна"}), 500
        ws = ensure_worksheet(sheet, "Users")
        if ws is None:
            return jsonify({"error": "Лист 'Users' недоступен"}), 500
        ensure_headers(ws, USER_HEADERS)

        records = ws.get_all_records()
        for r in records:
            if str(r.get('Логин', '')).lower() == username.lower():
                if str(r.get('Пароль (хэш)', '')) == hash_password(password):
                    return jsonify({"status": "ok", "username": username})
                return jsonify({"error": "Неверный пароль"}), 401
        return jsonify({"error": "Пользователь не найден"}), 404
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Ошибка входа"}), 500


@app.route('/api/debug')
def debug_gigachat():
    info = {
        "proxy_set": bool(PROXY_URL),
        "auth_key_set": bool(GIGACHAT_AUTH_KEY),
        "keys_set": bool(GIGACHAT_CLIENT_ID and GIGACHAT_CLIENT_SECRET),
        "cert_file": bool(os.path.exists(CERT_PATH)),
    }
    if not (info["auth_key_set"] or info["keys_set"]):
        return jsonify({**info, "result": "Ключи не найдены"})
    try:
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept': 'application/json',
            'RqUID': str(uuid.uuid4()),
            'Authorization': _auth_header_value(),
        }
        response = requests.post(
            GIGACHAT_AUTH_URL,
            headers=headers,
            data={'scope': 'GIGACHAT_API_PERS'},
            verify=_gigachat_verify(),
            proxies=proxies,
            timeout=15,
        )
        info["status"] = response.status_code
        info["result"] = ("Токен получен! GigaChat доступен."
                          if response.status_code == 200
                          else "GigaChat ответил ошибкой.")
    except Exception as e:
        info["status"] = "нет ответа"
        info["result"] = f"Запрос не дошёл: {repr(e)[:200]}"
    return jsonify(info)


# ============================================================
# БЛОГ ВЕРЫ (лист Posts: Date, Title, Content, Author, Likes)
# ============================================================
BLOG_HEADERS = ["Date", "Title", "Content", "Author", "Likes"]


def _blog_worksheet():
    """Открывает лист Posts и гарантирует, что заголовки на месте."""
    sheet = get_sheet()
    if sheet is None:
        return None
    ws = ensure_worksheet(sheet, "Posts")
    if ws is None:
        return None
    ensure_headers(ws, BLOG_HEADERS)
    return ws


@app.route('/api/posts')
def get_posts():
    """Отдаёт все посты блога. Новые сверху. row_index нужен для лайков."""
    ws = _blog_worksheet()
    if ws is None:
        return jsonify({"posts": []})
    try:
        rows = ws.get_all_values()
        headers = [str(h).strip() for h in rows[0]] if rows else BLOG_HEADERS
        posts = []
        for i, row in enumerate(rows[1:], start=2):  # start=2 — реальный номер строки
            while len(row) < len(headers):
                row.append("")
            item = dict(zip(headers, row))
            if not str(item.get("Title", "")).strip():
                continue  # пропускаем пустые строки
            try:
                likes = int(float(item.get("Likes") or 0))
            except (TypeError, ValueError):
                likes = 0
            posts.append({
                "row_index": i,
                "date": str(item.get("Date", "")),
                "title": str(item.get("Title", "")),
                "content": str(item.get("Content", "")),
                "author": str(item.get("Author", "") or "Вера"),
                "likes": likes,
            })
        posts.reverse()  # новые сверху
        return jsonify({"posts": posts[:50]})
    except Exception:
        traceback.print_exc()
        return jsonify({"posts": []})


@app.route('/api/post', methods=['POST'])
def add_post():
    """Создание поста — только для админов."""
    username = current_user()
    if not is_admin(username):
        return jsonify({"error": "Писать посты может только команда Веры"}), 403

    data = request.get_json() or {}
    title = str(data.get('title', '')).strip()[:200]
    content = str(data.get('content', '')).strip()[:3000]

    if not title or not content:
        return jsonify({"error": "Заполните заголовок и текст"}), 400

    ws = _blog_worksheet()
    if ws is None:
        return jsonify({"error": "База недоступна"}), 503
    try:
        append_row_by_headers(ws, {
            "Date": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "Title": title,
            "Content": content,
            "Author": username,
            "Likes": 0,
        })
        return jsonify({"status": "ok", "message": "Пост опубликован!"})
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Не удалось сохранить пост"}), 500


@app.route('/api/post/like', methods=['POST'])
def like_post():
    """Ставит лайк посту по номеру строки в таблице."""
    data = request.get_json() or {}
    try:
        row_index = int(data.get('row_index', 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Некорректный пост"}), 400
    if row_index < 2:
        return jsonify({"error": "Некорректный пост"}), 400

    ws = _blog_worksheet()
    if ws is None:
        return jsonify({"error": "База недоступна"}), 503
    try:
        headers = [str(h).strip() for h in (ws.row_values(1) or BLOG_HEADERS)]
        if "Likes" not in headers:
            return jsonify({"error": "Колонка Likes не найдена"}), 400
        likes_col = headers.index("Likes") + 1
        raw = ws.cell(row_index, likes_col).value
        current = int(float(raw)) if raw and str(raw).strip() else 0
        ws.update_cell(row_index, likes_col, current + 1)
        return jsonify({"status": "ok", "likes": current + 1})
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Не удалось поставить лайк"}), 500


# Глобальная защита: если где-то случится ошибка — сервер не упадёт целиком.
@app.errorhandler(Exception)
def handle_all_errors(e):
    print("❌ Общая ошибка:")
    traceback.print_exc()
    if hasattr(e, 'code'):
        return jsonify({"error": str(e)[:300]}), e.code
    return jsonify({"error": "Внутренняя ошибка сервера"}), 500


if __name__ == '__main__':
    print("🚀 Сервер запущен...")
    port = int(os.environ.get('PORT', 8080))
    app.run(host='0.0.0.0', port=port, debug=False)
