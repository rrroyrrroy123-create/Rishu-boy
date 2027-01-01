import os
import json
import time
import asyncio
import logging
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button
import yt_dlp

load_dotenv()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).parent / "config.json"
config = {}
if CONFIG_PATH.exists():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)

API_ID = config.get("api_id") or os.getenv("API_ID")
API_HASH = config.get("api_hash") or os.getenv("API_HASH")
BOT_TOKEN = config.get("bot_token") or os.getenv("BOT_TOKEN")

# --- Health server (free hosting ke liye) ---
BOT_READY = False


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok bot-ready" if BOT_READY else b"ok waiting-for-env"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()


threading.Thread(target=start_health_server, daemon=True).start()

if not API_ID or not API_HASH or not BOT_TOKEN:
    # Crash mat karo: hosting par env dalne ke baad restart se bot chalega.
    logger.warning(
        "ENV MISSING: API_ID, API_HASH, BOT_TOKEN hosting ke Environment me dalo, phir restart karo."
    )
    threading.Event().wait()

client = TelegramClient("bot_session", int(API_ID), API_HASH)

# Store pending URLs by message ID so callback buttons know which URL to download
PENDING_URLS: dict[int, str] = {}
MAX_FILE_SIZE_MB = int(config.get("max_file_size_mb", 2000))  # Telegram MTProto bot limit is 2 GB


def download_media_sync(url: str, quality: str, output_dir: str) -> tuple[str, str, bool]:
    """
    Downloads video (up to 4K) or audio (MP3) using yt-dlp.
    Returns (file_path, title, is_audio).
    """
    is_audio = quality == "audio"

    if is_audio:
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": os.path.join(output_dir, "%(title).80s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
    else:
        height = int(quality)
        ydl_opts = {
            "format": (
                f"bestvideo[height<={height}]+bestaudio/"
                f"best[height<={height}]/best"
            ),
            "outtmpl": os.path.join(output_dir, "%(title).80s.%(ext)s"),
            "merge_output_format": "mp4",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
        }

    ffmpeg_path = os.getenv("FFMPEG_PATH")
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        base, _ = os.path.splitext(filename)

        if is_audio:
            mp3_path = f"{base}.mp3"
            if os.path.exists(mp3_path):
                filename = mp3_path
        else:
            mp4_path = f"{base}.mp4"
            if os.path.exists(mp4_path):
                filename = mp4_path

        title = info.get("title", "Media")
        return filename, title, is_audio


@client.on(events.NewMessage(pattern=r"^/start$"))
async def start_handler(event: events.NewMessage.Event) -> None:
    await event.respond(
        "नमस्ते! मुझे **YouTube, Instagram** या किसी भी सपोर्टेड प्लेटफॉर्म का लिंक भेजें।\n\n"
        "आप **4K (2160p), 1080p, 720p** या **MP3 ऑडियो** में **2 GB तक** की फाइल डाउनलोड कर सकते हैं।"
    )


@client.on(events.NewMessage)
async def url_handler(event: events.NewMessage.Event) -> None:
    if not event.raw_text or event.raw_text.startswith("/"):
        return

    url = event.raw_text.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        await event.respond("कृपया एक सही वीडियो लिंक (URL) भेजें।")
        return

    buttons = [
        [
            Button.inline("🎬 4K / Best (2160p)", data=b"q:2160"),
            Button.inline("📺 1080p (Full HD)", data=b"q:1080"),
        ],
        [
            Button.inline("📱 720p (HD)", data=b"q:720"),
            Button.inline("🎵 Audio (MP3)", data=b"q:audio"),
        ],
    ]

    msg = await event.respond("क्वालिटी चुनें:", buttons=buttons)
    PENDING_URLS[msg.id] = url


@client.on(events.CallbackQuery(pattern=rb"^q:(.+)$"))
async def quality_callback(event: events.CallbackQuery.Event) -> None:
    quality = event.pattern_match.group(1).decode("utf-8")
    msg_id = event.message_id
    url = PENDING_URLS.pop(msg_id, None)

    if not url:
        await event.answer("यह लिंक एक्सपायर हो गया है, कृपया दोबारा भेजें।", alert=True)
        return

    await event.answer()
    label = "MP3 Audio" if quality == "audio" else f"{quality}p"
    await event.edit(f"⏳ **{label}** में डाउनलोड हो रहा है, कृपया प्रतीक्षा करें...")

    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            file_path, title, is_audio = await asyncio.to_thread(
                download_media_sync, url, quality, tmp_dir
            )

            if not os.path.exists(file_path):
                await event.edit("❌ फाइल डाउनलोड नहीं हो सकी।")
                return

            file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
            if file_size_mb > MAX_FILE_SIZE_MB:
                await event.edit(
                    f"❌ फाइल का साइज {file_size_mb:.1f} MB है, जो Telegram की 2 GB (2000 MB) लिमिट से बड़ा है।"
                )
                return

            await event.edit(f"⬆️ अपलोड हो रहा है ({file_size_mb:.1f} MB)...")

            last_update = 0.0

            async def progress_callback(current: int, total: int) -> None:
                nonlocal last_update
                now = time.monotonic()
                if now - last_update >= 5 and total > 0:
                    last_update = now
                    pct = (current / total) * 100
                    try:
                        await event.edit(
                            f"⬆️ अपलोड हो रहा है: **{pct:.0f}%** ({file_size_mb:.1f} MB)"
                        )
                    except Exception:
                        pass

            await client.send_file(
                event.chat_id,
                file=file_path,
                caption=title[:1024],
                supports_streaming=not is_audio,
                progress_callback=progress_callback,
            )

            await event.delete()

        except Exception as e:
            logger.error("Error processing %s: %s", url, e)
            await event.edit(
                "❌ डाउनलोड करने में समस्या आई। कृपया सुनिश्चित करें कि लिंक पब्लिक और सही है।"
            )


def main() -> None:
    global BOT_READY
    logger.info("Starting Telethon 4K Video Bot...")
    client.start(bot_token=BOT_TOKEN)
    BOT_READY = True
    client.run_until_disconnected()


if __name__ == "__main__":
    main()
