from html import escape as html_escape
import asyncio
import logging
import random
from typing import List
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from config import bot, NIGHT_DURATION, MORNING_PHOTO, PlayerRole, mafia_logger
from models import Game, Player
from storage import active_games, save_games, get_group_invite_link
from roles import get_role_emoji, get_role_name
from utils import send_players_list, is_mafia_ally, get_mafia_priority, build_player_indexes, get_player_by_id, get_player_by_name, get_player_by_action_target, get_players_by_role, get_mafia_status

async def send_role_announcement(game: Game, text: str, **kwargs):
    if not getattr(game, "invis_mode", False):
        await bot.send_message(game.chat_id, text, **kwargs)

def vampire_has_judge_buff(game: Game) -> bool:
    return bool(getattr(game, "judge_vampire_buff", False)) and any(
        p.role == PlayerRole.JUDGE and p.judge_side == "civilian"
        for p in game.players
    )

def vampire_can_bite_tonight(game: Game) -> bool:
    if vampire_has_judge_buff(game):
        return True
    return game.vampire_can_bite_this_night and getattr(game, "vampire_last_bite_target", None) is None

def vampire_bite_action_done(game: Game, vampire_user_id: int) -> bool:
    prefix = f"{vampire_user_id}_"
    for action_key in game.night_actions:
        if action_key.startswith(prefix) and (
            "укус_вампір" in action_key or action_key.endswith("_vampire_bite_skip")
        ):
            return True
    return False

def advocate_alibi_targets(player: Player, game: Game) -> List[Player]:
    current_night = game.day_number
    return [
        target for target in game.players
        if target.is_alive
        and player.advocate_alibi_history.get(target.user_id, -10) < current_night - 1
    ]

def mafia_role_has_special_action(player: Player, game: Game) -> bool:
    if player.role == PlayerRole.DON:
        return is_commissar_alive(game)
    if player.role == PlayerRole.ADVOCATE:
        return bool(advocate_alibi_targets(player, game))
    if player.role == PlayerRole.VAMPIRE:
        return vampire_can_bite_tonight(game)
    return False

def mafia_role_has_kill_targets(player: Player, game: Game) -> bool:
    return any(
        target.is_alive and target.user_id != player.user_id and not is_mafia_ally(player, target)
        for target in game.players
    )

def build_bum_attackers(game: Game, indexes, mafia_target, mafia_action_key,
                        sheriff_target, maniac_target, two_faced_target):
    'Повертає лише атаки, обрані для обробки, зокрема й невдалі.'
    result = {}

    def add_attack(target, action_types, selected_key=None):
        if target is None:
            return
        actions = game.night_actions.items()
        if selected_key is not None:
            actions = [(selected_key, game.night_actions.get(selected_key))]
        for action_key, target_value in actions:
            try:
                attacker_id, action_type = action_key.split("_", 1)
                attacker_id = int(attacker_id)
            except (ValueError, AttributeError):
                continue
            if action_type not in action_types or attacker_id in game.lover_blocked_players:
                continue
            attacker = get_player_by_id(game, attacker_id, indexes)
            selected_target = get_player_by_action_target(game, target_value, indexes)
            if not attacker or not attacker.is_alive or not selected_target or selected_target.user_id != target.user_id:
                continue
            expected_role = action_types[action_type]
            promoted_sheriff = (expected_role == PlayerRole.SHERIFF
                                and attacker.role == PlayerRole.SERGEANT
                                and attacker.became_sheriff)
            if attacker.role != expected_role and not promoted_sheriff:
                continue
            entry = (action_types[action_type], attacker.first_name)
            if entry not in result.setdefault(target.user_id, []):
                result[target.user_id].append(entry)
            return

    mafia_types = {
        "вбивство": PlayerRole.MAFIA,
        "вбивство_дон": PlayerRole.DON,
        "вбивство_вампір": PlayerRole.VAMPIRE,
        "вбивство_адвокат": PlayerRole.ADVOCATE,
        "вбивство_журналіст": PlayerRole.JOURNALIST,
    }
    if mafia_target is not None:
        if mafia_action_key:
            add_attack(mafia_target, mafia_types, mafia_action_key)
        # Вибір рядового мафіозі іноді не має надійного ключа. Шукаємо
        # відповідну дію мафії й ігноруємо голоси з нижчим пріоритетом.
        if mafia_target.user_id not in result:
            add_attack(mafia_target, {"вбивство": PlayerRole.MAFIA})
    add_attack(sheriff_target, {"вбивство_комісар": PlayerRole.SHERIFF})
    add_attack(maniac_target, {"вбивство_маніяк": PlayerRole.MANIAC})
    add_attack(two_faced_target, {"вбивство_дволикий": PlayerRole.TWO_FACED})
    return result

def public_killer_role(killer_role, attackers, indirect_admirer=False):
    if indirect_admirer:
        return PlayerRole.ADMIRER
    mafia_roles = {PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.VAMPIRE,
                   PlayerRole.ADVOCATE, PlayerRole.JOURNALIST}
    if killer_role in mafia_roles:
        return next((role for role, _ in attackers if role in mafia_roles), killer_role)
    return killer_role

async def send_mafia_action_choice_menu(player: Player, game: Game) -> bool:
    special_available = mafia_role_has_special_action(player, game)
    kill_available = mafia_role_has_kill_targets(player, game)
    if not kill_available:
        game.night_actions[f"{player.user_id}_kill_skip"] = "skip"
        await save_games(active_games)

    if not special_available:
        return await send_mafia_kill_menu(player, game)
    if not kill_available:
        return await send_mafia_special_menu(player, game)

    if player.role == PlayerRole.DON:
        special_label = 'Шукати комісара'
    elif player.role == PlayerRole.ADVOCATE:
        special_label = 'Дати алібі'
    else:
        special_label = 'Укусити'
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=special_label,
            callback_data=f"mafia_order_special_{game.chat_id}"
        ),
        InlineKeyboardButton(
            text='Вистрілити',
            callback_data=f"mafia_order_kill_{game.chat_id}"
        )
    ]])
    try:
        message = await bot.send_message(
            player.user_id,
            'Оберіть першу дію. Другу зможете виконати після неї:',
            reply_markup=keyboard
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню вибору дії {player.first_name}: {e}")
        return False

async def send_mafia_kill_menu(player: Player, game: Game) -> bool:
    if player.role == PlayerRole.DON:
        return await send_don_kill_menu(player, game)
    if player.role == PlayerRole.ADVOCATE:
        return await send_advocate_kill_menu(player, game)
    if player.role == PlayerRole.VAMPIRE:
        return await send_vampire_kill_menu(player, game)
    return False

async def send_mafia_special_menu(player: Player, game: Game) -> bool:
    if player.role == PlayerRole.DON:
        return await send_don_action_menu(player, game)
    if player.role == PlayerRole.ADVOCATE:
        return await send_advocate_action_menu(player, game)
    if player.role == PlayerRole.VAMPIRE:
        return await send_vampire_action_menu(player, game)
    return False

def mafia_role_action_done(game: Game, player: Player, action: str) -> bool:
    prefix = f"{player.user_id}_"
    for action_key in game.night_actions:
        if not action_key.startswith(prefix):
            continue
        if action == "kill" and ("вбивство" in action_key or action_key.endswith("_kill_skip")):
            return True
        if action == "special":
            if player.role == PlayerRole.DON and "перевірка_дон" in action_key:
                return True
            if player.role == PlayerRole.ADVOCATE and ("алібі" in action_key or action_key.endswith("_alibi_skip")):
                return True
            if player.role == PlayerRole.VAMPIRE and (
                "укус_вампір" in action_key or action_key.endswith("_vampire_bite_skip")
            ):
                return True
    return False

async def send_next_mafia_action(player: Player, game: Game) -> bool:
    has_kill = mafia_role_action_done(game, player, "kill")
    has_special = mafia_role_action_done(game, player, "special")
    if has_kill and not has_special and mafia_role_has_special_action(player, game):
        return await send_mafia_special_menu(player, game)
    if has_special and not has_kill and mafia_role_has_kill_targets(player, game):
        return await send_mafia_kill_menu(player, game)
    return False

def is_commissar_alive(game: Game) -> bool:
    for player in game.players:
        if not player.is_alive:
            continue
        if player.role == PlayerRole.SHERIFF:
            return True
        if player.role == PlayerRole.SERGEANT and player.became_sheriff:
            return True
    return False

async def send_night_actions_to_players(game: Game):
    for player in game.players:
        player.action_message_id = None
    await save_games(active_games)
    active_players = 0
    for player in game.players:
        if player.is_alive:
            try:
                sent = await send_classic_night_actions(player, game)
                if sent:
                    active_players += 1
            except Exception as e:
                logging.error(f"Не вдалося надіслати нічну дію гравцеві {player.first_name}: {e}")
    await activate_mafia_chat(game)
    await activate_sheriff_chat(game)
    mafia_logger.info(f"Нічні дії надіслано {active_players} гравцям")

async def activate_mafia_chat(game: Game):
    mafia_players = [p for p in game.players if p.is_alive and p.role in [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]]
    if len(mafia_players) > 1:
        game.mafia_chat_active = True
        await save_games(active_games)
        for player in mafia_players:
            pass

async def activate_sheriff_chat(game: Game):
    indexes = build_player_indexes(game)
    sheriff_players = get_players_by_role(game, PlayerRole.SHERIFF, alive_only=True, indexes=indexes)
    sheriff_player = sheriff_players[0] if sheriff_players else None
    sergeant_players = [p for p in get_players_by_role(game, PlayerRole.SERGEANT, alive_only=True, indexes=indexes) if not p.became_sheriff]
    sergeant_player = sergeant_players[0] if sergeant_players else None
    
    if sheriff_player and sergeant_player:
        game.sheriff_chat_active = True
        await save_games(active_games)
        for player in [sheriff_player, sergeant_player]:
            pass

async def night_timer(game: Game):
    try:
        await asyncio.sleep(NIGHT_DURATION)
        if getattr(game, "ended", False):
            return
        if game.chat_id in active_games and game.current_phase == "night":
            await process_night_actions(game)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logging.error(f"Помилка в таймері ночі: {e}")

async def check_all_night_actions_complete(game: Game):
    if game.current_phase != "night":
        return
    active_roles_players = []
    for player in game.players:
        if not player.is_alive:
            continue
        if player.role == PlayerRole.MAFIA:
            active_roles_players.append((player.user_id, "kill"))
        elif player.role == PlayerRole.DON:
            if is_commissar_alive(game):
                active_roles_players.append((player.user_id, "don_check"))
            active_roles_players.append((player.user_id, "kill"))
        elif player.role == PlayerRole.MANIAC:
            active_roles_players.append((player.user_id, "maniac_action"))
        elif player.role == PlayerRole.ADVOCATE:
            kill_targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
            current_night = game.day_number
            alibi_targets = [
                p for p in game.players
                if p.is_alive and player.advocate_alibi_history.get(p.user_id, -10) < current_night - 1
            ]
            if alibi_targets:
                active_roles_players.append((player.user_id, "alibi"))
            if kill_targets:
                active_roles_players.append((player.user_id, "kill"))
        elif player.role == PlayerRole.SHERIFF:
            active_roles_players.append((player.user_id, "sheriff_action"))
        elif player.role == PlayerRole.DOCTOR:
            active_roles_players.append((player.user_id, "guard"))
        elif player.role == PlayerRole.JUDGE:
            if player.judge_side is None:
                active_roles_players.append((player.user_id, "judge_side_choice"))
        elif player.role == PlayerRole.LOVER:
            active_roles_players.append((player.user_id, "lover_visit"))
        elif player.role == PlayerRole.VAMPIRE:
            if vampire_can_bite_tonight(game):
                active_roles_players.append((player.user_id, "vampire_bite"))
            active_roles_players.append((player.user_id, "kill"))
        elif player.role == PlayerRole.BUM:
            active_roles_players.append((player.user_id, "bum_visit"))
        elif player.role == PlayerRole.JOURNALIST:
            active_roles_players.append((player.user_id, "journalist_interview"))
            active_roles_players.append((player.user_id, "kill"))
        elif player.role == PlayerRole.TWO_FACED:
            if player.two_faced_joined_mafia:
                active_roles_players.append((player.user_id, "two_faced_kill"))
            else:
                active_roles_players.append((player.user_id, "two_faced_search"))
        elif player.role == PlayerRole.ADMIRER:
            active_roles_players.append((player.user_id, "admirer_heal"))
        elif player.role == PlayerRole.SERGEANT:
            pass
        elif player.role == PlayerRole.LUCKY:
            pass
        elif player.role == PlayerRole.WEREWOLF:
            pass
    all_complete = True
    for player_id, action_type in active_roles_players:
        found = False
        player_str = str(player_id)
        for action_key in game.night_actions.keys():
            if action_key.startswith(player_str + "_"):
                if action_type == "kill":
                    if "вбивство" in action_key or action_key.endswith("_kill_skip"):
                        found = True
                        break
                elif action_type == "check":
                    if "перевірка" in action_key:
                        found = True
                        break
                elif action_type == "sheriff_action":
                    if "перевірка" in action_key or "вбивство_комісар" in action_key:
                        found = True
                        break
                elif action_type == "guard":
                    if "захист" in action_key:
                        found = True
                        break
                elif action_type == "alibi":
                    if "алібі" in action_key or action_key.endswith("_alibi_skip"):
                        found = True
                        break
                elif action_type == "judge_side_choice":
                    if f"{player_id}_judge_side_choice" in game.night_actions:
                        found = True
                        break
                elif action_type == "don_check":
                    if "перевірка_дон" in action_key:
                        found = True
                        break
                elif action_type == "lover_visit":
                    if "коханка" in action_key or action_key.endswith("_lover_skip"):
                        found = True
                        break
                elif action_type == "vampire_bite":
                    if "укус_вампір" in action_key or action_key.endswith("_vampire_bite_skip"):
                        found = True
                        break
                elif action_type == "bum_visit":
                    if "безхатько" in action_key:
                        found = True
                        break
                elif action_type == "journalist_interview":
                    if "інтерв’ю_журналіст" in action_key:
                        found = True
                        break
                elif action_type == "two_faced_search":
                    if "пошук_дволикий" in action_key:
                        found = True
                        break
                elif action_type == "two_faced_kill":
                    if "вбивство_дволикий" in action_key:
                        found = True
                        break
                elif action_type == "admirer_heal":
                    if "лікування_шанувальниця" in action_key:
                        found = True
                        break
                elif action_type == "maniac_action":
                    if "вбивство_маніяк" in action_key or "лікування_маніяк" in action_key:
                        found = True
                        break
        if not found:
            all_complete = False
            break
    if all_complete:
        if game.night_timer and not game.night_timer.done():
            game.night_timer.cancel()
        await process_night_actions(game)

async def process_night_actions(game: Game):
    if game.current_phase != "night":
        return
    game.current_phase = "processing"
    
    indexes = build_player_indexes(game)
    sheriff_alive_at_night_start = any(p.is_alive and (p.role == PlayerRole.SHERIFF or (p.role == PlayerRole.SERGEANT and p.became_sheriff)) for p in game.players)
    sergeant_alive_at_night_start = any(p.is_alive and p.role == PlayerRole.SERGEANT and not p.became_sheriff for p in game.players)
    general_protected_ids = {
        p.user_id for p in game.players
        if p.is_alive and p.role == PlayerRole.GENERAL and sheriff_alive_at_night_start and sergeant_alive_at_night_start
    }
    
    players_protected_by_doctor = []
    for player in game.players:
        if player.user_id in game.night_visits:
            if PlayerRole.DOCTOR in game.night_visits[player.user_id] and PlayerRole.LOVER in game.night_visits[player.user_id]:
                players_protected_by_doctor.append(player.user_id)
                if player.user_id in game.lover_blocked_players:
                    game.lover_blocked_players.remove(player.user_id)
                player.lover_blocked = False
                mafia_logger.info(f"Лікар зняв блокування Коханки з гравця {player.first_name}")
    
    players_protected_by_admirer = []
    for player in game.players:
        if player.user_id in game.night_visits:
            if PlayerRole.ADMIRER in game.night_visits[player.user_id] and PlayerRole.LOVER in game.night_visits[player.user_id]:
                players_protected_by_admirer.append(player.user_id)
                if player.user_id in game.lover_blocked_players:
                    game.lover_blocked_players.remove(player.user_id)
                player.lover_blocked = False
                mafia_logger.info(f"Шанувальниця зняла блокування Коханки з гравця {player.first_name}")
    
    lover_blocked_kill_attempts = {}
    for blocked_user_id in list(game.lover_blocked_players):
        if blocked_user_id in players_protected_by_doctor or blocked_user_id in players_protected_by_admirer:
            continue
        advocate_with_alibi = next(
            (
                p for p in game.players
                if p.is_alive
                and p.role == PlayerRole.ADVOCATE
                and not getattr(p, "advocate_alibi_used", False)
                and p.advocate_alibi_current == blocked_user_id
            ),
            None
        )
        advocate_blocked = False
        if advocate_with_alibi and not advocate_blocked:
            if blocked_user_id in game.lover_blocked_players:
                game.lover_blocked_players.remove(blocked_user_id)
            blocked_player = get_player_by_id(game, blocked_user_id, indexes)
            if blocked_player:
                blocked_player.lover_blocked = False
                if blocked_user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[blocked_user_id]:
                    game.night_visits[blocked_user_id] = [
                        r for r in game.night_visits[blocked_user_id] if r != PlayerRole.LOVER
                    ]
            if not getattr(game, 'judge_alibi_buff', False):
                advocate_with_alibi.advocate_alibi_used = True
                advocate_with_alibi.advocate_alibi_current = None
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
                    blocked_player.user_id,
                    '💃 <b>Коханка</b> уже збиралася відвернути твою увагу цієї ночі…\n'
                    'але помітила поруч <b>👨🏼\u200d💼 Адвоката</b>',
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення гравцеві {blocked_player.first_name}: {e}")
            await save_games(active_games)
            continue
        blocked_player = get_player_by_id(game, blocked_user_id, indexes)
        if blocked_player and blocked_player.role == PlayerRole.MANIAC and blocked_player.maniac_is_healing:
            game.lover_blocked_players.remove(blocked_user_id)
            if hasattr(blocked_player, 'lover_blocked'):
                blocked_player.lover_blocked = False
            mafia_logger.info(f"Маніяк {blocked_player.first_name} лікується. Блокування Коханки знято")
            continue
        keys_to_remove = [key for key in game.night_actions.keys() 
                         if key.startswith(str(blocked_user_id) + "_") 
                         and "укус_вампір" not in key 
                         and "лікування_маніяк" not in key]
        for key in keys_to_remove:
            if "вбивство" in key:
                lover_blocked_kill_attempts[blocked_user_id] = key
            del game.night_actions[key]
        if blocked_player and blocked_player.role == PlayerRole.ADVOCATE:
            blocked_player.advocate_alibi_current = None
    mafia_logger.info(f"Заблоковані спроби вбивства: {lover_blocked_kill_attempts}")

    if getattr(game, 'judge_mafia_buff', False) and lover_blocked_kill_attempts:
        for blocked_user_id, action_key in lover_blocked_kill_attempts.items():
            blocked_player = get_player_by_id(game, blocked_user_id, indexes)
            if blocked_player and blocked_player.role == PlayerRole.ADVOCATE:
                for player in game.players:
                    if player.is_alive and player.advocate_alibi_current == blocked_player.user_id and not blocked_player.advocate_alibi_used:
                        for kill_action_key in list(game.night_actions.keys()):
                            if kill_action_key.startswith(str(player.user_id) + "_") and "вбивство" in kill_action_key:
                                del game.night_actions[kill_action_key]
                                mafia_logger.info(f"Убивство скасовано через алібі. Коханка заблокувала Адвоката {blocked_player.first_name}, у {player.first_name} було алібі")
        lover_blocked_kill_attempts = {k: v for k, v in lover_blocked_kill_attempts.items() if get_player_by_id(game, k, indexes) and get_player_by_id(game, k, indexes).role != PlayerRole.ADVOCATE}

    killed_players = []
    indirect_admirer_deaths = set()
    lucky_survivors = []
    don_kill = None
    vampire_kill = None
    advocate_kill = None
    journalist_kill = None
    sheriff_kill = None
    maniac_kill = None
    two_faced_kill = None
    mafia_kills = []
    werewolf_became_sergeant = None
    
    mafia_logger.info(f"Ключі нічних дій: {list(game.night_actions.keys())}")
    
    for action_key, target_username in game.night_actions.items():
        if "вбивство" in action_key:
            player_id_str = action_key.split("_")[0]
            try:
                player_id = int(player_id_str)
            except ValueError:
                pass
            target_player = get_player_by_action_target(game, target_username, indexes)
            if target_player and not target_player.is_alive:
                target_player = None
            if target_player:
                if "вбивство_дон" in action_key:
                    don_kill = target_player
                elif "вбивство_вампір" in action_key:
                    if vampire_kill is None:
                        vampire_kill = target_player
                    else:
                        vampire_kill = random.choice([vampire_kill, target_player])
                elif "вбивство_адвокат" in action_key:
                    if advocate_kill is None:
                        advocate_kill = target_player
                    else:
                        advocate_kill = random.choice([advocate_kill, target_player])
                elif "вбивство_журналіст" in action_key:
                    if journalist_kill is None:
                        journalist_kill = target_player
                    else:
                        journalist_kill = random.choice([journalist_kill, target_player])
                elif "вбивство_комісар" in action_key:
                    sheriff_kill = target_player
                elif "вбивство_дволикий" in action_key:
                    two_faced_kill = target_player
                elif "вбивство_маніяк" in action_key:
                    maniac_kill = target_player
                elif "вбивство" in action_key:
                    mafia_kills.append(target_player)
    
    don_players = get_players_by_role(game, PlayerRole.DON, alive_only=True, indexes=indexes)
    don_player = don_players[0] if don_players else None
    
    target_player = None
    actual_killer_role = None
    actual_killer_action_key = None
    kill_resolved = False
    
    mafia_status = get_mafia_status(game, indexes)
    don_alive = mafia_status['don_alive']
    vampire_alive = mafia_status['vampire_alive']
    advocate_alive = mafia_status['advocate_alive']
    journalist_alive = mafia_status['journalist_alive']
    
    def get_senior_mafia_role():
        if don_alive:
            return PlayerRole.DON
        elif vampire_alive:
            return PlayerRole.VAMPIRE
        elif advocate_alive:
            return PlayerRole.ADVOCATE
        elif journalist_alive:
            return PlayerRole.JOURNALIST
        else:
            return PlayerRole.DON
    
    senior_role = get_senior_mafia_role()
    
    def was_blocked_with_kill(role_key):
        for uid, key in lover_blocked_kill_attempts.items():
            if role_key in key:
                return True
        return False
    
    mafia_logger.info(f"Пріоритет убивств. Дон живий ={don_alive}, vampire_alive={vampire_alive}, advocate_alive={advocate_alive}, journalist_alive={journalist_alive}")
    mafia_logger.info(f"Цілі. Вибір дона ={don_kill}, vampire_kill={vampire_kill}, advocate_kill={advocate_kill}, journalist_kill={journalist_kill}")
    mafia_logger.info(f"Заблоковані спроби: {lover_blocked_kill_attempts}")
    
    if not kill_resolved and don_alive and don_player:
        if don_kill:
            target_player = don_kill
            actual_killer_role = PlayerRole.DON
            actual_killer_action_key = f"{don_player.user_id}_вбивство_дон"
            kill_resolved = True
            mafia_logger.info(f"Убивство: Дон → {don_kill.first_name}")
        elif was_blocked_with_kill("вбивство_дон"):
            kill_resolved = True
            mafia_logger.info('Убивство скасовано. Коханка заблокувала дона')
    
    if not kill_resolved and vampire_alive:
        vampire_players = get_players_by_role(game, PlayerRole.VAMPIRE, alive_only=True, indexes=indexes)
        vampire_player = vampire_players[0] if vampire_players else None
        if vampire_kill and vampire_player:
            target_player = vampire_kill
            actual_killer_role = senior_role
            actual_killer_action_key = f"{vampire_player.user_id}_вбивство_вампір"
            kill_resolved = True
            mafia_logger.info(f"Убивство: Вампір → {vampire_kill.first_name}")
        elif was_blocked_with_kill("вбивство_вампір"):
            kill_resolved = True
            mafia_logger.info('Убивство скасовано. Коханка заблокувала вампіра')
    
    if not kill_resolved and advocate_alive:
        advocate_players = get_players_by_role(game, PlayerRole.ADVOCATE, alive_only=True, indexes=indexes)
        advocate_player = advocate_players[0] if advocate_players else None
        if advocate_kill and advocate_player:
            target_player = advocate_kill
            actual_killer_role = senior_role
            actual_killer_action_key = f"{advocate_player.user_id}_вбивство_адвокат"
            kill_resolved = True
        elif was_blocked_with_kill("вбивство_адвокат"):
            kill_resolved = True
            mafia_logger.info('Убивство скасовано. Коханка заблокувала адвоката')
    
    if not kill_resolved and journalist_alive:
        journalist_players = get_players_by_role(game, PlayerRole.JOURNALIST, alive_only=True, indexes=indexes)
        journalist_player = journalist_players[0] if journalist_players else None
        if journalist_kill and journalist_player:
            target_player = journalist_kill
            actual_killer_role = senior_role
            actual_killer_action_key = f"{journalist_player.user_id}_вбивство_журналіст"
            kill_resolved = True
        elif was_blocked_with_kill("вбивство_журналіст"):
            kill_resolved = True
            mafia_logger.info('Убивство скасовано. Коханка заблокувала журналіста')
    
    if not kill_resolved and mafia_kills:
        mafia_has_lover = False
        for mafia_player in get_players_by_role(game, PlayerRole.MAFIA, alive_only=True, indexes=indexes):
            if mafia_player.user_id in game.lover_blocked_players:
                mafia_has_lover = True
                break
        if not mafia_has_lover:
            target_player = random.choice(mafia_kills)
            actual_killer_role = senior_role
            for action_key, target_username in game.night_actions.items():
                action_target = get_player_by_action_target(game, target_username, indexes)
                if "вбивство" in action_key and action_target and action_target.user_id == target_player.user_id and "вбивство_дон" not in action_key and "вбивство_вампір" not in action_key and "вбивство_адвокат" not in action_key and "вбивство_журналіст" not in action_key and "вбивство_комісар" not in action_key:
                    actual_killer_action_key = action_key
                    break
    
    sheriff_target = sheriff_kill
    bum_attackers_map = build_bum_attackers(
        game, indexes, target_player, actual_killer_action_key,
        sheriff_target, maniac_kill, two_faced_kill
    )
    doctor_saved_targets = set()

    def record_doctor_save(target, doctor_protected):
        if doctor_protected and any(
            p.role == PlayerRole.DOCTOR
            and p.last_guarded_player == target.user_id
            and p.user_id not in game.lover_blocked_players
            and f"{p.user_id}_захист" in game.night_actions
            for p in game.players
        ):
            doctor_saved_targets.add(target.user_id)
    admirer_visit_target = None
    admirer_player = None
    for action_key, target_username in game.night_actions.items():
        if "лікування_шанувальниця" in action_key:
            player_id_str = action_key.split("_")[0]
            try:
                admirer_id = int(player_id_str)
                admirer_player = get_player_by_id(game, admirer_id, indexes)
                if admirer_player and admirer_player.role == PlayerRole.ADMIRER and admirer_player.is_alive:
                    admirer_visit_target = get_player_by_action_target(game, target_username, indexes)
                    if admirer_visit_target and not admirer_visit_target.is_alive:
                        admirer_visit_target = None
                    break
            except ValueError:
                pass
    
    player_killer_count = {}
    if target_player:
        if target_player.user_id not in player_killer_count:
            player_killer_count[target_player.user_id] = 0
        player_killer_count[target_player.user_id] += 1
    if sheriff_target:
        if sheriff_target.user_id not in player_killer_count:
            player_killer_count[sheriff_target.user_id] = 0
        player_killer_count[sheriff_target.user_id] += 1
    if maniac_kill:
        if maniac_kill.user_id not in player_killer_count:
            player_killer_count[maniac_kill.user_id] = 0
        player_killer_count[maniac_kill.user_id] += 1
    
    if target_player and target_player.user_id not in general_protected_ids:
        kamikaze_exploded = False
        doctor_players = get_players_by_role(game, PlayerRole.DOCTOR, alive_only=True, indexes=indexes)
        guarded_player = next((p for p in doctor_players if p.last_guarded_player == target_player.user_id and p.user_id not in game.lover_blocked_players), None)
        has_doctor_visit = target_player.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[target_player.user_id]
        doctor_blocked_by_lover = guarded_player is None and any(p.last_guarded_player == target_player.user_id and p.user_id in game.lover_blocked_players for p in doctor_players)
        if doctor_blocked_by_lover:
            has_doctor_visit = False
        has_admirer_visit = target_player.user_id in game.night_visits and PlayerRole.ADMIRER in game.night_visits[target_player.user_id]
        maniac_is_healing = target_player.role == PlayerRole.MANIAC and target_player.maniac_is_healing
        record_doctor_save(target_player, guarded_player or has_doctor_visit)
        if guarded_player or has_doctor_visit or has_admirer_visit or maniac_is_healing:
            if maniac_is_healing:
                target_player.maniac_heal_used = True
            target_player = None
        elif target_player.role in (PlayerRole.SHERIFF, PlayerRole.SERGEANT) and game.judge_vest_grant_night == game.day_number:
            mafia_logger.info(f"Бронежилет захистив {target_player.first_name}")
            try:
                invite_link = await get_group_invite_link(game)
                vest_keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎮 Перейти до групи', url=invite_link)]])
            except Exception:
                vest_keyboard = None
            try:
                await bot.send_message(
                    target_player.user_id,
                    'Вас хотіли вбити, але <b>бронежилет урятував вам життя</b>.',
                    reply_markup=vest_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення про бронежилет: {e}")
            target_player = None
        else:
            if target_player.role == PlayerRole.LUCKY and not target_player.lucky_first_life_used:
                killer_count = player_killer_count.get(target_player.user_id, 0)
                if killer_count == 1:
                    target_player.lucky_first_life_used = True
                    lucky_survivors.append(target_player)
                    target_player = None
            else:
                werewolf_transformed = False
                if target_player.role == PlayerRole.WEREWOLF:
                    if actual_killer_role is None:
                        actual_killer_role = PlayerRole.MAFIA
                    
                    has_maniac_visit = target_player.user_id in game.night_visits and PlayerRole.MANIAC in game.night_visits[target_player.user_id]
                    
                    both_shooting = (sheriff_target and sheriff_target.user_id == target_player.user_id and sheriff_target.is_alive)
                    
                    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
                    
                    if actual_killer_role == PlayerRole.MANIAC:
                        pass
                    elif both_shooting:
                        pass
                    elif has_maniac_visit and actual_killer_role in mafia_roles:
                        pass
                    elif has_maniac_visit and actual_killer_role == PlayerRole.SHERIFF:
                        pass
                    elif actual_killer_role == PlayerRole.SHERIFF:
                        target_player.role = PlayerRole.SERGEANT
                        target_player.is_alive = True
                        werewolf_transformed = True
                        mafia_logger.info(f"Перевертень {target_player.first_name} перетворився на Сержанта")
                        try:
                            await send_role_announcement(
                                game,
                                '🐺 <b>Перевертень перетворився на 👮🏼 Сержанта!</b>',
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося повідомити чату про перетворення Перевертня: {e}")
                        try:
                            await bot.send_message(
                                target_player.user_id,
                                f"🐺 <b>Перевертень змінив роль!</b>\n\n"
                                f"Вас убив Комісар Каттані, і ви стали 👮🏼 <b>Сержантом</b>!\n\n"
                                f"Тепер ви граєте за мирних і допомагаєте комісарові.",
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати повідомлення Перевертневі після зміни ролі {target_player.first_name}: {e}")

                        sheriff_player = next((p for p in game.players if p.role == PlayerRole.SHERIFF and p.is_alive), None)
                        if sheriff_player:
                            await asyncio.sleep(1)
                            try:
                                sheriff_link = f"<b><a href=\"tg://user?id={sheriff_player.user_id}\">{html_escape(sheriff_player.first_name)}</a></b>"
                                await bot.send_message(
                                    target_player.user_id,
                                    f"👮🏼 <b>Запам’ятай своїх союзників!</b>\n\n"
                                    f"{sheriff_link} <b>— Комісар Каттані (ваш союзник)</b>\n\n"
                                    f"Можете спілкуватися з ним уночі в чаті!",
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося повідомити сержантові про комісара: {e}")
                            try:
                                target_link = f"<b><a href=\"tg://user?id={target_player.user_id}\">{html_escape(target_player.first_name)}</a></b>"
                                await bot.send_message(
                                    sheriff_player.user_id,
                                    f"👮🏼 <b>Запам’ятай своїх союзників!</b>\n\n"
                                    f"{target_link} <b>— Сержант (ваш союзник)</b>\n\n"
                                    f"Можете спілкуватися з ним уночі в чаті!",
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося повідомити комісарові про сержанта: {e}")
                    elif actual_killer_role in mafia_roles:
                        target_player.role = PlayerRole.MAFIA
                        target_player.is_alive = True
                        werewolf_transformed = True
                        mafia_logger.info(f"Перевертень {target_player.first_name} перейшов на бік мафії")
                        
                        don_exists = any(p for p in game.players if p.role == PlayerRole.DON and p.is_alive)
                        if not don_exists:
                            target_player.role = PlayerRole.DON
                            mafia_logger.info(f"Перевертень {target_player.first_name} став доном, бо дона не було")
                        try:
                            role_emoji = "🤵🏻" if target_player.role == PlayerRole.DON else "🤵🏼"
                            role_name = "Дон" if target_player.role == PlayerRole.DON else 'Мафія'
                            await send_role_announcement(
                                game,
                                f"🐺 <b>Перевертень перетворився на {role_emoji} {role_name}!</b>",
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося повідомити чату про перетворення Перевертня: {e}")
                        from roles import get_role_description, reveal_advocate_and_mafia
                        try:
                            role_description = get_role_description(target_player.role)
                            await bot.send_message(
                                target_player.user_id,
                                role_description,
                                parse_mode="HTML"
                            )
                            await asyncio.sleep(1)
                            await reveal_advocate_and_mafia(game)
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати інформацію Перевертневі після зміни ролі {target_player.first_name}: {e}")

                    else:
                        target_player.role = PlayerRole.MAFIA
                        target_player.is_alive = True
                        werewolf_transformed = True
                        mafia_logger.info(f"Перевертень {target_player.first_name} перейшов на бік мафії")
                        don_exists = any(p for p in game.players if p.role == PlayerRole.DON and p.is_alive)
                        if not don_exists:
                            target_player.role = PlayerRole.DON
                            mafia_logger.info(f"Перевертень {target_player.first_name} став доном, бо дона не було")
                        try:
                            role_emoji = "🤵🏻" if target_player.role == PlayerRole.DON else "🤵🏼"
                            role_name = "Дон" if target_player.role == PlayerRole.DON else 'Мафія'
                            await send_role_announcement(
                                game,
                                f"🐺 <b>Перевертень перетворився на {role_emoji} {role_name}!</b>",
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося повідомити чату про перетворення Перевертня: {e}")
                        from roles import get_role_description, reveal_advocate_and_mafia
                        try:
                            role_description = get_role_description(target_player.role)
                            await bot.send_message(
                                target_player.user_id,
                                role_description,
                                parse_mode="HTML"
                            )
                            await asyncio.sleep(1)
                            await reveal_advocate_and_mafia(game)
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати інформацію Перевертневі після зміни ролі {target_player.first_name}: {e}")

                            killed_players.append((target_player.user_id, target_player.first_name, target_player.role, actual_killer_role))
                
                if not werewolf_transformed and not kamikaze_exploded:
                    target_player.is_alive = False
                    if target_player.role == PlayerRole.SHERIFF:
                        sergeant = next((p for p in game.players if p.role == PlayerRole.SERGEANT and p.is_alive), None)
                        if sergeant:
                            sergeant.role = PlayerRole.SHERIFF
                            sergeant.became_sheriff = True
                            try:
                                await bot.send_message(
                                    sergeant.user_id,
                                    "👮🏼 <b>Сержант!</b>\n\n"
                                    'Комісар Каттані загинув… Ви стаєте новим Комісаром Каттані!',
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення сержантові {sergeant.first_name}: {e}")
                    if actual_killer_role is None:
                        actual_killer_role = PlayerRole.MAFIA
                    killed_players.append((target_player.user_id, target_player.first_name, target_player.role, actual_killer_role))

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

                    if target_player.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[target_player.user_id]:
                        try:
                            await bot.send_message(
                                target_player.user_id,
                                '💃 <b>Коханка</b> приходила до тебе цієї ночі.',
                                reply_markup=group_keyboard,
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
                    sheriff_checked_target = any(
                        (
                            "перевірка комісара" in action_key
                            and (
                                (action_target := get_player_by_action_target(game, target_username, indexes))
                                and action_target.user_id == target_player.user_id
                            )
                        )
                        for action_key, target_username in game.night_actions.items()
                    )
                    if sheriff_checked_target:
                        try:
                            await bot.send_message(
                                target_player.user_id,
                                'Хтось дуже зацікавився вашою роллю.',
                                reply_markup=group_keyboard,
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")

                    death_message = (
                        '<b>Вас убили :(</b>\n\n'
                        '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>'
                    )
                    try:
                        await bot.send_message(
                            target_player.user_id,
                            death_message,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
    if sheriff_target and sheriff_target.is_alive and sheriff_target.user_id not in general_protected_ids:
        guarded_player = next((p for p in game.players if p.is_alive and p.last_guarded_player == sheriff_target.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
        has_doctor_visit = sheriff_target.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[sheriff_target.user_id]
        doctor_blocked_by_lover_sheriff = guarded_player is None and any(p.is_alive and p.last_guarded_player == sheriff_target.user_id and p.role == PlayerRole.DOCTOR and p.user_id in game.lover_blocked_players for p in game.players)
        if doctor_blocked_by_lover_sheriff:
            has_doctor_visit = False
        has_admirer_visit = sheriff_target.user_id in game.night_visits and PlayerRole.ADMIRER in game.night_visits[sheriff_target.user_id]
        maniac_is_healing = sheriff_target.role == PlayerRole.MANIAC and sheriff_target.maniac_is_healing
        record_doctor_save(sheriff_target, guarded_player or has_doctor_visit)
        if guarded_player or has_doctor_visit or has_admirer_visit or maniac_is_healing:
            if maniac_is_healing:
                sheriff_target.maniac_heal_used = True
            pass
        else:
            already_killed = any(kill_data[0] == sheriff_target.user_id for kill_data in killed_players)
            if not already_killed:
                sheriff_lucky_survived = False
                if sheriff_target.role == PlayerRole.LUCKY and not sheriff_target.lucky_first_life_used:
                    killer_count = player_killer_count.get(sheriff_target.user_id, 0)
                    if killer_count == 1:
                        sheriff_target.lucky_first_life_used = True
                        if sheriff_target not in lucky_survivors:
                            lucky_survivors.append(sheriff_target)
                        sheriff_lucky_survived = True
                
                if not sheriff_lucky_survived:
                    werewolf_transformed = False
                    if sheriff_target.role == PlayerRole.WEREWOLF:
                        has_maniac_visit = sheriff_target.user_id in game.night_visits and PlayerRole.MANIAC in game.night_visits[sheriff_target.user_id]
                        
                        both_shooting = (target_player and target_player.user_id == sheriff_target.user_id and target_player.role == PlayerRole.WEREWOLF)
                        
                        if both_shooting:
                            pass
                        elif has_maniac_visit:
                            pass
                        else:
                            sheriff_target.role = PlayerRole.SERGEANT
                            sheriff_target.is_alive = True
                            werewolf_transformed = True
                            werewolf_became_sergeant = sheriff_target
                            mafia_logger.info(f"Перевертень {sheriff_target.first_name} перетворився на Сержанта")
                            try:
                                await send_role_announcement(
                                    game,
                                    '🐺 <b>Перевертень перетворився на 👮🏼 Сержанта!</b>',
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося повідомити чату про перетворення Перевертня: {e}")
                            try:
                                await bot.send_message(
                                    sheriff_target.user_id,
                                    f"🐺 <b>Перевертень змінив роль!</b>\n\n"
                                    f"Вас убив Комісар Каттані, і ви стали 👮🏼 <b>Сержантом</b>!\n\n"
                                    f"Тепер ви граєте за мирних і допомагаєте комісарові.",
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення Перевертневі після зміни ролі {sheriff_target.first_name}: {e}")

                            sheriff_player = next((p for p in game.players if p.role == PlayerRole.SHERIFF and p.is_alive), None)
                            if sheriff_player:
                                await asyncio.sleep(1)
                                try:
                                    sheriff_link = f"<b><a href=\"tg://user?id={sheriff_player.user_id}\">{html_escape(sheriff_player.first_name)}</a></b>"
                                    await bot.send_message(
                                        sheriff_target.user_id,
                                        f"👮🏼 <b>Запам’ятай своїх союзників!</b>\n\n"
                                        f"{sheriff_link} <b>— Комісар Каттані (ваш союзник)</b>\n\n"
                                        f"Можете спілкуватися з ним уночі в чаті!",
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logging.error(f"Не вдалося повідомити сержантові про комісара: {e}")
                                try:
                                    sergeant_link = f"<b><a href=\"tg://user?id={sheriff_target.user_id}\">{html_escape(sheriff_target.first_name)}</a></b>"
                                    await bot.send_message(
                                        sheriff_player.user_id,
                                        f"👮🏼 <b>Запам’ятай своїх союзників!</b>\n\n"
                                        f"{sergeant_link} <b>— Сержант (ваш союзник)</b>\n\n"
                                        f"Можете спілкуватися з ним уночі в чаті!",
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logging.error(f"Не вдалося повідомити комісарові про сержанта: {e}")
                    
                    if not werewolf_transformed and not sheriff_lucky_survived:
                        sheriff_kamikaze_exploded = False
                        if sheriff_target.role == PlayerRole.KAMIKAZE:
                            sheriff_kamikaze_guarded = next((p for p in game.players if p.is_alive and p.last_guarded_player == sheriff_target.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
                            sheriff_has_lover_visit = sheriff_target.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[sheriff_target.user_id]
                            
                            if not sheriff_kamikaze_guarded and not sheriff_has_lover_visit:
                                sheriff_kamikaze_exploded = True
                                sheriff_target.kamikaze_won = False
                                sheriff_target.kamikaze_killed_role = PlayerRole.SHERIFF
                                sheriff_target.is_alive = False
                                sheriff_player = next((p for p in game.players if p.role == PlayerRole.SHERIFF and p.is_alive), None)
                                if sheriff_player:
                                    sheriff_player.is_alive = False
                                    killed_players.append((sheriff_player.user_id, sheriff_player.first_name, sheriff_player.role, sheriff_target.role))
                                
                                killed_players.append((sheriff_target.user_id, sheriff_target.first_name, sheriff_target.role, PlayerRole.SHERIFF))
                        
                        if not sheriff_kamikaze_exploded:
                            sheriff_target.is_alive = False
                            if sheriff_target.role == PlayerRole.SHERIFF:
                                sergeant = next((p for p in game.players if p.role == PlayerRole.SERGEANT and p.is_alive), None)
                                if sergeant:
                                    sergeant.role = PlayerRole.SHERIFF
                                    sergeant.became_sheriff = True
                                    try:
                                        await bot.send_message(
                                            sergeant.user_id,
                                            "👮🏼 <b>Сержант!</b>\n\n"
                                            'Комісар Каттані загинув… Ви стаєте новим Комісаром Каттані!',
                                            parse_mode="HTML"
                                        )
                                    except Exception as e:
                                        logging.error(f"Не вдалося надіслати повідомлення сержантові {sergeant.first_name}: {e}")
                            killed_players.append((sheriff_target.user_id, sheriff_target.first_name, sheriff_target.role, PlayerRole.SHERIFF))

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

                            if sheriff_target.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[sheriff_target.user_id]:
                                try:
                                    await bot.send_message(
                                        sheriff_target.user_id,
                                        '💃 <b>Коханка</b> приходила до тебе цієї ночі.',
                                        reply_markup=group_keyboard,
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
                            sheriff_checked_target = any(
                                (
                                    "перевірка комісара" in action_key
                                    and (
                                        (action_target := get_player_by_action_target(game, target_username, indexes))
                                        and action_target.user_id == sheriff_target.user_id
                                    )
                                )
                                for action_key, target_username in game.night_actions.items()
                            )
                            if sheriff_checked_target:
                                try:
                                    await bot.send_message(
                                        sheriff_target.user_id,
                                        'Хтось дуже зацікавився вашою роллю.',
                                        reply_markup=group_keyboard,
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")

                            death_message = (
                                '<b>Вас убили :(</b>\n\n'
                                '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>'
                            )
                            try:
                                await bot.send_message(
                                    sheriff_target.user_id,
                                    death_message,
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
    
    if admirer_player and admirer_visit_target:
        admirer_killed = False
        admirer_killer_role = None
        if target_player and target_player.user_id == admirer_player.user_id:
            admirer_killed = True
            admirer_killer_role = actual_killer_role if actual_killer_role else PlayerRole.MAFIA
        elif sheriff_target and sheriff_target.user_id == admirer_player.user_id:
            admirer_killed = True
            admirer_killer_role = PlayerRole.SHERIFF
        else:
            for action_key, target_username in game.night_actions.items():
                action_target = get_player_by_action_target(game, target_username, indexes)
                if "вбивство" in action_key and action_target and action_target.user_id == admirer_player.user_id:
                    admirer_killed = True
                    if "вбивство_дон" in action_key:
                        admirer_killer_role = PlayerRole.DON
                    elif "вбивство_вампір" in action_key:
                        admirer_killer_role = PlayerRole.VAMPIRE
                    elif "вбивство_адвокат" in action_key:
                        admirer_killer_role = PlayerRole.ADVOCATE
                    elif "вбивство_комісар" in action_key:
                        admirer_killer_role = PlayerRole.SHERIFF
                    elif "вбивство_маніяк" in action_key:
                        admirer_killer_role = PlayerRole.MANIAC
                    else:
                        admirer_killer_role = PlayerRole.MAFIA
                    break
        
        if admirer_killed:
            guarded_admirer = next((p for p in game.players if p.is_alive and p.last_guarded_player == admirer_player.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
            has_doctor_visit_admirer = admirer_player.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[admirer_player.user_id]
            doctor_blocked_by_lover_admirer = guarded_admirer is None and any(p.is_alive and p.last_guarded_player == admirer_player.user_id and p.role == PlayerRole.DOCTOR and p.user_id in game.lover_blocked_players for p in game.players)
            if doctor_blocked_by_lover_admirer:
                has_doctor_visit_admirer = False
            admirer_healing_self = admirer_visit_target and admirer_visit_target.user_id == admirer_player.user_id
            if not guarded_admirer and not has_doctor_visit_admirer and not admirer_healing_self:
                already_killed_admirer = any(kill_data[0] == admirer_player.user_id for kill_data in killed_players)
                if not already_killed_admirer:
                    admirer_lucky_survived = False
                    if admirer_player.role == PlayerRole.LUCKY and not admirer_player.lucky_first_life_used:
                        killer_count = player_killer_count.get(admirer_player.user_id, 0)
                        if killer_count == 1:
                            admirer_player.lucky_first_life_used = True
                            if admirer_player not in lucky_survivors:
                                lucky_survivors.append(admirer_player)
                            admirer_lucky_survived = True
                    
                    if not admirer_lucky_survived:
                        admirer_player.is_alive = False
                        if admirer_killer_role is None:
                            admirer_killer_role = PlayerRole.MAFIA
                        killed_players.append((admirer_player.user_id, admirer_player.first_name, admirer_player.role, admirer_killer_role))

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

                        if admirer_player.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[admirer_player.user_id]:
                            try:
                                await bot.send_message(
                                    admirer_player.user_id,
                                    '💃 <b>Коханка</b> приходила до тебе цієї ночі.',
                                    reply_markup=group_keyboard,
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
                        sheriff_checked_target = any(
                            (
                                "перевірка комісара" in action_key
                                and (
                                    (action_target := get_player_by_action_target(game, target_username, indexes))
                                    and action_target.user_id == admirer_player.user_id
                                )
                            )
                            for action_key, target_username in game.night_actions.items()
                        )
                        if sheriff_checked_target:
                            try:
                                await bot.send_message(
                                    admirer_player.user_id,
                                    'Хтось дуже зацікавився вашою роллю.',
                                    reply_markup=group_keyboard,
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")

                        death_message = (
                            '<b>Вас убили :(</b>\n\n'
                            '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>'
                        )
                        try:
                            await bot.send_message(
                                admirer_player.user_id,
                                death_message,
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
                
                if admirer_visit_target.is_alive and admirer_visit_target.user_id not in general_protected_ids and (not admirer_player.is_alive or admirer_player.role != PlayerRole.LUCKY or admirer_player.lucky_first_life_used):
                    guarded_visit_target = next((p for p in game.players if p.is_alive and p.last_guarded_player == admirer_visit_target.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
                    has_doctor_visit_target = admirer_visit_target.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[admirer_visit_target.user_id]
                    doctor_blocked_by_lover_visit = guarded_visit_target is None and any(p.is_alive and p.last_guarded_player == admirer_visit_target.user_id and p.role == PlayerRole.DOCTOR and p.user_id in game.lover_blocked_players for p in game.players)
                    if doctor_blocked_by_lover_visit:
                        has_doctor_visit_target = False
                    
                    if not guarded_visit_target and not has_doctor_visit_target:
                        already_killed_visit = any(kill_data[0] == admirer_visit_target.user_id for kill_data in killed_players)
                        if not already_killed_visit:
                            visit_target_lucky_survived = False
                            if admirer_visit_target.role == PlayerRole.LUCKY and not admirer_visit_target.lucky_first_life_used:
                                if not admirer_player.is_alive:
                                    admirer_visit_target.lucky_first_life_used = True
                                    if admirer_visit_target not in lucky_survivors:
                                        lucky_survivors.append(admirer_visit_target)
                                    visit_target_lucky_survived = True
                                else:
                                    killer_count = player_killer_count.get(admirer_visit_target.user_id, 0)
                                    if killer_count == 1:
                                        admirer_visit_target.lucky_first_life_used = True
                                        if admirer_visit_target not in lucky_survivors:
                                            lucky_survivors.append(admirer_visit_target)
                                        visit_target_lucky_survived = True
                            
                            if not visit_target_lucky_survived:
                                admirer_visit_target.is_alive = False
                                if admirer_killer_role is None:
                                    admirer_killer_role = PlayerRole.MAFIA
                                killed_players.append((admirer_visit_target.user_id, admirer_visit_target.first_name, admirer_visit_target.role, admirer_killer_role))
                                indirect_admirer_deaths.add(admirer_visit_target.user_id)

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

                                if admirer_visit_target.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[admirer_visit_target.user_id]:
                                    try:
                                        await bot.send_message(
                                            admirer_visit_target.user_id,
                                            '💃 <b>Коханка</b> приходила до тебе цієї ночі.',
                                            reply_markup=group_keyboard,
                                            parse_mode="HTML"
                                        )
                                    except Exception as e:
                                        logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
                                sheriff_checked_target = any(
                                    (
                                        "перевірка комісара" in action_key
                                        and (
                                            (action_target := get_player_by_action_target(game, target_username, indexes))
                                            and action_target.user_id == admirer_visit_target.user_id
                                        )
                                    )
                                    for action_key, target_username in game.night_actions.items()
                                )
                                if sheriff_checked_target:
                                    try:
                                        await bot.send_message(
                                            admirer_visit_target.user_id,
                                            'Хтось дуже зацікавився вашою роллю.',
                                            reply_markup=group_keyboard,
                                            parse_mode="HTML"
                                        )
                                    except Exception as e:
                                        logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")

                                death_message = (
                                    '<b>Вас убили :(</b>\n\n'
                                    '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>'
                                )
                                try:
                                    await bot.send_message(
                                        admirer_visit_target.user_id,
                                        death_message,
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
    
    if maniac_kill and maniac_kill.is_alive and maniac_kill.user_id not in general_protected_ids:
        guarded_player = next((p for p in game.players if p.is_alive and p.last_guarded_player == maniac_kill.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
        has_doctor_visit = maniac_kill.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[maniac_kill.user_id]
        doctor_blocked_by_lover_maniac = guarded_player is None and any(p.is_alive and p.last_guarded_player == maniac_kill.user_id and p.role == PlayerRole.DOCTOR and p.user_id in game.lover_blocked_players for p in game.players)
        if doctor_blocked_by_lover_maniac:
            has_doctor_visit = False
        has_admirer_visit = maniac_kill.user_id in game.night_visits and PlayerRole.ADMIRER in game.night_visits[maniac_kill.user_id]
        maniac_is_healing = maniac_kill.role == PlayerRole.MANIAC and maniac_kill.maniac_is_healing
        record_doctor_save(maniac_kill, guarded_player or has_doctor_visit)
        if maniac_is_healing:
            maniac_kill.maniac_heal_used = True
        if not guarded_player and not has_doctor_visit and not has_admirer_visit and not maniac_is_healing:
            already_killed = any(kill_data[0] == maniac_kill.user_id for kill_data in killed_players)
            if not already_killed:
                maniac_lucky_survived = False
                if maniac_kill.role == PlayerRole.LUCKY and not maniac_kill.lucky_first_life_used:
                    killer_count = player_killer_count.get(maniac_kill.user_id, 0)
                    if killer_count == 1:
                        maniac_kill.lucky_first_life_used = True
                        if maniac_kill not in lucky_survivors:
                            lucky_survivors.append(maniac_kill)
                        maniac_lucky_survived = True
                
                if not maniac_lucky_survived:
                    maniac_kamikaze_exploded = False
                    if maniac_kill.role == PlayerRole.KAMIKAZE:
                        maniac_kamikaze_guarded = next((p for p in game.players if p.is_alive and p.last_guarded_player == maniac_kill.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
                        maniac_has_lover_visit = maniac_kill.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[maniac_kill.user_id]
                        
                        if not maniac_kamikaze_guarded and not maniac_has_lover_visit:
                            maniac_kamikaze_exploded = True
                            maniac_kill.kamikaze_won = True
                            maniac_kill.kamikaze_killed_role = PlayerRole.MANIAC
                            maniac_kill.is_alive = False
                            maniac_player = next((p for p in game.players if p.role == PlayerRole.MANIAC and p.is_alive), None)
                            if maniac_player:
                                maniac_player.is_alive = False
                                killed_players.append((maniac_player.user_id, maniac_player.first_name, maniac_player.role, maniac_kill.role))
                            
                            killed_players.append((maniac_kill.user_id, maniac_kill.first_name, maniac_kill.role, PlayerRole.MANIAC))
                    
                    if not maniac_kamikaze_exploded:
                        maniac_kill.is_alive = False
                        if maniac_kill.role == PlayerRole.WEREWOLF:
                            mafia_logger.info(f"Перевертень {maniac_kill.first_name} загинув від руки Маніяка й не змінить роль")
                        if maniac_kill.role == PlayerRole.SHERIFF:
                            sergeant = next((p for p in game.players if p.role == PlayerRole.SERGEANT and p.is_alive), None)
                            if sergeant:
                                sergeant.role = PlayerRole.SHERIFF
                                sergeant.became_sheriff = True
                                try:
                                    await bot.send_message(
                                        sergeant.user_id,
                                        "👮🏼 <b>Сержант!</b>\n\n"
                                        'Комісар Каттані загинув… Ви стаєте новим Комісаром Каттані!',
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    logging.error(f"Не вдалося надіслати повідомлення сержантові {sergeant.first_name}: {e}")
                        killed_players.append((maniac_kill.user_id, maniac_kill.first_name, maniac_kill.role, PlayerRole.MANIAC))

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

                        if maniac_kill.user_id in game.night_visits and PlayerRole.LOVER in game.night_visits[maniac_kill.user_id]:
                            try:
                                await bot.send_message(
                                    maniac_kill.user_id,
                                    '💃 <b>Коханка</b> приходила до тебе цієї ночі.',
                                    reply_markup=group_keyboard,
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")
                        sheriff_checked_target = any(
                            (
                                "перевірка комісара" in action_key
                                and (
                                    (action_target := get_player_by_action_target(game, target_username, indexes))
                                    and action_target.user_id == maniac_kill.user_id
                                )
                            )
                            for action_key, target_username in game.night_actions.items()
                        )
                        if sheriff_checked_target:
                            try:
                                await bot.send_message(
                                    maniac_kill.user_id,
                                    'Хтось дуже зацікавився вашою роллю.',
                                    reply_markup=group_keyboard,
                                    parse_mode="HTML"
                                )
                            except Exception as e:
                                logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")

                        death_message = (
                            '<b>Вас убили :(</b>\n\n'
                            '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>'
                        )
                        try:
                            await bot.send_message(
                                maniac_kill.user_id,
                                death_message,
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати повідомлення загиблому гравцеві: {e}")

    if two_faced_kill and two_faced_kill.is_alive and two_faced_kill.user_id not in general_protected_ids:
        guarded_player = next((p for p in game.players if p.is_alive and p.last_guarded_player == two_faced_kill.user_id and p.role == PlayerRole.DOCTOR and p.user_id not in game.lover_blocked_players), None)
        has_doctor_visit = two_faced_kill.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[two_faced_kill.user_id]
        has_admirer_visit = two_faced_kill.user_id in game.night_visits and PlayerRole.ADMIRER in game.night_visits[two_faced_kill.user_id]
        record_doctor_save(two_faced_kill, guarded_player or has_doctor_visit)
        if not guarded_player and not has_doctor_visit and not has_admirer_visit:
            already_killed = any(kill_data[0] == two_faced_kill.user_id for kill_data in killed_players)
            if not already_killed:
                two_faced_kill.is_alive = False
                killed_players.append((two_faced_kill.user_id, two_faced_kill.first_name, two_faced_kill.role, PlayerRole.TWO_FACED))
                try:
                    await bot.send_message(
                        two_faced_kill.user_id,
                        '<b>Вас убили :(</b>\n\n'
                        '<i>Напишіть тут останнє повідомлення, і воно з’явиться в чаті.</i>',
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logging.error(f"Не вдалося надіслати повідомлення жертві Дволикого: {e}")
    
    if werewolf_became_sergeant:
        sheriff_died = any(p for p in game.players if p.role == PlayerRole.SHERIFF and not p.is_alive)
        if sheriff_died:
            werewolf_became_sergeant.role = PlayerRole.SHERIFF
            werewolf_became_sergeant.became_sheriff = True
            mafia_logger.info(f"Перевертень-сержант {werewolf_became_sergeant.first_name} став комісаром, бо комісар загинув цієї ночі")
            try:
                await send_role_announcement(
                    game,
                    '👮🏼 <b>Сержант став Комісаром Каттані!</b>',
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося повідомити в чаті про те, що сержант став комісаром: {e}")
            try:
                await bot.send_message(
                    werewolf_became_sergeant.user_id,
                    "👮🏼 <b>Сержант!</b>\n\n"
                    'Комісар Каттані загинув цієї ночі… Ви стаєте новим Комісаром Каттані!',
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення Перевертневі-сержанту {werewolf_became_sergeant.first_name}: {e}")
    
    don_alive = any(p for p in game.players if p.role == PlayerRole.DON and p.is_alive)
    if not don_alive:
        mafia_members = [p for p in game.players if p.is_alive and p.role == PlayerRole.MAFIA]
        
        if mafia_members:
            new_don = random.choice(mafia_members)
            
            old_role = new_don.role
            new_don.role = PlayerRole.DON
            mafia_logger.info(f"Мафія {new_don.first_name} (роль до зміни: {old_role}) став доном після смерті попереднього дона")
            
            from roles import reveal_advocate_and_mafia
            try:
                await asyncio.sleep(1)
                await reveal_advocate_and_mafia(game)
            except Exception as e:
                logging.error(f"Не вдалося показати союзників новому донові {new_don.first_name}: {e}")

    for player in game.players:
        if player.role != PlayerRole.TWO_FACED or not player.is_alive or not player.two_faced_search_target:
            continue
        if player.user_id in game.lover_blocked_players:
            player.two_faced_search_target = None
            continue
        target = get_player_by_id(game, player.two_faced_search_target, indexes)
        player.two_faced_search_target = None
        if not target:
            continue
        target_link = f'<a href="tg://user?id={target.user_id}">{html_escape(target.first_name)}</a>'
        target_is_mafia = target.role in [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST] or (target.role == PlayerRole.TWO_FACED and target.two_faced_joined_mafia)
        try:
            invite_link = await get_group_invite_link(game)
            group_keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎮 Перейти до групи', url=invite_link)]])
        except Exception as e:
            logging.error(f"Не вдалося створити клавіатуру для Дволикого: {e}")
            group_keyboard = None
        if target_is_mafia:
            player.two_faced_found_mafia = True
            player.two_faced_joined_mafia = True
            try:
                await bot.send_message(
                    player.user_id,
                    '🕴 <b>Ти приєднався до мафії!</b>',
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення Дволикому {player.first_name}: {e}")
            try:
                from roles import reveal_advocate_and_mafia
                await reveal_advocate_and_mafia(game)
            except Exception as e:
                logging.error(f"Не вдалося показати союзників після приєднання Дволикого: {e}")
        else:
            try:
                await bot.send_message(
                    player.user_id,
                    f"{target_link}, цей гравець не належить до мафії.",
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати результат пошуку Дволикому {player.first_name}: {e}")

    try:
        await bot.send_photo(
            game.chat_id,
            photo=MORNING_PHOTO,
            caption=f"🌝 <b>Ранок: {game.day_number}</b>\nСходить сонце й підсушує на тротуарах пролиту вночі кров…",
            parse_mode="HTML"
        )
    except Exception as e:
        logging.error(f"Не вдалося надіслати ранкове фото: {e}")
        await bot.send_message(game.chat_id, f"🌝 <b>Ранок: {game.day_number}</b>\nСходить сонце й підсушує на тротуарах пролиту вночі кров…", parse_mode="HTML")
    await asyncio.sleep(1)
    
    bum_witnesses = []
    if killed_players:
        death_messages = []
        for kill_data in killed_players:
            if len(kill_data) == 4:
                user_id, player_name, role, killer_role = kill_data
            else:
                user_id, player_name, role = kill_data
                killer_role = None
            player_link = f'<a href="tg://user?id={user_id}">{html_escape(player_name)}</a>'
            role_emoji = get_role_emoji(role)
            role_name_bold = f"<b>{get_role_name(role)}</b>"
            visitors = []
            mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST, PlayerRole.KAMIKAZE]
            
            is_admirer_protected_target = False
            if admirer_player and admirer_visit_target and admirer_visit_target.user_id == user_id and not admirer_player.is_alive:
                is_admirer_protected_target = True
            
            if user_id in game.night_visits:
                for visitor_role in game.night_visits[user_id]:
                    if visitor_role != PlayerRole.DOCTOR and visitor_role != PlayerRole.BUM and visitor_role != PlayerRole.ADVOCATE and visitor_role != PlayerRole.JUDGE:
                        if visitor_role == PlayerRole.LOVER:
                            continue
                        if visitor_role in [PlayerRole.MANIAC, PlayerRole.TWO_FACED]:
                            visitor_blocked_by_lover = False
                            if visitor_role == PlayerRole.MANIAC:
                                maniac_player = next((p for p in game.players if p.role == PlayerRole.MANIAC), None)
                                if maniac_player and maniac_player.user_id in game.lover_blocked_players:
                                    visitor_blocked_by_lover = True
                            elif visitor_role == PlayerRole.TWO_FACED:
                                two_faced_player = next((p for p in game.players if p.role == PlayerRole.TWO_FACED), None)
                                if two_faced_player and two_faced_player.user_id in game.lover_blocked_players:
                                    visitor_blocked_by_lover = True
                            if visitor_blocked_by_lover:
                                continue
                        if killer_role and killer_role in mafia_roles and visitor_role in mafia_roles:
                            if get_mafia_priority(visitor_role) > get_mafia_priority(killer_role):
                                continue
                        visitors.append(visitor_role)
            
            if not is_admirer_protected_target:
                if killer_role and killer_role in mafia_roles:
                    if killer_role != role and killer_role not in visitors:
                        visitors.append(killer_role)
                
                if killer_role == PlayerRole.SHERIFF:
                    if killer_role != role and PlayerRole.SHERIFF not in visitors:
                        visitors.append(PlayerRole.SHERIFF)
            
            if getattr(game, "invis_mode", False):
                death_text = f"Сьогодні жорстоко вбито {player_link}..."
                public_killer = public_killer_role(
                    killer_role, bum_attackers_map.get(user_id, []),
                    user_id in indirect_admirer_deaths,
                )
                if public_killer is not None:
                    death_text += f"\nКажуть, до нього в гості приходив {get_role_emoji(public_killer)} <b>{get_role_name(public_killer)}</b>"
            else:
                death_text = f"Сьогодні жорстоко вбито {role_emoji} {role_name_bold} {player_link}..."
            if visitors and not getattr(game, "invis_mode", False):
                visitor_names = []
                for visitor_role in visitors:
                    visitor_emoji = get_role_emoji(visitor_role)
                    visitor_name = get_role_name(visitor_role)
                    visitor_names.append(f"{visitor_emoji} <b>{visitor_name}</b>")
                if len(visitor_names) == 1:
                    death_text += f"\nКажуть, до нього в гості приходив {visitor_names[0]}"
                else:
                    visitors_str = ", ".join(visitor_names[:-1]) + f" і {visitor_names[-1]}"
                    death_text += f"\nКажуть, до нього в гості приходили {visitors_str}"
            death_messages.append(death_text)
            if game.bum_visit_target == user_id and bum_attackers_map.get(user_id):
                bum = next((p for p in game.players if p.role == PlayerRole.BUM and p.is_alive), None)
                if bum and bum.user_id not in game.lover_blocked_players:
                    bum_witnesses.append((bum.user_id, bum.first_name, user_id, player_name))
        if death_messages:
            final_death_text = "\n\n".join(death_messages)
            await bot.send_message(game.chat_id, final_death_text, parse_mode="HTML")
        for witness_data in bum_witnesses:
            bum_user_id, bum_name, killed_user_id, killed_name = witness_data
            killed_player = next((p for p in game.players if p.user_id == killed_user_id), None)
            killed_link = f'<a href="tg://user?id={killed_user_id}">{html_escape(killed_name)}</a>' if killed_player else html_escape(killed_name)
            attacker_roles_for_bum = bum_attackers_map.get(killed_user_id, [])
            if attacker_roles_for_bum:
                mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
                filtered_killers = []
                senior_killer = None
                for kr, killer_name in attacker_roles_for_bum:
                    if kr in mafia_roles:
                        if senior_killer is None or get_mafia_priority(kr) < get_mafia_priority(senior_killer[0]):
                            senior_killer = (kr, killer_name)
                    else:
                        filtered_killers.append((kr, killer_name))
                if senior_killer:
                    filtered_killers.insert(0, senior_killer)
                killer_parts = []
                for kr, killer_name in filtered_killers:
                    killer_parts.append(f"<b>{html_escape(killer_name)}</b> ({get_role_name(kr)} {get_role_emoji(kr)})")
                if len(killer_parts) == 1:
                    killers_str = killer_parts[0]
                else:
                    killers_str = ", ".join(killer_parts[:-1]) + f" і {killer_parts[-1]}"
                try:
                    invite_link = await get_group_invite_link(game)
                    group_keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎮 Перейти до групи', url=invite_link)]]) if invite_link else None
                except Exception:
                    group_keyboard = None
                try:
                    await bot.send_message(
                        bum_user_id,
                        f"Уночі ти завітав по пляшку до нині покійного {killed_link} і побачив там {killers_str}.",
                        reply_markup=group_keyboard,
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logging.error(f"Не вдалося надіслати повідомлення Безхатькові {bum_name}: {e}")
    if game.bum_visit_target:
        bum = next((p for p in game.players if p.role == PlayerRole.BUM and p.is_alive), None)
        if bum and bum.user_id not in game.lover_blocked_players:
            visited_uid = game.bum_visit_target
            attacker_roles = bum_attackers_map.get(visited_uid, [])
            bum_witnessed_murder = any(w[0] == bum.user_id for w in bum_witnesses)
            if attacker_roles and not bum_witnessed_murder:
                visited_player = next((p for p in game.players if p.user_id == visited_uid), None)
                visited_name = visited_player.first_name if visited_player else str(visited_uid)
                visited_link = f'<a href="tg://user?id={visited_uid}">{html_escape(visited_name)}</a>'
                mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
                filtered_killers = []
                senior_killer = None
                for kr, killer_name in attacker_roles:
                    if kr in mafia_roles:
                        if senior_killer is None or get_mafia_priority(kr) < get_mafia_priority(senior_killer[0]):
                            senior_killer = (kr, killer_name)
                    else:
                        filtered_killers.append((kr, killer_name))
                if senior_killer:
                    filtered_killers.insert(0, senior_killer)
                killer_parts = []
                for kr, killer_name in filtered_killers:
                    killer_parts.append(f"<b>{html_escape(killer_name)}</b> ({get_role_name(kr)} {get_role_emoji(kr)})")
                if len(killer_parts) == 1:
                    killers_str = killer_parts[0]
                else:
                    killers_str = ", ".join(killer_parts[:-1]) + f" і {killer_parts[-1]}"
                try:
                    invite_link = await get_group_invite_link(game)
                    group_keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎮 Перейти до групи', url=invite_link)]]) if invite_link else None
                except Exception:
                    group_keyboard = None
                try:
                    await bot.send_message(
                        bum.user_id,
                        f"Уночі ти завітав по пляшку до {visited_link} і побачив там {killers_str}.",
                        reply_markup=group_keyboard,
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logging.error(f"Не вдалося надіслати повідомлення Безхатькові {bum.first_name}: {e}")
            elif not bum_witnessed_murder:
                visited_player = next((p for p in game.players if p.user_id == visited_uid), None)
                if visited_player:
                    try:
                        if visited_player.is_alive:
                            bum_text = f"Ти випросив пляшку в <b>{html_escape(visited_player.first_name)}</b> і повернувся на вулицю. Нічого підозрілого не сталося."
                        else:
                            bum_text = f"Під час візиту до <b>{html_escape(visited_player.first_name)}</b> ти не побачив нічого підозрілого."
                        await bot.send_message(
                            bum.user_id,
                            bum_text,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати повідомлення Безхатькові {bum.first_name}: {e}")
    if lucky_survivors:
        for lucky_player in lucky_survivors:
            try:
                await send_role_announcement(
                    game,
                    f"💫 Щасливчикові вночі пощастило, і він вижив!",
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати до групи повідомлення про Щасливчика: {e}")
    if not killed_players:
        await bot.send_message(
            game.chat_id,
            '<b>Дивно, цієї ночі всі вижили…</b>',
            parse_mode="HTML"
        )
    await send_morning_messages_to_players(game, killed_players, doctor_saved_targets, bum_attackers_map)
    await asyncio.sleep(2)
    
    judge_player = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side is None), None)
    if judge_player:
        mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
        any_mafia_died = any(p.user_id in [k[0] for k in killed_players] and p.role in mafia_roles for p in game.players)
        
        if any_mafia_died:
            judge_player.judge_side = "mafia"
        else:
            judge_player.judge_side = "civilian"
        
        judge_player.judge_side_auto_chosen = True
        game.judge_vest_grant_night = game.day_number + 1
        side_text = 'мирних' if judge_player.judge_side == "civilian" else 'мафії'
        
        if judge_player.judge_side == "civilian":
            game.judge_vampire_buff = True
            game.judge_alibi_buff = True
        else:
            game.judge_mafia_buff = True
            game.judge_lover_buff = True
        
        try:
            await send_role_announcement(
                game,
                f"🧑‍⚖️ Бот зробив вибір за <b>Молодшого суддю</b>. Суддя грає на боці <b>{side_text}</b>. Підсилення діятимуть уже наступної ночі!",
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати повідомлення про автоматичний вибір сторони судді: {e}")
        
        try:
            await bot.send_message(
                judge_player.user_id,
                f"🧑‍⚖️ Бот зробив вибір за вас. Ви граєте на боці <b>{side_text}</b>.",
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Не вдалося надіслати судді повідомлення про автоматичний вибір {judge_player.first_name}: {e}")
        
        await save_games(active_games)
    
    await send_players_list(game)
    
    judge_player = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    if judge_player:
        from roles import reveal_advocate_and_mafia
        try:
            await reveal_advocate_and_mafia(game)
        except Exception as e:
            logging.error(f"Не вдалося показати союзників уранці: {e}")
    
    active_roles = [
        PlayerRole.SHERIFF, PlayerRole.DOCTOR, PlayerRole.MANIAC,
        PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, 
        PlayerRole.VAMPIRE, PlayerRole.JOURNALIST, PlayerRole.BUM,
        PlayerRole.LOVER, PlayerRole.ADMIRER, PlayerRole.JUDGE
    ]
    
    afk_deaths = []
    for player in game.players:
        if not player.is_alive:
            continue
        if player.role == PlayerRole.SERGEANT and not player.became_sheriff:
            continue
        if player.role not in active_roles:
            continue
        
        player_took_action = False
        for action_key in game.night_actions.keys():
            if action_key.startswith(str(player.user_id) + "_"):
                player_took_action = True
                break
        
        if not player_took_action:
            player.afk_nights += 1
            if player.afk_nights >= 3:
                player.is_alive = False
                afk_deaths.append(player)
                player.afk_nights = 0  
        else:
            player.afk_nights = 0  
    
    if afk_deaths:
        for player in afk_deaths:
            role_emoji = get_role_emoji(player.role)
            role_name = get_role_name(player.role)
            player_link = f'<a href="tg://user?id={player.user_id}"><b>{html_escape(player.first_name)}</b></a>'
            if getattr(game, "invis_mode", False):
                afk_message = f"{player_link} пообіцяв більше не спати під час гри, але загинув."
            else:
                afk_message = f"{role_emoji} <b>{role_name}</b> {player_link} пообіцяв більше не спати під час гри, але загинув."
            try:
                await bot.send_message(
                    game.chat_id,
                    afk_message,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення про вибуття через неактивність гравцеві {player.first_name}: {e}")
        await save_games(active_games)
    
    from day_phase import check_game_end_condition, end_game, start_day_phase
    if check_game_end_condition(game):
        await end_game(game)
        return
    await asyncio.sleep(2)
    await start_day_phase(game)

async def send_morning_messages_to_players(game: Game, killed_players: List, doctor_saved_targets, attackers_by_target):
    indexes = build_player_indexes(game)
    killed_user_ids = set()
    for kill_data in killed_players:
        if len(kill_data) >= 1:
            killed_user_ids.add(kill_data[0])
    killer_by_target = {}
    saved_by_admirer = set()
    admirer_heal_targets = set()
    def get_killer_role_from_action(action_key: str, killer) -> PlayerRole:
        if "вбивство_дон" in action_key:
            return PlayerRole.DON
        if "вбивство_вампір" in action_key:
            return PlayerRole.VAMPIRE
        if "вбивство_адвокат" in action_key:
            return PlayerRole.ADVOCATE
        if "вбивство_журналіст" in action_key:
            return PlayerRole.JOURNALIST
        if "вбивство_комісар" in action_key:
            return PlayerRole.SHERIFF
        if "вбивство_маніяк" in action_key:
            return PlayerRole.MANIAC
        if "вбивство_дволикий" in action_key:
            return PlayerRole.TWO_FACED
        return killer.role

    for action_key, target_username in game.night_actions.items():
        if "лікування_шанувальниця" in action_key:
            target = get_player_by_action_target(game, target_username, indexes)
            if target:
                admirer_heal_targets.add(target.user_id)
    for action_key, target_username in game.night_actions.items():
        if "вбивство" in action_key:
            target = get_player_by_action_target(game, target_username, indexes)
            if target:
                try:
                    killer_id = int(action_key.split("_")[0])
                    killer = next((p for p in game.players if p.user_id == killer_id), None)
                    if killer:
                        killer_role = get_killer_role_from_action(action_key, killer)
                        if target.user_id not in killer_by_target:
                            killer_by_target[target.user_id] = []
                        if killer_role not in killer_by_target[target.user_id]:
                            killer_by_target[target.user_id].append(killer_role)
                        if target.user_id not in killed_user_ids:
                            adm_blocked = False
                            if target.user_id in admirer_heal_targets:
                                for adm in game.players:
                                    if adm.role == PlayerRole.ADMIRER and adm.admirer_last_healed == target.user_id:
                                        if adm.user_id in game.lover_blocked_players:
                                            adm_blocked = True
                                        break
                                if not adm_blocked:
                                    saved_by_admirer.add(target.user_id)
                except ValueError:
                    pass
    for player in game.players:
        if not player.is_alive:
            continue
        if player.user_id not in game.night_visits:
            continue
        visitors = game.night_visits[player.user_id]
        messages_to_send = []
        has_doctor = PlayerRole.DOCTOR in visitors
        was_saved_by_doctor = player.user_id in doctor_saved_targets
        has_admirer = PlayerRole.ADMIRER in visitors
        was_saved_by_admirer = player.user_id in saved_by_admirer
        has_lover = PlayerRole.LOVER in visitors
        has_vampire = PlayerRole.VAMPIRE in visitors
        doctor_only_protected_from_lover = False
        
        admirer_was_killed_and_tried_to_take_player = False
        if has_doctor and has_admirer:
            for action_key, target_username in game.night_actions.items():
                if "лікування_шанувальниця" in action_key:
                    action_target = get_player_by_action_target(game, target_username, indexes)
                    if action_target and action_target.user_id == player.user_id:
                        player_id_str = action_key.split("_")[0]
                        try:
                            admirer_id = int(player_id_str)
                            admirer = next((p for p in game.players if p.user_id == admirer_id and p.role == PlayerRole.ADMIRER), None)
                            if admirer and not admirer.is_alive:
                                admirer_was_killed_and_tried_to_take_player = True
                                break
                        except ValueError:
                            pass
        
        if admirer_was_killed_and_tried_to_take_player:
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
            try:
                await bot.send_message(
                    player.user_id,
                    '👨🏼\u200d⚕️️ <b>Лікар</b> не дав 💘 <b>Шанувальниці</b> забрати тебе із собою.',
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення гравцеві {player.first_name}: {e}")
            visitors = [v for v in visitors if v != PlayerRole.ADMIRER]
            if not was_saved_by_doctor:
                doctor_only_protected_from_lover = True
        
        if has_doctor and has_lover:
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
            try:
                await bot.send_message(
                    player.user_id,
                    '💃 <b>Коханка</b> хотіла змусити тебе замовкнути, але побачила в тебе <b>👨🏼\u200d⚕️️ Лікаря</b> й пішла!',
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення гравцеві {player.first_name}: {e}")
            visitors = [v for v in visitors if v != PlayerRole.LOVER]
            if not was_saved_by_doctor:
                doctor_only_protected_from_lover = True
        doctor_blocked_by_lover = False
        admirer_blocked_by_lover = False
        
        if has_doctor:
            for doc in game.players:
                if doc.is_alive and doc.role == PlayerRole.DOCTOR and doc.last_guarded_player == player.user_id:
                    if doc.user_id in game.lover_blocked_players:
                        doctor_blocked_by_lover = True
                    break
        
        if has_admirer:
            for adm in game.players:
                if adm.role == PlayerRole.ADMIRER and adm.admirer_last_healed == player.user_id:
                    if adm.user_id in game.lover_blocked_players:
                        admirer_blocked_by_lover = True
                    break
        
        for visitor_role in visitors:
            if visitor_role == PlayerRole.SHERIFF:
                sheriff_player = next((p for p in game.players if p.role == PlayerRole.SHERIFF and p.is_alive), None)
                if sheriff_player:
                    sheriff_blocked = sheriff_player.user_id in game.lover_blocked_players
                    has_doctor_protection_sheriff = sheriff_player.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[sheriff_player.user_id] and PlayerRole.LOVER in game.night_visits[sheriff_player.user_id]
                    has_admirer_protection_sheriff = sheriff_player.user_id in game.night_visits and PlayerRole.ADMIRER in game.night_visits[sheriff_player.user_id] and PlayerRole.LOVER in game.night_visits[sheriff_player.user_id]
                    if not sheriff_blocked or has_doctor_protection_sheriff or has_admirer_protection_sheriff:
                        sheriff_shot_this_player = False
                        for action_key, target_username in game.night_actions.items():
                            if "вбивство_комісар" not in action_key:
                                continue
                            target_player_obj = get_player_by_action_target(game, target_username, indexes)
                            if target_player_obj and target_player_obj.user_id == player.user_id:
                                sheriff_shot_this_player = True
                                break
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
                        try:
                            if sheriff_shot_this_player:
                                continue
                            await bot.send_message(
                                player.user_id,
                                'Хтось дуже зацікавився вашою роллю.',
                                reply_markup=group_keyboard,
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати повідомлення гравцеві {player.first_name}: {e}")
                        continue
            elif visitor_role == PlayerRole.DOCTOR:
                if not doctor_blocked_by_lover:
                    if was_saved_by_doctor:
                        if attackers_by_target.get(player.user_id):
                            killer_roles = [role for role, _ in attackers_by_target[player.user_id]]
                            killers_text = ", ".join(
                                f"{get_role_emoji(killer_role)} <b>{get_role_name(killer_role)}</b>"
                                for killer_role in killer_roles
                            )
                            messages_to_send.append(f"<b>👨🏼‍⚕️️ Лікар</b> вилікував тебе. Твої гості: {killers_text}!")
                        else:
                            messages_to_send.append('<b>👨🏼\u200d⚕️️ Лікар</b> вилікував тебе.')
                    elif not doctor_only_protected_from_lover:
                        messages_to_send.append('<b>👨🏼\u200d⚕️️ Лікар</b> приходив до тебе сьогодні.')
            elif visitor_role == PlayerRole.ADMIRER:
                if not admirer_blocked_by_lover:
                    if was_saved_by_admirer:
                        messages_to_send.append('<b>💘 Шанувальниця</b> врятувала тебе від смерті.')
                    else:
                        messages_to_send.append('<b>💘 Шанувальниця</b> приходила до тебе сьогодні.')
            elif visitor_role == PlayerRole.DON:
                if player.user_id in killed_user_ids and player.user_id in killer_by_target:
                    if PlayerRole.DON in killer_by_target[player.user_id]:
                        messages_to_send.append('Вас убили.')
            elif visitor_role == PlayerRole.LOVER:
                if not (player.role == PlayerRole.MANIAC and player.maniac_is_healing):
                    messages_to_send.append('💃 <b>Коханка</b> прийшла до тебе в гості.')
        if player.role == PlayerRole.MANIAC and player.maniac_is_healing:
            visitor_role_names = []
            if player.user_id in game.night_visits:
                for vr in game.night_visits[player.user_id]:
                    if vr != PlayerRole.BUM and vr != PlayerRole.MANIAC:
                        visitor_role_names.append(f"{get_role_emoji(vr)} {get_role_name(vr)}")
            if visitor_role_names:
                guests_str = ", ".join(visitor_role_names)
                messages_to_send.append(f"Ви вилікували себе! Ваші гості: {guests_str}!")
            else:
                messages_to_send.append('Ви лікували себе!')
        if messages_to_send:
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
            try:
                await bot.send_message(
                    player.user_id,
                    "\n".join(messages_to_send),
                    reply_markup=group_keyboard,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення гравцеві {player.first_name}: {e}")
    if game.sheriff_check_result:
        sheriff_user_id = game.sheriff_check_result["sheriff_user_id"]
        target_user_id = game.sheriff_check_result["target_user_id"]
        target_role = game.sheriff_check_result["target_role"]
        sheriff = next((p for p in game.players if p.user_id == sheriff_user_id), None)
        target_player = next((p for p in game.players if p.user_id == target_user_id), None)
        if sheriff and target_player:
            sheriff_blocked = sheriff_user_id in game.lover_blocked_players
            has_doctor_protection_sheriff = sheriff.user_id in game.night_visits and PlayerRole.DOCTOR in game.night_visits[sheriff.user_id] and PlayerRole.LOVER in game.night_visits[sheriff.user_id]
            has_admirer_protection_sheriff = sheriff.user_id in game.night_visits and PlayerRole.ADMIRER in game.night_visits[sheriff.user_id] and PlayerRole.LOVER in game.night_visits[sheriff.user_id]
            check_happened = not (sheriff_blocked and not has_doctor_protection_sheriff and not has_admirer_protection_sheriff)
            if check_happened:
                target_emoji = get_role_emoji(target_role)
                target_role_name = get_role_name(target_role)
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

                try:
                    await bot.send_message(
                        sheriff.user_id,
                        f"<i>{html_escape(target_player.first_name)}</i> - {target_emoji} <b>{target_role_name}</b>",
                        reply_markup=group_keyboard,
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logging.error(f"Не вдалося надіслати комісарові результат перевірки {sheriff.first_name}: {e}")

                information_recipients = [p for p in game.players if p.is_alive and ((p.role == PlayerRole.SERGEANT and not p.became_sheriff) or p.role == PlayerRole.GENERAL)]
                for information_recipient in information_recipients:
                    try:
                        await bot.send_message(
                            information_recipient.user_id,
                            f"👮🏼 <b>Інформація від Комісара Каттані:</b>\n\n"
                            f"<b>{html_escape(target_player.first_name)}</b> - {target_emoji} {target_role_name}",
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати результат перевірки учасникові команди комісара {information_recipient.first_name}: {e}")

                if target_player.is_alive:
                    try:
                        await bot.send_message(
                            target_player.user_id,
                            'Хтось дуже зацікавився вашою роллю.',
                            reply_markup=group_keyboard,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати гравцеві повідомлення про перевірку {target_player.first_name}: {e}")

    for doctor in game.players:
        if doctor.role == PlayerRole.DOCTOR and doctor.is_alive and doctor.last_guarded_player:
            guarded_player = next((p for p in game.players if p.user_id == doctor.last_guarded_player), None)
            if (
                guarded_player
                and guarded_player.is_alive
                and guarded_player.user_id in doctor_saved_targets
                and PlayerRole.DOCTOR in game.night_visits.get(guarded_player.user_id, [])
                and doctor.user_id not in game.lover_blocked_players
            ):
                guarded_link = f'<a href="tg://user?id={guarded_player.user_id}">{html_escape(guarded_player.first_name)}</a>'
                visitor_roles = [
                    role
                    for role, _ in attackers_by_target.get(guarded_player.user_id, [])
                ]
                if visitor_roles:
                    visitors_text = ", ".join(
                        f"{get_role_emoji(role)} <b>{get_role_name(role)}</b>"
                        for role in visitor_roles
                    )
                    guests_text = f" Його гості: {visitors_text}!"
                else:
                    guests_text = ""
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
                try:
                    await bot.send_message(
                        doctor.user_id,
                        f"Ви вилікували {guarded_link}!{guests_text}",
                        reply_markup=group_keyboard,
                        parse_mode="HTML"
                    )
                except Exception as e:
                    logging.error(f"Не вдалося надіслати повідомлення лікареві {doctor.first_name}: {e}")

async def send_classic_night_actions(player: Player, game: Game) -> bool:
    try:
        if player.role == PlayerRole.MAFIA:
            return await send_kill_action_menu(player, game, '🔫 Убити')
        elif player.role == PlayerRole.DON:
            return await send_mafia_action_choice_menu(player, game)
        elif player.role == PlayerRole.ADVOCATE:
            return await send_mafia_action_choice_menu(player, game)
        elif player.role == PlayerRole.SHERIFF:
            return await send_sheriff_action_choice_menu(player, game)
        elif player.role == PlayerRole.SERGEANT and player.became_sheriff:
            return await send_sheriff_action_choice_menu(player, game)
        elif player.role == PlayerRole.DOCTOR:
            return await send_doctor_action_menu(player, game)
        elif player.role == PlayerRole.MANIAC:
            return await send_maniac_action_menu(player, game)
        elif player.role == PlayerRole.JUDGE:
            return await send_judge_side_choice_menu(player, game)
        elif player.role == PlayerRole.LOVER:
            return await send_lover_action_menu(player, game)
        elif player.role == PlayerRole.VAMPIRE:
            return await send_mafia_action_choice_menu(player, game)
        elif player.role == PlayerRole.BUM:
            return await send_bum_action_menu(player, game)
        elif player.role == PlayerRole.JOURNALIST:
            return await send_journalist_action_menu(player, game)
        elif player.role == PlayerRole.TWO_FACED:
            return await send_two_faced_action_menu(player, game)
        elif player.role == PlayerRole.ADMIRER:
            return await send_admirer_action_menu(player, game)
        elif player.role == PlayerRole.SERGEANT:
            return False
        elif player.role == PlayerRole.LUCKY:
            return False
        elif player.role == PlayerRole.WEREWOLF:
            return False
        return False
    except Exception as e:
        logging.error(f"Не вдалося надіслати нічну дію гравцеві {player.first_name}: {e}")
        return False

async def send_kill_action_menu(player: Player, game: Game, action_text: str) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
    if player.role == PlayerRole.SHERIFF or (player.role == PlayerRole.SERGEANT and player.became_sheriff):
        targets = [p for p in targets if p.role != PlayerRole.SERGEANT]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}", 
            callback_data=f"kill_{target.user_id}_{game.chat_id}"
        )])
    if player.role == PlayerRole.SHERIFF or (player.role == PlayerRole.SERGEANT and player.became_sheriff):
        keyboard_buttons.append([InlineKeyboardButton(
            text='⬅️ Назад',
            callback_data=f"sheriff_back_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    
    if player.role == PlayerRole.SHERIFF or (player.role == PlayerRole.SERGEANT and player.became_sheriff):
        message_text = 'Кого ви вважаєте підозрілим?'
        full_message = message_text
    elif player.role == PlayerRole.MANIAC:
        message_text = 'Кого ви хочете вбити?'
        full_message = message_text
    elif player.role in mafia_roles:
        mafia_allies = [p for p in game.players if p.is_alive and p.role in mafia_roles]
        allies_list = []
        for ally in mafia_allies:
            role_emoji = get_role_emoji(ally.role)
            role_name = get_role_name(ally.role)
            allies_list.append(f"{html_escape(ally.first_name)} - {role_emoji} {role_name}")
        allies_text = "\n".join(allies_list)
        message_text = f"{allies_text}\n\nМафія голосує за наступну жертву:"
        full_message = message_text
    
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
        message = await bot.send_message(
            player.user_id,
            full_message,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню вибору жертви {player.first_name}: {e}")
        return False

async def send_two_faced_action_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id]
    if player.two_faced_joined_mafia:
        targets = [p for p in targets if not is_mafia_ally(player, p)]
        callback_prefix = "two_faced_kill"
        message_text = '🕴 <b>Дволикий</b>, оберіть окрему жертву:'
    else:
        callback_prefix = "two_faced_search"
        message_text = '🕴 <b>Дволикий</b>, кого ви перевірите на зв’язок із мафією?'
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"{callback_prefix}_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    try:
        message = await bot.send_message(
            player.user_id,
            message_text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати меню Дволикому {player.first_name}: {e}")
        return False

async def send_sheriff_action_choice_menu(player: Player, game: Game) -> bool:
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text='Перевірити гравця',
                callback_data=f"sheriff_check_{game.chat_id}"
            )
        ],
        [
            InlineKeyboardButton(
                text='Убити гравця',
                callback_data=f"sheriff_kill_{game.chat_id}"
            )
        ]
    ])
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
        message = await bot.send_message(
            player.user_id,
            '🕵🏼 <b>Комісаре Каттані</b>, що ви хочете зробити цієї ночі?',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати комісарові меню вибору дії {player.first_name}: {e}")
        return False

async def send_check_action_menu(player: Player, game: Game, action_text: str) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id]
    if player.role == PlayerRole.SHERIFF or (player.role == PlayerRole.SERGEANT and player.became_sheriff):
        targets = [p for p in targets if p.role != PlayerRole.SERGEANT]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}", 
            callback_data=f"check_{target.user_id}_{game.chat_id}"
        )])
    keyboard_buttons.append([InlineKeyboardButton(
        text='⬅️ Назад',
        callback_data=f"sheriff_back_{game.chat_id}"
    )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    messages = [
        f"🕵🏼 <b>Комісаре Каттані</b>, кого ви перевірите цієї ночі?"
    ]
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
        message = await bot.send_message(
            player.user_id,
            f"{random.choice(messages)}\n\n{action_text}:",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню перевірки {player.first_name}: {e}")
        return False

async def send_doctor_action_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        if target.user_id == player.doctor_last_healed:
            continue
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}", 
            callback_data=f"guard_{target.user_id}_{game.chat_id}"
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
        message = await bot.send_message(
            player.user_id,
            '👨🏼\u200d⚕️️ <b>Лікарю</b>, кого будете лікувати цієї ночі?',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню лікування {player.first_name}: {e}")
        return False

async def send_advocate_action_menu(player: Player, game: Game) -> bool:
    available_for_alibi = advocate_alibi_targets(player, game)
    if not available_for_alibi:
        return await send_advocate_kill_menu(player, game)
    keyboard_buttons = []
    for target in available_for_alibi:
        button_text = f"{target.first_name}"
        if is_mafia_ally(player, target):
            ally_emoji = get_role_emoji(target.role)
            button_text = f"{ally_emoji} {target.first_name}"
        keyboard_buttons.append([InlineKeyboardButton(
            text=button_text, 
            callback_data=f"alibi_{target.user_id}_{game.chat_id}"
        )])
    keyboard_buttons.append([InlineKeyboardButton(
        text='🚷 Не давати алібі',
        callback_data=f"alibi_skip_{game.chat_id}"
    )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    messages = [
        f"👨🏼‍💼 Адвокате, кому ви хочете дати алібі цієї ночі?"
    ]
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
        message = await bot.send_message(
            player.user_id,
            f"{random.choice(messages)}\n\nДати алібі:",
            reply_markup=keyboard
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню адвоката {player.first_name}: {e}")
        return False

async def send_judge_side_choice_menu(player: Player, game: Game) -> bool:
    if player.judge_side is not None:
        return False
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='👥 За мирних', callback_data=f"judge_side_civilian_{game.chat_id}")],
        [InlineKeyboardButton(text='🤵 За мафію', callback_data=f"judge_side_mafia_{game.chat_id}")]
    ])
    try:
        message = await bot.send_message(
            player.user_id,
            '🧑\u200d⚖️ <b>Молодший суддя</b>\n\nОберіть, за кого гратимете в цій партії:\n\n'
            '<b>👥 За мирних</b> — мафія отримає підсилення. Вампір кусає щоночі. Алібі адвоката захищає від Коханки та страти. Під час перевірки комісар бачить гравця з алібі як мирного.\n'
            '<b>🤵 За мафію</b> — мирні отримають підсилення. Комісар скасовує алібі під час перевірки й отримує бронежилет на одну ніч. Коханка блокує ціль, навіть якщо та має алібі.',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати судді меню вибору сторони {player.first_name}: {e}")
        return False

async def send_lover_action_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and p.user_id != player.lover_last_visited]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"lover_{target.user_id}_{game.chat_id}"
        )])
    keyboard_buttons.append([InlineKeyboardButton(
        text='🚫 Пропустити',
        callback_data=f"lover_skip_{game.chat_id}"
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
        message = await bot.send_message(
            player.user_id,
            '💃 <b>Коханко</b>, до кого ви хочете завітати цієї ночі?',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню Коханки {player.first_name}: {e}")
        return False

async def send_don_action_menu(player: Player, game: Game) -> bool:
    if not is_commissar_alive(game):
        return await send_don_kill_menu(player, game)
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id]
    targets = [p for p in targets if not is_mafia_ally(player, p)]
    if not targets:
        return await send_don_kill_menu(player, game)
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"don_check_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    try:
        message = await bot.send_message(
            player.user_id,
            '🤵🏻 <b>Доне</b>, кого хочете перевірити, щоб знайти Комісара Каттані?',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню перевірки дона {player.first_name}: {e}")
        return False

async def send_don_kill_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"kill_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    mafia_allies = [p for p in game.players if p.is_alive and p.role in mafia_roles]
    judge_ally = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    if judge_ally:
        mafia_allies.append(judge_ally)
    allies_list = []
    for ally in mafia_allies:
        role_emoji = get_role_emoji(ally.role)
        role_name = get_role_name(ally.role)
        allies_list.append(f"{html_escape(ally.first_name)} - {role_emoji} {role_name}")
    allies_text = "\n".join(allies_list)
    message_text = f"{allies_text}\n\nМафія голосує за наступну жертву:"
    
    try:
        message = await bot.send_message(
            player.user_id,
            message_text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати донові меню вибору жертви {player.first_name}: {e}")
        return False

async def send_vampire_action_menu(player: Player, game: Game) -> bool:
    if not vampire_can_bite_tonight(game):
        return await send_vampire_kill_menu(player, game)
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id]
    targets = [p for p in targets if not is_mafia_ally(player, p)]
    if not targets:
        return await send_vampire_kill_menu(player, game)
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"vampire_bite_{target.user_id}_{game.chat_id}"
        )])
    keyboard_buttons.append([InlineKeyboardButton(
        text='🚫 Пропустити укус',
        callback_data=f"vampire_bite_skip_{game.chat_id}"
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
        message = await bot.send_message(
            player.user_id,
            '🧛 <b>Вампіре</b>, кого ви хочете вкусити цієї ночі?',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню вампіра {player.first_name}: {e}")
        return False

async def send_vampire_kill_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f" {target.first_name}",
            callback_data=f"kill_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    mafia_allies = [p for p in game.players if p.is_alive and p.role in mafia_roles]
    judge_ally = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    if judge_ally:
        mafia_allies.append(judge_ally)
    allies_list = []
    for ally in mafia_allies:
        role_emoji = get_role_emoji(ally.role)
        role_name = get_role_name(ally.role)
        allies_list.append(f"{html_escape(ally.first_name)} - {role_emoji} {role_name}")
    allies_text = "\n".join(allies_list)
    message_text = f"{allies_text}\n\nМафія голосує за наступну жертву:"
    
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
        message = await bot.send_message(
            player.user_id,
            message_text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати вампірові меню вибору жертви {player.first_name}: {e}")
        return False

async def send_maniac_action_menu(player: Player, game: Game) -> bool:
    buttons = [
        [
            InlineKeyboardButton(
                text='Убити гравця',
                callback_data=f"maniac_kill_{game.chat_id}"
            )
        ]
    ]
    if not player.maniac_heal_used:
        buttons.append([
            InlineKeyboardButton(
                text='Скористатися бинтами',
                callback_data=f"maniac_heal_{game.chat_id}"
            )
        ])
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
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
        message = await bot.send_message(
            player.user_id,
            '🔪 <b>Маніяку</b>, що ви хочете зробити цієї ночі?\n\n'
            'Ви можете вбити гравця або вилікувати себе.',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню Маніяка {player.first_name}: {e}")
        return False

async def send_bum_action_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id]
    if getattr(game, 'bum_can_visit_self', False):
        targets = [p for p in game.players if p.is_alive]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"bum_{target.user_id}_{game.chat_id}"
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
        message = await bot.send_message(
            player.user_id,
            '🧙🏻 <b>Безхатьку</b>, до кого ви хочете завітати по пляшку цієї ночі?',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню Безхатька {player.first_name}: {e}")
        return False

async def send_admirer_action_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive]
    if not targets:
        return False
    keyboard_buttons = []
    available_targets = []
    for target in targets:
        if target.user_id != player.admirer_last_healed:
            available_targets.append(target)
            keyboard_buttons.append([InlineKeyboardButton(
                text=f"{target.first_name}",
                callback_data=f"admirer_heal_{target.user_id}_{game.chat_id}"
            )])
    if not keyboard_buttons:
        for target in targets:
            keyboard_buttons.append([InlineKeyboardButton(
                text=f"{target.first_name}",
                callback_data=f"admirer_heal_{target.user_id}_{game.chat_id}"
            )])
    keyboard_buttons.append([InlineKeyboardButton(
        text='🚫 Пропустити',
        callback_data=f"admirer_skip_{game.chat_id}"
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
        message = await bot.send_message(
            player.user_id,
            '💘 <b>Шанувальнице</b>, кого ви хочете врятувати цієї ночі?\n\n'
            'Ви відвідуєте гравця й рятуєте його від смерті. Якщо вас уб’ють під час візиту, загинете обоє.',
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню Шанувальниці {player.first_name}: {e}")
        return False

async def send_advocate_kill_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}", 
            callback_data=f"kill_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    mafia_allies = [p for p in game.players if p.is_alive and p.role in mafia_roles]
    judge_ally = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    if judge_ally:
        mafia_allies.append(judge_ally)
    allies_list = []
    for ally in mafia_allies:
        role_emoji = get_role_emoji(ally.role)
        role_name = get_role_name(ally.role)
        allies_list.append(f"{html_escape(ally.first_name)} - {role_emoji} {role_name}")
    allies_text = "\n".join(allies_list)
    message_text = f"{allies_text}\n\nМафія голосує за наступну жертву:"
    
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
        message = await bot.send_message(
            player.user_id,
            message_text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати адвокатові меню вибору жертви {player.first_name}: {e}")
        return False

async def send_journalist_action_menu(player: Player, game: Game) -> bool:
    has_interview_targets = any(p for p in game.players if p.is_alive and p.role in (PlayerRole.DOCTOR, PlayerRole.LOVER))
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
    if not targets or not has_interview_targets:
        game.night_actions[f"{player.user_id}_інтерв’ю_журналіст"] = "skip"
        await save_games(active_games)
        return await send_journalist_kill_menu(player, game)
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"interview_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    mafia_allies = [p for p in game.players if p.is_alive and p.role in mafia_roles]
    judge_ally = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    if judge_ally:
        mafia_allies.append(judge_ally)
    allies_list = []
    for ally in mafia_allies:
        role_emoji = get_role_emoji(ally.role)
        role_name = get_role_name(ally.role)
        allies_list.append(f"{html_escape(ally.first_name)} - {role_emoji} {role_name}")
    allies_text = "\n".join(allies_list)
    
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
        message = await bot.send_message(
            player.user_id,
            f"{allies_text}\n\n👩‍💻 <b>Журналісте</b>, у кого ви хочете взяти інтерв’ю цієї ночі?",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати гравцеві меню журналіста {player.first_name}: {e}")
        return False

async def send_journalist_kill_menu(player: Player, game: Game) -> bool:
    targets = [p for p in game.players if p.is_alive and p.user_id != player.user_id and not is_mafia_ally(player, p)]
    if not targets:
        return False
    keyboard_buttons = []
    for target in targets:
        keyboard_buttons.append([InlineKeyboardButton(
            text=f"{target.first_name}",
            callback_data=f"kill_{target.user_id}_{game.chat_id}"
        )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_buttons)
    
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    mafia_allies = [p for p in game.players if p.is_alive and p.role in mafia_roles]
    judge_ally = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    if judge_ally:
        mafia_allies.append(judge_ally)
    allies_list = []
    for ally in mafia_allies:
        role_emoji = get_role_emoji(ally.role)
        role_name = get_role_name(ally.role)
        allies_list.append(f"{html_escape(ally.first_name)} - {role_emoji} {role_name}")
    allies_text = "\n".join(allies_list)
    message_text = f"{allies_text}\n\nМафія голосує за наступну жертву:"
    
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
        message = await bot.send_message(
            player.user_id,
            message_text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        player.action_message_id = message.message_id
        await save_games(active_games)
        return True
    except Exception as e:
        logging.error(f"Не вдалося надіслати журналістові меню вибору жертви {player.first_name}: {e}")
        return False

async def start_night_phase(game: Game):
    game.day_number += 1
    game.night_actions = {}
    game.votes = {}
    game.night_kills = []
    game.candidate_for_execution = None
    game.current_phase = "night"
    game.night_visits = {}
    game.sheriff_check_target = None
    game.sheriff_check_result = None
    game.lover_blocked_players = []
    vampire_bit_last_night = game.vampire_bite_target is not None
    game.vampire_last_bite_target = game.vampire_bite_target
    game.vampire_bite_target = None
    game.vampire_can_bite_this_night = not vampire_bit_last_night
    
    for player in game.players:
        if player.vampire_bitten:
            player.vampire_bitten = None
        if player.role == PlayerRole.VAMPIRE:
            player.vampire_bitten = None
            player.vampire_can_control = False
    
    game.bum_visit_target = None
    game.judge_checked_players = []
    game.mafia_chat_active = False
    game.sheriff_chat_active = False

    for p in game.players:
        if p.role == PlayerRole.ADVOCATE:
            p.advocate_alibi_current = None
            p.advocate_alibi_used = False
    
    for user_id, new_role in list(game.werewolf_transformations.items()):
        werewolf_player = next((p for p in game.players if p.user_id == user_id), None)
        if werewolf_player:
            werewolf_player.role = new_role
            werewolf_player.is_alive = True
            new_role_name = get_role_name(new_role)
            new_role_emoji = get_role_emoji(new_role)
            try:
                if new_role == PlayerRole.MAFIA:
                    from roles import get_role_description, reveal_advocate_and_mafia
                    try:
                        role_description = get_role_description(new_role)
                        await bot.send_message(
                            werewolf_player.user_id,
                            role_description,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати Перевертневі опис ролі {werewolf_player.first_name}: {e}")
                    await asyncio.sleep(1)
                    try:
                        await reveal_advocate_and_mafia(game)
                    except Exception as e:
                        logging.error(f"Не вдалося показати союзників Перевертневі {werewolf_player.first_name}: {e}")

                elif new_role == PlayerRole.SERGEANT:
                    from roles import get_role_description
                    try:
                        role_description = get_role_description(new_role)
                        await bot.send_message(
                            werewolf_player.user_id,
                            role_description,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logging.error(f"Не вдалося надіслати Перевертневі опис ролі {werewolf_player.first_name}: {e}")
                    
                    sheriff_player = next((p for p in game.players if p.role == PlayerRole.SHERIFF and p.is_alive), None)
                    if sheriff_player:
                        await asyncio.sleep(1)
                        try:
                            sheriff_link = f"<b><a href=\"tg://user?id={sheriff_player.user_id}\">{html_escape(sheriff_player.first_name)}</a></b>"
                            await bot.send_message(
                                werewolf_player.user_id,
                                f"👮🏼 <b>Запам’ятай своїх союзників!</b>\n\n"
                                f"{sheriff_link} <b>— Комісар Каттані (ваш союзник)</b>\n\n"
                                f"Можете спілкуватися з ним уночі в чаті!",
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося повідомити сержантові про комісара: {e}")
                        try:
                            sergeant_link = f"<b><a href=\"tg://user?id={werewolf_player.user_id}\">{html_escape(werewolf_player.first_name)}</a></b>"
                            await bot.send_message(
                                sheriff_player.user_id,
                                f"👮🏼 <b>Запам’ятай своїх союзників!</b>\n\n"
                                f"{sergeant_link} <b>— Сержант (ваш союзник)</b>\n\n"
                                f"Можете спілкуватися з ним уночі в чаті!",
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося повідомити комісарові про сержанта: {e}")
                    else:
                        werewolf_player.role = PlayerRole.SHERIFF
                        werewolf_player.became_sheriff = True
                        from roles import get_role_description
                        try:
                            role_description = get_role_description(PlayerRole.SHERIFF)
                            await bot.send_message(
                                werewolf_player.user_id,
                                role_description,
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logging.error(f"Не вдалося надіслати Перевертневі опис ролі {werewolf_player.first_name}: {e}")
            except Exception as e:
                logging.error(f"Не вдалося надіслати повідомлення Перевертневі {werewolf_player.first_name}: {e}")
            del game.werewolf_transformations[user_id]
            mafia_logger.info(f"Перевертень {werewolf_player.first_name} перетворився на {new_role_name}")
    
    for player in game.players:
        if player.role == PlayerRole.ADVOCATE:
            player.advocate_alibi_current = None
        player.lover_blocked = False
        if player.role == PlayerRole.MANIAC:
            player.maniac_is_healing = False
        player.last_guarded_player = None
    await save_games(active_games)
    try:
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
        from config import NIGHT_PHOTO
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
    await asyncio.sleep(2)
    await send_players_list(game)
    await asyncio.sleep(2)
    await send_night_actions_to_players(game)
    game.night_timer = asyncio.create_task(night_timer(game))
