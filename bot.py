import os
import html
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
DEFAULT_AUTO_DELETE_MINUTES = 20
BACKGROUND_TASKS = set()


def load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return {"items": [], "auto_delete_minutes": DEFAULT_AUTO_DELETE_MINUTES}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "items" not in data or not isinstance(data["items"], list):
            data["items"] = []
        if "auto_delete_minutes" not in data or not isinstance(data["auto_delete_minutes"], int):
            data["auto_delete_minutes"] = DEFAULT_AUTO_DELETE_MINUTES
        return data
    except Exception:
        return {"items": [], "auto_delete_minutes": DEFAULT_AUTO_DELETE_MINUTES}


def save_data(data: dict) -> None:
    tmp_file = DATA_FILE + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, DATA_FILE)


def get_auto_delete_minutes() -> int:
    return load_data().get("auto_delete_minutes", DEFAULT_AUTO_DELETE_MINUTES)


def format_timer_short(minutes: int) -> str:
    return "বন্ধ" if minutes <= 0 else f"{minutes} মি."


def format_timer_full(minutes: int) -> str:
    return "বন্ধ রাখা হয়েছে" if minutes <= 0 else f"{minutes} মিনিট"


# ================= বাটন ও ক্যাটাগরি =================
CATEGORIES = {
    "IMP_PLP": "𝗜𝗠𝗣 𝗣𝗟𝗣",
    "SUS_PLP": "𝗦𝗨𝗦 𝗣𝗟𝗣",
    "PRINT_PROMT": "𝗣𝗿𝗶𝗻𝘁 𝗣𝗿𝗼𝗺𝘁",
    "ADDITIONAL": "𝗔𝗱𝗱𝗶𝘁𝗶𝗼𝗻𝗮𝗹",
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


def build_category_text(cat_key: str, total: int) -> str:
    minutes = get_auto_delete_minutes()
    timer_str = format_timer_short(minutes)
    return (
        f"✨ <b>{html.escape(CATEGORIES[cat_key])}</b>\n"
        f"━━━━━━━━━━━━━\n"
        f"📂 মোট ফাইল: <code>{total} টি</code>  |  ⏱️ অটো-ডিলিট: <code>{timer_str}</code>\n\n"
        f"নিচের বাটনে ক্লিক করে ফাইল ডাউনলোড করুন ✅"
    )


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
            [InlineKeyboardButton(f"🔹 {name}", callback_data=f"get:{item['id']}")]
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
        [InlineKeyboardButton("⚡ সব ফাইল একসাথে নিন", callback_data=f"send_all:{cat_key}")]
    )

    return InlineKeyboardMarkup(buttons), total_items


async def send_stored_item(chat_id: int, item: dict, context: ContextTypes.DEFAULT_TYPE):
    item_type = item.get("type")
    file_id = item.get("file_id")
    caption = item.get("caption") or None

    if item_type == "document":
        return await context.bot.send_document(chat_id=chat_id, document=file_id, caption=caption)
    elif item_type == "photo":
        return await context.bot.send_photo(chat_id=chat_id, photo=file_id, caption=caption)
    elif item_type == "video":
        return await context.bot.send_video(chat_id=chat_id, video=file_id, caption=caption)
    elif item_type == "audio":
        return await context.bot.send_audio(chat_id=chat_id, audio=file_id, caption=caption)
    elif item_type == "voice":
        return await context.bot.send_voice(chat_id=chat_id, voice=file_id, caption=caption)
    elif item_type == "text":
        return await context.bot.send_message(chat_id=chat_id, text=item.get("caption", ""))
    return None


# ================= অটো-ডিলিট সিস্টেম =================
async def auto_delete_messages(bot, chat_id: int, message_ids: list, delay_seconds: int):
    await asyncio.sleep(delay_seconds)
    for mid in message_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
            await asyncio.sleep(0.05)
        except Exception:
            pass


def schedule_auto_delete(bot, chat_id: int, message_ids: list, minutes: int):
    if minutes <= 0 or not message_ids:
        return
    task = asyncio.create_task(auto_delete_messages(bot, chat_id, message_ids, minutes * 60))
    BACKGROUND_TASKS.add(task)
    task.add_done_callback(BACKGROUND_TASKS.discard)


# ================= এডমিন প্যানেল =================
def get_admin_panel_text(extra_msg: str = "") -> str:
    minutes = get_auto_delete_minutes()
    header = f"{extra_msg}\n\n" if extra_msg else ""
    return (
        f"{header}"
        f"🔐 <b>এডমিন প্যানেল</b>\n"
        f"━━━━━━━━━━━━━\n"
        f"⏱️ বর্তমান অটো-ডিলিট: <b>{format_timer_full(minutes)}</b>\n\n"
        f"আপনি কী করতে চান?"
    )


def get_admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📤 ফাইল আপলোড করুন", callback_data="adm:upload_menu")],
            [InlineKeyboardButton("🗑️ ফাইল ডিলিট করুন", callback_data="adm:delete_menu")],
            [InlineKeyboardButton("⏱️ অটো-ডিলিট টাইম সেট করুন", callback_data="adm:timer_menu")],
        ]
    )


def get_admin_category_markup(action_prefix: str) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(label, callback_data=f"{action_prefix}:{key}")]
        for key, label in CATEGORIES.items()
    ]
    buttons.append([InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:home")])
    return InlineKeyboardMarkup(buttons)


def get_timer_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("৫ মিনিট", callback_data="set_timer:5"),
                InlineKeyboardButton("১০ মিনিট", callback_data="set_timer:10"),
                InlineKeyboardButton("২০ মিনিট", callback_data="set_timer:20"),
            ],
            [
                InlineKeyboardButton("৩০ মিনিট", callback_data="set_timer:30"),
                InlineKeyboardButton("৬০ মিনিট", callback_data="set_timer:60"),
                InlineKeyboardButton("❌ বন্ধ", callback_data="set_timer:0"),
            ],
            [InlineKeyboardButton("🔙 ফিরে যান", callback_data="adm:home")],
        ]
    )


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


# ================= কমান্ড ও মেসেজ হ্যান্ডলার =================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    context.user_data.pop("upload_category", None)
    context.user_data.pop("awaiting_timer", None)
    await update.message.reply_text(
        f"👋 স্বাগতম <b>{html.escape(user.first_name or 'বন্ধু')}</b>!\nনিচের বাটনগুলো থেকে আপনার প্রয়োজনীয় ফাইল বেছে নিন:",
        parse_mode="HTML",
        reply_markup=get_main_keyboard(user.id),
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.message.reply_text("⛔ এই কমান্ডটি শুধুমাত্র এডমিনের জন্য!")
        return

    context.user_data.pop("upload_category", None)
    context.user_data.pop("awaiting_timer", None)
    await update.message.reply_text(
        get_admin_panel_text(),
        parse_mode="HTML",
        reply_markup=get_admin_menu_markup(),
    )


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    context.user_data.pop("upload_category", None)
    context.user_data.pop("awaiting_timer", None)
    await update.message.reply_text(
        "✅ বাতিল করা হয়েছে।",
        reply_markup=get_main_keyboard(user.id),
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    text = msg.text.strip() if msg.text else ""

    # ১. এডমিন বাটন
    if text == ADMIN_BTN_TEXT:
        context.user_data.pop("upload_category", None)
        context.user_data.pop("awaiting_timer", None)
        if not is_admin(user.id):
            return
        await msg.reply_text(
            get_admin_panel_text(),
            parse_mode="HTML",
            reply_markup=get_admin_menu_markup(),
        )
        return

    # ২. ৪টি মেইন ক্যাটাগরি বাটন
    if text in TEXT_TO_CATEGORY:
        context.user_data.pop("upload_category", None)
        context.user_data.pop("awaiting_timer", None)
        cat_key = TEXT_TO_CATEGORY[text]
        markup, total = build_category_markup(cat_key, page=0)

        if total == 0:
            await msg.reply_text(
                f"✨ <b>{html.escape(text)}</b>\n━━━━━━━━━━━━━\n📂 এখনো কোনো ফাইল যোগ করা হয়নি।",
                parse_mode="HTML",
            )
        else:
            await msg.reply_text(
                build_category_text(cat_key, total),
                parse_mode="HTML",
                reply_markup=markup,
            )
        return

    # ৩. এডমিন কাস্টম টাইমার ইনপুট মোড
    if is_admin(user.id) and context.user_data.get("awaiting_timer"):
        if text.isdigit():
            minutes = int(text)
            if minutes > 2880:
                await msg.reply_text("⚠️ সর্বোচ্চ ২৮৮০ মিনিট (৪৮ ঘণ্টা) পর্যন্ত সেট করা যাবে। আবার লিখুন:")
                return
            data = load_data()
            data["auto_delete_minutes"] = minutes
            save_data(data)
            context.user_data.pop("awaiting_timer", None)
            await msg.reply_text(
                get_admin_panel_text(f"✅ অটো-ডিলিট সময় <b>{format_timer_full(minutes)}</b> সেট করা হয়েছে!"),
                parse_mode="HTML",
                reply_markup=get_admin_menu_markup(),
            )
        else:
            await msg.reply_text("⚠️ দয়া করে শুধু মিনিটের সংখ্যা লিখুন (যেমন: <code>15</code>) অথবা বাতিল করতে /cancel দিন।", parse_mode="HTML")
        return

    # ৪. এডমিন আপলোড মোড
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
            f"✅ <b>সেভ হয়েছে!</b> ({html.escape(CATEGORIES[upload_cat])})\n"
            f"ফাইল: <code>{html.escape(doc_data['file_name'])}</code>\n\n"
            f"আরও ফাইল পাঠাতে পারেন অথবা শেষ হলে নিচের বাটনে চাপ দিন।",
            parse_mode="HTML",
            reply_markup=done_markup,
        )
        return

    await msg.reply_text(
        "অনুগ্রহ করে নিচের বাটনগুলো ব্যবহার করুন 👇",
        reply_markup=get_main_keyboard(user.id),
    )


# ================= ইনলাইন বাটন (Callback) হ্যান্ডলার =================
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    data_str = query.data
    await query.answer()

    # ----- ইউজার: সিঙ্গেল ফাইল ডাউনলোড -----
    if data_str.startswith("get:"):
        item_id = data_str.split(":", 1)[1]
        all_data = load_data()
        item = next((x for x in all_data["items"] if x.get("id") == item_id), None)

        if not item:
            await query.message.reply_text("⚠️ দুঃখিত, এই ফাইলটি আর নেই।")
            return

        sent_msg = await send_stored_item(query.message.chat_id, item, context)
        minutes = get_auto_delete_minutes()

        if minutes > 0:
            notice = await query.message.reply_text(
                f"✅ <b>ফাইল পাঠানো হয়েছে!</b>\n"
                f"⏳ <b>{minutes} মিনিট</b> পর ফাইলটি অটোমেটিক ডিলিট হয়ে যাবে। দ্রুত সেভ করে নিন!",
                parse_mode="HTML",
            )
            ids_to_del = [m.message_id for m in (sent_msg, notice) if m]
            schedule_auto_delete(context.bot, query.message.chat_id, ids_to_del, minutes)
        else:
            await query.message.reply_text("✅ <b>ফাইল পাঠানো হয়েছে!</b>", parse_mode="HTML")
        return

    # ----- ইউজার: পেজ পরিবর্তন -----
    if data_str.startswith("cat_page:"):
        _, cat_key, page_str = data_str.split(":")
        markup, total = build_category_markup(cat_key, int(page_str))
        if markup:
            try:
                await query.edit_message_text(
                    build_category_text(cat_key, total),
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            except Exception:
                pass
        return

    # ----- ইউজার: সব ফাইল একসাথে নেওয়া -----
    if data_str.startswith("send_all:"):
        cat_key = data_str.split(":", 1)[1]
        items = list(reversed(get_category_items(cat_key)))
        if not items:
            await query.message.reply_text("⚠️ এই ক্যাটাগরিতে কোনো ফাইল নেই।")
            return

        status_msg = await query.message.reply_text(
            f"⚡ <b>{html.escape(CATEGORIES[cat_key])}</b> থেকে {len(items)}টি ফাইল পাঠানো হচ্ছে...",
            parse_mode="HTML",
        )

        sent_ids = []
        for item in items:
            try:
                sent_msg = await send_stored_item(query.message.chat_id, item, context)
                if sent_msg:
                    sent_ids.append(sent_msg.message_id)
                await asyncio.sleep(0.35)
            except Exception as e:
                logger.error(f"Error sending item: {e}")

        try:
            await status_msg.delete()
        except Exception:
            pass

        minutes = get_auto_delete_minutes()
        if minutes > 0:
            notice = await query.message.reply_text(
                f"✅ <b>সব ফাইল পাঠানো হয়েছে!</b>\n"
                f"⏳ <b>{minutes} মিনিট</b> পর ফাইলগুলো অটোমেটিক ডিলিট হয়ে যাবে। দ্রুত সেভ করে নিন!",
                parse_mode="HTML",
            )
            sent_ids.append(notice.message_id)
            schedule_auto_delete(context.bot, query.message.chat_id, sent_ids, minutes)
        else:
            await query.message.reply_text("✅ <b>সব ফাইল পাঠানো হয়েছে!</b>", parse_mode="HTML")
        return

    # ================= এডমিন অ্যাকশন =================
    if not is_admin(user.id):
        await query.message.reply_text("⛔ আপনার এডমিন পারমিশন নেই!")
        return

    if data_str == "adm:home":
        context.user_data.pop("upload_category", None)
        context.user_data.pop("awaiting_timer", None)
        await query.edit_message_text(
            get_admin_panel_text(),
            parse_mode="HTML",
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
            f"📥 <b>{html.escape(CATEGORIES[cat_key])}</b>-এ আপলোড মোড চালু হয়েছে।\nএখন যেকোনো ফাইল বা টেক্সট পাঠান:",
            parse_mode="HTML",
            reply_markup=done_markup,
        )
        return

    if data_str == "adm:done_upload":
        context.user_data.pop("upload_category", None)
        await query.edit_message_text(
            get_admin_panel_text("✅ আপলোড শেষ হয়েছে!"),
            parse_mode="HTML",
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
            f"🗑️ <b>{html.escape(CATEGORIES[cat_key])}</b> (মোট {total}টি)\nডিলিট করতে ফাইলের ওপর ক্লিক করুন:",
            parse_mode="HTML",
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
            f"✅ ডিলিট হয়েছে!\n\n🗑️ <b>{html.escape(CATEGORIES[cat_key])}</b> (বাকি {total}টি):",
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if data_str == "adm:timer_menu":
        context.user_data["awaiting_timer"] = True
        minutes = get_auto_delete_minutes()
        await query.edit_message_text(
            f"⏱️ <b>অটো-ডিলিট টাইমার সেটিং</b>\n"
            f"━━━━━━━━━━━━━\n"
            f"বর্তমান সময়: <b>{format_timer_full(minutes)}</b>\n\n"
            f"নিচের বাটন থেকে সময় বেছে নিন অথবা সরাসরি মিনিট লিখে পাঠান (যেমন: <code>15</code>):",
            parse_mode="HTML",
            reply_markup=get_timer_markup(),
        )
        return

    if data_str.startswith("set_timer:"):
        minutes = int(data_str.split(":", 1)[1])
        data = load_data()
        data["auto_delete_minutes"] = minutes
        save_data(data)
        context.user_data.pop("awaiting_timer", None)

        await query.edit_message_text(
            get_admin_panel_text(f"✅ অটো-ডিলিট সময় <b>{format_timer_full(minutes)}</b> সেট করা হয়েছে!"),
            parse_mode="HTML",
            reply_markup=get_admin_menu_markup(),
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
