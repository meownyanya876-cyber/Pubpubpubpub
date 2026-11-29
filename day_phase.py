from html import escape as html_escape
import asyncio
import logging
import random
from typing import List
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from config import bot, DAY_DISCUSSION_DURATION, VOTING_DURATION, PlayerRole, mafia_logger
from models import Game, Player
from storage import active_games, save_games, get_group_invite_link
from roles import get_role_emoji, get_role_name
from utils import is_mafia_ally, send_players_list, build_player_indexes, get_player_by_id, get_players_by_role
from statistics import load_stats, save_stats, update_player_stats

def check_game_end_condition(game: Game) -> bool:
    alive_players = [p for p in game.players if p.is_alive]
    if any(p.role == PlayerRole.KAMIKAZE and getattr(p, "kamikaze_won", False) for p in game.players):
        return True
    if len(alive_players) < 2:
        return True
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    mafia_count = len([p for p in alive_players if p.role in mafia_roles or (p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia)])
    
    judge_alive = next((p for p in alive_players if p.role == PlayerRole.JUDGE and p.judge_side == "mafia"), None)
    if judge_alive:
        mafia_count += 1
    
    maniac_alive = any(p for p in alive_players if p.role == PlayerRole.MANIAC)
    
    non_mafia_non_maniac_count = 0
    for p in alive_players:
        if p.role not in mafia_roles and not (p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia) and p.role != PlayerRole.MANIAC and p.role != PlayerRole.JUDGE:
            non_mafia_non_maniac_count += 1
        elif p.role == PlayerRole.SERGEANT and p.became_sheriff:
            non_mafia_non_maniac_count += 1
        elif p.role == PlayerRole.JUDGE and p.judge_side == "civilian":
            non_mafia_non_maniac_count += 1
    
    if maniac_alive and len(alive_players) == 2:
        return True
    
    if mafia_count == 0 and not maniac_alive:
        return True
    
    if maniac_alive:
        return False
    
    judge_mafia_side = any(p.role == PlayerRole.JUDGE and p.judge_side == "mafia" and p.is_alive for p in game.players)
    
    if judge_mafia_side:
        if mafia_count > non_mafia_non_maniac_count:
            return True
    else:
        if mafia_count >= non_mafia_non_maniac_count:
            return True
    return False

async def end_game(game: Game):
    if getattr(game, "ended", False):
        mafia_logger.info('Завершення гри вже запущено, повторний виклик пропущено')
        return
    game.ended = True
    game.is_active = False
    mafia_logger.info(f"Завершення гри в чаті {game.chat_id}")

    if game.night_timer and not game.night_timer.done():
        game.night_timer.cancel()
    if game.day_timer and not game.day_timer.done():
        game.day_timer.cancel()
    if game.voting_timer and not game.voting_timer.done():
        game.voting_timer.cancel()
    if game.final_voting_timer and not game.final_voting_timer.done():
        game.final_voting_timer.cancel()
    try:
        alive_players = [p for p in game.players if p.is_alive]
        is_draw = bool(game.players) and not alive_players
        mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST, PlayerRole.TWO_FACED]
        good_roles = [PlayerRole.SHERIFF, PlayerRole.DOCTOR, PlayerRole.CIVILIAN, PlayerRole.BUM, PlayerRole.LOVER, PlayerRole.ADMIRER, PlayerRole.SERGEANT, PlayerRole.GENERAL, PlayerRole.LUCKY]
        mafia_count = len([p for p in alive_players if p.role in mafia_roles or (p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia)])
        maniac_count = len([p for p in alive_players if p.role == PlayerRole.MANIAC])
        
        non_mafia_non_maniac_count = 0
        for p in alive_players:
            if p.role not in mafia_roles and not (p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia) and p.role != PlayerRole.MANIAC:
                non_mafia_non_maniac_count += 1
            elif p.role == PlayerRole.SERGEANT and p.became_sheriff:
                non_mafia_non_maniac_count += 1
        
        winners = []
        others = []
        kamikaze_winners = [p for p in game.players if p.role == PlayerRole.KAMIKAZE and getattr(p, "kamikaze_won", False)]
        
        if kamikaze_winners:
            winners.extend(kamikaze_winners)
            for p in game.players:
                if p not in winners:
                    others.append(p)
        elif maniac_count > 0 and len(alive_players) <= 2:
            for p in alive_players:
                if p.role == PlayerRole.MANIAC:
                    winners.append(p)
            for p in game.players:
                if p not in winners:
                    others.append(p)
        elif mafia_count == 0 and maniac_count == 0:
            for p in alive_players:
                if p.role in good_roles or (p.role == PlayerRole.SERGEANT and p.became_sheriff):
                    winners.append(p)
            for p in game.players:
                if p not in winners:
                    others.append(p)
        elif maniac_count == 0 and mafia_count >= non_mafia_non_maniac_count:
            for p in game.players:
                if p.role in mafia_roles or (p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia):
                    winners.append(p)
            for p in game.players:
                if p not in winners:
                    others.append(p)
        else:
            if mafia_count > 0 and maniac_count == 0:
                for p in alive_players:
                    if p.role in mafia_roles or (p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia):
                        winners.append(p)
                for p in game.players:
                    if p not in winners:
                        others.append(p)
            else:
                for p in alive_players:
                    if p.role in good_roles or (p.role == PlayerRole.SERGEANT and p.became_sheriff):
                        winners.append(p)
                for p in game.players:
                    if p not in winners:
                        others.append(p)

        mafia_won = any(p.role in [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST, PlayerRole.TWO_FACED] for p in winners)
        civilians_won = any(p.role in good_roles for p in winners)
        for p in game.players:
            if p.role == PlayerRole.JUDGE and p in others and p.judge_side is not None:
                if (p.judge_side == "mafia" and mafia_won) or (p.judge_side == "civilian" and civilians_won):
                    others.remove(p)
                    winners.append(p)

        winner_names = ", ".join([f"{p.first_name} ({get_role_name(p.role)})" for p in winners]) if winners else 'немає'
        mafia_logger.info(f"=== ГРУ ЗАВЕРШЕНО ===")
        if is_draw:
            mafia_logger.info('Нічия: усі гравці загинули')
        else:
            mafia_logger.info(f"Переможці: {winner_names}")
        all_roles = ", ".join([f"{p.first_name} - {get_role_name(p.role)}" for p in game.players])
        mafia_logger.info(f"Усі ролі: {all_roles}")
        kamikaze_won = any(p.role == PlayerRole.KAMIKAZE and getattr(p, "kamikaze_won", False) for p in game.players)
        kamikaze_killed_mafia = any(
            p.role == PlayerRole.KAMIKAZE and 
            getattr(p, "kamikaze_won", False) and 
            getattr(p, "kamikaze_killed_role", None) in 
            [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
            for p in game.players
        )
        kamikaze_killed_maniac = any(
            p.role == PlayerRole.KAMIKAZE and 
            getattr(p, "kamikaze_won", False) and 
            getattr(p, "kamikaze_killed_role", None) == PlayerRole.MANIAC
            for p in game.players
        )
        maniac_won = not is_draw and maniac_count > 0 and len(alive_players) <= 2
        mafia_won = not is_draw and not maniac_won and maniac_count == 0 and mafia_count > 0 and mafia_count >= non_mafia_non_maniac_count
        civilians_won = not is_draw and not maniac_won and mafia_count == 0 and maniac_count == 0
        mafia_logger.info(f"mafia_won={mafia_won}, civilians_won={civilians_won}, гравців: {len(game.players)}")
        
        mmr_results = {}
        stats = load_stats()
        for player in game.players:
            try:
                is_mafia_team = player.role in mafia_roles or player.role == PlayerRole.TWO_FACED
                if is_draw:
                    won = None
                elif kamikaze_won and (kamikaze_killed_mafia or kamikaze_killed_maniac):
                    won = player.role == PlayerRole.KAMIKAZE and getattr(player, "kamikaze_won", False)
                elif kamikaze_won:
                    won = False
                elif maniac_won:
                    won = player.role == PlayerRole.MANIAC
                elif mafia_won:
                    won = is_mafia_team
                elif civilians_won:
                    won = not is_mafia_team and player.role != PlayerRole.MANIAC
                else:
                    won = player in winners
                result = update_player_stats(player.user_id, player.first_name, player.role, won, stats=stats)
                mmr_results[player.user_id] = result
                outcome = 'нічия' if won is None else 'перемога' if won else 'поразка'
                mafia_logger.info(f"Статистика: {player.first_name} ({get_role_name(player.role)}) - {outcome} | ММР: {result['old_mmr']}→{result['new_mmr']} ({result['mmr_change']:+d})")
            except Exception as e:
                logging.error(f"Не вдалося оновити статистику гравця {player.first_name}: {e}", exc_info=True)
        if mmr_results:
            save_stats(stats)
        
        message_parts = ['🎮 <b>Гру завершено!</b>\n']
        if winners:
            message_parts.append('<b>Переможці:</b>')
            for i, p in enumerate(winners, 1):
                role_emoji = get_role_emoji(p.role)
                role_name = get_role_name(p.role)
                player_link = f'<a href="tg://user?id={p.user_id}">{html_escape(p.first_name)}</a>'
                message_parts.append(f"    {i}. {player_link} - {role_emoji} {role_name}")
        if others:
            message_parts.append('\n<b>Інші гравці:</b>')
            for i, p in enumerate(others, len(winners) + 1):
                role_emoji = get_role_emoji(p.role)
                role_name = get_role_name(p.role)
                player_link = f'<a href="tg://user?id={p.user_id}">{html_escape(p.first_name)}</a>'
                message_parts.append(f"    {i}. {player_link} - {role_emoji} {role_name}")
        final_message = "\n".join(message_parts)
        try:
            await bot.send_message(
                game.chat_id,
                final_message,
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати підсумкове повідомлення в чат {game.chat_id}: {e}")
    except Exception as e:
        logging.error(f"Помилка під час завершення гри: {e}", exc_info=True)
        mafia_logger.info(f"ПОМИЛКА під час завершення гри: {e}")
    finally:
        if game.chat_id in active_games:
            del active_games[game.chat_id]
        try:
            await save_games(active_games)
        except Exception as e:
            logging.error(f"Не вдалося зберегти ігри після завершення: {e}")


async def start_day_phase(game: Game):
    game.current_phase = "day"
    game.mafia_chat_active = False
    await save_games(active_games)
    game.day_timer = asyncio.create_task(day_timer(game))

async def day_timer(game: Game):
    try:
        await asyncio.sleep(DAY_DISCUSSION_DURATION)
        if getattr(game, "ended", False):
            return
        if game.chat_id not in active_games:
            return
        if game.current_phase != "day":
            return
        await start_voting_phase(game)
    except asyncio.CancelledError:
        return
    except Exception as e:
        logging.error(f"Помилка в таймері дня: {e}")

async def start_voting_phase(game: Game):
    game.current_phase = "voting"
    await save_games(active_games)
    alive_players = [p for p in game.players if p.is_alive]
    if len(alive_players) <= 1:
        await end_game(game)
        return
    try:
        voting_keyboard = InlineKeyboardMarkup(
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
        voting_keyboard = None
    await bot.send_message(
        game.chat_id,
        f"Час визначити й покарати винних.\n"
        f"Голосування триватиме {VOTING_DURATION} сек.",
        reply_markup=voting_keyboard,
        parse_mode="HTML"
    )
    for player in alive_players:
        await send_voting_menu(player, game)
    game.voting_timer = asyncio.create_task(voting_timer(game))

async def send_voting_menu(player: Player, game: Game):
    if False and player.role == PlayerRole.KAMIKAZE:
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
        
        keyboard_buttons = []
        for target in [p for p in game.players if p.is_alive and p.user_id != player.user_id]:
            keyboard_buttons.append([InlineKeyboardButton(
                text=f"{target.first_name}",
                callback_data=f"kamikaze_explode_{target.user_id}_{game.chat_id}"
            )])
        
        keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
        
        try:
            await bot.send_message(
                player.user_id,
                '💣 <b>Камікадзе!</b>\n\n'
                'Оберіть, кого підірвати:',
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення камікадзе {player.first_name}: {e}")
        return
    
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id]
    if not targets:
        return
    if player.vampire_bitten:
        indexes = build_player_indexes(game)
        bitten_vampire = get_player_by_id(game, player.vampire_bitten, indexes)
        vampire = bitten_vampire if (bitten_vampire and bitten_vampire.role == PlayerRole.VAMPIRE and bitten_vampire.is_alive) else None
        bitten_has_lover = player.user_id in game.lover_blocked_players
        if vampire and vampire.vampire_can_control and not bitten_has_lover:
            mafia_logger.info(f"Гравець {player.first_name} укушений вампіром {vampire.first_name}, голосування заблоковано")
            try:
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
                    player.user_id,
                    '🧛 <b>Вас укусив вампір!</b>\n\n'
                    'Вампір керуватиме вашим голосом у цьому голосуванні.\n'
                    'Ви не можете голосувати самостійно.',
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення укушеному гравцеві {player.first_name}: {e}")
            return
    if player.role == PlayerRole.VAMPIRE and player.vampire_bitten:
        indexes = build_player_indexes(game)
        bitten_player = get_player_by_id(game, player.vampire_bitten, indexes)
        if bitten_player and not bitten_player.is_alive:
            bitten_player = None
        mafia_logger.info(f"Вампір {player.first_name} намагається голосувати, укушений гравець: {bitten_player.first_name if bitten_player else 'не знайдений'}, can_control: {player.vampire_can_control}, lover_blocked: {player.lover_blocked}")
        bitten_has_lover = bitten_player and bitten_player.user_id in game.lover_blocked_players
        if bitten_player and player.vampire_can_control and not bitten_has_lover:
            has_lover = player.lover_blocked or player.user_id in game.lover_blocked_players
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
            keyboard_buttons = [
                [InlineKeyboardButton(
                    text=f"🧛 Проголосувати від імені {bitten_player.first_name}",
                    callback_data=f"vampire_vote_bitten_{game.chat_id}"
                )],
                [InlineKeyboardButton(
                    text=f"🚫 Не голосувати від імені {bitten_player.first_name}",
                    callback_data=f"vampire_skip_bitten_{game.chat_id}"
                )]
            ]
            if not has_lover:
                keyboard_buttons.append([
                    InlineKeyboardButton(
                        text=f"🧛 Проголосувати від свого імені",
                        callback_data=f"vampire_vote_self_{game.chat_id}"
                    )
                ])
                keyboard_buttons.append([
                    InlineKeyboardButton(
                        text=f"🚫 Не голосувати від свого імені",
                        callback_data=f"vampire_skip_self_{game.chat_id}"
                    )
                ])
            keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
            try:
                message_text = '🧛 <b>Вампіре, час голосувати!</b>\n\n'
                if has_lover:
                    message_text += f"До вас приходила коханка, тож ви можете голосувати тільки від імені укушеного гравця ({html_escape(bitten_player.first_name)}).\n\n"
                else:
                    message_text += 'Ви можете проголосувати:\n'
                    message_text += f"• Від імені укушеного гравця ({html_escape(bitten_player.first_name)})\n"
                    message_text += '• Від свого імені\n\n'
                message_text += 'Оберіть варіант:'
                await bot.send_message(
                    player.user_id,
                    message_text,
                    reply_markup=keyboard,
                    parse_mode="HTML"
                )
                mafia_logger.info(f"Меню голосування вампіра надіслано {player.first_name}")
            except Exception as e:
                logging.error(f"Не вдалося надіслати меню голосування вампірові {player.first_name}: {e}")
            return
        elif bitten_player and not player.vampire_can_control:
            mafia_logger.info(f"Вампір {player.first_name} укусив комісара й може голосувати лише від свого імені")
        else:
            mafia_logger.info(f"Вампір {player.first_name} може голосувати тільки від свого імені")
    if player.lover_blocked or player.user_id in game.lover_blocked_players:
        if player.role == PlayerRole.VAMPIRE and player.vampire_bitten and player.vampire_can_control:
            pass
        else:
            return
    keyboard_buttons = []
    for target in targets:
        button_text = f"{target.first_name}"
        if is_mafia_ally(player, target):
            ally_emoji = get_role_emoji(target.role)
            button_text = f"{ally_emoji} {button_text}"
        elif player.role == PlayerRole.SHERIFF and target.role == PlayerRole.SERGEANT:
            sergeant_emoji = get_role_emoji(PlayerRole.SERGEANT)
            button_text = f"{sergeant_emoji} {button_text}"
        elif player.role == PlayerRole.SERGEANT and target.role == PlayerRole.SHERIFF:
            sheriff_emoji = get_role_emoji(PlayerRole.SHERIFF)
            button_text = f"{sheriff_emoji} {button_text}"
        keyboard_buttons.append([InlineKeyboardButton(
            text=button_text, 
            callback_data=f"vote_{target.user_id}_{game.chat_id}"
        )])
    keyboard_buttons.append([InlineKeyboardButton(
        text='🚫 Не голосувати',
        callback_data=f"vote_skip_{game.chat_id}"
    )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    try:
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
            player.user_id,
            '<b>Голосування!</b>\n\n'
            'Оберіть гравця, проти якого хочете проголосувати:',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception as e:
        logging.error(f"Не вдалося надіслати меню голосування гравцеві {player.first_name}: {e}")

async def voting_timer(game: Game):
    try:
        await asyncio.sleep(VOTING_DURATION)
        if getattr(game, "ended", False):
            return
        if game.chat_id not in active_games:
            return
        if game.current_phase != "voting":
            return
        await process_voting_results(game)
    except asyncio.CancelledError:
        return
    except Exception as e:
        logging.error(f"Помилка в таймері голосування: {e}")

async def process_voting_results(game: Game):
    if getattr(game, "ended", False):
        return
    vote_count = {}
    players_by_id = {p.user_id: p for p in game.players}
    for voter_id, target_id in game.votes.items():
        voter = players_by_id.get(voter_id)
        vote_weight = 2 if voter and voter.is_alive and voter.role == PlayerRole.GENERAL else 1
        if not isinstance(target_id, int):
            continue
        vote_count[target_id] = vote_count.get(target_id, 0) + vote_weight
    if not vote_count:
        await bot.send_message(
            game.chat_id,
            'Голосування завершено. Думки мешканців розійшлися… Як і самі мешканці. Нікого не страчено.',
            parse_mode="HTML"
        )
        if check_game_end_condition(game):
            await end_game(game)
            return
        await asyncio.sleep(3)
        from night_phase import start_night_phase
        await start_night_phase(game)
        return
    max_votes = max(vote_count.values())
    candidates = [player_id for player_id, votes in vote_count.items() if votes == max_votes]
    if len(candidates) > 1:
        judge_passive = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side is not None), None)
        if judge_passive:
            mafia_voter_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
            best_candidate_id = None
            best_pct = -1.0
            for cand_id in candidates:
                non_judge_voters = [v_id for v_id, t_id in game.votes.items() if t_id == cand_id and v_id != judge_passive.user_id]
                if not non_judge_voters:
                    continue
                side_count = 0
                side_weight = 0
                for v_id in non_judge_voters:
                    voter = next((p for p in game.players if p.user_id == v_id), None)
                    if voter is None:
                        continue
                    voter_weight = 2 if voter.is_alive and voter.role == PlayerRole.GENERAL else 1
                    side_weight += voter_weight
                    if judge_passive.judge_side == "mafia":
                        if voter.role in mafia_voter_roles or (voter.role == PlayerRole.TWO_FACED and voter.two_faced_joined_mafia):
                            side_count += voter_weight
                    else:
                        if voter.role not in mafia_voter_roles and not (voter.role == PlayerRole.TWO_FACED and voter.two_faced_joined_mafia) and voter.role not in (PlayerRole.MANIAC, PlayerRole.JUDGE):
                            side_count += voter_weight
                pct = side_count / side_weight if side_weight else 0
                if pct >= 0.5 and pct > best_pct:
                    best_pct = pct
                    best_candidate_id = cand_id
            if best_candidate_id is not None:
                candidates = [best_candidate_id]
    if len(candidates) > 1:
        await bot.send_message(
            game.chat_id,
            'Думки мешканців розійшлися… Як і самі мешканці. Нікого не страчено.',
            parse_mode="HTML"
        )
        if check_game_end_condition(game):
            await end_game(game)
            return
        await asyncio.sleep(3)
        from night_phase import start_night_phase
        await start_night_phase(game)
        return
    executed_id = candidates[0]
    indexes = build_player_indexes(game)
    executed_player = get_player_by_id(game, executed_id, indexes)
    game.candidate_for_execution = executed_id
    game.final_votes = {"execute": set(), "pardon": set()}
    execute_count = 0
    pardon_count = 0
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=f"👍 {execute_count}", callback_data=f"final_execute_{executed_id}_{game.chat_id}"),
            InlineKeyboardButton(text=f"👎 {pardon_count}", callback_data=f"final_pardon_{executed_id}_{game.chat_id}")
        ]
    ])
    message = await bot.send_message(
        game.chat_id,
        f"Ви впевнені, що хочете стратити {html_escape(executed_player.first_name)} ?",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    game.final_vote_message_id = message.message_id
    await save_games(active_games)
    game.final_voting_timer = asyncio.create_task(final_voting_timer(game))

async def final_voting_timer(game: Game):
    try:
        await asyncio.sleep(25)
        if getattr(game, "ended", False):
            return
        if game.chat_id not in active_games:
            return
        if game.current_phase != "voting":
            return
        await process_final_voting_results(game)
    except asyncio.CancelledError:
        return
    except Exception as e:
        logging.error(f"Помилка в таймері фінального голосування: {e}")

async def process_final_voting_results(game: Game):
    if getattr(game, "ended", False):
        return
    execute_count = len(game.final_votes["execute"])
    pardon_count = len(game.final_votes["pardon"])
    
    indexes = build_player_indexes(game)
    
    if game.final_vote_message_id:
        try:
            await bot.delete_message(chat_id=game.chat_id, message_id=game.final_vote_message_id)
        except Exception as e:
            logging.error(f"Не вдалося видалити повідомлення про страту: {e}")
    
    if game.candidate_for_execution:
        executed_player = get_player_by_id(game, game.candidate_for_execution, indexes)
    else:
        executed_player = None
    
    results_text = f"<b>Результати голосування:</b>\n{execute_count} 👍  |  {pardon_count} 👎\n\n"
    
    if executed_player and execute_count > pardon_count:
        advocate_with_alibi = None
        for p in game.players:
            if (
                p.role == PlayerRole.ADVOCATE
                and p.advocate_alibi_current == executed_player.user_id
                and not p.advocate_alibi_used
            ):
                advocate_with_alibi = p
                break
        
        advocate_blocked = advocate_with_alibi and advocate_with_alibi.user_id in game.lover_blocked_players
        judge_alibi_buff = getattr(game, 'judge_alibi_buff', False)
        judge_mafia_buff = getattr(game, 'judge_mafia_buff', False)
        judge_lover_buff = getattr(game, 'judge_lover_buff', False)
        judge_checked = executed_player.user_id in getattr(game, 'judge_checked_players', [])

        if judge_alibi_buff and advocate_with_alibi and advocate_blocked:
            game.lover_blocked_players.remove(advocate_with_alibi.user_id)
            advocate_with_alibi.lover_blocked = False
            advocate_blocked = False

        if judge_mafia_buff and judge_checked:
            advocate_with_alibi = None

        if judge_lover_buff and advocate_with_alibi and advocate_blocked:
            advocate_with_alibi.advocate_alibi_current = None
            advocate_with_alibi.advocate_alibi_used = True
            advocate_with_alibi = None

        if advocate_with_alibi and not advocate_blocked:
            player_link = f'<a href="tg://user?id={executed_player.user_id}">{html_escape(executed_player.first_name)}</a>'
            await bot.send_message(
                game.chat_id,
                f"{player_link} не страчено." if getattr(game, "invis_mode", False) else f"{player_link} цей гравець мав алібі!",
                parse_mode="HTML"
            )
            advocate_with_alibi.advocate_alibi_current = None
            advocate_with_alibi.advocate_alibi_used = True
            await save_games(active_games)
        else:
            executed_player.is_alive = False
            
            if executed_player.role == PlayerRole.KAMIKAZE:
                mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST, PlayerRole.TWO_FACED]
                alive_mafia_players = [
                    p for p in game.players
                    if p.is_alive
                    and p.user_id != executed_player.user_id
                    and p.role in mafia_roles
                    and (p.role != PlayerRole.TWO_FACED or p.two_faced_joined_mafia)
                ]
                if alive_mafia_players:
                    keyboard = InlineKeyboardMarkup(inline_keyboard=[])
                    for player in alive_mafia_players:
                        keyboard.inline_keyboard.append([
                            InlineKeyboardButton(
                                text=f"{player.first_name}",
                                callback_data=f"kamikaze_execute_explode_{player.user_id}_{game.chat_id}"
                            )
                        ])
                    
                    try:
                        await bot.send_message(
                            executed_player.user_id,
                            '💣 <b>Камікадзе!</b>\n\n'
                            'Вас стратили, але ви ще можете підірватися й забрати когось із собою!\n\n'
                            'Оберіть, кого підірвати:',
                            reply_markup=keyboard,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати повідомлення страченому камікадзе {executed_player.first_name}: {e}")
            
            try:
                await bot.send_message(
                    executed_player.user_id,
                    '<b>Вас убили :(</b>\n\n'
                    '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>',
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення страченому гравцеві: {e}")
            player_link = f'<a href="tg://user?id={executed_player.user_id}">{html_escape(executed_player.first_name)}</a>'
            role_emoji = get_role_emoji(executed_player.role)
            role_name_bold = f"<b>{get_role_name(executed_player.role)}</b>"
            mafia_logger.info(f"Страчено: {executed_player.first_name} ({get_role_name(executed_player.role)})")
            results_text += f"<i>{player_link} стратили на денних зборах!</i>\n"
            if not getattr(game, "invis_mode", False):
                results_text += f"Його роль: {role_emoji} {role_name_bold}.."
            await bot.send_message(
                game.chat_id,
                results_text,
                parse_mode="HTML"
            )
            
            if executed_player.role == PlayerRole.DON:
                don_alive = len(get_players_by_role(game, PlayerRole.DON, alive_only=True, indexes=indexes)) > 0
                if not don_alive:
                    mafia_members = [p for p in game.players if p.is_alive and p.role == PlayerRole.MAFIA]
                    
                    if mafia_members:
                        new_don = random.choice(mafia_members)
                        
                        old_role = new_don.role
                        new_don.role = PlayerRole.DON
                        mafia_logger.info(f"Мафія {new_don.first_name} (роль до зміни: {old_role}) став доном після страти попереднього дона")
                        
                        from roles import reveal_advocate_and_mafia
                        try:
                            await asyncio.sleep(1)
                            await reveal_advocate_and_mafia(game)
                        except Exception as e:
                            logging.error(f"Не вдалося показати союзників новому донові {new_don.first_name}: {e}")
    else:
        results_text += 'Думки мешканців розійшлися… Як і самі мешканці. Нікого не страчено.'
        await bot.send_message(
            game.chat_id,
            results_text,
            parse_mode="HTML"
        )
        if check_game_end_condition(game):
            await end_game(game)
            return
    if check_game_end_condition(game):
        await end_game(game)
        return
    else:
        await asyncio.sleep(3)
        from night_phase import start_night_phase
        await start_night_phase(game)


