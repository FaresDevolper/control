"""توليد صورة "معاينة مباشرة" لرول العضو (Pillow)"""
import io
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

BASE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(BASE, "fonts")
LOGO_PATH = os.path.join(BASE, "assets", "logo.png")

# الخط المفضل: ضع Lalezar-Regular.ttf داخل مجلد fonts وسيُستخدم تلقائياً
FONT_BOLD = ["Lalezar-Regular.ttf", "DejaVuSans-Bold.ttf"]
FONT_REG = ["Lalezar-Regular.ttf", "DejaVuSans.ttf"]

# تشكيل الحروف العربية: raqm إذا متوفر، وإلا arabic-reshaper + python-bidi
USE_RAQM = features.check("raqm")
try:
    import arabic_reshaper
    from bidi.algorithm import get_display
    HAVE_SHAPER = True
except Exception:
    HAVE_SHAPER = False

W, H = 1000, 460
DEFAULT_COLOR = (153, 170, 181)


def shape(text: str) -> str:
    if USE_RAQM or not HAVE_SHAPER:
        return text
    return get_display(arabic_reshaper.reshape(text))


_font_cache: dict = {}


def font(size: int, bold: bool = True):
    key = (size, bold)
    if key in _font_cache:
        return _font_cache[key]
    engine = ImageFont.Layout.RAQM if USE_RAQM else ImageFont.Layout.BASIC
    f = None
    for name in (FONT_BOLD if bold else FONT_REG):
        path = os.path.join(FONT_DIR, name)
        if os.path.exists(path):
            try:
                f = ImageFont.truetype(path, size, layout_engine=engine)
                break
            except Exception:
                continue
    if f is None:
        f = ImageFont.load_default()
    _font_cache[key] = f
    return f


def text_w(draw, text, f) -> float:
    return draw.textlength(shape(text), font=f)


def fit(draw, text, size, max_w, bold=True, min_size=18):
    """يصغّر الخط، وإذا ما كفى يقص النص بنقاط"""
    s = size
    while s > min_size and text_w(draw, text, font(s, bold)) > max_w:
        s -= 2
    f = font(s, bold)
    if text_w(draw, text, f) > max_w:
        while len(text) > 1 and text_w(draw, text + "…", f) > max_w:
            text = text[:-1]
        text += "…"
    return text, f


def circle_image(data: bytes | None, size: int, fallback_color, letter: str):
    if data:
        try:
            img = Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size), Image.LANCZOS)
        except Exception:
            img = None
    else:
        img = None
    if img is None:
        img = Image.new("RGBA", (size, size), fallback_color + (255,))
        d = ImageDraw.Draw(img)
        f = font(int(size * 0.5))
        d.text((size / 2, size / 2), shape(letter or "?"), font=f, fill=(255, 255, 255), anchor="mm")
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)
    img.putalpha(mask)
    return img


def load_icon(data: bytes | None, size: int):
    if not data:
        return None
    try:
        return Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size), Image.LANCZOS)
    except Exception:
        return None


def rounded(canvas, box, radius, fill=None, outline=None, width=1):
    """مستطيل بزوايا ناعمة مع دعم الشفافية"""
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)
    canvas.alpha_composite(layer)


def render_preview(role_name: str, color: int, display_name: str,
                   avatar: bytes | None, icon: bytes | None) -> bytes:
    rgb = ((color >> 16) & 255, (color >> 8) & 255, color & 255) if color else DEFAULT_COLOR
    hex_text = f"#{color:06X}" if color else "افتراضي"

    # ── الخلفية: تدرج بنفسجي داكن + توهج بلون الرول ──
    top, bottom = (43, 38, 70), (18, 16, 31)
    bg = Image.new("RGBA", (W, H))
    px = ImageDraw.Draw(bg)
    for y in range(H):
        t = y / (H - 1)
        px.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)) + (255,))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((620, -140, 1060, 300), fill=rgb + (95,))
    bg.alpha_composite(glow.filter(ImageFilter.GaussianBlur(70)))
    canvas = bg

    d = ImageDraw.Draw(canvas)

    # ── الرأس ──
    has_logo = False
    if os.path.exists(LOGO_PATH):
        try:
            logo = Image.open(LOGO_PATH).convert("RGBA")
            logo.thumbnail((86, 86), Image.LANCZOS)
            canvas.alpha_composite(logo, (40, 22))
            has_logo = True
        except Exception:
            pass
    if not has_logo:
        d.text((44, 44), "RAV", font=font(30), fill=(163, 161, 209))
    d.text((W - 44, 30), shape("معاينة مباشرة لرولك"), font=font(42), fill=(255, 255, 255), anchor="ra")
    d.text((W - 44, 84), shape("هكذا يظهر رولك للأعضاء في السيرفر"), font=font(23, False), fill=(169, 166, 201), anchor="ra")
    d.line([(44, 122), (W - 44, 122)], fill=(255, 255, 255, 30), width=1)

    icon_img = load_icon(icon, 32)

    def name_row(x, y, avatar_size, font_size, name_color, max_w):
        """اسم العضو بلون الرول مع أيقونته"""
        text, f = fit(d, display_name, font_size, max_w - (40 if icon_img else 0))
        d.text((x, y), shape(text), font=f, fill=name_color)
        if icon_img:
            ix = x + int(text_w(d, text, f)) + 10
            canvas.alpha_composite(icon_img, (ix, y + int(font_size * 0.12)))

    # ── بطاقة الوضع الداكن (محاكاة الشات) ──
    rounded(canvas, (44, 144, 618, 290), 26, fill=(49, 51, 56, 255))
    canvas.alpha_composite(circle_image(avatar, 76, rgb, display_name[:1]), (70, 172))
    name_row(166, 170, 76, 34, rgb, 410)
    d.text((166, 220), shape("هكذا يظهر اسمك داخل الشات"), font=font(24, False), fill=(219, 222, 225))
    d.text((592, 268), shape("الوضع الداكن"), font=font(19, False), fill=(148, 155, 164), anchor="rm")

    # ── بطاقة الوضع الفاتح ──
    rounded(canvas, (44, 308, 618, 420), 26, fill=(255, 255, 255, 255))
    canvas.alpha_composite(circle_image(avatar, 60, rgb, display_name[:1]), (70, 334))
    name_row(150, 332, 60, 30, rgb, 420)
    d.text((150, 374), shape("هكذا يظهر في الوضع الفاتح"), font=font(21, False), fill=(92, 94, 102))
    d.text((592, 396), shape("الوضع الفاتح"), font=font(19, False), fill=(120, 124, 132), anchor="rm")

    # ── بطاقة الرول (يمين) ──
    rounded(canvas, (646, 144, 956, 420), 30, fill=(255, 255, 255, 18), outline=(255, 255, 255, 40), width=1)
    # شارة الرول
    rounded(canvas, (668, 168, 934, 224), 28, fill=(30, 31, 34, 255), outline=rgb + (255,), width=2)
    d.ellipse((690, 184, 716, 210), fill=rgb)
    text, f = fit(d, role_name, 27, 150 if icon_img else 190)
    d.text((730, 196), shape(text), font=f, fill=(255, 255, 255), anchor="lm")
    if icon_img:
        canvas.alpha_composite(icon_img, (934 - 22 - 32, 180))
    # عينة اللون
    cx, cy, r = 801, 306, 56
    ring = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse((cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6), outline=(255, 255, 255, 90), width=3)
    canvas.alpha_composite(ring)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=rgb)
    d.text((cx, 392), shape(hex_text), font=font(32), fill=(255, 255, 255), anchor="mm")

    # ── حواف الصورة الخارجية ──
    mask = Image.new("L", (W * 2, H * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W * 2 - 1, H * 2 - 1), radius=64, fill=255)
    canvas.putalpha(mask.resize((W, H), Image.LANCZOS))

    out = io.BytesIO()
    canvas.save(out, "PNG")
    return out.getvalue()
