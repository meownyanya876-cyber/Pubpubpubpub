from typing import List, Dict, Optional
import asyncio
from config import PlayerRole

# Назви дій зі старих збережень залишаються доступними під час читання.
_LEGACY_NIGHT_ACTIONS = {
    'убийство': 'вбивство',
    'убийство_дон': 'вбивство_дон',
    'убийство_вампир': 'вбивство_вампір',
    'убийство_адвокат': 'вбивство_адвокат',
    'убийство_журналист': 'вбивство_журналіст',
    'убийство_шериф': 'вбивство_комісар',
    'убийство_маньяк': 'вбивство_маніяк',
    'убийство_двуликий': 'вбивство_дволикий',
    'проверка': 'перевірка',
    'проверка_дон': 'перевірка_дон',
    'проверка шерифа': 'перевірка комісара',
    'укус_вампир': 'укус_вампір',
    'алиби': 'алібі',
    'охрана': 'захист',
    'любовница': 'коханка',
    'бомж': 'безхатько',
    'интервью_журналист': 'інтерв’ю_журналіст',
    'поиск_двуликий': 'пошук_дволикий',
    'лечение_поклонница': 'лікування_шанувальниця',
    'лечение_поклонница_skip': 'лікування_шанувальниця_пропуск',
    'лечение_маньяк': 'лікування_маніяк',
}

class Player:
    def __init__(self, user_id: int, username: str, first_name: str, chat_id: int):
        self.user_id = user_id
        self.username = username
        self.first_name = first_name
        self.chat_id = chat_id
        self.role: Optional[PlayerRole] = None
        self.is_alive: bool = True
        self.votes_against: int = 0

        self.last_guarded_player: Optional[int] = None
        self.action_message_id: Optional[int] = None

        self.advocate_alibi_given_to_self: bool = False
        self.advocate_alibi_history: Dict[int, int] = {}
        self.advocate_alibi_current: Optional[int] = None
        self.advocate_alibi_used: bool = False

        self.vampire_bitten: Optional[int] = None
        self.vampire_can_control: bool = False
        self.lover_blocked: bool = False
        self.lover_last_visited: Optional[int] = None
        self.judge_side: Optional[str] = None
        self.judge_side_auto_chosen: bool = False
        self.judge_cancel_used: bool = False
        self.sheriff_vest_nights: int = 0
        self.sheriff_vest_used_tonight: bool = False

        self.mafia_chat_messages: List[Dict] = []
        self.doctor_last_healed: Optional[int] = None
        self.admirer_last_healed: Optional[int] = None
        self.maniac_is_healing: bool = False
        self.maniac_heal_used: bool = False
        self.became_sheriff: bool = False
        self.lucky_first_life_used: bool = False
        self.afk_nights: int = 0  
        self.two_faced_found_mafia: bool = False
        self.two_faced_joined_mafia: bool = False
        self.two_faced_search_target: Optional[int] = None
        self.kamikaze_won: bool = False
        self.kamikaze_killed_role: Optional[PlayerRole] = None

    def to_dict(self):
        return {
            "user_id": self.user_id,
            "username": self.username,
            "first_name": self.first_name,
            "chat_id": self.chat_id,
            "role": self.role.value if self.role else None,
            "is_alive": self.is_alive,
            "votes_against": self.votes_against,
            "last_guarded_player": self.last_guarded_player,
            "action_message_id": self.action_message_id,
            "advocate_alibi_given_to_self": self.advocate_alibi_given_to_self,
            "advocate_alibi_history": self.advocate_alibi_history,
            "advocate_alibi_current": self.advocate_alibi_current,
            "advocate_alibi_used": self.advocate_alibi_used,
            "vampire_bitten": self.vampire_bitten,
            "vampire_can_control": self.vampire_can_control,
            "lover_blocked": self.lover_blocked,
            "lover_last_visited": self.lover_last_visited,
            "judge_side": self.judge_side,
            "judge_side_auto_chosen": self.judge_side_auto_chosen,
            "judge_cancel_used": self.judge_cancel_used,
            "sheriff_vest_nights": self.sheriff_vest_nights,
            "sheriff_vest_used_tonight": self.sheriff_vest_used_tonight,
            "mafia_chat_messages": self.mafia_chat_messages,
            "doctor_last_healed": self.doctor_last_healed,
            "admirer_last_healed": self.admirer_last_healed,
            "maniac_is_healing": self.maniac_is_healing,
            "maniac_heal_used": self.maniac_heal_used,
            "became_sheriff": self.became_sheriff,
            "lucky_first_life_used": self.lucky_first_life_used,
            "afk_nights": self.afk_nights,
            "two_faced_found_mafia": self.two_faced_found_mafia,
            "two_faced_joined_mafia": self.two_faced_joined_mafia,
            "two_faced_search_target": self.two_faced_search_target,
            "kamikaze_won": self.kamikaze_won,
            "kamikaze_killed_role": self.kamikaze_killed_role.value if self.kamikaze_killed_role else None,
        }

    @classmethod
    def from_dict(cls, data):
        player = cls(data['user_id'], data['username'], data.get('first_name', data['username']), data['chat_id'])
        player.role = PlayerRole(data['role']) if data['role'] else None
        player.is_alive = data['is_alive']
        player.votes_against = data['votes_against']

        player.last_guarded_player = data.get('last_guarded_player', None)
        player.action_message_id = data.get('action_message_id', None)
        player.advocate_alibi_given_to_self = data.get('advocate_alibi_given_to_self', False)
        raw_history = data.get('advocate_alibi_history', {})
        if isinstance(raw_history, dict):
            normalized_history = {}
            for k, v in raw_history.items():
                try:
                    normalized_history[int(k)] = v
                except Exception:
                    continue
            player.advocate_alibi_history = normalized_history
        else:
            player.advocate_alibi_history = {}
        player.advocate_alibi_current = data.get('advocate_alibi_current', None)
        player.advocate_alibi_used = data.get('advocate_alibi_used', False)
        player.vampire_bitten = data.get('vampire_bitten', None)
        player.vampire_can_control = data.get('vampire_can_control', False)
        player.lover_blocked = data.get('lover_blocked', False)
        player.lover_last_visited = data.get('lover_last_visited', None)
        player.judge_side = data.get('judge_side', None)
        player.judge_side_auto_chosen = data.get('judge_side_auto_chosen', False)
        player.judge_cancel_used = data.get('judge_cancel_used', False)
        player.sheriff_vest_nights = data.get('sheriff_vest_nights', 0)
        player.sheriff_vest_used_tonight = data.get('sheriff_vest_used_tonight', False)
        player.mafia_chat_messages = data.get('mafia_chat_messages', [])
        player.doctor_last_healed = data.get('doctor_last_healed', None)
        player.admirer_last_healed = data.get('admirer_last_healed', None)
        player.maniac_is_healing = data.get('maniac_is_healing', False)
        player.maniac_heal_used = data.get('maniac_heal_used', False)
        player.became_sheriff = data.get('became_sheriff', False)
        player.lucky_first_life_used = data.get('lucky_first_life_used', False)
        player.afk_nights = data.get('afk_nights', 0)
        player.two_faced_found_mafia = data.get('two_faced_found_mafia', False)
        player.two_faced_joined_mafia = data.get('two_faced_joined_mafia', False)
        player.two_faced_search_target = data.get('two_faced_search_target', None)
        player.kamikaze_won = data.get('kamikaze_won', False)
        player.kamikaze_killed_role = data.get('kamikaze_killed_role', None)

        return player

class Game:
    def __init__(self, chat_id: int):
        self.chat_id = chat_id
        self.players: List[Player] = []
        self.is_active: bool = False
        self.ended: bool = False
        self.day_number: int = 0
        self.night_actions: Dict = {}
        self.votes: Dict = {}
        self.night_kills: List[str] = []

        self.registration_message_id: Optional[int] = None

        self.final_vote_message_id: Optional[int] = None
        self.final_votes: Dict = {"execute": set(), "pardon": set()}
        self.candidate_for_execution: Optional[int] = None

        self.night_timer: Optional[asyncio.Task] = None
        self.day_timer: Optional[asyncio.Task] = None
        self.voting_timer: Optional[asyncio.Task] = None
        self.final_voting_timer: Optional[asyncio.Task] = None

        self.current_phase: str = "waiting"
        self.invis_mode: bool = False
        self.invis_initial_roles: List[str] = []

        self.death_note_message: Dict[int, str] = {}

        self.night_visits: Dict[int, List[PlayerRole]] = {}

        self.sheriff_check_target: Optional[int] = None
        self.sheriff_check_result: Optional[Dict] = None
        self.lover_blocked_players: List[int] = []
        self.vampire_bite_target: Optional[int] = None
        self.vampire_last_bite_target: Optional[int] = None
        self.vampire_can_bite_this_night: bool = True
        self.judge_vampire_buff: bool = False
        self.judge_alibi_buff: bool = False
        self.judge_vest_grant_night: Optional[int] = None
        self.judge_mafia_buff: bool = False
        self.judge_lover_buff: bool = False
        self.bum_can_visit_self: bool = False
        self.judge_checked_players: List[int] = []
        self.bum_visit_target: Optional[int] = None
        self.bartender_poison_target: Optional[int] = None
        self.bartender_poison_night: Optional[int] = None

        self.mafia_chat_active: bool = False
        self.sheriff_chat_active: bool = False
        self.group_invite_link: Optional[str] = None
        self.werewolf_transformations: Dict[int, PlayerRole] = {}
        self.mafia_allies_revealed_nights: List[int] = []

    def to_dict(self):
        return {
            "chat_id": self.chat_id,
            "players": [p.to_dict() for p in self.players],
            "is_active": self.is_active,
            "ended": self.ended,
            "day_number": self.day_number,
            "night_actions": self.night_actions,
            "votes": self.votes,
            "night_kills": self.night_kills,
            "registration_message_id": self.registration_message_id,
            "final_vote_message_id": self.final_vote_message_id,
            "final_votes": {"execute": list(self.final_votes["execute"]), "pardon": list(self.final_votes["pardon"])},
            "candidate_for_execution": self.candidate_for_execution,
            "current_phase": self.current_phase,
            "invis_mode": self.invis_mode,
            "invis_initial_roles": self.invis_initial_roles,
            "death_note_message": self.death_note_message,
            "night_visits": {str(k): [r.value for r in v] for k, v in self.night_visits.items()},
            "sheriff_check_target": self.sheriff_check_target,
            "sheriff_check_result": {"target_user_id": self.sheriff_check_result["target_user_id"], "target_role": self.sheriff_check_result["target_role"].value, "sheriff_user_id": self.sheriff_check_result["sheriff_user_id"]} if self.sheriff_check_result is not None else None,
            "lover_blocked_players": self.lover_blocked_players,
            "vampire_bite_target": self.vampire_bite_target,
            "vampire_last_bite_target": self.vampire_last_bite_target,
            "vampire_can_bite_this_night": self.vampire_can_bite_this_night,
            "judge_vampire_buff": self.judge_vampire_buff,
            "judge_alibi_buff": self.judge_alibi_buff,
            "judge_vest_grant_night": self.judge_vest_grant_night,
            "judge_mafia_buff": self.judge_mafia_buff,
            "judge_lover_buff": self.judge_lover_buff,
            "bum_can_visit_self": self.bum_can_visit_self,
            "judge_checked_players": self.judge_checked_players,
            "bum_visit_target": self.bum_visit_target,
            "bartender_poison_target": self.bartender_poison_target,
            "bartender_poison_night": self.bartender_poison_night,
            "mafia_chat_active": self.mafia_chat_active,
            "sheriff_chat_active": self.sheriff_chat_active,
            "group_invite_link": self.group_invite_link,
            "werewolf_transformations": {str(k): v.value for k, v in self.werewolf_transformations.items()},
            "mafia_allies_revealed_nights": self.mafia_allies_revealed_nights
        }

    @classmethod
    def from_dict(cls, data):
        game = cls(data['chat_id'])
        game.players = [Player.from_dict(p) for p in data['players']]
        game.is_active = data.get('is_active', False)
        game.ended = data.get('ended', False)
        game.day_number = data.get('day_number', 0)
        for key, value in data.get('night_actions', {}).items():
            player_id, separator, action = key.partition("_")
            action = _LEGACY_NIGHT_ACTIONS.get(action, action)
            game.night_actions[f"{player_id}{separator}{action}"] = value
        game.votes = data.get('votes', {})
        game.night_kills = data.get('night_kills', [])
        game.registration_message_id = data.get('registration_message_id', None)
        game.final_vote_message_id = data.get('final_vote_message_id', None)
        game.candidate_for_execution = data.get('candidate_for_execution', None)

        final_votes_data = data.get('final_votes', {"execute": [], "pardon": []})
        game.final_votes = {
            "execute": set(final_votes_data.get("execute", [])),
            "pardon": set(final_votes_data.get("pardon", []))
        }
        game.current_phase = data.get('current_phase', 'waiting')
        game.invis_mode = data.get('invis_mode', False)
        game.invis_initial_roles = data.get('invis_initial_roles', [])
        game.death_note_message = data.get('death_note_message', {})
        night_visits_data = data.get('night_visits', {})
        game.night_visits = {}
        for user_id_str, roles_list in night_visits_data.items():
            user_id = int(user_id_str)
            game.night_visits[user_id] = [PlayerRole(role_value) for role_value in roles_list]

        game.sheriff_check_target = data.get('sheriff_check_target', None)
        sheriff_check_result_data = data.get('sheriff_check_result', None)
        if sheriff_check_result_data:
            game.sheriff_check_result = {
                "target_user_id": sheriff_check_result_data["target_user_id"],
                "target_role": PlayerRole(sheriff_check_result_data["target_role"]),
                "sheriff_user_id": sheriff_check_result_data["sheriff_user_id"]
            }
        else:
            game.sheriff_check_result = None
        game.lover_blocked_players = data.get('lover_blocked_players', [])
        game.vampire_bite_target = data.get('vampire_bite_target', None)
        game.vampire_last_bite_target = data.get('vampire_last_bite_target', None)
        game.vampire_can_bite_this_night = data.get('vampire_can_bite_this_night', True)
        game.judge_vampire_buff = data.get('judge_vampire_buff', False)
        game.judge_alibi_buff = data.get('judge_alibi_buff', False)
        game.judge_vest_grant_night = data.get('judge_vest_grant_night', None)
        game.judge_mafia_buff = data.get('judge_mafia_buff', False)
        game.judge_lover_buff = data.get('judge_lover_buff', False)
        game.bum_can_visit_self = data.get('bum_can_visit_self', False)
        game.judge_checked_players = data.get('judge_checked_players', [])
        game.bum_visit_target = data.get('bum_visit_target', None)
        game.mafia_chat_active = data.get('mafia_chat_active', False)
        game.sheriff_chat_active = data.get('sheriff_chat_active', False)
        game.group_invite_link = data.get('group_invite_link', None)
        werewolf_transformations_data = data.get('werewolf_transformations', {})
        game.werewolf_transformations = {int(k): PlayerRole(v) for k, v in werewolf_transformations_data.items()}
        game.mafia_allies_revealed_nights = data.get('mafia_allies_revealed_nights', [])

        return game

