import asyncio
import logging
from html import escape
from typing import Dict
from aiogram.types import Message, ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.filters import Command
from aiogram import F

from aiogram import Router
from config import bot, NIGHT_PHOTO, mafia_logger, PlayerRole

router = Router()
from models import Player, Game
from storage import active_games, save_games, get_group_invite_link, safe_callback_answer, get_invis_mode, toggle_invis_mode
from roles import assign_classic_roles, send_roles_to_players, reveal_advocate_and_mafia, reveal_sheriff_and_sergeant, get_role_emoji, get_role_name
from statistics import get_top_players, get_player_stats
from utils import send_players_list
from night_phase import send_night_actions_to_players, night_timer

game_start_locks: Dict[int, asyncio.Lock] = {}
registration_locks: Dict[int, asyncio.Lock] = {}
BOT_ADMIN_IDS = frozenset({1189274573, 7351766067, 6389038882, 1022109375})

@router.message(Command("invis"))
async def cmd_invis(message: Message):
    if not message.from_user or message.from_user.id not in BOT_ADMIN_IDS:
        await message.answer('У вас немає прав на використання цієї команди!')
        return
    if message.chat.type not in ["group", "supergroup"]:
        await message.answer('Ця команда працює тільки в групових чатах!')
        return
    game = active_games.get(message.chat.id)
    if game and game.is_active:
        await message.answer('<b>Дочекайтеся завершення гри.</b>', parse_mode="HTML")
        return
    try:
        enabled = toggle_invis_mode(message.chat.id)
    except Exception:
        logging.exception('Не вдалося змінити видимість дій у чаті %s', message.chat.id)
        await message.answer('Не вдалося змінити налаштування. Спробуйте ще раз.')
        return
    status = 'вимкнено' if enabled else 'увімкнено'
    await message.answer(f"<b>Показ дій ролі {status}</b>", parse_mode="HTML")

@router.message(Command("start"))
async def cmd_start(message: Message):
    if message.chat.type == "private":
        await handle_private_start(message)
    else:
        await message.answer(
            '🎮 Вітаємо в «Мафії»!\n\n'
            'Щоб запустити гру, скористайтеся командою /startmafia',
            reply_markup=ReplyKeyboardRemove()
        )

async def handle_private_start(message: Message):
    user_id = message.from_user.id
    username = message.from_user.username or message.from_user.first_name
    first_name = message.from_user.first_name

    target_game = None
    target_chat_id = None
    command_parts = (message.text or "").split(maxsplit=1)
    join_chat_id = None
    if len(command_parts) > 1 and command_parts[1].startswith("join_"):
        try:
            join_chat_id = int(command_parts[1].split("_", 1)[1])
        except ValueError:
            join_chat_id = None

    if join_chat_id is not None:
        game = active_games.get(join_chat_id)
        if game and not game.is_active and game.registration_message_id:
            target_game = game
            target_chat_id = join_chat_id
    else:
        open_games = [
            (chat_id, game)
            for chat_id, game in active_games.items()
            if not game.is_active and game.registration_message_id
        ]
        if len(open_games) == 1:
            target_chat_id, target_game = open_games[0]
        elif len(open_games) > 1:
            await message.answer(
                '❌ Відкрито кілька реєстрацій.\n\n'
                'Натисніть кнопку «Приєднатися» у потрібній групі.',
                reply_markup=ReplyKeyboardRemove()
            )
            return

    if not target_game:
        await message.answer(
            '❌ Наразі немає відкритої реєстрації на гру в «Мафію».\n\n'
            'Попросіть адміністратора створити гру в груповому чаті!',
            reply_markup=ReplyKeyboardRemove()
        )
        return

    if target_chat_id not in registration_locks:
        registration_locks[target_chat_id] = asyncio.Lock()
    
    reg_lock = registration_locks[target_chat_id]
    
    async with reg_lock:
        player_exists = any(p.user_id == user_id for p in target_game.players)
        if player_exists:
            await message.answer(
                '✅ Ти вже приєднався до цієї гри!',
                reply_markup=ReplyKeyboardRemove()
            )
            return

        new_player = Player(user_id, username, first_name, target_chat_id)
        target_game.players.append(new_player)
        await save_games(active_games)

    try:
        invite_link = await get_group_invite_link(target_game)

        group_keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text='🎮 Перейти до групи',
                        url=invite_link
                    )
                ]
            ]
        )
    except Exception as e:
        logging.error(f"Не вдалося отримати посилання на групу: {e}")
        group_keyboard = None

    await message.answer(
        '✅ Ти приєднався до гри!',
        reply_markup=group_keyboard
    )

    await update_registration_message(target_game)

async def update_registration_message(game: Game):
    if not game.registration_message_id:
        return

    players_list = []
    for player in game.players:
        player_link = f'<a href="tg://user?id={player.user_id}">{escape(player.first_name)}</a>'
        players_list.append(player_link)
    
    players_text = ", ".join(players_list) if players_list else ""

    try:
        invite_link = await get_group_invite_link(game)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text='Приєднатися', url=f"https://t.me/{(await bot.get_me()).username}?start=join_{game.chat_id}")]
            ]
        )

        if players_text:
            registration_text = (
                f"<b>Триває набір на гру</b>\n"
                f"<i>Зареєструвалися:</i>\n"
                f"{players_text}\n\n"
                f"Усього {len(game.players)} ос."
            )
        else:
            registration_text = '<b>Триває набір на гру</b>'

        try:
            await bot.edit_message_text(
                chat_id=game.chat_id,
                message_id=game.registration_message_id,
                text=registration_text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося оновити повідомлення про реєстрацію: {e}")
    except Exception as e:
        logging.error(f"Помилка оновлення повідомлення про реєстрацію: {e}")

def can_start_game(player_count: int) -> Dict:
    valid_counts = [4, 5, 6, 7, 8, 9, 10]
    if player_count in valid_counts:
        return {"can_start": True, "required": player_count}
    else:
        for count in valid_counts:
            if player_count < count:
                return {"can_start": False, "required": count}
        return {"can_start": False, "required": 10}

@router.message(Command("startmafia"))
async def cmd_start_game(message: Message):
    if message.chat.type not in ["group", "supergroup"]:
        await message.answer('❌ Ця команда працює тільки в групових чатах!')
        return

    chat_id = message.chat.id

    if chat_id not in game_start_locks:
        game_start_locks[chat_id] = asyncio.Lock()
    
    lock = game_start_locks[chat_id]
    
    async with lock:
        if chat_id not in active_games:
            active_games[chat_id] = Game(chat_id)

        game = active_games[chat_id]

        if game.is_active:
            await message.answer('❌ У цьому чаті вже триває гра!')
            return

        if len(game.players) >= 4:
            start_check = can_start_game(len(game.players))
            if start_check["can_start"]:
                try:
                    if game.registration_message_id:
                        try:
                            await bot.unpin_chat_message(chat_id=chat_id, message_id=game.registration_message_id)
                        except Exception as e:
                            logging.error(f"Не вдалося відкріпити повідомлення: {e}")
                        try:
                            await bot.delete_message(chat_id=chat_id, message_id=game.registration_message_id)
                        except Exception as e:
                            logging.error(f"Не вдалося видалити повідомлення про реєстрацію: {e}")
                except Exception as e:
                    logging.error(f"Помилка видалення повідомлення про реєстрацію: {e}")

                game.invis_mode = get_invis_mode(chat_id)
                game.is_active = True
                game.ended = False
                game.day_number = 1
                game.registration_message_id = None
                game.night_actions = {}
                game.votes = {}
                game.night_kills = []
                game.night_visits = {}
                game.sheriff_check_target = None
                game.sheriff_check_result = None
                game.lover_blocked_players = []
                game.vampire_bite_target = None
                game.vampire_last_bite_target = None
                game.vampire_can_bite_this_night = True
                game.judge_vampire_buff = False
                game.judge_alibi_buff = False
                game.bum_visit_target = None
                game.candidate_for_execution = None
                game.final_votes = {"execute": set(), "pardon": set()}
                game.final_vote_message_id = None
                game.death_note_message = {}
                game.werewolf_transformations = {}
                game.current_phase = "waiting"
                await save_games(active_games)

                mafia_logger.info(f"=== НОВА ГРА ===")
                mafia_logger.info(f"Чат: {chat_id}, гравців: {len(game.players)}")
                await assign_classic_roles(game)
                game.invis_initial_roles = [p.role.value for p in game.players if p.role]
                await save_games(active_games)

                try:
                    invite_link = await get_group_invite_link(game)

                    night_keyboard = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(
                                    text='🎮 Перейти до бота',
                                    url=f"https://t.me/{(await bot.get_me()).username}"
                                )
                            ]
                        ]
                    )
                except Exception as e:
                    logging.error(f"Не вдалося створити клавіатуру: {e}")
                    night_keyboard = None

                try:
                    await bot.send_photo(
                        game.chat_id,
                        photo=NIGHT_PHOTO,
                        caption='🌙 Настає ніч ❄️\n'
                               'На вулиці міста виходять лише найвідважніші.\n'
                               'Уранці спробуємо їх порахувати…',
                        reply_markup=night_keyboard
                    )
                except Exception as e:
                    logging.error(f"Не вдалося надіслати нічне фото: {e}")
                    await bot.send_message(
                        game.chat_id,
                        '🌙 Настає ніч ❄️\n'
                        'На вулиці міста виходять лише найвідважніші.\n'
                        'Уранці спробуємо їх порахувати…',
                        reply_markup=night_keyboard
                    )

                await asyncio.sleep(1)

                await send_players_list(game)

                await send_roles_to_players(game)

                await reveal_advocate_and_mafia(game)

                await reveal_sheriff_and_sergeant(game)

                night_ready_event = asyncio.Event()
                game.night_ready_event = night_ready_event
                try:
                    await send_night_actions_to_players(game)
                    if not game.is_active or active_games.get(chat_id) is not game or game.night_ready_event is not night_ready_event:
                        return
                    game.night_timer = asyncio.create_task(night_timer(game))
                    game.current_phase = "night"
                    await save_games(active_games)
                finally:
                    night_ready_event.set()
                return
            else:
                if game.registration_message_id:
                    try:
                        await bot.unpin_chat_message(chat_id=chat_id, message_id=game.registration_message_id)
                    except Exception as e:
                        logging.error(f"Не вдалося відкріпити повідомлення: {e}")
                    try:
                        await bot.delete_message(chat_id=chat_id, message_id=game.registration_message_id)
                    except Exception as e:
                        logging.error(f"Не вдалося видалити повідомлення про реєстрацію: {e}")
                game.players = []
                game.registration_message_id = None
                await save_games(active_games)
                await message.answer('Замало гравців, щоб розпочати гру…')
                return
        else:
            if game.registration_message_id:
                await message.answer('❌ У цьому чаті вже триває набір на гру! Дочекайтеся завершення.')
                return

            await start_registration(message)

@router.message(Command("stopmafia"))
async def cmd_stop_game(message: Message):
    if not message.from_user or message.from_user.id not in BOT_ADMIN_IDS:
        await message.answer('У вас немає прав на використання цієї команди!')
        return
    
    if message.chat.type not in ["group", "supergroup"]:
        await message.answer('Ця команда працює тільки в групових чатах!')
        return

    chat_id = message.chat.id

    if chat_id not in active_games:
        await message.answer('❌ У цьому чаті немає активної гри!')
        return

    game = active_games[chat_id]
    ready_event = getattr(game, "night_ready_event", None)
    if ready_event is not None:
        game.night_ready_event = None
        ready_event.set()
    
    if not game.is_active and (game.registration_message_id or game.players):
        if game.registration_message_id:
            try:
                await bot.unpin_chat_message(chat_id=chat_id, message_id=game.registration_message_id)
            except Exception as e:
                logging.error(f"Не вдалося відкріпити повідомлення: {e}")
            try:
                await bot.delete_message(chat_id=chat_id, message_id=game.registration_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення про реєстрацію: {e}")
        
        game.players = []
        game.registration_message_id = None
        await save_games(active_games)
        
        await message.answer('<b>Адміністратор зупинив реєстрацію.</b>', parse_mode="HTML")
        return
    
    if not game.is_active:
        await message.answer('❌ У цьому чаті немає активної гри!')
        return

    game.is_active = False
    if game.night_timer and not game.night_timer.done():
        game.night_timer.cancel()
    if game.day_timer and not game.day_timer.done():
        game.day_timer.cancel()
    if game.voting_timer and not game.voting_timer.done():
        game.voting_timer.cancel()
    if game.final_voting_timer and not game.final_voting_timer.done():
        game.final_voting_timer.cancel()
    
    game.players = []
    game.registration_message_id = None
    await save_games(active_games)
    
    await message.answer(' Адміністратор зупинив гру.')

@router.message(Command("roles"))
async def cmd_roles(message: Message):
    from config import PlayerRole
    
    role_short_descriptions = {
        PlayerRole.SHERIFF: 'Місто чекає, що ти наведеш лад. Уночі перевір гравця на зв’язок із мафією або вистріли в того, кого вважаєш небезпечним.',
        PlayerRole.SERGEANT: 'Ти союзник комісара й знаєш, кого він перевіряє вночі. Якщо комісар загине, посядеш його місце й зможеш перевіряти гравців або стріляти.',
        PlayerRole.GENERAL: 'Ти в команді комісара й бачиш його нічні дії. Поки комісар і сержант живі, тебе не можна вбити вночі. Удень твій голос рахується за два.',
        PlayerRole.DOCTOR: 'Уночі від тебе залежить життя обраного гравця. Можеш врятувати його від убивства. Одного й того самого гравця можна лікувати лише через ніч.',
        PlayerRole.ADMIRER: 'Ти можеш урятувати гравця від нічної смерті. Одного й того самого гравця можна захищати лише через ніч.',
        PlayerRole.LOVER: 'Уночі обери, до кого піти. Цей гравець пропустить нічний хід, а вдень не зможе писати в чат і голосувати.',
        PlayerRole.BUM: 'Завітай до будь-якого гравця по пляшку. Так ти можеш стати свідком убивства.',
        PlayerRole.LUCKY: 'Першу спробу тебе вбити ти переживеш завдяки удачі.',
        PlayerRole.CIVILIAN: 'У тебе немає нічних здібностей, зате твій голос може відправити мафію на страту.',
        PlayerRole.DON: 'У цьому місті всі тебе бояться. Ти головний у мафії, і останнє слово щодо нічної жертви за тобою.',
        PlayerRole.VAMPIRE: 'Ти працюєш на мафію. Укуси гравця, щоб наступного дня проголосувати замість нього. Кусати можна через ніч.',
        PlayerRole.ADVOCATE: 'Ти працюєш на мафію. До біса кодекс — ти сила, ти закон. Уночі обери гравця й дай йому алібі. Удень його не можна буде стратити, а Коханка не зможе заблокувати його нічну дію. Одного й того самого гравця можна прикривати лише через ніч.',
        PlayerRole.MAFIA: 'Ти особистий раб дона, і його слово для тебе закон. Уночі разом із мафією обирай жертву, а вдень приховуй, на кого працюєш.',
        PlayerRole.MANIAC: 'Щоночі можеш убити гравця, а один раз за гру — натомість вилікувати себе. Твоя мета — залишитися віч-на-віч із будь-ким.',
        PlayerRole.WEREWOLF: 'Якщо тебе вб’є мафія, перейдеш на її бік. Якщо комісар — станеш сержантом. Від руки Маніяка не врятуєшся.',
        PlayerRole.JOURNALIST: 'Ти працюєш на мафію й розкриваєш для неї чужі таємниці. Дізнаєшся роль гравця, якщо візьмеш інтерв’ю в Лікаря або Коханки. Разом із мафією обирай нічну жертву.',
        PlayerRole.TWO_FACED: 'Спочатку ти не знаєш мафію, а вона не знає тебе. Знайдеш її вночі — приєднаєшся до неї й отримаєш власне нічне вбивство.',
        PlayerRole.KAMIKAZE: 'Якщо мафія вб’є тебе вночі, підірвешся разом із нею. Якщо тебе стратять, зможеш забрати із собою мафіозі.',
        PlayerRole.JUDGE: 'Першої ночі обери бік мирних або мафії. За рівності голосів під час страти перевагу має твоя сторона. Один раз за гру можеш скасувати страту.'
    }
    civilian_roles = [
        PlayerRole.SHERIFF,
        PlayerRole.SERGEANT,
        PlayerRole.GENERAL,
        PlayerRole.DOCTOR,
        PlayerRole.ADMIRER,
        PlayerRole.LOVER,
        PlayerRole.BUM,
        PlayerRole.LUCKY,
        PlayerRole.CIVILIAN
    ]
    
    mafia_roles = [
        PlayerRole.DON,
        PlayerRole.VAMPIRE,
        PlayerRole.ADVOCATE,
        PlayerRole.JOURNALIST,
        PlayerRole.TWO_FACED,
        PlayerRole.MAFIA
    ]
    
    solo_roles = [
        PlayerRole.MANIAC,
        PlayerRole.WEREWOLF,
        PlayerRole.KAMIKAZE,
        PlayerRole.JUDGE
    ]
    
    roles_text = '<b>📋 Список ролей</b>\n\n'
    
    roles_text += '<b><u>1. За мирних жителів:</u></b>\n\n'
    for role in civilian_roles:
        role_emoji = get_role_emoji(role)
        role_name = get_role_name(role)
        role_desc = role_short_descriptions.get(role, "")
        roles_text += f"{role_emoji} <b>{role_name}</b> - {role_desc}\n\n"
    
    roles_text += '<b><u>2. За мафію:</u></b>\n\n'
    for role in mafia_roles:
        role_emoji = get_role_emoji(role)
        role_name = get_role_name(role)
        role_desc = role_short_descriptions.get(role, "")
        roles_text += f"{role_emoji} <b>{role_name}</b> - {role_desc}\n\n"
    
    roles_text += '<b><u>3. Одинаки:</u></b>\n\n'
    for role in solo_roles:
        role_emoji = get_role_emoji(role)
        role_name = get_role_name(role)
        role_desc = role_short_descriptions.get(role, "")
        roles_text += f"{role_emoji} <b>{role_name}</b> - {role_desc}\n\n"
    
    await message.answer(roles_text, parse_mode="HTML")

@router.message(Command("statisticm"))
async def cmd_player_statistics(message: Message):
    player_stats = get_player_stats(message.from_user.id)
    if not player_stats or player_stats.get("total_games", 0) == 0:
        await message.answer('Твоєї статистики ще немає.')
        return

    total_games = player_stats.get("total_games", 0)
    total_wins = player_stats.get("total_wins", 0)
    civilian_games = player_stats.get("civilian_games", 0)
    civilian_wins = player_stats.get("civilian_wins", 0)
    mafia_games = player_stats.get("mafia_games", 0)
    mafia_wins = player_stats.get("mafia_wins", 0)
    solo_games = player_stats.get("solo_games", 0)
    solo_wins = player_stats.get("solo_wins", 0)

    total_winrate = (total_wins / total_games * 100) if total_games else 0
    civilian_winrate = (civilian_wins / civilian_games * 100) if civilian_games else 0
    mafia_winrate = (mafia_wins / mafia_games * 100) if mafia_games else 0
    solo_winrate = (solo_wins / solo_games * 100) if solo_games else 0
    player_link = f'<a href="tg://user?id={message.from_user.id}">{escape(player_stats.get("first_name", message.from_user.first_name))}</a>'

    stats_text = (
        f"<b>╔══ 🤵 Паспорт гравця 🤵 ══╗</b>\n"
        f"　　　　 \n"
        f"                {player_link} \n\n"
        f"<b>⭐️ MMR: {player_stats.get('mmr', 500)}</b>\n"
        f"<b>🎮 Зіграно ігор: {total_games}</b>\n"
        f"<b>🏆 Перемог: {total_wins}</b>\n"
        f"<b>📈 Частка перемог: {total_winrate:.0f}%</b>\n"
        f"<b>👨🏼 Мирні — {civilian_wins}/{civilian_games} | {civilian_winrate:.0f}%</b>\n"
        f"<b>🤵 Мафія — {mafia_wins}/{mafia_games} | {mafia_winrate:.0f}%</b>\n\n"
        f"<b>╚════════════════════╝</b>"
    )

    await message.answer(stats_text, parse_mode="HTML")

async def start_registration(message: Message):
    chat_id = message.chat.id

    if chat_id not in active_games:
        active_games[chat_id] = Game(chat_id)

    if active_games[chat_id].is_active:
        await message.answer('❌ У цьому чаті вже триває гра!')
        return

    game = active_games[chat_id]
    
    if not game.players:
        game.players = []

    players_list = []
    if game.players:
        for player in game.players:
            player_link = f'<a href="tg://user?id={player.user_id}">{escape(player.first_name)}</a>'
            players_list.append(player_link)
        players_text = ", ".join(players_list)
    else:
        players_text = ""

    try:
        invite_link = await get_group_invite_link(game)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text='Приєднатися', url=f"https://t.me/{(await bot.get_me()).username}?start=join_{chat_id}")]
            ]
        )
    except Exception as e:
        logging.error(f"Помилка створення клавіатури: {e}")
        keyboard = None

    if players_text:
        registration_text = (
            f"<b>Триває набір на гру</b>\n"
            f"<i>Зареєструвалися:</i>\n"
            f"{players_text}\n\n"
            f"Усього {len(game.players)} ос."
        )
    else:
        registration_text = '<b>Триває набір на гру</b>'

    if game.registration_message_id:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=game.registration_message_id,
                text=registration_text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося оновити повідомлення про реєстрацію: {e}")
            registration_message = await message.answer(
                registration_text,
                reply_markup=keyboard,
                parse_mode="HTML"
            )
            game.registration_message_id = registration_message.message_id
            try:
                await bot.pin_chat_message(chat_id=chat_id, message_id=registration_message.message_id)
            except Exception as e:
                logging.error(f"Не вдалося закріпити повідомлення: {e}")
    else:
        registration_message = await message.answer(
            registration_text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        game.registration_message_id = registration_message.message_id
        try:
            await bot.pin_chat_message(chat_id=chat_id, message_id=registration_message.message_id)
        except Exception as e:
            logging.error(f"Не вдалося закріпити повідомлення: {e}")

    await save_games(active_games)

@router.callback_query(F.data.startswith("start_game_"))
async def start_game_callback(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[2])

    if chat_id not in active_games:
        await safe_callback_answer(callback, '❌ Гру не знайдено!')
        return

    game = active_games[chat_id]

    if game.is_active:
        await safe_callback_answer(callback, '❌ Гра вже почалася!')
        return

    start_check = can_start_game(len(game.players))
    if not start_check["can_start"]:
        await safe_callback_answer(callback, f"❌ Неможливо почати гру з {len(game.players)} гравцями! Потрібно {start_check['required']}")
        return

    if len(game.players) == 0:
        await safe_callback_answer(callback, '❌ Немає зареєстрованих гравців!')
        return

    try:
        member = await bot.get_chat_member(chat_id, callback.from_user.id)
        if member.status not in ["administrator", "creator"]:
            await safe_callback_answer(callback, '❌ Тільки адміністратор може почати гру!')
            return
    except Exception as e:
        logging.error(f"Не вдалося перевірити права адміністратора: {e}")
        await safe_callback_answer(callback, '❌ Не вдалося перевірити права адміністратора!')
        return

    mafia_logger.info(f"=== НОВА ГРА ===")
    mafia_logger.info(f"Чат: {chat_id}, гравців: {len(game.players)}")
    game.invis_mode = get_invis_mode(chat_id)
    game.is_active = True
    game.ended = False
    game.day_number = 1
    game.night_actions = {}
    game.votes = {}
    game.night_kills = []
    game.night_visits = {}
    game.sheriff_check_target = None
    game.sheriff_check_result = None
    game.lover_blocked_players = []
    game.vampire_bite_target = None
    game.vampire_last_bite_target = None
    game.vampire_can_bite_this_night = True
    game.judge_vampire_buff = False
    game.judge_alibi_buff = False
    game.bum_visit_target = None
    game.candidate_for_execution = None
    game.final_votes = {"execute": set(), "pardon": set()}
    game.final_vote_message_id = None
    game.death_note_message = {}
    game.werewolf_transformations = {}
    game.current_phase = "waiting"
    await save_games(active_games)

    try:
        if game.registration_message_id:
            try:
                await bot.unpin_chat_message(chat_id=chat_id, message_id=game.registration_message_id)
            except Exception as e:
                logging.error(f"Не вдалося відкріпити повідомлення: {e}")
            try:
                await bot.delete_message(chat_id=chat_id, message_id=game.registration_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення про реєстрацію: {e}")
    except Exception as e:
        logging.error(f"Помилка видалення повідомлення про реєстрацію: {e}")

    await assign_classic_roles(game)
    game.invis_initial_roles = [p.role.value for p in game.players if p.role]
    await save_games(active_games)

    try:
        invite_link = await get_group_invite_link(game)

        night_keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text='🎮 Перейти до бота',
                        url=f"https://t.me/{(await bot.get_me()).username}"
                    )
                ]
            ]
        )
    except Exception as e:
        logging.error(f"Не вдалося створити клавіатуру: {e}")
        night_keyboard = None

    try:
        await bot.send_photo(
            game.chat_id,
            photo=NIGHT_PHOTO,
            caption='🌙 Настає ніч ❄️\n'
                   'На вулиці міста виходять лише найвідважніші.\n'
                   'Уранці спробуємо їх порахувати…',
            reply_markup=night_keyboard
        )
    except Exception as e:
        logging.error(f"Не вдалося надіслати нічне фото: {e}")
        await bot.send_message(
            game.chat_id,
            '🌙 Настає ніч ❄️\n'
            'На вулиці міста виходять лише найвідважніші.\n'
            'Уранці спробуємо їх порахувати…',
            reply_markup=night_keyboard
        )

    await asyncio.sleep(1)

    await send_players_list(game)

    await send_roles_to_players(game)

    await reveal_advocate_and_mafia(game)

    await reveal_sheriff_and_sergeant(game)

    night_ready_event = asyncio.Event()
    game.night_ready_event = night_ready_event
    try:
        await send_night_actions_to_players(game)
        if not game.is_active or active_games.get(chat_id) is not game or game.night_ready_event is not night_ready_event:
            return
        game.night_timer = asyncio.create_task(night_timer(game))
        game.current_phase = "night"
        await save_games(active_games)
    finally:
        night_ready_event.set()

    await safe_callback_answer(callback, '🎮 Гра почалася!')

@router.message(Command("leave"))
async def cmd_leave_game(message: Message):
    if message.chat.type not in ["group", "supergroup"]:
        return
    
    chat_id = message.chat.id
    user_id = message.from_user.id
    
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message.message_id)
    except Exception as e:
        logging.debug(f"Не вдалося видалити повідомлення: {e}")
    
    if chat_id not in active_games:
        return
    
    game = active_games[chat_id]
    
    if not game.is_active:
        player = next((p for p in game.players if p.user_id == user_id), None)
        if player:
            game.players.remove(player)
            player_link = f'<a href="tg://user?id={player.user_id}">{escape(player.first_name)}</a>'
            await bot.send_message(
                chat_id,
                f"{player_link} скасував свою реєстрацію на гру.",
                parse_mode="HTML"
            )
            await save_games(active_games)
            await update_registration_message(game)
        return
    
    player = next((p for p in game.players if p.user_id == user_id), None)
    if not player or not player.is_alive:
        return
    
    player.is_alive = False
    role_emoji = get_role_emoji(player.role)
    role_name = get_role_name(player.role)
    player_link = f'<a href="tg://user?id={player.user_id}">{escape(player.first_name)}</a>'
    
    leave_text = f"{player_link} не витримав гнітючої атмосфери міста й повісився."
    if not game.invis_mode:
        leave_text += f"\nЙого роль: {role_emoji} <b>{role_name}</b>."
    await bot.send_message(chat_id, leave_text, parse_mode="HTML")
    
    await save_games(active_games)
    
    from day_phase import check_game_end_condition, end_game
    if check_game_end_condition(game):
        await end_game(game)

@router.message(F.text.regexp(r"^[Кк]алл(\s|$)"))
async def cmd_call(message: Message):
    if message.chat.type not in ["group", "supergroup"]:
        return
    
    text = message.text.strip()
    extra_text = text[4:].strip() if len(text) > 4 else ""
    
    try:
        admins = await bot.get_chat_administrators(message.chat.id)
        admin_mentions = []
        for admin in admins:
            if admin.user.is_bot:
                continue
            admin_mentions.append(f'<a href="tg://user?id={admin.user.id}">{escape(admin.user.first_name)}</a>')
        
        if not admin_mentions:
            return
        
        parts = []
        if extra_text:
            parts.append(f"<b>{escape(extra_text)}</b>")
        parts.append(" ".join(admin_mentions))
        
        await message.answer(
            "\n\n".join(parts),
            parse_mode="HTML"
        )
    except Exception as e:
        logging.error(f"Помилка виконання команди «калл»: {e}")

@router.message(Command("topmafia"))
async def cmd_top_players(message: Message):
    if message.chat.type not in ["group", "supergroup"]:
        return
    
    top_players = get_top_players(20)
    
    if not top_players:
        await message.answer('📊 Статистика поки порожня')
        return
    
    message_parts = ['🏆 <b>Найкращі гравці за рейтингом MMR:</b>\n']
    
    for i, player in enumerate(top_players, 1):
        player_link = f'<a href="tg://user?id={player["user_id"]}">{escape(player["first_name"])}</a>'
        mmr = player["mmr"]
        winrate = f'{player["total_percent"]:.0f}%'
        games = player["total_games"]
        calibrating = "" if player.get("is_calibrating") else ""
        message_parts.append(f"{i}) {player_link} — ⭐ {mmr} | {winrate} перемог{calibrating}")
    
    await message.answer(
        "\n".join(message_parts),
        parse_mode="HTML"
    )

