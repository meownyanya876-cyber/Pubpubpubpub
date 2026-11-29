import asyncio
import random
import logging
from html import escape as html_escape
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import TelegramRetryAfter

from config import PlayerRole, bot, mafia_logger
from models import Game, Player
from storage import active_games, save_games, get_group_invite_link

async def assign_classic_roles(game: Game):
    for player in game.players:
        player.is_alive = True
        player.votes_against = 0
        player.last_guarded_player = None
        player.action_message_id = None
        player.advocate_alibi_given_to_self = False
        player.advocate_alibi_history = {}
        player.advocate_alibi_current = None
        player.advocate_alibi_used = False
        player.vampire_bitten = None
        player.vampire_can_control = False
        player.lover_blocked = False
        player.lover_last_visited = None
        player.judge_side = None
        player.judge_cancel_used = False
        player.sheriff_vest_nights = 0
        player.sheriff_vest_used_tonight = False
        player.mafia_chat_messages = []
        player.doctor_last_healed = None
        player.admirer_last_healed = None
        player.maniac_is_healing = False
        player.maniac_heal_used = False
        player.became_sheriff = False
        player.lucky_first_life_used = False
        player.afk_nights = 0
        player.two_faced_found_mafia = False
        player.two_faced_joined_mafia = False
        player.two_faced_search_target = None
        player.kamikaze_won = False
        player.kamikaze_killed_role = None

    players = game.players.copy()
    random.shuffle(players)

    player_count = len(players)

    if player_count == 4:
        players[0].role = PlayerRole.SHERIFF  
        players[1].role = PlayerRole.DON    
        players[2].role = PlayerRole.CIVILIAN
        players[3].role = PlayerRole.CIVILIAN
    elif player_count == 5:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.ADMIRER
        players[3].role = PlayerRole.CIVILIAN
        players[4].role = PlayerRole.CIVILIAN
    elif player_count == 6:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.MANIAC
        players[3].role = PlayerRole.DOCTOR
        players[4].role = PlayerRole.LOVER
        players[5].role = PlayerRole.BUM
    elif player_count == 7:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.LOVER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.CIVILIAN
    elif player_count == 8:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.LOVER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.WEREWOLF
        players[7].role = PlayerRole.CIVILIAN
    elif player_count == 9:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.LOVER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.MANIAC
        players[7].role = PlayerRole.LUCKY
        players[8].role = PlayerRole.DON
    elif player_count == 10:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.ADMIRER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.SERGEANT
        players[7].role = PlayerRole.MANIAC
        players[8].role = PlayerRole.TWO_FACED
        players[9].role = PlayerRole.GENERAL
    elif player_count == 11:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.ADMIRER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.SERGEANT
        players[7].role = PlayerRole.MANIAC
        players[8].role = PlayerRole.TWO_FACED
        players[9].role = PlayerRole.LUCKY
        players[10].role = PlayerRole.LOVER
    elif player_count == 12:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.ADMIRER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.SERGEANT
        players[7].role = PlayerRole.MANIAC
        players[8].role = PlayerRole.DON
        players[9].role = PlayerRole.LUCKY
        players[10].role = PlayerRole.TWO_FACED
        players[11].role = PlayerRole.LOVER
    elif player_count == 13:
        players[0].role = PlayerRole.SHERIFF
        players[1].role = PlayerRole.ADVOCATE
        players[2].role = PlayerRole.DOCTOR
        players[3].role = PlayerRole.ADMIRER
        players[4].role = PlayerRole.VAMPIRE
        players[5].role = PlayerRole.BUM
        players[6].role = PlayerRole.SERGEANT
        players[7].role = PlayerRole.MANIAC
        players[8].role = PlayerRole.DON
        players[9].role = PlayerRole.LUCKY
        players[10].role = PlayerRole.TWO_FACED
        players[11].role = PlayerRole.LOVER
        players[12].role = PlayerRole.WEREWOLF
    else:
        mafia_count = 1
        sheriff_count = 1

        for i in range(mafia_count):
            if i < len(players):
                players[i].role = PlayerRole.MAFIA

        if mafia_count < len(players):
            players[mafia_count].role = PlayerRole.SHERIFF

        for i in range(mafia_count + sheriff_count, len(players)):
            players[i].role = PlayerRole.CIVILIAN

async def reveal_advocate_and_mafia(game: Game):
    advocate_player = next((p for p in game.players if p.role == PlayerRole.ADVOCATE and p.is_alive), None)
    don_player = next((p for p in game.players if p.role == PlayerRole.DON and p.is_alive), None)
    vampire_player = next((p for p in game.players if p.role == PlayerRole.VAMPIRE and p.is_alive), None)
    journalist_player = next((p for p in game.players if p.role == PlayerRole.JOURNALIST and p.is_alive), None)
    mafia_players = [p for p in game.players if p.role == PlayerRole.MAFIA and p.is_alive]
    two_faced_players = [p for p in game.players if p.role == PlayerRole.TWO_FACED and p.is_alive and p.two_faced_joined_mafia]
    judge_player = next((p for p in game.players if p.role == PlayerRole.JUDGE and p.is_alive and p.judge_side == "mafia"), None)
    
    mafia_roles_list = [PlayerRole.MAFIA, PlayerRole.DON, PlayerRole.ADVOCATE, PlayerRole.VAMPIRE, PlayerRole.JOURNALIST]
    all_mafia_allies = []
    if don_player:
        all_mafia_allies.append(don_player)
    if advocate_player:
        all_mafia_allies.append(advocate_player)
    if journalist_player:
        all_mafia_allies.append(journalist_player)
    if vampire_player:
        all_mafia_allies.append(vampire_player)
    all_mafia_allies.extend(mafia_players)
    all_mafia_allies.extend(two_faced_players)
    if judge_player:
        all_mafia_allies.append(judge_player)
    
    current_mafia_ids = set(p.user_id for p in all_mafia_allies)
    revealed_ids = set()
    for night_num in game.mafia_allies_revealed_nights:
        if isinstance(night_num, list):
            revealed_ids.update(night_num)
    
    if current_mafia_ids == revealed_ids and revealed_ids:
        return
    
    def format_allies_message(allies, exclude_player=None):
        allies_list = []
        for ally in allies:
            if exclude_player and ally.user_id == exclude_player.user_id:
                continue
            player_link = f'<a href="tg://user?id={ally.user_id}">{html_escape(ally.first_name)}</a>'
            role_emoji = get_role_emoji(ally.role)
            role_name = get_role_name(ally.role)
            allies_list.append(f"    {player_link} - {role_emoji} <b>{role_name}</b>")
        if allies_list:
            return 'Запам’ятай своїх союзників:\n' + "\n".join(allies_list)
        return None
    
    for player in all_mafia_allies:
        allies_message = format_allies_message(all_mafia_allies, exclude_player=player)
        if allies_message:
            try:
                await bot.send_message(
                    player.user_id,
                    allies_message,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.error(f"Не вдалося надіслати гравцеві повідомлення про союзників {player.first_name}: {e}")
    
    game.mafia_allies_revealed_nights = [list(current_mafia_ids)]

async def reveal_sheriff_and_sergeant(game: Game):
    sheriff_player = next((p for p in game.players if p.role == PlayerRole.SHERIFF), None)
    sergeant_player = next((p for p in game.players if p.role == PlayerRole.SERGEANT), None)
    general_player = next((p for p in game.players if p.role == PlayerRole.GENERAL), None)

    if sheriff_player and sergeant_player:
        team_players = [sheriff_player, sergeant_player]
        if general_player:
            team_players.append(general_player)

        role_lines = []
        for player in team_players:
            player_link = f'<a href="tg://user?id={player.user_id}">{html_escape(player.first_name)}</a>'
            role_emoji = get_role_emoji(player.role)
            role_name = get_role_name(player.role)
            role_lines.append(f"{player_link} - {role_emoji} <b>{role_name}</b>")

        allies_message = 'Твої союзники з команди комісара:\n' + "\n".join(role_lines)
        for player in team_players:
            try:
                await bot.send_message(player.user_id, allies_message, parse_mode="HTML")
            except Exception as e:
                logging.error(f"Не вдалося показати гравцеві команду комісара {player.first_name}: {e}")
def get_role_emoji(role: PlayerRole) -> str:
    emojis = {
        PlayerRole.CIVILIAN: "👨🏼",
        PlayerRole.MAFIA: "🤵",
        PlayerRole.SHERIFF: "🕵🏼",
        PlayerRole.DON: "🤵🏻",
        PlayerRole.ADVOCATE: "👨🏼‍💼",
        PlayerRole.DOCTOR: "👨🏼‍⚕️️",
        PlayerRole.MANIAC: "🔪",
        PlayerRole.JUDGE: "🧑‍⚖️",
        PlayerRole.LOVER: "💃",
        PlayerRole.VAMPIRE: "🧛",
        PlayerRole.BUM: "🧙🏻",
        PlayerRole.ADMIRER: "💘",
        PlayerRole.SERGEANT: "👮🏼",
        PlayerRole.GENERAL: "👨‍✈️",
        PlayerRole.LUCKY: "🤞🏼",
        PlayerRole.WEREWOLF: "🐺",
        PlayerRole.JOURNALIST: "👩‍💻",
        PlayerRole.KAMIKAZE: "💣",
        PlayerRole.TWO_FACED: "🕴"
    }
    return emojis.get(role, "❓")

def get_role_name(role: PlayerRole) -> str:
    names = {
        PlayerRole.CIVILIAN: 'Мирний житель',
        PlayerRole.MAFIA: 'Мафія',
        PlayerRole.SHERIFF: 'Комісар Каттані',
        PlayerRole.DON: "Дон",
        PlayerRole.ADVOCATE: "Адвокат",
        PlayerRole.DOCTOR: 'Лікар',
        PlayerRole.MANIAC: 'Маніяк',
        PlayerRole.JUDGE: 'Молодший суддя',
        PlayerRole.LOVER: 'Коханка',
        PlayerRole.VAMPIRE: 'Вампір',
        PlayerRole.BUM: 'Безхатько',
        PlayerRole.ADMIRER: 'Шанувальниця',
        PlayerRole.SERGEANT: "Сержант",
        PlayerRole.GENERAL: 'Генерал',
        PlayerRole.LUCKY: 'Щасливчик',
        PlayerRole.WEREWOLF: 'Перевертень',
        PlayerRole.JOURNALIST: 'Журналіст',
        PlayerRole.KAMIKAZE: 'Камікадзе',
        PlayerRole.TWO_FACED: 'Дволикий'
    }
    return names.get(role, 'Невідома роль')

def get_role_description(role: PlayerRole) -> str:
    descriptions = {
        PlayerRole.CIVILIAN: 'Твоя роль — <b>👨🏼 Мирний житель!</b>\n\nУ тебе немає нічних здібностей, зате твій голос може відправити мафію на страту. Слухай інших і вирішуй, кому вірити.',
        PlayerRole.MAFIA: 'Твоя роль — <b>🤵 Мафія!</b>\n\nТи особистий раб дона, і його слово для тебе закон. Уночі разом із мафією обирай жертву, а вдень приховуй, на кого працюєш.',
        PlayerRole.DON: 'Твоя роль — <b>🤵🏻 Дон!</b>\n\nУ цьому місті всі тебе бояться. Ти головний у мафії, і останнє слово щодо нічної жертви за тобою.',
        PlayerRole.ADVOCATE: 'Твоя роль — <b>👨🏼\u200d💼 Адвокат!</b>\n\nТи працюєш на мафію. До біса кодекс — ти сила, ти закон. Уночі обери гравця й дай йому алібі. Удень його не можна буде стратити, а Коханка не зможе заблокувати його нічну дію. Одного й того самого гравця можна прикривати лише через ніч. Разом із мафією обирай нічну жертву.',
        PlayerRole.SHERIFF: 'Твоя роль — <b>🕵🏼 Комісар Каттані!</b>\n\nМісто чекає, що ти наведеш лад. Уночі перевір гравця на зв’язок із мафією або вистріли в того, кого вважаєш небезпечним.',
        PlayerRole.DOCTOR: 'Твоя роль — <b>👨🏼\u200d⚕️ Лікар!</b>\n\nТи виконуєш одну з найважливіших ролей у грі. Уночі від тебе залежить життя обраного гравця. Ти можеш врятувати його від убивства. Одного й того самого гравця можна лікувати лише через ніч.',
        PlayerRole.MANIAC: 'Твоя роль — <b>🔪 Маніяк!</b>\n\nТи сам вирішуєш, кому жити в цьому місті. Щоночі можеш убити гравця, а один раз за гру — натомість вилікувати себе. Твоя мета — залишитися віч-на-віч із будь-ким.',
        PlayerRole.JUDGE: 'Твоя роль — <b>🧑\u200d⚖️ Молодший суддя!</b>\n\nПершої ночі обери, кому служити: мирним чи мафії. Якщо не обереш, гра визначить сторону за підсумками ночі. Поки ти живий, за рівності голосів під час страти перемагає твоя сторона. Один раз за гру можеш скасувати страту.',
        PlayerRole.LOVER: 'Твоя роль — <b>💃 Коханка!</b>\n\nОдного візиту досить, щоб гравець пропустив нічний хід. Уночі обери, до кого піти. Удень цей гравець не зможе писати в чат і голосувати.',
        PlayerRole.VAMPIRE: 'Твоя роль — <b>🧛 Вампір!</b>\n\nТи працюєш на мафію. Уночі обирай, кого вкусити, щоб наступного дня проголосувати замість нього. Кусати можна через ніч. Разом із мафією обирай нічну жертву.',
        PlayerRole.BUM: 'Твоя роль — <b>🧙🏻 Безхатько!</b>\n\nЗавітай до будь-якого гравця по пляшку. Так ти можеш стати свідком убивства.',
        PlayerRole.ADMIRER: 'Твоя роль — <b>💘 Шанувальниця!</b>\n\nУночі обери гравця, якого хочеш урятувати. До одного й того самого гравця можна ходити лише через ніч. Якщо тебе вб’ють під час візиту, обраний гравець теж може загинути.',
        PlayerRole.SERGEANT: 'Твоя роль — <b>👮🏼 Сержант!</b>\n\nТи союзник комісара й знаєш, кого він перевіряє вночі. Якщо комісар загине, посядеш його місце й зможеш перевіряти гравців або стріляти.',
        PlayerRole.GENERAL: 'Твоя роль — <b>👨\u200d✈️ Генерал!</b>\n\nТи в команді комісара й бачиш його нічні дії. Поки комісар і сержант живі, тебе не можна вбити вночі. Удень твій голос рахується за два.',
        PlayerRole.LUCKY: 'Твоя роль — <b>🤞🏼 Щасливчик!</b>\n\nПершу спробу тебе вбити ти переживеш завдяки удачі. Далі допомагай мирним викрити мафію.',
        PlayerRole.WEREWOLF: 'Твоя роль — <b>🐺 Перевертень!</b>\n\nТвоя доля залежить від того, хто на тебе нападе. Якщо тебе вб’є мафія, перейдеш на її бік. Якщо комісар — станеш сержантом. Від руки Маніяка не врятуєшся.',
        PlayerRole.JOURNALIST: 'Твоя роль — <b>👩\u200d💻 Журналіст!</b>\n\nТи працюєш на мафію й розкриваєш для неї чужі таємниці. Уночі візьми інтерв’ю в гравця. Дізнаєшся його роль, якщо це Лікар або Коханка. Разом із мафією обирай нічну жертву.',
        PlayerRole.KAMIKAZE: 'Твоя роль — <b>💣 Камікадзе!</b>\n\nЯкщо мафія вб’є тебе вночі, підірвешся разом із нею. Якщо тебе стратять, зможеш забрати із собою мафіозі.',
        PlayerRole.TWO_FACED: 'Твоя роль — <b>🕴 Дволикий!</b>\n\nСпочатку ти не знаєш мафію, а вона не знає тебе. Уночі шукай її серед гравців. Поки не знайдеш, комісар вважає тебе мирним. Знайдеш — приєднаєшся до мафії й отримаєш власне нічне вбивство.'
    }

    return descriptions.get(role, 'Твою роль ще не визначено.')
async def send_roles_to_players(game: Game):
    delivered = 0
    failed_ids = []

    for player in game.players:
        if not player.role:
            logging.error(f"У гравця {player.first_name} немає ролі!")
            failed_ids.append(player.user_id)
            continue

        role_text = get_role_description(player.role)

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

            for attempt in range(3):
                try:
                    await bot.send_message(
                        player.user_id,
                        role_text,
                        reply_markup=group_keyboard,
                        parse_mode="HTML"
                    )
                    break
                except TelegramRetryAfter as e:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(e.retry_after)

            delivered += 1
            logging.info(f"Telegram підтвердив надсилання ролі гравцеві {player.user_id}")
            await asyncio.sleep(0.1)

        except Exception as e:
            error_msg = f"❌ Не вдалося надіслати повідомлення гравцеві {player.first_name}: {e}"
            logging.error(error_msg)
            failed_ids.append(player.user_id)

    logging.info(
        'Розсилка ролей у чаті %s: підтверджено %s із %s, помилки для ідентифікаторів %s',
        game.chat_id, delivered, len(game.players), failed_ids
    )

    await save_games(active_games)

