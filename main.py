import io
import os
import re
import time
import asyncio
import traceback

import aiohttp
import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

from preview import render_preview

load_dotenv()

# ══════════════════════════════════════════════
#  الإعدادات (من Environment Variables)
# ══════════════════════════════════════════════
TOKEN = os.getenv("TOKEN")
if not TOKEN:
    TOKEN = "ضع_التوكن_هنا"
MONGO_URI = os.getenv("MONGO_URI")


def env_int(name: str) -> int:
    """يقرأ رقم من المتغيرات، ويرجع 0 إذا كان فاضي أو غلط"""
    raw = (os.getenv(name) or "").strip()
    return int(raw) if raw.isdigit() else 0


EDIT_CHANNEL_ID = env_int("EDIT_CHANNEL_ID")            # روم أمر تعديل
LOG_CHANNEL_ID = env_int("LOG_CHANNEL_ID")              # روم اللوق
ZONE_TOP_ROLE_ID = env_int("ZONE_TOP_ROLE_ID")          # فاصل أعلى منطقة الرولات الخاصة
ZONE_BOTTOM_ROLE_ID = env_int("ZONE_BOTTOM_ROLE_ID")    # فاصل أسفل المنطقة
MAX_NAME_LEN = 32
BANNED_WORDS = [w.strip().lower() for w in os.getenv("BANNED_WORDS", "").split(",") if w.strip()]
BRAND_COLOR = 0xA3A1D1

# صاحب البوت : مسموح له بكل شيء (يتجاوز القيود والكولداون وشرط التاق وحد المشاركة)
OWNER_IDS = {912349519990095892}

# نمط اللوحة: v2 = بطاقة حديثة (Components V2)  |  embed = إيمبد (النمط القديم)
# للتبديل غيّر المتغير PANEL_STYLE في Render (v2 أو embed) واحفظ
PANEL_STYLE = (os.getenv("PANEL_STYLE") or "v2").strip().lower()
V2 = (PANEL_STYLE != "embed" and hasattr(discord.ui, "LayoutView")
      and hasattr(discord.ui, "MediaGallery") and hasattr(discord, "MediaGalleryItem"))
IMAGE_NAME = "preview.png"
IMAGE_URL = f"attachment://{IMAGE_NAME}"
BaseView = discord.ui.LayoutView if V2 else discord.ui.View
GRADIENT_SUPPORTED = hasattr(discord.Role, "secondary_colour")  # التدرج يحتاج discord.py 2.6 أو أعلى

# صلاحيات خطيرة: أي رول فيها ما ينربط ولا ينعدل
DANGEROUS = discord.Permissions(
    administrator=True, manage_guild=True, manage_roles=True, manage_channels=True,
    manage_webhooks=True, manage_messages=True, kick_members=True, ban_members=True,
    mention_everyone=True, moderate_members=True,
)

PRESET_COLORS = [
    ("بنفسجي راف", "A3A1D1"), ("أحمر", "E74C3C"), ("برتقالي", "E67E22"),
    ("ذهبي", "F1C40F"), ("أخضر", "2ECC71"), ("تركوازي", "1ABC9C"),
    ("أزرق", "3498DB"), ("بنفسجي غامق", "9B59B6"), ("وردي", "FF6FA8"),
    ("أبيض", "FFFFFF"), ("أسود", "010101"),
]

# شرط تاق السيرفر (من Environment Variables)
# TAG_ENFORCE : off = متوقف | log = تسجيل فقط بدون منع أو سحب (للتجربة) | on = تطبيق كامل
TAG_ENFORCE = (os.getenv("TAG_ENFORCE") or "log").strip().lower()
TAG_SWEEP_MINUTES = env_int("TAG_SWEEP_MINUTES") or 10   # كل كم دقيقة يفحص البوت التاق
TAG_SUPPORTED = hasattr(discord.User, "primary_guild")   # يحتاج discord.py 2.6 أو أعلى


def env_ids(name: str) -> set:
    """يقرأ قائمة آيديات مفصولة بفاصلة"""
    return {int(x) for x in (os.getenv(name) or "").replace(" ", "").split(",") if x.isdigit()}


# إنشاء الرول الخاص من التكت (من Environment Variables)
TICKET_ADMIN_ROLE_IDS = env_ids("TICKET_ADMIN_ROLE_IDS")   # رولات أدمن التكت اللي يقدرون يستخدمون الأمر
TICKET_CATEGORY_IDS = env_ids("TICKET_CATEGORY_IDS")       # كاتيجوري التكتات (اختياري)
TICKET_NAME_PREFIXES = [p.strip().lower() for p in (os.getenv("TICKET_NAME_PREFIXES") or "ticket,تكت,تذكرة").split(",") if p.strip()]

# حالة البوت (Watching وغيرها) من Environment Variables
STATUS_TEXT = (os.getenv("STATUS_TEXT") or "").strip()          # النص (فاضي = بدون حالة)
STATUS_TYPE = (os.getenv("STATUS_TYPE") or "watching").strip().lower()   # watching / playing / listening / competing / custom
STATUS_STATE = (os.getenv("STATUS_STATE") or "online").strip().lower()   # online / idle / dnd / invisible


def make_presence():
    states = {
        "online": discord.Status.online, "idle": discord.Status.idle,
        "dnd": discord.Status.dnd, "invisible": discord.Status.invisible,
    }
    status = states.get(STATUS_STATE, discord.Status.online)
    if not STATUS_TEXT:
        return None, status
    if STATUS_TYPE == "custom":
        return discord.CustomActivity(name=STATUS_TEXT), status
    types = {
        "watching": discord.ActivityType.watching, "playing": discord.ActivityType.playing,
        "listening": discord.ActivityType.listening, "competing": discord.ActivityType.competing,
    }
    activity = discord.Activity(type=types.get(STATUS_TYPE, discord.ActivityType.watching), name=STATUS_TEXT)
    return activity, status


ACTIVITY, PRESENCE = make_presence()

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
bot = commands.Bot(command_prefix="\u200b!", intents=intents, help_command=None,
                   activity=ACTIVITY, status=PRESENCE)

mongo = AsyncIOMotorClient(MONGO_URI)
links = mongo["rav_roles"]["links"]
shares = mongo["rav_roles"]["shares"]  # {guild_id, role_id, owner_id, user_id}
MAX_SHARES = 2  # _id = "guild:user" -> {guild_id, user_id, role_id}
tag_state = mongo["rav_roles"]["tag_state"]  # {_id, guild_id, user_id, roles, shared, at} رولات انسحبت بسبب التاق

cooldowns: dict[int, float] = {}


def on_cooldown(uid: int, sec: float = 4.0) -> bool:
    if uid in OWNER_IDS:
        return False  # صاحب البوت بدون كولداون
    now = time.monotonic()
    if now - cooldowns.get(uid, 0) < sec:
        return True
    cooldowns[uid] = now
    return False


# ══════════════════════════════════════════════
#  دوال مساعدة
# ══════════════════════════════════════════════
def can_icons(guild: discord.Guild) -> bool:
    return guild.premium_tier >= 2 or "ROLE_ICONS" in guild.features


def check_role(guild: discord.Guild, role: discord.Role):
    """يرجع نص الخطأ، أو None إذا الرول سليم"""
    if role.is_default() or role.managed:
        return "هذا الرول ما ينفع يتعدل (رول أساسي أو تابع لبوت)"
    if role >= guild.me.top_role:
        return "رول البوت لازم يكون **فوق** هذا الرول"
    if role.permissions.value & DANGEROUS.value:
        return "هذا الرول فيه صلاحيات إدارية، ما أقدر أسمح بتعديله"
    if ZONE_TOP_ROLE_ID and ZONE_BOTTOM_ROLE_ID:
        top = guild.get_role(ZONE_TOP_ROLE_ID)
        bottom = guild.get_role(ZONE_BOTTOM_ROLE_ID)
        if top and bottom and not (bottom.position < role.position < top.position):
            return "هذا الرول خارج منطقة الرولات الخاصة"
    return None


async def get_user_roles(member: discord.Member):
    """يرجع (قائمة الرولات المربوطة الصالحة، رسالة خطأ)"""
    gate = await tag_gate(member)  # شرط تاق السيرفر
    if gate:
        return [], gate
    seen, roles = set(), []
    total = 0
    async for d in links.find({"guild_id": member.guild.id, "user_id": member.id}):
        total += 1
        rid = d["role_id"]
        if rid in seen:
            continue
        seen.add(rid)
        role = member.guild.get_role(rid)
        if role and role in member.roles and not check_role(member.guild, role):
            roles.append(role)
    if not roles:
        if total == 0:
            return [], "ما عندك رول خاص مربوط اشتر رول بـ **50 نقطة** وكلم الإدارة"
        return [], "رولاتك الخاصة مو موجودة عندك حالياً أو غير مسموح بتعديلها كلم الإدارة"
    roles.sort(key=lambda r: -r.position)
    return roles, None


_AR_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ـ": None})


def normalize_ar(text: str) -> str:
    """يوحّد الحروف العربية ويشيل التشكيل عشان الفلتر ما ينخدع"""
    text = re.sub(r"[\u064B-\u065F\u0670]", "", text)
    return text.translate(_AR_MAP).lower()


def validate_name(name: str):
    name = name.strip()
    if not name:
        return None, "الاسم فاضي"
    if len(name) > MAX_NAME_LEN:
        return None, f"الاسم طويل، الحد الأقصى {MAX_NAME_LEN} حرف"
    if re.search(r"[@<>]|https?://|discord\.gg", name, re.I):
        return None, "الاسم فيه رموز أو روابط ممنوعة"
    low = normalize_ar(name)
    tokens = set(re.findall(r"\w+", low))
    for w in BANNED_WORDS:
        w = normalize_ar(w)
        if not w:
            continue
        # الكلمة القصيرة (3 حروف أو أقل) تنمنع فقط لو جات لحالها، عشان ما تمنع أسماء عادية
        if len(w) <= 3:
            if w in tokens:
                return None, "الاسم يحتوي كلمة ممنوعة"
        elif w in low:
            return None, "الاسم يحتوي كلمة ممنوعة"
    return name, None


def parse_hex(text: str):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", text.strip())
    if not m:
        return None
    value = int(m.group(1), 16)
    return value if value != 0 else 0x010101  # 000000 في ديسكورد = بدون لون


def can_gradient(guild: discord.Guild) -> bool:
    return GRADIENT_SUPPORTED and "ENHANCED_ROLE_COLORS" in guild.features


def role_color_text(role: discord.Role) -> str:
    """نص لون الرول (لون واحد أو لونين)"""
    if not role.color.value:
        return "افتراضي"
    text = f"#{role.color.value:06X}"
    second = getattr(role, "secondary_colour", None)
    if second is not None:
        text += f" + #{second.value:06X}"
    return text


def role_icon_text(role: discord.Role) -> str:
    if role.icon:
        return "صورة مخصصة"
    if role.unicode_emoji:
        return role.unicode_emoji
    return "بدون"


async def safe_edit(role: discord.Role, member: discord.Member, **kwargs):
    gate = await tag_gate(member)  # شرط تاق السيرفر
    if gate:
        return None, gate
    err = check_role(role.guild, role)
    if err:
        return None, err
    try:
        new_role = await role.edit(reason=f"تعديل رول خاص بواسطة {member} ({member.id})", **kwargs)
        return new_role, None
    except discord.Forbidden:
        return None, "ما عندي صلاحية أعدل هذا الرول"
    except discord.HTTPException as e:
        return None, f"ديسكورد رفض التعديل : {e.text or e.status}"


async def send_log(guild, member, role, what, before, after):
    ch = guild.get_channel(LOG_CHANNEL_ID)
    if not ch:
        return
    e = discord.Embed(title="تعديل رول خاص", color=role.color if role.color.value else BRAND_COLOR,
                      timestamp=discord.utils.utcnow())
    e.add_field(name="العضو", value=f"{member.mention} (`{member.id}`)", inline=True)
    e.add_field(name="الرول", value=role.mention, inline=True)
    e.add_field(name="التعديل", value=what, inline=True)
    e.add_field(name="قبل", value=str(before), inline=True)
    e.add_field(name="بعد", value=str(after), inline=True)
    try:
        await ch.send(embed=e)
    except discord.HTTPException:
        pass


async def shares_for(guild: discord.Guild, role: discord.Role):
    """الأعضاء اللي انعطوا الرول فعلياً (ينظف المشاركات القديمة تلقائياً)"""
    out = []
    async for d in shares.find({"guild_id": guild.id, "role_id": role.id}):
        m = guild.get_member(d["user_id"])
        if m and role in m.roles:
            out.append(m)
        else:
            await shares.delete_one({"_id": d["_id"]})
    return out


def holders_for(role: discord.Role, owner_id: int) -> list:
    """كل اللي عندهم الرول فعلياً غير صاحبه (بدون البوتات)، حتى القدامى قبل النظام"""
    return [m for m in role.members if not m.bot and m.id != owner_id]


async def send_share_log(guild, owner, role, target, result):
    ch = guild.get_channel(LOG_CHANNEL_ID)
    if not ch:
        return
    e = discord.Embed(title="مشاركة رول خاص", color=role.color if role.color.value else BRAND_COLOR,
                      timestamp=discord.utils.utcnow())
    e.add_field(name="صاحب الرول", value=f"{owner.mention} (`{owner.id}`)", inline=True)
    e.add_field(name="الرول", value=role.mention, inline=True)
    e.add_field(name="الشخص", value=f"{target.mention} (`{target.id}`)" if target else "غير محدد", inline=True)
    e.add_field(name="النتيجة", value=result, inline=False)
    try:
        await ch.send(embed=e)
    except discord.HTTPException:
        pass


# ══════════════════════════════════════════════
#  شرط تاق السيرفر
#  بدون التاق : ما يقدر يتحكم برولاته الخاصة
#  لما يشيل التاق : تنسحب رولاته المربوطة (ورولات اللي شاركها معهم)
#  لما يرجع التاق : ترجع له تلقائياً
# ══════════════════════════════════════════════
TAG_MSG = "حط تاق السيرفر للتحكم برولك الخاص"
TAG_DM = (
    "مرحبا\n"
    "نود ابلاغك بأن تم سحب جميع رولاتك الخاصه بسبب ازالة تاق السيرفر من حسابك\n"
    "من ضمن شروط الرول الخاص في راف وضع التاق\n"
    "في حال تم وضع التاق في حسابك مره اخرى سيتم ارجاع جميع رولاتك الخاصه بشكل تلقائي\n"
    "**by Rav**"
)  # الرسالة الخاصة اللي توصل العضو بعد سحب رولاته
tag_locks: dict[int, asyncio.Lock] = {}
tag_logged: set[int] = set()  # أعضاء سُجّل لهم تنبيه في وضع log (عشان ما يتكرر)


def tag_mode() -> str:
    """off = متوقف | log = تسجيل فقط | on = تطبيق كامل"""
    if not TAG_SUPPORTED:
        return "off"
    return TAG_ENFORCE if TAG_ENFORCE in ("off", "log", "on") else "log"


def member_has_tag(member) -> bool:
    """هل العضو معروض عنده تاق هذا السيرفر"""
    pg = getattr(member, "primary_guild", None)
    if pg is None:
        pg = getattr(getattr(member, "_user", None), "primary_guild", None)
    return bool(pg and pg.id == member.guild.id and pg.identity_enabled)


async def fetch_fresh(guild: discord.Guild, user_id: int):
    """يجيب بيانات العضو من ديسكورد مباشرة (مو من الذاكرة)"""
    try:
        return await guild.fetch_member(user_id)
    except discord.HTTPException:
        return None


async def send_tag_log(guild, member, title, result, roles=None, shared=None):
    ch = guild.get_channel(LOG_CHANNEL_ID)
    if not ch:
        return
    e = discord.Embed(title=title, color=BRAND_COLOR, timestamp=discord.utils.utcnow())
    e.add_field(name="العضو", value=f"{member.mention} (`{member.id}`)", inline=True)
    if roles:
        e.add_field(name="الرولات", value=" ".join(r.mention for r in roles)[:1000], inline=True)
    if shared:
        e.add_field(name="الأشخاص المشاركين", value=" ".join(shared)[:1000], inline=False)
    e.add_field(name="النتيجة", value=result, inline=False)
    try:
        await ch.send(embed=e)
    except discord.HTTPException:
        pass


async def tag_strip(guild: discord.Guild, member: discord.Member, held: list):
    """يسحب الرولات المربوطة من العضو ومن اللي شاركها معهم، ويحفظها عشان ترجع"""
    key = f"{guild.id}:{member.id}"
    held_ids = [r.id for r in held]
    shared_docs = [d async for d in shares.find({"guild_id": guild.id, "role_id": {"$in": held_ids}})]

    old = await tag_state.find_one({"_id": key}) or {}
    all_roles = sorted(set(old.get("roles", [])) | set(held_ids))
    all_shared = {(s["role_id"], s["user_id"]) for s in old.get("shared", [])}
    all_shared |= {(d["role_id"], d["user_id"]) for d in shared_docs}
    await tag_state.update_one(
        {"_id": key},
        {"$set": {"guild_id": guild.id, "user_id": member.id, "roles": all_roles,
                  "shared": [{"role_id": r, "user_id": u} for r, u in sorted(all_shared)],
                  "at": discord.utils.utcnow()}},
        upsert=True,
    )

    problems = []
    try:
        await member.remove_roles(*held, reason="سحب الرولات الخاصة لأن تاق السيرفر انشال")
    except discord.HTTPException:
        problems.append("فشل سحب الرولات من صاحبها")

    dm_failed = False
    if not problems:  # انسحبت الرولات من صاحبها : نرسل له الرسالة الخاصة
        try:
            await member.send(TAG_DM)
        except discord.HTTPException:
            dm_failed = True  # الخاص مقفل

    shared_names = []
    for d in shared_docs:
        role, target = guild.get_role(d["role_id"]), guild.get_member(d["user_id"])
        if role and target and role in target.roles:
            try:
                await target.remove_roles(role, reason="سحب رول مشترك لأن صاحبه شال تاق السيرفر")
                shared_names.append(target.mention)
            except discord.HTTPException:
                problems.append(f"فشل سحب الرول من {target.mention}")

    if not problems:
        await shares.delete_many({"guild_id": guild.id, "role_id": {"$in": held_ids}})
    result = "تم سحب الرولات" if not problems else "تم السحب جزئياً : " + " | ".join(problems)
    if dm_failed:
        result += " | ما قدرت أرسل له رسالة خاصة"
    await send_tag_log(guild, member, "سحب رولات بسبب التاق", result, roles=held, shared=shared_names)


async def tag_restore(guild: discord.Guild, member: discord.Member):
    """يرجع للعضو رولاته (ورولات اللي شاركها معهم) بعد ما يرجع التاق"""
    key = f"{guild.id}:{member.id}"
    doc = await tag_state.find_one({"_id": key})
    if not doc:
        return
    await tag_state.delete_one({"_id": key})

    given, shared_names = [], []
    for rid in doc.get("roles", []):
        role = guild.get_role(rid)
        still_linked = await links.find_one({"guild_id": guild.id, "role_id": rid, "user_id": member.id})
        if role is None or not still_linked:
            continue
        if role not in member.roles:
            try:
                await member.add_roles(role, reason="إرجاع الرول الخاص بعد ما رجع تاق السيرفر")
            except discord.HTTPException:
                continue
        given.append(role)

    given_ids = {r.id for r in given}
    for s in doc.get("shared", []):
        role, target = guild.get_role(s["role_id"]), guild.get_member(s["user_id"])
        if role is None or target is None or role.id not in given_ids:
            continue
        if role not in target.roles:
            try:
                await target.add_roles(role, reason="إرجاع الرول المشترك بعد ما رجع تاق صاحبه")
            except discord.HTTPException:
                continue
        await shares.update_one(
            {"guild_id": guild.id, "role_id": role.id, "user_id": target.id},
            {"$set": {"owner_id": member.id}},
            upsert=True,
        )
        shared_names.append(target.mention)

    await send_tag_log(guild, member, "إرجاع رولات بعد التاق", "تم إرجاع الرولات", roles=given, shared=shared_names)


async def tag_reconcile(guild: discord.Guild, user_id: int):
    """يفحص عضو واحد من ديسكورد مباشرة ويسحب أو يرجع حسب التاق"""
    mode = tag_mode()
    if mode == "off" or user_id in OWNER_IDS:
        return
    lock = tag_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        linked = [d async for d in links.find({"guild_id": guild.id, "user_id": user_id})]
        pending = await tag_state.find_one({"_id": f"{guild.id}:{user_id}"})
        if not linked and not pending:
            return
        fresh = await fetch_fresh(guild, user_id)
        if fresh is None:
            return  # فشل الجلب أو العضو طلع : ما نسوي شيء

        if member_has_tag(fresh):
            tag_logged.discard(user_id)
            if pending and mode == "on":
                await tag_restore(guild, fresh)
            return

        held = []
        for d in linked:
            role = guild.get_role(d["role_id"])
            if role and role in fresh.roles and role < guild.me.top_role and role not in held:
                held.append(role)
        if not held:
            return

        if mode == "log":
            if user_id not in tag_logged:
                tag_logged.add(user_id)
                await send_tag_log(guild, fresh, "وضع التجربة : كان بينسحب", "ما انسحب شيء لأن TAG_ENFORCE على log",
                                   roles=held)
            return
        await tag_strip(guild, fresh, held)


async def tag_gate(member: discord.Member):
    """يرجع نص المنع إذا العضو ما حاط التاق، أو None إذا مسموح"""
    if tag_mode() != "on" or member.id in OWNER_IDS:
        return None
    if not await links.find_one({"guild_id": member.guild.id, "user_id": member.id}):
        return None
    fresh = await fetch_fresh(member.guild, member.id) or member
    if not member_has_tag(fresh):
        return TAG_MSG
    if await tag_state.find_one({"_id": f"{member.guild.id}:{member.id}"}):
        async with tag_locks.setdefault(member.id, asyncio.Lock()):
            await tag_restore(member.guild, fresh)
        return "تم إرجاع رولاتك الخاصة، اكتب تعديل مرة ثانية"
    return None


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if tag_mode() == "off":
        return
    await tag_reconcile(after.guild, after.id)


async def tag_sweep():
    for guild in bot.guilds:
        ids = set(await links.distinct("user_id", {"guild_id": guild.id}))
        ids |= set(await tag_state.distinct("user_id", {"guild_id": guild.id}))
        for uid in ids:
            await tag_reconcile(guild, uid)
            await asyncio.sleep(0.4)  # عشان ما نضغط على ديسكورد


async def tag_sweep_loop():
    await bot.wait_until_ready()
    await asyncio.sleep(20)
    while not bot.is_closed():
        if tag_mode() != "off":
            try:
                await tag_sweep()
            except Exception as e:
                print(f"فشل فحص التاق : {e}")
        await asyncio.sleep(TAG_SWEEP_MINUTES * 60)


async def fetch_twemoji(char: str):
    """يجيب صورة الإيموجي العادي (للمعاينة)"""
    code = "-".join(f"{ord(c):x}" for c in char if ord(c) != 0xFE0F)
    url = f"https://cdn.jsdelivr.net/gh/jdecked/twemoji@latest/assets/72x72/{code}.png"
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, timeout=aiohttp.ClientTimeout(total=3)) as r:
                if r.status == 200:
                    return await r.read()
    except Exception:
        pass
    return None


async def make_preview(member: discord.Member, role: discord.Role):
    """يولّد صورة المعاينة، ويرجع None لو تأخرت أو فشلت (اللوحة تشتغل بدونها)"""
    async def build():
        avatar = icon = None
        try:
            avatar = await member.display_avatar.replace(size=128, format="png").read()
        except Exception:
            pass
        try:
            if role.icon:
                icon = await role.icon.read()
            elif role.unicode_emoji:
                icon = await fetch_twemoji(role.unicode_emoji)
        except Exception:
            pass
        return await asyncio.to_thread(render_preview, role.name, role.color.value, member.display_name, avatar, icon)

    try:
        return await asyncio.wait_for(build(), timeout=2.5)
    except Exception as e:
        print(f"فشل توليد المعاينة : {e}")
        return None


def send_kwargs(payload: dict) -> dict:
    """يحوّل بيانات التعديل لبيانات إرسال (attachments -> files)"""
    kw = dict(payload)
    atts = kw.pop("attachments", None)
    if atts:
        kw["files"] = atts
    return kw


def panel_embed(role: discord.Role, total: int = 1, thumb: bool = True) -> discord.Embed:
    desc = "عدّل رولك بنفسك من القائمة تحت، والمعاينة تتحدث مباشرة"
    if total > 1:
        desc += f"\nعندك **{total}** رولات خاصة، اختر الرول من القائمة الأولى"
    e = discord.Embed(
        title="لوحة تحكم رولك الخاص",
        description=desc,
        color=role.color if role.color.value else BRAND_COLOR,
    )
    e.add_field(name="الاسم", value=role.mention, inline=True)
    e.add_field(name="اللون", value=f"`{role_color_text(role)}`", inline=True)
    e.add_field(name="الأيقونة", value=role_icon_text(role), inline=True)
    if role.icon and thumb:
        e.set_thumbnail(url=role.icon.url)
    if not can_icons(role.guild):
        e.set_footer(text="الأيقونات غير متاحة حالياً في السيرفر")
    return e


# ══════════════════════════════════════════════
#  اللوحة (كلها قوائم منسدلة)
# ══════════════════════════════════════════════
def build_container(embed: discord.Embed, selects: list, image: bool = False):
    """يحوّل الإيمبد + القوائم إلى بطاقة Components V2"""
    ui = discord.ui
    head = []
    if embed.title:
        head.append(f"## {embed.title}")
    if embed.description:
        head.append(embed.description)
    head_text = ui.TextDisplay("\n".join(head)) if head else None
    info_text = None
    if embed.fields:
        info_text = ui.TextDisplay("\n".join(f"**{f.name} :** {f.value}" for f in embed.fields))

    items = []
    if image:
        items.append(ui.MediaGallery(discord.MediaGalleryItem(IMAGE_URL)))
    thumb = embed.thumbnail.url if embed.thumbnail else None
    if thumb and (head_text or info_text):
        items.append(ui.Section(*[t for t in (head_text, info_text) if t], accessory=ui.Thumbnail(thumb)))
    else:
        if head_text:
            items.append(head_text)
        if info_text:
            items.append(ui.Separator())
            items.append(info_text)
    if embed.footer and embed.footer.text:
        items.append(ui.TextDisplay(f"-# {embed.footer.text}"))
    if selects:
        items.append(ui.Separator())
        for sel in selects:
            items.append(ui.ActionRow(sel))
    return ui.Container(*items, accent_colour=embed.colour)


class Screen(BaseView):
    """شاشة تعرض إيمبد (نمط embed) أو بطاقة (نمط v2) مع القوائم وصورة المعاينة"""

    def show(self, embed: discord.Embed, selects: list, image: bool = False):
        self.clear_items()
        self.embed = embed
        self.has_image = image
        if V2:
            self.add_item(build_container(embed, list(selects), image))
        else:
            if image:
                embed.set_image(url=IMAGE_URL)
            for sel in selects:
                self.add_item(sel)

    def payload(self) -> dict:
        d = {"view": self} if V2 else {"embed": self.embed, "view": self}
        if not self.has_image:
            d["attachments"] = []  # يشيل أي صورة قديمة من الرسالة
        return d


class StaticScreen(Screen):
    """شاشة بدون قوائم (رسائل الطلب والإغلاق)"""

    def __init__(self, embed: discord.Embed, image: bool = False):
        super().__init__(timeout=None)
        self.show(embed, [], image)

    def payload(self) -> dict:
        d = {"view": self} if V2 else {"embed": self.embed, "view": None}
        if not self.has_image:
            d["attachments"] = []
        return d


class NameModal(discord.ui.Modal, title="تغيير اسم الرول"):
    new_name = discord.ui.TextInput(label="الاسم الجديد", min_length=1, max_length=MAX_NAME_LEN)

    def __init__(self, panel, role):
        super().__init__()
        self.panel = panel
        self.role = role
        self.new_name.default = role.name

    async def on_submit(self, interaction: discord.Interaction):
        name, err = validate_name(self.new_name.value)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        if on_cooldown(interaction.user.id):
            return await interaction.response.send_message("هدّي شوي وجرب مرة ثانية", ephemeral=True)
        before = self.role.name
        await interaction.response.defer()  # رد فوري عشان ما تنتهي مهلة الـ 3 ثواني
        new_role, err = await safe_edit(self.role, interaction.user, name=name)
        if err:
            return await interaction.followup.send(err, ephemeral=True)
        payload = await self.panel.render(interaction.user, new_role)
        await interaction.edit_original_response(**payload)
        await send_log(interaction.guild, interaction.user, new_role, "الاسم", before, name)


class HexModal(discord.ui.Modal, title="لون مخصص (HEX)"):
    code = discord.ui.TextInput(label="كود اللون", placeholder="#A3A1D1", min_length=6, max_length=7)
    code2 = discord.ui.TextInput(label="اللون الثاني (اختياري للتدرج)", placeholder="#FF6FA8",
                                 min_length=6, max_length=7, required=False)

    def __init__(self, panel, role):
        super().__init__()
        self.panel = panel
        self.role = role

    async def on_submit(self, interaction: discord.Interaction):
        value = parse_hex(self.code.value)
        if value is None:
            return await interaction.response.send_message("كود غير صحيح، مثال : `#A3A1D1`", ephemeral=True)
        value2 = None
        if self.code2.value.strip():
            value2 = parse_hex(self.code2.value)
            if value2 is None:
                return await interaction.response.send_message("كود اللون الثاني غير صحيح، مثال : `#FF6FA8`",
                                                               ephemeral=True)
            if not can_gradient(interaction.guild):
                return await interaction.response.send_message("اللونين غير متاحة حالياً في السيرفر", ephemeral=True)
        await apply_color(interaction, self.panel, self.role, value, value2)


async def apply_color(interaction, panel, role, value: int, value2: int | None = None):
    if on_cooldown(interaction.user.id):
        return await interaction.response.send_message("هدّي شوي وجرب مرة ثانية", ephemeral=True)
    before = role_color_text(role)
    kwargs = {"colour": discord.Colour(value)}
    if can_gradient(interaction.guild):
        # None = يشيل التدرج ويرجع لون واحد
        kwargs["secondary_colour"] = None if value2 is None else discord.Colour(value2)
    await interaction.response.defer()
    new_role, err = await safe_edit(role, interaction.user, **kwargs)
    if err:
        return await interaction.followup.send(err, ephemeral=True)
    payload = await panel.render(interaction.user, new_role)
    await interaction.edit_original_response(**payload)
    after = f"#{value:06X}" + ("" if value2 is None else f" + #{value2:06X}")
    await send_log(interaction.guild, interaction.user, new_role, "اللون", before, after)


class ColorView(Screen):
    def __init__(self, panel, role, embed):
        super().__init__(timeout=300)
        self.panel = panel
        self.role = role
        options = [discord.SelectOption(label=n, value=h, description=f"#{h}") for n, h in PRESET_COLORS]
        options.append(discord.SelectOption(label="كود HEX مخصص", value="hex", description="اكتب كود لونك بنفسك"))
        options.append(discord.SelectOption(label="رجوع", value="back", description="الرجوع للوحة الرئيسية"))
        sel = discord.ui.Select(placeholder="اختر اللون المناسب لك", options=options)
        sel.callback = self.on_select
        self.show(embed, [sel], panel.image is not None)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.panel.owner_id:
            await interaction.response.send_message("هذي اللوحة مو لك", ephemeral=True)
            return False
        return True

    async def on_select(self, interaction: discord.Interaction):
        value = interaction.data["values"][0]
        if value == "back":
            await interaction.response.defer()
            payload = await self.panel.render(interaction.user)
            return await interaction.edit_original_response(**payload)
        if value == "hex":
            return await interaction.response.send_modal(HexModal(self.panel, self.role))
        await apply_color(interaction, self.panel, self.role, int(value, 16))


class WithdrawView(Screen):
    def __init__(self, panel, role, members: list, embed):
        super().__init__(timeout=300)
        self.panel = panel
        self.role = role
        options = [
            discord.SelectOption(label=m.display_name[:100], value=str(m.id), description=f"@{m.name}"[:100])
            for m in members[:24]
        ]
        options.append(discord.SelectOption(label="رجوع", value="back", description="الرجوع للوحة الرئيسية"))
        sel = discord.ui.Select(placeholder="اختر الشخص اللي تبي تسحب منه الرول", options=options)
        sel.callback = self.on_select
        self.show(embed, [sel], panel.image is not None)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.panel.owner_id:
            await interaction.response.send_message("هذي اللوحة مو لك", ephemeral=True)
            return False
        return True

    async def on_select(self, interaction: discord.Interaction):
        value = interaction.data["values"][0]
        if value == "back":
            await interaction.response.defer()
            payload = await self.panel.render(interaction.user)
            return await interaction.edit_original_response(**payload)

        if on_cooldown(interaction.user.id):
            return await interaction.response.send_message("هدّي شوي وجرب مرة ثانية", ephemeral=True)

        await interaction.response.defer()
        role = self.role
        target = interaction.guild.get_member(int(value))
        owned = await links.find_one({"guild_id": interaction.guild.id, "role_id": role.id, "user_id": interaction.user.id})
        if not owned or int(value) == interaction.user.id:
            note = "ما تقدر تسحب هذا الرول"
        elif target is None or role not in target.roles:
            await shares.delete_many({"guild_id": interaction.guild.id, "role_id": role.id, "user_id": int(value)})
            note = "هذا الشخص ما عنده الرول أصلاً"
        else:
            try:
                await target.remove_roles(role, reason=f"سحب رول خاص بواسطة {interaction.user} ({interaction.user.id})")
            except discord.HTTPException:
                await send_share_log(interaction.guild, interaction.user, role, target,
                                     "فشل السحب (صلاحيات أو ترتيب)")
                note = "ما قدرت أسحب الرول، كلم الإدارة"
            else:
                await shares.delete_many({"guild_id": interaction.guild.id, "role_id": role.id, "user_id": target.id})
                left = len([m for m in holders_for(role, interaction.user.id) if m.id != target.id])
                await send_share_log(interaction.guild, interaction.user, role, target,
                                     f"تم السحب (باقي مع الرول : {left})")
                note = f"✅ تم سحب الرول {role.mention} من {target.mention}"

        payload = await self.panel.render(interaction.user, note=note)
        await interaction.edit_original_response(**payload)


class PanelView(Screen):
    def __init__(self, guild: discord.Guild, owner_id: int, roles: list):
        super().__init__(timeout=300)
        self.guild = guild
        self.owner_id = owner_id
        self.message: discord.Message | None = None  # للرسائل العامة فقط (تنحذف بعد الانتهاء)
        self.selected_id = roles[0].id
        self.image: bytes | None = None  # صورة المعاينة الحالية
        self.rebuild(roles)

    def rebuild(self, roles: list, note: str | None = None):
        role = next((r for r in roles if r.id == self.selected_id), roles[0])
        self.selected_id = role.id
        selects = []
        if len(roles) > 1:
            opts = [
                discord.SelectOption(label=r.name[:100], value=str(r.id), default=(r.id == self.selected_id))
                for r in roles[:25]
            ]
            pick = discord.ui.Select(placeholder="اختر الرول الذي تريد تعديله", options=opts)
            pick.callback = self.on_pick
            selects.append(pick)

        options = [
            discord.SelectOption(label="تغيير الاسم", value="name", description="عدّل اسم رولك"),
            discord.SelectOption(label="تغيير اللون", value="color", description="ألوان جاهزة أو كود HEX"),
        ]
        if can_icons(self.guild):
            options.append(discord.SelectOption(label="تغيير الأيقونة", value="icon",
                                                description="صورة أو إيموجي بجانب اسم الرول"))
        options.append(discord.SelectOption(label="مشاركة الرول", value="share",
                                            description="اعطِ رولك لشخصين كحد أقصى"))
        options.append(discord.SelectOption(label="سحب الرول", value="withdraw",
                                            description="اسحب رولك من شخص أعطيته إياه"))
        options.append(discord.SelectOption(label="إعادة ضبط", value="reset",
                                            description="يرجع اللون الافتراضي ويشيل الأيقونة"))
        options.append(discord.SelectOption(label="إغلاق", value="close", description="إغلاق اللوحة"))
        main = discord.ui.Select(placeholder="اختر ما تريد تعديله", options=options)
        main.callback = self.on_main
        selects.append(main)

        has_image = self.image is not None
        embed = panel_embed(role, len(roles), thumb=not has_image)
        if note:
            embed.description = note
        self.show(embed, selects, has_image)

    async def render(self, member: discord.Member, updated: discord.Role | None = None, note: str | None = None):
        """يحدّث اللوحة ويرجع بيانات الإرسال (kwargs)"""
        roles, err = await get_user_roles(member)
        if updated:
            roles = [updated if r.id == updated.id else r for r in roles]
        if not roles:
            return StaticScreen(discord.Embed(description=err, color=BRAND_COLOR)).payload()
        role = next((r for r in roles if r.id == self.selected_id), roles[0])
        self.selected_id = role.id
        self.image = await make_preview(member, role)
        self.rebuild(roles, note)
        return self.payload()

    def payload(self) -> dict:
        d = super().payload()
        if self.image:
            d["attachments"] = [discord.File(io.BytesIO(self.image), filename=IMAGE_NAME)]
        return d

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("هذي اللوحة مو لك، اكتب `تعديل` عشان تفتح لوحتك", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass

    async def on_pick(self, interaction: discord.Interaction):
        self.selected_id = int(interaction.data["values"][0])
        await interaction.response.defer()
        payload = await self.render(interaction.user)
        await interaction.edit_original_response(**payload)

    async def on_main(self, interaction: discord.Interaction):
        choice = interaction.data["values"][0]

        if choice == "close":
            if self.message:
                await interaction.response.defer()
                try:
                    await self.message.delete()
                except discord.HTTPException:
                    pass
            else:
                await interaction.response.edit_message(
                    **StaticScreen(discord.Embed(description="تم إغلاق اللوحة", color=BRAND_COLOR)).payload())
            return self.stop()

        roles, err = await get_user_roles(interaction.user)
        if err:
            return await interaction.response.send_message(err, ephemeral=True)
        role = next((r for r in roles if r.id == self.selected_id), roles[0])
        self.selected_id = role.id

        if choice == "name":
            return await interaction.response.send_modal(NameModal(self, role))

        if choice == "color":
            return await interaction.response.edit_message(
                **ColorView(self, role, panel_embed(role, len(roles), thumb=self.image is None)).payload())

        if choice == "reset":
            if on_cooldown(interaction.user.id):
                return await interaction.response.send_message("هدّي شوي وجرب مرة ثانية", ephemeral=True)
            before = role_color_text(role) + " + " + role_icon_text(role)
            kwargs = {"colour": discord.Colour.default()}
            if can_gradient(interaction.guild):
                kwargs["secondary_colour"] = None
            if can_icons(interaction.guild):
                kwargs["display_icon"] = None
            await interaction.response.defer()
            new_role, err = await safe_edit(role, interaction.user, **kwargs)
            if err:
                return await interaction.followup.send(err, ephemeral=True)
            payload = await self.render(interaction.user, new_role)
            await interaction.edit_original_response(**payload)
            return await send_log(interaction.guild, interaction.user, new_role,
                                  "إعادة ضبط (اللون والأيقونة)", before, "افتراضي")

        if choice == "withdraw":
            members = holders_for(role, interaction.user.id)
            if not members:
                return await interaction.response.send_message("ما أحد عنده الرول غيرك", ephemeral=True)
            e = discord.Embed(
                title="سحب الرول",
                description=f"هذي الأشخاص اللي عندهم الرول {role.mention}\n"
                            + "\n".join(f"{m.mention}" for m in members[:24])
                            + "\n\nاختر من القائمة الشخص اللي تبي تسحب منه الرول",
                color=BRAND_COLOR,
            )
            return await interaction.response.edit_message(**WithdrawView(self, role, members, e).payload())

        if choice == "share":
            current = holders_for(role, interaction.user.id)
            if len(current) >= MAX_SHARES and interaction.user.id not in OWNER_IDS:
                await send_share_log(interaction.guild, interaction.user, role, None,
                                     f"رفض : الرول مع {len(current)} أشخاص (الحد {MAX_SHARES})")
                return await interaction.response.send_message(
                    "رولك مع شخصين، سو سحب رول من شخص عشان تقدر تعطي شخص آخر", ephemeral=True)

            prompt = discord.Embed(
                title="مشاركة الرول",
                description=f"ارسل الحين في هذا الروم **منشن** الشخص اللي تبي تعطيه الرول {role.mention}\n"
                            f"المتبقي لك : **{max(MAX_SHARES - len(current), 0)}** من {MAX_SHARES}\n"
                            "عندك **60 ثانية**",
                color=BRAND_COLOR,
            )
            await interaction.response.edit_message(**StaticScreen(prompt, self.image is not None).payload())

            def check(m: discord.Message):
                return m.author.id == interaction.user.id and m.channel.id == interaction.channel_id

            try:
                msg = await bot.wait_for("message", check=check, timeout=60)
            except asyncio.TimeoutError:
                payload = await self.render(interaction.user)
                return await interaction.edit_original_response(**payload)

            # نقرأ أول منشن مكتوب في النص (مو من قائمة ديسكورد اللي ترتيبها مو مضمون)
            target = None
            found = re.findall(r"<@!?(\d+)>", msg.content)
            if found:
                target = interaction.guild.get_member(int(found[0]))
            if target is None and msg.mentions:
                target = msg.mentions[0]
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

            note = None
            if target is None:
                note = "ما لقيت منشن في رسالتك، جرب من جديد"
            elif target.bot:
                note = "ما تقدر تعطي الرول لبوت"
            elif target.id == interaction.user.id:
                note = "الرول رولك أصلاً"
            elif role in target.roles:
                note = f"{target.mention} عنده الرول من قبل"
            else:
                current = holders_for(role, interaction.user.id)
                if len(current) >= MAX_SHARES and interaction.user.id not in OWNER_IDS:
                    await send_share_log(interaction.guild, interaction.user, role, target,
                                         f"رفض : الرول مع {len(current)} أشخاص (الحد {MAX_SHARES})")
                    note = "رولك مع شخصين، سو سحب رول من شخص عشان تقدر تعطي شخص آخر"
                else:
                    try:
                        await target.add_roles(role, reason=f"مشاركة رول خاص من {interaction.user} ({interaction.user.id})")
                    except discord.HTTPException:
                        await send_share_log(interaction.guild, interaction.user, role, target,
                                             "فشل : ما قدرت أعطي الرول (صلاحيات أو ترتيب)")
                        note = "ما قدرت أعطي الرول، كلم الإدارة"
                    else:
                        await shares.insert_one({"guild_id": interaction.guild.id, "role_id": role.id,
                                                 "owner_id": interaction.user.id, "user_id": target.id})
                        await send_share_log(interaction.guild, interaction.user, role, target,
                                             f"تم الإعطاء ({len(current) + 1}/{MAX_SHARES})")
                        note = f"✅ تم إعطاء {target.mention} الرول {role.mention} ({len(current) + 1}/{MAX_SHARES})"

            payload = await self.render(interaction.user, note=note)
            return await interaction.edit_original_response(**payload)

        if choice == "icon":
            prompt = discord.Embed(
                title="أيقونة الرول",
                description=f"ارسل الحين في هذا الروم **صورة** (PNG/JPG أقل من 256KB) أو **إيموجي** للرول {role.mention}\n"
                            "عندك **60 ثانية**، وبحذف رسالتك بعد التطبيق",
                color=BRAND_COLOR,
            )
            await interaction.response.edit_message(**StaticScreen(prompt, self.image is not None).payload())

            def check(m: discord.Message):
                return m.author.id == interaction.user.id and m.channel.id == interaction.channel_id

            try:
                msg = await bot.wait_for("message", check=check, timeout=60)
            except asyncio.TimeoutError:
                payload = await self.render(interaction.user)
                return await interaction.edit_original_response(**payload)

            icon, err = await extract_icon(msg)
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

            if not err and on_cooldown(interaction.user.id):
                err = "هدّي شوي وجرب مرة ثانية"
            new_role, before = None, role_icon_text(role)
            if not err:
                new_role, err = await safe_edit(role, interaction.user, display_icon=icon)
            payload = await self.render(interaction.user, new_role, note=err)
            await interaction.edit_original_response(**payload)
            if not err:
                await send_log(interaction.guild, interaction.user, new_role, "الأيقونة", before, role_icon_text(new_role))


async def extract_icon(msg: discord.Message):
    """يرجع (bytes أو str، خطأ)"""
    if msg.attachments:
        att = msg.attachments[0]
        if att.content_type not in ("image/png", "image/jpeg"):
            return None, "الصيغة لازم تكون PNG أو JPG"
        if att.size > 256 * 1024:
            return None, "حجم الصورة أكبر من 256KB"
        return await att.read(), None

    text = msg.content.strip()
    m = re.search(r"<a?:\w+:(\d+)>", text)
    if m:
        url = f"https://cdn.discordapp.com/emojis/{m.group(1)}.png?size=128"
        async with aiohttp.ClientSession() as s:
            async with s.get(url) as r:
                if r.status != 200:
                    return None, "ما قدرت أجيب صورة الإيموجي"
                return await r.read(), None

    if text and len(text) <= 8 and " " not in text and not any(c.isalnum() for c in text):
        return text, None
    return None, "ما فهمت الرسالة، ارسل صورة أو إيموجي واحد فقط"


# ══════════════════════════════════════════════
#  فتح اللوحة
# ══════════════════════════════════════════════
async def open_panel(interaction: discord.Interaction):
    roles, err = await get_user_roles(interaction.user)
    if err:
        return await interaction.response.send_message(err, ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    panel = PanelView(interaction.guild, interaction.user.id, roles)
    payload = await panel.render(interaction.user)
    await interaction.followup.send(**send_kwargs(payload), ephemeral=True)


@bot.tree.command(name="تعديل", description="افتح لوحة تعديل رولك الخاص")
async def slash_edit(interaction: discord.Interaction):
    if interaction.channel_id != EDIT_CHANNEL_ID:
        return await interaction.response.send_message(f"استخدم الأمر في <#{EDIT_CHANNEL_ID}>", ephemeral=True)
    await open_panel(interaction)


# ══════════════════════════════════════════════
#  أوامر بدون بريفكس
# ══════════════════════════════════════════════
def is_staff(member: discord.Member) -> bool:
    if member.id in OWNER_IDS:
        return True
    p = member.guild_permissions
    return p.administrator or p.manage_roles


async def temp_reply(message: discord.Message, text: str, delay: float = 8):
    m = await message.reply(text, mention_author=False)
    await asyncio.sleep(delay)
    for x in (m, message):
        try:
            await x.delete()
        except discord.HTTPException:
            pass


# ══════════════════════════════════════════════
#  إنشاء الرول الخاص من التكت : خاص @عضو الاسم
#  أدمن التكت يكتب الأمر والبوت ينشئ الرول (بدون صلاحيات) ويحطه في المنطقة
#  ويعطيه للعضو ويربطه فيه
# ══════════════════════════════════════════════
def is_ticket_admin(member: discord.Member) -> bool:
    if is_staff(member):
        return True
    return any(r.id in TICKET_ADMIN_ROLE_IDS for r in member.roles)


def is_ticket_channel(channel) -> bool:
    """هل الروم تكت (حسب الكاتيجوري أو بداية اسم الروم)"""
    category_id = getattr(channel, "category_id", None)
    if category_id is None and getattr(channel, "parent", None) is not None:
        category_id = getattr(channel.parent, "category_id", None)  # لو التكت ثريد
    if TICKET_CATEGORY_IDS and category_id in TICKET_CATEGORY_IDS:
        return True
    name = (getattr(channel, "name", "") or "").lower()
    return any(name.startswith(p) for p in TICKET_NAME_PREFIXES)


async def send_create_log(guild, admin, member, role, channel, name):
    ch = guild.get_channel(LOG_CHANNEL_ID)
    if not ch:
        return
    e = discord.Embed(title="إنشاء رول خاص", color=BRAND_COLOR, timestamp=discord.utils.utcnow())
    e.add_field(name="الأدمن", value=f"{admin.mention} (`{admin.id}`)", inline=True)
    e.add_field(name="العضو", value=f"{member.mention} (`{member.id}`)", inline=True)
    e.add_field(name="الرول", value=f"{role.mention} (`{name}`)", inline=True)
    e.add_field(name="التكت", value=channel.mention, inline=False)
    try:
        await ch.send(embed=e)
    except discord.HTTPException:
        pass


async def move_into_zone(guild: discord.Guild, role_id: int) -> discord.Role:
    """ينقل الرول لمنطقة الرولات الخاصة ويتأكد من ديسكورد مباشرة (مو من الذاكرة)

    الرول الجديد ينولد تحت كل الرولات، فلما نرفعه فوق الفاصل الأسفل ينزل الفاصل درجة
    ولذلك الموقع المطلوب يختلف حسب مكان الرول، ونعيد الفحص بعد كل نقلة
    """
    for _ in range(3):
        fresh = {r.id: r for r in await guild.fetch_roles()}
        new, low, high = fresh[role_id], fresh[ZONE_BOTTOM_ROLE_ID], fresh[ZONE_TOP_ROLE_ID]
        if low.position < new.position < high.position:
            return new
        # تحت الفاصل الأسفل : نرفعه (الفاصل ينزل واحد) | فوق الفاصل الأعلى : ننزله
        target = low.position if new.position < low.position else high.position
        await guild.edit_role_positions(
            positions={new: target}, reason="نقل الرول الخاص لمنطقة الرولات الخاصة")
    fresh = {r.id: r for r in await guild.fetch_roles()}
    raise ValueError(
        f"ما قدرت أحط الرول داخل منطقة الرولات الخاصة (البداية {fresh[ZONE_BOTTOM_ROLE_ID].position}"
        f" | الرول {fresh[role_id].position} | النهاية {fresh[ZONE_TOP_ROLE_ID].position})")


async def handle_create_role(message: discord.Message, content: str):
    author, guild = message.author, message.guild
    is_owner = author.id in OWNER_IDS
    no_ping = discord.AllowedMentions.none()

    async def say(text: str, **kw):
        return await message.reply(text, mention_author=False, allowed_mentions=no_ping, **kw)

    # المنشن نقرأه من نص الرسالة بالترتيب (قائمة ديسكورد ترتيبها مو مضمون ويدخل فيها صاحب الرسالة اللي ترد عليها)
    ids = list(dict.fromkeys(int(x) for x in re.findall(r"<@!?(\d+)>", content)))
    in_ticket = is_ticket_channel(message.channel)

    if not is_ticket_admin(author):
        if ids and in_ticket:
            await say("ما عندك صلاحية تستخدم هذا الأمر", delete_after=6)
        return
    if not in_ticket and not is_owner:
        if ids:
            await say("الأمر يشتغل داخل التكتات فقط")
        return

    print(f"أمر خاص من {author} ({author.id}) في #{getattr(message.channel, 'name', '؟')}")

    if not ids:
        return await say("لازم تمنشن العضو، مثال : `خاص @عضو الاسم` (اختر العضو من القائمة اللي تطلع لك عند كتابة @)")
    if len(ids) > 1:
        return await say("منشن شخص واحد فقط")

    member = guild.get_member(ids[0])
    if member is None:
        try:
            member = await guild.fetch_member(ids[0])
        except discord.HTTPException:
            return await say("ما لقيت العضو في السيرفر")

    body = re.sub(r"<@!?\d+>", "", content[len("خاص"):])
    name, err = validate_name(" ".join(body.split()))
    if err:
        return await say(err)
    if member.bot:
        return await say("ما تقدر تسوي رول لبوت")
    if member.id == author.id and not is_staff(author):
        return await say("ما يمديك تعطي نفسك رول")
    if on_cooldown(-author.id, 3.0):  # كولداون خاص بالأمر (مو مشترك مع اللوحة)
        return await say("هدّي شوي وجرب مرة ثانية")

    top, bottom = guild.get_role(ZONE_TOP_ROLE_ID), guild.get_role(ZONE_BOTTOM_ROLE_ID)
    if not top or not bottom:
        return await say("حدد `ZONE_TOP_ROLE_ID` و `ZONE_BOTTOM_ROLE_ID` أول")
    if not guild.me.guild_permissions.manage_roles:
        return await say("البوت ما عنده صلاحية إدارة الرولات")
    if guild.me.top_role.position <= top.position:
        return await say("رول البوت لازم يكون فوق فاصل الرولات الخاصة (الأعلى)")
    if len(guild.roles) >= 250:
        return await say("وصل السيرفر لحد الرولات (250) كلم الإدارة")
    if tag_mode() == "on" and member.id not in OWNER_IDS:
        fresh_member = await fetch_fresh(guild, member.id) or member
        if not member_has_tag(fresh_member):
            return await say(f"{member.mention} ما حاط تاق السيرفر، لازم يحطه قبل ما يستلم الرول")

    role = None
    try:
        # إنشاء الرول بدون أي صلاحيات ثم نقله لمنطقة الرولات الخاصة وإعطاؤه للعضو وربطه
        role = await guild.create_role(
            name=name, permissions=discord.Permissions.none(), colour=discord.Colour.default(),
            hoist=False, mentionable=False,
            reason=f"رول خاص أنشأه {author} ({author.id}) للعضو {member} ({member.id})",
        )
        role = await move_into_zone(guild, role.id)
        await member.add_roles(role, reason=f"رول خاص من {author} ({author.id})")
        await links.update_one(
            {"guild_id": guild.id, "role_id": role.id},
            {"$set": {"user_id": member.id}},
            upsert=True,
        )
    except (discord.HTTPException, ValueError) as e:
        if role is not None:
            try:
                await role.delete(reason="تراجع : فشل إعداد الرول الخاص")
            except discord.HTTPException:
                pass
            await links.delete_many({"guild_id": guild.id, "role_id": role.id})
        if isinstance(e, ValueError):
            detail = str(e)
        elif isinstance(e, discord.HTTPException):
            detail = f"ديسكورد رفض العملية ({e.text or e.status})"
        else:
            detail = "خطأ غير معروف"
        return await say(f"ما تم إنشاء الرول : {detail}")

    await send_create_log(guild, author, member, role, message.channel, name)
    text = f"تم إنشاء الرول {role.mention} وربطه بالعضو {member.mention}"
    if EDIT_CHANNEL_ID:
        text += f"\nيقدر يعدله بنفسه من <#{EDIT_CHANNEL_ID}> بكتابة تعديل"
    await message.reply(text, mention_author=False,
                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]))


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    content = message.content.strip()

    # ── أمر العضو: تعديل ──
    if content == "تعديل" and message.channel.id == EDIT_CHANNEL_ID:
        roles, err = await get_user_roles(message.author)
        if err:
            return await temp_reply(message, err)
        panel = PanelView(message.guild, message.author.id, roles)
        kw = send_kwargs(await panel.render(message.author))
        if V2:
            kw["allowed_mentions"] = discord.AllowedMentions.none()  # منع منشن الرول عند الإرسال
        else:
            kw["content"] = message.author.mention
            kw["allowed_mentions"] = discord.AllowedMentions(users=[message.author])
        panel.message = await message.channel.send(**kw)
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        return

    # ── أمر أدمن التكت : خاص @عضو الاسم ──
    if re.match(r"^خاص(?=\s|<@|$)", content):
        try:
            await handle_create_role(message, content)
        except Exception:
            traceback.print_exc()  # يظهر السبب في لوق Render
            try:
                await message.reply("صار خطأ غير متوقع، حاول مرة ثانية", mention_author=False)
            except discord.HTTPException:
                pass
        return

    # ── أوامر الإدارة ──
    if not is_staff(message.author):
        return

    if content.startswith("ربط") and not content.startswith("ربط تلقائي"):
        if not message.mentions or not message.role_mentions:
            return await message.reply("الاستخدام : `ربط @عضو @رول` (تقدر تربط أكثر من رول لنفس العضو)", mention_author=False)
        member, role = message.mentions[0], message.role_mentions[0]
        err = check_role(message.guild, role)
        if err:
            return await message.reply(err, mention_author=False)
        if role not in member.roles:
            return await message.reply("العضو ما عنده هذا الرول", mention_author=False)
        taken = await links.find_one({"guild_id": message.guild.id, "role_id": role.id})
        if taken and taken["user_id"] != member.id:
            return await message.reply(f"هذا الرول مربوط بعضو ثاني (<@{taken['user_id']}>)", mention_author=False)
        if taken:
            return await message.reply("هذا الرول مربوط بالعضو من قبل", mention_author=False)
        await links.update_one(
            {"guild_id": message.guild.id, "role_id": role.id},
            {"$set": {"user_id": member.id}},
            upsert=True,
        )
        count = await links.count_documents({"guild_id": message.guild.id, "user_id": member.id})
        return await message.reply(
            f"تم ربط {role.mention} بالعضو {member.mention} (مجموع رولاته المربوطة : {count})",
            mention_author=False)

    if content.startswith("فك الربط"):
        if not message.mentions:
            return await message.reply(
                "الاستخدام : `فك الربط @عضو` (يفك كل رولاته) أو `فك الربط @عضو @رول` (رول واحد)",
                mention_author=False)
        member = message.mentions[0]
        flt = {"guild_id": message.guild.id, "user_id": member.id}
        if message.role_mentions:
            flt["role_id"] = message.role_mentions[0].id
        res = await links.delete_many(flt)
        txt = f"تم فك الربط ({res.deleted_count})" if res.deleted_count else "ما فيه ربط مطابق"
        return await message.reply(txt, mention_author=False)

    if content == "قائمة الرولات":
        lines = []
        async for d in links.find({"guild_id": message.guild.id}):
            lines.append(f"<@{d['user_id']}> ← <@&{d['role_id']}>")
        if not lines:
            return await message.reply("ما فيه أي رول مربوط للحين", mention_author=False)
        chunk, chunks = "", []
        for ln in lines:
            if len(chunk) + len(ln) > 3800:
                chunks.append(chunk)
                chunk = ""
            chunk += ln + "\n"
        chunks.append(chunk)
        for i, c in enumerate(chunks[:10], 1):
            await message.channel.send(embed=discord.Embed(
                title=f"الرولات المربوطة ({len(lines)})" + (f" - {i}/{len(chunks)}" if len(chunks) > 1 else ""),
                description=c, color=BRAND_COLOR))
        return

    if content == "مسح تلقائي":
        top = message.guild.get_role(ZONE_TOP_ROLE_ID)
        bottom = message.guild.get_role(ZONE_BOTTOM_ROLE_ID)
        if not top or not bottom:
            return await message.reply("حدد `ZONE_TOP_ROLE_ID` و `ZONE_BOTTOM_ROLE_ID` أول", mention_author=False)
        linked_roles = {d["role_id"] async for d in links.find({"guild_id": message.guild.id})}
        added, multi, skipped = 0, [], 0
        for role in message.guild.roles:
            if not (bottom.position < role.position < top.position) or role.id in linked_roles:
                continue
            if check_role(message.guild, role):
                skipped += 1
                continue
            owners = [m for m in role.members if not m.bot]
            if len(owners) == 1:
                await links.update_one(
                    {"guild_id": message.guild.id, "role_id": role.id},
                    {"$set": {"user_id": owners[0].id}},
                    upsert=True,
                )
                added += 1
            else:
                multi.append(role.mention)
        e = discord.Embed(title="نتيجة المسح التلقائي", color=BRAND_COLOR)
        e.add_field(name="تم ربطها", value=str(added), inline=True)
        e.add_field(name="رولات مرفوضة (صلاحيات/ترتيب)", value=str(skipped), inline=True)
        if multi:
            e.add_field(name=f"رولات فيها أكثر من عضو أو ما فيها أحد ({len(multi)})",
                        value=" ".join(multi)[:1000], inline=False)
            e.set_footer(text="هذي اربطها يدوي بأمر : ربط @عضو @رول")
        return await message.reply(embed=e, mention_author=False)


# ══════════════════════════════════════════════
#  التشغيل + سيرفر Keep-Alive (Render / UptimeRobot)
# ══════════════════════════════════════════════
async def start_web():
    async def ok(_):
        return web.Response(text="alive")
    app = web.Application()
    app.router.add_get("/", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080"))).start()


@bot.event
async def setup_hook():
    await bot.tree.sync()
    bot.tag_task = asyncio.create_task(tag_sweep_loop())  # فحص تاق السيرفر الدوري
    print(f"وضع التاق : {tag_mode()}")


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} ({bot.user.id})")


async def main():
    discord.utils.setup_logging()
    await start_web()  # يفتح البورت قبل تسجيل الدخول عشان Render ما يعتبر الخدمة فاشلة
    delay = 900
    while True:
        try:
            await bot.login(TOKEN)
            break
        except discord.HTTPException as e:
            if e.status != 429:
                raise
            # ديسكورد حاظر عنوان الاستضافة مؤقتاً : ننتظر بدل ما نعيد المحاولة ونطوّل الحظر
            print(f"ديسكورد حاظر الاتصال مؤقتاً (429) نعيد المحاولة بعد {delay // 60} دقيقة")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 3600)
    try:
        await bot.connect()
    finally:
        await bot.close()


asyncio.run(main())
