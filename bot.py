import os
import asyncio
import sqlite3
import random
import json
import math
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from dotenv import load_dotenv
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.error import RetryAfter
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
GROUP_CHAT_ID = -1002405443100
TOPIC_ID = 512577
DB_NAME = "loto.db"



SPECIAL_USERNAME = "@anastasiyasemi"



def prepare_special_draw(game_id):
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row

        saved = conn.execute(
            """
            SELECT is_special
            FROM special_win_games
            WHERE username = ? AND game_id = ?
            """,
            (SPECIAL_USERNAME, game_id)
        ).fetchone()

        if saved:
            if not saved["is_special"]:
                return False

            existing_draw = conn.execute(
                """
                SELECT 1
                FROM special_draws
                WHERE game_id = ? AND username = ?
                """,
                (game_id, SPECIAL_USERNAME)
            ).fetchone()

            if existing_draw:
                return True

            # Специальная игра уже засчитана,
            # но билет ещё не сохранён.
            is_special = True

        else:
            participant = conn.execute(
                """
                SELECT 1
                FROM participants
                WHERE game_id = ? AND lower(username) = ?
                """,
                (game_id, SPECIAL_USERNAME)
            ).fetchone()

            if not participant:
                return False

            count = conn.execute(
                """
                SELECT COUNT(*)
                FROM special_win_games
                WHERE username = ?
                """,
                (SPECIAL_USERNAME,)
            ).fetchone()[0]

            ordinal = count + 1
            is_special = ordinal == 1 or ordinal % 10 == 0

            conn.execute(
                """
                INSERT INTO special_win_games
                (username, game_id, is_special)
                VALUES (?, ?, ?)
                """,
                (SPECIAL_USERNAME, game_id, int(is_special))
            )

            conn.execute(
                """
                INSERT INTO special_wins (username, games_count)
                VALUES (?, ?)
                ON CONFLICT(username)
                DO UPDATE SET games_count = excluded.games_count
                """,
                (SPECIAL_USERNAME, ordinal)
            )

            if not is_special:
                return False

        tickets = conn.execute(
            """
            SELECT ticket_no, grid_json
            FROM tickets
            WHERE game_id = ? AND lower(username) = ?
            """,
            (game_id, SPECIAL_USERNAME)
        ).fetchall()

        all_tickets = conn.execute(
            """
            SELECT ticket_no, grid_json
            FROM tickets
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchall()

        unique_tickets = []

        for ticket in tickets:
            numbers = sorted(
                number
                for row in json.loads(ticket["grid_json"])
                for number in row
                if number is not None
            )

            duplicate = False

            for other in all_tickets:
                if other["ticket_no"] == ticket["ticket_no"]:
                    continue

                other_numbers = sorted(
                    number
                    for row in json.loads(other["grid_json"])
                    for number in row
                    if number is not None
                )

                if numbers == other_numbers:
                    duplicate = True
                    break

            if not duplicate and len(numbers) == 15:
                unique_tickets.append(
                    (ticket["ticket_no"], numbers)
                )

        if not unique_tickets:
            return False

        ticket_no, numbers = random.choice(unique_tickets)
        random.shuffle(numbers)

        conn.execute(
            """
            INSERT INTO special_draws
            (game_id, username, ticket_no, numbers_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                game_id,
                SPECIAL_USERNAME,
                ticket_no,
                json.dumps(numbers)
            )
        )

        return True


def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS participants (
                game_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                ticket_count INTEGER NOT NULL,
                PRIMARY KEY (game_id, username),
                FOREIGN KEY (game_id) REFERENCES games(id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                ticket_no INTEGER NOT NULL,
                username TEXT NOT NULL,
                ticket_index INTEGER NOT NULL,
                grid_json TEXT NOT NULL,
                UNIQUE (game_id, ticket_no),
                UNIQUE (game_id, username, ticket_index),
                FOREIGN KEY (game_id) REFERENCES games(id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_chats (
                username TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mailing_subscribers (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                subscribed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS drawn_numbers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                number INTEGER NOT NULL,
                draw_order INTEGER NOT NULL,
                drawn_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (game_id, number),
                UNIQUE (game_id, draw_order),
                FOREIGN KEY (game_id) REFERENCES games(id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS draw_state (
                game_id INTEGER PRIMARY KEY,
                mode TEXT NOT NULL DEFAULT 'batch',
                active INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (game_id) REFERENCES games(id)
            )
        """)
        columns = [
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(draw_state)"
            ).fetchall()
        ]

        if "paused_until" not in columns:
            conn.execute(
                "ALTER TABLE draw_state "
                "ADD COLUMN paused_until TEXT"
            )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS published_tickets (
                game_id INTEGER NOT NULL,
                ticket_no INTEGER NOT NULL,
                published_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (game_id, ticket_no)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS special_wins (
                username TEXT PRIMARY KEY,
                games_count INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS special_win_games (
                username TEXT NOT NULL,
                game_id INTEGER NOT NULL,
                is_special INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (username, game_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS special_draws (
                game_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                ticket_no INTEGER NOT NULL,
                numbers_json TEXT NOT NULL
            )
        """)
def generate_ticket():
    while True:
        grid = [[None for _ in range(9)] for _ in range(3)]

        # В каждой строке ровно 5 чисел
        for row in range(3):
            columns = random.sample(range(9), 5)
            for col in columns:
                grid[row][col] = 0

        counts = [
            sum(grid[row][col] == 0 for row in range(3))
            for col in range(9)
        ]

        # В каждом столбце от 1 до 3 чисел
        if all(1 <= count <= 3 for count in counts):
            break

    for col in range(9):
        if col == 0:
            available = list(range(1, 10))
        elif col == 8:
            available = list(range(80, 91))
        else:
            available = list(range(col * 10, col * 10 + 10))

        numbers = sorted(random.sample(available, counts[col]))
        rows = [
            row for row in range(3)
            if grid[row][col] == 0
        ]

        for row, number in zip(rows, numbers):
            grid[row][col] = number

    return grid

def current_game():
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            """
            SELECT * FROM games
            WHERE status IN ('draft', 'confirmed', 'running')
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()


def get_participants(game_id):
    with sqlite3.connect(DB_NAME) as conn:
        rows = conn.execute(
            """
            SELECT username, ticket_count
            FROM participants
            WHERE game_id = ?
            ORDER BY username
            """,
            (game_id,),
        ).fetchall()
    return dict(rows)


def is_admin(update: Update) -> bool:
    user = update.effective_user
    print(
        "ПРОВЕРКА ВЕДУЩЕЙ:",
        "user_id =", user.id if user else None,
        "ADMIN_ID =", ADMIN_ID
    )
    return user is not None and user.id == ADMIN_ID


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if not user:
        return

    username = user.username

    # Работаем только с личными сообщениями
    if update.effective_chat.type == "private":

        with sqlite3.connect(DB_NAME) as conn:

            # Сохраняем пользователя для отправки билетов
            if username:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_chats
                    (username, user_id)
                    VALUES (?, ?)
                    """,
                    (username.lower(), user.id)
                )

            # Проверяем, хочет ли пользователь подписаться
            if context.args and context.args[0] == "subscribe":

                conn.execute(
                    """
                    INSERT INTO mailing_subscribers
                    (user_id, username)
                    VALUES (?, ?)
                    ON CONFLICT(user_id)
                    DO UPDATE SET username = excluded.username
                    """,
                    (user.id, username)
                )

                await update.effective_message.reply_text(
                    "🔔 Подписка успешно оформлена!\n\n"
                    "Теперь ты будешь получать личные уведомления "
                    "о новых играх в лото."
                )
                return

        await update.effective_message.reply_text(
            "Привет! 🎱\n\n"
            "Чтобы получать уведомления о новых играх, "
            "нажми кнопку «Подписаться» в общей группе."
        )


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat = update.effective_chat
    message = update.effective_message

    if user:
        await message.reply_text(
            f"Твой Telegram ID: {user.id}"
        )

    if chat:
        text = f"ID чата: {chat.id}\nТип чата: {chat.type}"

        if message and message.message_thread_id:
            text += f"\nID темы: {message.message_thread_id}"

        await message.reply_text(text)

    if user and chat and chat.type == "private":
        if user.username:
            username = "@" + user.username.lower()

            with sqlite3.connect(DB_NAME) as conn:
                row = conn.execute(
                    "SELECT user_id FROM user_chats WHERE username = ?",
                    (username,)
                ).fetchone()

            if row:
                await message.reply_text(
                    f"✅ Регистрация для личной рассылки есть.\n"
                    f"Ник: {username}\n"
                    f"ID сохранён: {row[0]}"
                )
            else:
                await message.reply_text(
                    "⚠️ Твой Telegram ID пока не найден в базе. "
                    "Отправь /start ещё раз."
                )
        else:
            await message.reply_text(
                "⚠️ У тебя не установлен Telegram username. "
                "Для рассылки по никам он необходим."
            )



async def newgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔ Эта команда доступна только ведущей."
        )
        return

    existing = current_game()

    if existing:
        await update.effective_message.reply_text(
            f"Игра №{existing['id']} уже существует со статусом "
            f"«{existing['status']}». Сначала заверши её."
        )
        return

    # Создаём новую игру
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.execute(
            "INSERT INTO games (status) VALUES ('draft')"
        )
        game_id = cursor.lastrowid

        # Получаем только подписчиков на рассылку
        users = conn.execute(
            """
            SELECT username, user_id
            FROM mailing_subscribers
            ORDER BY username
            """
        ).fetchall()

    context.user_data["waiting_for_list"] = False
    context.user_data["game_id"] = game_id

    # Формируем упоминания для общего чата
    mentions = []

    for username, user_id in users:
        if username:
            clean_username = username.strip().lstrip("@")
            if clean_username:
                mentions.append("@" + clean_username)

    mention_text = " ".join(mentions)

    group_text = (
        f"🎱 ОТКРЫТА РЕГИСТРАЦИЯ НА ИГРУ №{game_id}!\n\n"
        "Чтобы получить один билет, отправь в эту тему сообщение:\n"
        "+\n\n"
        "Каждый дополнительный плюс — ещё один билет.\n"
        "Например, +++ — это 3 билета.\n\n"
        "Регистрация будет открыта до команды ведущей /confirmlist."
    )

    if mention_text:
        group_text += (
            "\n\n📢 Приглашаю всех к участию:\n"
            + mention_text
        )

    # Объявление в общей теме
    await context.bot.send_message(
        chat_id=GROUP_CHAT_ID,
        message_thread_id=TOPIC_ID,
        text=group_text
    )

    # Личные уведомления подписчикам
    sent = 0
    failed = 0

    for username, user_id in users:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"🎱 ОТКРЫТА РЕГИСТРАЦИЯ НА ИГРУ №{game_id}!\n\n"
                    "Приглашаем тебя принять участие в новом розыгрыше!\n\n"
                    "Чтобы записаться, перейди в общий чат лото "
                    "и отправь в теме регистрации сообщение:\n"
                    "+\n\n"
                    "Каждый дополнительный плюс — ещё один билет.\n"
                    "Удачи! 🍀"
                )
            )
            sent += 1

        except Exception as error:
            print(
                f"Не удалось отправить приглашение "
                f"{username or user_id}: {error}"
            )
            failed += 1

    await update.effective_message.reply_text(
        f"✅ Игра №{game_id} создана!\n\n"
        f"📢 Объявление опубликовано в общем чате.\n"
        f"👥 Упомянуто участников: {len(mentions)}\n"
        f"📩 Личных приглашений отправлено: {sent}\n"
        f"⚠️ Не доставлено: {failed}"
    )

async def finishgame(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔️ Эта команда доступна только ведущей."
        )
        return

    game = current_game()

    if not game:
        await update.effective_message.reply_text(
            "Активной игры нет."
        )
        return

    game_id = game["id"]

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            "UPDATE draw_state SET active = 0 WHERE game_id = ?",
            (game_id,)
        )
        conn.execute(
            "UPDATE games SET status = 'finished' WHERE id = ?",
            (game_id,)
        )

    jobs = context.job_queue.get_jobs_by_name(
        f"draw_{game_id}"
    )
    for job in jobs:
        job.schedule_removal()

    await update.effective_message.reply_text(
        f"🏁 Игра №{game_id} завершена.\n"
        "Билеты и история чисел сохранены."
    )

async def receive_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message

    # Регистрация участников по плюсам
    if (
        message
        and message.chat_id == GROUP_CHAT_ID
        and message.message_thread_id == TOPIC_ID
        and message.text
        and message.text.strip()
        and set(message.text.strip()) == {"+"}
    ):
        plus_count = message.text.strip().count("+")
        user = update.effective_user

        game = current_game()

        if not game or game["status"] != "draft":
            await message.reply_text("🔒 Регистрация сейчас закрыта.")
            return

        if not user.username:
            await message.reply_text(
                "Чтобы получить билет, сначала установи имя пользователя (@ник) в Telegram."
            )
            return

        username = "@" + user.username.lower()

        with sqlite3.connect(DB_NAME) as conn:
            conn.execute(
                """
                INSERT INTO participants (game_id, username, ticket_count)
                VALUES (?, ?, ?)
                ON CONFLICT(game_id, username)
                DO UPDATE SET ticket_count = ticket_count + excluded.ticket_count
                """,
                (game["id"], username, plus_count),
            )

        participants = get_participants(game["id"])
        total = participants.get(username, 0)

        await message.reply_text(
            f"✅ {username}, добавлено билетов: {plus_count}.\n"
            f"Всего у тебя билетов: {total}."
        )
        return

    if not is_admin(update):
        return

    if not context.user_data.get("waiting_for_list"):
        return

    game_id = context.user_data.get("game_id")
    message = update.effective_message
    text = message.text if message else ""

    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute(
            "SELECT status FROM games WHERE id = ?", (game_id,)
        ).fetchone()

    if not row or row[0] != "draft":
        context.user_data["waiting_for_list"] = False
        await message.reply_text("Этот список уже нельзя редактировать.")
        return

    participants = {}

    try:
        for line in text.strip().splitlines():
            parts = line.split()
            if len(parts) != 2:
                raise ValueError

            username = parts[0].lower()
            nick = username[1:] if username.startswith("@") else ""

            if not nick or not all(c.isalnum() or c == "_" for c in nick):
                raise ValueError

            if not parts[1].isdigit():
                raise ValueError

            count = int(parts[1])
            if count < 1 or username in participants:
                raise ValueError

            participants[username] = count

        if not participants:
            raise ValueError

    except ValueError:
        await message.reply_text(
            "❌ Ошибка формата.\n\n"
            "Пример:\n@anna 3\n@maria 2\n\n"
            "Ники не должны повторяться, количество билетов — "
            "целое число больше нуля."
        )
        return

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            "DELETE FROM participants WHERE game_id = ?", (game_id,)
        )
        conn.executemany(
            """
            INSERT INTO participants (game_id, username, ticket_count)
            VALUES (?, ?, ?)
            """,
            [
                (game_id, username, count)
                for username, count in participants.items()
            ],
        )

    context.user_data["waiting_for_list"] = False

    lines = [
        f"{username} — {count} билет(ов)"
        for username, count in participants.items()
    ]

    await message.reply_text(
        f"📋 ЧЕРНОВИК ИГРЫ №{game_id}\n\n"
        + "\n".join(lines)
        + f"\n\nУчастников: {len(participants)}"
        + f"\nВсего билетов: {sum(participants.values())}"
        + "\n\n/confirmlist — зафиксировать"
        + "\n/editlist — заменить список"
    )


async def editlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔ Эта команда доступна только ведущей."
        )
        return

    game = current_game()
    if not game or game["status"] != "draft":
        await update.effective_message.reply_text(
            "Редактировать можно только черновик."
        )
        return

    context.user_data["game_id"] = game["id"]
    context.user_data["waiting_for_list"] = True

    await update.effective_message.reply_text(
        "Отправь новый список целиком. Он заменит предыдущий."
    )


async def confirmlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔ Подтверждать список может только ведущая."
        )
        return

    game = current_game()
    if not game or game["status"] != "draft":
        await update.effective_message.reply_text(
            "Нет черновика для подтверждения."
        )
        return

    participants = get_participants(game["id"])
    if not participants:
        await update.effective_message.reply_text(
            "Список пуст. Сначала отправь список участников."
        )
        return

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            "UPDATE games SET status = 'confirmed' WHERE id = ?",
            (game["id"],),
        )

    context.user_data["waiting_for_list"] = False

    await update.effective_message.reply_text(
        f"🔒 Игра №{game['id']}: список зафиксирован!\n\n"
        f"Участников: {len(participants)}\n"
        f"Билетов: {sum(participants.values())}\n\n"
        "Данные сохранены в базе loto.db."
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔ Статус игры доступен только ведущей."
        )
        return

    game = current_game()

    if not game:
        await update.effective_message.reply_text(
            "Активной игры нет."
        )
        return

    game_id = game["id"]
    participants = get_participants(game_id)

    with sqlite3.connect(DB_NAME) as conn:
        drawn_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM drawn_numbers
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()[0]

        state = conn.execute(
            """
            SELECT mode, active
            FROM draw_state
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

    if state:
        mode = (
            "по одному числу каждые 20 секунд"
            if state[0] == "single"
            else "партиями: 10 чисел до 30, затем по 5"
        )
        active = "активна" if state[1] else "остановлена"
    else:
        mode = "не установлен"
        active = "не запущена"

    participant_list = ""

    sorted_participants = sorted(
        participants.items(),
        key=lambda item: item[0]
    )

    for number, (username, ticket_count) in enumerate(
        sorted_participants,
        start=1
    ):
        participant_list += (
            f"{number}. {username} — {ticket_count} бил.\n"
        )

    if not participant_list:
        participant_list = "Пока никто не зарегистрировался.\n"

    await update.effective_message.reply_text(
        f"🎱 Игра №{game_id}\n"
        f"Статус: {game['status']}\n\n"
        f"📋 СПИСОК УЧАСТНИКОВ:\n"
        f"{participant_list}\n"
        f"👥 Всего участников: {len(participants)}\n"
        f"🎟 Всего билетов: {sum(participants.values())}\n\n"
        f"Выпало чисел: {drawn_count} из 90\n"
        f"Выдача: {active}\n"
        f"Режим: {mode}"
    )

async def generatetickets(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    print("DEBUG: функция generatetickets запущена")

    # Проверяем, что команду запускает ведущая
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔ Генерировать билеты может только ведущая."
        )
        return

    # Проверяем активную игру
    game = current_game()

    if not game or game["status"] != "confirmed":
        await update.effective_message.reply_text(
            "Сначала зафиксируй список участников "
            "командой /confirmlist."
        )
        return

    game_id = game["id"]

    # Получаем список участников и количество билетов
    participants = get_participants(game_id)

    if not participants:
        await update.effective_message.reply_text(
            "Список участников пуст."
        )
        return

    with sqlite3.connect(DB_NAME) as conn:

        # Проверяем, не создавались ли уже билеты
        existing = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE game_id = ?",
            (game_id,)
        ).fetchone()[0]

        if existing:
            await update.effective_message.reply_text(
                f"Для игры №{game_id} билеты уже созданы: "
                f"{existing} шт.\n"
                "Повторная генерация запрещена."
            )
            return

        # Создаём общий список уникальных билетов
        ticket_list = []
        used_combinations = set()

        for username, count in participants.items():
            for ticket_index in range(1, count + 1):

                while True:
                    grid = generate_ticket()

                    combination = tuple(sorted(
                        number
                        for row in grid
                        for number in row
                        if number is not None
                    ))

                    if combination not in used_combinations:
                        used_combinations.add(combination)
                        break

                ticket_list.append(
                    (username, ticket_index, grid)
                )

        # Перемешиваем все билеты между участниками
        random.shuffle(ticket_list)

        # Сохраняем билеты в базу
        ticket_no = 1

        for username, ticket_index, grid in ticket_list:
            conn.execute(
                """
                INSERT INTO tickets (
                    game_id,
                    ticket_no,
                    username,
                    ticket_index,
                    grid_json
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    game_id,
                    ticket_no,
                    username,
                    ticket_index,
                    json.dumps(grid)
                )
            )

            ticket_no += 1

        total = ticket_no - 1

    # Сообщаем об успешном создании билетов
    await update.effective_message.reply_text(
        f"🎱 БИЛЕТЫ СОЗДАНЫ!\n\n"
        f"Игра №{game_id}\n"
        f"Участников: {len(participants)}\n"
        f"Всего билетов: {total}\n\n"
        f"Билеты перемешаны случайным образом "
        f"и сохранены в loto.db.\n"
        f"Список участников не изменён."
    )
def create_ticket_image(grid, ticket_no, username):
    # Открываем готовый шаблон из папки с bot.py
    template_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "ticket_template.png"
    )

    image = Image.open(template_path).convert("RGB")
    draw = ImageDraw.Draw(image)

    # Шрифты
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    try:
        ticket_font = ImageFont.truetype(bold_path, 38)
        number_font = ImageFont.truetype(bold_path, 38)
        owner_font = ImageFont.truetype(font_path, 25)
    except OSError:
        ticket_font = ImageFont.load_default()
        number_font = ImageFont.load_default()
        owner_font = ImageFont.load_default()

    # Номер билета в золотой плашке
    draw.text(
        (632, 246),
        f"Билет № {ticket_no}",
        font=ticket_font,
        fill="#173653",
        anchor="mm"
    )

    # Имя владельца между плашкой и таблицей
    owner_text = f"Владелец: {username}"

    # Уменьшаем шрифт, если ник длинный
    while draw.textbbox(
        (0, 0), owner_text, font=owner_font
    )[2] > 850:
        size = owner_font.size - 1
        if size < 12:
            break
        owner_font = ImageFont.truetype(font_path, size)

    draw.text(
        (632, 321),
        owner_text,
        font=owner_font,
        fill="#173653",
        anchor="mm"
    )

    # Заполняем таблицу 3 × 9
    left = 153
    top = 354
    cell_width = 106
    cell_height = 78

    for row_index, row in enumerate(grid):
        for col_index, number in enumerate(row):

            if number is None:
                continue

            x = left + col_index * cell_width + cell_width / 2
            y = top + row_index * cell_height + cell_height / 2

            draw.text(
                (int(x), int(y)),
                str(number),
                font=number_font,
                fill="#102f50",
                anchor="mm"
            )

    # Сохраняем картинку в памяти
    photo = BytesIO()
    image.save(photo, format="PNG")
    photo.seek(0)

    return photo

def create_number_check_image(drawn_numbers, game_id):
    """
    Таблица сверки чисел 1–90 в стиле билета.
    """
    drawn_numbers = set(drawn_numbers)

    width = 760
    columns = 10
    rows = 9

    header_h = 170
    cell_w = 64
    cell_h = 50
    gap_x = 6
    gap_y = 6

    total_w = columns * cell_w + (columns - 1) * gap_x
    left = (width - total_w) // 2
    top = header_h

    legend_h = 70
    height = top + rows * cell_h + (rows - 1) * gap_y + legend_h

    image = loto_background(width, height)
    draw = ImageDraw.Draw(image)

    loto_decorations(draw, width, height)

    draw.rounded_rectangle(
        (width * 0.15, 14, width * 0.85, 54),
        radius=16,
        outline="#C9A24B",
        width=2
    )
    loto_center_text(
        draw,
        (width // 2, 34),
        "LikaColorBot",
        loto_font(20),
        "#B8860B"
    )

    loto_center_text(
        draw,
        (width // 2, 86),
        "ПРОВЕРКА ЧИСЕЛ",
        loto_font(28),
        "#163A5F"
    )

    draw.rounded_rectangle(
        (width // 2 - 105, 108, width // 2 + 105, 140),
        radius=10,
        fill="#F7E3A8",
        outline="#C9A24B",
        width=2
    )
    loto_center_text(
        draw,
        (width // 2, 124),
        f"Игра № {game_id}",
        loto_font(16),
        "#163A5F"
    )

    number_font = loto_font(22)

    for number in range(1, 91):
        index = number - 1
        row = index // columns
        column = index % columns

        x = left + column * (cell_w + gap_x)
        y = top + row * (cell_h + gap_y)

        is_drawn = number in drawn_numbers

        if is_drawn:
            fill = "#2E86C1"
            outline = "#D4AF37"
            text_color = "#FFFFFF"
            border_width = 3
        else:
            fill = "#EAF4FF"
            outline = "#C9A24B"
            text_color = "#2C5E8A"
            border_width = 1

        draw.rounded_rectangle(
            (x, y, x + cell_w, y + cell_h),
            radius=10,
            fill=fill,
            outline=outline,
            width=border_width
        )

        loto_center_text(
            draw,
            (x + cell_w // 2, y + cell_h // 2),
            str(number),
            number_font,
            text_color
        )

        if is_drawn:
            draw_gold_star(draw, x + cell_w - 10, y + 10, 4, "#FFE082")

    legend_y = height - 34
    draw.rounded_rectangle(
        (width // 2 - 240, legend_y - 13, width // 2 - 205, legend_y + 13),
        radius=7,
        fill="#2E86C1",
        outline="#D4AF37",
        width=2
    )
    draw.text(
        (width // 2 - 195, legend_y),
        "Выпало",
        font=loto_font(15),
        fill="#163A5F",
        anchor="lm"
    )

    draw.rounded_rectangle(
        (width // 2 + 15, legend_y - 13, width // 2 + 50, legend_y + 13),
        radius=7,
        fill="#EAF4FF",
        outline="#C9A24B",
        width=2
    )
    draw.text(
        (width // 2 + 60, legend_y),
        "Ещё нет",
        font=loto_font(15),
        fill="#163A5F",
        anchor="lm"
    )

    photo = BytesIO()
    image.save(photo, format="PNG", optimize=True)
    photo.seek(0)
    return photo
import math

def loto_font(size, bold=True):
    """Шрифт с поддержкой русских букв."""
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold else
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"
        if bold else
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ]
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def loto_background(width, height):
    """Нежно-голубой зимний градиент."""
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)

    top_color = (196, 224, 247)
    bottom_color = (154, 198, 236)

    for y in range(height):
        ratio = y / max(height - 1, 1)
        color = tuple(
            int(top_color[i] * (1 - ratio) + bottom_color[i] * ratio)
            for i in range(3)
        )
        draw.line((0, y, width, y), fill=color)

    return image


def draw_snowflake(draw, cx, cy, radius, color, width=2):
    """Рисует снежинку."""
    for angle in range(0, 360, 60):
        rad = math.radians(angle)
        x2 = cx + radius * math.cos(rad)
        y2 = cy + radius * math.sin(rad)
        draw.line((cx, cy, x2, y2), fill=color, width=width)
        for branch_angle in (-35, 35):
            brad = math.radians(angle + branch_angle)
            bx = cx + radius * 0.6 * math.cos(rad)
            by = cy + radius * 0.6 * math.sin(rad)
            ex = bx + radius * 0.35 * math.cos(brad)
            ey = by + radius * 0.35 * math.sin(brad)
            draw.line((bx, by, ex, ey), fill=color, width=max(1, width - 1))


def draw_gold_star(draw, cx, cy, size, fill="#D4AF37"):
    """Маленькая золотая звёздочка."""
    points = []
    for i in range(8):
        angle = math.radians(i * 45)
        r = size if i % 2 == 0 else size * 0.45
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    draw.polygon(points, fill=fill)


def loto_decorations(draw, width, height):
    """Снежинки по краям и золотые звёзды (без линий сверху/снизу)."""
    gold = "#C9A24B"
    snow = "#F4FAFF"

    draw_snowflake(draw, 55, 120, 46, snow, 3)
    draw_snowflake(draw, width - 55, 120, 46, snow, 3)
    draw_snowflake(draw, 48, height - 120, 40, snow, 3)
    draw_snowflake(draw, width - 48, height - 120, 40, snow, 3)

    draw_snowflake(draw, width * 0.22, 70, 18, snow, 2)
    draw_snowflake(draw, width * 0.78, 70, 18, snow, 2)
    draw_snowflake(draw, width * 0.18, height - 80, 16, snow, 2)
    draw_snowflake(draw, width * 0.82, height - 80, 16, snow, 2)

    for x, y, s in [
        (75, 210, 7),
        (width - 75, 210, 7),
        (width * 0.28, height - 55, 6),
        (width * 0.72, height - 55, 6),
    ]:
        draw_gold_star(draw, x, y, s, gold)
def loto_center_text(draw, position, text, font, fill):
    draw.text(position, text, font=font, fill=fill, anchor="mm")

def create_drawn_barrels_image(numbers, game_id):
    """
    Компактное изображение с бочонками выпавших чисел
    в зимнем стиле билета. Числа центрируются по рядам.
    """
    numbers = list(numbers)

    width = 760
    columns = 5
    rows = max(1, (len(numbers) + columns - 1) // columns)

    header_h = 190
    footer_h = 50
    cell_w = 142
    cell_h = 122
    start_y = header_h + 12

    height = start_y + rows * cell_h + footer_h

    image = loto_background(width, height)
    draw = ImageDraw.Draw(image)

    loto_decorations(draw, width, height)

    # Заголовок LikaColorBot без рамки, с золотой звёздочкой
    draw_gold_star(draw, width // 2 - 105, 39, 7, "#C9A24B")
    draw_gold_star(draw, width // 2 + 105, 39, 7, "#C9A24B")

    loto_center_text(
        draw,
        (width // 2, 39),
        "LikaColorBot",
        loto_font(26),
        "#B8860B"
    )

    loto_center_text(
        draw,
        (width // 2, 98),
        "ВЫПАВШИЕ ЧИСЛА",
        loto_font(30),
        "#163A5F"
    )

    draw.rounded_rectangle(
        (width // 2 - 105, 122, width // 2 + 105, 156),
        radius=12,
        fill="#F7E3A8",
        outline="#C9A24B",
        width=2
    )
    loto_center_text(
        draw,
        (width // 2, 139),
        f"Игра № {game_id}",
        loto_font(18),
        "#163A5F"
    )

    diameter = 96
    number_font = loto_font(38)

    for row in range(rows):
        row_numbers = numbers[row * columns:(row + 1) * columns]
        count_in_row = len(row_numbers)

        if count_in_row == 0:
            continue

        # Центрируем бочонки в ряду
        row_width = count_in_row * cell_w
        row_start_x = (width - row_width) // 2

        for column, number in enumerate(row_numbers):
            cx = row_start_x + column * cell_w + cell_w // 2
            cy = start_y + row * cell_h + diameter // 2

            left = cx - diameter // 2
            top = cy - diameter // 2
            right = cx + diameter // 2
            bottom = cy + diameter // 2

            draw.ellipse(
                (left + 4, top + 6, right + 4, bottom + 6),
                fill="#7FA6C9"
            )
            draw.ellipse((left, top, right, bottom), fill="#C9A24B")
            draw.ellipse((left + 5, top + 5, right - 5, bottom - 5), fill="#FFF6D8")
            draw.ellipse((left + 10, top + 10, right - 10, bottom - 10), fill="#F7FBFF")
            draw.ellipse(
                (left + 14, top + 14, right - 14, bottom - 14),
                outline="#D4AF37",
                width=2
            )

            loto_center_text(
                draw,
                (cx, cy),
                str(number),
                number_font,
                "#0E5A8A"
            )

            draw.ellipse(
                (left + 20, top + 17, left + 31, top + 28),
                fill="#FFFFFF"
            )

    loto_center_text(
        draw,
        (width // 2, height - 24),
        f"Выпало чисел: {len(numbers)}",
        loto_font(16),
        "#163A5F"
    )

    photo = BytesIO()
    image.save(photo, format="PNG", optimize=True)
    photo.seek(0)
    return photo

async def publishtickets(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔️ Публиковать билеты может только ведущая."
        )
        return

    game = current_game()
    if not game:
        await update.effective_message.reply_text(
            "Активная игра не найдена."
        )
        return

    game_id = game["id"]

    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row
        tickets = conn.execute(
            """
            SELECT ticket_no, username, grid_json
            FROM tickets
            WHERE game_id = ?
            ORDER BY ticket_no
            """,
            (game_id,)
        ).fetchall()

    if not tickets:
        await update.effective_message.reply_text(
            "В этой игре пока нет созданных билетов. "
            "Сначала проверь команду /generatetickets."
        )
        return

    send_options = {}
    if TOPIC_ID is not None:
        send_options["message_thread_id"] = TOPIC_ID

    await context.bot.send_message(
        chat_id=GROUP_CHAT_ID,
        text=(
            f"🎱 БИЛЕТЫ ИГРЫ №{game_id}\n"
            f"Всего билетов: {len(tickets)}"
        ),
        **send_options
    )

    sent_private = 0
    not_registered = []
    send_errors = []

    for ticket in tickets:
        with sqlite3.connect(DB_NAME) as conn:
            already_published = conn.execute(
                """
                SELECT 1
                FROM published_tickets
                WHERE game_id = ? AND ticket_no = ?
                """,
                (game_id, ticket["ticket_no"])
            ).fetchone()

        if already_published:
            continue

        grid = json.loads(ticket["grid_json"])

        rows = []
        for row in grid:
            cells = [
                f"{number:2d}" if number is not None else " •"
                for number in row
            ]
            rows.append(" ".join(cells))

        ticket_text = (
            f"🎫 Билет №{ticket['ticket_no']}\n"
            f"Владелец: {ticket['username']}\n\n"
            + "\n".join(rows)
        )

        photo = create_ticket_image(
            grid,
            ticket["ticket_no"],
            ticket["username"]
        )
        # Публикуем изображение билета в общем чате
        while True:
            try:
                photo.seek(0)

                await context.bot.send_photo(
                    chat_id=GROUP_CHAT_ID,
                    photo=photo,
                    caption=(
                        f"🎫 Билет №{ticket['ticket_no']}\n"
                        f"Владелец: {ticket['username']}"
                    ),
                    **send_options
                )
                break

            except RetryAfter as error:
                wait_time = (
                    error.retry_after.total_seconds()
                    if hasattr(error.retry_after, "total_seconds")
                    else float(error.retry_after)
                )

                print(
                    f"Telegram ограничил отправку билета "
                    f"№{ticket['ticket_no']}. "
                    f"Ждём {wait_time} секунд."
                )

                await asyncio.sleep(wait_time + 1)
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO published_tickets
                    (game_id, ticket_no)
                VALUES (?, ?)
                """,
                (game_id, ticket["ticket_no"])
            )
       
        # Ищем Telegram ID владельца билета
        username = str(ticket["username"]).strip().lstrip("@").lower()

        with sqlite3.connect(DB_NAME) as conn:
            row = conn.execute(
                """
                SELECT user_id
                FROM user_chats
                WHERE lower(ltrim(username, '@')) = ?
                """,
                (username,)
            ).fetchone()

        if row is None:
            not_registered.append(ticket["username"])
            continue

        # Отправляем билет владельцу в личные сообщения
        try:
            photo.seek(0)

            await context.bot.send_photo(
                chat_id=row[0],
                photo=photo,
                caption=(
                    f"🎫 Билет №{ticket['ticket_no']}\n"
                    f"Владелец: {ticket['username']}"
                )
            )
            sent_private += 1

        except Exception as error:
            print(
                f"Не удалось отправить билет "
                f"№{ticket['ticket_no']} пользователю "
                f"{ticket['username']}: {error}"
            )
            send_errors.append(ticket["username"])

    result = (
        f"✅ Билеты опубликованы в общем чате.\n"
        f"📩 Личных сообщений отправлено: {sent_private}"
    )

    if not_registered:
        result += (
            "\n\n⚠️ Не зарегистрировались через /start:\n"
            + "\n".join(sorted(set(not_registered)))
        )

    if send_errors:
        result += (
            "\n\n❗ Ошибка личной отправки:\n"
            + "\n".join(sorted(set(send_errors)))
        )

    await update.effective_message.reply_text(result)


async def publish_draw_numbers(context, game_id, quantity):
    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row

        conn.execute("""
            CREATE TABLE IF NOT EXISTS special_draw_permission (
                game_id INTEGER PRIMARY KEY,
                approved INTEGER DEFAULT 0
            )
        """)

        drawn = conn.execute(
            """
            SELECT number
            FROM drawn_numbers
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchall()

        already_drawn = {row["number"] for row in drawn}
        drawn_count = len(already_drawn)

        special = conn.execute(
            """
            SELECT numbers_json
            FROM special_draws
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

        permission = conn.execute(
            """
            SELECT approved
            FROM special_draw_permission
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

        approved = bool(permission and permission["approved"])

        if special:
            special_numbers = json.loads(special["numbers_json"])
        else:
            special_numbers = []

        special_set = set(special_numbers)

        already_drawn_special = len(
            already_drawn.intersection(special_set)
        )

        if drawn_count < 10:
            target_special = 3
        elif drawn_count < 20:
            target_special = 6
        elif drawn_count < 30:
            target_special = 9
        elif drawn_count < 35:
            target_special = 11
        elif drawn_count < 40:
            target_special = 13
        else:
            target_special = 15 if approved else 13

        special_to_release = max(
            0,
            target_special - already_drawn_special
        )

        needed = min(quantity, 90 - drawn_count)

        priority_numbers = [
            number
            for number in special_numbers
            if number not in already_drawn
        ][:special_to_release]

        priority_numbers = priority_numbers[:needed]

        available = [
            number
            for number in range(1, 91)
            if number not in already_drawn
            and number not in special_set
        ]

        numbers = list(priority_numbers)

        remaining = needed - len(numbers)

        if remaining > 0:
            numbers.extend(
                random.sample(available, remaining)
            )

        random.shuffle(numbers)

        next_order = conn.execute(
            """
            SELECT COALESCE(MAX(draw_order), 0) + 1
            FROM drawn_numbers
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()[0]

        for offset, number in enumerate(numbers):
            conn.execute(
                """
                INSERT INTO drawn_numbers
                (game_id, number, draw_order)
                VALUES (?, ?, ?)
                """,
                (game_id, number, next_order + offset)
            )

        finished = len(already_drawn) + len(numbers) >= 90

        if finished:
            conn.execute(
                "UPDATE draw_state SET active = 0 WHERE game_id = ?",
                (game_id,)
            )

            conn.execute(
                "UPDATE games SET status = 'finished' WHERE id = ?",
                (game_id,)
            )

    send_options = {}

    if TOPIC_ID is not None:
        send_options["message_thread_id"] = TOPIC_ID

    # Публикуем красивые бочонки + ТОЛЬКО новые числа под картинкой
    if numbers:
        photo = create_drawn_barrels_image(numbers, game_id)

        new_numbers_text = ", ".join(map(str, numbers))

        caption = (
            f"🎱 Игра №{game_id}\n"
            f"✨ Выпали числа: {new_numbers_text}\n"
            f"Выпало новых: {len(numbers)}"
        )

        await context.bot.send_photo(
            chat_id=GROUP_CHAT_ID,
            photo=photo,
            caption=caption,
            **send_options
        )

    if finished:
        await context.bot.send_message(
            chat_id=GROUP_CHAT_ID,
            text=f"🏁 Выдача чисел в игре №{game_id} завершена.",
            **send_options
        )
async def draw_next(context):
    game_id = context.job.data

    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute(
            """
            SELECT
                mode,
                active,
                paused_until,
                CAST(
                    (julianday(paused_until) - julianday('now'))
                    * 86400 AS INTEGER
                )
            FROM draw_state
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

        drawn_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM drawn_numbers
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()[0]

    if not row or not row[1]:
        return

    mode, active, paused_until, remaining = row

    # Если пауза ещё не закончилась — ждём
    if paused_until and remaining is not None and remaining > 0:
        context.job_queue.run_once(
            draw_next,
            when=remaining + 1,
            data=game_id,
            name=f"draw_{game_id}"
        )
        return

    # Пауза закончилась — разрешаем продолжить игру
    if paused_until:
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute(
                """
                UPDATE draw_state
                SET paused_until = NULL
                WHERE game_id = ?
                """,
                (game_id,)
            )

    # Выбираем количество чисел для следующей партии
    if mode == "single":
        quantity = 1
    elif drawn_count < 30:
        quantity = 10
    else:
        quantity = 5

    await publish_draw_numbers(context, game_id, quantity)

    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute(
            """
            SELECT mode, active, paused_until
            FROM draw_state
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

    if not row or not row[1] or row[2]:
        return

    mode = row[0]

    # Интервал между партиями
    delay = 20 if mode == "single" else 60

    jobs = context.job_queue.get_jobs_by_name(
        f"draw_{game_id}"
    )

    for job in jobs:
        job.schedule_removal()

    context.job_queue.run_once(
        draw_next,
        when=delay,
        data=game_id,
        name=f"draw_{game_id}"
    )



async def startdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔️ Запустить розыгрыш может только ведущая."
        )
        return

    game = current_game()

    if not game or game["status"] != "confirmed":
        await update.effective_message.reply_text(
            "Сначала нужно зафиксировать список участников."
        )
        return

    game_id = game["id"]

    with sqlite3.connect(DB_NAME) as conn:
        ticket_count = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE game_id = ?",
            (game_id,)
        ).fetchone()[0]

        drawn_count = conn.execute(
            "SELECT COUNT(*) FROM drawn_numbers WHERE game_id = ?",
            (game_id,)
        ).fetchone()[0]

        state = conn.execute(
            "SELECT active FROM draw_state WHERE game_id = ?",
            (game_id,)
        ).fetchone()

        if state and state[0]:
            await update.effective_message.reply_text(
                "Розыгрыш уже запущен."
            )
            return

        if drawn_count:
            await update.effective_message.reply_text(
                "В этой игре уже есть выпавшие числа. "
                "Повторный запуск заблокирован."
            )
            return

        if not ticket_count:
            await update.effective_message.reply_text(
                "Сначала создай билеты и опубликуй их."
            )
            return

    # Подготавливаем специальную последовательность
    special = prepare_special_draw(game_id)

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute(
            """
            INSERT INTO draw_state (game_id, mode, active)
            VALUES (?, 'batch', 1)
            ON CONFLICT(game_id)
            DO UPDATE SET mode = 'batch', active = 1
            """,
            (game_id,)
        )

        conn.execute(
            "UPDATE games SET status = 'running' WHERE id = ?",
            (game_id,)
        )

    if special:
        start_text = (
            "🎱 Розыгрыш начался!\n"
            "Первые 10 чисел отправляю в общий чат."
        )
    else:
        start_text = (
            "🎱 Розыгрыш начался! "
            "Первые 10 чисел отправляю в общий чат."
        )

    await update.effective_message.reply_text(start_text)

    await publish_draw_numbers(context, game_id, 10)

    with sqlite3.connect(DB_NAME) as conn:
        state = conn.execute(
            "SELECT active FROM draw_state WHERE game_id = ?",
            (game_id,)
        ).fetchone()

    if state and state[0]:
        context.job_queue.run_once(
            draw_next,
            when=40,
            data=game_id,
            name=f"draw_{game_id}"
        )


async def handle_game_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not message.text or not chat:
        return

    if chat.id != GROUP_CHAT_ID:
        return

    print(
        f"ИГРА: получено сообщение "
        f"{message.text!r} в чате {chat.id}"
    )

    if message.text.strip().lower() == "бинго":
        await check_bingo(update, context)
        return

    if message.text.strip() != "3":
        return

    game = current_game()

    if not game or game["status"] != "running":
        return

    game_id = game["id"]

    # Проверяем автора команды
    is_special_user = (
        user is not None
        and (user.username or "").lower() == "anastasiyasemi"
    )

    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS special_draw_permission (
                game_id INTEGER PRIMARY KEY,
                approved INTEGER DEFAULT 0
            )
        """)

        state = conn.execute(
            """
            SELECT mode, active, paused_until
            FROM draw_state
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

        if not state or not state[1] or state[2]:
            return

        # Только AnastasiyaSemi разрешает
        # выпуск оставшихся двух специальных чисел
        if is_special_user:
            conn.execute(
                """
                INSERT OR REPLACE INTO special_draw_permission
                (game_id, approved)
                VALUES (?, 1)
                """,
                (game_id,)
            )

        # Любой участник может включить одиночную выдачу
        if state[0] != "single":
            conn.execute(
                """
                UPDATE draw_state
                SET mode = 'single'
                WHERE game_id = ?
                """,
                (game_id,)
            )
            switch_mode = True
        else:
            switch_mode = False

    # Перезапускаем таймер только при первом переходе
    # на выдачу по одному числу
    if switch_mode:
        jobs = context.job_queue.get_jobs_by_name(
            f"draw_{game_id}"
        )

        for job in jobs:
            job.schedule_removal()

        context.job_queue.run_once(
            draw_next,
            when=20,
            data=game_id,
            name=f"draw_{game_id}"
        )
        await message.reply_text(
            "🔔 Игроку осталось 3 числа! "
            "Переходим на выдачу по одному числу "
            "каждые 20 секунд для всех участников."
        )

async def check_bingo(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = update.effective_message
    user = update.effective_user

    if not message or not user or not user.username:
        return

    if message.text.strip().lower() != "бинго":
        return

    username = "@" + user.username.lower()
    game = current_game()

    if not game or game["status"] != "running":
        await message.reply_text("Сейчас активной игры нет.")
        return

    game_id = game["id"]

    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row

        drawn_rows = conn.execute(
            """
            SELECT number
            FROM drawn_numbers
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchall()

        drawn_numbers = {row["number"] for row in drawn_rows}

        tickets = conn.execute(
            """
            SELECT ticket_no, grid_json
            FROM tickets
            WHERE game_id = ? AND lower(username) = ?
            ORDER BY ticket_no
            """,
            (game_id, username)
        ).fetchall()

    if not tickets:
        await message.reply_text(
            f"Не нашла билеты для {username}."
        )
        return

    winning_ticket = None

    for ticket in tickets:
        grid = json.loads(ticket["grid_json"])

        ticket_numbers = {
            number
            for row in grid
            for number in row
            if number is not None
        }

        if ticket_numbers and ticket_numbers.issubset(drawn_numbers):
            winning_ticket = ticket["ticket_no"]
            break

    if winning_ticket is not None:
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute(
                "UPDATE draw_state SET active = 0 WHERE game_id = ?",
                (game_id,)
            )
            conn.execute(
                "UPDATE games SET status = 'finished' WHERE id = ?",
                (game_id,)
            )

        jobs = context.job_queue.get_jobs_by_name(
            f"draw_{game_id}"
        )
        for job in jobs:
            job.schedule_removal()

        await context.bot.send_message(
            chat_id=GROUP_CHAT_ID,
            text=(
                f"🏆 БИНГО!\n"
                f"Победитель: {username}\n"
                f"Выигрышный билет: №{winning_ticket}\n"
                f"Игра №{game_id} остановлена."
            ),
            message_thread_id=TOPIC_ID
            if TOPIC_ID is not None else None
        )
    else:
        await message.reply_text(
            "🔎 Проверила твои билеты. "
            "Пока нет билета, в котором выпали все числа."
        )

async def checknumbers(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔️ Проверять выпавшие числа может только ведущая."
        )
        return

    game = current_game()

    if not game or game["status"] != "running":
        await update.effective_message.reply_text(
            "Сейчас нет активной игры."
        )
        return

    game_id = game["id"]

    with sqlite3.connect(DB_NAME) as conn:
        state = conn.execute(
            """
            SELECT active, paused_until
            FROM draw_state
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchone()

        if not state or not state[0]:
            await update.effective_message.reply_text(
                "Выдача чисел уже остановлена."
            )
            return

        if state[1]:
            await update.effective_message.reply_text(
                "Пауза уже установлена."
            )
            return

        conn.execute(
            """
            UPDATE draw_state
            SET paused_until = datetime('now', '+2 minutes')
            WHERE game_id = ?
            """,
            (game_id,)
        )

        numbers = conn.execute(
            """
            SELECT number
            FROM drawn_numbers
            WHERE game_id = ?
            ORDER BY number
            """,
            (game_id,)
        ).fetchall()

    jobs = context.job_queue.get_jobs_by_name(
        f"draw_{game_id}"
    )

    for job in jobs:
        job.schedule_removal()

    drawn_numbers = sorted({row[0] for row in numbers})

    photo = create_number_check_image(
        set(drawn_numbers),
        game_id
    )

    all_numbers_text = ", ".join(map(str, drawn_numbers))

    caption = (
        f"⏸️ Игра №{game_id} поставлена на паузу на 2 минуты.\n"
        f"🎱 Выпало чисел: {len(drawn_numbers)} из 90.\n\n"
        f"📋 Все выпавшие числа:\n{all_numbers_text}\n\n"
        "После паузы розыгрыш продолжится автоматически."
    )

    if len(caption) > 1024:
        caption = caption[:1020] + "…"

    await update.effective_message.reply_photo(
        photo=photo,
        caption=caption
    )

    context.job_queue.run_once(
        draw_next,
        when=120,
        data=game_id,
        name=f"draw_{game_id}"
    )
async def remainingnumbers(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not is_admin(update):
        await update.effective_message.reply_text(
            "⛔ Просматривать невыпавшие числа может только ведущая."
        )
        return

    with sqlite3.connect(DB_NAME) as conn:
        conn.row_factory = sqlite3.Row

        game = conn.execute(
            """
            SELECT *
            FROM games
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

        if not game:
            await update.effective_message.reply_text(
                "Пока не создано ни одной игры."
            )
            return

        if game["status"] != "finished":
            await update.effective_message.reply_text(
                "⏳ Невыпавшие числа будут доступны "
                "после завершения последней игры."
            )
            return

        game_id = game["id"]

        rows = conn.execute(
            """
            SELECT number
            FROM drawn_numbers
            WHERE game_id = ?
            """,
            (game_id,)
        ).fetchall()

    drawn = {row["number"] for row in rows}
    remaining = sorted(set(range(1, 91)) - drawn)

    if not remaining:
        await update.effective_message.reply_text(
            "🎉 Все числа от 1 до 90 уже выпали!"
        )
        return

    numbers_text = ", ".join(map(str, remaining))

    await update.effective_message.reply_text(
        f"🎱 НЕВЫПАВШИЕ ЧИСЛА\n"
        f"Игра №{game_id}\n"
        f"Выпало: {len(drawn)} из 90\n"
        f"Осталось: {len(remaining)}\n\n"
        f"{numbers_text}"
    )

async def restore_draw_jobs(app):
    with sqlite3.connect(DB_NAME) as conn:
        rows = conn.execute(
            """
            SELECT
                ds.game_id,
                ds.mode,
                ds.paused_until,
                CAST(
                    (julianday(ds.paused_until) - julianday('now'))
                    * 86400 AS INTEGER
                )
            FROM draw_state AS ds
            JOIN games AS g ON g.id = ds.game_id
            WHERE ds.active = 1
              AND g.status = 'running'
            """
        ).fetchall()

    for game_id, mode, paused_until, remaining in rows:
        if paused_until:
            delay = max(1, remaining + 1) if remaining is not None else 1
        else:
            delay = 10 if mode == "single" else 40

        app.job_queue.run_once(
            draw_next,
            when=delay,
            data=game_id,
            name=f"draw_{game_id}"
        )


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message

    if not user or user.id != ADMIN_ID:
        await message.reply_text("⛔ Панель доступна только ведущей.")
        return

    if message.chat_id != GROUP_CHAT_ID:
        await message.reply_text("Открой панель в общем чате.")
        return

    if message.message_thread_id != TOPIC_ID:
        await message.reply_text("Открой панель в нужной теме.")
        return

    bot_info = await context.bot.get_me()

    keyboard = [
        [InlineKeyboardButton("🎮 Создать игру", callback_data="admin:newgame")],
        [InlineKeyboardButton("👥 Список участников", callback_data="admin:participants")],
        [InlineKeyboardButton("📌 Закрепить список", callback_data="admin:confirmlist")],
        [InlineKeyboardButton("✏️ Изменить список", callback_data="admin:editlist")],
        [InlineKeyboardButton("🎟 Создать билеты", callback_data="admin:generatetickets")],
        [InlineKeyboardButton("📤 Опубликовать билеты", callback_data="admin:publishtickets")],
        [InlineKeyboardButton("🎱 Начать розыгрыш", callback_data="admin:startdraw")],
        [InlineKeyboardButton("🔍 Сверка чисел", callback_data="admin:checknumbers")],
        [InlineKeyboardButton("📊 Статус игры", callback_data="admin:status")],
        [InlineKeyboardButton("🔢 Невыпавшие числа", callback_data="admin:remainingnumbers")],
        [InlineKeyboardButton("🏁 Завершить игру", callback_data="admin:finishgame")],
        [InlineKeyboardButton("🔔 Подписаться на бота", url=f"https://t.me/{bot_info.username}?start=subscribe")],
    ]

    await message.reply_text(
        "⚙️ ПАНЕЛЬ УПРАВЛЕНИЯ LikaColorBot\n\nВыбери нужное действие:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def participants_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ Только для ведущей.")
        return

    game = current_game()

    if not game:
        await update.effective_message.reply_text("Активной игры нет.")
        return

    participants = get_participants(game["id"])

    if not participants:
        await update.effective_message.reply_text("Список участников пока пуст.")
        return

    lines = [
        f"{i}. {username} — {count} бил."
        for i, (username, count) in enumerate(
            sorted(participants.items()), start=1
        )
    ]

    await update.effective_message.reply_text(
        f"📋 УЧАСТНИКИ ИГРЫ №{game['id']}\n\n"
        + "\n".join(lines)
        + f"\n\nВсего участников: {len(participants)}"
        + f"\nВсего билетов: {sum(participants.values())}"
    )


async def admin_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    if not query:
        return

    if query.from_user.id != ADMIN_ID:
        await query.answer("⛔ Эта кнопка доступна только ведущей.", show_alert=True)
        return

    message = query.message

    if not message or message.chat_id != GROUP_CHAT_ID:
        await query.answer("Неверный чат.", show_alert=True)
        return

    if message.message_thread_id != TOPIC_ID:
        await query.answer("Неверная тема.", show_alert=True)
        return

    await query.answer()

    action = query.data.split(":", 1)[1]

    if action == "newgame":
        await newgame(update, context)

    elif action == "participants":
        await participants_list(update, context)

    elif action == "confirmlist":
        await confirmlist(update, context)

    elif action == "editlist":
        await editlist(update, context)

    elif action == "generatetickets":
        await generatetickets(update, context)

    elif action == "publishtickets":
        await publishtickets(update, context)

    elif action == "startdraw":
        await startdraw(update, context)

    elif action == "checknumbers":
        await checknumbers(update, context)

    elif action == "status":
        await status(update, context)

    elif action == "remainingnumbers":
        await remainingnumbers(update, context)

    elif action == "finishgame":
        await finishgame(update, context)



def main():
    if not TOKEN:
        raise RuntimeError("Не найден BOT_TOKEN в .env")
    if ADMIN_ID == 0:
        raise RuntimeError("Не найден ADMIN_ID в .env")

    init_db()

    app = (
        Application.builder()
        .token(TOKEN)
        .post_init(restore_draw_jobs)
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(30)
        .pool_timeout(30)
        .get_updates_connect_timeout(30)
        .get_updates_read_timeout(30)
        .get_updates_write_timeout(30)
        .get_updates_pool_timeout(30)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myid", myid))

    # Панель администратора
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(
        CallbackQueryHandler(admin_button, pattern=r"^admin:")
    )

    # Старые команды оставляем
    app.add_handler(CommandHandler("newgame", newgame))
    app.add_handler(CommandHandler("editlist", editlist))
    app.add_handler(CommandHandler("confirmlist", confirmlist))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("startdraw", startdraw))
    app.add_handler(CommandHandler("finishgame", finishgame))
    app.add_handler(CommandHandler("checknumbers", checknumbers))
    app.add_handler(CommandHandler("remainingnumbers", remainingnumbers))
    app.add_handler(CommandHandler("publishtickets", publishtickets))
    app.add_handler(CommandHandler("generatetickets", generatetickets))

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            receive_list
        )
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_game_message
        ),
        group=1
    )

    async def debug_messages(update, context):
        print("DEBUG: получено обновление")
        message = update.effective_message
        chat = update.effective_chat

        if message and chat:
            print(
                f"DEBUG: chat_id={chat.id}, "
                f"text={message.text!r}, "
                f"sender_chat={message.sender_chat.id if message.sender_chat else None}"
            )

    app.add_handler(
        MessageHandler(filters.ALL, debug_messages),
        group=99
    )

    print("База данных подключена. Запускаю Telegram-бота...")
    print("DEBUG: polling запускается")
    print("DEBUG: GROUP_CHAT_ID =", GROUP_CHAT_ID)
    print("DEBUG: TOKEN загружен =", bool(TOKEN))

    app.run_polling(
        drop_pending_updates=False,
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
