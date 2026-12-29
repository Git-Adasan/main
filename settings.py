"""Меню в личке: добавить бота, вкл/выкл функции, свои запрещённые слова."""
import html
import os
import re
import sqlite3

from aiogram import Bot, F, Router
from aiogram.filters import IS_MEMBER, IS_NOT_MEMBER, ChatMemberUpdatedFilter, Command
from aiogram.types import (BotCommand, BotCommandScopeAllChatAdministrators,
                           BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats,
                           CallbackQuery, ChatMemberUpdated, KeyboardButton,
                           MenuButtonCommands, Message, ReplyKeyboardMarkup)
from aiogram.types import InlineKeyboardButton as Btn
from aiogram.types import InlineKeyboardMarkup as Kb
from dotenv import load_dotenv

load_dotenv()
router = Router()
# можно писать с @ или ссылкой: всё лишнее отрежется
SUPPORT = (os.getenv("SUPPORT_USERNAME", "").strip().rstrip("/")
           .split("/")[-1].lstrip("@") or "Tg_Adasan")
db = sqlite3.connect(os.getenv("DB_PATH", "warns.db"))
db.executescript("""
CREATE TABLE IF NOT EXISTS chats(chat INTEGER PRIMARY KEY, title TEXT, type TEXT, owner INTEGER);
CREATE TABLE IF NOT EXISTS off(chat INTEGER, feature TEXT, PRIMARY KEY(chat, feature));
CREATE TABLE IF NOT EXISTS words(chat INTEGER, word TEXT, UNIQUE(chat, word));
""")

# раздел: (название, {функция: (кнопка, пояснение)})
GROUPS = {
    "guard": ("🛡 Защита", {
        "porn": ("Порно и казино", "слова и сайты, бан навсегда"),
        "media": ("Фото и видео 18+", "обнажённое тело, бан навсегда"),
        "bots": ("Чужие боты", "бан ботов, добавленных не админом"),
        "stickers": ("Стикеры 18+", "подозрительные и запрещённые наборы"),
    }),
    "chat": ("💬 Сообщения", {
        "links": ("Ссылки", "удаляет чужие ссылки"),
        "mat": ("Мат", "русский и казахский"),
        "ads": ("Реклама", "«заработок, пиши в лс»"),
        "repeat": ("Повторы", "один текст 3 раза за час"),
        "flood": ("Флуд", "много сообщений подряд"),
    }),
    "other": ("👋 Оформление", {
        "welcome": ("Приветствие", "правила для новичков"),
        "service": ("Чистый чат", "убирает «вошёл» и «покинул»"),
    }),
}
waiting: dict[int, int] = {}  # человек -> группа, для которой он вводит слова


def enabled(chat: int, feature: str) -> bool:
    return db.execute("SELECT 1 FROM off WHERE chat=? AND feature=?",
                      (chat, feature)).fetchone() is None


def register(chat, user_id: int):
    """Запоминает группу. Первый добавивший получает журнал и жалобы."""
    db.execute("INSERT INTO chats VALUES(?,?,?,?) ON CONFLICT(chat) "
               "DO UPDATE SET title=excluded.title", (chat.id, chat.title, chat.type, user_id))
    db.commit()


def owner_of(chat: int) -> int:
    row = db.execute("SELECT owner FROM chats WHERE chat=?", (chat,)).fetchone()
    return row[0] if row else 0


def clean(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def has_custom_word(chat: int, text: str) -> bool:
    """Слово целиком; со звёздочкой на конце — все слова с таким началом."""
    t = clean(text)
    for (word,) in db.execute("SELECT word FROM words WHERE chat=?", (chat,)):
        tail = r"\w*" if word.endswith("*") else ""
        if re.search(rf"(?<!\w){re.escape(word.rstrip('*'))}{tail}(?!\w)", t):
            return True
    return False


async def can_manage(bot: Bot, chat: int, user: int) -> bool:
    try:
        member = await bot.get_chat_member(chat, user)
    except Exception:  # бота удалили из группы
        return False
    return member.status in ("administrator", "creator")


HOME = ("👋 <b>Бот-модератор</b>\n\n"
        "Защищаю группу от спама, мата, порно и казино.\n\n"
        "1️⃣ Добавьте меня в группу\n2️⃣ Откройте «Мои группы»\n3️⃣ Настройте под себя")
HELP = ("❓ <b>Команды в группе</b> (ответом на сообщение)\n\n"
        "/ban — забанить\n/mute 2 — мут на 2 часа\n/unmute — снять мут\n"
        "/warn — предупреждение\n/badsticker — запретить набор стикеров\n"
        "/report — жалоба админу (для всех)\n\n"
        "<b>Без ответа</b>\n/settings — настройки\n/unblack ID — разбанить")


# маленькая клавиатура: одна строка, сворачивается после нажатия
KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="⚙️ Меню"), KeyboardButton(text="❓ Помощь")]],
    resize_keyboard=True, one_time_keyboard=True)


async def setup_commands(bot: Bot):
    """Кнопка «Меню» слева от поля ввода со списком команд."""
    def cmds(*pairs):
        return [BotCommand(command=c, description=d) for c, d in pairs]

    report = ("report", "Пожаловаться (ответом на сообщение)")
    await bot.set_my_commands(cmds(("menu", "Главное меню"), ("help", "Помощь")),
                              scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands(cmds(report), scope=BotCommandScopeAllGroupChats())
    await bot.set_my_commands(
        cmds(("settings", "Настройки группы"), ("ban", "Забанить"), ("mute", "Мут"),
             ("unmute", "Снять мут"), ("warn", "Предупреждение"),
             ("badsticker", "Запретить набор стикеров"), report),
        scope=BotCommandScopeAllChatAdministrators())
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())


def back(data: str) -> list:
    return [Btn(text="⬅️ Назад", callback_data=data)]


async def main_menu(bot: Bot) -> Kb:
    link = f"https://t.me/{(await bot.me()).username}"
    return Kb(inline_keyboard=[
        [Btn(text="➕ Добавить в группу",
             url=f"{link}?startgroup=true&admin=delete_messages+restrict_members",
             style="primary")],
        [Btn(text="📢 Добавить в канал",
             url=f"{link}?startchannel=true&admin=delete_messages+restrict_members")],
        [Btn(text="⚙️ Мои группы и каналы", callback_data="s:list")],
        [Btn(text="❓ Помощь", callback_data="s:help"),
         Btn(text="🆘 Техподдержка", url=f"https://t.me/{SUPPORT}")],
    ])


def chat_menu(chat: int) -> Kb:
    rows = []
    for key, (name, features) in GROUPS.items():
        on = sum(enabled(chat, f) for f in features)
        rows.append([Btn(text=f"{name}  •  {on}/{len(features)}",
                         callback_data=f"s:g:{chat}:{key}")])
    count = db.execute("SELECT COUNT(*) FROM words WHERE chat=?", (chat,)).fetchone()[0]
    rows.append([Btn(text=f"🚫 Мои слова  •  {count}", callback_data=f"s:w:{chat}")])
    rows.append(back("s:list"))
    return Kb(inline_keyboard=rows)


def group_view(chat: int, key: str) -> tuple[str, Kb]:
    name, features = GROUPS[key]
    text, rows = f"<b>{name}</b>\n\n", []
    for f, (title, about) in features.items():
        on = enabled(chat, f)
        text += f"• <b>{title}</b> — {about}\n"
        rows.append([Btn(text=f"{'✅' if on else '❌'} {title}",
                         style="success" if on else "danger",
                         callback_data=f"s:t:{chat}:{f}")])
    rows.append(back(f"s:c:{chat}"))
    return text + "\nНажмите кнопку, чтобы включить или выключить.", Kb(inline_keyboard=rows)


def words_menu(chat: int) -> Kb:
    rows = [[Btn(text=f"🗑 {w}", callback_data=f"s:d:{chat}:{i}")] for i, w in db.execute(
        "SELECT rowid, word FROM words WHERE chat=? ORDER BY rowid DESC LIMIT 50", (chat,))]
    rows.insert(0, [Btn(text="➕ Добавить слова", style="primary",
                        callback_data=f"s:a:{chat}")])
    rows.append(back(f"s:c:{chat}"))
    return Kb(inline_keyboard=rows)


@router.my_chat_member(ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
async def bot_added(event: ChatMemberUpdated, bot: Bot):
    if event.chat.type == "private":
        return
    # обычный участник не должен получать управление
    if event.chat.type != "channel" and not await can_manage(
            bot, event.chat.id, event.from_user.id):
        return
    db.execute("DELETE FROM chats WHERE chat=?", (event.chat.id,))
    register(event.chat, event.from_user.id)
    try:
        await bot.send_message(event.from_user.id, f"Бот добавлен: {event.chat.title}",
                               reply_markup=await main_menu(bot))
    except Exception:
        pass  # человек ещё не нажимал /start


@router.message(Command("help"), F.chat.type == "private")
@router.message(F.chat.type == "private", F.text == "❓ Помощь")
async def help_message(m: Message):
    waiting.pop(m.from_user.id, None)
    await m.answer(HELP, parse_mode="HTML",
                   reply_markup=Kb(inline_keyboard=[back("s:home")]))


@router.message(F.chat.type == "private", F.text == "⚙️ Меню")
@router.message(Command("start", "menu"), F.chat.type == "private")
async def start(m: Message, bot: Bot):
    waiting.pop(m.from_user.id, None)
    if (m.text or "").startswith("/start"):
        await m.answer("Кнопки рядом с полем ввода 👇", reply_markup=KEYBOARD)
    await m.answer(f"{HOME}\n\nВаш ID: <code>{m.from_user.id}</code>",
                   parse_mode="HTML", reply_markup=await main_menu(bot))


@router.message(F.chat.type == "private", F.text)
async def receive_words(m: Message, bot: Bot):
    chat = waiting.pop(m.from_user.id, None)
    if not chat or m.text.startswith("/") or not await can_manage(bot, chat, m.from_user.id):
        return await m.answer("Откройте меню: /menu")
    words = [clean(w) for w in re.split(r"[,\n]", m.text)]
    words = [w for w in words if 2 <= len(w.rstrip("*")) <= 40][:50]
    db.executemany("INSERT OR IGNORE INTO words VALUES(?,?)", [(chat, w) for w in words])
    db.commit()
    await m.answer(f"Добавлено слов: {len(words)}", reply_markup=chat_menu(chat))


@router.callback_query(F.data.startswith("s:"))
async def buttons(c: CallbackQuery, bot: Bot):
    user = c.from_user.id
    _, action, *args = c.data.split(":")
    waiting.pop(user, None)
    if action == "home":
        text, markup = HOME, await main_menu(bot)
    elif action == "help":
        text, markup = HELP, Kb(inline_keyboard=[back("s:home")])
    elif action == "list":
        rows = []
        for chat, title, kind in db.execute("SELECT chat, title, type FROM chats").fetchall():
            if await can_manage(bot, chat, user):
                icon = "📢" if kind == "channel" else "👥"
                rows.append([Btn(text=f"{icon} {title}", callback_data=f"s:c:{chat}")])
        text = ("<b>Мои группы и каналы</b>\nВыберите из списка:" if rows else
                "Пока пусто. Добавьте бота или напишите /settings в своей группе.")
        rows.append(back("s:home"))
        markup = Kb(inline_keyboard=rows)
    else:
        chat = int(args[0])
        if not await can_manage(bot, chat, user):
            return await c.answer("Вы не админ этой группы", show_alert=True)
        row = db.execute("SELECT title, type FROM chats WHERE chat=?", (chat,)).fetchone()
        title, kind = row or ("Группа", "supergroup")
        title = html.escape(title)
        if kind == "channel":
            text = ("В канале пишут только админы, поэтому фильтры не нужны. "
                    "Добавьте бота в группу обсуждений канала.")
            markup = Kb(inline_keyboard=[back("s:list")])
        elif action == "g":
            text, markup = group_view(chat, args[1])
        elif action == "t":
            if enabled(chat, args[1]):
                db.execute("INSERT INTO off VALUES(?,?)", (chat, args[1]))
            else:
                db.execute("DELETE FROM off WHERE chat=? AND feature=?", (chat, args[1]))
            key = next(k for k, (_, f) in GROUPS.items() if args[1] in f)
            text, markup = group_view(chat, key)
        elif action == "a":
            waiting[user] = chat
            text = ("✍️ <b>Пришлите слова через запятую</b>\n\n"
                    "Например: <code>мал, боқсын</code>\n\n"
                    "Слово ищется целиком. Со звёздочкой (<code>боқ*</code>) — "
                    "все слова с таким началом.")
            markup = Kb(inline_keyboard=[back(f"s:w:{chat}")])
        elif action in ("w", "d"):
            if action == "d":
                db.execute("DELETE FROM words WHERE chat=? AND rowid=?", (chat, int(args[1])))
            text = "🚫 <b>Мои слова</b>\nНажмите на слово, чтобы удалить его."
            markup = words_menu(chat)
        else:
            text = f"⚙️ <b>{title}</b>\n\nВыберите раздел:"
            markup = chat_menu(chat)
        db.commit()
    await c.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await c.answer()
