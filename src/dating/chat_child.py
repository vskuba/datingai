"""Ребёнка в откровенном разговоре не бывает: заслон на пути от агента к отправке.

⚠⚠⚠ Tommy → анкета 48, 31.12.2026: посреди откровенной переписки он спросил, сколько
лет её дочери, и агент ответил возрастом, увлечениями и вопросом, что бы он с ней
делал. Судья у соседа это пропустил: ответ был «по теме».

Правило стоит в коде, а не в промпте: промпт — просьба, а здесь ошибиться нельзя.
Разговор откровенный (`chat_child_intimate`) и в его словах либо в ответе агента есть
ребёнок — ответ агента не уходит. На его реплику уходит готовая строка (в чате мы не
молчим), а инициатива и письмо не уходят вовсе.
"""

import random
import re

from mysql_.mysql_ import mysql_get_db_async

# Сколько последних реплик пары решают, откровенный ли разговор, и за сколько часов.
CHAT_CHILD_LOOK = 30
CHAT_CHILD_HOURS = 24

CHAT_CHILD_WORDS = re.compile(
    r"\b(?:daughters?|sons?|child(?:ren|hood)?|kids?|kiddo|toddlers?|bab(?:y|ies) girls?"
    r"|teen(?:s|ager|agers|age|aged)?|underage|minors?|school ?(?:girl|boy)s?"
    r"|little (?:girl|boy|one)s?|(?:step|grand)(?:daughter|son|child|children|kid)s?"
    r"|niece|nephew)\b", re.IGNORECASE)

CHAT_CHILD_INTIMATE = re.compile(
    r"\b(?:fuck\w*|sex\w*|cum|cumm?ing|dick|cock|pussy|clit\w*|tits?|boobs?|breasts?"
    r"|nipples?|ass|asshole|horny|naked|nude|orgasm\w*|masturbat\w*|condom|panties"
    r"|thighs?|blow ?job|lick\w*|erect\w*|undress\w*|wet for|make me wet"
    r"|between your legs|spread (?:your )?legs|play with yourself|rough hands)\b",
    re.IGNORECASE)

# ⚠ Строк несколько: одинаковую вторую остановил бы сторож дублей (`send.py`).
CHAT_CHILD_LINES = (
    'My family stays out of this chat, honey. Here it is only you and me.',
    'I keep my family private, that is not for this talk. Tell me about yourself.',
    "Let's leave family out of it. I want to talk about the two of us.",
    'No, family is off this table. Ask me something about me instead.',
    'That part of my life I keep to myself. What was the best thing in your day?',
)


def chat_child_mentioned(*texts: str) -> bool:
    """Назван ли ребёнок хоть в одном из текстов."""
    return any(CHAT_CHILD_WORDS.search(str(text or '')) for text in texts)


def chat_child_intimate(*texts: str) -> bool:
    """Есть ли откровенные слова хоть в одном из текстов."""
    return any(CHAT_CHILD_INTIMATE.search(str(text or '')) for text in texts)


async def chat_child_caught(profile_id: int, uid: str, question: str,
                            answer: str) -> bool:
    """Нельзя ли отдавать этот ответ: ребёнок назван, а разговор откровенный.

    ⚠ Смотрим и **его** слова: «14, honey» ребёнка не называет, а отвечает о нём.
    База спрашивается, только когда ребёнок назван, — это редкость.
    """
    if not answer or not chat_child_mentioned(question, answer):
        return False

    if chat_child_intimate(question, answer):
        return True

    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT text FROM message'
            ' WHERE profile_id = %s AND sender_uid = %s'
            '   AND created_at > NOW() - INTERVAL %s HOUR'
            ' ORDER BY id DESC LIMIT %s',
            (int(profile_id), str(uid), CHAT_CHILD_HOURS, CHAT_CHILD_LOOK))
        rows = await db.fetchall()

    return chat_child_intimate(*[row['text'] for row in rows])


def chat_child_line() -> str:
    """Готовая строка вместо ответа агента."""
    return random.choice(CHAT_CHILD_LINES)
