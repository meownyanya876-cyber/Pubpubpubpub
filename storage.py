import json
import logging
import os
import sqlite3
from contextlib import closing
from typing import Dict
from models import Game
from config import bot

DB_FILE = "data/games.sqlite3"
LEGACY_DATA_FILE = "data/games.json"

active_games = {}

def _ensure_db():
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS games (
                chat_id INTEGER PRIMARY KEY,
                data TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_settings (
                chat_id INTEGER PRIMARY KEY,
                invis_mode INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()

def get_invis_mode(chat_id: int) -> bool:
    _ensure_db()
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute("SELECT invis_mode FROM chat_settings WHERE chat_id = ?", (int(chat_id),)).fetchone()
        return bool(row[0]) if row else False

def toggle_invis_mode(chat_id: int) -> bool:
    _ensure_db()
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT invis_mode FROM chat_settings WHERE chat_id = ?", (int(chat_id),)).fetchone()
        enabled = not bool(row[0]) if row else True
        conn.execute(
            "INSERT INTO chat_settings (chat_id, invis_mode) VALUES (?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET invis_mode = excluded.invis_mode",
            (int(chat_id), int(enabled)),
        )
        conn.commit()
        return enabled

async def safe_callback_answer(callback, text: str = "", show_alert: bool = False):
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except Exception as e:
        error_str = str(e).lower()
        if "query is too old" in error_str or "query id is invalid" in error_str or "response timeout expired" in error_str:
            logging.debug(f"Прострочений запит із кнопки проігноровано: {e}")
        else:
            logging.error(f"Помилка відповіді на запит із кнопки: {e}")

async def save_games(games: Dict[int, Game]):
    _ensure_db()
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        stored_chat_ids = set()
        for chat_id, game in games.items():
            stored_chat_ids.add(int(chat_id))
            conn.execute(
                """
                INSERT INTO games (chat_id, data, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(chat_id) DO UPDATE SET
                    data = excluded.data,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (int(chat_id), json.dumps(game.to_dict(), ensure_ascii=False))
            )
        if stored_chat_ids:
            placeholders = ",".join("?" for _ in stored_chat_ids)
            conn.execute(
                f"DELETE FROM games WHERE chat_id NOT IN ({placeholders})",
                tuple(stored_chat_ids)
            )
        else:
            conn.execute("DELETE FROM games")
        conn.commit()

async def load_games() -> Dict[int, Game]:
    _ensure_db()
    games = {}
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        rows = conn.execute("SELECT chat_id, data FROM games").fetchall()
        for chat_id, data in rows:
            try:
                games[int(chat_id)] = Game.from_dict(json.loads(data))
            except Exception as e:
                logging.error(f"Не вдалося завантажити гру {chat_id} із SQLite: {e}", exc_info=True)
    if games:
        return games
    if os.path.exists(LEGACY_DATA_FILE):
        try:
            with open(LEGACY_DATA_FILE, "r", encoding="utf-8") as f:
                content = f.read()
            if content:
                games_dict = json.loads(content)
                for chat_id_str, game_data in games_dict.items():
                    games[int(chat_id_str)] = Game.from_dict(game_data)
                if games:
                    await save_games(games)
        except Exception as e:
            logging.error(f"Не вдалося перенести ігри з JSON до SQLite: {e}", exc_info=True)
    return games

async def get_group_invite_link(game: Game) -> str:
    if game.group_invite_link:
        return game.group_invite_link

    try:
        chat = await bot.get_chat(game.chat_id)
        invite_link = chat.invite_link or await chat.export_invite_link()
        game.group_invite_link = invite_link
        await save_games(active_games)
        return invite_link
    except Exception as e:
        logging.error(f"Не вдалося отримати посилання на групу: {e}")
        return f"https://t.me/{(await bot.get_me()).username}"

