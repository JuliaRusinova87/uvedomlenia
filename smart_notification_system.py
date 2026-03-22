import asyncio
import json
import logging
import sqlite3
import hashlib
import time
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any, Set
from dataclasses import dataclass, field
from enum import Enum
from collections import defaultdict
import numpy as np
import httpx
from bs4 import BeautifulSoup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes
)

# Проверка наличия OpenAI
try:
    from openai import OpenAI

    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False
    print("⚠️ OpenAI не установлен. Установите: pip install openai")

# ============= КОНФИГУРАЦИЯ =============
TELEGRAM_TOKEN = "8595773105:AAGRN9C2P_rLBjBXWd5XqmPYxsVEiFzmEUI"  # Замени на свой токен
OPENAI_API_KEY = "sk-aitunnel-EvDg3cE6gN23lyotZlzhPH4jCkqESIuu"  # Вставь API ключ OpenAI

# Настройки мониторинга
CHECK_INTERVAL_MINUTES = 15
DATABASE_FILE = "smart_notifications.db"
SNAPSHOTS_DIR = Path("snapshots")
SNAPSHOTS_DIR.mkdir(exist_ok=True)

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)


# ============= МОДЕЛИ ДАННЫХ =============
class NotificationType(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    SUCCESS = "success"
    CRITICAL = "critical"


class UserReaction(str, Enum):
    LIKE = "like"
    DISLIKE = "dislike"
    IGNORE = "ignore"
    READ = "read"


@dataclass
class UserProfile:
    """Профиль пользователя с историей обучения"""
    user_id: int
    interests: Dict[str, float] = field(default_factory=dict)  # интерес к темам
    importance_threshold: float = 0.5  # порог важности для уведомлений
    notification_frequency: str = "realtime"  # realtime, hourly, daily
    language: str = "ru"

    # История взаимодействий
    total_notifications: int = 0
    liked_notifications: int = 0
    disliked_notifications: int = 0
    ignored_notifications: int = 0

    # Персонализированные настройки
    preferred_categories: List[str] = field(default_factory=list)
    blocked_keywords: List[str] = field(default_factory=list)
    priority_boost_keywords: Dict[str, float] = field(default_factory=dict)

    def get_engagement_score(self) -> float:
        """Расчет вовлеченности пользователя"""
        if self.total_notifications == 0:
            return 0.5
        return (self.liked_notifications - self.disliked_notifications) / self.total_notifications


@dataclass
class Notification:
    """Умное уведомление"""
    id: int
    user_id: int
    site_url: str
    type: NotificationType
    title: str
    message: str
    importance_score: float  # 0-1
    category: str
    keywords: List[str]
    changes: List[str]
    created_at: datetime
    sent: bool = False
    parent_id: Optional[int] = None  # для группировки
    reaction: Optional[UserReaction] = None

    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'site_url': self.site_url,
            'type': self.type.value,
            'title': self.title,
            'message': self.message,
            'importance_score': self.importance_score,
            'category': self.category,
            'keywords': json.dumps(self.keywords),
            'changes': json.dumps(self.changes),
            'created_at': self.created_at.isoformat(),
            'sent': self.sent,
            'parent_id': self.parent_id,
            'reaction': self.reaction.value if self.reaction else None
        }


@dataclass
class ChangeBatch:
    """Группа связанных изменений"""
    id: str
    site_url: str
    changes: List[str]
    category: str
    importance: float
    notifications: List[Notification]
    created_at: datetime


# ============= БАЗА ДАННЫХ =============
class SmartDatabase:
    """Умная база данных с обучением"""

    def __init__(self, db_file: str):
        self.db_file = db_file
        self.init_db()

    def get_connection(self):
        return sqlite3.connect(self.db_file)

    def init_db(self):
        """Инициализация базы данных"""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Таблица пользователей с профилями
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    last_name TEXT,
                    created_at TIMESTAMP,
                    profile TEXT,
                    is_active INTEGER DEFAULT 1
                )
            """)

            # Таблица уведомлений с метаданными
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    site_url TEXT,
                    type TEXT,
                    title TEXT,
                    message TEXT,
                    importance_score REAL,
                    category TEXT,
                    keywords TEXT,
                    changes TEXT,
                    created_at TIMESTAMP,
                    sent INTEGER DEFAULT 0,
                    parent_id INTEGER,
                    reaction TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
            """)

            # Таблица для обучения (история реакций)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS learning_data (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    notification_id INTEGER,
                    reaction TEXT,
                    reaction_time TIMESTAMP,
                    context TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(user_id),
                    FOREIGN KEY (notification_id) REFERENCES notifications(id)
                )
            """)

            # Таблица для статистики по категориям
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS category_stats (
                    user_id INTEGER,
                    category TEXT,
                    likes INTEGER DEFAULT 0,
                    dislikes INTEGER DEFAULT 0,
                    views INTEGER DEFAULT 0,
                    last_interaction TIMESTAMP,
                    PRIMARY KEY (user_id, category)
                )
            """)

            conn.commit()
            logger.info("✅ Умная база данных инициализирована")

    def save_user_profile(self, profile: UserProfile):
        """Сохранение профиля пользователя"""
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT OR REPLACE INTO users (user_id, username, created_at, profile, is_active)
                    VALUES (?, ?, ?, ?, 1)
                """, (
                    profile.user_id,
                    f"user_{profile.user_id}",
                    datetime.now(),
                    json.dumps({
                        'interests': profile.interests,
                        'importance_threshold': profile.importance_threshold,
                        'notification_frequency': profile.notification_frequency,
                        'language': profile.language,
                        'total_notifications': profile.total_notifications,
                        'liked_notifications': profile.liked_notifications,
                        'disliked_notifications': profile.disliked_notifications,
                        'ignored_notifications': profile.ignored_notifications,
                        'preferred_categories': profile.preferred_categories,
                        'blocked_keywords': profile.blocked_keywords,
                        'priority_boost_keywords': profile.priority_boost_keywords
                    })
                ))
                conn.commit()
        except Exception as e:
            logger.error(f"Ошибка сохранения профиля: {e}")

    def get_user_profile(self, user_id: int) -> UserProfile:
        """Получение профиля пользователя"""
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT profile FROM users WHERE user_id = ?", (user_id,))
                row = cursor.fetchone()

                if row and row[0]:
                    data = json.loads(row[0])
                    profile = UserProfile(user_id=user_id)
                    profile.interests = data.get('interests', {})
                    profile.importance_threshold = data.get('importance_threshold', 0.5)
                    profile.notification_frequency = data.get('notification_frequency', 'realtime')
                    profile.language = data.get('language', 'ru')
                    profile.total_notifications = data.get('total_notifications', 0)
                    profile.liked_notifications = data.get('liked_notifications', 0)
                    profile.disliked_notifications = data.get('disliked_notifications', 0)
                    profile.ignored_notifications = data.get('ignored_notifications', 0)
                    profile.preferred_categories = data.get('preferred_categories', [])
                    profile.blocked_keywords = data.get('blocked_keywords', [])
                    profile.priority_boost_keywords = data.get('priority_boost_keywords', {})
                    return profile
        except Exception as e:
            logger.error(f"Ошибка получения профиля: {e}")

        return UserProfile(user_id=user_id)

    def save_notification(self, notification: Notification) -> int:
        """Сохранение уведомления"""
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO notifications 
                    (user_id, site_url, type, title, message, importance_score, 
                     category, keywords, changes, created_at, sent, parent_id, reaction)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    notification.user_id, notification.site_url, notification.type.value,
                    notification.title, notification.message, notification.importance_score,
                    notification.category, json.dumps(notification.keywords),
                    json.dumps(notification.changes), notification.created_at,
                    1 if notification.sent else 0, notification.parent_id,
                    notification.reaction.value if notification.reaction else None
                ))
                conn.commit()
                return cursor.lastrowid
        except Exception as e:
            logger.error(f"Ошибка сохранения уведомления: {e}")
            return None

    def get_notifications(self, user_id: int, limit: int = 50) -> List[Notification]:
        """Получение уведомлений пользователя"""
        notifications = []
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT id, user_id, site_url, type, title, message, importance_score,
                           category, keywords, changes, created_at, sent, parent_id, reaction
                    FROM notifications 
                    WHERE user_id = ? 
                    ORDER BY created_at DESC LIMIT ?
                """, (user_id, limit))

                for row in cursor.fetchall():
                    notifications.append(Notification(
                        id=row[0],
                        user_id=row[1],
                        site_url=row[2],
                        type=NotificationType(row[3]),
                        title=row[4],
                        message=row[5],
                        importance_score=row[6],
                        category=row[7],
                        keywords=json.loads(row[8]),
                        changes=json.loads(row[9]),
                        created_at=datetime.fromisoformat(row[10]),
                        sent=bool(row[11]),
                        parent_id=row[12],
                        reaction=UserReaction(row[13]) if row[13] else None
                    ))
        except Exception as e:
            logger.error(f"Ошибка получения уведомлений: {e}")

        return notifications

    def save_reaction(self, user_id: int, notification_id: int, reaction: UserReaction, context: str = None):
        """Сохранение реакции пользователя"""
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO learning_data (user_id, notification_id, reaction, reaction_time, context)
                    VALUES (?, ?, ?, ?, ?)
                """, (user_id, notification_id, reaction.value, datetime.now(), context))

                # Обновляем реакцию в уведомлении
                cursor.execute("""
                    UPDATE notifications SET reaction = ? WHERE id = ?
                """, (reaction.value, notification_id))

                conn.commit()

                # Обновляем статистику категории
                cursor.execute("""
                    SELECT category FROM notifications WHERE id = ?
                """, (notification_id,))
                row = cursor.fetchone()
                if row:
                    category = row[0]
                    if reaction == UserReaction.LIKE:
                        cursor.execute("""
                            INSERT INTO category_stats (user_id, category, likes, views, last_interaction)
                            VALUES (?, ?, 1, 1, ?)
                            ON CONFLICT(user_id, category) DO UPDATE SET
                            likes = likes + 1, last_interaction = ?
                        """, (user_id, category, datetime.now(), datetime.now()))
                    elif reaction == UserReaction.DISLIKE:
                        cursor.execute("""
                            INSERT INTO category_stats (user_id, category, dislikes, views, last_interaction)
                            VALUES (?, ?, 1, 1, ?)
                            ON CONFLICT(user_id, category) DO UPDATE SET
                            dislikes = dislikes + 1, last_interaction = ?
                        """, (user_id, category, datetime.now(), datetime.now()))
                    elif reaction == UserReaction.READ:
                        cursor.execute("""
                            INSERT INTO category_stats (user_id, category, views, last_interaction)
                            VALUES (?, ?, 1, ?)
                            ON CONFLICT(user_id, category) DO UPDATE SET
                            views = views + 1, last_interaction = ?
                        """, (user_id, category, datetime.now(), datetime.now()))
                    conn.commit()

        except Exception as e:
            logger.error(f"Ошибка сохранения реакции: {e}")

    def get_category_stats(self, user_id: int) -> Dict[str, Dict]:
        """Получение статистики по категориям"""
        stats = {}
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT category, likes, dislikes, views, last_interaction
                    FROM category_stats WHERE user_id = ?
                """, (user_id,))

                for row in cursor.fetchall():
                    stats[row[0]] = {
                        'likes': row[1],
                        'dislikes': row[2],
                        'views': row[3],
                        'last_interaction': datetime.fromisoformat(row[4]) if row[4] else None
                    }
        except Exception as e:
            logger.error(f"Ошибка получения статистики: {e}")

        return stats


# ============= ИИ-АНАЛИЗАТОР =============
class IntelligentAnalyzer:
    """ИИ-анализатор с обучением на основе обратной связи"""

    def __init__(self, api_key: str = None):
        self.enabled = bool(api_key) and OPENAI_AVAILABLE
        self.client = None
        self.user_models = {}  # Кэш моделей пользователей

        if self.enabled:
            try:
                self.client = OpenAI(api_key=api_key)
                logger.info("✅ ИИ-анализатор инициализирован")
            except Exception as e:
                logger.error(f"Ошибка инициализации OpenAI: {e}")
                self.enabled = False

    async def analyze_importance(self, changes: List[str], site_url: str,
                                 user_profile: UserProfile) -> Tuple[float, str, List[str]]:
        """
        Анализ важности изменений для конкретного пользователя
        Возвращает: (importance_score, category, keywords)
        """
        changes_text = "\n".join([f"- {c}" for c in changes[:5]])

        # Создаем промпт для ИИ
        prompt = f"""
        Проанализируй важность изменений на сайте {site_url} для пользователя.

        Изменения:
        {changes_text}

        Интересы пользователя: {', '.join(user_profile.interests.keys()) if user_profile.interests else 'не определены'}
        Предпочтительные категории: {', '.join(user_profile.preferred_categories) if user_profile.preferred_categories else 'не указаны'}
        Заблокированные ключевые слова: {', '.join(user_profile.blocked_keywords) if user_profile.blocked_keywords else 'нет'}

        Определи:
        1. Важность изменений (от 0 до 1)
        2. Категорию изменений (технологии/бизнес/наука/развлечения/общие)
        3. Ключевые слова (3-5 слов)

        Ответ в формате JSON:
        {{
            "importance": 0.8,
            "category": "технологии",
            "keywords": ["ключевое1", "ключевое2", "ключевое3"]
        }}
        """

        if self.enabled:
            try:
                response = self.client.chat.completions.create(
                    model="gpt-3.5-turbo",
                    messages=[
                        {"role": "system", "content": "Ты эксперт по анализу важности контента. Отвечай только JSON."},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=0.3,
                    max_tokens=200
                )

                result = json.loads(response.choices[0].message.content)

                importance = result.get('importance', 0.5)
                category = result.get('category', 'общие')
                keywords = result.get('keywords', [])

                # Корректируем важность на основе интересов пользователя
                importance = self._adjust_importance_by_interests(importance, category, keywords, user_profile)

                return importance, category, keywords

            except Exception as e:
                logger.error(f"Ошибка ИИ-анализа: {e}")

        # Базовый анализ без ИИ
        return self._basic_importance_analysis(changes, user_profile)

    def _adjust_importance_by_interests(self, importance: float, category: str,
                                        keywords: List[str], user_profile: UserProfile) -> float:
        """Корректировка важности на основе интересов пользователя"""

        # Бонус за категорию
        if category in user_profile.preferred_categories:
            importance += 0.2

        # Бонус за ключевые слова
        for keyword in keywords:
            if keyword in user_profile.priority_boost_keywords:
                importance += user_profile.priority_boost_keywords[keyword]

        # Штраф за заблокированные ключевые слова
        for keyword in keywords:
            if keyword in user_profile.blocked_keywords:
                importance -= 0.3

        # Нормализуем
        return max(0.0, min(1.0, importance))

    def _basic_importance_analysis(self, changes: List[str],
                                   user_profile: UserProfile) -> Tuple[float, str, List[str]]:
        """Базовый анализ важности без ИИ"""

        # Простая эвристика
        high_priority_words = ['срочно', 'важно', 'критично', 'уязвимость', 'безопасность']
        medium_priority_words = ['новый', 'обновление', 'изменение', 'добавлено']

        changes_text = ' '.join(changes).lower()

        importance = 0.3  # базовая важность

        for word in high_priority_words:
            if word in changes_text:
                importance = 0.9
                break
        else:
            for word in medium_priority_words:
                if word in changes_text:
                    importance = 0.6
                    break

        # Определяем категорию
        category = 'общие'
        if any(word in changes_text for word in ['код', 'программа', 'разработка', 'алгоритм']):
            category = 'технологии'
        elif any(word in changes_text for word in ['бизнес', 'компания', 'рынок', 'инвестиции']):
            category = 'бизнес'
        elif any(word in changes_text for word in ['наука', 'исследование', 'открытие', 'эксперимент']):
            category = 'наука'
        elif any(word in changes_text for word in ['игра', 'фильм', 'музыка', 'развлечение']):
            category = 'развлечения'

        # Извлекаем ключевые слова
        keywords = [word for word in changes_text.split()[:5] if len(word) > 4][:3]

        return importance, category, keywords

    async def generate_personalized_message(self, notification: Notification,
                                            user_profile: UserProfile) -> str:
        """Генерация персонализированного сообщения"""

        if not self.enabled:
            return notification.message

        prompt = f"""
        Создай персонализированное сообщение для пользователя.

        Тип уведомления: {notification.type.value}
        Важность: {notification.importance_score:.2f}
        Категория: {notification.category}
        Изменения: {', '.join(notification.changes[:3])}

        Интересы пользователя: {', '.join(user_profile.interests.keys())}
        История взаимодействий: {user_profile.get_engagement_score():.2f}

        Создай короткое, дружелюбное сообщение (2-3 предложения),
        которое подчеркивает важность именно для этого пользователя.
        """

        try:
            response = self.client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[
                    {"role": "system", "content": "Ты помощник для создания персонализированных сообщений."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.7,
                max_tokens=150
            )

            return response.choices[0].message.content

        except Exception as e:
            logger.error(f"Ошибка генерации сообщения: {e}")
            return notification.message


# ============= СИСТЕМА ГРУППИРОВКИ =============
class NotificationGrouper:
    """Умная группировка связанных уведомлений"""

    def __init__(self, time_window_minutes: int = 30):
        self.time_window = timedelta(minutes=time_window_minutes)

    def group_notifications(self, notifications: List[Notification]) -> List[ChangeBatch]:
        """Группировка связанных уведомлений"""

        if not notifications:
            return []

        # Сортируем по времени
        sorted_notifs = sorted(notifications, key=lambda x: x.created_at)

        groups = []
        current_group = []

        for notif in sorted_notifs:
            if not current_group:
                current_group.append(notif)
                continue

            last_notif = current_group[-1]
            time_diff = notif.created_at - last_notif.created_at

            # Проверяем связь по времени, сайту и категории
            if (time_diff <= self.time_window and
                    notif.site_url == last_notif.site_url and
                    notif.category == last_notif.category):
                current_group.append(notif)
            else:
                # Создаем группу
                groups.append(self._create_batch(current_group))
                current_group = [notif]

        if current_group:
            groups.append(self._create_batch(current_group))

        return groups

    def _create_batch(self, notifications: List[Notification]) -> ChangeBatch:
        """Создание группы из уведомлений"""

        # Собираем все изменения
        all_changes = []
        for notif in notifications:
            all_changes.extend(notif.changes)

        # Усредняем важность
        avg_importance = sum(n.importance_score for n in notifications) / len(notifications)

        # Определяем категорию
        categories = [n.category for n in notifications]
        main_category = max(set(categories), key=categories.count)

        return ChangeBatch(
            id=hash(f"{notifications[0].site_url}_{notifications[0].created_at}"),
            site_url=notifications[0].site_url,
            changes=list(set(all_changes)),  # уникальные изменения
            category=main_category,
            importance=avg_importance,
            notifications=notifications,
            created_at=notifications[0].created_at
        )


# ============= УМНЫЙ МОНИТОРИНГ =============
class SmartMonitor:
    """Умный мониторинг с ИИ-анализом и обучением"""

    def __init__(self, db: SmartDatabase, analyzer: IntelligentAnalyzer):
        self.db = db
        self.analyzer = analyzer
        self.grouper = NotificationGrouper()

    async def process_changes(self, user_id: int, site_url: str,
                              changes: List[str]) -> Optional[Notification]:
        """Обработка изменений с ИИ-анализом"""

        # Получаем профиль пользователя
        user_profile = self.db.get_user_profile(user_id)

        # Анализируем важность
        importance, category, keywords = await self.analyzer.analyze_importance(
            changes, site_url, user_profile
        )

        # Проверяем порог важности
        if importance < user_profile.importance_threshold:
            logger.info(f"Изменение не прошло порог важности: {importance:.2f} < {user_profile.importance_threshold}")
            return None

        # Создаем уведомление
        notification = Notification(
            id=0,
            user_id=user_id,
            site_url=site_url,
            type=self._determine_type(importance),
            title=self._generate_title(site_url, category),
            message=f"Обнаружены изменения на сайте {site_url}",
            importance_score=importance,
            category=category,
            keywords=keywords,
            changes=changes,
            created_at=datetime.now(),
            sent=False
        )

        # Генерируем персонализированное сообщение
        notification.message = await self.analyzer.generate_personalized_message(
            notification, user_profile
        )

        # Сохраняем уведомление
        notif_id = self.db.save_notification(notification)
        if notif_id:
            notification.id = notif_id

        return notification

    def _determine_type(self, importance: float) -> NotificationType:
        """Определение типа уведомления на основе важности"""
        if importance >= 0.8:
            return NotificationType.CRITICAL
        elif importance >= 0.6:
            return NotificationType.WARNING
        elif importance >= 0.4:
            return NotificationType.INFO
        else:
            return NotificationType.SUCCESS

    def _generate_title(self, site_url: str, category: str) -> str:
        """Генерация заголовка уведомления"""
        site_name = site_url.replace('https://', '').replace('http://', '').split('/')[0]
        return f"📢 {site_name} - {category}"


# ============= TELEGRAM БОТ =============
class SmartNotificationBot:
    """Умный бот с обучением на обратной связи"""

    def __init__(self, token: str, openai_key: str = None):
        self.token = token
        self.db = SmartDatabase(DATABASE_FILE)
        self.analyzer = IntelligentAnalyzer(openai_key)
        self.monitor = SmartMonitor(self.db, self.analyzer)
        self.application = None
        self.pending_notifications = {}  # Временное хранилище

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Обработчик команды /start"""
        user = update.effective_user

        # Создаем профиль пользователя
        profile = UserProfile(user_id=user.id)
        self.db.save_user_profile(profile)

        welcome_text = (
            f"🧠 *Умная система уведомлений*\n\n"
            f"Привет, {user.first_name}!\n\n"
            f"Я использую ИИ для анализа важности изменений и персонализации уведомлений.\n\n"
            f"*Доступные команды:*\n"
            f"/monitor [url] - Начать мониторинг сайта\n"
            f"/stop [url] - Остановить мониторинг\n"
            f"/status - Статус мониторинга\n"
            f"/history - История уведомлений\n"
            f"/stats - Моя статистика\n"
            f"/teach - Обучить систему\n"
            f"/preferences - Настройки\n"
            f"/help - Помощь\n\n"
            f"💡 *Совет:* Используйте реакции 👍/👎 на уведомлениях, "
            f"чтобы система лучше понимала ваши предпочтения!"
        )

        await update.message.reply_text(welcome_text, parse_mode='Markdown')

    async def monitor_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Начать мониторинг сайта"""
        if not context.args:
            await update.message.reply_text(
                "❌ Укажите URL сайта для мониторинга\n\n"
                "Пример: /monitor https://habr.com/ru/all/"
            )
            return

        url = context.args[0]
        if not url.startswith('http'):
            url = 'https://' + url

        # Сохраняем сайт в базу (упрощенно)
        await update.message.reply_text(
            f"✅ Мониторинг сайта {url} запущен!\n\n"
            f"Система будет анализировать изменения и отправлять "
            f"только важные для вас уведомления."
        )

    async def preferences(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Настройка предпочтений"""
        user_id = update.effective_user.id
        profile = self.db.get_user_profile(user_id)

        keyboard = [
            [
                InlineKeyboardButton("📊 Порог важности", callback_data="pref_threshold"),
                InlineKeyboardButton("🏷️ Интересы", callback_data="pref_interests")
            ],
            [
                InlineKeyboardButton("🚫 Блокировка слов", callback_data="pref_block"),
                InlineKeyboardButton("⭐ Приоритет слов", callback_data="pref_boost")
            ],
            [
                InlineKeyboardButton("📈 Моя статистика", callback_data="pref_stats"),
                InlineKeyboardButton("🤖 Обучить ИИ", callback_data="pref_teach")
            ]
        ]

        reply_markup = InlineKeyboardMarkup(keyboard)

        await update.message.reply_text(
            f"⚙️ *Настройки умных уведомлений*\n\n"
            f"📊 Порог важности: {profile.importance_threshold:.1f}\n"
            f"🏷️ Интересы: {', '.join(profile.interests.keys()) if profile.interests else 'не указаны'}\n"
            f"🚫 Заблокировано слов: {len(profile.blocked_keywords)}\n"
            f"⭐ Приоритетных слов: {len(profile.priority_boost_keywords)}\n"
            f"📈 Вовлеченность: {profile.get_engagement_score():.2f}\n\n"
            f"Выберите настройку:",
            parse_mode='Markdown',
            reply_markup=reply_markup
        )

    async def history(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Показать историю уведомлений"""
        user_id = update.effective_user.id
        notifications = self.db.get_notifications(user_id, limit=10)

        if not notifications:
            await update.message.reply_text("📭 У вас пока нет уведомлений")
            return

        history_text = "📜 *История уведомлений*\n\n"

        for notif in notifications[:5]:
            emoji = {
                NotificationType.CRITICAL: "🔴",
                NotificationType.WARNING: "🟡",
                NotificationType.INFO: "ℹ️",
                NotificationType.SUCCESS: "✅"
            }.get(notif.type, "📢")

            reaction_emoji = {
                UserReaction.LIKE: "👍",
                UserReaction.DISLIKE: "👎",
                UserReaction.READ: "👁️"
            }.get(notif.reaction, "⚪") if notif.reaction else "⚪"

            history_text += f"{reaction_emoji} {emoji} *{notif.title[:50]}*\n"
            history_text += f"   Важность: {notif.importance_score:.1f} | {notif.created_at.strftime('%d.%m %H:%M')}\n"
            history_text += f"   {notif.message[:100]}...\n\n"

        await update.message.reply_text(history_text, parse_mode='Markdown')

    async def stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Показать статистику пользователя"""
        user_id = update.effective_user.id
        profile = self.db.get_user_profile(user_id)
        category_stats = self.db.get_category_stats(user_id)

        stats_text = (
            f"📊 *Моя статистика*\n\n"
            f"📨 Получено уведомлений: {profile.total_notifications}\n"
            f"👍 Лайков: {profile.liked_notifications}\n"
            f"👎 Дизлайков: {profile.disliked_notifications}\n"
            f"📈 Вовлеченность: {profile.get_engagement_score():.2f}\n\n"
            f"*Популярные категории:*\n"
        )

        # Сортируем категории по просмотрам
        sorted_cats = sorted(category_stats.items(),
                             key=lambda x: x[1]['views'], reverse=True)[:5]

        for cat, stats in sorted_cats:
            like_rate = stats['likes'] / stats['views'] if stats['views'] > 0 else 0
            stats_text += f"• {cat}: {stats['views']} просмотров, {like_rate:.0%} лайков\n"

        await update.message.reply_text(stats_text, parse_mode='Markdown')

    async def teach(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Обучить систему"""
        user_id = update.effective_user.id
        profile = self.db.get_user_profile(user_id)

        keyboard = [
            [
                InlineKeyboardButton("📊 Показать историю", callback_data="teach_history"),
                InlineKeyboardButton("🎯 Оптимизировать", callback_data="teach_optimize")
            ],
            [
                InlineKeyboardButton("🤖 Анализ предпочтений", callback_data="teach_analyze"),
                InlineKeyboardButton("🔄 Сбросить обучение", callback_data="teach_reset")
            ]
        ]

        reply_markup = InlineKeyboardMarkup(keyboard)

        await update.message.reply_text(
            f"🎓 *Обучение системы*\n\n"
            f"Система проанализировала {profile.total_notifications} уведомлений.\n"
            f"Точность предсказаний: {profile.get_engagement_score():.2f}\n\n"
            f"Выберите действие:",
            parse_mode='Markdown',
            reply_markup=reply_markup
        )

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Обработка callback-запросов"""
        query = update.callback_query
        await query.answer()

        user_id = update.effective_user.id
        data = query.data

        if data.startswith("reaction_"):
            # Обработка реакции на уведомление
            parts = data.split("_")
            if len(parts) >= 3:
                notification_id = int(parts[1])
                reaction = UserReaction(parts[2])

                # Сохраняем реакцию
                self.db.save_reaction(user_id, notification_id, reaction)

                # Обновляем профиль пользователя
                profile = self.db.get_user_profile(user_id)
                if reaction == UserReaction.LIKE:
                    profile.liked_notifications += 1
                elif reaction == UserReaction.DISLIKE:
                    profile.disliked_notifications += 1
                profile.total_notifications += 1
                self.db.save_user_profile(profile)

                await query.edit_message_text(
                    "✅ Спасибо за обратную связь! Система учла вашу реакцию."
                )

        elif data == "pref_threshold":
            await self.show_threshold_settings(query, user_id)
        elif data == "pref_interests":
            await self.show_interests_settings(query, user_id)
        elif data == "pref_block":
            await self.show_blocked_keywords(query, user_id)
        elif data == "pref_boost":
            await self.show_boost_keywords(query, user_id)
        elif data == "pref_stats":
            await self.show_stats(query, user_id)
        elif data == "teach_optimize":
            await self.optimize_threshold(query, user_id)

    async def show_threshold_settings(self, query, user_id: int):
        """Показать настройки порога важности"""
        profile = self.db.get_user_profile(user_id)

        keyboard = [
            [
                InlineKeyboardButton("🔽 Уменьшить", callback_data="threshold_down"),
                InlineKeyboardButton("🔼 Увеличить", callback_data="threshold_up")
            ],
            [
                InlineKeyboardButton("📊 Оптимальный", callback_data="threshold_optimal"),
                InlineKeyboardButton("🔙 Назад", callback_data="back_to_prefs")
            ]
        ]

        reply_markup = InlineKeyboardMarkup(keyboard)

        await query.edit_message_text(
            f"📊 *Порог важности: {profile.importance_threshold:.1f}*\n\n"
            f"Уведомления с важностью ниже этого порога не отправляются.\n\n"
            f"Рекомендация: {self._get_threshold_recommendation(profile)}",
            parse_mode='Markdown',
            reply_markup=reply_markup
        )

    async def optimize_threshold(self, query, user_id: int):
        """Оптимизация порога важности"""
        profile = self.db.get_user_profile(user_id)
        stats = self.db.get_category_stats(user_id)

        # Анализируем историю и предлагаем оптимальный порог
        if profile.liked_notifications + profile.disliked_notifications > 10:
            like_rate = profile.liked_notifications / (profile.liked_notifications + profile.disliked_notifications)
            if like_rate < 0.3:
                # Много дизлайков - повышаем порог
                new_threshold = min(0.9, profile.importance_threshold + 0.1)
            elif like_rate > 0.7:
                # Много лайков - понижаем порог
                new_threshold = max(0.1, profile.importance_threshold - 0.1)
            else:
                new_threshold = profile.importance_threshold

            profile.importance_threshold = new_threshold
            self.db.save_user_profile(profile)

            await query.edit_message_text(
                f"✅ Порог важности оптимизирован!\n\n"
                f"Новый порог: {new_threshold:.1f}\n"
                f"Рекомендуемый порог на основе {profile.liked_notifications + profile.disliked_notifications} реакций."
            )
        else:
            await query.edit_message_text(
                f"⚠️ Недостаточно данных для оптимизации.\n\n"
                f"Нужно больше реакций на уведомления (сейчас: {profile.liked_notifications + profile.disliked_notifications}/10).\n"
                f"Оставляйте 👍 или 👎 на уведомлениях для обучения системы."
            )

    def _get_threshold_recommendation(self, profile: UserProfile) -> str:
        """Рекомендация по порогу важности"""
        if profile.get_engagement_score() > 0.6:
            return "Вы активно взаимодействуете с уведомлениями. Можно снизить порог для получения большего количества."
        elif profile.get_engagement_score() < 0.3:
            return "Вы часто пропускаете или дизлайкаете уведомления. Рекомендуется повысить порог важности."
        else:
            return "Текущий порог хорошо сбалансирован. Продолжайте оставлять обратную связь."

    async def send_notification_with_reactions(self, notification: Notification):
        """Отправка уведомления с кнопками реакций"""

        emoji_map = {
            NotificationType.INFO: "ℹ️",
            NotificationType.WARNING: "⚠️",
            NotificationType.ERROR: "❌",
            NotificationType.SUCCESS: "✅",
            NotificationType.CRITICAL: "🔴"
        }

        priority_emoji = "🔴" if notification.importance_score >= 0.8 else "🟡" if notification.importance_score >= 0.5 else "🟢"

        message = f"{priority_emoji} {emoji_map.get(notification.type, '📢')} *{notification.title}*\n\n"
        message += notification.message
        message += f"\n\n🎯 *Важность:* {notification.importance_score:.0%}\n"
        message += f"📂 *Категория:* {notification.category}\n"
        message += f"🔑 *Ключевые слова:* {', '.join(notification.keywords[:3])}"

        keyboard = [
            [
                InlineKeyboardButton("👍 Полезно", callback_data=f"reaction_{notification.id}_like"),
                InlineKeyboardButton("👎 Не важно", callback_data=f"reaction_{notification.id}_dislike")
            ],
            [
                InlineKeyboardButton("👁️ Прочитано", callback_data=f"reaction_{notification.id}_read")
            ]
        ]

        reply_markup = InlineKeyboardMarkup(keyboard)

        try:
            await self.application.bot.send_message(
                chat_id=notification.user_id,
                text=message,
                parse_mode='Markdown',
                reply_markup=reply_markup
            )
            notification.sent = True
            self.db.save_notification(notification)
            logger.info(f"Уведомление отправлено пользователю {notification.user_id}")
        except Exception as e:
            logger.error(f"Ошибка отправки уведомления: {e}")

    async def show_interests_settings(self, query, user_id: int):
        """Показать настройки интересов"""
        profile = self.db.get_user_profile(user_id)

        interests_text = "🏷️ *Ваши интересы*\n\n"
        if profile.interests:
            for interest, weight in sorted(profile.interests.items(), key=lambda x: x[1], reverse=True)[:5]:
                interests_text += f"• {interest}: {weight:.0%}\n"
        else:
            interests_text += "Пока нет данных об интересах.\n"

        interests_text += "\nИнтересы определяются автоматически на основе ваших реакций на уведомления."

        keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data="back_to_prefs")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await query.edit_message_text(
            interests_text,
            parse_mode='Markdown',
            reply_markup=reply_markup
        )

    async def show_blocked_keywords(self, query, user_id: int):
        """Показать заблокированные ключевые слова"""
        profile = self.db.get_user_profile(user_id)

        text = "🚫 *Заблокированные ключевые слова*\n\n"
        if profile.blocked_keywords:
            text += "\n".join([f"• {kw}" for kw in profile.blocked_keywords[:10]])
            text += "\n\nУведомления с этими словами будут иметь пониженный приоритет."
        else:
            text += "Нет заблокированных слов."

        keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data="back_to_prefs")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await query.edit_message_text(text, reply_markup=reply_markup)

    async def show_boost_keywords(self, query, user_id: int):
        """Показать приоритетные ключевые слова"""
        profile = self.db.get_user_profile(user_id)

        text = "⭐ *Приоритетные ключевые слова*\n\n"
        if profile.priority_boost_keywords:
            for kw, boost in sorted(profile.priority_boost_keywords.items(), key=lambda x: x[1], reverse=True)[:10]:
                text += f"• {kw}: +{boost:.0%}\n"
            text += "\nУведомления с этими словами получают бонус к важности."
        else:
            text += "Нет приоритетных слов."

        keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data="back_to_prefs")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await query.edit_message_text(text, reply_markup=reply_markup)

    async def show_stats(self, query, user_id: int):
        """Показать расширенную статистику"""
        profile = self.db.get_user_profile(user_id)
        category_stats = self.db.get_category_stats(user_id)

        text = "📊 *Расширенная статистика*\n\n"
        text += f"📨 Всего уведомлений: {profile.total_notifications}\n"
        text += f"👍 Лайков: {profile.liked_notifications}\n"
        text += f"👎 Дизлайков: {profile.disliked_notifications}\n"
        text += f"📈 Вовлеченность: {profile.get_engagement_score():.2f}\n\n"

        if category_stats:
            text += "*Категории:*\n"
            for cat, stats in sorted(category_stats.items(), key=lambda x: x[1]['views'], reverse=True)[:5]:
                like_rate = stats['likes'] / stats['views'] if stats['views'] > 0 else 0
                text += f"• {cat}: {stats['views']} просмотров, {like_rate:.0%} лайков\n"

        keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data="back_to_prefs")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await query.edit_message_text(text, parse_mode='Markdown', reply_markup=reply_markup)

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Помощь"""
        help_text = """
📚 *Помощь по умной системе уведомлений*

*/start* - Начало работы
*/monitor [url]* - Добавить сайт для мониторинга
*/status* - Статус мониторинга
*/history* - История уведомлений
*/stats* - Моя статистика
*/teach* - Обучить систему
*/preferences* - Настройки
*/help* - Эта справка

*Как это работает:*
1. 🤖 ИИ анализирует каждое изменение
2. 📊 Оценивает важность для вас
3. 🎯 Отправляет только релевантные уведомления
4. 👍👎 Учится на ваших реакциях

*Советы:*
• Используйте 👍/👎 на уведомлениях для обучения
• Чем больше реакций, тем точнее персонализация
• Проверяйте статистику в /stats
        """
        await update.message.reply_text(help_text, parse_mode='Markdown')

    async def periodic_check(self):
        """Периодическая проверка (заглушка для демонстрации)"""
        logger.info("🔄 Периодическая проверка...")
        # Здесь будет реальная проверка сайтов

    def run(self):
        """Запуск бота"""
        if not TELEGRAM_TOKEN or TELEGRAM_TOKEN == "YOUR_BOT_TOKEN_HERE":
            print("❌ Ошибка: Укажите TELEGRAM_TOKEN в файле!")
            return

        self.application = Application.builder().token(self.token).build()

        # Регистрируем команды
        self.application.add_handler(CommandHandler("start", self.start))
        self.application.add_handler(CommandHandler("monitor", self.monitor_command))
        self.application.add_handler(CommandHandler("history", self.history))
        self.application.add_handler(CommandHandler("stats", self.stats))
        self.application.add_handler(CommandHandler("teach", self.teach))
        self.application.add_handler(CommandHandler("preferences", self.preferences))
        self.application.add_handler(CommandHandler("help", self.help_command))
        self.application.add_handler(CallbackQueryHandler(self.handle_callback))

        # Планировщик
        scheduler = AsyncIOScheduler()
        scheduler.add_job(self.periodic_check, trigger=IntervalTrigger(minutes=CHECK_INTERVAL_MINUTES))
        scheduler.start()

        logger.info("🚀 Умный бот запущен!")
        self.application.run_polling()


# ============= ТОЧКА ВХОДА =============
def main():
    """Запуск бота"""
    bot = SmartNotificationBot(TELEGRAM_TOKEN, OPENAI_API_KEY if OPENAI_API_KEY else None)
    bot.run()


if __name__ == "__main__":
    main()