import logging
from html import escape as html_escape
from aiogram import Router, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton

from config import bot, PlayerRole, mafia_logger
from storage import active_games, save_games, get_group_invite_link

router = Router()

@router.message(F.chat.type == "private")
async def handle_private_message(message: Message):
    user_id = message.from_user.id
    if message.text and message.text.startswith("/"):
        return
    for game in active_games.values():
        if game.is_active and game.mafia_chat_active:
            player = next((p for p in game.players if p.user_id == user_id), None)
            if player and player.is_alive and player.role in [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]:
                mafia_players = [p for p in game.players if p.is_alive and p.role in [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST] and p.user_id != user_id]
                mafia_logger.info(f"Чат мафії: {player.first_name} -> {len(mafia_players)} отримувачів")
                msg_text = html_escape(message.text) if message.text else ""
                for mafia_player in mafia_players:
                    try:
                        player_link = f'<a href="tg://user?id={player.user_id}"><b>{html_escape(player.first_name)}</b></a>'
                        await bot.send_message(
                            mafia_player.user_id,
                            f"{player_link}: <i>{msg_text}</i>",
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати гравцеві повідомлення в чаті мафії {mafia_player.first_name}: {e}")
                return
            else:
                mafia_logger.info(f"Чат мафії: гравець {user_id} відсутній або не належить до мафії (гравець ={player is not None}, alive={player.is_alive if player else 'N/A'}, role={player.role if player else 'N/A'})")
        elif game.is_active:
            mafia_logger.info(f"Чат мафії неактивний. Фаза ={game.current_phase}, mafia_chat_active={game.mafia_chat_active}")
        if game.is_active and game.sheriff_chat_active:
            player = next((p for p in game.players if p.user_id == user_id), None)
            if player and player.is_alive and (player.role == PlayerRole.SHERIFF or (player.role == PlayerRole.SERGEANT and not player.became_sheriff) or player.role == PlayerRole.GENERAL):
                sheriff_players = [p for p in game.players if p.is_alive and (p.role == PlayerRole.SHERIFF or (p.role == PlayerRole.SERGEANT and not p.became_sheriff) or p.role == PlayerRole.GENERAL) and p.user_id != user_id]
                msg_text = html_escape(message.text) if message.text else ""
                for sheriff_player in sheriff_players:
                    try:
                        player_link = f'<a href="tg://user?id={player.user_id}"><b>{html_escape(player.first_name)}</b></a>'
                        await bot.send_message(
                            sheriff_player.user_id,
                            f"{player_link}: <i>{msg_text}</i>",
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати гравцеві повідомлення в чаті комісара й сержанта {sheriff_player.first_name}: {e}")
                return
    for game in active_games.values():
        if game.is_active:
            player = next((p for p in game.players if p.user_id == user_id), None)
            if player and not player.is_alive:
                if player.user_id not in game.death_note_message:
                    game.death_note_message[player.user_id] = message.text
                    await save_games(active_games)
                    player_link = f'<a href="tg://user?id={player.user_id}">{html_escape(player.first_name)}</a>'
                    await bot.send_message(
                        game.chat_id,
                        f"Хтось із мешканців чув, як <b>{player_link}</b> кричав перед смертю:\n<i>{html_escape(message.text or '')}</i>",
                        parse_mode="HTML"
                    )
                    try:
                        invite_link = await get_group_invite_link(game)
                        keyboard = InlineKeyboardMarkup(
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
                        logging.error(f"Не вдалося створити клавіатуру: {e}")
                        keyboard = None
                    await message.answer('Повідомлення прийнято.', reply_markup=keyboard)
                    return
    pass

_bot_id_cache = None

async def _get_bot_id():
    global _bot_id_cache
    if _bot_id_cache is None:
        me = await bot.get_me()
        _bot_id_cache = me.id
    return _bot_id_cache

@router.message(F.chat.type.in_(["group", "supergroup"]))
async def handle_group_message_during_night(message: Message):
    if getattr(message, 'forward_from', None):
        chat_id = message.chat.id
        if chat_id in active_games and active_games[chat_id].is_active:
            bot_id = await _get_bot_id()
            if message.forward_from.id == bot_id:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=message.message_id)
                except Exception:
                    pass
                return
    if message.text and message.text.startswith("/"):
        return
    if message.from_user.is_bot:
        return
    chat_id = message.chat.id
    if chat_id not in active_games:
        return
    game = active_games[chat_id]
    if not game.is_active:
        return
    player = next((p for p in game.players if p.user_id == message.from_user.id), None)
    has_prefix = message.text and isinstance(message.text, str) and message.text.strip().startswith("!")
    if player and not player.is_alive and not has_prefix:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message.message_id)
        except Exception as e:
            logging.debug(f"Не вдалося видалити повідомлення загиблого гравця: {e}")
        return
    if message.text and isinstance(message.text, str) and message.text.strip().startswith("!"):
        try:
            member = await bot.get_chat_member(chat_id, message.from_user.id)
            if member.status in ["administrator", "creator"]:
                return
        except Exception as e:
            logging.debug(f"Не вдалося перевірити права адміністратора: {e}")
    if not player:
        return
    has_prefix = message.text and isinstance(message.text, str) and message.text.strip().startswith("!")
    if player.lover_blocked and not has_prefix:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message.message_id)
        except Exception as e:
            logging.debug(f"Не вдалося видалити повідомлення заблокованого гравця: {e}")
        return
    if player.vampire_bitten and game.current_phase == "voting" and player.role != PlayerRole.VAMPIRE:
        judge_player = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "civilian"), None)
        if judge_player:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=message.message_id)
            except Exception as e:
                logging.debug(f"Не вдалося видалити повідомлення укушеного гравця під час голосування: {e}")
            return
    if game.current_phase != "night":
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message.message_id)
    except Exception as e:
        logging.debug(f"Не вдалося видалити повідомлення вночі: {e}")

