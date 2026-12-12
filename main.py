import os
import logging
from datetime import date
import httpx
import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from aiogram.enums import ChatAction

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
DB_PATH = os.getenv("DB_PATH", "max_ai.db")
START_POINTS = 50
DAILY_POINTS = 20
REFERRAL_POINTS = 30
MESSAGE_COST = 1

logging.basicConfig(level=logging.INFO)
dp = Dispatcher()

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            points INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL,
            last_daily TEXT,
            referred_by INTEGER
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS transactions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS chat_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL
        )""")
        await db.commit()

async def get_points(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT points FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return int(row[0]) if row else 0

async def change_points(user_id: int, amount: int, reason: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute("SELECT points FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        if not row:
            await db.rollback()
            return False
        new_balance = int(row[0]) + amount
        if new_balance < 0:
            await db.rollback()
            return False
        await db.execute("UPDATE users SET points=? WHERE user_id=?", (new_balance, user_id))
        await db.execute(
            "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
            (user_id, amount, reason, date.today().isoformat())
        )
        await db.commit()
        return True

async def ask_ai(user_id: int, prompt: str) -> str:
    if not AI_API_KEY:
        return "خدمة الذكاء الاصطناعي لم تُضبط بعد. يحتاج مالك البوت إلى إضافة AI_API_KEY في أسرار الاستضافة."
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT role, content FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (user_id,)
        )
        rows = await cur.fetchall()
    history = [{"role": r, "content": c} for r, c in reversed(rows)]
    messages = [
        {"role": "system", "content": "You are MAX AI, a helpful assistant. Reply in the user's language. Be honest about limitations. Never claim to have created or executed files unless you actually did."},
        *history,
        {"role": "user", "content": prompt}
    ]
    payload = {"model": AI_MODEL, "messages": messages, "temperature": 0.7}
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(
            f"{AI_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"},
            json=payload
        )
        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO chat_history(user_id, role, content) VALUES(?,?,?)",
            (user_id, "user", prompt)
        )
        await db.execute(
            "INSERT INTO chat_history(user_id, role, content) VALUES(?,?,?)",
            (user_id, "assistant", answer)
        )
        # Keep recent history bounded.
        await db.execute("""
            DELETE FROM chat_history WHERE user_id=? AND id NOT IN
            (SELECT id FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT 20)
        """, (user_id, user_id))
        await db.commit()
    return answer

@dp.message(CommandStart())
async def start(message: Message):
    uid = message.from_user.id
    args = (message.text or "").split(maxsplit=1)
    referrer = None
    if len(args) == 2 and args[1].startswith("ref_"):
        try:
            referrer = int(args[1][4:])
        except ValueError:
            pass

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (uid,))
        exists = await cur.fetchone()
        if not exists:
            valid_ref = referrer if referrer and referrer != uid else None
            await db.execute(
                "INSERT INTO users(user_id, username, points, joined_at, referred_by) VALUES(?,?,?,?,?)",
                (uid, message.from_user.username or "", START_POINTS, date.today().isoformat(), valid_ref)
            )
            if valid_ref:
                cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (valid_ref,))
                if await cur.fetchone():
                    await db.execute("UPDATE users SET points=points+? WHERE user_id=?", (REFERRAL_POINTS, valid_ref))
                    await db.execute(
                        "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
                        (valid_ref, REFERRAL_POINTS, "Referral reward", date.today().isoformat())
                    )
            await db.execute(
                "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
                (uid, START_POINTS, "Welcome bonus", date.today().isoformat())
            )
        else:
            await db.execute("UPDATE users SET username=? WHERE user_id=?", (message.from_user.username or "", uid))
        await db.commit()

    await message.answer(
        "أهلاً بك في MAX AI 🤖\\n"
        "مساعدك الذكي على تيليجرام.\\n\\n"
        f"رصيدك: {await get_points(uid)} نقطة\\n"
        "أرسل سؤالك للبدء.\\n\\n"
        "/balance الرصيد\\n/daily الهدية اليومية\\n/invite رابط الدعوة\\n/history سجل العمليات\\n/help المساعدة"
    )

@dp.message(Command("help"))
async def help_cmd(message: Message):
    await message.answer(
        "أوامر MAX AI:\\n"
        "/start - بدء الاستخدام\\n/balance - عرض رصيدك\\n/daily - الهدية اليومية\\n"
        "/invite - رابط دعوة الأصدقاء\\n/history - آخر العمليات\\n"
        "أرسل رسالة عادية للدردشة مع الذكاء الاصطناعي.\\n"
        f"تكلفة الرد حالياً: {MESSAGE_COST} نقطة."
    )

@dp.message(Command("balance"))
async def balance(message: Message):
    await message.answer(f"💰 رصيدك: {await get_points(message.from_user.id)} نقطة")

@dp.message(Command("daily"))
async def daily(message: Message):
    uid = message.from_user.id
    today = date.today().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT last_daily FROM users WHERE user_id=?", (uid,))
        row = await cur.fetchone()
        if not row:
            await message.answer("اكتب /start أولاً.")
            return
        if row[0] == today:
            await message.answer("🎁 أخذت هديتك اليومية بالفعل. ارجع غداً!")
            return
        await db.execute("UPDATE users SET points=points+?, last_daily=? WHERE user_id=?", (DAILY_POINTS, today, uid))
        await db.execute(
            "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
            (uid, DAILY_POINTS, "Daily reward", today)
        )
        await db.commit()
    await message.answer(f"🎁 مبروك! حصلت على {DAILY_POINTS} نقطة. رصيدك الآن: {await get_points(uid)}")

@dp.message(Command("invite"))
async def invite(message: Message, bot: Bot):
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start=ref_{message.from_user.id}"
    await message.answer(f"👥 شارك رابطك مع أصدقائك:\\n{link}\\nتحصل على {REFERRAL_POINTS} نقطة عند انضمام صديق جديد.")

@dp.message(Command("history"))
async def history(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT amount, reason, created_at FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (message.from_user.id,)
        )
        rows = await cur.fetchall()
    if not rows:
        await message.answer("لا توجد عمليات حتى الآن.")
        return
    lines = [f"{'+' if a > 0 else ''}{a} نقطة — {reason} ({day})" for a, reason, day in rows]
    await message.answer("📜 آخر عملياتك:\\n" + "\\n".join(lines))

@dp.message(Command("admin"))
async def admin(message: Message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        return
    await message.answer("لوحة الإدارة النصية:\\n/addpoints USER_ID AMOUNT\\n/setpoints USER_ID AMOUNT")

@dp.message(Command("addpoints"))
async def addpoints(message: Message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("استخدم: /addpoints USER_ID AMOUNT")
        return
    try:
        target, amount = int(parts[1]), int(parts[2])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET points=points+? WHERE user_id=?", (amount, target))
            await db.execute(
                "INSERT INTO transactions(user_id, amount, reason, created_at) VALUES(?,?,?,?)",
                (target, amount, "Admin adjustment", date.today().isoformat())
            )
            await db.commit()
        await message.answer("تم تحديث النقاط.")
    except ValueError:
        await message.answer("تأكد من إدخال أرقام صحيحة.")

@dp.message(F.text)
async def chat(message: Message, bot: Bot):
    uid = message.from_user.id
    prompt = (message.text or "").strip()
    if not prompt:
        return
    if len(prompt) > 8000:
        await message.answer("الرسالة طويلة جداً. اختصرها إلى أقل من 8000 حرف.")
        return
    if await get_points(uid) < MESSAGE_COST:
        await message.answer("رصيدك غير كافٍ. استخدم /daily للحصول على الهدية اليومية أو /invite لدعوة صديق.")
        return
    if not AI_API_KEY:
        await message.answer("البوت متصل، لكن خدمة الذكاء الاصطناعي لم تُضبط بعد. أضف AI_API_KEY في أسرار الاستضافة.")
        return
    if not await change_points(uid, -MESSAGE_COST, "AI chat message"):
        await message.answer("تعذر خصم النقاط. حاول مرة أخرى.")
        return
    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        answer = await ask_ai(uid, prompt)
        # Split Telegram messages safely.
        for i in range(0, len(answer), 4000):
            await message.answer(answer[i:i+4000])
    except Exception:
        await change_points(uid, MESSAGE_COST, "Refund: AI request failed")
        logging.exception("AI request failed")
        await message.answer("حصل خطأ أثناء طلب الذكاء الاصطناعي، وتمت إعادة النقطة إلى رصيدك. راجع إعدادات مزود الذكاء الاصطناعي.")

async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Add it to environment secrets.")
    await init_db()
    bot = Bot(BOT_TOKEN)
    logging.info("MAX AI bot is starting...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
