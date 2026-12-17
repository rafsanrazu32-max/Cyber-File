import os
import asyncio
import logging
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bson.objectid import ObjectId
from pymongo import MongoClient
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

# ================= লগিং সেটআপ =================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ================= কনফিগারেশন (Environment Variables) =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
MONGO_URI = os.environ.get("MONGO_URI", "").strip()
ADMIN_RAW = os.environ.get("ADMIN_ID", "").strip()
PORT = int(os.environ.get("PORT", 10000))

ADMIN_IDS = [int(x.strip()) for x in ADMIN_RAW.split(",") if x.strip().isdigit()]

if not BOT_TOKEN or not MONGO_URI or not ADMIN_IDS:
    raise RuntimeError(
        "অবশ্যই BOT_TOKEN, MONGO_URI এবং ADMIN_ID এনভায়রনমেন্ট ভেরিয়েবলে সেট করতে হবে!"
    )

# ================= ডাটাবেস কানেকশন (MongoDB) =================
mongo_client = MongoClient(MONGO_URI)
db = mongo_client["telegram_file_bot"]
items_col = db["items"]
users_col = db["users"]

# ================= ক্যাটাগরি ও বাটন কনফিগ =================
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


def save_user(user) -> None:
    if not user:
        return
    users_col.update_one(
        {"user_id": user.id},
        {
            "$set": {
                "user_id": user.id,
                "first_name": user.first_name or "",
                "username": user.username or "",
                "last_seen": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )


# ================= ইউজার ফাইল লিস্ট তৈরি =================
def build_category_markup(cat_key: str, page: int = 0):
    total_items = items_col.count_documents({"category": cat_key})
    if total_items == 0:
        return None, 0

    total_pages = max(1, (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    cursor = (
        items_col.find({"category": cat_key})
        .sort("created_at", -1)
        .skip(page * ITEMS_PER_PAGE)
        .limit(ITEMS_PER_PAGE)
    )

    buttons = []
    for item in cursor:
        name = item.get("file_name", "ফাইল")
        if len(name) > 35:
            name = name[:32] + "..."
        buttons.append(
            [InlineKeyboardButton(f"📁 {name}", callback_data=f"get:{str(item['_id'])}")]
        )

    # পেজিনেশন বাটন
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


# ================= এডমিন প্যানেল কিবোর্ড =================
def get_admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📤 ফাইল আপলোড করুন", callback_data="adm:upload_menu")],
            [InlineKeyboardButton("🗑️ ফাইল ডিলিট করুন", callback_data="adm:delete_menu")],
            [InlineKeyboardButton("📊 পরিসংখ্যান (Stats)", callback_data="adm:stats")],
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
    total_items = items_col.count_documents({"category": cat_key})
    if total_items == 0:
        return (
            InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:delete_menu")]]
            ),
            0,
        )

    total_pages = max(1, (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    cursor = (
        items_col.find({"category": cat_key})
        .sort("created_at", -1)
        .skip(page * ITEMS_PER_PAGE)
        .limit(ITEMS_PER_PAGE)
    )

    buttons = []
    for item in cursor:
        name = item.get("file_name", "ফাইল")
        if len(name) > 30:
            name = name[:27] + "..."
        buttons.append(
            [
                InlineKeyboardButton(
                    f"❌ {name}", callback_data=f"del_item:{str(item['_id'])}:{cat_key}:{page}"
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


# ================= কমান্ড হ্যান্ডলার =================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    save_user(user)
    context.user_data.pop("upload_category", None)

    await update.message.reply_text(
        f"👋 স্বাগতম {user.first_name}!\nনিচের বাটনগুলো থেকে আপনার প্রয়োজনীয় ফাইল বা তথ্য বেছে নিন:",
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
        "✅ বর্তমান কাজ বাতিল করা হয়েছে।",
        reply_markup=get_main_keyboard(user.id),
    )


# ================= মেসেজ হ্যান্ডলার (বাটন ক্লিক ও এডমিন আপলোড) =================
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    save_user(user)

    text = msg.text.strip() if msg.text else ""

    # ১. যদি ইউজার এডমিন বাটনে ক্লিক করে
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

    # ২. যদি ইউজার ৪টি ক্যাটাগরি বাটনের যেকোনো একটিতে ক্লিক করে
    if text in TEXT_TO_CATEGORY:
        context.user_data.pop("upload_category", None)
        cat_key = TEXT_TO_CATEGORY[text]
        markup, total = build_category_markup(cat_key, page=0)

        if total == 0:
            await msg.reply_text(f"📂 **{text}**-এ এখনো কোনো ফাইল যোগ করা হয়নি।", parse_mode="Markdown")
        else:
            await msg.reply_text(
                f"📂 **{text}** (মোট {total}টি আইটেম)\nডাউনলোড করতে ফাইলের নামের ওপর ক্লিক করুন:",
                parse_mode="Markdown",
                reply_markup=markup,
            )
        return

    # ৩. এডমিন আপলোড মোডে থাকলে ফাইল/মিডিয়া/টেক্সট সেভ করা
    upload_cat = context.user_data.get("upload_category")
    if is_admin(user.id) and upload_cat:
        doc_data = {
            "category": upload_cat,
            "created_at": datetime.now(timezone.utc),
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
            await msg.reply_text("⚠️ এই ধরনের ফাইল সাপোর্ট করে না। দয়া করে ফাইল, ছবি, ভিডিও, অডিও বা টেক্সট পাঠান।")
            return

        items_col.insert_one(doc_data)
        done_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("✅ আপলোড শেষ করুন", callback_data="adm:done_upload")]]
        )
        await msg.reply_text(
            f"✅ **সেভ হয়েছে!**\nক্যাটাগরি: {CATEGORIES[upload_cat]}\nনাম: `{doc_data['file_name']}`\n\nআরও ফাইল পাঠাতে পারেন, অথবা নিচের বাটনে চাপ দিন।",
            parse_mode="Markdown",
            reply_markup=done_markup,
        )
        return

    # ৪. অন্য কোনো মেসেজ দিলে
    await msg.reply_text(
        "অনুগ্রহ করে নিচের বাটনগুলো ব্যবহার করুন 👇",
        reply_markup=get_main_keyboard(user.id),
    )


# ================= ইনলাইন বাটন (Callback) হ্যান্ডলার =================
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    data = query.data
    await query.answer()

    # ----- সাধারণ ইউজারের ফাইল ডাউনলোড -----
    if data.startswith("get:"):
        item_id = data.split(":", 1)[1]
        try:
            item = items_col.find_one({"_id": ObjectId(item_id)})
        except Exception:
            item = None

        if not item:
            await query.message.reply_text("⚠️ দুঃখিত, এই ফাইলটি আর পাওয়া যাচ্ছে না।")
            return

        await send_stored_item(query.message.chat_id, item, context)
        return

    if data.startswith("cat_page:"):
        _, cat_key, page_str = data.split(":")
        markup, total = build_category_markup(cat_key, int(page_str))
        if markup:
            await query.edit_message_text(
                f"📂 **{CATEGORIES[cat_key]}** (মোট {total}টি আইটেম)\nডাউনলোড করতে ফাইলের নামের ওপর ক্লিক করুন:",
                parse_mode="Markdown",
                reply_markup=markup,
            )
        return

    if data.startswith("send_all:"):
        cat_key = data.split(":", 1)[1]
        items = list(items_col.find({"category": cat_key}).sort("created_at", 1))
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

    # ----- এডমিন অ্যাকশন (এডমিন চেকসহ) -----
    if not is_admin(user.id):
        await query.message.reply_text("⛔ আপনার এডমিন পারমিশন নেই!")
        return

    if data == "adm:home":
        context.user_data.pop("upload_category", None)
        await query.edit_message_text(
            "🔐 **এডমিন প্যানেল**\nআপনি কী করতে চান?",
            parse_mode="Markdown",
            reply_markup=get_admin_menu_markup(),
        )
        return

    if data == "adm:upload_menu":
        await query.edit_message_text(
            "📤 কোন ক্যাটাগরিতে ফাইল আপলোড করতে চান?",
            reply_markup=get_admin_category_markup("up_cat"),
        )
        return

    if data.startswith("up_cat:"):
        cat_key = data.split(":", 1)[1]
        context.user_data["upload_category"] = cat_key
        done_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ বাতিল / ফিরে যান", callback_data="adm:done_upload")]]
        )
        await query.edit_message_text(
            f"📥 **{CATEGORIES[cat_key]}**-এ আপলোড মোড চালু হয়েছে।\n\nএখন যেকোনো ফাইল (Document, Photo, Video, Audio বা Text) পাঠান। একসাথে একাধিক ফাইলও পাঠাতে পারবেন!",
            parse_mode="Markdown",
            reply_markup=done_markup,
        )
        return

    if data == "adm:done_upload":
        context.user_data.pop("upload_category", None)
        await query.edit_message_text(
            "✅ আপলোড মোড বন্ধ করা হয়েছে।\n\n🔐 **এডমিন প্যানেল**",
            parse_mode="Markdown",
            reply_markup=get_admin_menu_markup(),
        )
        return

    if data == "adm:delete_menu":
        await query.edit_message_text(
            "🗑️ কোন ক্যাটাগরি থেকে ফাইল ডিলিট করতে চান?",
            reply_markup=get_admin_category_markup("del_cat"),
        )
        return

    if data.startswith("del_cat:") or data.startswith("del_page:"):
        parts = data.split(":")
        cat_key = parts[1]
        page = int(parts[2]) if len(parts) > 2 else 0
        markup, total = build_delete_markup(cat_key, page)
        await query.edit_message_text(
            f"🗑️ **{CATEGORIES[cat_key]}** (মোট {total}টি)\nডিলিট করতে ফাইলের ওপর ক্লিক করুন:",
            parse_mode="Markdown",
            reply_markup=markup,
        )
        return

    if data.startswith("del_item:"):
        _, item_id, cat_key, page_str = data.split(":")
        try:
            items_col.delete_one({"_id": ObjectId(item_id)})
        except Exception as e:
            logger.error(f"Delete error: {e}")

        markup, total = build_delete_markup(cat_key, int(page_str))
        await query.edit_message_text(
            f"✅ ফাইল ডিলিট করা হয়েছে!\n\n🗑️ **{CATEGORIES[cat_key]}** (বাকি {total}টি):",
            parse_mode="Markdown",
            reply_markup=markup,
        )
        return

    if data == "adm:stats":
        total_users = users_col.count_documents({})
        stats_lines = [f"📊 **বটের পরিসংখ্যান**\n\n👥 মোট ইউজার: `{total_users}` জন\n"]
        for key, label in CATEGORIES.items():
            cnt = items_col.count_documents({"category": key})
            stats_lines.append(f"• {label}: `{cnt}` টি")

        back_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:home")]]
        )
        await query.edit_message_text(
            "\n".join(stats_lines),
            parse_mode="Markdown",
            reply_markup=back_markup,
        )


# ================= Render-এর জন্য হেলথ চেক ওয়েব সার্ভার =================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Bot is running!")

    def log_message(self, format, *args):
        return  # অপ্রয়োজনীয় লগ বন্ধ রাখার জন্য


def run_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    logger.info(f"Web server running on port {PORT}")
    server.serve_forever()


# ================= মেইন ফাংশন =================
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
