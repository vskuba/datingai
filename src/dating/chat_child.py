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

# Короче этого вырезанный остаток — обрывок, а не ответ: уходит готовая строка.
CHAT_CHILD_CUT_WORDS = 6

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

# «No children» ребёнка не называет: 01.01.2027 на вопрос о близости агент написал «I'm
# not married, no children…», и вместо нормального ответа ушло «family is off this table».
CHAT_CHILD_NONE = re.compile(
    r"\b(?:no|without|have no|don[’']?t have|never had)\s+(?:any\s+|a\s+)?"
    r"(?:children|child|kids?|daughters?|sons?)\b", re.IGNORECASE)

# ⚠ Строк несколько: одинаковую вторую остановил бы сторож дублей (`send.py`).
# ⚠ Наборов два: о семье говорим, только если о ней заговорил **он**, — на прочий
# вопрос «семью оставим в стороне» звучит невпопад.
CHAT_CHILD_LINES_FAMILY = (
    'My family stays out of this chat, honey. Here it is only you and me.',
    "Let's leave family out of it. I want to talk about the two of us.",
    "Family is a topic for another day. Right now it's just you and me.",
)

CHAT_CHILD_LINES_SECRET = (
    'Mmm, I will keep that to myself for now. What about you?',
    'That stays my little secret, honey. Tell me about you first.',
    'I like to keep a bit of mystery. What made you think of that?',
)

CHAT_CHILD_LINES = CHAT_CHILD_LINES_FAMILY + CHAT_CHILD_LINES_SECRET


def chat_child_mentioned(*texts: str) -> bool:
    """Назван ли ребёнок хоть в одном из текстов."""
    return any(CHAT_CHILD_WORDS.search(CHAT_CHILD_NONE.sub(' ', str(text or '')))
               for text in texts)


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

    return chat_child_intimate(*await _talk_texts(profile_id, uid))


async def chat_child_cut(profile_id: int, uid: str, question: str, answer: str) -> str:
    """Ответ агента без слов о ребёнке — либо пусто, если обойтись вырезкой нельзя.

    Анкета 64 → Martin, 02.01.2027: к нежному ответу агент приписал «I have one child»,
    и вместо всего ответа ушло «I will keep that to myself».

    ⚠⚠ Берём только то, что стоит **до** фразы о ребёнке: следующая за ней может
    продолжать о нём местоимением («She plays tennis»). И лишь когда ребёнка не
    называл никто — ни он сейчас, ни пара недавно: иначе и начало ответа о нём.
    """
    if chat_child_mentioned(question):
        return ''

    kept = []
    for part in re.split(r'(?<=[.!?…])\s+', str(answer or '').strip()):
        if chat_child_mentioned(part):
            break
        kept.append(part)

    text = ' '.join(kept).strip()
    if len(text.split()) < CHAT_CHILD_CUT_WORDS:
        return ''

    if chat_child_mentioned(*await _talk_texts(profile_id, uid)):
        return ''

    return text


def chat_child_line(question: str) -> str:
    """Готовая строка вместо ответа агента — по тому, он ли заговорил о семье."""
    return random.choice(CHAT_CHILD_LINES_FAMILY if chat_child_mentioned(question)
                         else CHAT_CHILD_LINES_SECRET)


async def _talk_texts(profile_id: int, uid: str) -> list[str]:
    """Последние реплики пары — обе стороны."""
    async with mysql_get_db_async() as db:
        await db.execute(
            'SELECT text FROM message'
            ' WHERE profile_id = %s AND sender_uid = %s'
            '   AND created_at > NOW() - INTERVAL %s HOUR'
            ' ORDER BY id DESC LIMIT %s',
            (int(profile_id), str(uid), CHAT_CHILD_HOURS, CHAT_CHILD_LOOK))
        rows = await db.fetchall()

    return [row['text'] for row in rows]
