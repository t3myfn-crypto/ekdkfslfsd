import io
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

SHOP_API_URL = "https://fortnite-api.com/v2/shop"
SHOP_STATE_FILE = Path(__file__).with_name("shop.txt")
SHOP_IMAGE_FILE = Path(__file__).with_name("shop.png")
REQUEST_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 20
DOWNLOAD_WORKERS = 20
MAX_IMAGE_BYTES = 9_500_000
POLL_INTERVAL_SECONDS = 20
WATCH_BEFORE_MINUTES = 62
WATCH_AFTER_MINUTES = 30
COLLAGE_COLUMNS = 8
COLLAGE_CARD_WIDTH = 340
COLLAGE_CARD_HEIGHT = 420
COLLAGE_GAP = 18
COLLAGE_MARGIN = 60
COLLAGE_WIDTH = 3120
COLLAGE_HEADER = 240
COLLAGE_FOOTER = 120
COLLAGE_RADIUS = 22
BACKGROUND_TOP = (10, 12, 26)
BACKGROUND_BOTTOM = (26, 20, 46)
CARD_BASE = (26, 28, 52)
TEXT_PRIMARY = (250, 250, 255)
TEXT_MUTED = (170, 178, 208)
CYAN = (0, 229, 255)
PURPLE = (176, 96, 255)
PINK = (255, 92, 168)
ORANGE = (255, 150, 60)
WATERMARK_COLOR = (120, 130, 170)
FALLBACK_ACCENT = (110, 120, 170)
WATERMARK_TEXT = "railygod |fsewengay|"
CATEGORY_ORDER = (
    "BUNDLES",
    "SETS",
    "OUTFITS",
    "BACK BLINGS",
    "PICKAXES",
    "GLIDERS",
    "CONTRAILS",
    "EMOTES",
    "WRAPS",
    "SHOES",
    "SIDEKICKS",
    "VEHICLES",
    "JAM TRACKS",
    "INSTRUMENTS",
)
CATEGORY_BY_TYPE = {
    "Bundle": "BUNDLES",
    "Set": "SETS",
    "Outfit": "OUTFITS",
    "Back Bling": "BACK BLINGS",
    "Pickaxe": "PICKAXES",
    "Glider": "GLIDERS",
    "Contrail": "CONTRAILS",
    "Emote": "EMOTES",
    "Wrap": "WRAPS",
    "Shoes": "SHOES",
    "Sidekick": "SIDEKICKS",
    "Car Body": "VEHICLES",
    "Car Decal": "VEHICLES",
    "Car Wheel": "VEHICLES",
    "Jam Track": "JAM TRACKS",
    "Instrument": "INSTRUMENTS",
}
CATEGORY_INDEX = {
    name: index
    for index, name in enumerate(CATEGORY_ORDER)
}
RARITY_COLORS = {
    "common": (154, 163, 178),
    "uncommon": (93, 201, 64),
    "rare": (78, 145, 255),
    "epic": (184, 92, 255),
    "legendary": (255, 145, 56),
    "mythic": (255, 210, 82),
    "icon series": (68, 221, 235),
    "marvel": (237, 66, 77),
    "dc": (75, 139, 255),
    "star wars": (255, 210, 55),
    "gaming legends": (255, 84, 137),
    "frozen": (139, 219, 255),
    "lava": (255, 105, 45),
    "dark": (152, 87, 255),
    "slurp": (86, 233, 204),
    "shadow": (120, 120, 140),
}
FONT_BOLD_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "Arial Bold.ttf",
)
FONT_REGULAR_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "Arial.ttf",
)
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def blend(color_a, color_b, amount):
    return tuple(
        int(color_a[index] * (1.0 - amount) + color_b[index] * amount)
        for index in range(3)
    )


def hex_to_rgb(value, fallback):
    if not isinstance(value, str):
        return fallback

    value = value.strip().lstrip("#")

    if len(value) < 6:
        return fallback

    try:
        return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))
    except ValueError:
        return fallback


@lru_cache(maxsize=None)
def get_font(size, bold):
    paths = FONT_BOLD_PATHS if bold else FONT_REGULAR_PATHS

    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def clean_text(value):
    if not isinstance(value, str):
        return ""

    return " ".join(value.split())


def format_shop_date(value):
    if not isinstance(value, str):
        return "Today"

    try:
        date_value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return f"{MONTHS[date_value.month - 1]} {date_value.day}, {date_value.year}"
    except ValueError:
        return "Today"


def format_item_end(value):
    if not isinstance(value, str) or not value.strip():
        return ""

    try:
        date_value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return f"{date_value.day:02d}.{date_value.month:02d} {date_value:%H:%M}"
    except ValueError:
        return ""


def parse_dev_name(value):
    text = clean_text(value)

    if "1 x " in text:
        text = text.split("1 x ", 1)[1]

    if " for " in text:
        text = text.rsplit(" for ", 1)[0]

    return text.strip() or "Item Shop Item"


def resolve_rarity(item, instrument, track, bundle, car):
    for candidate in (item, instrument, car):
        value = (candidate.get("rarity") or {}).get("displayValue")

        if value:
            return clean_text(value)

    if track:
        return "Jam Track"

    if instrument:
        return "Instrument"

    if bundle:
        return "Bundle"

    return "Item Shop"


def resolve_accent(rarity, entry):
    rarity_key = rarity.lower()

    for key, color in RARITY_COLORS.items():
        if key in rarity_key:
            return color

    colors = entry.get("colors") or {}
    return hex_to_rgb(colors.get("color1"), FALLBACK_ACCENT)


def resolve_type_label(item, instrument, track, bundle, car, br_count):
    if bundle:
        return "Bundle"

    if track:
        return "Jam Track"

    if instrument:
        return "Instrument"

    if br_count > 1:
        return "Set"

    if car:
        car_type = (car.get("type") or {}).get("value")
        labels = {
            "body": "Car Body",
            "skin": "Car Decal",
            "wheel": "Car Wheel",
        }

        if car_type in labels:
            return labels[car_type]

        return "Car"

    value = (item.get("type") or {}).get("displayValue")
    return clean_text(value) or "Shop Item"


def resolve_image_url(entry, item, track, instrument, bundle, car):
    bundle_image = bundle.get("image")

    if bundle_image:
        return bundle_image

    item_images = item.get("images") or {}
    instrument_images = instrument.get("images") or {}
    car_images = car.get("images") or {}
    render_images = (entry.get("newDisplayAsset") or {}).get("renderImages") or []

    for key in ("icon", "featured", "smallIcon"):
        if item_images.get(key):
            return item_images[key]

    if render_images and render_images[0].get("image"):
        return render_images[0]["image"]

    for key in ("large", "small"):
        if car_images.get(key):
            return car_images[key]

    if track.get("albumArt"):
        return track["albumArt"]

    for key in ("large", "small"):
        if instrument_images.get(key):
            return instrument_images[key]

    return ""


def build_item(entry):
    br_items = entry.get("brItems") or []
    item = br_items[0] if br_items else {}
    track = (entry.get("tracks") or [{}])[0]
    instrument = (entry.get("instruments") or [{}])[0]
    car = (entry.get("cars") or [{}])[0]
    bundle = entry.get("bundle") or {}
    layout = entry.get("layout") or {}
    name = (
        clean_text(bundle.get("name"))
        or clean_text(item.get("name"))
        or clean_text(track.get("title"))
        or clean_text(car.get("name"))
        or clean_text(instrument.get("name"))
        or parse_dev_name(entry.get("devName"))
    )
    rarity = resolve_rarity(item, instrument, track, bundle, car)
    type_label = resolve_type_label(
        item,
        instrument,
        track,
        bundle,
        car,
        len(br_items),
    )
    category = CATEGORY_BY_TYPE.get(type_label, "OTHER")
    artist = clean_text(track.get("artist"))
    price = entry.get("finalPrice")

    if not isinstance(price, int):
        price = entry.get("regularPrice", 0)

    if not isinstance(price, int):
        price = 0

    item_end_raw = clean_text(entry.get("endDate"))
    item_end_text = format_item_end(item_end_raw)

    return {
        "name": name,
        "price": price,
        "rarity": rarity,
        "type_label": type_label,
        "category": category,
        "badge": artist or rarity,
        "accent": resolve_accent(rarity, entry),
        "layout_id": clean_text(layout.get("id")),
        "layout_name": clean_text(layout.get("name")),
        "layout_rank": layout.get("rank") if isinstance(layout.get("rank"), int) else 0,
        "layout_index": layout.get("index") if isinstance(layout.get("index"), int) else 0,
        "image_url": resolve_image_url(
            entry,
            item,
            track,
            instrument,
            bundle,
            car,
        ),
        "end_raw": item_end_raw,
        "end_text": item_end_text,
    }


def fetch_shop():
    response = requests.get(
        SHOP_API_URL,
        headers={
            "Accept": "application/json",
            "User-Agent": "FortniteItemShopMonitor/3.0",
        },
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    data = payload["data"]
    entries = data["entries"]
    shop_id = data.get("hash") or data.get("date")

    if not isinstance(entries, list) or not entries:
        raise ValueError("The API returned an empty shop.")

    if not isinstance(shop_id, str) or not shop_id.strip():
        raise ValueError("The API returned an invalid shop identifier.")

    items = [build_item(entry) for entry in entries if isinstance(entry, dict)]

    if not items:
        raise ValueError("The API returned no usable shop items.")

    items.sort(
        key=lambda item: (
            CATEGORY_INDEX.get(item["category"], 99),
            item["name"].lower(),
        )
    )

    return {
        "id": shop_id.strip(),
        "raw_date": clean_text(data.get("date")),
        "date": format_shop_date(data.get("date")),
        "items": items,
        "vbuck_icon": data.get("vbuckIcon") or "",
    }


def read_shop_id():
    if not SHOP_STATE_FILE.exists():
        return None

    for line in SHOP_STATE_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            return line.strip()

    return None


def utc_now():
    return datetime.now(timezone.utc)


def find_watch_window(now):
    reset = now.replace(hour=0, minute=0, second=0, microsecond=0)

    for candidate in (reset, reset + timedelta(days=1)):
        start = candidate - timedelta(minutes=WATCH_BEFORE_MINUTES)
        end = candidate + timedelta(minutes=WATCH_AFTER_MINUTES)

        if start <= now <= end:
            return candidate, end

    return None


def parse_shop_date(shop):
    try:
        value = datetime.fromisoformat(shop["raw_date"].replace("Z", "+00:00"))
        return value.date()
    except (AttributeError, ValueError):
        return None


def is_new_shop(shop, previous_shop_id, reset):
    if shop["id"] == previous_shop_id:
        return False

    value = parse_shop_date(shop)

    if value is None:
        return utc_now() >= reset

    return value >= reset.date()


def try_fetch_shop():
    try:
        return fetch_shop()
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        print(f"Could not retrieve the Fortnite Item Shop: {error}")
        return None


def wait_for_change(previous_shop_id, watch_end, reset):
    while utc_now() < watch_end:
        time.sleep(POLL_INTERVAL_SECONDS)
        shop = try_fetch_shop()

        if shop is not None and is_new_shop(shop, previous_shop_id, reset):
            print(f"Found the new Item Shop: {shop['raw_date']}.")
            return shop

        remaining = max(0, int((watch_end - utc_now()).total_seconds()))
        print(f"The Item Shop has not changed yet. {remaining} seconds left.")

    print("The watch window ended before the Item Shop changed.")
    return None


def download_image(url, max_size):
    if not url:
        return None

    try:
        response = requests.get(
            url,
            headers={"User-Agent": "FortniteItemShopMonitor/3.0"},
            timeout=DOWNLOAD_TIMEOUT,
        )
        response.raise_for_status()

        with Image.open(io.BytesIO(response.content)) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")
            image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)

            if image.getchannel("A").getextrema()[0] == 255:
                mask = Image.new("L", image.size, 0)
                ImageDraw.Draw(mask).rounded_rectangle(
                    (0, 0, image.width - 1, image.height - 1),
                    radius=10,
                    fill=255,
                )
                image.putalpha(mask)

            return image.copy()
    except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError):
        return None


def download_images(items, vbuck_url):
    urls = sorted({item["image_url"] for item in items if item["image_url"]})
    images = {}

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as executor:
        futures = {
            executor.submit(download_image, url, 480): url
            for url in urls
        }

        for future in as_completed(futures):
            url = futures[future]

            try:
                images[url] = future.result()
            except Exception:
                images[url] = None

    vbuck_icon = download_image(vbuck_url, 80) if vbuck_url else None
    return images, vbuck_icon


def wrap_text(draw, text, font, max_width):
    words = text.split()
    lines = []
    current = ""

    for word in words:
        candidate = f"{current} {word}".strip()

        if current and draw.textlength(candidate, font=font) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate

    if current:
        lines.append(current)

    return lines


def truncate_text(draw, text, font, max_width):
    if draw.textlength(text, font=font) <= max_width:
        return text

    shortened = text

    while shortened and draw.textlength(f"{shortened}...", font=font) > max_width:
        shortened = shortened[:-1]

    return f"{shortened.rstrip()}..."


def fit_text(draw, text, max_width, max_lines, max_size, min_size):
    for size in range(max_size, min_size - 1, -1):
        font = get_font(size, True)
        lines = wrap_text(draw, text, font, max_width)

        if len(lines) <= max_lines:
            return font, size, lines

    font = get_font(min_size, True)
    lines = wrap_text(draw, text, font, max_width)[:max_lines]

    if lines:
        lines[-1] = truncate_text(draw, lines[-1], font, max_width)

    return font, min_size, lines


def paste_glow(image, center_x, center_y, width, height, color, strength):
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    inset_x = width // 4
    inset_y = height // 4
    draw.ellipse(
        (inset_x, inset_y, width - inset_x, height - inset_y),
        fill=color + (int(255 * strength),),
    )
    layer = layer.filter(ImageFilter.GaussianBlur(110))
    image.alpha_composite(layer, (center_x - width // 2, center_y - height // 2))


def draw_background(width, height):
    gradient = Image.new("RGB", (1, height))
    pixels = gradient.load()

    for y in range(height):
        ratio = y / max(1, height - 1)
        pixels[0, y] = blend(BACKGROUND_TOP, BACKGROUND_BOTTOM, ratio)

    image = gradient.resize((width, height), Image.Resampling.BILINEAR).convert("RGBA")
    paste_glow(image, 120, 80, 1400, 1000, (0, 180, 255), 0.25)
    paste_glow(image, width - 100, 60, 1300, 950, (176, 96, 255), 0.24)
    paste_glow(image, width // 2, height - 80, 1600, 800, (255, 92, 168), 0.12)
    return image


def draw_header(image, shop):
    draw = ImageDraw.Draw(image)
    left = COLLAGE_MARGIN
    right = image.width - COLLAGE_MARGIN
    draw.rounded_rectangle(
        (left, 34, left + 14, 152),
        radius=7,
        fill=CYAN,
    )
    draw.text(
        (left + 40, 20),
        "FORTNITE",
        font=get_font(26, True),
        fill=CYAN,
    )
    draw.text(
        (left + 40, 52),
        "ITEM SHOP",
        font=get_font(86, True),
        fill=TEXT_PRIMARY,
    )
    draw.text(
        (left + 42, 152),
        "DAILY DROP  \u2022  V-BUCKS PRICES  \u2022  PER-ITEM END DATES",
        font=get_font(22, False),
        fill=TEXT_MUTED,
    )
    draw.text(
        (right, 38),
        shop["date"].upper(),
        font=get_font(34, True),
        fill=TEXT_PRIMARY,
        anchor="ra",
    )
    draw.text(
        (right, 86),
        f"{len(shop['items'])} ITEMS",
        font=get_font(26, True),
        fill=CYAN,
        anchor="ra",
    )
    for x in range(left, right, 12):
        ratio = (x - left) / max(1, right - left)
        draw.rectangle(
            (x, 196, min(x + 9, right), 201),
            fill=blend(CYAN, PURPLE, ratio),
        )


def draw_footer(image):
    draw = ImageDraw.Draw(image)
    left = COLLAGE_MARGIN
    right = image.width - COLLAGE_MARGIN
    line_y = image.height - 78
    draw.line(
        (left, line_y, right, line_y),
        fill=(44, 48, 78),
        width=1,
    )
    draw.text(
        (image.width // 2, line_y + 18),
        WATERMARK_TEXT,
        font=get_font(46, True),
        fill=WATERMARK_COLOR,
        anchor="ma",
    )


def draw_coin(card, coin, x, y, size):
    if coin is not None:
        icon = coin.copy()
        icon.thumbnail((size, size), Image.Resampling.LANCZOS)
        card.alpha_composite(icon, (x, y + (size - icon.height) // 2))
        return

    draw = ImageDraw.Draw(card)
    draw.ellipse((x, y, x + size, y + size), fill=CYAN)
    draw.text(
        (x + size // 2, y + size // 2),
        "V",
        font=get_font(max(10, size - 6), True),
        fill=BACKGROUND_TOP,
        anchor="mm",
    )


def draw_card(image, x, y, item, icon, coin):
    width = COLLAGE_CARD_WIDTH
    height = COLLAGE_CARD_HEIGHT
    accent = item["accent"]
    card = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)

    shadow = Image.new("RGBA", (width + 12, height + 12), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (6, 8, width + 5, height + 7),
        radius=COLLAGE_RADIUS,
        fill=(0, 0, 0, 130),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(9))
    image.alpha_composite(shadow, (x - 6, y - 6))

    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=COLLAGE_RADIUS,
        fill=blend(CARD_BASE, accent, 0.25),
        outline=blend(CARD_BASE, accent, 0.85),
        width=2,
    )
    draw.rounded_rectangle(
        (0, 0, width - 1, 8),
        radius=COLLAGE_RADIUS,
        fill=accent,
    )

    badge_text = truncate_text(draw, item["badge"].upper(), get_font(16, True), width - 32)
    draw.text(
        (width // 2, 26),
        badge_text,
        font=get_font(16, True),
        fill=blend(TEXT_PRIMARY, accent, 0.25),
        anchor="mm",
    )

    if icon is not None:
        icon = icon.copy()
        icon.thumbnail((260, 200), Image.Resampling.LANCZOS)
        icon_x = (width - icon.width) // 2
        icon_y = 50 + (200 - icon.height) // 2
        card.alpha_composite(icon, (icon_x, icon_y))
    else:
        draw.text(
            (width // 2, 150),
            "NO IMAGE",
            font=get_font(20, True),
            fill=TEXT_PRIMARY,
            anchor="mm",
        )

    name_font, name_size, name_lines = fit_text(
        draw,
        item["name"],
        width - 32,
        2,
        28,
        18,
    )
    stroke = 3 if name_size >= 22 else 2

    for index, line in enumerate(name_lines):
        draw.text(
            (width // 2, 268 + index * (name_size + 4)),
            line,
            font=name_font,
            fill=TEXT_PRIMARY,
            anchor="ma",
            stroke_width=stroke,
            stroke_fill=(6, 8, 16),
        )

    price_text = "FREE" if item["price"] <= 0 else f"{item['price']:,}"
    amount_font = get_font(28, True)
    amount_width = draw.textlength(price_text, font=amount_font)
    total_width = 30 + 10 + amount_width
    start_x = int((width - total_width) / 2)
    draw_coin(card, coin, start_x, 342, 30)
    draw.text(
        (start_x + 40, 336),
        price_text,
        font=amount_font,
        fill=TEXT_PRIMARY,
        stroke_width=3,
        stroke_fill=(6, 8, 16),
    )

    if item["end_text"]:
        end_text = f"until {item['end_text']}"
        end_font = get_font(18, True)
        end_width = draw.textlength(end_text, font=end_font)
        if end_width > width - 32:
            end_text = truncate_text(draw, end_text, end_font, width - 32)
            end_width = draw.textlength(end_text, font=end_font)
        draw.rounded_rectangle(
            (width // 2 - end_width / 2 - 12, height - 48, width // 2 + end_width / 2 + 12, height - 12),
            radius=10,
            fill=(60, 32, 10),
            outline=ORANGE,
            width=2,
        )
        draw.text(
            (width // 2, height - 30),
            end_text,
            font=end_font,
            fill=(255, 200, 120),
            anchor="mm",
        )

    image.alpha_composite(card, (x, y))


def collage_order(items):
    return sorted(
        items,
        key=lambda item: (
            -item["layout_rank"],
            item["layout_index"],
            CATEGORY_INDEX.get(item["category"], 99),
            item["name"].lower(),
        ),
    )


def compute_layout(items):
    groups = {}
    order = []

    for item in items:
        category = item["category"]
        if category not in groups:
            groups[category] = []
            order.append(category)
        groups[category].append(item)

    order.sort(key=lambda c: (CATEGORY_INDEX.get(c, 99), c))

    rows = []
    for category in order:
        category_items = groups[category]
        rows.append(("header", category))
        for start in range(0, len(category_items), COLLAGE_COLUMNS):
            rows.append(("cards", category_items[start:start + COLLAGE_COLUMNS]))
    return rows


def generate_collage(shop):
    items = collage_order(shop["items"])

    if not items:
        raise ValueError("There are no items to draw.")

    images, coin = download_images(items, shop["vbuck_icon"])
    missing = sum(
        1
        for item in items
        if item["image_url"] and images.get(item["image_url"]) is None
    )

    if missing:
        print(f"Used placeholders for {missing} item images.")

    layout_rows = compute_layout(items)
    header_row_height = 56

    total_height = COLLAGE_HEADER
    for kind, payload in layout_rows:
        if kind == "header":
            total_height += header_row_height
        else:
            total_height += COLLAGE_CARD_HEIGHT + COLLAGE_GAP
    total_height += COLLAGE_FOOTER

    image = draw_background(COLLAGE_WIDTH, total_height)
    if image.mode != "RGBA":
        image = image.convert("RGBA")

    draw_header(image, shop)

    y = COLLAGE_HEADER
    draw = ImageDraw.Draw(image)

    for kind, payload in layout_rows:
        if kind == "header":
            category = payload
            category_index = CATEGORY_INDEX.get(category, 99)
            accent = blend(CYAN, PURPLE, min(1.0, category_index / 8))
            left = COLLAGE_MARGIN
            right = image.width - COLLAGE_MARGIN
            draw.rectangle((left, y + 26, left + 8, y + 44), fill=accent)
            draw.text(
                (left + 22, y + 18),
                category,
                font=get_font(26, True),
                fill=TEXT_PRIMARY,
            )
            line_x = left + 22 + draw.textlength(category, font=get_font(26, True)) + 22
            draw.line(
                (line_x, y + 34, right, y + 34),
                fill=blend((44, 50, 80), accent, 0.4),
                width=2,
            )
            y += header_row_height
        else:
            cards = payload
            row_count = len(cards)
            row_width = (
                row_count * COLLAGE_CARD_WIDTH
                + (row_count - 1) * COLLAGE_GAP
            )
            start_x = (COLLAGE_WIDTH - row_width) // 2
            for column, item in enumerate(cards):
                x = start_x + column * (COLLAGE_CARD_WIDTH + COLLAGE_GAP)
                draw_card(
                    image,
                    x,
                    y,
                    item,
                    images.get(item["image_url"]),
                    coin,
                )
            y += COLLAGE_CARD_HEIGHT + COLLAGE_GAP

    draw_footer(image)
    print(f"Generated the shop collage with {len(items)} items.")
    return image


def save_collage(image):
    path = SHOP_IMAGE_FILE
    rgb_image = image.convert("RGB") if image.mode != "RGB" else image

    quantized = rgb_image.quantize(
        colors=256,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    quantized.save(path, "PNG", optimize=True)
    quantized.close()

    if path.stat().st_size <= MAX_IMAGE_BYTES:
        if rgb_image is not image:
            rgb_image.close()
        return path

    for colors in (192, 128, 96):
        quantized = rgb_image.quantize(
            colors=colors,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        )
        quantized.save(path, "PNG", optimize=True)
        quantized.close()

        if path.stat().st_size <= MAX_IMAGE_BYTES:
            if rgb_image is not image:
                rgb_image.close()
            return path

    scale = 0.85

    while scale >= 0.5:
        size = (int(rgb_image.width * scale), int(rgb_image.height * scale))
        resized = rgb_image.resize(size, Image.Resampling.LANCZOS)
        resized.quantize(
            colors=96,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        ).save(path, "PNG", optimize=True)
        resized.close()

        if path.stat().st_size <= MAX_IMAGE_BYTES:
            if rgb_image is not image:
                rgb_image.close()
            return path

        scale -= 0.1

    if rgb_image is not image:
        rgb_image.close()
    return path


def send_discord_notification(webhook_url, shop):
    message = (
        f"**fn item shop: {shop['date'].lower()}**\n"
        f"{'-' * 34}\n"
        f"*{len(shop['items'])} items*"
    )

    with SHOP_IMAGE_FILE.open("rb") as image_file:
        response = requests.post(
            webhook_url,
            data={"content": message},
            files={"files[0]": ("shop.png", image_file, "image/png")},
            timeout=120,
        )

    response.raise_for_status()


def main():
    try:
        previous_shop_id = read_shop_id()
    except OSError as error:
        print(f"Could not read {SHOP_STATE_FILE.name}: {error}")
        return 1

    shop = try_fetch_shop()
    webhook_url = os.getenv("DISCORD_WEBHOOK", "").strip()
    window = find_watch_window(utc_now())

    if window is not None:
        reset, watch_end = window
        ready = shop is not None and is_new_shop(shop, previous_shop_id, reset)
    else:
        reset = None
        watch_end = None
        ready = shop is not None and shop["id"] != previous_shop_id

    if ready:
        print(f"Found a new Item Shop: {shop['raw_date']}.")
    else:
        if window is None:
            return 0

        if not webhook_url:
            print("DISCORD_WEBHOOK is not set.")
            return 1

        print(
            "Waiting for the Item Shop reset. "
            f"Polling every {POLL_INTERVAL_SECONDS} seconds until "
            f"{watch_end:%H:%M} UTC."
        )
        shop = wait_for_change(previous_shop_id, watch_end, reset)

        if shop is None:
            return 0

    if not webhook_url:
        print("DISCORD_WEBHOOK is not set.")
        return 1

    try:
        collage = generate_collage(shop)
        save_collage(collage)
        collage.close()
    except (OSError, ValueError, MemoryError) as error:
        print(f"Could not generate the shop image: {error}")
        return 1

    try:
        send_discord_notification(webhook_url, shop)
    except requests.RequestException as error:
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)

        if status_code is None:
            print("Could not send the Discord notification because of a network error.")
        else:
            print(f"Could not send the Discord notification. HTTP status: {status_code}")

        return 1
    except OSError as error:
        print(f"Could not upload the shop image: {error}")
        return 1

    try:
        SHOP_STATE_FILE.write_text(
            f"{shop['id']}\n{shop['raw_date']}\n",
            encoding="utf-8",
        )
    except OSError as error:
        print(f"Could not write {SHOP_STATE_FILE.name}: {error}")
        return 1

    print("Discord notification sent and the shop state was saved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
