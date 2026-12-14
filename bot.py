import asyncio
import logging
import random
from urllib.parse import quote

import aiohttp
import aioodbc
from bs4 import BeautifulSoup

from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message, BufferedInputFile, CallbackQuery,
    ReplyKeyboardMarkup, KeyboardButton
)
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

# =========================================================
# 1. НАСТРОЙКИ (ТОКЕН БОТА И MS SQL)
# =========================================================
BOT_TOKEN = "7873669923:AAHy-UzU68GLnoSsrvffn61H9PmaaGnXLyg"

# ВАЖНО: замените имя сервера на своё из SELECT @@SERVERNAME
# Пример для локального сервера с Windows-аутентификацией:
DSN = "Driver={SQL Server};Server=DESKTOP-214S97I\\SQLEXPRESS;Database=MusicBotDB;Trusted_Connection=yes;"

BASE_URL = "https://ru.drivemusic.me"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Кэши в памяти
user_search_cache: dict[int, list] = {}
sent_audio_cache: dict[int, dict] = {}


# =========================================================
# 2. КЛАВИАТУРЫ
# =========================================================
def get_main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="⭐ Избранное")
    builder.button(text="🌊 Моя волна")
    builder.button(text="🔍 Поиск")
    builder.adjust(2, 1)
    return builder.as_markup(
        resize_keyboard=True,
        one_time_keyboard=False,
        input_field_placeholder="Введите название трека или имя артиста..."
    )

def get_track_keyboard(msg_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="❤️ В избранное", callback_data=f"fav_{msg_id}")
    return kb.as_markup()


# =========================================================
# 3. ПАРСИНГ DRIVEMUSIC
# =========================================================
def _parse_track_blocks(html: str) -> list:
    soup = BeautifulSoup(html, "html.parser")
    tracks = []
    seen = set()
    for wrap in soup.find_all("div", class_="music-popular-wrapper"):
        try:
            title_tag = wrap.find("a", class_="popular-play-author")
            artist_tag = wrap.find("div", class_="popular-play-composition")
            link_tag = wrap.find("a", class_="popular-download-link")
            if not (title_tag and link_tag):
                continue
            title = title_tag.get_text(strip=True).strip(' "\'\n\r\t')
            artist = artist_tag.get_text(strip=True) if artist_tag else "Неизвестен"
            page_url = link_tag.get("href", "")
            if not page_url:
                continue
            page_url = BASE_URL + page_url if page_url.startswith("/") else page_url
            key = (artist.lower(), title.lower())
            if key in seen:
                continue
            seen.add(key)
            tracks.append({"title": title, "artist": artist, "page_url": page_url})
        except Exception:
            continue
    return tracks


async def search_drivemusic(query: str) -> list:
    q = quote(query)
    endpoints = [
        ("GET", f"{BASE_URL}/?do=search&subaction=search&story={q}", None),
        ("POST", f"{BASE_URL}/index.php?do=search", {
            "do": "search", "subaction": "search", "story": query, "full_search": "1"
        }),
    ]
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        for method, url, data in endpoints:
            try:
                resp = await session.get(url, timeout=10) if method == "GET" else await session.post(url, data=data, timeout=10)
                async with resp:
                    if resp.status == 200:
                        tracks = _parse_track_blocks(await resp.text())
                        if tracks:
                            return tracks[:10]
            except Exception:
                continue
    return []


async def download_track_bytes(session: aiohttp.ClientSession, track: dict):
    try:
        async with session.get(track["page_url"]) as page_resp:
            soup = BeautifulSoup(await page_resp.text(), "html.parser")
        mp3_link = None
        for a in soup.find_all("a", href=True):
            if ".mp3" in a["href"].lower():
                mp3_link = a["href"]
                break
        if not mp3_link:
            return None
        if mp3_link.startswith("//"):
            mp3_link = "https:" + mp3_link
        elif mp3_link.startswith("/"):
            mp3_link = BASE_URL + mp3_link
        session.headers["Referer"] = track["page_url"]
        async with session.get(mp3_link, timeout=60) as r:
            return await r.read() if r.status == 200 else None
    except Exception as e:
        logging.error(f"Ошибка скачивания: {e}")
        return None


# =========================================================
# 4. ПОМОЩНИК: ФОРМИРОВАНИЕ СПИСКА ИЗБРАННОГО
# =========================================================
async def build_favorites_view(user_id: int):
    """
    Возвращает текст сообщения и готовую клавиатуру для списка избранного.
    Возвращает (text, markup). Если пусто — markup=None.
    """
    try:
        async with aioodbc.connect(dsn=DSN) as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT TOP 20 id, artist, title FROM favorites WHERE user_id = ? ORDER BY id DESC",
                    (user_id,)
                )
                rows = await cursor.fetchall()
    except Exception as e:
        logging.error(f"DB error in build_favorites_view: {e}")
        return ("❌ Не удалось подключиться к базе данных MS SQL.", None)

    if not rows:
        return ("⭐ <b>Ваше избранное пусто!</b>\n\nНайдите песню через поиск и нажмите под ней «❤️ В избранное».", None)

    kb = InlineKeyboardBuilder()
    for row in rows:
        db_id, artist, title = row
        label_play = f"🎵 {artist} — {title}"
        if len(label_play) > 35:
            label_play = label_play[:32] + "..."

        # Пара кнопок в одной строке: [Послушать] [Удалить]
        kb.button(text=label_play, callback_data=f"dbplay_{db_id}")
        kb.button(text="🗑️ Удалить", callback_data=f"delfav_{db_id}")

    kb.adjust(2)  # Каждые 2 кнопки — в одну строку (Послушать | Удалить)

    text = f"⭐ <b>Ваша коллекция ({len(rows)} треков):</b>\nНажмите «🎵» для прослушивания или «🗑️» для удаления:"
    return (text, kb.as_markup())


# =========================================================
# 5. ОБРАБОТКА КОМАНД И КНОПОК МЕНЮ
# =========================================================

@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "🎧 <b>Добро пожаловать в Music Bot!</b>\n\n"
        "Воспользуйтесь нижним меню или просто отправьте текст для поиска.",
        parse_mode="HTML",
        reply_markup=get_main_keyboard()
    )


@dp.message(F.text == "⭐ Избранное")
async def show_favorites(message: Message):
    text, markup = await build_favorites_view(message.from_user.id)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "🌊 Моя волна")
async def my_vibe(message: Message):
    msg = await message.answer("🌊 <i>Анализирую ваши вкусы из БД...</i>", parse_mode="HTML")
    try:
        async with aioodbc.connect(dsn=DSN) as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT DISTINCT artist FROM favorites WHERE user_id = ?", (message.from_user.id,)
                )
                rows = await cursor.fetchall()
                artists = [r[0] for r in rows]

        if not artists:
            await msg.edit_text("Для работы «Моей волны» сначала добавьте хотя бы 1 трек в ⭐ Избранное!")
            return

        target_artist = random.choice(artists)
        await msg.edit_text(f"🌊 Подбираю музыку на основе <b>{target_artist}</b>...", parse_mode="HTML")

        tracks = await search_drivemusic(target_artist)
        if not tracks:
            await msg.edit_text("Не удалось сгенерировать волну. Попробуйте позже.")
            return

        random.shuffle(tracks)
        wave_tracks = tracks[:5]
        user_search_cache[message.from_user.id] = wave_tracks

        kb = InlineKeyboardBuilder()
        for i, t in enumerate(wave_tracks):
            label = f"🎧 {t['artist']} — {t['title']}"[:55]
            kb.button(text=label, callback_data=f"play:{message.from_user.id}:{i}")
        kb.adjust(1)

        await msg.edit_text("🌊 <b>Персональная подборка:</b>", reply_markup=kb.as_markup(), parse_mode="HTML")
    except Exception as e:
        logging.error(f"Моя волна ошибка: {e}")
        await msg.edit_text("❌ Ошибка базы данных.")


@dp.message(F.text == "🔍 Поиск")
async def btn_search(message: Message):
    await message.answer("Просто отправьте название трека или имя артиста ✍️")


@dp.message(F.text)
async def handle_search(message: Message):
    query = message.text.strip()
    if len(query) < 2:
        return await message.answer("Запрос слишком короткий.")
    wait = await message.answer("🔎 Ищу на сервере...")

    tracks = await search_drivemusic(query)
    if not tracks:
        await wait.edit_text("😔 Ничего не найдено.")
        return

    user_search_cache[message.from_user.id] = tracks
    kb = InlineKeyboardBuilder()
    for i, t in enumerate(tracks):
        label = f"🎵 {t['artist']} — {t['title']}"[:55]
        kb.button(text=label, callback_data=f"play:{message.from_user.id}:{i}")
    kb.adjust(1)

    await wait.edit_text(f"Найдено <b>{len(tracks)}</b> треков. Выберите один:", reply_markup=kb.as_markup(), parse_mode="HTML")


# =========================================================
# 6. ВОСПРОИЗВЕДЕНИЕ, СОХРАНЕНИЕ, УДАЛЕНИЕ
# =========================================================

@dp.callback_query(F.data.startswith("play:"))
async def handle_play(callback: CallbackQuery):
    _, owner_id_str, idx_str = callback.data.split(":", 2)
    owner_id, idx = int(owner_id_str), int(idx_str)

    if callback.from_user.id != owner_id:
        return await callback.answer("Это чужой поиск!", show_alert=True)

    tracks = user_search_cache.get(owner_id, [])
    if idx >= len(tracks):
        return await callback.answer("Результат устарел. Выполните новый поиск.", show_alert=True)

    track = tracks[idx]
    status = await callback.message.answer(f"⬇️ Загрузка «{track['artist']}»...")
    await callback.answer()

    async with aiohttp.ClientSession(headers=HEADERS) as session:
        data = await download_track_bytes(session, track)

    if not data or len(data) > 49 * 1024 * 1024:
        return await status.edit_text("❌ Ошибка: не удалось скачать или файл > 50 МБ.")

    audio_file = BufferedInputFile(
        data,
        filename=f"{track['artist']} - {track['title']}.mp3"
    )

    try:
        sent_msg = await callback.message.answer_audio(
            audio=audio_file,
            title=track["title"],
            performer=track["artist"]
        )
        await status.delete()

        sent_audio_cache[sent_msg.message_id] = {
            "artist": track["artist"],
            "title": track["title"],
            "file_id": sent_msg.audio.file_id
        }
        await sent_msg.edit_reply_markup(reply_markup=get_track_keyboard(sent_msg.message_id))
    except Exception as e:
        logging.error(f"Send audio error: {e}")
        await status.edit_text("❌ Ошибка отправки аудио в Telegram.")


# --- СОХРАНЕНИЕ В ИЗБРАННОЕ (С ПРОВЕРКОЙ НА ДУБЛИКАТЫ) ---
@dp.callback_query(F.data.startswith("fav_"))
async def add_to_favorites(callback: CallbackQuery):
    msg_id_str = callback.data.replace("fav_", "")
    msg_id = int(msg_id_str)
    track_data = sent_audio_cache.get(msg_id)

    if not track_data:
        return await callback.answer("Данные устарели. Загрузите трек заново.", show_alert=True)

    user_id = callback.from_user.id
    username = callback.from_user.username or "unknown"
    artist, title, file_id = track_data["artist"], track_data["title"], track_data["file_id"]

    try:
        async with aioodbc.connect(dsn=DSN) as conn:
            async with conn.cursor() as cursor:
                # ПРОВЕРКА НА ДУБЛИКАТЫ: тот же file_id или тот же артист + название (без регистра)
                await cursor.execute(
                    """
                    SELECT id FROM favorites 
                    WHERE user_id = ? 
                      AND (file_id = ? OR (LOWER(artist) = LOWER(?) AND LOWER(title) = LOWER(?)))
                    """,
                    (user_id, file_id, artist, title)
                )
                existing = await cursor.fetchone()

                if existing:
                    kb = InlineKeyboardBuilder()
                    kb.button(text="⚠️ Уже в Избранном", callback_data="ignore")
                    await callback.message.edit_reply_markup(reply_markup=kb.as_markup())
                    return await callback.answer("❌ Этот трек уже есть в вашем Избранном!", show_alert=True)

                await cursor.execute(
                    "INSERT INTO favorites (user_id, username, artist, title, file_id) VALUES (?, ?, ?, ?, ?)",
                    (user_id, username, artist, title, file_id)
                )
            await conn.commit()

        kb = InlineKeyboardBuilder()
        kb.button(text="✅ В Избранном", callback_data="ignore")
        await callback.message.edit_reply_markup(reply_markup=kb.as_markup())
        await callback.answer("Сохранено в Избранное! ⭐")
    except Exception as e:
        logging.error(f"Save DB error: {e}")
        await callback.answer("❌ Ошибка базы данных.", show_alert=True)


# --- УДАЛЕНИЕ ИЗ ИЗБРАННОГО ---
@dp.callback_query(F.data.startswith("delfav_"))
async def delete_favorite(callback: CallbackQuery):
    db_id_str = callback.data.replace("delfav_", "")
    db_id = int(db_id_str)
    user_id = callback.from_user.id

    try:
        async with aioodbc.connect(dsn=DSN) as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "DELETE FROM favorites WHERE id = ? AND user_id = ?",
                    (db_id, user_id)
                )
                deleted_rows = cursor.rowcount
            await conn.commit()

        if deleted_rows == 0:
            await callback.answer("Не удалось удалить: трек не найден или это не ваш список.", show_alert=True)
            return

        await callback.answer("✅ Удалено из избранного!")

        # Обновляем список в том же сообщении
        text, markup = await build_favorites_view(user_id)
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")

    except Exception as e:
        logging.error(f"Delete error: {e}")
        await callback.answer("❌ Ошибка при удалении из базы данных.", show_alert=True)


# --- ПРОСЛУШИВАНИЕ ИЗ ИЗБРАННОГО (МГНОВЕННО) ---
@dp.callback_query(F.data.startswith("dbplay_"))
async def play_from_db(callback: CallbackQuery):
    db_id_str = callback.data.replace("dbplay_", "")
    db_id = int(db_id_str)

    try:
        async with aioodbc.connect(dsn=DSN) as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT artist, title, file_id FROM favorites WHERE id = ?",
                    (db_id,)
                )
                row = await cursor.fetchone()
    except Exception as e:
        logging.error(f"Read DB error: {e}")
        return await callback.answer("❌ Ошибка базы данных.", show_alert=True)

    if not row:
        return await callback.answer("Трек не найден.", show_alert=True)

    artist, title, file_id = row
    await callback.answer("Отправляю...")

    try:
        await callback.message.answer_audio(
            audio=file_id,
            title=title,
            performer=artist,
            caption="⭐ Из вашей коллекции"
        )
    except Exception as e:
        logging.error(f"Send audio from DB error: {e}")


@dp.callback_query(F.data == "ignore")
async def ignore_callback(callback: CallbackQuery):
    await callback.answer()


# =========================================================
# 7. ЗАПУСК
# =========================================================
async def main():
    await bot.delete_webhook(drop_pending_updates=True)
    me = await bot.get_me()
    print(f"✅ Бот запущен: @{me.username} | Используется MS SQL: {DSN}")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен пользователем.")