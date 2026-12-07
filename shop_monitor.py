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
SHOP_IMAGE_FILE = Path(__file__).with_name("shop.png")
REQUEST_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 20
DOWNLOAD_WORKERS = 16
MAX_IMAGE_BYTES = 9_500_000
COLUMNS = 12
CARD_WIDTH = 190
CARD_HEIGHT = 280
CARD_GAP = 14
MARGIN = 64
HEADER_HEIGHT = 300
CARD_RADIUS = 18
BACKGROUND_TOP = (8, 11, 20)
BACKGROUND_BOTTOM = (15, 21, 36)
CARD_BASE = (20, 25, 40)
TEXT_PRIMARY = (245, 247, 255)
TEXT_MUTED = (166, 177, 202)
CYAN = (76, 225, 255)
PURPLE = (147, 104, 255)
FALLBACK_ACCENT = (92, 110, 145)
RARITY_COLORS = {
    "common": (154, 163, 178),
    "uncommon": (93, 201, 64),
    "rare": (78, 145, 255),
    "epic": (184, 92, 255),
    "legendary": (255, 145, 56),
    "mythic": (255, 210, 82),
    "icon": (68, 221, 235),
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


def resolve_rarity(item, instrument, track, bundle):
    item_rarity = (item.get("rarity") or {}).get("displayValue")
    instrument_rarity = (instrument.get("rarity") or {}).get("displayValue")

    if item_rarity:
        return clean_text(item_rarity)

    if instrument_rarity:
        return clean_text(instrument_rarity)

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


def resolve_image_url(entry, item, track, instrument, bundle):
    bundle_image = bundle.get("image")
    item_images = item.get("images") or {}
    instrument_images = instrument.get("images") or {}
    render_images = (entry.get("newDisplayAsset") or {}).get("renderImages") or []

    if bundle_image:
        return bundle_image

    for key in ("icon", "featured", "smallIcon"):
        if item_images.get(key):
            return item_images[key]

    if render_images and render_images[0].get("image"):
        return render_images[0]["image"]

    if track.get("albumArt"):
        return track["albumArt"]

    for key in ("large", "small"):
        if instrument_images.get(key):
            return instrument_images[key]

    return ""


def build_item(entry):
    item = (entry.get("brItems") or [{}])[0]
    track = (entry.get("tracks") or [{}])[0]
    instrument = (entry.get("instruments") or [{}])[0]
    bundle = entry.get("bundle") or {}
    name = (
        clean_text(bundle.get("name"))
        or clean_text(item.get("name"))
        or clean_text(track.get("title"))
        or clean_text(instrument.get("name"))
        or parse_dev_name(entry.get("devName"))
    )
    rarity = resolve_rarity(item, instrument, track, bundle)
    price = entry.get("finalPrice")

    if not isinstance(price, int):
        price = entry.get("regularPrice", 0)

    if not isinstance(price, int):
        price = 0

    return {
        "name": name,
        "price": price,
        "rarity": rarity,
        "accent": resolve_accent(rarity, entry),
        "image_url": resolve_image_url(entry, item, track, instrument, bundle),
    }


def fetch_shop():
    response = requests.get(
        SHOP_API_URL,
        headers={
            "Accept": "application/json",
            "User-Agent": "FortniteItemShopMonitor/1.0",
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
            headers={"User-Agent": "FortniteItemShopMonitor/1.0"},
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


def draw_background(width, height):
    image = Image.new("RGB", (width, height), BACKGROUND_BOTTOM)
    draw = ImageDraw.Draw(image)

    for y in range(height):
        ratio = y / max(1, height - 1)
        draw.line((0, y, width, y), fill=blend(BACKGROUND_TOP, BACKGROUND_BOTTOM, ratio))

    glow = Image.new("RGBA", (900, 560), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse((0, 0, 900, 560), fill=(70, 120, 255, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(130))
    image.paste(glow, (-260, -250), glow)

    glow = Image.new("RGBA", (780, 520), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse((0, 0, 780, 520), fill=(150, 70, 255, 40))
    glow = glow.filter(ImageFilter.GaussianBlur(120))
    image.paste(glow, (width - 520, -220), glow)

    return image


def draw_header(image, date_label, item_count):
    width = image.width
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((MARGIN, 54, MARGIN + 8, 158), radius=4, fill=CYAN)
    draw.text((MARGIN + 26, 47), "DAILY DROP", font=get_font(22, True), fill=CYAN)
    draw.text(
        (MARGIN + 26, 78),
        "FORTNITE ITEM SHOP",
        font=get_font(58, True),
        fill=TEXT_PRIMARY,
    )
    draw.text(
        (MARGIN + 28, 153),
        "EVERYTHING IN TODAY'S STORE",
        font=get_font(20, False),
        fill=TEXT_MUTED,
    )
    draw.text(
        (width - MARGIN, 101),
        date_label.upper(),
        font=get_font(25, True),
        fill=TEXT_PRIMARY,
        anchor="ra",
    )
    draw.text(
        (width - MARGIN, 139),
        f"{item_count} ITEMS",
        font=get_font(19, True),
        fill=CYAN,
        anchor="ra",
    )

    for x in range(MARGIN, width - MARGIN, 8):
        ratio = (x - MARGIN) / max(1, width - MARGIN * 2)
        draw.rectangle((x, 238, min(x + 7, width - MARGIN), 241), fill=blend(CYAN, PURPLE, ratio))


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
        (4, 6, CARD_WIDTH - 3, CARD_HEIGHT - 2),
        radius=CARD_RADIUS,
        fill=(0, 0, 0, 110),
    )
    draw.rounded_rectangle(
        (0, 0, CARD_WIDTH - 1, CARD_HEIGHT - 6),
        radius=CARD_RADIUS,
        fill=blend(CARD_BASE, accent, 0.08),
        outline=blend(CARD_BASE, accent, 0.55),
        width=1,
    )
    image_box = (10, 10, CARD_WIDTH - 10, 182)
    image_background = blend(CARD_BASE, accent, 0.24)
    draw.rounded_rectangle(
        image_box,
        radius=12,
        fill=image_background,
        outline=blend(CARD_BASE, accent, 0.62),
        width=1,
    )
    draw.ellipse(
        (CARD_WIDTH // 2 - 72, 30, CARD_WIDTH // 2 + 72, 174),
        fill=blend(image_background, accent, 0.18),
    )

    if icon is not None:
        icon = icon.copy()
        icon.thumbnail((160, 160), Image.Resampling.LANCZOS)
        icon_x = (CARD_WIDTH - icon.width) // 2
        icon_y = 16 + (160 - icon.height) // 2
        card.alpha_composite(icon, (icon_x, icon_y))
    else:
        draw.ellipse(
            (CARD_WIDTH // 2 - 40, 62, CARD_WIDTH // 2 + 40, 142),
            fill=blend(image_background, accent, 0.35),
        )
        draw.text(
            (CARD_WIDTH // 2, 102),
            "NO IMAGE",
            font=get_font(11, True),
            fill=TEXT_PRIMARY,
            anchor="mm",
        )

    rarity_text = truncate_text(
        draw,
        item["rarity"].upper(),
        get_font(10, True),
        138,
    )
    chip_width = int(draw.textlength(rarity_text, font=get_font(10, True))) + 16
    draw.rounded_rectangle(
        (18, 18, 18 + chip_width, 38),
        radius=10,
        fill=blend((8, 10, 17), accent, 0.32),
        outline=accent,
        width=1,
    )
    draw.text(
        (26, 22),
        rarity_text,
        font=get_font(10, True),
        fill=TEXT_PRIMARY,
    )

    name_font, name_size, name_lines = fit_text(
        draw,
        item["name"],
        CARD_WIDTH - 24,
        2,
        15,
        11,
    )

    for index, line in enumerate(name_lines):
        draw.text(
            (12, 190 + index * (name_size + 3)),
            line,
            font=name_font,
            fill=TEXT_PRIMARY,
        )

    price_text = f"{item['price']:,} V-Bucks"
    price_font = get_font(15, True)
    price_width = draw.textlength(price_text, font=price_font)
    coin_size = 18
    total_width = coin_size + 5 + price_width
    start_x = max(12, int((CARD_WIDTH - total_width) / 2))
    draw_coin(card, coin, start_x, 247, coin_size)
    draw.text(
        (start_x + coin_size + 5, 249),
        price_text,
        font=price_font,
        fill=TEXT_PRIMARY,
    )

    image.paste(card, (x, y), card)


def generate_collage(shop):
    items = shop["items"]
    columns = min(COLUMNS, max(1, len(items)))
    rows = math.ceil(len(items) / columns)
    content_width = columns * CARD_WIDTH + (columns - 1) * CARD_GAP
    width = max(2200, MARGIN * 2 + content_width)
    height = HEADER_HEIGHT + rows * CARD_HEIGHT + (rows - 1) * CARD_GAP + MARGIN
    image = draw_background(width, height)
    draw_header(image, shop["date"], len(items))
    images, coin = download_images(items, shop["vbuck_icon"])
    missing_images = 0

    for index, item in enumerate(items):
        row = index // columns
        column = index % columns
        row_start = row * columns
        row_count = min(columns, len(items) - row_start)
        row_width = row_count * CARD_WIDTH + (row_count - 1) * CARD_GAP
        row_offset = (width - row_width) // 2
        x = row_offset + column * (CARD_WIDTH + CARD_GAP)
        y = HEADER_HEIGHT + row * (CARD_HEIGHT + CARD_GAP)
        icon = images.get(item["image_url"])

        if item["image_url"] and icon is None:
            missing_images += 1

        draw_card(image, x, y, item, icon, coin)

    if missing_images:
        print(f"Used placeholders for {missing_images} item images.")

    return image


def save_shop_image(image):
    image.save(SHOP_IMAGE_FILE, "PNG", optimize=True)

    if SHOP_IMAGE_FILE.stat().st_size <= MAX_IMAGE_BYTES:
        return

    for colors in (256, 192, 128):
        quantized = image.quantize(
            colors=colors,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        )
        quantized.save(SHOP_IMAGE_FILE, "PNG", optimize=True)

        if SHOP_IMAGE_FILE.stat().st_size <= MAX_IMAGE_BYTES:
            return

    scale = 0.85

    while scale >= 0.4:
        size = (int(image.width * scale), int(image.height * scale))

        if size[0] < 1400 or size[1] < 1400:
            break

        resized = image.resize(size, Image.Resampling.LANCZOS)
        resized.quantize(
            colors=128,
            method=Image.Quantize.MEDIANCUT,
            dither=Image.Dither.NONE,
        ).save(SHOP_IMAGE_FILE, "PNG", optimize=True)

        if SHOP_IMAGE_FILE.stat().st_size <= MAX_IMAGE_BYTES:
            return

        scale -= 0.1


def send_discord_notification(webhook_url, shop):
    message = (
        "Fortnite Item Shop has been updated!\n"
        f"Date: {shop['date']}\n"
        f"Items: {len(shop['items'])}"
    )

    with SHOP_IMAGE_FILE.open("rb") as image_file:
        response = requests.post(
            webhook_url,
            data={"content": message},
            files={"files[0]": ("shop.png", image_file, "image/png")},
            timeout=90,
        )

    response.raise_for_status()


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
        collage = generate_collage(shop)
        save_shop_image(collage)
        collage.close()
    except (OSError, ValueError, MemoryError) as error:
        print(f"Could not generate the shop image: {error}")
        return 1

    print(f"Generated shop collage for {len(shop['items'])} items.")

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
