import os
import json
import uuid
import asyncio
import logging
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from telegram import (
    Update,
    KeyboardButton,
    ReplyKeyboardMarkup,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ================= কনফিগারেশন =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_RAW = os.environ.get("ADMIN_ID", "").strip()
PORT = int(os.environ.get("PORT", 10000))

ADMIN_IDS = [int(x.strip()) for x in ADMIN_RAW.split(",") if x.strip().isdigit()]

if not BOT_TOKEN or not ADMIN_IDS:
    raise RuntimeError("BOT_TOKEN এবং ADMIN_ID সেট করুন!")

# ================= ডাটা স্টোরেজ (লোকাল JSON) =================
DATA_FILE = "bot_data.json"


def load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return {"items": []}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "items" not in data or not isinstance(data["items"], list):
            data["items"] = []
        return data
    except Exception:
        return {"items": []}


def save_data(data: dict) -> None:
    tmp_file = DATA_FILE + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, DATA_FILE)


# ================= বাটন ও ক্যাটাগরি =================
CATEGORIES = {
    "IMP_PLP": "𝗜𝗠𝗣 𝗣𝗟𝗣",
    "SUS_PLP": "𝗦𝗨𝗦 𝗣𝗟𝗣",
    "PRINT_PROMT": "𝗣𝗿𝗶𝗻𝘁 𝗣𝗿𝗼𝗺𝘁",
    "ADDITIONAL": "Additional",
}

TEXT_TO_CATEGORY = {v: k for k, v in CATEGORIES.items()}
ADMIN_BTN_TEXT = "🔐 Admin Panel"
ITEMS_PER_PAGE = 8


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def get_main_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(CATEGORIES["IMP_PLP"]), KeyboardButton(CATEGORIES["SUS_PLP"])],
        [KeyboardButton(CATEGORIES["PRINT_PROMT"]), KeyboardButton(CATEGORIES["ADDITIONAL"])],
    ]
    if is_admin(user_id):
        keyboard.append([KeyboardButton(ADMIN_BTN_TEXT)])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def get_category_items(cat_key: str) -> list:
    data = load_data()
    items = [item for item in data["items"] if item.get("category") == cat_key]
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


def build_category_markup(cat_key: str, page: int = 0):
    items = get_category_items(cat_key)
    total_items = len(items)
    if total_items == 0:
        return None, 0

    total_pages = max(1, (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    start = page * ITEMS_PER_PAGE
    page_items = items[start : start + ITEMS_PER_PAGE]

    buttons = []
    for item in page_items:
        name = item.get("file_name", "ফাইল")
        if len(name) > 35:
            name = name[:32] + "..."
        buttons.append(
            [InlineKeyboardButton(f"📁 {name}", callback_data=f"get:{item['id']}")]
        )

    nav_row = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton("⬅️ আগের", callback_data=f"cat_page:{cat_key}:{page - 1}")
        )
    if page < total_pages - 1:
        nav_row.append(
            InlineKeyboardButton("পরের ➡️", callback_data=f"cat_page:{cat_key}:{page + 1}")
        )
    if nav_row:
        buttons.append(nav_row)

    buttons.append(
        [InlineKeyboardButton("📦 সব ফাইল একসাথে নিন", callback_data=f"send_all:{cat_key}")]
    )

    return InlineKeyboardMarkup(buttons), total_items


async def send_stored_item(chat_id: int, item: dict, context: ContextTypes.DEFAULT_TYPE):
    item_type = item.get("type")
    file_id = item.get("file_id")
    caption = item.get("caption") or None

    if item_type == "document":
        await context.bot.send_document(chat_id=chat_id, document=file_id, caption=caption)
    elif item_type == "photo":
        await context.bot.send_photo(chat_id=chat_id, photo=file_id, caption=caption)
    elif item_type == "video":
        await context.bot.send_video(chat_id=chat_id, video=file_id, caption=caption)
    elif item_type == "audio":
        await context.bot.send_audio(chat_id=chat_id, audio=file_id, caption=caption)
    elif item_type == "voice":
        await context.bot.send_voice(chat_id=chat_id, voice=file_id, caption=caption)
    elif item_type == "text":
        await context.bot.send_message(chat_id=chat_id, text=item.get("caption", ""))


# ================= এডমিন প্যানেল =================
def get_admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📤 ফাইল আপলোড করুন", callback_data="adm:upload_menu")],
            [InlineKeyboardButton("🗑️ ফাইল ডিলিট করুন", callback_data="adm:delete_menu")],
        ]
    )


def get_admin_category_markup(action_prefix: str) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(label, callback_data=f"{action_prefix}:{key}")]
        for key, label in CATEGORIES.items()
    ]
    buttons.append([InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:home")])
    return InlineKeyboardMarkup(buttons)


def build_delete_markup(cat_key: str, page: int = 0):
    items = get_category_items(cat_key)
    total_items = len(items)
    if total_items == 0:
        return (
            InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:delete_menu")]]
            ),
            0,
        )

    total_pages = max(1, (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    start = page * ITEMS_PER_PAGE
    page_items = items[start : start + ITEMS_PER_PAGE]

    buttons = []
    for item in page_items:
        name = item.get("file_name", "ফাইল")
        if len(name) > 30:
            name = name[:27] + "..."
        buttons.append(
            [
                InlineKeyboardButton(
                    f"❌ {name}", callback_data=f"del_item:{item['id']}:{cat_key}:{page}"
                )
            ]
        )

    nav_row = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton("⬅️ আগের", callback_data=f"del_page:{cat_key}:{page - 1}")
        )
    if page < total_pages - 1:
        nav_row.append(
            InlineKeyboardButton("পরের ➡️", callback_data=f"del_page:{cat_key}:{page + 1}")
        )
    if nav_row:
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:delete_menu")])
    return InlineKeyboardMarkup(buttons), total_items


# ================= হ্যান্ডলার =================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    context.user_data.pop("upload_category", None)
    await update.message.reply_text(
        f"👋 স্বাগতম {user.first_name}!\nনিচের বাটনগুলো থেকে আপনার প্রয়োজনীয় ফাইল বেছে নিন:",
        reply_markup=get_main_keyboard(user.id),
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.message.reply_text("⛔ এই কমান্ডটি শুধুমাত্র এডমিনের জন্য!")
        return

    context.user_data.pop("upload_category", None)
    await update.message.reply_text(
        "🔐 **এডমিন প্যানেল**\nআপনি কী করতে চান?",
        parse_mode="Markdown",
        reply_markup=get_admin_menu_markup(),
    )


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    context.user_data.pop("upload_category", None)
    await update.message.reply_text(
        "✅ বাতিল করা হয়েছে।",
        reply_markup=get_main_keyboard(user.id),
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    text = msg.text.strip() if msg.text else ""

    if text == ADMIN_BTN_TEXT:
        context.user_data.pop("upload_category", None)
        if not is_admin(user.id):
            return
        await msg.reply_text(
            "🔐 **এডমিন প্যানেল**\nআপনি কী করতে চান?",
            parse_mode="Markdown",
            reply_markup=get_admin_menu_markup(),
        )
        return

    if text in TEXT_TO_CATEGORY:
        context.user_data.pop("upload_category", None)
        cat_key = TEXT_TO_CATEGORY[text]
        markup, total = build_category_markup(cat_key, page=0)

        if total == 0:
            await msg.reply_text(f"📂 **{text}**-এ এখনো কোনো ফাইল নেই।", parse_mode="Markdown")
        else:
            await msg.reply_text(
                f"📂 **{text}** (মোট {total}টি ফাইল)\nডাউনলোড করতে নামের ওপর ক্লিক করুন:",
                parse_mode="Markdown",
                reply_markup=markup,
            )
        return

    upload_cat = context.user_data.get("upload_category")
    if is_admin(user.id) and upload_cat:
        doc_data = {
            "id": uuid.uuid4().hex[:12],
            "category": upload_cat,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        caption = msg.caption or ""

        if msg.document:
            doc_data["type"] = "document"
            doc_data["file_id"] = msg.document.file_id
            doc_data["file_name"] = msg.document.file_name or "Document File"
            doc_data["caption"] = caption
        elif msg.photo:
            doc_data["type"] = "photo"
            doc_data["file_id"] = msg.photo[-1].file_id
            doc_data["file_name"] = (caption[:28] if caption else "🖼️ ছবি")
            doc_data["caption"] = caption
        elif msg.video:
            doc_data["type"] = "video"
            doc_data["file_id"] = msg.video.file_id
            doc_data["file_name"] = msg.video.file_name or (caption[:28] if caption else "🎬 ভিডিও")
            doc_data["caption"] = caption
        elif msg.audio:
            doc_data["type"] = "audio"
            doc_data["file_id"] = msg.audio.file_id
            doc_data["file_name"] = msg.audio.file_name or msg.audio.title or "🎵 অডিও"
            doc_data["caption"] = caption
        elif msg.voice:
            doc_data["type"] = "voice"
            doc_data["file_id"] = msg.voice.file_id
            doc_data["file_name"] = (caption[:28] if caption else "🎙️ ভয়েস মেসেজ")
            doc_data["caption"] = caption
        elif msg.text:
            doc_data["type"] = "text"
            doc_data["file_id"] = None
            first_line = msg.text.splitlines()[0]
            doc_data["file_name"] = f"📝 {first_line[:28]}"
            doc_data["caption"] = msg.text
        else:
            await msg.reply_text("⚠️ ফাইল, ছবি, ভিডিও, অডিও অথবা টেক্সট পাঠান।")
            return

        data = load_data()
        data["items"].append(doc_data)
        save_data(data)

        done_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("✅ আপলোড শেষ করুন", callback_data="adm:done_upload")]]
        )
        await msg.reply_text(
            f"✅ **সেভ হয়েছে!** ({CATEGORIES[upload_cat]})\nফাইল: `{doc_data['file_name']}`\n\nআরও ফাইল পাঠাতে পারেন অথবা শেষ হলে নিচের বাটনে চাপ দিন।",
            parse_mode="Markdown",
            reply_markup=done_markup,
        )
        return

    await msg.reply_text(
        "অনুগ্রহ করে নিচের বাটনগুলো ব্যবহার করুন 👇",
        reply_markup=get_main_keyboard(user.id),
    )


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    data_str = query.data
    await query.answer()

    if data_str.startswith("get:"):
        item_id = data_str.split(":", 1)[1]
        all_data = load_data()
        item = next((x for x in all_data["items"] if x.get("id") == item_id), None)

        if not item:
            await query.message.reply_text("⚠️ দুঃখিত, এই ফাইলটি আর নেই।")
            return

        await send_stored_item(query.message.chat_id, item, context)
        return

    if data_str.startswith("cat_page:"):
        _, cat_key, page_str = data_str.split(":")
        markup, total = build_category_markup(cat_key, int(page_str))
        if markup:
            await query.edit_message_text(
                f"📂 **{CATEGORIES[cat_key]}** (মোট {total}টি ফাইল)\nডাউনলোড করতে নামের ওপর ক্লিক করুন:",
                parse_mode="Markdown",
                reply_markup=markup,
            )
        return

    if data_str.startswith("send_all:"):
        cat_key = data_str.split(":", 1)[1]
        items = list(reversed(get_category_items(cat_key)))
        if not items:
            await query.message.reply_text("⚠️ এই ক্যাটাগরিতে কোনো ফাইল নেই।")
            return

        await query.message.reply_text(f"⏳ {CATEGORIES[cat_key]}-এর {len(items)}টি ফাইল পাঠানো হচ্ছে...")
        for item in items:
            try:
                await send_stored_item(query.message.chat_id, item, context)
                await asyncio.sleep(0.35)
            except Exception as e:
                logger.error(f"Error sending item: {e}")
        return

    # এডমিন চেক
    if not is_admin(user.id):
        await query.message.reply_text("⛔ আপনার এডমিন পারমিশন নেই!")
        return

    if data_str == "adm:home":
        context.user_data.pop("upload_category", None)
        await query.edit_message_text(
            "🔐 **এডমিন প্যানেল**\nআপনি কী করতে চান?",
            parse_mode="Markdown",
            reply_markup=get_admin_menu_markup(),
        )
        return

    if data_str == "adm:upload_menu":
        await query.edit_message_text(
            "📤 কোন ক্যাটাগরিতে ফাইল আপলোড করতে চান?",
            reply_markup=get_admin_category_markup("up_cat"),
        )
        return

    if data_str.startswith("up_cat:"):
        cat_key = data_str.split(":", 1)[1]
        context.user_data["upload_category"] = cat_key
        done_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ বাতিল / ফিরে যান", callback_data="adm:done_upload")]]
        )
        await query.edit_message_text(
            f"📥 **{CATEGORIES[cat_key]}**-এ আপলোড মোড চালু হয়েছে।\nএখন যেকোনো ফাইল বা টেক্সট পাঠান:",
            parse_mode="Markdown",
            reply_markup=done_markup,
        )
        return

    if data_str == "adm:done_upload":
        context.user_data.pop("upload_category", None)
        await query.edit_message_text(
            "✅ আপলোড শেষ হয়েছে।\n\n🔐 **এডমিন প্যানেল**",
            parse_mode="Markdown",
            reply_markup=get_admin_menu_markup(),
        )
        return

    if data_str == "adm:delete_menu":
        await query.edit_message_text(
            "🗑️ কোন ক্যাটাগরি থেকে ফাইল ডিলিট করতে চান?",
            reply_markup=get_admin_category_markup("del_cat"),
        )
        return

    if data_str.startswith("del_cat:") or data_str.startswith("del_page:"):
        parts = data_str.split(":")
        cat_key = parts[1]
        page = int(parts[2]) if len(parts) > 2 else 0
        markup, total = build_delete_markup(cat_key, page)
        await query.edit_message_text(
            f"🗑️ **{CATEGORIES[cat_key]}** (মোট {total}টি)\nডিলিট করতে ফাইলের ওপর ক্লিক করুন:",
            parse_mode="Markdown",
            reply_markup=markup,
        )
        return

    if data_str.startswith("del_item:"):
        _, item_id, cat_key, page_str = data_str.split(":")
        all_data = load_data()
        all_data["items"] = [x for x in all_data["items"] if x.get("id") != item_id]
        save_data(all_data)

        markup, total = build_delete_markup(cat_key, int(page_str))
        await query.edit_message_text(
            f"✅ ডিলিট হয়েছে!\n\n🗑️ **{CATEGORIES[cat_key]}** (বাকি {total}টি):",
            parse_mode="Markdown",
            reply_markup=markup,
        )


# ================= ওয়েব সার্ভার (cron-job.org এর জন্য) =================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Bot is running!")

    def log_message(self, format, *args):
        return


def run_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    logger.info(f"Web server running on port {PORT}")
    server.serve_forever()


def main():
    threading.Thread(target=run_web_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(~filters.COMMAND, handle_message))

    logger.info("Bot polling started...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
