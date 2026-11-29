from config import PlayerRole
from models import Player, Game
from roles import get_role_emoji, get_role_name
from config import bot
from typing import Dict, Optional, List
from html import escape

def is_mafia_ally(player: Player, target: Player) -> bool:
    mafia_roles = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    player_is_mafia = player.role in mafia_roles or (player.role == PlayerRole.TWO_FACED and player.two_faced_joined_mafia) or (player.role == PlayerRole.JUDGE and player.judge_side == "mafia")
    target_is_mafia = target.role in mafia_roles or (target.role == PlayerRole.TWO_FACED and target.two_faced_joined_mafia) or (target.role == PlayerRole.JUDGE and target.judge_side == "mafia")
    if player_is_mafia and target_is_mafia:
        return True
    return False

def get_mafia_priority(role: PlayerRole) -> int:
    priority_map = {
        PlayerRole.DON: 1,
        PlayerRole.VAMPIRE: 2,
        PlayerRole.ADVOCATE: 3,
        PlayerRole.JOURNALIST: 4,
        PlayerRole.MAFIA: 5,
        PlayerRole.TWO_FACED: 6
    }
    return priority_map.get(role, 999)

def build_player_indexes(game: Game) -> Dict[int, Dict]:
    players_by_id: Dict[int, Player] = {}
    players_by_name: Dict[str, Player] = {}
    players_by_role: Dict[PlayerRole, List[Player]] = {}
    alive_players: List[Player] = []
    
    for player in game.players:
        players_by_id[player.user_id] = player
        players_by_name[player.first_name] = player
        if player.role:
            if player.role not in players_by_role:
                players_by_role[player.role] = []
            players_by_role[player.role].append(player)
        if player.is_alive:
            alive_players.append(player)
    
    return {
        'by_id': players_by_id,
        'by_name': players_by_name,
        'by_role': players_by_role,
        'alive': alive_players
    }

def get_player_by_id(game: Game, user_id: int, indexes: Optional[Dict] = None) -> Optional[Player]:
    if indexes:
        return indexes['by_id'].get(user_id)
    return next((p for p in game.players if p.user_id == user_id), None)

def get_player_by_name(game: Game, first_name: str, indexes: Optional[Dict] = None) -> Optional[Player]:
    if indexes:
        return indexes['by_name'].get(first_name)
    return next((p for p in game.players if p.first_name == first_name), None)

def get_player_by_action_target(game: Game, target_value, indexes: Optional[Dict] = None) -> Optional[Player]:
    try:
        return get_player_by_id(game, int(target_value), indexes)
    except (TypeError, ValueError):
        return get_player_by_name(game, target_value, indexes)

def get_players_by_role(game: Game, role: PlayerRole, alive_only: bool = False, indexes: Optional[Dict] = None) -> List[Player]:
    if indexes:
        players = indexes['by_role'].get(role, [])
        if alive_only:
            return [p for p in players if p.is_alive]
        return players
    players = [p for p in game.players if p.role == role]
    if alive_only:
        return [p for p in players if p.is_alive]
    return players

def has_role_alive(game: Game, role: PlayerRole, indexes: Optional[Dict] = None) -> bool:
    if indexes:
        players = indexes['by_role'].get(role, [])
        return any(p.is_alive for p in players)
    return any(p for p in game.players if p.role == role and p.is_alive)

def get_mafia_status(game: Game, indexes: Optional[Dict] = None) -> Dict[str, bool]:
    return {
        'don_alive': has_role_alive(game, PlayerRole.DON, indexes),
        'vampire_alive': has_role_alive(game, PlayerRole.VAMPIRE, indexes),
        'advocate_alive': has_role_alive(game, PlayerRole.ADVOCATE, indexes),
        'journalist_alive': has_role_alive(game, PlayerRole.JOURNALIST, indexes),
        'two_faced_joined_alive': any(
            p.is_alive and p.role == PlayerRole.TWO_FACED and p.two_faced_joined_mafia
            for p in (indexes['alive'] if indexes else game.players)
        )
    }

def has_senior_mafia_alive(game: Game, current_role: PlayerRole, indexes: Optional[Dict] = None) -> bool:
    current_priority = get_mafia_priority(current_role)
    mafia_status = get_mafia_status(game, indexes)
    
    if mafia_status['don_alive'] and current_priority > 1:
        return True
    if mafia_status['vampire_alive'] and current_priority > 2:
        return True
    if mafia_status['advocate_alive'] and current_priority > 3:
        return True
    if mafia_status['journalist_alive'] and current_priority > 4:
        return True
    if mafia_status['two_faced_joined_alive'] and current_priority > 6:
        return True
    
    return False

def is_current_role_senior(game: Game, current_role: PlayerRole, indexes: Optional[Dict] = None) -> bool:
    mafia_status = get_mafia_status(game, indexes)
    
    if current_role == PlayerRole.DON and mafia_status['don_alive']:
        return True
    if current_role == PlayerRole.VAMPIRE and mafia_status['vampire_alive'] and not mafia_status['don_alive']:
        return True
    if current_role == PlayerRole.ADVOCATE and mafia_status['advocate_alive'] and not mafia_status['don_alive'] and not mafia_status['vampire_alive']:
        return True
    if current_role == PlayerRole.JOURNALIST and mafia_status['journalist_alive'] and not mafia_status['don_alive'] and not mafia_status['vampire_alive'] and not mafia_status['advocate_alive']:
        return True
    if current_role == PlayerRole.MAFIA and not mafia_status['don_alive'] and not mafia_status['vampire_alive'] and not mafia_status['advocate_alive'] and not mafia_status['journalist_alive']:
        return True
    
    return False

async def send_players_list(game: Game):
    alive_players = [p for p in game.players if p.is_alive]
    judge_player = next((p for p in alive_players if p.role == PlayerRole.JUDGE), None)
    invis_mode = getattr(game, "invis_mode", False)
    
    players_list = []
    for i, p in enumerate(alive_players):
        player_link = f'<a href="tg://user?id={p.user_id}">{escape(p.first_name)}</a>'
        players_list.append(f"{i+1}. {player_link}")
    
    players_text = '👥 <b>Живі гравці:</b>\n' + "\n".join(players_list)
    
    judge_side = None if invis_mode else judge_player.judge_side if judge_player else None
    
    peaceful_roles_order = [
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
    
    mafia_roles_order = [
        PlayerRole.DON,
        PlayerRole.VAMPIRE,
        PlayerRole.ADVOCATE,
        PlayerRole.JOURNALIST,
        PlayerRole.TWO_FACED,
        PlayerRole.MAFIA
    ]
    
    solo_roles_order = [
        PlayerRole.MANIAC,
        PlayerRole.WEREWOLF,
        PlayerRole.KAMIKAZE
    ]
    
    judge_roles_order = []
    if judge_side is None:
        judge_roles_order.append(PlayerRole.JUDGE)
    elif judge_side == "civilian":
        peaceful_roles_order.append(PlayerRole.JUDGE)
    elif judge_side == "mafia":
        mafia_roles_order.append(PlayerRole.JUDGE)
    
    if invis_mode:
        saved_roles = getattr(game, "invis_initial_roles", None)
        roles_for_list = [PlayerRole(role) for role in saved_roles] if saved_roles is not None else [p.role for p in game.players if p.role]
    else:
        roles_for_list = [p.role for p in alive_players]
    role_counts = {}
    for role in roles_for_list:
        if role in role_counts:
            role_counts[role] += 1
        else:
            role_counts[role] = 1
    
    peaceful_roles_list = []
    mafia_roles_list = []
    solo_roles_list = []
    judge_roles_list = []
    
    for role in peaceful_roles_order:
        if role in role_counts:
            role_emoji = get_role_emoji(role)
            role_name = get_role_name(role)
            peaceful_roles_list.append(f"{role_emoji} {role_name}")
    
    for role in mafia_roles_order:
        if role in role_counts:
            role_emoji = get_role_emoji(role)
            role_name = get_role_name(role)
            mafia_roles_list.append(f"{role_emoji} {role_name}")
    
    for role in solo_roles_order:
        if role in role_counts:
            role_emoji = get_role_emoji(role)
            role_name = get_role_name(role)
            solo_roles_list.append(f"{role_emoji} {role_name}")
    
    for role in judge_roles_order:
        if role in role_counts:
            role_emoji = get_role_emoji(role)
            role_name = get_role_name(role)
            judge_roles_list.append(f"{role_emoji} {role_name}")
    
    roles_hint = ""
    
    peaceful_count = sum(role_counts.get(role, 0) for role in peaceful_roles_order)
    mafia_count = sum(role_counts.get(role, 0) for role in mafia_roles_order)
    solo_count = sum(role_counts.get(role, 0) for role in solo_roles_order)
    judge_count = sum(role_counts.get(role, 0) for role in judge_roles_order)
    
    if peaceful_roles_list:
        roles_hint += f"🏘 За мирних жителів — {peaceful_count}\n"
        roles_hint += ", ".join(peaceful_roles_list) + "\n\n"
    
    if mafia_roles_list:
        roles_hint += f"🤵🏻 За мафію — {mafia_count}\n"
        roles_hint += ", ".join(mafia_roles_list) + "\n\n"
    
    if solo_roles_list:
        roles_hint += f"👨🏼 Одинаки — {solo_count}\n"
        roles_hint += ", ".join(solo_roles_list) + "\n\n"
    
    if judge_roles_list:
        roles_hint += f"🧑‍⚖️ Нейтральні — {judge_count}\n"
        roles_hint += ", ".join(judge_roles_list) + "\n\n"
    
    roles_hint += f"<b>Всего:</b> {len(roles_for_list) if invis_mode else len(alive_players)}"
    
    final_text = players_text + "\n\n" + roles_hint
    await bot.send_message(game.chat_id, final_text, parse_mode="HTML")

