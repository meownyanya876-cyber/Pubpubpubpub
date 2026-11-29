import json
import logging
import os
from typing import Dict, Optional
from config import PlayerRole

STATS_FILE = "player_stats.json"

STARTING_MMR = 500
CALIBRATION_GAMES = 5

BASE_WIN_POINTS = {
    "peaceful": 20,
    "mafia": 30,
    "solo": 40
}

LOSS_PENALTY = 15

WINRATE_LOWER_THRESHOLD = 0.30
WINRATE_UPPER_THRESHOLD = 0.85
WINRATE_POWER = 1.5
WINRATE_COEFF_MIN = 0.7
WINRATE_COEFF_MAX = 55 / BASE_WIN_POINTS["mafia"]

MMR_CAP_BASE = 800
MMR_CAP_MAX = 3000
MMR_CAP_POWER = 2.5

PEACEFUL_ROLES = [
    PlayerRole.CIVILIAN, PlayerRole.SHERIFF, PlayerRole.DOCTOR,
    PlayerRole.JUDGE, PlayerRole.LOVER, PlayerRole.BUM,
    PlayerRole.ADMIRER, PlayerRole.SERGEANT, PlayerRole.GENERAL, PlayerRole.LUCKY
]

MAFIA_ROLES = [
    PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE,
    PlayerRole.VAMPIRE, PlayerRole.JOURNALIST, PlayerRole.TWO_FACED
]

SOLO_ROLES = [
    PlayerRole.MANIAC, PlayerRole.WEREWOLF, PlayerRole.KAMIKAZE
]

def load_stats() -> Dict:
    if not os.path.exists(STATS_FILE):
        return {}
    try:
        with open(STATS_FILE, "r", encoding="utf-8") as f:
            stats = json.load(f)
        return {str(user_id): migrate_player_stats(player_stats) for user_id, player_stats in stats.items()}
    except Exception as e:
        logging.error(f"Помилка завантаження статистики: {e}", exc_info=True)
        return {}


def save_stats(stats: Dict):
    try:
        with open(STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error(f"Помилка збереження статистики: {e}", exc_info=True)


def get_role_category(role: PlayerRole) -> str:
    if role in PEACEFUL_ROLES:
        return "peaceful"
    elif role in MAFIA_ROLES:
        return "mafia"
    elif role in SOLO_ROLES:
        return "solo"
    return "peaceful"


def calculate_winrate_coefficient(winrate: float) -> float:
    if winrate < WINRATE_LOWER_THRESHOLD:
        return WINRATE_COEFF_MIN
    normalized = (winrate - WINRATE_LOWER_THRESHOLD) / (WINRATE_UPPER_THRESHOLD - WINRATE_LOWER_THRESHOLD)
    normalized = max(0.0, min(1.0, normalized))
    coefficient = normalized ** WINRATE_POWER
    coefficient = WINRATE_COEFF_MIN + coefficient * (WINRATE_COEFF_MAX - WINRATE_COEFF_MIN)
    return max(WINRATE_COEFF_MIN, min(WINRATE_COEFF_MAX, coefficient))


def calculate_games_factor(total_games: int) -> float:
    return 0.85 + min(total_games, 100) / 100 * 0.15


def calculate_mmr_cap(winrate: float) -> int:
    if winrate < WINRATE_LOWER_THRESHOLD:
        return MMR_CAP_BASE
    normalized = (winrate - WINRATE_LOWER_THRESHOLD) / (WINRATE_UPPER_THRESHOLD - WINRATE_LOWER_THRESHOLD)
    normalized = max(0.0, min(1.0, normalized))
    cap = MMR_CAP_BASE + (normalized ** MMR_CAP_POWER) * (MMR_CAP_MAX - MMR_CAP_BASE)
    return int(cap)


def create_default_player_stats(first_name: str) -> Dict:
    return {
        "first_name": first_name,
        "mmr": STARTING_MMR,
        "total_games": 0,
        "total_wins": 0,
        "civilian_games": 0,
        "civilian_wins": 0,
        "mafia_games": 0,
        "mafia_wins": 0,
        "solo_games": 0,
        "solo_wins": 0
    }


def migrate_player_stats(player_stats: Dict) -> Dict:
    if "total_games" not in player_stats:
        civilian_games = player_stats.get("civilian_games", 0)
        mafia_games = player_stats.get("mafia_games", 0)
        solo_games = player_stats.get("solo_games", 0)
        player_stats["total_games"] = civilian_games + mafia_games + solo_games

    if "total_wins" not in player_stats:
        civilian_wins = player_stats.get("civilian_wins", 0)
        mafia_wins = player_stats.get("mafia_wins", 0)
        solo_wins = player_stats.get("solo_wins", 0)
        player_stats["total_wins"] = civilian_wins + mafia_wins + solo_wins

    if "mmr" not in player_stats:
        total_games = player_stats["total_games"]
        total_wins = player_stats["total_wins"]
        winrate = total_wins / total_games if total_games > 0 else 0.5
        player_stats["mmr"] = STARTING_MMR + int((winrate - 0.5) * total_games * 10)
        player_stats["mmr"] = max(0, min(player_stats["mmr"], calculate_mmr_cap(winrate)))

    if "solo_games" not in player_stats:
        player_stats["solo_games"] = 0
    if "solo_wins" not in player_stats:
        player_stats["solo_wins"] = 0

    return player_stats


def update_player_stats(user_id: int, first_name: str, role: PlayerRole, won: Optional[bool], stats: Optional[Dict] = None) -> dict:
    save_immediately = stats is None
    if save_immediately:
        stats = load_stats()
    user_id_str = str(user_id)
    player_stats = migrate_player_stats(dict(stats.get(user_id_str, create_default_player_stats(first_name))))
    player_stats["first_name"] = first_name
    role_category = get_role_category(role)
    player_stats["total_games"] += 1
    if won:
        player_stats["total_wins"] += 1
    if role_category == "peaceful":
        player_stats["civilian_games"] += 1
        if won:
            player_stats["civilian_wins"] += 1
    elif role_category == "mafia":
        player_stats["mafia_games"] += 1
        if won:
            player_stats["mafia_wins"] += 1
    elif role_category == "solo":
        player_stats["solo_games"] += 1
        if won:
            player_stats["solo_wins"] += 1
    current_mmr = player_stats.get("mmr", STARTING_MMR)
    total_games = player_stats["total_games"]
    winrate = player_stats["total_wins"] / total_games if total_games > 0 else 0.5
    base_points = BASE_WIN_POINTS.get(role_category, BASE_WIN_POINTS["peaceful"])
    if won is None:
        mmr_change = 0
    elif total_games <= CALIBRATION_GAMES:
        if won:
            mmr_change = int(base_points * 1.3)
        else:
            mmr_change = -LOSS_PENALTY
    else:
        if won:
            winrate_coeff = calculate_winrate_coefficient(winrate)
            games_factor = calculate_games_factor(total_games)
            final_coeff = min(winrate_coeff * games_factor, WINRATE_COEFF_MAX)
            mmr_change = int(base_points * final_coeff * 1.3)
        else:
            mmr_change = -LOSS_PENALTY
    new_mmr = current_mmr + mmr_change
    mmr_cap = calculate_mmr_cap(winrate)
    if won is not None:
        new_mmr = max(0, new_mmr)
    player_stats["mmr"] = new_mmr
    outcome = "DRAW" if won is None else "WIN" if won else "LOSS"
    logging.info(f"Оновлення рейтингу MMR: {first_name} ({role_category}) - {outcome} | "
                 f"{current_mmr} -> {new_mmr} (change: {mmr_change:+d}) | "
                 f"WR: {winrate*100:.1f}% | Cap: {mmr_cap}")
    stats[user_id_str] = player_stats
    if save_immediately:
        save_stats(stats)
    return {
        "old_mmr": current_mmr,
        "new_mmr": new_mmr,
        "mmr_change": mmr_change,
        "won": won
    }


def get_player_win_percentage(player_stats: Dict) -> float:
    total_games = player_stats.get("total_games", 0)
    total_wins = player_stats.get("total_wins", 0)
    if total_games == 0:
        return 0.0
    return (total_wins / total_games) * 100


def get_top_players(limit: int = 15) -> list:
    stats = load_stats()
    players_with_stats = []
    for user_id, player_stats in stats.items():
        player_stats = migrate_player_stats(player_stats)
        total_games = player_stats.get("total_games", 0)
        if total_games == 0:
            continue
        mmr = player_stats.get("mmr", STARTING_MMR)
        winrate = get_player_win_percentage(player_stats)
        civilian_games = player_stats.get("civilian_games", 0)
        civilian_wins = player_stats.get("civilian_wins", 0)
        mafia_games = player_stats.get("mafia_games", 0)
        mafia_wins = player_stats.get("mafia_wins", 0)
        solo_games = player_stats.get("solo_games", 0)
        solo_wins = player_stats.get("solo_wins", 0)
        civilian_percent = (civilian_wins / civilian_games * 100) if civilian_games > 0 else 0
        mafia_percent = (mafia_wins / mafia_games * 100) if mafia_games > 0 else 0
        solo_percent = (solo_wins / solo_games * 100) if solo_games > 0 else 0
        is_calibrating = total_games < CALIBRATION_GAMES
        players_with_stats.append({
            "user_id": int(user_id),
            "first_name": player_stats.get("first_name", "Unknown"),
            "mmr": mmr,
            "civilian_percent": civilian_percent,
            "mafia_percent": mafia_percent,
            "solo_percent": solo_percent,
            "total_percent": winrate,
            "total_games": total_games,
            "is_calibrating": is_calibrating
        })
    players_with_stats.sort(key=lambda player: player["mmr"], reverse=True)
    return players_with_stats[:limit]


def get_player_stats(user_id: int) -> Optional[Dict]:
    stats = load_stats()
    player_stats = stats.get(str(user_id))
    if player_stats:
        player_stats = migrate_player_stats(player_stats)
    return player_stats
