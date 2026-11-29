from html import escape as html_escape
import asyncio
import logging
import random
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton

from config import bot, PlayerRole, mafia_logger
from models import Player
from storage import active_games, save_games, safe_callback_answer, get_group_invite_link
from night_phase import (
    check_all_night_actions_complete,
    send_kill_action_menu,
    send_check_action_menu,
    send_journalist_kill_menu,
    mafia_role_has_kill_targets,
    mafia_role_has_special_action,
    mafia_role_action_done,
    send_mafia_kill_menu,
    send_mafia_special_menu,
    send_vampire_action_menu,
    send_next_mafia_action,
    vampire_bite_action_done,
    vampire_can_bite_tonight,
)
from utils import is_mafia_ally, has_senior_mafia_alive, is_current_role_senior, build_player_indexes, get_player_by_id, get_player_by_name, get_player_by_action_target, get_players_by_role
from roles import get_role_emoji, get_role_name
from day_phase import process_voting_results, process_final_voting_results

router = Router()

async def send_public_role_activity(game, text, **kwargs):
    if not getattr(game, "invis_mode", False):
        await bot.send_message(game.chat_id, text, **kwargs)

async def wait_for_initial_night(game):
    ready = getattr(game, "night_ready_event", None)
    if game.current_phase == "waiting" and ready is not None:
        try:
            await asyncio.wait_for(ready.wait(), timeout=45)
        except asyncio.TimeoutError:
            return False
        return game.is_active and game.current_phase == "night" and game.night_ready_event is ready
    return True

@router.callback_query(F.data.startswith("mafia_order_"))
async def process_mafia_action_order_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        selected_action = data_parts[2]
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if not await wait_for_initial_night(game):
            await safe_callback_answer(callback, '❌ Гра ще не почалася або її вже зупинено!')
            return
        player = get_player_by_id(game, callback.from_user.id, build_player_indexes(game))
        mafia_roles_with_two_actions = [PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE]
        if not player or not player.is_alive or player.role not in mafia_roles_with_two_actions:
            await safe_callback_answer(callback, '❌ Ви не можете обрати цю дію!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if selected_action == "special":
            if not mafia_role_has_special_action(player, game):
                await safe_callback_answer(callback, '❌ Ця дія зараз недоступна!')
                return
            if mafia_role_action_done(game, player, "special"):
                await safe_callback_answer(callback, '✅ Цю дію вже виконано.')
                return
        elif selected_action == "kill":
            if not mafia_role_has_kill_targets(player, game):
                await safe_callback_answer(callback, '❌ Немає доступних цілей для вбивства!')
                return
            if mafia_role_action_done(game, player, "kill"):
                await safe_callback_answer(callback, '✅ Ціль для вбивства вже обрано.')
                return
        else:
            await safe_callback_answer(callback, '❌ Невідома дія!')
            return

        if player.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=player.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити меню вибору дії: {e}")
        if selected_action == "special":
            await send_mafia_special_menu(player, game)
        else:
            await send_mafia_kill_menu(player, game)
        await safe_callback_answer(callback, '✅ Оберіть ціль')
    except Exception as e:
        logging.error(f"Помилка вибору порядку дій мафії: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("two_faced_search_"))
async def process_two_faced_search_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        target_user_id = int(data_parts[3])
        chat_id = int(data_parts[4])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        indexes = build_player_indexes(game)
        two_faced = get_player_by_id(game, callback.from_user.id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not two_faced or not two_faced.is_alive or two_faced.role != PlayerRole.TWO_FACED or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        game.night_actions[f"{two_faced.user_id}_пошук_дволикий"] = str(target.user_id)
        two_faced.two_faced_search_target = target.user_id
        if two_faced.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=two_faced.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення Дволикого: {e}")
        await save_games(active_games)
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(f"Ваш вибір: <b>{html_escape(target.first_name)}</b>", reply_markup=group_keyboard, parse_mode="HTML")
        await safe_callback_answer(callback, '✅ Вибір прийнято!')
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки пошуку Дволикого: {e}", exc_info=True)
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("two_faced_kill_"))
async def process_two_faced_kill_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        target_user_id = int(data_parts[3])
        chat_id = int(data_parts[4])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        indexes = build_player_indexes(game)
        two_faced = get_player_by_id(game, callback.from_user.id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not two_faced or not two_faced.is_alive or two_faced.role != PlayerRole.TWO_FACED or not two_faced.two_faced_joined_mafia or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        game.night_actions[f"{two_faced.user_id}_вбивство_дволикий"] = str(target.user_id)
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if two_faced.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(two_faced.role)
        if two_faced.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=two_faced.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення Дволикого: {e}")
        await save_games(active_games)
        await callback.message.answer(f"Ваш вибір: <b>{html_escape(target.first_name)}</b>", parse_mode="HTML")
        await safe_callback_answer(callback, '✅ Ціль для вбивства обрано!')
        await send_public_role_activity(
            game,
            '🕴 <b>Дволикий</b> обрав свою жертву…',
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки вбивства Дволикого: {e}", exc_info=True)
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("kill_"))
async def process_kill_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        indexes = build_player_indexes(game)
        killer = get_player_by_id(game, callback.from_user.id, indexes)
        sheriff_role = killer and (killer.role == PlayerRole.SHERIFF or (killer.role == PlayerRole.SERGEANT and killer.became_sheriff))
        allowed_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.MANIAC, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
        if not game.is_active or game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if not killer or not killer.is_alive or (killer.role not in allowed_roles and not sheriff_role):
            await safe_callback_answer(callback, '❌ Ви не можете виконати цю дію!')
            return
        if (not callback.message or callback.message.chat.id != killer.user_id
                or callback.message.message_id != killer.action_message_id):
            await safe_callback_answer(callback, '❌ Це меню вже неактивне!')
            return
        if (mafia_role_action_done(game, killer, "kill")
                or (sheriff_role and f"{killer.user_id}_перевірка комісара" in game.night_actions)
                or (killer.role == PlayerRole.MANIAC and f"{killer.user_id}_лікування_маніяк" in game.night_actions)):
            await safe_callback_answer(callback, '✅ Вашу дію вже записано!')
            return
        if data_parts[1] == "skip":
            game.night_actions[f"{killer.user_id}_kill_skip"] = "skip"
            if killer.action_message_id:
                try:
                    await bot.delete_message(chat_id=callback.message.chat.id, message_id=killer.action_message_id)
                except Exception as e:
                    logging.error(f"Не вдалося видалити повідомлення: {e}")
            await save_games(active_games)
            await callback.message.answer('✅ Ви пропустили вбивство')
            await safe_callback_answer(callback, '✅ Дію записано!')
            if killer.role in [PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE]:
                await send_next_mafia_action(killer, game)
            await check_all_night_actions_complete(game)
            return
        target_user_id = int(data_parts[1])
        target = get_player_by_id(game, target_user_id, indexes)
        if not target or not target.is_alive or target.user_id == killer.user_id or (sheriff_role and target.role == PlayerRole.SERGEANT):
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if is_mafia_ally(killer, target):
            await safe_callback_answer(callback, '❌ Ви не можете атакувати союзника мафії!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if killer.role == PlayerRole.MAFIA:
            action_type = "вбивство"
        elif killer.role == PlayerRole.DON:
            action_type = "вбивство_дон"
        elif killer.role == PlayerRole.ADVOCATE:
            action_type = "вбивство_адвокат"
        elif killer.role == PlayerRole.MANIAC:
            action_type = "вбивство_маніяк"
        elif sheriff_role:
            action_type = "вбивство_комісар"
        elif killer.role == PlayerRole.VAMPIRE:
            action_type = "вбивство_вампір"
        elif killer.role == PlayerRole.JOURNALIST:
            action_type = "вбивство_журналіст"
        else:
            await safe_callback_answer(callback, '❌ Ви не можете виконати цю дію!')
            return
        game.night_actions[f"{killer.user_id}_{action_type}"] = str(target.user_id)
        mafia_logger.info(f"{get_role_name(killer.role)} {killer.first_name} обрав ціль для вбивства: {target.first_name}")
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if killer.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(killer.role)
        await save_games(active_games)
        if killer.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=killer.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"Ваш вибір: <b>{html_escape(target.first_name)}</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Дію записано!')
        
        mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
        
        if killer.role == PlayerRole.DON:
            await send_public_role_activity(
                game,
                '🤵🏻 <b>Дон</b> обрав жертву…',
                parse_mode="HTML"
            )
            await send_next_mafia_action(killer, game)
            await check_all_night_actions_complete(game)
            return
        elif killer.role == PlayerRole.MANIAC:
            await send_public_role_activity(
                game,
                '🔪 Маніяк вийшов на роботу, знову без вихідних…',
                parse_mode="HTML"
            )
            await check_all_night_actions_complete(game)
            return
        if killer.role in [PlayerRole.ADVOCATE, PlayerRole.VAMPIRE]:
            if killer.role == PlayerRole.ADVOCATE:
                await send_public_role_activity(
                    game,
                    '👨\u200d💼 <b>Адвокат</b> обрав жертву…',
                    parse_mode="HTML"
                )
            await send_next_mafia_action(killer, game)
            await check_all_night_actions_complete(game)
            return
        elif sheriff_role:
            await send_public_role_activity(
                game,
                '🕵🏼 <b>Комісар Каттані</b> вже зарядив пістолет…',
                parse_mode="HTML"
            )
            await check_all_night_actions_complete(game)
            return
        elif killer.role in mafia_roles:
            is_senior = is_current_role_senior(game, killer.role)
            has_senior_alive = has_senior_mafia_alive(game, killer.role)
            
            if is_senior or not has_senior_alive:
                if killer.role == PlayerRole.ADVOCATE:
                    await send_public_role_activity(
                        game,
                        '👨\u200d💼 <b>Адвокат</b> обрав жертву…',
                        parse_mode="HTML"
                    )
                elif killer.role == PlayerRole.VAMPIRE:
                    await send_public_role_activity(
                        game,
                        '🧛 <b>Вампір</b> обрав жертву…',
                        parse_mode="HTML"
                    )
                elif killer.role == PlayerRole.JOURNALIST:
                    await send_public_role_activity(
                        game,
                        '👩\u200d💻 <b>Журналіст</b> обрав жертву…',
                        parse_mode="HTML"
                    )
                elif killer.role == PlayerRole.MAFIA:
                    await send_public_role_activity(
                        game,
                        '🤵 <b>Мафія</b> обрала жертву…',
                        parse_mode="HTML"
                    )
            else:
                pass
        else:
            await send_public_role_activity(
                game,
                '🤵 <b>Мафія</b> обрала жертву…',
                parse_mode="HTML"
            )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки вбивства: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("alibi_"))
async def process_alibi_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        indexes = build_player_indexes(game)
        if data_parts[1] == "skip":
            advocate_id = callback.from_user.id
            advocate = next((p for p in game.players if p.user_id == advocate_id), None)
            if not advocate or not advocate.is_alive or advocate.role != PlayerRole.ADVOCATE:
                await safe_callback_answer(callback, '❌ Гравця не знайдено!')
                return
            if game.current_phase != "night":
                await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
                return
            if advocate.action_message_id:
                try:
                    await bot.delete_message(chat_id=callback.message.chat.id, message_id=advocate.action_message_id)
                except Exception as e:
                    logging.error(f"Не вдалося видалити повідомлення: {e}")
            game.night_actions[f"{advocate.user_id}_alibi_skip"] = "skip"
            await save_games(active_games)
            await send_next_mafia_action(advocate, game)
            await safe_callback_answer(callback, '✅ Ви пропустили алібі')
            await check_all_night_actions_complete(game)
            return
        target_user_id = int(data_parts[1])
        advocate_id = callback.from_user.id
        advocate = get_player_by_id(game, advocate_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not advocate or not advocate.is_alive or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if advocate.role != PlayerRole.ADVOCATE:
            await safe_callback_answer(callback, '❌ Ви не маєте права давати алібі!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        current_night = game.day_number
        last_given_night = advocate.advocate_alibi_history.get(target.user_id, -10)
        if last_given_night >= current_night - 1:
            await safe_callback_answer(callback, '❌ Цьому гравцеві поки не можна дати алібі. Зачекайте одну ніч!')
            return
        advocate.advocate_alibi_current = target.user_id
        advocate.advocate_alibi_history[target.user_id] = current_night
        game.night_actions[f"{advocate.user_id}_алібі"] = str(target.user_id)
        mafia_logger.info(f"Адвокат {advocate.first_name} дав алібі: {target.first_name}")
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if advocate.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(advocate.role)
        await save_games(active_games)
        if advocate.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=advocate.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        target_name = 'собі' if target.user_id == advocate.user_id else target.first_name
        await callback.message.answer(
            f"Ваш вибір: <b>{html_escape(target_name)}</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await send_next_mafia_action(advocate, game)
        await safe_callback_answer(callback, '✅ Алібі надано!')
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки алібі: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("sheriff_check_"))
async def process_sheriff_check_choice_callback(callback: CallbackQuery):
    try:
        chat_id = int(callback.data.split("_")[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        sheriff_id = callback.from_user.id
        indexes = build_player_indexes(game)
        sheriff = get_player_by_id(game, sheriff_id, indexes)
        if not sheriff or not sheriff.is_alive or (sheriff.role != PlayerRole.SHERIFF and not (sheriff.role == PlayerRole.SERGEANT and sheriff.became_sheriff)):
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if sheriff.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=sheriff.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        await send_check_action_menu(sheriff, game, '🔍 Перевірити')
        await safe_callback_answer(callback, '✅ Обрано перевірку')
    except Exception as e:
        logging.error(f"Помилка вибору перевірки комісаром: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("sheriff_kill_"))
async def process_sheriff_kill_choice_callback(callback: CallbackQuery):
    try:
        chat_id = int(callback.data.split("_")[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        sheriff_id = callback.from_user.id
        indexes = build_player_indexes(game)
        sheriff = get_player_by_id(game, sheriff_id, indexes)
        if not sheriff or not sheriff.is_alive or (sheriff.role != PlayerRole.SHERIFF and not (sheriff.role == PlayerRole.SERGEANT and sheriff.became_sheriff)):
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if sheriff.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=sheriff.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        await send_kill_action_menu(sheriff, game, '🔫 Убити')
        await safe_callback_answer(callback, '✅ Обрано вбивство')
    except Exception as e:
        logging.error(f"Помилка вибору вбивства комісаром: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("sheriff_back_"))
async def process_sheriff_back_callback(callback: CallbackQuery):
    try:
        chat_id = int(callback.data.split("_")[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        sheriff_id = callback.from_user.id
        indexes = build_player_indexes(game)
        sheriff = get_player_by_id(game, sheriff_id, indexes)
        if not sheriff or not sheriff.is_alive or (sheriff.role != PlayerRole.SHERIFF and not (sheriff.role == PlayerRole.SERGEANT and sheriff.became_sheriff)):
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if sheriff.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=sheriff.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        from night_phase import send_sheriff_action_choice_menu
        await send_sheriff_action_choice_menu(sheriff, game)
        await safe_callback_answer(callback, '⬅️ Повернутися до вибору дії')
    except Exception as e:
        logging.error(f"Помилка повернення до меню комісара: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("check_"))
async def process_check_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[1])
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        checker_id = callback.from_user.id
        indexes = build_player_indexes(game)
        checker = get_player_by_id(game, checker_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not checker or not checker.is_alive or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if checker.role == PlayerRole.SHERIFF or (checker.role == PlayerRole.SERGEANT and checker.became_sheriff):
            action_type = "перевірка комісара"
            if any(f"{checker.user_id}_{key}" in game.night_actions for key in (action_type, "вбивство_комісар", "kill_skip")):
                await safe_callback_answer(callback, '❌ Ви вже обрали дію цієї ночі!')
                return
            game.night_actions[f"{checker.user_id}_{action_type}"] = str(target.user_id)
            mafia_logger.info(f"Комісар {checker.first_name} перевірив: {target.first_name}")
            game.sheriff_check_target = target.user_id
            target_role_for_check = target.role
            if target.role == PlayerRole.TWO_FACED and not target.two_faced_joined_mafia:
                target_role_for_check = PlayerRole.CIVILIAN
            if getattr(game, 'judge_alibi_buff', False):
                advocate_gave_alibi = next(
                    (p for p in game.players if p.role == PlayerRole.ADVOCATE and p.advocate_alibi_current == target.user_id and not p.advocate_alibi_used),
                    None
                )
                if advocate_gave_alibi:
                    target_role_for_check = PlayerRole.CIVILIAN
            if getattr(game, 'judge_mafia_buff', False):
                if target.user_id not in getattr(game, 'judge_checked_players', []):
                    game.judge_checked_players.append(target.user_id)
                advocate_with_alibi = next(
                    (p for p in game.players if p.role == PlayerRole.ADVOCATE and p.advocate_alibi_current == target.user_id and not p.advocate_alibi_used),
                    None
                )
                if advocate_with_alibi:
                    advocate_with_alibi.advocate_alibi_current = None
                    advocate_with_alibi.advocate_alibi_used = True
                    mafia_logger.info(f"Суддя на боці мафії: алібі гравця {target.first_name} скасовано перевіркою комісара")
            game.sheriff_check_result = {
                "target_user_id": target.user_id,
                "target_role": target_role_for_check,
                "sheriff_user_id": checker.user_id
            }
            await save_games(active_games)
            if checker.action_message_id:
                try:
                    await bot.delete_message(chat_id=callback.message.chat.id, message_id=checker.action_message_id)
                except Exception as e:
                    logging.error(f"Не вдалося видалити повідомлення: {e}")
            try:
                invite_link = await get_group_invite_link(game)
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
                logging.error(f"Не вдалося створити клавіатуру: {e}")
                group_keyboard = None
            await callback.message.answer(
                f"Ваш вибір: <b>{html_escape(target.first_name)}</b>",
                reply_markup=group_keyboard,
                parse_mode="HTML"
            )
            await safe_callback_answer(callback, '✅ Перевірку завершено!')
            await send_public_role_activity(
                game,
                '🕵🏼 <b>Комісар Каттані</b> пішов шукати злочинців…',
                parse_mode="HTML"
            )
            await check_all_night_actions_complete(game)
        else:
            await safe_callback_answer(callback, '❌ Невідома роль для перевірки!')
            return
    except Exception as e:
        logging.error(f"Помилка обробки перевірки: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("guard_"))
async def process_guard_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[1])
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        doctor_id = callback.from_user.id
        indexes = build_player_indexes(game)
        doctor = get_player_by_id(game, doctor_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not doctor or not doctor.is_alive or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if doctor.role != PlayerRole.DOCTOR:
            await callback.answer('❌ Ви не маєте права захищати!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if target.user_id == doctor.doctor_last_healed:
            await safe_callback_answer(callback, '❌ Не можна лікувати одного й того самого гравця дві ночі поспіль!')
            return
        game.night_actions[f"{doctor.user_id}_захист"] = str(target.user_id)
        mafia_logger.info(f"Лікар {doctor.first_name} лікує: {target.first_name}")
        doctor.last_guarded_player = target.user_id
        doctor.doctor_last_healed = target.user_id
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if doctor.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(doctor.role)
        await save_games(active_games)
        if doctor.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=doctor.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"Ваш вибір: <b>{html_escape(target.first_name)}</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Захист встановлено!')
        await send_public_role_activity(
            game,
            '👨🏼\u200d⚕️️<b>Лікар</b> вийшов на нічну зміну…',
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки захисту: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("maniac_kill_"))
async def process_maniac_kill_choice_callback(callback: CallbackQuery):
    try:
        chat_id = int(callback.data.split("_")[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        maniac_id = callback.from_user.id
        indexes = build_player_indexes(game)
        maniac = get_player_by_id(game, maniac_id, indexes)
        if not maniac or not maniac.is_alive or maniac.role != PlayerRole.MANIAC:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if maniac.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=maniac.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        await send_kill_action_menu(maniac, game, "")
        await safe_callback_answer(callback, '✅ Обрано вбивство')
    except Exception as e:
        logging.error(f"Помилка вибору вбивства маніяком: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("maniac_heal_"))
async def process_maniac_heal_callback(callback: CallbackQuery):
    try:
        chat_id = int(callback.data.split("_")[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        maniac_id = callback.from_user.id
        indexes = build_player_indexes(game)
        maniac = get_player_by_id(game, maniac_id, indexes)
        if not maniac or not maniac.is_alive or maniac.role != PlayerRole.MANIAC:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Нічна фаза завершилася. Час на дії вичерпано.')
            return
        if maniac.maniac_heal_used or any(
            f"{maniac.user_id}_{key}" in game.night_actions
            for key in ("вбивство_маніяк", "лікування_маніяк", "kill_skip")
        ):
            await safe_callback_answer(callback, '❌ Ця дія вже недоступна!')
            return
        game.night_actions[f"{maniac.user_id}_лікування_маніяк"] = str(maniac.user_id)
        mafia_logger.info(f"Маніяк {maniac.first_name} лікується")
        maniac.maniac_is_healing = True
        if maniac.user_id not in game.night_visits:
            game.night_visits[maniac.user_id] = []
        if maniac.role not in game.night_visits[maniac.user_id]:
            game.night_visits[maniac.user_id].append(maniac.role)
        await save_games(active_games)
        if maniac.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=maniac.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"Ваш вибір: <b>Вилікувати себе</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Лікування записано!')
        await send_public_role_activity(
            game,
            '🔪 <b>Маніяк</b> зі страху почав бинтуватися…',
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки лікування маніяка: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("lover_"))
async def process_lover_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        indexes = build_player_indexes(game)
        if data_parts[1] == "skip":
            lover_id = callback.from_user.id
            lover = next((p for p in game.players if p.user_id == lover_id), None)
            if not lover or not lover.is_alive or lover.role != PlayerRole.LOVER:
                await safe_callback_answer(callback, '❌ Гравця не знайдено!')
                return
            if game.current_phase != "night":
                await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
                return
            lover.lover_last_visited = None
            game.night_actions[f"{lover.user_id}_lover_skip"] = "skip"
            await save_games(active_games)
            if lover.action_message_id:
                try:
                    await bot.delete_message(chat_id=callback.message.chat.id, message_id=lover.action_message_id)
                except Exception as e:
                    logging.error(f"Не вдалося видалити повідомлення: {e}")
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
            except Exception:
                pass
            await safe_callback_answer(callback, '✅ Пропуск записано')
            await send_public_role_activity(
                game,
                '🚷 💃 <b>Коханка</b> вирішила залишитися вдома…',
                parse_mode="HTML"
            )
            await check_all_night_actions_complete(game)
            return
        target_user_id = int(data_parts[1])
        lover_id = callback.from_user.id
        lover = get_player_by_id(game, lover_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not lover or not lover.is_alive or lover.role != PlayerRole.LOVER or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        game.night_actions[f"{lover.user_id}_коханка"] = str(target.user_id)
        mafia_logger.info(f"Коханка {lover.first_name} пішла до: {target.first_name}")
        
        maniac_player = next((p for p in game.players if p.role == PlayerRole.MANIAC and p.is_alive), None)
        maniac_visiting_lover = False
        lover_visiting_maniac = (target.role == PlayerRole.MANIAC)
        if maniac_player:
            for action_key, target_username in game.night_actions.items():
                if "вбивство_маніяк" in action_key:
                    maniac_target = get_player_by_action_target(game, target_username, indexes)
                    if maniac_target and maniac_target.user_id == lover.user_id:
                        maniac_visiting_lover = True
                        break
        
        if not (maniac_visiting_lover and lover_visiting_maniac):
            game.lover_blocked_players.append(target.user_id)
            target.lover_blocked = True
            
            judge_lover_buff = getattr(game, 'judge_lover_buff', False)
            if judge_lover_buff:
                for p in game.players:
                    if (p.role == PlayerRole.ADVOCATE and 
                        p.advocate_alibi_current == target.user_id and 
                        not p.advocate_alibi_used):
                        p.advocate_alibi_current = None
                        p.advocate_alibi_used = True
                        mafia_logger.info(f"Алібі адвоката {p.first_name} втрачено через блокування Коханкою {lover.first_name}")
                        break
        
        lover.lover_last_visited = target.user_id
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if lover.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(lover.role)
        await save_games(active_games)
        if lover.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=lover.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"Ваш вибір: <b>{html_escape(target.first_name)}</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Візит записано!')
        await send_public_role_activity(
            game,
            f"💃 <b>Коханка</b> уже чекає когось у гості…",
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки візиту Коханки: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vampire_bite_skip_"))
async def process_vampire_bite_skip_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if not await wait_for_initial_night(game):
            await safe_callback_answer(callback, '❌ Гра ще не почалася або її вже зупинено!')
            return
        vampire_id = callback.from_user.id
        indexes = build_player_indexes(game)
        vampire = get_player_by_id(game, vampire_id, indexes)
        if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE:
            await safe_callback_answer(callback, '❌ Ви не можете цього зробити!')
            return
        if not callback.message or callback.message.chat.id != vampire.user_id or callback.message.message_id != vampire.action_message_id:
            await safe_callback_answer(callback, '❌ Це меню вже неактивне!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if vampire_bite_action_done(game, vampire.user_id):
            await safe_callback_answer(callback, '❌ Ви вже обрали дію, пов’язану з укусом, цієї ночі!')
            return
        if not vampire_can_bite_tonight(game):
            await safe_callback_answer(callback, '❌ Укус зараз недоступний!')
            return
        game.night_actions[f"{vampire.user_id}_vampire_bite_skip"] = "skip"
        await save_games(active_games)
        if vampire.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=vampire.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except Exception:
            pass
        await safe_callback_answer(callback, '✅ Укус пропущено')
        await send_next_mafia_action(vampire, game)
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки пропуску укусу вампіра: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("don_check_"))
async def process_don_check_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[2])
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        don_id = callback.from_user.id
        indexes = build_player_indexes(game)
        don = get_player_by_id(game, don_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not don or not don.is_alive or don.role != PlayerRole.DON or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if is_mafia_ally(don, target):
            await safe_callback_answer(callback, '❌ Ви не можете перевірити союзника мафії!')
            return
        game.night_actions[f"{don.user_id}_перевірка_дон"] = str(target.user_id)
        is_commissar = target.role == PlayerRole.SHERIFF or (target.role == PlayerRole.SERGEANT and target.became_sheriff)
        if is_commissar:
            check_message = f"Ваш вибір: <b>{html_escape(target.first_name)}</b>\n\n🕵🏼 <b>Це Комісар Каттані!</b>"
        else:
            check_message = f"Ваш вибір: <b>{html_escape(target.first_name)}</b>\n\n❌ Це не Комісар Каттані"
        mafia_logger.info(f"Дон {don.first_name} перевірив {target.first_name}, комісар: {is_commissar}")
        await save_games(active_games)
        if don.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=don.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            check_message,
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Перевірку записано!')
        await send_next_mafia_action(don, game)
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки перевірки дона: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vampire_bite_"))
async def process_vampire_bite_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[2])
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if not await wait_for_initial_night(game):
            await safe_callback_answer(callback, '❌ Гра ще не почалася або її вже зупинено!')
            return
        vampire_id = callback.from_user.id
        indexes = build_player_indexes(game)
        vampire = get_player_by_id(game, vampire_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if not callback.message or callback.message.chat.id != vampire.user_id or callback.message.message_id != vampire.action_message_id:
            await safe_callback_answer(callback, '❌ Це меню вже неактивне!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if vampire_bite_action_done(game, vampire.user_id):
            await safe_callback_answer(callback, '❌ Ви вже обрали дію, пов’язану з укусом, цієї ночі!')
            return
        if target.user_id == vampire.user_id:
            await safe_callback_answer(callback, '❌ Ви не можете вкусити себе!')
            return
        if is_mafia_ally(vampire, target):
            await safe_callback_answer(callback, '❌ Ви не можете вкусити союзника мафії!')
            return
        if not vampire_can_bite_tonight(game):
            await safe_callback_answer(callback, '❌ Кусати можна лише через ніч!')
            return
        game.night_actions[f"{vampire.user_id}_укус_вампір"] = str(target.user_id)
        game.vampire_bite_target = target.user_id
        vampire.vampire_bitten = target.user_id
        vampire.vampire_can_control = True
        bite_message = f"Ваш вибір: <b>{html_escape(target.first_name)}</b>\n\nПід час голосування ви керуватимете голосом укушеного гравця."
        target.vampire_bitten = vampire.user_id
        game.vampire_can_bite_this_night = False
        mafia_logger.info(f"Вампір {vampire.first_name} укусив {target.first_name} і може керувати його голосом: {vampire.vampire_can_control}")
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if vampire.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(vampire.role)
        await save_games(active_games)
        if vampire.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=vampire.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"{bite_message}",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Укус записано!')
        await send_next_mafia_action(vampire, game)
        await check_all_night_actions_complete(game)
        has_senior_alive = has_senior_mafia_alive(game, PlayerRole.VAMPIRE)
        if has_senior_alive:
            await send_public_role_activity(
                game,
                '🧛 <b>Ікла вампіра</b> обрали свою жертву…',
                parse_mode="HTML"
            )
    except Exception as e:
        logging.error(f"Помилка обробки укусу вампіра: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("kamikaze_explode_"))
async def process_kamikaze_explode_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[2])
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        kamikaze_id = callback.from_user.id
        indexes = build_player_indexes(game)
        kamikaze = get_player_by_id(game, kamikaze_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        
        if not kamikaze or kamikaze.role != PlayerRole.KAMIKAZE or not kamikaze.is_alive:
            await safe_callback_answer(callback, '❌ Ви не камікадзе або вже загинули!')
            return
        
        if not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        
        if game.current_phase != "voting":
            await safe_callback_answer(callback, '❌ Зараз не фаза голосування!')
            return
        
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except Exception as e:
            logging.error(f"Не вдалося видалити повідомлення з вибором: {e}")
 
        kamikaze.is_alive = False
        target.is_alive = False
        

        kamikaze_link = f'<a href="tg://user?id={kamikaze.user_id}"><b>{html_escape(kamikaze.first_name)}</b></a>'
        target_link = f'<a href="tg://user?id={target.user_id}"><b>{html_escape(target.first_name)}</b></a>'
        if getattr(game, "invis_mode", False):
            invis_target_link = f'<a href="tg://user?id={target.user_id}">{html_escape(target.first_name)}</a>'
            message = f"Сьогодні жорстоко вбито {invis_target_link}…\nКажуть, у нього в гостях був 💣 <b>Камікадзе</b>"
        else:
            message = f"Камікадзе забрав {target_link} із собою в пекло… "
            target_role_emoji = get_role_emoji(target.role)
            target_role_name = get_role_name(target.role)
            message += f"Його роль: {target_role_emoji} <b>{target_role_name}</b>"
        
        try:
            await bot.send_message(
                game.chat_id,
                message,
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення про вибух камікадзе: {e}")
        
        try:
            await bot.send_message(
                kamikaze.user_id,
                '<b>Вас убили :(</b>\n\n'
                '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>',
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення про смерть камікадзе: {e}")
        
        try:
            await bot.send_message(
                target.user_id,
                '<b>Вас убили :(</b>\n\n'
                '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>',
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення про смерть жертви камікадзе: {e}")
        
        if kamikaze.user_id in game.votes:
            del game.votes[kamikaze.user_id]
        for voter_id in list(game.votes.keys()):
            if game.votes[voter_id] == kamikaze.user_id:
                del game.votes[voter_id]
        
        if target.user_id in game.votes:
            del game.votes[target.user_id]
        for voter_id in list(game.votes.keys()):
            if game.votes[voter_id] == target.user_id:
                del game.votes[voter_id]
        
        try:
            from night_phase import get_group_invite_link
            invite_link = await get_group_invite_link(game)
            keyboard = None
            if invite_link:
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
            await bot.send_message(
                kamikaze.user_id,
                f"Ваш вибір: {target.first_name}",
                reply_markup=keyboard
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення камікадзе: {e}")
        
        await save_games(active_games)
        await safe_callback_answer(callback)
        
    except Exception as e:
        logging.error(f"Помилка обробки вибуху камікадзе: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("kamikaze_execute_explode_"))
async def process_kamikaze_execute_explode_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 5:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[3])
        chat_id = int(data_parts[4])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        kamikaze_id = callback.from_user.id
        indexes = build_player_indexes(game)
        kamikaze = get_player_by_id(game, kamikaze_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        
        if not kamikaze or kamikaze.role != PlayerRole.KAMIKAZE:
            await safe_callback_answer(callback, '❌ Ви не камікадзе!')
            return
        
        if not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except Exception as e:
            logging.error(f"Не вдалося видалити повідомлення з вибором: {e}")

        target.is_alive = False

        kamikaze_link = f'<a href="tg://user?id={kamikaze.user_id}"><b>{html_escape(kamikaze.first_name)}</b></a>'
        target_link = f'<a href="tg://user?id={target.user_id}"><b>{html_escape(target.first_name)}</b></a>'
        if getattr(game, "invis_mode", False):
            invis_target_link = f'<a href="tg://user?id={target.user_id}">{html_escape(target.first_name)}</a>'
            message = f"Сьогодні жорстоко вбито {invis_target_link}…\nКажуть, у нього в гостях був 💣 <b>Камікадзе</b>"
        else:
            message = f"Камікадзе забрав {target_link} із собою в пекло… "
            target_role_emoji = get_role_emoji(target.role)
            target_role_name = get_role_name(target.role)
            message += f"Його роль: {target_role_emoji} <b>{target_role_name}</b>"
        
        try:
            await bot.send_message(
                game.chat_id,
                message,
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення про вибух камікадзе: {e}")
        
        try:
            await bot.send_message(
                target.user_id,
                '<b>Вас убили :(</b>\n\n'
                '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>',
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення про смерть жертви камікадзе: {e}")
        
        if target.user_id in game.votes:
            del game.votes[target.user_id]
        for voter_id in list(game.votes.keys()):
            if game.votes[voter_id] == target.user_id:
                del game.votes[voter_id]
        
        try:
            from night_phase import get_group_invite_link
            invite_link = await get_group_invite_link(game)
            keyboard = None
            if invite_link:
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
            await bot.send_message(
                kamikaze.user_id,
                f"Ваш вибір: {target.first_name}",
                reply_markup=keyboard
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення камікадзе: {e}")
        
        await save_games(active_games)
        await safe_callback_answer(callback)
        
    except Exception as e:
        logging.error(f"Помилка обробки вибуху страченого камікадзе: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("bum_"))
async def process_bum_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[1])
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        bum_id = callback.from_user.id
        indexes = build_player_indexes(game)
        bum = get_player_by_id(game, bum_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not bum or not bum.is_alive or bum.role != PlayerRole.BUM or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        game.night_actions[f"{bum.user_id}_безхатько"] = str(target.user_id)
        mafia_logger.info(f"Безхатько {bum.first_name} пішов до: {target.first_name}")
        game.bum_visit_target = target.user_id
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if bum.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(bum.role)
        await save_games(active_games)
        if bum.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=bum.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"Ваш вибір: <b>{html_escape(target.first_name)}</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Візит записано!')
        await send_public_role_activity(
            game,
            f"🧙🏼 <b>Безхатько</b> пішов випити…",
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки візиту Безхатька: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("admirer_heal_"))
async def process_admirer_heal_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[2])
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        admirer_id = callback.from_user.id
        indexes = build_player_indexes(game)
        admirer = get_player_by_id(game, admirer_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not admirer or not admirer.is_alive or admirer.role != PlayerRole.ADMIRER or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if target.user_id == admirer.admirer_last_healed:
            await safe_callback_answer(callback, '❌ Не можна лікувати одного й того самого гравця дві ночі поспіль!')
            return
        game.night_actions[f"{admirer.user_id}_лікування_шанувальниця"] = str(target.user_id)
        mafia_logger.info(f"Шанувальниця {admirer.first_name} пішла до: {target.first_name}")
        admirer.admirer_last_healed = target.user_id
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if admirer.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(admirer.role)
        await save_games(active_games)
        if admirer.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=admirer.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        target_name = 'себе' if target.user_id == admirer.user_id else target.first_name
        await callback.message.answer(
            f"Ваш вибір: <b>{html_escape(target_name)}</b>",
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Візит записано!')
        await send_public_role_activity(
            game,
            '💘 <b>Шанувальниця</b> обрала улюбленця…',
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки лікування Шанувальницею: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("admirer_skip_"))
async def process_admirer_skip_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        admirer_id = callback.from_user.id
        indexes = build_player_indexes(game)
        admirer = get_player_by_id(game, admirer_id, indexes)
        if not admirer or not admirer.is_alive or admirer.role != PlayerRole.ADMIRER:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        admirer.admirer_last_healed = None
        game.night_actions[f"{admirer.user_id}_лікування_шанувальниця_пропуск"] = "skip"
        await save_games(active_games)
        if admirer.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=admirer.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            '✅ Ви вирішили залишитися вдома',
            reply_markup=group_keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Дію записано!')
        await send_public_role_activity(
            game,
            '🚷 💘 <b>Шанувальниця</b> вирішила залишитися вдома…',
            parse_mode="HTML"
        )
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки пропуску Шанувальниці: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("judge_side_"))
async def process_judge_side_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        side = data_parts[2]
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        judge_id = callback.from_user.id
        judge = next((p for p in game.players if p.user_id == judge_id), None)
        if not judge or judge.role != PlayerRole.JUDGE or not judge.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if judge.judge_side is not None:
            await safe_callback_answer(callback, '❌ Ви вже обрали сторону!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        judge.judge_side = side
        judge.judge_side_auto_chosen = False
        game.night_actions[f"{judge.user_id}_judge_side_choice"] = side
        mafia_logger.info(f"Суддя {judge.first_name} обрав сторону: {side}")
        if side == "civilian":
            game.judge_vampire_buff = True
            game.judge_alibi_buff = True
            game.judge_vest_grant_night = game.day_number
            vampire = next((p for p in game.players if p.role == PlayerRole.VAMPIRE and p.is_alive), None)
            if vampire and not vampire_bite_action_done(game, vampire.user_id):
                if vampire.action_message_id:
                    try:
                        await bot.delete_message(chat_id=vampire.user_id, message_id=vampire.action_message_id)
                    except Exception as e:
                        logging.error(f"Не вдалося видалити попереднє повідомлення вампіра: {e}")
                await send_vampire_action_menu(vampire, game)
            group_text = '🧑\u200d⚖️ <b>Молодший суддя</b> вирішив грати за <b>мирних</b>! Мафія отримала підсилення.'
            private_text = '🧑\u200d⚖️ Ваш вибір — грати за <b>мирних</b>. Мафія отримала підсилення.'
        else:
            game.judge_mafia_buff = True
            game.judge_lover_buff = True
            game.judge_vest_grant_night = game.day_number
            group_text = '🧑\u200d⚖️ <b>Молодший суддя</b> вирішив грати за <b>мафію</b>! Мирні отримали підсилення.'
            private_text = '🧑\u200d⚖️ Ваш вибір — грати за <b>мафію</b>. Мирні отримали підсилення.'
            from roles import reveal_advocate_and_mafia
            try:
                await reveal_advocate_and_mafia(game)
            except Exception as e:
                logging.error(f"Не вдалося показати союзників після вибору сторони суддею: {e}")
        if judge.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=judge.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення судді: {e}")
        try:
            await send_public_role_activity(game, group_text, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Не вдалося надіслати до групи повідомлення про вибір судді: {e}")
        try:
            invite_link = await get_group_invite_link(game)
            group_keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎮 Перейти до групи', url=invite_link)]])
        except Exception:
            group_keyboard = None
        await callback.message.answer(private_text, reply_markup=group_keyboard, parse_mode="HTML")
        await safe_callback_answer(callback, '✅ Сторону обрано!')
        await save_games(active_games)
        await check_all_night_actions_complete(game)
    except Exception as e:
        logging.error(f"Помилка обробки вибору сторони суддею: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("interview_"))
async def process_interview_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[1])
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        journalist_id = callback.from_user.id
        indexes = build_player_indexes(game)
        journalist = get_player_by_id(game, journalist_id, indexes)
        target = get_player_by_id(game, target_user_id, indexes)
        if not journalist or not journalist.is_alive or journalist.role != PlayerRole.JOURNALIST or not target or not target.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        if game.current_phase != "night":
            await safe_callback_answer(callback, '❌ Зараз не нічна фаза!')
            return
        if is_mafia_ally(journalist, target):
            await safe_callback_answer(callback, '❌ Ви не можете взяти інтерв’ю в союзника мафії!')
            return
        game.night_actions[f"{journalist.user_id}_інтерв’ю_журналіст"] = str(target.user_id)
        mafia_logger.info(f"Журналіст {journalist.first_name} взяв інтерв’ю в: {target.first_name}")
        if target.user_id not in game.night_visits:
            game.night_visits[target.user_id] = []
        if journalist.role not in game.night_visits[target.user_id]:
            game.night_visits[target.user_id].append(journalist.role)
        await save_games(active_games)
        if journalist.action_message_id:
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=journalist.action_message_id)
            except Exception as e:
                logging.error(f"Не вдалося видалити повідомлення: {e}")
        if target.role == PlayerRole.DOCTOR:
            interview_result = f"👩‍💻 Ти прийшов на інтерв’ю до <b>{html_escape(target.first_name)}</b> і дізнався, що <b>{html_escape(target.first_name)}</b> — 👨🏼‍⚕️ Лікар"
        elif target.role == PlayerRole.LOVER:
            interview_result = f"👩‍💻 Ти прийшов на інтерв’ю до <b>{html_escape(target.first_name)}</b> і дізнався, що <b>{html_escape(target.first_name)}</b> — 💃 Коханка"
        else:
            interview_result = f"👩‍💻 Ти прийшов на інтерв’ю до <b>{html_escape(target.first_name)}</b> і пішов геть. Нічого підозрілого не сталося."
        await callback.message.answer(
            interview_result,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Інтерв’ю записано!')
        await send_journalist_kill_menu(journalist, game)
        has_senior_alive = has_senior_mafia_alive(game, PlayerRole.JOURNALIST)
        if has_senior_alive:
            await send_public_role_activity(
                game,
                '👩\u200d💻 <b>Журналіст</b> бере інтерв’ю…',
                parse_mode="HTML"
            )
    except Exception as e:
        logging.error(f"Помилка обробки інтерв’ю журналіста: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data == "no_action")
async def no_action_callback(callback: CallbackQuery):
    await safe_callback_answer(callback)

@router.callback_query(F.data.startswith("vote_skip_"))
async def process_vote_skip_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if game.current_phase != "voting" or (game.voting_timer and game.voting_timer.done()):
            return
        voter_id = callback.from_user.id
        indexes = build_player_indexes(game)
        voter = get_player_by_id(game, voter_id, indexes)
        if not voter or not voter.is_alive:
            await safe_callback_answer(callback, '❌ Ви не можете голосувати!')
            return
        if voter.lover_blocked:
            await safe_callback_answer(callback, '❌ Коханка заблокувала вас, тому ви не можете голосувати!')
            return
        if voter.vampire_bitten:
            vampire = next((p for p in game.players if p.user_id == voter.vampire_bitten and p.role == PlayerRole.VAMPIRE and p.is_alive), None)
            bitten_has_lover = voter.user_id in game.lover_blocked_players
            if vampire and vampire.vampire_can_control and not bitten_has_lover:
                await safe_callback_answer(callback, '❌ Вас укусив вампір! Він керує вашим голосом.')
                return
        if voter_id in game.votes:
            del game.votes[voter_id]
        await save_games(active_games)
        voter_link = f'<a href="tg://user?id={voter.user_id}">{html_escape(voter.first_name)}</a>'
        await bot.send_message(
            game.chat_id,
            f"🚫 <b>{voter_link}</b> вирішив нікого не страчувати…",
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Ви вирішили не голосувати')
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except:
            pass
    except Exception as e:
        logging.error(f"Помилка обробки пропуску голосування: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vote_") & ~F.data.startswith("vote_skip_"))
async def process_vote_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 3:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[1])
        chat_id = int(data_parts[2])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if game.current_phase != "voting" or (game.voting_timer and game.voting_timer.done()):
            return
        voter_id = callback.from_user.id
        indexes = build_player_indexes(game)
        voter = get_player_by_id(game, voter_id, indexes)
        target_player = get_player_by_id(game, target_user_id, indexes)
        if voter and voter.user_id in game.lover_blocked_players:
            await safe_callback_answer(callback, '❌ Коханка заблокувала вас, тому ви не можете голосувати!', show_alert=True)
            return
        if voter and voter.vampire_bitten:
            vampire = next((p for p in game.players if p.user_id == voter.vampire_bitten and p.role == PlayerRole.VAMPIRE and p.is_alive), None)
            bitten_has_lover = voter.user_id in game.lover_blocked_players
            if vampire and vampire.vampire_can_control and not bitten_has_lover:
                await safe_callback_answer(callback, '❌ Вас укусив вампір! Він керує вашим голосом, тому ви не можете голосувати самостійно.')
                return
        if not voter or not voter.is_alive or not target_player or not target_player.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        game.votes[voter_id] = target_user_id
        await save_games(active_games)
        voter_link = f'<a href="tg://user?id={voter.user_id}">{html_escape(voter.first_name)}</a>'
        target_link = f'<a href="tg://user?id={target_player.user_id}">{html_escape(target_player.first_name)}</a>'
        await bot.send_message(
            game.chat_id,
            f"<b>{voter_link}</b> проголосував проти <b>{target_link}</b>",
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, f"✅ Ви проголосували проти {target_player.first_name}")
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except:
            pass
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await bot.send_message(
            callback.message.chat.id,
            f"✅ Ви проголосували проти {target_player.first_name}",
            reply_markup=group_keyboard
        )
    except Exception as e:
        logging.error(f"Помилка обробки голосу: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vampire_skip_bitten_"))
async def process_vampire_skip_bitten_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if game.current_phase != "voting":
            await safe_callback_answer(callback, '❌ Зараз не фаза голосування!')
            return
        vampire_id = callback.from_user.id
        vampire = next((p for p in game.players if p.user_id == vampire_id), None)
        if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE or not vampire.vampire_bitten:
            await safe_callback_answer(callback, '❌ Ви не можете цього зробити!')
            return
        bitten_player = next((p for p in game.players if p.user_id == vampire.vampire_bitten and p.is_alive), None)
        if not bitten_player:
            await safe_callback_answer(callback, '❌ Укушеного гравця не знайдено!')
            return
        game.votes[bitten_player.user_id] = "skip"
        await save_games(active_games)
        bitten_link = f'<a href="tg://user?id={bitten_player.user_id}">{html_escape(bitten_player.first_name)}</a>'
        await bot.send_message(
            game.chat_id,
            f"🚫 <b>{bitten_link}</b> вирішив нікого не страчувати…",
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, f"✅ {bitten_player.first_name} не голосує")
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except:
            pass
        has_lover = vampire.lover_blocked or vampire.user_id in game.lover_blocked_players
        vampire_already_voted = vampire.user_id in game.votes
        if not has_lover and not vampire_already_voted:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"🧛 Проголосувати від свого імені",
                    callback_data=f"vampire_vote_self_{game.chat_id}"
                )],
                [InlineKeyboardButton(
                    text=f"🚫 Не голосувати від свого імені",
                    callback_data=f"vampire_skip_self_{game.chat_id}"
                )]
            ])
            await bot.send_message(
                vampire.user_id,
                '🧛 <b>Тепер проголосуйте від свого імені:</b>',
                reply_markup=keyboard,
                parse_mode="HTML"
            )
    except Exception as e:
        logging.error(f"Помилка обробки пропуску голосу вампіра за укушеного гравця: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vampire_skip_self_"))
async def process_vampire_skip_self_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if game.current_phase != "voting":
            await safe_callback_answer(callback, '❌ Зараз не фаза голосування!')
            return
        vampire_id = callback.from_user.id
        vampire = next((p for p in game.players if p.user_id == vampire_id), None)
        if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE:
            await safe_callback_answer(callback, '❌ Ви не можете цього зробити!')
            return
        if vampire.lover_blocked or vampire.user_id in game.lover_blocked_players:
            await safe_callback_answer(callback, '❌ Вас заблокувала Коханка!')
            return
        game.votes[vampire.user_id] = "skip"
        await save_games(active_games)
        vampire_link = f'<a href="tg://user?id={vampire.user_id}">{html_escape(vampire.first_name)}</a>'
        await bot.send_message(
            game.chat_id,
            f"🚫 <b>{vampire_link}</b> вирішив нікого не страчувати…",
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Ви вирішили не голосувати')
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except:
            pass
        bitten_player = next((p for p in game.players if p.user_id == vampire.vampire_bitten and p.is_alive), None) if vampire.vampire_bitten else None
        bitten_already_voted = bitten_player and bitten_player.user_id in game.votes
        if bitten_player and vampire.vampire_can_control and not bitten_already_voted:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"🧛 Проголосувати від імені {bitten_player.first_name}",
                    callback_data=f"vampire_vote_bitten_{game.chat_id}"
                )],
                [InlineKeyboardButton(
                    text=f"🚫 Не голосувати від імені {bitten_player.first_name}",
                    callback_data=f"vampire_skip_bitten_{game.chat_id}"
                )]
            ])
            await bot.send_message(
                vampire.user_id,
                f"🧛 <b>Тепер проголосуйте від імені {html_escape(bitten_player.first_name)}:</b>",
                reply_markup=keyboard,
                parse_mode="HTML"
            )
    except Exception as e:
        logging.error(f"Помилка обробки пропуску голосу вампіра: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vampire_vote_bitten_") & ~F.data.startswith("vampire_vote_bitten_target_"))
async def process_vampire_vote_bitten_callback(callback: CallbackQuery):
    await safe_callback_answer(callback)
    try:
        mafia_logger.info(f"Голосування вампіра за укушеного гравця. Дані кнопки: {callback.data}")
        data_parts = callback.data.split("_")
        mafia_logger.info(f"data_parts = {data_parts}, len = {len(data_parts)}")
        if len(data_parts) < 4:
            logging.error(f"Замало частин у даних кнопки: {callback.data}")
            await bot.send_message(callback.message.chat.id, '❌ Помилка в даних!')
            return
        try:
            chat_id = int(data_parts[3])
        except (ValueError, IndexError) as e:
            logging.error(f"Не вдалося прочитати ідентифікатор чату з {callback.data}: {e}")
            await bot.send_message(callback.message.chat.id, '❌ Помилка в даних!')
            return
        mafia_logger.info(f"chat_id = {chat_id}")
        if chat_id not in active_games:
            logging.error(f"Гру {chat_id} не знайдено серед активних ігор")
            await bot.send_message(callback.message.chat.id, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        vampire_id = callback.from_user.id
        mafia_logger.info(f"vampire_id = {vampire_id}")
        vampire = next((p for p in game.players if p.user_id == vampire_id), None)
        if not vampire or not vampire.is_alive:
            logging.error(f"Вампіра з ідентифікатором {vampire_id} не знайдено")
            await bot.send_message(callback.message.chat.id, '❌ Ви не можете голосувати від імені укушеного гравця!')
            return
        if vampire.role != PlayerRole.VAMPIRE:
            logging.error(f"Гравець {vampire.first_name} не вампір. Роль: {vampire.role}")
            await bot.send_message(callback.message.chat.id, '❌ Ви не можете голосувати від імені укушеного гравця!')
            return
        if not vampire.vampire_bitten:
            logging.error(f"Вампір {vampire.first_name} нікого не вкусив")
            await bot.send_message(callback.message.chat.id, '❌ Ви не можете голосувати від імені укушеного гравця!')
            return
        if not vampire.vampire_can_control:
            logging.error(f"Вампір {vampire.first_name} не може керувати голосом укушеного гравця")
            await bot.send_message(callback.message.chat.id, '❌ Ви не можете керувати голосом укушеного гравця!')
            return
        if game.current_phase != "voting":
            logging.error(f"Поточна фаза: {game.current_phase}, очікувана фаза — голосування")
            await bot.send_message(callback.message.chat.id, '❌ Зараз не фаза голосування!')
            return
        bitten_player = next((p for p in game.players if p.user_id == vampire.vampire_bitten and p.is_alive), None)
        if not bitten_player:
            logging.error(f"Укушеного гравця з ідентифікатором {vampire.vampire_bitten} не знайдено або він уже загинув")
            await bot.send_message(callback.message.chat.id, '❌ Укушеного гравця не знайдено!')
            return
        if bitten_player.user_id in game.votes:
            mafia_logger.info(f"Укушений гравець {bitten_player.first_name} уже проголосував")
            await bot.send_message(callback.message.chat.id, '❌ Ви вже проголосували від імені укушеного гравця!')
            return
        targets = [p for p in game.players if p.is_alive and p.user_id != bitten_player.user_id]
        if not targets:
            logging.error('Немає доступних цілей для голосування')
            await bot.send_message(callback.message.chat.id, '❌ Немає доступних цілей для голосування!')
            return
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except Exception as e:
            logging.warning(f"Не вдалося видалити повідомлення: {e}")
        keyboard_buttons = []
        for target in targets:
            button_text = f"{target.first_name}"
            if is_mafia_ally(bitten_player, target):
                from roles import get_role_emoji
                ally_emoji = get_role_emoji(target.role)
                button_text = f"{ally_emoji} {button_text}"
            keyboard_buttons.append([InlineKeyboardButton(
                text=button_text,
                callback_data=f"vampire_vote_bitten_target_{target.user_id}_{game.chat_id}"
            )])
        keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        mafia_logger.info(f"Надсилання вампірові {vampire.first_name} повідомлення зі списком гравців")
        await bot.send_message(
            callback.message.chat.id,
            f"🧛 <b>Голосування від імені {html_escape(bitten_player.first_name)}</b>\n\n"
            'Оберіть гравця, проти якого хочете проголосувати:',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        mafia_logger.info('Голос вампіра від імені укушеного гравця оброблено')
    except Exception as e:
        logging.error(f"Помилка обробки голосу вампіра від імені укушеного гравця: {e}", exc_info=True)
        try:
            await bot.send_message(callback.message.chat.id, '❌ Сталася помилка під час обробки голосування!')
        except:
            pass

@router.callback_query(F.data.startswith("vampire_vote_bitten_target_"))
async def process_vampire_vote_bitten_target_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 6:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        target_user_id = int(data_parts[4])
        chat_id = int(data_parts[5])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        vampire_id = callback.from_user.id
        vampire = next((p for p in game.players if p.user_id == vampire_id), None)
        if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE or not vampire.vampire_bitten:
            await safe_callback_answer(callback, '❌ Ви не можете голосувати від імені укушеного гравця!')
            return
        if not vampire.vampire_can_control:
            await safe_callback_answer(callback, '❌ Ви не можете керувати голосом укушеного гравця!')
            return
        if game.current_phase != "voting":
            await safe_callback_answer(callback, '❌ Зараз не фаза голосування!')
            return
        bitten_player = next((p for p in game.players if p.user_id == vampire.vampire_bitten and p.is_alive), None)
        target_player = next((p for p in game.players if p.user_id == target_user_id), None)
        if not bitten_player or not target_player or not target_player.is_alive:
            await safe_callback_answer(callback, '❌ Гравця не знайдено!')
            return
        game.votes[bitten_player.user_id] = target_user_id
        await save_games(active_games)
        voter_link = f'<a href="tg://user?id={bitten_player.user_id}">{html_escape(bitten_player.first_name)}</a>'
        target_link = f'<a href="tg://user?id={target_player.user_id}">{html_escape(target_player.first_name)}</a>'
        await bot.send_message(
            game.chat_id,
            f"<b>{voter_link}</b> проголосував проти <b>{target_link}</b>",
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, f"✅ Ви проголосували від імені {bitten_player.first_name} проти {target_player.first_name}")
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except:
            pass
        vampire_already_voted = vampire.user_id in game.votes
        has_lover = vampire.lover_blocked or vampire.user_id in game.lover_blocked_players
        if vampire_already_voted:
            try:
                invite_link = await get_group_invite_link(game)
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
                logging.error(f"Не вдалося створити клавіатуру: {e}")
                group_keyboard = None
            await bot.send_message(
                callback.message.chat.id,
                f"✅ Ваш вибір: <b>{html_escape(target_player.first_name)}</b>",
                reply_markup=group_keyboard,
                parse_mode="HTML"
            )
        elif not has_lover:
            try:
                invite_link = await get_group_invite_link(game)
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
                logging.error(f"Не вдалося створити клавіатуру: {e}")
                group_keyboard = None
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"🧛 Проголосувати від свого імені",
                    callback_data=f"vampire_vote_self_{game.chat_id}"
                )]
            ])
            await bot.send_message(
                callback.message.chat.id,
                f"✅ Ви проголосували від імені <b>{html_escape(bitten_player.first_name)}</b> проти <b>{html_escape(target_player.first_name)}</b>\n\n"
                'Оберіть варіант, що залишився:',
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        else:
            try:
                invite_link = await get_group_invite_link(game)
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
                logging.error(f"Не вдалося створити клавіатуру: {e}")
                group_keyboard = None
            await bot.send_message(
                callback.message.chat.id,
                f"✅ Ви проголосували від імені <b>{html_escape(bitten_player.first_name)}</b> проти <b>{html_escape(target_player.first_name)}</b>",
                reply_markup=group_keyboard,
                parse_mode="HTML"
            )
    except Exception as e:
        logging.error(f"Помилка обробки голосу вампіра від імені укушеного гравця: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("vampire_vote_self_"))
async def process_vampire_vote_self_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) > 4 and data_parts[3] == "target":
            target_user_id = int(data_parts[4])
            chat_id = int(data_parts[5])
            if chat_id not in active_games:
                await safe_callback_answer(callback, '❌ Гру не знайдено!')
                return
            game = active_games[chat_id]
            vampire_id = callback.from_user.id
            vampire = next((p for p in game.players if p.user_id == vampire_id), None)
            if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE:
                await safe_callback_answer(callback, '❌ Ви не можете голосувати!')
                return
            if game.current_phase != "voting":
                await safe_callback_answer(callback, '❌ Зараз не фаза голосування!')
                return
            target_player = next((p for p in game.players if p.user_id == target_user_id), None)
            if not target_player or not target_player.is_alive:
                await safe_callback_answer(callback, '❌ Гравця не знайдено!')
                return
            game.votes[vampire.user_id] = target_user_id
            await save_games(active_games)
            voter_link = f'<a href="tg://user?id={vampire.user_id}">{html_escape(vampire.first_name)}</a>'
            target_link = f'<a href="tg://user?id={target_player.user_id}">{html_escape(target_player.first_name)}</a>'
            await bot.send_message(
                game.chat_id,
                f"<b>{voter_link}</b> проголосував проти <b>{target_link}</b>",
                parse_mode="HTML"
            )
            await safe_callback_answer(callback, f"✅ Ви проголосували проти {target_player.first_name}")
            try:
                await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
            except:
                pass
            bitten_player = next((p for p in game.players if p.user_id == vampire.vampire_bitten and p.is_alive), None) if vampire.vampire_bitten else None
            bitten_already_voted = bitten_player and bitten_player.user_id in game.votes
            if vampire.vampire_bitten and bitten_player and vampire.vampire_can_control and not bitten_already_voted:
                try:
                    invite_link = await get_group_invite_link(game)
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
                    logging.error(f"Не вдалося створити клавіатуру: {e}")
                    group_keyboard = None
                keyboard = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(
                        text=f"🧛 Проголосувати від імені {bitten_player.first_name}",
                        callback_data=f"vampire_vote_bitten_{game.chat_id}"
                    )]
                ])
                await bot.send_message(
                    callback.message.chat.id,
                    f"✅ Ваш вибір: <b>{html_escape(target_player.first_name)}</b>\n\n"
                    'Оберіть варіант, що залишився:',
                    reply_markup=keyboard,
                    parse_mode="HTML"
                )
            else:
                try:
                    invite_link = await get_group_invite_link(game)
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
                    logging.error(f"Не вдалося створити клавіатуру: {e}")
                    group_keyboard = None
                await bot.send_message(
                    callback.message.chat.id,
                    f"✅ Ваш вибір: <b>{html_escape(target_player.first_name)}</b>",
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            return
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        vampire_id = callback.from_user.id
        vampire = next((p for p in game.players if p.user_id == vampire_id), None)
        if not vampire or not vampire.is_alive or vampire.role != PlayerRole.VAMPIRE:
            await safe_callback_answer(callback, '❌ Ви не можете голосувати!')
            return
        if game.current_phase != "voting":
            await safe_callback_answer(callback, '❌ Зараз не фаза голосування!')
            return
        try:
            await bot.delete_message(chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        except:
            pass
        targets = [p for p in game.players if p.is_alive and p.user_id != vampire.user_id]
        if not targets:
            await safe_callback_answer(callback, '❌ Немає доступних цілей для голосування!')
            return
        keyboard_buttons = []
        for target in targets:
            button_text = f"{target.first_name}"
            if is_mafia_ally(vampire, target):
                from roles import get_role_emoji
                ally_emoji = get_role_emoji(target.role)
                button_text = f"{ally_emoji} {button_text}"
            keyboard_buttons.append([InlineKeyboardButton(
                text=button_text,
                callback_data=f"vampire_vote_self_target_{target.user_id}_{game.chat_id}"
            )])
        keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
        try:
            invite_link = await get_group_invite_link(game)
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
            logging.error(f"Не вдалося створити клавіатуру: {e}")
            group_keyboard = None
        await callback.message.answer(
            f"🧛 <b>Голосування від свого імені</b>\n\n"
            'Оберіть гравця, проти якого хочете проголосувати:',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        await safe_callback_answer(callback, '✅ Оберіть ціль для голосування')
    except Exception as e:
        logging.error(f"Помилка обробки голосу вампіра від свого імені: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')

@router.callback_query(F.data.startswith("final_"))
async def process_final_vote_callback(callback: CallbackQuery):
    try:
        data_parts = callback.data.split("_")
        if len(data_parts) < 4:
            await safe_callback_answer(callback, '❌ Помилка в даних!')
            return
        action = data_parts[1]
        target_user_id = int(data_parts[2])
        chat_id = int(data_parts[3])
        if chat_id not in active_games:
            await safe_callback_answer(callback, '❌ Гру не знайдено!')
            return
        game = active_games[chat_id]
        if game.final_voting_timer and game.final_voting_timer.done():
            return
        voter_id = callback.from_user.id
        voter = next((p for p in game.players if p.user_id == voter_id), None)
        if not voter or not voter.is_alive:
            await safe_callback_answer(callback, '❌ Ви не можете голосувати!')
            return
        if voter.user_id in game.lover_blocked_players:
            await safe_callback_answer(callback, '❌ Коханка заблокувала вас, тому ви не можете голосувати!', show_alert=True)
            return
        if voter.vampire_bitten:
            vampire = next((p for p in game.players if p.user_id == voter.vampire_bitten and p.role == PlayerRole.VAMPIRE and p.is_alive), None)
            if vampire and vampire.vampire_can_control:
                await safe_callback_answer(callback, '❌ Вас укусив вампір! Він керує вашим голосом, тому ви не можете голосувати самостійно.')
                return
        if voter.user_id == game.candidate_for_execution:
            await safe_callback_answer(callback, '❌ Ви не можете голосувати за власну страту чи помилування!')
            return
        if voter_id in game.final_votes["execute"]:
            game.final_votes["execute"].remove(voter_id)
        if voter_id in game.final_votes["pardon"]:
            game.final_votes["pardon"].remove(voter_id)
        game.final_votes[action].add(voter_id)
        await save_games(active_games)
        execute_count = len(game.final_votes["execute"])
        pardon_count = len(game.final_votes["pardon"])
        indexes = build_player_indexes(game)
        target_player = get_player_by_id(game, target_user_id, indexes)
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text=f"👍 {execute_count}", callback_data=f"final_execute_{target_user_id}_{chat_id}"),
                InlineKeyboardButton(text=f"👎 {pardon_count}", callback_data=f"final_pardon_{target_user_id}_{chat_id}")
            ]
        ])
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=game.final_vote_message_id,
                text=f"Ви впевнені, що хочете стратити {html_escape(target_player.first_name)} ?",
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        except Exception as e:
            error_message = str(e)
            if "message is not modified" not in error_message.lower():
                logging.error(f"Не вдалося оновити повідомлення про голосування: {e}")
        await safe_callback_answer(callback, f"✅ Ваш голос враховано!")
    except Exception as e:
        logging.error(f"Помилка обробки остаточного голосу: {e}")
        await safe_callback_answer(callback, '❌ Сталася помилка!')


@router.message(F.text == 'Скасувати страту', F.chat.type == "private")
async def judge_cancel_execution(message: Message):
    try:
        user_id = message.from_user.id
        for chat_id, game in active_games.items():
            judge = next((p for p in game.players if p.user_id == user_id and p.role == PlayerRole.JUDGE and p.is_alive), None)
            if not judge:
                continue
            if game.current_phase != "voting" or not game.candidate_for_execution:
                await message.answer('❌ Зараз страту скасувати не можна.')
                return
            if judge.judge_cancel_used:
                await message.answer('❌ Ви вже скористалися правом скасувати страту.')
                return
            judge.judge_cancel_used = True
            game.candidate_for_execution = None
            if game.final_voting_timer and not game.final_voting_timer.done():
                game.final_voting_timer.cancel()
            if game.final_vote_message_id:
                try:
                    await bot.delete_message(chat_id=game.chat_id, message_id=game.final_vote_message_id)
                except Exception:
                    pass
                game.final_vote_message_id = None
            await bot.send_message(
                game.chat_id,
                'Страту скасовано.' if getattr(game, "invis_mode", False) else '🧑\u200d⚖️ <b>Молодшому судді</b> не сподобалося рішення міста. Страту скасовано.',
                parse_mode="HTML"
            )
            await message.answer('✅ Страту скасовано.')
            await save_games(active_games)
            from day_phase import check_game_end_condition, end_game
            if check_game_end_condition(game):
                await end_game(game)
                return
            from night_phase import start_night_phase
            await start_night_phase(game)
            return
    except Exception as e:
        logging.error(f"Помилка обробки скасування страти суддею: {e}")

