"""
Telegram-бот: расшифровка голосовых сообщений в текст + авто-конспект для длинных войсов.

Монетизация: Telegram Stars (валюта XTR, встроена в Bot API, эквайринг не нужен).
- Бесплатно: FREE_DAILY_LIMIT расшифровок в сутки.
- Pro: безлимит + авто-конспект длинных голосовых (>PRO_SUMMARY_THRESHOLD слов).

Запуск:
    pip install -r requirements.txt
    export BOT_TOKEN="..."
    export OPENAI_API_KEY="..."
    python bot.py
"""

import os
import sqlite3
import logging
from datetime import date, datetime, timedelta

from telegram import Update, LabeledPrice
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
    ContextTypes,
)
from openai import OpenAI

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

BOT_TOKEN = os.environ["BOT_TOKEN"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
client = OpenAI(api_key=OPENAI_API_KEY)

DB_PATH = "voicebot.db"
FREE_DAILY_LIMIT = 5          # бесплатных расшифровок в день
PRO_SUMMARY_THRESHOLD = 120   # слов, после которых добавляем конспект (только Pro)

# Тарифы в Telegram Stars: (название, описание, цена в Stars, дней доступа)
PLANS = {
    "day": ("Pro на 1 день", "Безлимитные расшифровки + конспекты на 24 часа", 30, 1),
    "week": ("Pro на 7 дней", "Безлимитные расшифровки + конспекты на неделю", 150, 7),
    "month": ("Pro на 30 дней", "Безлимитные расшифровки + конспекты на месяц", 450, 30),
}


# ---------- База данных ----------

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            free_used INTEGER DEFAULT 0,
            last_reset TEXT,
            pro_until TEXT
        )
    """)
    return conn


def get_user(user_id: int):
    conn = db()
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    today = date.today().isoformat()
    if row is None:
        conn.execute(
            "INSERT INTO users (user_id, free_used, last_reset, pro_until) VALUES (?, 0, ?, NULL)",
            (user_id, today),
        )
        conn.commit()
        free_used, last_reset, pro_until = 0, today, None
    else:
        _, free_used, last_reset, pro_until = row
        if last_reset != today:
            free_used = 0
            conn.execute(
                "UPDATE users SET free_used=0, last_reset=? WHERE user_id=?",
                (today, user_id),
            )
            conn.commit()
    conn.close()
    return free_used, pro_until


def is_pro(pro_until: str | None) -> bool:
    if not pro_until:
        return False
    return datetime.fromisoformat(pro_until) > datetime.now()


def increment_free_used(user_id: int):
    conn = db()
    conn.execute("UPDATE users SET free_used = free_used + 1 WHERE user_id=?", (user_id,))
    conn.commit()
    conn.close()


def extend_pro(user_id: int, days: int):
    conn = db()
    row = conn.execute("SELECT pro_until FROM users WHERE user_id=?", (user_id,)).fetchone()
    base = datetime.now()
    if row and row[0] and is_pro(row[0]):
        base = datetime.fromisoformat(row[0])
    new_until = (base + timedelta(days=days)).isoformat()
    conn.execute("UPDATE users SET pro_until=? WHERE user_id=?", (new_until, user_id))
    conn.commit()
    conn.close()
    return new_until


# ---------- Хендлеры команд ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Пришли мне голосовое сообщение — расшифрую в текст.\n\n"
        f"Бесплатно: {FREE_DAILY_LIMIT} расшифровок в день.\n"
        "Pro: безлимит + краткий конспект длинных голосовых.\n\n"
        "Команды:\n"
        "/status — сколько осталось бесплатных расшифровок\n"
        "/buy — оформить Pro за Telegram Stars"
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    free_used, pro_until = get_user(update.effective_user.id)
    if is_pro(pro_until):
        until = datetime.fromisoformat(pro_until).strftime("%d.%m.%Y %H:%M")
        await update.message.reply_text(f"У тебя активен Pro до {until}. Расшифровки безлимитны 🎉")
    else:
        left = max(0, FREE_DAILY_LIMIT - free_used)
        await update.message.reply_text(
            f"Бесплатных расшифровок осталось сегодня: {left}/{FREE_DAILY_LIMIT}\n"
            "Оформить безлимит: /buy"
        )


async def buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for key, (title, desc, price, _days) in PLANS.items():
        await context.bot.send_invoice(
            chat_id=update.effective_chat.id,
            title=title,
            description=desc,
            payload=f"plan:{key}",
            currency="XTR",            # Telegram Stars
            prices=[LabeledPrice(title, price)],
            provider_token="",         # для Stars provider_token не нужен
        )


async def precheckout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.pre_checkout_query.answer(ok=True)


async def successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payload = update.message.successful_payment.invoice_payload  # "plan:day" / "plan:week" / "plan:month"
    plan_key = payload.split(":")[1]
    _, _, _, days = PLANS[plan_key]
    new_until = extend_pro(update.effective_user.id, days)
    until_str = datetime.fromisoformat(new_until).strftime("%d.%m.%Y %H:%M")
    await update.message.reply_text(f"Спасибо! Pro активен до {until_str} 🚀")


# ---------- Обработка голосовых ----------

async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    free_used, pro_until = get_user(user_id)
    pro = is_pro(pro_until)

    if not pro and free_used >= FREE_DAILY_LIMIT:
        await update.message.reply_text(
            "На сегодня бесплатный лимит закончился 😔\n"
            "Оформи Pro и расшифровывай без ограничений: /buy"
        )
        return

    voice = update.message.voice or update.message.audio
    if voice is None:
        return

    msg = await update.message.reply_text("Расшифровываю… ⏳")

    tg_file = await context.bot.get_file(voice.file_id)
    local_path = f"/tmp/{voice.file_id}.ogg"
    await tg_file.download_to_drive(local_path)

    try:
        with open(local_path, "rb") as f:
            transcript = client.audio.transcriptions.create(model="whisper-1", file=f)
        text = transcript.text.strip()
    except Exception as e:
        log.exception("Transcription failed")
        await msg.edit_text("Не получилось расшифровать, попробуй ещё раз.")
        return
    finally:
        if os.path.exists(local_path):
            os.remove(local_path)

    if not pro:
        increment_free_used(user_id)

    reply = f"📝 {text}"

    word_count = len(text.split())
    if pro and word_count > PRO_SUMMARY_THRESHOLD:
        try:
            completion = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": "Сделай очень короткий конспект (2-4 пункта) текста на русском."},
                    {"role": "user", "content": text},
                ],
            )
            summary = completion.choices[0].message.content.strip()
            reply += f"\n\n📌 Конспект:\n{summary}"
        except Exception:
            log.exception("Summary failed")

    await msg.edit_text(reply)


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("buy", buy))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice))
    log.info("Bot started")
    app.run_polling()


if __name__ == "__main__":
    main()
