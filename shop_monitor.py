import io
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

SHOP_API_URL = "https://fortnite-api.com/v2/shop"
SHOP_STATE_FILE = Path(__file__).with_name("shop.txt")
REQUEST_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 20
DOWNLOAD_WORKERS = 20
MAX_IMAGE_BYTES = 9_500_000
MAX_PAGES = 10
COLUMNS = 8
ROWS = 6
PAGE_SIZE = COLUMNS * ROWS
CARD_WIDTH = 280
CARD_HEIGHT = 370
CARD_GAP = 18
MARGIN = 56
HEADER_HEIGHT = 250
FOOTER_SPACE = 80
CARD_RADIUS = 18
BACKGROUND_TOP = (8, 11, 20)
BACKGROUND_BOTTOM = (16, 21, 36)
CARD_BASE = (22, 27, 43)
TEXT_PRIMARY = (246, 248, 255)
TEXT_MUTED = (160, 172, 198)
CYAN = (74, 222, 255)
PURPLE = (160, 108, 255)
FALLBACK_ACCENT = (96, 114, 150)
TYPE_ORDER = {
    "Bundle": 0,
    "Set": 1,
    "Outfit": 2,
    "Back Bling": 3,
    "Pickaxe": 4,
    "Glider": 5,
    "Contrail": 6,
    "Emote": 7,
    "Wrap": 8,
    "Shoes": 9,
    "Sidekick": 10,
    "Car Body": 11,
    "Car Decal": 12,
    "Car Wheel": 13,
    "Jam Track": 14,
    "Instrument": 15,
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
    price = entry.get("finalPrice")

    if not isinstance(price, int):
        price = entry.get("regularPrice", 0)

    if not isinstance(price, int):
        price = 0

    return {
        "name": name,
        "price": price,
        "rarity": rarity,
        "type_label": type_label,
        "subtitle": clean_text(track.get("artist")) or type_label,
        "accent": resolve_accent(rarity, entry),
        "image_url": resolve_image_url(
            entry,
            item,
            track,
            instrument,
            bundle,
            car,
        ),
    }


def fetch_shop():
    response = requests.get(
        SHOP_API_URL,
        headers={
            "Accept": "application/json",
            "User-Agent": "FortniteItemShopMonitor/2.0",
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
            TYPE_ORDER.get(item["type_label"], 99),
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


def download_image(url, max_size):
    if not url:
        return None

    try:
        response = requests.get(
            url,
            headers={"User-Agent": "FortniteItemShopMonitor/2.0"},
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
            executor.submit(download_image, url, 320): url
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
    image.paste(layer, (center_x - width // 2, center_y - height // 2), layer)


def draw_background(width, height):
    gradient = Image.new("RGB", (1, height))
    pixels = gradient.load()

    for y in range(height):
        ratio = y / max(1, height - 1)
        pixels[0, y] = blend(BACKGROUND_TOP, BACKGROUND_BOTTOM, ratio)

    image = gradient.resize((width, height), Image.Resampling.BILINEAR)
    paste_glow(image, 100, 60, 1300, 900, (64, 122, 255), 0.34)
    paste_glow(image, width - 80, 40, 1200, 850, (146, 74, 255), 0.30)
    paste_glow(image, width // 2, height - 40, 1300, 700, (44, 196, 255), 0.16)
    return image


def draw_header(image, shop, page_number, page_count, first_item, last_item):
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((MARGIN, 50, MARGIN + 9, 166), radius=4, fill=CYAN)
    draw.text((MARGIN + 28, 42), "DAILY DROP", font=get_font(20, True), fill=CYAN)
    draw.text(
        (MARGIN + 28, 70),
        "FORTNITE ITEM SHOP",
        font=get_font(50, True),
        fill=TEXT_PRIMARY,
    )
    draw.text(
        (MARGIN + 30, 138),
        "EVERY ITEM  \u2022  EVERY PRICE  \u2022  V-BUCKS",
        font=get_font(16, False),
        fill=TEXT_MUTED,
    )
    right = image.width - MARGIN
    draw.text(
        (right, 52),
        shop["date"].upper(),
        font=get_font(17, True),
        fill=TEXT_MUTED,
        anchor="ra",
    )
    page_text = f"PAGE {page_number} / {page_count}"
    page_font = get_font(22, True)
    page_width = int(draw.textlength(page_text, font=page_font)) + 34
    draw.rounded_rectangle(
        (right - page_width, 84, right, 126),
        radius=12,
        fill=blend(CARD_BASE, CYAN, 0.18),
        outline=blend(CARD_BASE, CYAN, 0.65),
        width=1,
    )
    draw.text(
        (right - page_width / 2, 105),
        page_text,
        font=page_font,
        fill=TEXT_PRIMARY,
        anchor="mm",
    )
    draw.text(
        (right, 142),
        f"ITEMS {first_item}-{last_item} OF {len(shop['items'])}",
        font=get_font(15, True),
        fill=CYAN,
        anchor="ra",
    )

    for x in range(MARGIN, image.width - MARGIN, 6):
        ratio = (x - MARGIN) / max(1, image.width - MARGIN * 2)
        draw.rectangle(
            (x, 206, min(x + 5, image.width - MARGIN), 209),
            fill=blend(CYAN, PURPLE, ratio),
        )


def draw_footer(image, page_number, page_count):
    draw = ImageDraw.Draw(image)
    y = image.height - 38
    draw.line(
        (MARGIN, y - 18, image.width - MARGIN, y - 18),
        fill=(44, 51, 74),
        width=1,
    )
    draw.text(
        (MARGIN, y),
        "FORTNITE ITEM SHOP MONITOR",
        font=get_font(12, True),
        fill=TEXT_MUTED,
    )
    draw.text(
        (image.width - MARGIN, y),
        f"PAGE {page_number} OF {page_count}",
        font=get_font(12, True),
        fill=TEXT_MUTED,
        anchor="ra",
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
        font=get_font(max(9, size - 5), True),
        fill=BACKGROUND_TOP,
        anchor="mm",
    )


def draw_card(image, x, y, item, icon, coin):
    accent = item["accent"]
    card = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle(
        (3, 5, CARD_WIDTH - 3, CARD_HEIGHT - 1),
        radius=CARD_RADIUS,
        fill=(0, 0, 0, 110),
    )
    draw.rounded_rectangle(
        (0, 0, CARD_WIDTH - 1, CARD_HEIGHT - 6),
        radius=CARD_RADIUS,
        fill=blend(CARD_BASE, accent, 0.07),
        outline=blend(CARD_BASE, accent, 0.42),
        width=1,
    )
    draw.rounded_rectangle(
        (0, 18, 5, CARD_HEIGHT - 24),
        radius=2,
        fill=accent,
    )
    panel = (14, 14, CARD_WIDTH - 14, 224)
    panel_color = blend(CARD_BASE, accent, 0.20)
    draw.rounded_rectangle(
        panel,
        radius=14,
        fill=panel_color,
        outline=blend(CARD_BASE, accent, 0.58),
        width=1,
    )
    draw.ellipse(
        (CARD_WIDTH // 2 - 92, 30, CARD_WIDTH // 2 + 92, 214),
        fill=blend(panel_color, accent, 0.16),
    )

    if icon is not None:
        icon = icon.copy()
        icon.thumbnail((192, 192), Image.Resampling.LANCZOS)
        icon_x = (CARD_WIDTH - icon.width) // 2
        icon_y = 14 + (210 - icon.height) // 2
        card.alpha_composite(icon, (icon_x, icon_y))
    else:
        draw.ellipse(
            (CARD_WIDTH // 2 - 42, 62, CARD_WIDTH // 2 + 42, 146),
            fill=blend(panel_color, accent, 0.35),
        )
        draw.text(
            (CARD_WIDTH // 2, 104),
            "NO IMAGE",
            font=get_font(11, True),
            fill=TEXT_PRIMARY,
            anchor="mm",
        )

    rarity_font = get_font(11, True)
    rarity_text = truncate_text(
        draw,
        item["rarity"].upper(),
        rarity_font,
        158,
    )
    chip_width = int(draw.textlength(rarity_text, font=rarity_font)) + 20
    draw.rounded_rectangle(
        (26, 26, 26 + chip_width, 50),
        radius=10,
        fill=(10, 12, 20, 215),
        outline=accent,
        width=1,
    )
    draw.text(
        (36, 31),
        rarity_text,
        font=rarity_font,
        fill=TEXT_PRIMARY,
    )
    type_text = truncate_text(
        draw,
        item["subtitle"].upper(),
        get_font(11, True),
        244,
    )
    draw.text(
        (18, 238),
        type_text,
        font=get_font(11, True),
        fill=blend(TEXT_MUTED, accent, 0.45),
    )

    name_font, name_size, name_lines = fit_text(
        draw,
        item["name"],
        CARD_WIDTH - 36,
        2,
        21,
        15,
    )

    for index, line in enumerate(name_lines):
        draw.text(
            (18, 258 + index * (name_size + 4)),
            line,
            font=name_font,
            fill=TEXT_PRIMARY,
        )

    price_text = "FREE" if item["price"] <= 0 else f"{item['price']:,}"
    amount_font = get_font(22, True)
    label_font = get_font(11, True)
    amount_width = draw.textlength(price_text, font=amount_font)
    label_width = draw.textlength("V-BUCKS", font=label_font)
    total_width = 20 + 7 + amount_width + 6 + label_width
    start_x = max(18, int((CARD_WIDTH - total_width) / 2))
    draw_coin(card, coin, start_x, 331, 20)
    draw.text(
        (start_x + 27, 330),
        price_text,
        font=amount_font,
        fill=TEXT_PRIMARY,
    )

    if item["price"] > 0:
        draw.text(
            (start_x + 27 + amount_width + 6, 338),
            "V-BUCKS",
            font=label_font,
            fill=TEXT_MUTED,
        )

    image.paste(card, (x, y), card)


def split_pages(items):
    if not items:
        return []

    page_count = min(MAX_PAGES, max(1, math.ceil(len(items) / PAGE_SIZE)))
    per_page = math.ceil(len(items) / page_count)
    return [
        items[index:index + per_page]
        for index in range(0, len(items), per_page)
    ]


def create_page(shop, page_items, page_number, page_count, first_item, images, coin, rows):
    width = MARGIN * 2 + COLUMNS * CARD_WIDTH + (COLUMNS - 1) * CARD_GAP
    height = (
        HEADER_HEIGHT
        + rows * CARD_HEIGHT
        + (rows - 1) * CARD_GAP
        + FOOTER_SPACE
    )
    last_item = first_item + len(page_items) - 1
    image = draw_background(width, height)
    draw_header(
        image,
        shop,
        page_number,
        page_count,
        first_item,
        last_item,
    )
    draw_footer(image, page_number, page_count)

    for index, item in enumerate(page_items):
        row = index // COLUMNS
        column = index % COLUMNS
        x = MARGIN + column * (CARD_WIDTH + CARD_GAP)
        y = HEADER_HEIGHT + row * (CARD_HEIGHT + CARD_GAP)
        draw_card(
            image,
            x,
            y,
            item,
            images.get(item["image_url"]),
            coin,
        )

    return image


def save_page(image, page_number):
    path = Path(__file__).with_name(f"shop_{page_number}.png")
    quantized = image.quantize(
        colors=256,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    quantized.save(path, "PNG", optimize=True)
    quantized.close()

    if path.stat().st_size <= MAX_IMAGE_BYTES:
        return path

    for colors in (192, 128, 96):
        quantized = image.quantize(
            colors=colors,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        )
        quantized.save(path, "PNG", optimize=True)
        quantized.close()

        if path.stat().st_size <= MAX_IMAGE_BYTES:
            return path

    scale = 0.85

    while scale >= 0.5:
        size = (int(image.width * scale), int(image.height * scale))
        resized = image.resize(size, Image.Resampling.LANCZOS)
        resized.quantize(
            colors=96,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        ).save(path, "PNG", optimize=True)
        resized.close()

        if path.stat().st_size <= MAX_IMAGE_BYTES:
            return path

        scale -= 0.1

    return path


def generate_pages(shop):
    pages = split_pages(shop["items"])

    if not pages:
        raise ValueError("There are no items to draw.")

    max_items = max(len(page) for page in pages)
    rows = max(ROWS, math.ceil(max_items / COLUMNS))
    images, coin = download_images(shop["items"], shop["vbuck_icon"])
    missing = sum(
        1
        for item in shop["items"]
        if item["image_url"] and images.get(item["image_url"]) is None
    )

    if missing:
        print(f"Used placeholders for {missing} item images.")

    page_paths = []
    first_item = 1

    for page_number, page_items in enumerate(pages, 1):
        image = create_page(
            shop,
            page_items,
            page_number,
            len(pages),
            first_item,
            images,
            coin,
            rows,
        )
        page_paths.append(save_page(image, page_number))
        image.close()
        first_item += len(page_items)

    print(f"Generated {len(page_paths)} shop pages for {len(shop['items'])} items.")
    return page_paths


def send_discord_notification(webhook_url, shop, page_paths):
    separator = "\u2501" * 18
    page_word = "page" if len(page_paths) == 1 else "pages"
    message = (
        "\**fn item shop**\n"
        f"\**{shop['date']}**\n"
        f"{separator}\n"
        f"\U0001F4E6 **{len(shop['items'])} items**  \u2022  "
        f"\U0001F4C4 **{len(page_paths)} {page_word}**\n"
        "\U0001F4B5 All prices in V-Bucks\n\n"
        "The full shop is attached. Open any page for a closer look."
    )
    files = {}
    handles = []

    try:
        for index, path in enumerate(page_paths):
            handle = path.open("rb")
            handles.append(handle)
            files[f"files[{index}]"] = (path.name, handle, "image/png")

        response = requests.post(
            webhook_url,
            data={"content": message},
            files=files,
            timeout=180,
        )
        response.raise_for_status()
    finally:
        for handle in handles:
            handle.close()


def main():
    try:
        shop = fetch_shop()
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        print(f"Could not retrieve the Fortnite Item Shop: {error}")
        return 0

    try:
        previous_shop_id = read_shop_id()
    except OSError as error:
        print(f"Could not read {SHOP_STATE_FILE.name}: {error}")
        return 1

    if previous_shop_id == shop["id"]:
        return 0

    webhook_url = os.getenv("DISCORD_WEBHOOK", "").strip()

    if not webhook_url:
        print("DISCORD_WEBHOOK is not set.")
        return 1

    try:
        page_paths = generate_pages(shop)
    except (OSError, ValueError, MemoryError) as error:
        print(f"Could not generate the shop pages: {error}")
        return 1

    try:
        send_discord_notification(webhook_url, shop, page_paths)
    except requests.RequestException as error:
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)

        if status_code is None:
            print("Could not send the Discord notification because of a network error.")
        else:
            print(f"Could not send the Discord notification. HTTP status: {status_code}")

        return 1
    except OSError as error:
        print(f"Could not upload the shop pages: {error}")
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
