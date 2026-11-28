import os
import re
import time
import asyncio

import aiohttp
import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from motor.motor_asyncio import AsyncIOMotorClient

# ══════════════════════════════════════════════
#  الإعدادات (من Environment Variables)
# ══════════════════════════════════════════════
TOKEN = os.getenv("TOKEN")
MONGO_URI = os.getenv("MONGO_URI")
EDIT_CHANNEL_ID = int(os.getenv("EDIT_CHANNEL_ID", "0"))      # روم أمر تعديل
LOG_CHANNEL_ID = int(os.getenv("LOG_CHANNEL_ID", "0"))        # روم اللوق
ZONE_TOP_ROLE_ID = int(os.getenv("ZONE_TOP_ROLE_ID", "0"))    # فاصل أعلى منطقة الرولات الخاصة
ZONE_BOTTOM_ROLE_ID = int(os.getenv("ZONE_BOTTOM_ROLE_ID", "0"))  # فاصل أسفل المنطقة
MAX_NAME_LEN = 32
BANNED_WORDS = [w.strip().lower() for w in os.getenv("BANNED_WORDS", "").split(",") if w.strip()]
BRAND_COLOR = 0xA3A1D1

# صلاحيات خطيرة: أي رول فيها ما ينربط ولا ينعدل
DANGEROUS = discord.Permissions(
    administrator=True, manage_guild=True, manage_roles=True, manage_channels=True,
    manage_webhooks=True, manage_messages=True, kick_members=True, ban_members=True,
    mention_everyone=True, moderate_members=True,
)

PRESET_COLORS = [
    ("بنفسجي راف", "A3A1D1", "💜"), ("أحمر", "E74C3C", "❤️"), ("برتقالي", "E67E22", "🧡"),
    ("ذهبي", "F1C40F", "💛"), ("أخضر", "2ECC71", "💚"), ("تركوازي", "1ABC9C", "🩵"),
    ("أزرق", "3498DB", "💙"), ("بنفسجي غامق", "9B59B6", "🔮"), ("وردي", "FF6FA8", "🌸"),
    ("أبيض", "FFFFFF", "🤍"), ("أسود", "010101", "🖤"),
]

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
bot = commands.Bot(command_prefix="\u200b!", intents=intents, help_command=None)

mongo = AsyncIOMotorClient(MONGO_URI)
links = mongo["rav_roles"]["links"]  # _id = "guild:user" -> {guild_id, user_id, role_id}

cooldowns: dict[int, float] = {}


def on_cooldown(uid: int, sec: float = 4.0) -> bool:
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
    """يرجع نص الخطأ، أو None إذا الرول سليم."""
    if role.is_default() or role.managed:
        return "هذا الرول ما ينفع يتعدل (رول أساسي أو تابع لبوت)."
    if role >= guild.me.top_role:
        return "رول البوت لازم يكون **فوق** هذا الرول."
    if role.permissions.value & DANGEROUS.value:
        return "هذا الرول فيه صلاحيات إدارية ، ما أقدر أسمح بتعديله كلم صاحب السيرفر."
    if ZONE_TOP_ROLE_ID and ZONE_BOTTOM_ROLE_ID:
        top = guild.get_role(ZONE_TOP_ROLE_ID)
        bottom = guild.get_role(ZONE_BOTTOM_ROLE_ID)
        if top and bottom and not (bottom.position < role.position < top.position):
            return "هذا الرول خارج منطقة الرولات الخاصة."
    return None


async def get_user_role(member: discord.Member):
    doc = await links.find_one({"_id": f"{member.guild.id}:{member.id}"})
    if not doc:
        return None, "ما عندك رول خاص مربوط. اشتر رول بـ **50 نقطة** وكلم الإدارة."
    role = member.guild.get_role(doc["role_id"])
    if not role or role not in member.roles:
        return None, "رولك الخاص مو موجود عندك حالياً . كلم الإدارة."
    err = check_role(member.guild, role)
    if err:
        return None, err
    return role, None


def validate_name(name: str):
    name = name.strip()
    if not name:
        return None, "الاسم فاضي."
    if len(name) > MAX_NAME_LEN:
        return None, f"الاسم طويل، الحد الأقصى {MAX_NAME_LEN} حرف."
    if re.search(r"[@<>]|https?://|discord\.gg", name, re.I):
        return None, "الاسم فيه رموز أو روابط ممنوعة."
    low = name.lower()
    for w in BANNED_WORDS:
        if w in low:
            return None, "الاسم يحتوي كلمة ممنوعة."
    return name, None


def parse_hex(text: str):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", text.strip())
    if not m:
        return None
    value = int(m.group(1), 16)
    return value if value != 0 else 0x010101  # 000000 في ديسكورد = بدون لون


def role_icon_text(role: discord.Role) -> str:
    if role.icon:
        return "صورة مخصصة"
    if role.unicode_emoji:
        return role.unicode_emoji
    return "بدون"


async def safe_edit(role: discord.Role, member: discord.Member, **kwargs):
    err = check_role(role.guild, role)
    if err:
        return None, err
    try:
        new_role = await role.edit(reason=f"تعديل رول خاص بواسطة {member} ({member.id})", **kwargs)
        return new_role, None
    except discord.Forbidden:
        return None, "ما عندي صلاحية أعدل هذا الرول."
    except discord.HTTPException as e:
        return None, f"ديسكورد رفض التعديل: {e.text or e.status}"


async def send_log(guild, member, role, what, before, after):
    ch = guild.get_channel(LOG_CHANNEL_ID)
    if not ch:
        return
    e = discord.Embed(title="📝 تعديل رول خاص", color=role.color if role.color.value else BRAND_COLOR,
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


def panel_embed(role: discord.Role) -> discord.Embed:
    e = discord.Embed(
        title="✦ لوحة تحكم رولك الخاص ✦",
        description="عدّل رولك بنفسك من الأزرار تحت ، والمعاينة تتحدث مباشرة.",
        color=role.color if role.color.value else BRAND_COLOR,
    )
    e.add_field(name="الاسم", value=f"{role.mention}\n`{role.name}`", inline=True)
    e.add_field(name="اللون", value=f"`#{role.color.value:06X}`" if role.color.value else "`افتراضي`", inline=True)
    e.add_field(name="الايموجي", value=role_icon_text(role), inline=True)
    if role.icon:
        e.set_thumbnail(url=role.icon.url)
    if not can_icons(role.guild):
        e.set_footer(text="الايموجي غير متاح حالياً في السيرفر.")
    return e


# ══════════════════════════════════════════════
#  اللوحة
# ══════════════════════════════════════════════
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
            return await interaction.response.send_message(f"❌ {err}", ephemeral=True)
        if on_cooldown(interaction.user.id):
            return await interaction.response.send_message("⏳ هدّي شوي وجرب مرة ثانية.", ephemeral=True)
        before = self.role.name
        new_role, err = await safe_edit(self.role, interaction.user, name=name)
        if err:
            return await interaction.response.send_message(f"❌ {err}", ephemeral=True)
        await interaction.response.edit_message(embed=panel_embed(new_role), view=self.panel)
        await send_log(interaction.guild, interaction.user, new_role, "الاسم", before, name)


class HexModal(discord.ui.Modal, title="لون مخصص (HEX)"):
    code = discord.ui.TextInput(label="كود اللون", placeholder="#A3A1D1", min_length=6, max_length=7)

    def __init__(self, panel, role):
        super().__init__()
        self.panel = panel
        self.role = role

    async def on_submit(self, interaction: discord.Interaction):
        value = parse_hex(self.code.value)
        if value is None:
            return await interaction.response.send_message("❌ كود غير صحيح، مثال: `#A3A1D1`", ephemeral=True)
        await apply_color(interaction, self.panel, self.role, value)


async def apply_color(interaction, panel, role, value: int):
    if on_cooldown(interaction.user.id):
        return await interaction.response.send_message("⏳ هدّي شوي وجرب مرة ثانية.", ephemeral=True)
    before = f"#{role.color.value:06X}" if role.color.value else "افتراضي"
    new_role, err = await safe_edit(role, interaction.user, colour=discord.Colour(value))
    if err:
        return await interaction.response.send_message(f"❌ {err}", ephemeral=True)
    await interaction.response.edit_message(embed=panel_embed(new_role), view=panel)
    await send_log(interaction.guild, interaction.user, new_role, "اللون", before, f"#{value:06X}")


class ColorView(discord.ui.View):
    def __init__(self, panel, role):
        super().__init__(timeout=300)
        self.panel = panel
        self.role = role
        sel = discord.ui.Select(
            placeholder="اختر لون جاهز",
            options=[discord.SelectOption(label=n, value=h, emoji=em) for n, h, em in PRESET_COLORS],
        )
        sel.callback = self.on_select
        self.add_item(sel)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.panel.owner_id:
            await interaction.response.send_message("هذي اللوحة مو لك.", ephemeral=True)
            return False
        return True

    async def on_select(self, interaction: discord.Interaction):
        value = int(interaction.data["values"][0], 16)
        await apply_color(interaction, self.panel, self.role, value)

    @discord.ui.button(label="كود HEX مخصص", style=discord.ButtonStyle.primary, emoji="🎨", row=1)
    async def hex_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(HexModal(self.panel, self.role))

    @discord.ui.button(label="رجوع", style=discord.ButtonStyle.secondary, row=1)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(embed=panel_embed(self.role), view=self.panel)


class PanelView(discord.ui.View):
    def __init__(self, guild: discord.Guild, owner_id: int):
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.icon_btn.disabled = not can_icons(guild)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("هذي اللوحة مو لك، اكتب `تعديل` عشان تفتح لوحتك.", ephemeral=True)
            return False
        return True

    async def fetch_role(self, interaction: discord.Interaction):
        role, err = await get_user_role(interaction.user)
        if err:
            await interaction.response.send_message(f"❌ {err}", ephemeral=True)
            return None
        return role

    @discord.ui.button(label="الاسم", style=discord.ButtonStyle.primary, emoji="✏️")
    async def name_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = await self.fetch_role(interaction)
        if role:
            await interaction.response.send_modal(NameModal(self, role))

    @discord.ui.button(label="اللون", style=discord.ButtonStyle.primary, emoji="🎨")
    async def color_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = await self.fetch_role(interaction)
        if role:
            await interaction.response.edit_message(embed=panel_embed(role), view=ColorView(self, role))

    @discord.ui.button(label="الايموجي", style=discord.ButtonStyle.primary, emoji="")
    async def icon_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = await self.fetch_role(interaction)
        if not role:
            return
        prompt = discord.Embed(
            title=" أيموجي الرول",
            description="ارسل الحين في هذا الروم **صورة** (PNG/JPG أقل من 256KB) أو **إيموجي**.\n"
                        "عندك **60 ثانية**، وبحذف رسالتك بعدها اخلص علي .",
            color=BRAND_COLOR,
        )
        await interaction.response.edit_message(embed=prompt, view=None)

        def check(m: discord.Message):
            return m.author.id == interaction.user.id and m.channel.id == interaction.channel_id

        try:
            msg = await bot.wait_for("message", check=check, timeout=60)
        except asyncio.TimeoutError:
            return await interaction.edit_original_response(embed=panel_embed(role), view=self)

        icon, err = await extract_icon(msg)
        try:
            await msg.delete()
        except discord.HTTPException:
            pass

        if err:
            e = panel_embed(role)
            e.description = f"❌ {err}"
            return await interaction.edit_original_response(embed=e, view=self)

        if on_cooldown(interaction.user.id):
            return await interaction.edit_original_response(embed=panel_embed(role), view=self)
        before = role_icon_text(role)
        new_role, err = await safe_edit(role, interaction.user, display_icon=icon)
        if err:
            e = panel_embed(role)
            e.description = f"❌ {err}"
            return await interaction.edit_original_response(embed=e, view=self)
        await interaction.edit_original_response(embed=panel_embed(new_role), view=self)
        await send_log(interaction.guild, interaction.user, new_role, "الأيقونة", before, role_icon_text(new_role))

    @discord.ui.button(label="إعادة ضبط", style=discord.ButtonStyle.danger, emoji="♻️", row=1)
    async def reset_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = await self.fetch_role(interaction)
        if not role:
            return
        if on_cooldown(interaction.user.id):
            return await interaction.response.send_message("⏳ هدّي شوي وجرب مرة ثانية.", ephemeral=True)
        before = f"#{role.color.value:06X}" + " + " + role_icon_text(role)
        kwargs = {"colour": discord.Colour.default()}
        if can_icons(interaction.guild):
            kwargs["display_icon"] = None
        new_role, err = await safe_edit(role, interaction.user, **kwargs)
        if err:
            return await interaction.response.send_message(f"❌ {err}", ephemeral=True)
        await interaction.response.edit_message(embed=panel_embed(new_role), view=self)
        await send_log(interaction.guild, interaction.user, new_role, "إعادة ضبط (اللون والأيقونة)", before, "افتراضي")

    @discord.ui.button(label="إغلاق", style=discord.ButtonStyle.secondary, emoji="✖️", row=1)
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="تم إغلاق اللوحة ✅", embed=None, view=None)
        self.stop()


async def extract_icon(msg: discord.Message):
    """يرجع (bytes أو str، خطأ)."""
    if msg.attachments:
        att = msg.attachments[0]
        if att.content_type not in ("image/png", "image/jpeg"):
            return None, "الصيغة لازم تكون PNG أو JPG."
        if att.size > 256 * 1024:
            return None, "حجم الصورة أكبر من 256KB."
        return await att.read(), None

    text = msg.content.strip()
    m = re.search(r"<a?:\w+:(\d+)>", text)
    if m:
        url = f"https://cdn.discordapp.com/emojis/{m.group(1)}.png?size=128"
        async with aiohttp.ClientSession() as s:
            async with s.get(url) as r:
                if r.status != 200:
                    return None, "ما قدرت أجيب صورة الإيموجي."
                return await r.read(), None

    if text and len(text) <= 8 and " " not in text and not any(c.isalnum() for c in text):
        return text, None
    return None, "ما فهمت الرسالة، ارسل صورة أو إيموجي واحد فقط."


# ══════════════════════════════════════════════
#  فتح اللوحة
# ══════════════════════════════════════════════
async def open_panel(interaction: discord.Interaction):
    role, err = await get_user_role(interaction.user)
    if err:
        return await interaction.response.send_message(f"❌ {err}", ephemeral=True)
    panel = PanelView(interaction.guild, interaction.user.id)
    await interaction.response.send_message(embed=panel_embed(role), view=panel, ephemeral=True)


class OpenView(discord.ui.View):
    def __init__(self, owner_id: int):
        super().__init__(timeout=90)
        self.owner_id = owner_id
        self.message: discord.Message | None = None

    @discord.ui.button(label="افتح لوحة رولي", style=discord.ButtonStyle.primary, emoji="🎨")
    async def open_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.owner_id:
            return await interaction.response.send_message("هذا الزر مو لك، اكتب `تعديل`.", ephemeral=True)
        await open_panel(interaction)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass


@bot.tree.command(name="تعديل", description="افتح لوحة تعديل رولك الخاص")
async def slash_edit(interaction: discord.Interaction):
    if interaction.channel_id != EDIT_CHANNEL_ID:
        return await interaction.response.send_message(f"استخدم الأمر في <#{EDIT_CHANNEL_ID}>", ephemeral=True)
    await open_panel(interaction)


# ══════════════════════════════════════════════
#  أوامر بدون بريفكس
# ══════════════════════════════════════════════
def is_staff(member: discord.Member) -> bool:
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


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    content = message.content.strip()

    # ── أمر العضو: تعديل ──
    if content == "تعديل" and message.channel.id == EDIT_CHANNEL_ID:
        role, err = await get_user_role(message.author)
        if err:
            return await temp_reply(message, f"❌ {err}")
        view = OpenView(message.author.id)
        view.message = await message.reply(
            f"أهلاً {message.author.mention}، اضغط الزر عشان تفتح لوحة رولك ✌🏻",
            view=view, mention_author=False,
        )
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        return

    # ── أوامر الإدارة ──
    if not is_staff(message.author):
        return

    if content.startswith("ربط") and not content.startswith("ربط تلقائي"):
        if not message.mentions or not message.role_mentions:
            return await message.reply("الاستخدام: `ربط @عضو @رول`", mention_author=False)
        member, role = message.mentions[0], message.role_mentions[0]
        err = check_role(message.guild, role)
        if err:
            return await message.reply(f"❌ {err}", mention_author=False)
        if role not in member.roles:
            return await message.reply("❌ العضو ما عنده هذا الرول.", mention_author=False)
        taken = await links.find_one({"guild_id": message.guild.id, "role_id": role.id})
        if taken and taken["user_id"] != member.id:
            return await message.reply(f"❌ هذا الرول مربوط بعضو ثاني (<@{taken['user_id']}>).", mention_author=False)
        await links.update_one(
            {"_id": f"{message.guild.id}:{member.id}"},
            {"$set": {"guild_id": message.guild.id, "user_id": member.id, "role_id": role.id}},
            upsert=True,
        )
        return await message.reply(f"✅ تم ربط {role.mention} بالعضو {member.mention}", mention_author=False)

    if content.startswith("فك الربط"):
        if not message.mentions:
            return await message.reply("الاستخدام: `فك الربط @عضو`", mention_author=False)
        member = message.mentions[0]
        res = await links.delete_one({"_id": f"{message.guild.id}:{member.id}"})
        txt = "✅ تم فك الربط." if res.deleted_count else "هذا العضو ما عنده ربط."
        return await message.reply(txt, mention_author=False)

    if content == "قائمة الرولات":
        lines = []
        async for d in links.find({"guild_id": message.guild.id}):
            lines.append(f"<@{d['user_id']}> ← <@&{d['role_id']}>")
        if not lines:
            return await message.reply("ما فيه أي رول مربوط للحين.", mention_author=False)
        chunk, chunks = "", []
        for ln in lines:
            if len(chunk) + len(ln) > 3800:
                chunks.append(chunk)
                chunk = ""
            chunk += ln + "\n"
        chunks.append(chunk)
        for i, c in enumerate(chunks[:10], 1):
            await message.channel.send(embed=discord.Embed(
                title=f"📋 الرولات المربوطة ({len(lines)})" + (f" - {i}/{len(chunks)}" if len(chunks) > 1 else ""),
                description=c, color=BRAND_COLOR))
        return

    if content == "مسح تلقائي":
        top = message.guild.get_role(ZONE_TOP_ROLE_ID)
        bottom = message.guild.get_role(ZONE_BOTTOM_ROLE_ID)
        if not top or not bottom:
            return await message.reply("❌ حدد `ZONE_TOP_ROLE_ID` و `ZONE_BOTTOM_ROLE_ID` أول.", mention_author=False)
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
                    {"_id": f"{message.guild.id}:{owners[0].id}"},
                    {"$set": {"guild_id": message.guild.id, "user_id": owners[0].id, "role_id": role.id}},
                    upsert=True,
                )
                added += 1
            else:
                multi.append(role.mention)
        e = discord.Embed(title="🔎 نتيجة المسح التلقائي", color=BRAND_COLOR)
        e.add_field(name="تم ربطها", value=str(added), inline=True)
        e.add_field(name="رولات مرفوضة (صلاحيات/ترتيب)", value=str(skipped), inline=True)
        if multi:
            e.add_field(name=f"رولات فيها أكثر من عضو أو ما فيها أحد ({len(multi)})",
                        value=" ".join(multi)[:1000], inline=False)
            e.set_footer(text="هذي اربطها يدوي بأمر: ربط @عضو @رول")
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
    await start_web()
    await bot.tree.sync()


@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user} ({bot.user.id})")


bot.run(TOKEN)
