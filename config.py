import logging
import os
from enum import Enum

from aiogram import Bot, Dispatcher, Router
from aiogram.fsm.storage.memory import MemoryStorage

TOKEN_PLACEHOLDER = "ВСТАВТЕ_КЛЮЧ"
API_TOKEN = os.getenv("API_TOKEN", TOKEN_PLACEHOLDER).strip()
if not API_TOKEN or API_TOKEN == TOKEN_PLACEHOLDER:
    raise SystemExit("API_TOKEN: вставте тут ключ, задавши токен бота в змінній середовища API_TOKEN.")

logging.basicConfig(level=logging.INFO)

mafia_logger = logging.getLogger("mafia")
mafia_logger.setLevel(logging.INFO)
os.makedirs("data", exist_ok=True)
mafia_handler = logging.FileHandler("data/mafia.log", encoding="utf-8")
mafia_handler.setFormatter(logging.Formatter("%(asctime)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
mafia_logger.addHandler(mafia_handler)
mafia_logger.propagate = False

bot = Bot(token=API_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
router = Router()
dp.include_router(router)

NIGHT_DURATION = 50
DAY_DISCUSSION_DURATION = 55
VOTING_DURATION = 55

class PlayerRole(Enum):
    CIVILIAN = "civilian"
    MAFIA = "mafia"
    SHERIFF = "sheriff"
    DON = "don"
    ADVOCATE = "advocate"
    DOCTOR = "doctor"
    MANIAC = "maniac"
    JUDGE = "judge"
    LOVER = "lover"
    VAMPIRE = "vampire"
    BUM = "bum"
    ADMIRER = "admirer"
    SERGEANT = "sergeant"
    GENERAL = "general"
    LUCKY = "lucky"
    WEREWOLF = "werewolf"
    JOURNALIST = "journalist"
    KAMIKAZE = "kamikaze"
    TWO_FACED = "two_faced"

NIGHT_PHOTO = "AgACAgIAAyEFAATBcV3tAAPZaRm1aRjlRQVXtWD1XAYaN8kPek0AAhsOaxslJtBIR7xaizzvFVIBAAMCAAN5AAM2BA"
MORNING_PHOTO = "AgACAgIAAyEFAATBcV3tAAPbaRm1r76uNAxxVChQnJZ6H0C-8tIAAh0OaxslJtBIiLzDshPRKs4BAAMCAAN5AAM2BA"

