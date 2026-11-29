import os
import logging
import asyncio
import re
from urllib.parse import urlsplit

from aiohttp import web
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

from config import API_TOKEN, TOKEN_PLACEHOLDER, bot, dp
import storage
from storage import load_games
from registration import router as registration_router
from callbacks import router as callbacks_router
from messages import router as messages_router

dp.include_router(registration_router)
dp.include_router(callbacks_router)
dp.include_router(messages_router)

BOT_MODE = os.getenv("BOT_MODE", "webhook").lower()

async def load_active_games():
    loaded_games = await load_games()
    storage.active_games.clear()
    storage.active_games.update(loaded_games)
    logging.info("Ігри завантажено зі сховища.")

async def polling_main():
    await load_active_games()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

async def health_check(request):
    return web.Response(text="Сервер вебхука бота працює")

def webhook_main():
    url = os.getenv("WEBHOOK_URL", "").strip()
    host = os.getenv("WEBHOOK_HOST", "").strip()
    path = os.getenv("WEBHOOK_PATH") or urlsplit(url).path or "/webhook"
    url = url or (f"https://{host}{path}" if host else "")
    endpoint = urlsplit(url)
    if endpoint.scheme != "https" or not endpoint.netloc or endpoint.path != path:
        raise SystemExit("WEBHOOK_URL: вставте HTTPS-адресу вебхука зі шляхом до обробника.")
    if API_TOKEN in url:
        raise SystemExit("WEBHOOK_URL: використайте адресу вебхука без токена бота.")

    secret = os.getenv("WEBHOOK_SECRET", TOKEN_PLACEHOLDER).strip()
    if secret == API_TOKEN or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret):
        raise SystemExit("WEBHOOK_SECRET: вставте окремий ключ із латинських літер, цифр, дефісів або підкреслень.")

    try:
        port = int(os.getenv("WEBAPP_PORT", "ВСТАВТЕ_ПОРТ"))
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise SystemExit("WEBAPP_PORT: вставте номер порту в змінну середовища WEBAPP_PORT.")

    async def on_startup():
        await load_active_games()
        await bot.set_webhook(url, secret_token=secret, drop_pending_updates=True)
        logging.info("Вебхук налаштовано.")

    dp.startup.register(on_startup)
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=secret).register(app, path=path)
    setup_application(app, dp, bot=bot)
    web.run_app(app, host=os.getenv("WEBAPP_HOST", "0.0.0.0"), port=port)

if __name__ == '__main__':
    os.makedirs("data", exist_ok=True)
    if BOT_MODE == "polling":
        asyncio.run(polling_main())
    else:
        webhook_main()
