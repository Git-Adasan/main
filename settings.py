import asyncio
import logging
import os
import re
import sqlite3
import tempfile
import time
from collections import defaultdict, deque
from datetime import timedelta

from aiogram import Bot, Dispatcher, F
from aiohttp import web
from aiogram.filters import (IS_MEMBER, IS_NOT_MEMBER, ChatMemberUpdatedFilter,
                             Command)
from dotenv import load_dotenv
from aiogram.types import (BufferedInputFile, InputMediaDocument, CallbackQuery, ChatMemberUpdated, ChatPermissions,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

from media_check import is_bad_site, is_nsfw, load_domains
from settings import enabled, has_custom_word, owner_of, register, router, setup_commands

# ===== НАСТРОЙКИ =====
load_dotenv()  # читает файл .env из этой папки
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))  # ваш ID: сюда идут журнал и жалобы
WELCOME = ("👋 Қош келдіңіз, {name}!\n"
           "Ережелер: жарнама, бөтен сілтеме, боқтық, спам, порно және казино болмасын.\n\n"
           "👋 Добро пожаловать!\n"
           "Правила: без рекламы, чужих ссылок, мата, спама, порно и казино.")
MAX_WARNS = 3                        # после стольких нарушений — мут
MUTE_TIME = timedelta(hours=24)
FLOOD_COUNT, FLOOD_SECONDS = 5, 10   # 5 сообщений за 10 секунд = флуд
ALLOWED_DOMAINS = {"youtube.com", "youtu.be"}  # разрешённые ссылки
MY_CHANNELS = {"library_adasan"}      # мой канал (маленькими буквами)

# Порно и казино — бан навсегда
BAN_RE = re.compile(
    r"\b(казино|casino|1xbet|1хбет|1win|мостбет|mostbet|вавада|vavada|melbet|мелбет"
    r"|pin-?up|пинап казино|фриспин|free ?spin|ставки на спорт|порно|porn|onlyfans"
    r"|онлифанс|интим.?услуг|секс.?знакомств|xxx)", re.I)

# Мат (проверяется по отдельным словам)
MAT_RE = re.compile(
    r"^((на|по|ни|о|а|до)?ху(й|е|я|и|ю)\w*"
    r"|(за|от|с|по|на|вы|разъ|у|при|до|про|пере|объ|подъ)?еб(а|у|и|н|л)\w*"
    r"|(за|по|на|с|рас|от|вы|о)?пизд\w*"
    r"|бля(д\w*|т\w*|)"
    r"|муд(ак|ил|озв)\w*|долбоеб\w*|пид(о|а)р\w*|гандон\w*"
    r"|сук(а|и|у|ой|ин\w*)|fuck\w*|shit)$")

# подозрительные названия наборов стикеров
STICKER_RE = re.compile(r"porn|sex|nude|naked|hentai|erotic|xxx|18\+|порн|секс|эрот", re.I)

# слова из вашего списка и казахский мат
MAT_EXTRA_RE = re.compile(
    r"^(шайтан|нокта|тварь|мразь|залупа|ублюд\w*|шлюх\w*|выбляд\w*"
    r"|(қ|к)ота(қ|к)\w*|с(і|и)ге(й|и)\w*|жәлеп\w*|қаншық\w*)$")
MAT_PHRASES = ("сорай кет",)

# реклама без ссылок: сильная фраза ИЛИ предложение заработка + «напиши мне»
AD_STRONG = re.compile(r"пассивный доход|заработок (от|без вложений)|доход от \d|"
                       r"ақша табудың оңай|салымсыз табыс", re.I)
AD_OFFER = re.compile(r"заработ|подработ|вакансия|доход|табыс|қосымша жұмыс", re.I)
AD_CONTACT = re.compile(r"(пиши|напиши)\w*( мне)? в (лс|личку|личные)|жеке(ге)? жаз|"
                        r"лс.?ке жаз|личкаға жаз", re.I)

# латинские буквы, которыми подменяют русские
LOOKALIKE = str.maketrans("aceopxyk", "асеорхук")

bot: Bot
dp = Dispatcher()
dp.include_router(router)
flood = defaultdict(deque)
repeats = defaultdict(deque)     # (чат, человек) -> [(время, текст)]
last_report: dict = {}
last_welcome: dict = {}

db = sqlite3.connect(os.getenv("DB_PATH", "warns.db"))
db.execute("CREATE TABLE IF NOT EXISTS warns"
           "(chat INTEGER, user INTEGER, n INTEGER, PRIMARY KEY(chat, user))")
db.execute("CREATE TABLE IF NOT EXISTS chat_sets"
           "(chat INTEGER, name TEXT, PRIMARY KEY(chat, name))")
db.execute("CREATE TABLE IF NOT EXISTS blacklist"
           "(chat INTEGER, user INTEGER, PRIMARY KEY(chat, user))")


def add_black(chat: int, user: int):
    db.execute("INSERT OR IGNORE INTO blacklist VALUES(?,?)", (chat, user))
    db.commit()


def in_black(chat: int, user: int) -> bool:
    return db.execute("SELECT 1 FROM blacklist WHERE chat=? AND user=?",
                      (chat, user)).fetchone() is not None


def add_warn(chat: int, user: int) -> int:
    db.execute("INSERT INTO warns VALUES(?,?,1) ON CONFLICT(chat,user) "
               "DO UPDATE SET n=n+1", (chat, user))
    db.commit()
    return db.execute("SELECT n FROM warns WHERE chat=? AND user=?",
                      (chat, user)).fetchone()[0]


def normalize(text: str) -> str:
    words = []
    for w in text.lower().replace("ё", "е").split():
        if re.search("[а-я]", w):
            w = w.translate(LOOKALIKE)
        words.append(w)
    return " ".join(words)


def has_mat(text: str) -> bool:
    t = normalize(text)
    return (any(p in t for p in MAT_PHRASES)
            or any(MAT_RE.match(w) or MAT_EXTRA_RE.match(w)
                   for w in re.findall(r"\w+", t)))


def is_banned_content(text: str) -> bool:
    return bool(BAN_RE.search(text) or BAN_RE.search(normalize(text)))


def get_links(m: Message) -> list[str]:
    text = m.text or m.caption or ""
    links = []
    for e in m.entities or m.caption_entities or []:
        if e.type == "url":
            links.append(e.extract_from(text))
        elif e.type == "text_link":
            links.append(e.url)
        elif e.type in ("code", "pre"):  # ссылки, спрятанные в коде
            for x in re.findall(r"(?:\w+://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[^\s\"'<>)]*)?",
                                e.extract_from(text), re.I):
                if re.match(r"\w+://|www\.|t\.me/", x, re.I) or is_bad_site(x):
                    links.append(x)
    if m.reply_markup:  # ссылки в кнопках
        links += [b.url for row in m.reply_markup.inline_keyboard
                  for b in row if b.url]
    return links


def is_allowed(link: str) -> bool:
    host = re.sub(r"^\w+://", "", link.lower())
    host = re.split(r"[/?#]", host)[0].removeprefix("www.")
    if host in ("t.me", "telegram.me"):
        path = re.sub(r"^(\w+://)?[^/]+/?", "", link.lower())
        return re.split(r"[/?#]", path)[0] in MY_CHANNELS
    return host in ALLOWED_DOMAINS


def from_my_channel(m: Message) -> bool:
    origin = m.forward_origin
    return bool(origin and origin.type == "channel"
                and (origin.chat.username or "").lower() in MY_CHANNELS)


async def is_admin(chat_id: int, user_id: int) -> bool:
    member = await bot.get_chat_member(chat_id, user_id)
    return member.status in ("administrator", "creator")


def is_ad(text: str) -> bool:
    t = text.lower()
    return bool(AD_STRONG.search(t) or (AD_OFFER.search(t) and AD_CONTACT.search(t)))


def is_repeat(chat: int, user: int, text: str) -> bool:
    """Один и тот же длинный текст 3 раза за час."""
    t = " ".join(text.lower().split())
    if len(t) < 15:
        return False
    q, now = repeats[(chat, user)], time.monotonic()
    while q and now - q[0][0] > 3600:
        q.popleft()
    q.append((now, t))
    return sum(old == t for _, old in q) >= 3


async def tell_admin(chat_id: int, text: str, button: str = "", data: str = ""):
    recipient = owner_of(chat_id) or ADMIN_ID
    if not recipient:
        return
    markup = None
    if button:
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=button, callback_data=data)]])
    try:
        await bot.send_message(recipient, text, reply_markup=markup, parse_mode=None)
    except Exception:
        logging.warning("Журнал не отправлен: напишите боту /start в личку")


async def log_action(chat, user, action: str, message_text: str = ""):
    await tell_admin(
        chat.id,
        f"{action}\nГруппа: {chat.title}\nКто: {user.full_name} (ID {user.id})"
        + (f"\nСообщение: {message_text[:300]}" if message_text else ""),
        "↩️ Отменить наказание", f"undo:{chat.id}:{user.id}")


async def forgive(chat_id: int, user_id: int):
    """Разбан, снятие мута, очистка чёрного списка и предупреждений."""
    for table in ("blacklist", "warns"):
        db.execute(f"DELETE FROM {table} WHERE chat=? AND user=?", (chat_id, user_id))
    db.commit()
    member = await bot.get_chat_member(chat_id, user_id)
    if member.status == "kicked":
        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    elif member.status == "restricted":
        rights = (await bot.get_chat(chat_id)).permissions
        await bot.restrict_chat_member(chat_id, user_id, rights)


async def mute(chat_id: int, user_id: int, duration: timedelta):
    await bot.restrict_chat_member(
        chat_id, user_id, ChatPermissions(can_send_messages=False),
        until_date=duration)


async def remember_chat(chat):
    """Telegram не даёт список групп, поэтому запоминаем по сообщениям."""
    if owner_of(chat.id):
        return
    try:
        admins = await bot.get_chat_administrators(chat.id)
    except Exception:
        return logging.warning("Не удалось получить админов группы %s", chat.id)
    owner = next((a.user.id for a in admins if a.status == "creator"), None)
    if owner:
        register(chat, owner)


async def ban_forever(m: Message):
    await m.delete()
    if m.sender_chat:  # писали от имени канала
        await bot.ban_chat_sender_chat(m.chat.id, m.sender_chat.id)
    else:              # без until_date = навсегда
        add_black(m.chat.id, m.from_user.id)
        await bot.ban_chat_member(m.chat.id, m.from_user.id, revoke_messages=True)
        await log_action(m.chat, m.from_user, "🚫 Бан (порно, казино или бот)",
                         m.text or m.caption or "")


async def punish(m: Message, reason: str):
    await m.delete()
    if m.sender_chat:
        return
    user = m.from_user
    n = add_warn(m.chat.id, user.id)
    if n >= MAX_WARNS:
        await mute(m.chat.id, user.id, MUTE_TIME)
        text = f"🔇 {user.full_name}: мут на 24 часа ({reason})."
    else:
        text = f"⚠️ {user.full_name}: {reason}. Предупреждение {n}/{MAX_WARNS}."
    await m.answer(text, parse_mode=None)
    action = "🔇 Мут" if n >= MAX_WARNS else f"⚠️ Предупреждение {n}"
    await log_action(m.chat, user, f"{action}: {reason}", m.text or m.caption or "")


GROUP = F.chat.type.in_({"group", "supergroup"})


def is_anonymous(m: Message) -> bool:
    return bool(m.sender_chat and m.sender_chat.id == m.chat.id)


@dp.message(F.new_chat_members | F.left_chat_member, GROUP)
async def delete_service(m: Message):
    """Удаляет «присоединился» и «покинул группу»."""
    if enabled(m.chat.id, "service"):
        await m.delete()


@dp.message(Command("settings"), GROUP)
async def settings_command(m: Message):
    anonymous = is_anonymous(m)
    if not anonymous and (m.sender_chat
                          or not await is_admin(m.chat.id, m.from_user.id)):
        return await m.delete()
    if anonymous:
        return await m.answer("Отключите анонимность и повторите команду.")
    register(m.chat, m.from_user.id)
    await m.delete()
    await m.answer(f"Настройки в личке: https://t.me/{(await bot.me()).username}?start=menu")


@dp.message(Command("ban", "mute", "unmute", "warn"), GROUP)
async def admin_command(m: Message):
    """Команды ответом на сообщение. /mute 2 — мут на 2 часа."""
    if not is_anonymous(m) and (m.sender_chat
                                or not await is_admin(m.chat.id, m.from_user.id)):
        return await m.delete()
    parts = (m.text or m.caption).split()
    command = parts[0][1:].split("@")[0].lower()
    target = m.reply_to_message
    if not target:
        return await m.answer("Ответьте этой командой на сообщение нарушителя.")
    if target.sender_chat:  # канал можно только забанить
        if command == "ban" and target.sender_chat.id != m.chat.id:
            await target.delete()
            await bot.ban_chat_sender_chat(m.chat.id, target.sender_chat.id)
        return await m.delete()
    user = target.from_user
    if user.id == bot.id or await is_admin(m.chat.id, user.id):
        return await m.answer("Админов и самого бота наказать нельзя.")

    if command == "ban":
        add_black(m.chat.id, user.id)
        await target.delete()
        await bot.ban_chat_member(m.chat.id, user.id)
        result = "🚫 Бан"
    elif command == "mute":
        arg = parts[1] if len(parts) > 1 else ""
        hours = min(int(arg), 720) if arg.isdecimal() and int(arg) > 0 else 24
        await mute(m.chat.id, user.id, timedelta(hours=hours))
        result = f"🔇 Мут на {hours} ч."
    elif command == "unmute":
        await forgive(m.chat.id, user.id)
        result = "🔊 Мут снят"
    else:
        n = add_warn(m.chat.id, user.id)
        result = f"⚠️ Предупреждение {n}/{MAX_WARNS}"
        if n >= MAX_WARNS:
            await mute(m.chat.id, user.id, MUTE_TIME)
            result += ", мут на 24 часа"
    await m.delete()
    await m.answer(f"{result}: {user.full_name}", parse_mode=None)
    await log_action(m.chat, user, f"{result} (команда админа)",
                     target.text or target.caption or "")


@dp.message(Command("report"), GROUP)
async def report(m: Message):
    await m.delete()
    target = m.reply_to_message
    if not target or target.sender_chat or not (owner_of(m.chat.id) or ADMIN_ID):
        return
    key = (m.chat.id, m.from_user.id)
    if time.monotonic() - last_report.get(key, -60) < 60:  # не чаще раза в минуту
        return
    last_report[key] = time.monotonic()
    user = target.from_user
    link = (f"\nhttps://t.me/{m.chat.username}/{target.message_id}"
            if m.chat.username else "")
    await tell_admin(
        m.chat.id,
        f"🆘 Жалоба от {m.from_user.full_name}\nГруппа: {m.chat.title}\n"
        f"На: {user.full_name} (ID {user.id})\n"
        f"Сообщение: {(target.text or target.caption or '[медиа]')[:300]}{link}",
        "🚫 Забанить", f"ban:{m.chat.id}:{user.id}")
    await m.answer("Жалоба отправлена админу.")


@dp.callback_query(F.data.startswith(("undo:", "ban:")))
async def admin_button(c: CallbackQuery):
    action, chat_id, user_id = c.data.split(":")
    chat_id, user_id = int(chat_id), int(user_id)
    if c.from_user.id != ADMIN_ID and not await is_admin(chat_id, c.from_user.id):
        return await c.answer("Нет доступа", show_alert=True)
    if action == "undo":
        await forgive(chat_id, user_id)
    elif await is_admin(chat_id, user_id):
        return await c.answer("Это админ группы", show_alert=True)
    else:
        add_black(chat_id, user_id)
        await bot.ban_chat_member(chat_id, user_id, revoke_messages=True)
    await c.answer("Готово")
    await c.message.edit_reply_markup(reply_markup=None)


@dp.message(Command("unblack"), F.chat.type.in_({"group", "supergroup"}))
async def unblack(m: Message):
    """Админ: /unblack ID — убрать из чёрного списка и разбанить."""
    anonymous = m.sender_chat and m.sender_chat.id == m.chat.id
    if not anonymous and (m.sender_chat
                          or not await is_admin(m.chat.id, m.from_user.id)):
        return await m.delete()
    parts = m.text.split()
    if len(parts) != 2 or not parts[1].isdigit():
        return await m.answer("Формат: /unblack ID_пользователя")
    user = int(parts[1])
    db.execute("DELETE FROM blacklist WHERE chat=? AND user=?", (m.chat.id, user))
    db.commit()
    await bot.unban_chat_member(m.chat.id, user, only_if_banned=True)
    await m.answer("Убран из чёрного списка.")


@dp.message(Command("badsticker"), F.chat.type.in_({"group", "supergroup"}))
async def bad_sticker(m: Message):
    """Админ отвечает этой командой на стикер, и весь набор запрещается."""
    anonymous = m.sender_chat and m.sender_chat.id == m.chat.id
    if not anonymous and (m.sender_chat
                          or not await is_admin(m.chat.id, m.from_user.id)):
        return await m.delete()
    st = m.reply_to_message and m.reply_to_message.sticker
    if not st or not st.set_name:
        return await m.answer("Ответьте командой /badsticker на стикер из набора.")
    db.execute("INSERT OR IGNORE INTO chat_sets VALUES(?,?)", (m.chat.id, st.set_name))
    db.commit()
    await m.reply_to_message.delete()
    await m.answer("Набор стикеров запрещён.")


@dp.message(F.chat.type.in_({"group", "supergroup"}))
@dp.edited_message(F.chat.type.in_({"group", "supergroup"}))
async def moderate(m: Message):
    await remember_chat(m.chat)
    # анонимные админы и посты из привязанного канала
    if m.is_automatic_forward or (m.sender_chat and m.sender_chat.id == m.chat.id):
        return
    if from_my_channel(m):  # посты, пересланные из моего канала
        return
    if not m.sender_chat and await is_admin(m.chat.id, m.from_user.id):
        return

    chat = m.chat.id

    def on(feature):
        return enabled(chat, feature)

    name = m.sticker.set_name if m.sticker else None
    banned_set = name and db.execute(
        "SELECT 1 FROM chat_sets WHERE chat=? AND name=?", (chat, name)).fetchone()
    if on("stickers") and (banned_set or (name and STICKER_RE.search(name))):
        return await punish(m, "такие стикеры запрещены")

    links = get_links(m)
    text = m.text or m.caption or ""
    content = " ".join([text, *links, m.via_bot.username if m.via_bot else ""])

    if ((on("porn") and (is_banned_content(content)
                         or any(is_bad_site(x) for x in links)))
            or (on("bots") and m.from_user.is_bot and not m.sender_chat)
            or (on("media") and await is_nsfw(bot, m))):
        return await ban_forever(m)
    if on("links") and any(not is_allowed(link) for link in links):
        return await punish(m, "ссылки запрещены")
    if on("mat") and has_mat(content):
        return await punish(m, "мат запрещён")
    if has_custom_word(chat, content):
        return await punish(m, "запрещённое слово")
    if on("ads") and is_ad(text):
        return await punish(m, "реклама запрещена")
    if on("repeat") and not m.edit_date and is_repeat(chat, m.from_user.id, text):
        return await punish(m, "повтор одного сообщения")

    if on("flood") and not m.edit_date:
        q = flood[(chat, m.from_user.id)]
        now = time.monotonic()
        q.append(now)
        while now - q[0] > FLOOD_SECONDS:
            q.popleft()
        if len(q) > FLOOD_COUNT:
            await punish(m, "флуд")


@dp.chat_member(ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
async def on_join(event: ChatMemberUpdated):
    user = event.new_chat_member.user
    if user.id == bot.id:
        return
    name = f"{user.full_name} {user.username or ''}"
    # тех, кого добавил админ, не проверяем
    if not await is_admin(event.chat.id, event.from_user.id):
        cid = event.chat.id
        if (in_black(cid, user.id) or (user.is_bot and enabled(cid, "bots"))
                or (enabled(cid, "porn") and is_banned_content(name))):
            add_black(event.chat.id, user.id)
            await bot.ban_chat_member(event.chat.id, user.id)
            return await log_action(event.chat, user, "🚫 Бан при входе")
    if user.is_bot or not enabled(event.chat.id, "welcome"):
        return
    old = last_welcome.pop(event.chat.id, None)
    if old:  # старое приветствие убираем, чтобы не засорять чат
        try:
            await bot.delete_message(event.chat.id, old)
        except Exception:
            pass
    sent = await bot.send_message(event.chat.id, WELCOME.format(name=user.full_name),
                                  parse_mode=None)
    last_welcome[event.chat.id] = sent.message_id


async def start_web():
    """Для Web Service на Render: открывает порт, который он ждёт."""
    port = os.getenv("PORT")
    if not port:  # на компьютере и в Background Worker не нужен
        return
    app = web.Application()

    async def alive(request):
        return web.Response(text="OK")

    app.router.add_get("/", alive)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()


# ===== копия базы в личке админа: бесплатный Render стирает файлы =====
BACKUP_NAME = "bot_backup.db"
backup_state = {"message": None, "dump": None}
DATA_TABLES = ("chats", "off", "words", "warns", "blacklist", "chat_sets")


def db_is_empty() -> bool:
    return not any(db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                   for t in DATA_TABLES)


async def restore_backup():
    pinned = (await bot.get_chat(ADMIN_ID)).pinned_message
    doc = getattr(pinned, "document", None)
    if not doc or doc.file_name != BACKUP_NAME:
        return logging.info("Копии базы пока нет")
    backup_state["message"] = pinned.message_id
    if not db_is_empty():  # файл базы цел, не затираем
        return
    data = (await bot.download(doc.file_id)).read()
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, BACKUP_NAME)
        with open(path, "wb") as f:
            f.write(data)
        source = sqlite3.connect(path)
        source.backup(db)
        source.close()
    backup_state["dump"] = "\n".join(db.iterdump())
    logging.info("База восстановлена из копии")


async def save_backup():
    """Отправляет копию, только если данные изменились."""
    dump = "\n".join(db.iterdump())
    if db_is_empty() or dump == backup_state["dump"]:
        return
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, BACKUP_NAME)
        target = sqlite3.connect(path)
        db.backup(target)
        target.close()
        with open(path, "rb") as f:
            file = BufferedInputFile(f.read(), BACKUP_NAME)
    caption = "💾 Копия базы бота. Не удаляйте и не открепляйте это сообщение."
    try:
        if not backup_state["message"]:
            raise ValueError("копии ещё нет")
        await bot.edit_message_media(
            InputMediaDocument(media=file, caption=caption),
            chat_id=ADMIN_ID, message_id=backup_state["message"])
    except Exception:
        sent = await bot.send_document(ADMIN_ID, file, caption=caption,
                                       disable_notification=True)
        await bot.pin_chat_message(ADMIN_ID, sent.message_id,
                                   disable_notification=True)
        backup_state["message"] = sent.message_id
    backup_state["dump"] = dump


async def backup_loop():
    while True:
        await asyncio.sleep(30)
        try:
            await save_backup()
        except Exception:
            logging.exception("Копия базы не сохранена")


async def main():
    global bot
    logging.basicConfig(level=logging.INFO)
    if not TOKEN:
        raise SystemExit("Укажите токен в переменной BOT_TOKEN")
    await start_web()
    load_domains()
    bot = Bot(TOKEN)
    await setup_commands(bot)
    task = None
    if ADMIN_ID:
        try:
            await restore_backup()
            task = asyncio.create_task(backup_loop())
        except Exception:  # не затираем старую копию пустой базой
            logging.exception("Копия недоступна. Напишите боту /start и перезапустите")
    try:
        await dp.start_polling(bot, close_bot_session=False,
                               allowed_updates=dp.resolve_used_update_types())
    finally:
        if task:
            task.cancel()
            await save_backup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
