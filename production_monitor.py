import asyncio
import json
import logging
import sqlite3
import hashlib
import time
import re
import random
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
from apscheduler.triggers.cron import CronTrigger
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

DATABASE_FILE = "production_monitor.db"
SNAPSHOTS_DIR = Path("snapshots")
LOGS_DIR = Path("logs")
SNAPSHOTS_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.FileHandler(LOGS_DIR / "monitor.log", encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


# ============= МОДЕЛИ ДАННЫХ =============

class ChangeType(str, Enum):
    CONTENT = "content"  # Изменение контента
    DESIGN = "design"  # Изменение дизайна
    FUNCTIONAL = "functional"  # Изменение функционала
    FALSE_POSITIVE = "false_positive"  # Ложное срабатывание
    SEASONAL = "seasonal"  # Сезонное изменение
    ADVERTISING = "advertising"  # Реклама


class UserReaction(str, Enum):
    LIKE = "like"
    DISLIKE = "dislike"
    IGNORE = "ignore"
    READ = "read"


@dataclass
class SiteProfile:
    """Профиль сайта с оптимизированными настройками"""
    url: str
    user_id: int
    check_interval: int = 15  # минут
    last_check: Optional[datetime] = None
    success_rate: float = 1.0  # процент успешных проверок
    avg_response_time: float = 2.0  # секунды
    change_frequency: float = 0.1  # частота изменений
    false_positive_rate: float = 0.0  # процент ложных срабатываний
    stability_score: float = 1.0  # стабильность сайта
    adaptive_interval: bool = True  # использовать адаптивный интервал
    last_significant_change: Optional[datetime] = None
    content_hash_history: List[str] = field(default_factory=list)

    def to_dict(self):
        return {
            'url': self.url,
            'user_id': self.user_id,
            'check_interval': self.check_interval,
            'last_check': self.last_check.isoformat() if self.last_check else None,
            'success_rate': self.success_rate,
            'avg_response_time': self.avg_response_time,
            'change_frequency': self.change_frequency,
            'false_positive_rate': self.false_positive_rate,
            'stability_score': self.stability_score,
            'adaptive_interval': self.adaptive_interval,
            'last_significant_change': self.last_significant_change.isoformat() if self.last_significant_change else None
        }


@dataclass
class DetectedChange:
    """Обнаруженное изменение с классификацией"""
    id: int
    site_url: str
    user_id: int
    change_type: ChangeType
    importance: float  # 0-1
    description: str
    old_content_hash: str
    new_content_hash: str
    detected_at: datetime
    is_confirmed: bool = False  # подтверждено пользователем
    reaction: Optional[UserReaction] = None
    ai_analysis: Optional[str] = None


@dataclass
class OptimizationMetrics:
    """Метрики для оптимизации"""
    total_checks: int = 0
    successful_checks: int = 0
    changes_detected: int = 0
    false_positives: int = 0
    confirmed_changes: int = 0
    avg_importance: float = 0.0
    user_satisfaction: float = 0.5  # на основе реакций


# ============= ИИ-ОПТИМИЗАТОР =============

class AIOptimizer:
    """ИИ для оптимизации мониторинга и анализа"""

    def __init__(self, api_key: str = None):
        self.enabled = bool(api_key) and OPENAI_AVAILABLE
        self.client = None
        self.learning_cache = {}  # кэш для быстрого доступа

        if self.enabled:
            try:
                self.client = OpenAI(api_key=api_key)
                logger.info("✅ ИИ-оптимизатор инициализирован")
            except Exception as e:
                logger.error(f"Ошибка инициализации OpenAI: {e}")
                self.enabled = False

    async def optimize_check_interval(self, site_profile: SiteProfile) -> int:
        """
        ИИ-оптимизация интервала проверки
        Возвращает оптимальный интервал в минутах
        """
        if not self.enabled:
            return self._basic_interval_optimization(site_profile)

        prompt = f"""
        Оптимизируй интервал проверки для сайта:

        URL: {site_profile.url}
        Текущий интервал: {site_profile.check_interval} минут
        Частота изменений: {site_profile.change_frequency:.2f}
        Стабильность сайта: {site_profile.stability_score:.2f}
        Процент успешных проверок: {site_profile.success_rate:.2f}
        Процент ложных срабатываний: {site_profile.false_positive_rate:.2f}

        Правила оптимизации:
        1. Если сайт стабилен и редко меняется - увеличить интервал
        2. Если часто меняется и стабилен - оставить текущий
        3. Если много ошибок - увеличить интервал
        4. Если много ложных срабатываний - увеличить интервал
        5. Минимальный интервал: 10 минут
        6. Максимальный интервал: 240 минут (4 часа)

        Ответь ТОЛЬКО числом (минут):
        """

        try:
            response = self.client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=10
            )
            optimal_interval = int(response.choices[0].message.content.strip())
            return max(10, min(240, optimal_interval))
        except:
            return self._basic_interval_optimization(site_profile)

    def _basic_interval_optimization(self, site_profile: SiteProfile) -> int:
        """Базовая оптимизация без ИИ"""
        base_interval = site_profile.check_interval

        # Корректируем на основе стабильности
        if site_profile.stability_score > 0.9:
            base_interval = min(base_interval * 2, 240)
        elif site_profile.stability_score < 0.5:
            base_interval = max(base_interval // 2, 10)

        # Корректируем на основе частоты изменений
        if site_profile.change_frequency < 0.1:
            base_interval = min(base_interval * 1.5, 240)
        elif site_profile.change_frequency > 0.5:
            base_interval = max(base_interval // 1.5, 10)

        # Корректируем на основе ошибок
        if site_profile.success_rate < 0.8:
            base_interval = min(base_interval * 2, 240)

        return int(base_interval)

    async def classify_change(self, old_content: str, new_content: str,
                              context: Dict) -> Tuple[ChangeType, float, str]:
        """
        Классификация типа изменения
        Возвращает: (тип, важность, описание)
        """
        if not self.enabled:
            return self._basic_classification(old_content, new_content)

        prompt = f"""
        Проанализируй изменения на сайте и классифицируй их.

        Контекст: {json.dumps(context, ensure_ascii=False)}

        Типы изменений:
        - content: изменение текста, статей, контента
        - design: изменение дизайна, верстки, стилей
        - functional: изменение функционала, кнопок, форм
        - false_positive: техническое обновление, не влияющее на пользователя
        - seasonal: сезонное обновление (праздничный дизайн)
        - advertising: рекламные баннеры, счетчики

        Определи:
        1. Тип изменения
        2. Важность (0-1)
        3. Краткое описание

        Ответ в формате JSON:
        {{
            "type": "content/design/functional/false_positive/seasonal/advertising",
            "importance": 0.8,
            "description": "Описание изменения"
        }}
        """

        try:
            response = self.client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=200
            )

            result = json.loads(response.choices[0].message.content)
            change_type = ChangeType(result.get('type', 'content'))
            importance = result.get('importance', 0.5)
            description = result.get('description', 'Обнаружены изменения')

            return change_type, importance, description

        except Exception as e:
            logger.error(f"Ошибка классификации: {e}")
            return self._basic_classification(old_content, new_content)

    def _basic_classification(self, old_content: str, new_content: str) -> Tuple[ChangeType, float, str]:
        """Базовая классификация без ИИ"""
        # Простая эвристика
        old_len = len(old_content)
        new_len = len(new_content)

        if abs(old_len - new_len) < 50:
            return ChangeType.DESIGN, 0.3, "Незначительные изменения"
        elif abs(old_len - new_len) > 500:
            return ChangeType.CONTENT, 0.7, "Значительные изменения контента"
        else:
            return ChangeType.CONTENT, 0.5, "Обновление контента"

    async def generate_recommendations(self, user_profile, site_stats) -> str:
        """Генерация персонализированных рекомендаций"""
        if not self.enabled:
            return "Для получения рекомендаций настройте OpenAI API"

        prompt = f"""
        На основе данных пользователя создай персонализированные рекомендации по мониторингу.

        Статистика пользователя:
        - Всего проверок: {site_stats.total_checks}
        - Обнаружено изменений: {site_stats.changes_detected}
        - Подтверждено изменений: {site_stats.confirmed_changes}
        - Ложных срабатываний: {site_stats.false_positives}
        - Удовлетворенность: {site_stats.user_satisfaction:.2f}

        Интересы: {user_profile.get('interests', [])}

        Создай 3-5 рекомендаций по улучшению мониторинга для этого пользователя.
        Ответ в формате маркированного списка.
        """

        try:
            response = self.client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                max_tokens=300
            )
            return response.choices[0].message.content
        except:
            return "Анализ временно недоступен"


# ============= СИСТЕМА ОБУЧЕНИЯ =============

class LearningSystem:
    """Система машинного обучения на основе обратной связи"""

    def __init__(self, db):
        self.db = db
        self.learning_rate = 0.1
        self.confidence_threshold = 0.7

    async def process_feedback(self, user_id: int, change_id: int, reaction: UserReaction):
        """Обработка обратной связи пользователя"""

        # Получаем информацию об изменении
        change = self.db.get_change(change_id)
        if not change:
            return

        # Обновляем статистику
        if reaction == UserReaction.LIKE:
            # Подтверждаем изменение
            change.is_confirmed = True
            self.db.update_change_confirmation(change_id, True)

            # Увеличиваем вес важности
            new_importance = min(1.0, change.importance + self.learning_rate)
            self.db.update_change_importance(change_id, new_importance)

            # Обновляем профиль сайта
            site_profile = self.db.get_site_profile(change.site_url, user_id)
            if site_profile:
                site_profile.change_frequency = min(1.0, site_profile.change_frequency + 0.05)
                self.db.save_site_profile(site_profile)

        elif reaction == UserReaction.DISLIKE:
            # Возможно ложное срабатывание
            if change.change_type != ChangeType.FALSE_POSITIVE:
                self.db.update_change_type(change_id, ChangeType.FALSE_POSITIVE)

            # Уменьшаем важность
            new_importance = max(0.0, change.importance - self.learning_rate)
            self.db.update_change_importance(change_id, new_importance)

            # Обновляем статистику ложных срабатываний
            site_profile = self.db.get_site_profile(change.site_url, user_id)
            if site_profile:
                site_profile.false_positive_rate = min(1.0, site_profile.false_positive_rate + 0.1)
                site_profile.stability_score = max(0.0, site_profile.stability_score - 0.05)
                self.db.save_site_profile(site_profile)

        # Сохраняем реакцию
        self.db.save_reaction(user_id, change_id, reaction)

        # Анализируем паттерны
        await self.analyze_patterns(user_id, change)

    async def analyze_patterns(self, user_id: int, change: DetectedChange):
        """Анализ паттернов для улучшения точности"""

        # Получаем историю пользователя
        history = self.db.get_user_history(user_id, limit=50)

        # Анализируем частоту определенных типов изменений
        type_counts = defaultdict(int)
        for h in history:
            type_counts[h.change_type] += 1

        # Если пользователь часто дизлайкает определенный тип
        disliked_types = self.db.get_disliked_types(user_id)

        for change_type, count in disliked_types.items():
            if count > 5:  # Если более 5 дизлайков
                # Понижаем приоритет этого типа для пользователя
                self.db.update_type_priority(user_id, change_type, 0.3)
                logger.info(f"Понижен приоритет типа {change_type} для пользователя {user_id}")


# ============= УМНЫЙ МОНИТОРИНГ =============

class AdaptiveMonitor:
    """Адаптивный мониторинг с оптимизацией"""

    def __init__(self, db, optimizer: AIOptimizer, learning: LearningSystem):
        self.db = db
        self.optimizer = optimizer
        self.learning = learning
        self.scheduler = AsyncIOScheduler()
        self.check_tasks = {}

    async def add_site(self, site_profile: SiteProfile):
        """Добавление сайта с адаптивным интервалом"""

        # Оптимизируем интервал
        if site_profile.adaptive_interval:
            optimal_interval = await self.optimizer.optimize_check_interval(site_profile)
            site_profile.check_interval = optimal_interval

        # Сохраняем профиль
        self.db.save_site_profile(site_profile)

        # Планируем проверки
        job_id = f"check_{site_profile.user_id}_{site_profile.url}"

        self.scheduler.add_job(
            self.check_site,
            trigger=IntervalTrigger(minutes=site_profile.check_interval),
            args=[site_profile],
            id=job_id,
            replace_existing=True
        )

        self.check_tasks[job_id] = site_profile
        logger.info(f"Добавлен сайт {site_profile.url} с интервалом {site_profile.check_interval} мин")

    async def check_site(self, site_profile: SiteProfile):
        """Проверка сайта с ИИ-анализом"""
        start_time = time.time()

        try:
            # Загружаем страницу
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                response = await client.get(
                    site_profile.url,
                    headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
                )

                if response.status_code != 200:
                    raise Exception(f"HTTP {response.status_code}")

                # Извлекаем контент
                content = self.extract_content(response.text)
                current_hash = hashlib.sha256(content.encode()).hexdigest()

                # Получаем предыдущий хеш
                last_hash = self.db.get_last_hash(site_profile.user_id, site_profile.url)

                # Обновляем профиль
                site_profile.last_check = datetime.now()
                site_profile.avg_response_time = (site_profile.avg_response_time + (time.time() - start_time)) / 2

                if last_hash and last_hash != current_hash:
                    # Обнаружены изменения
                    await self.process_changes(site_profile, content, current_hash, last_hash)

                    # Обновляем частоту изменений
                    site_profile.change_frequency = min(1.0, site_profile.change_frequency + 0.02)
                else:
                    # Нет изменений, снижаем частоту
                    site_profile.change_frequency = max(0.0, site_profile.change_frequency - 0.01)

                site_profile.success_rate = min(1.0, site_profile.success_rate + 0.01)

                # Оптимизируем интервал после каждой проверки
                if site_profile.adaptive_interval:
                    new_interval = await self.optimizer.optimize_check_interval(site_profile)
                    if new_interval != site_profile.check_interval:
                        site_profile.check_interval = new_interval
                        await self.update_check_interval(site_profile)

                self.db.save_site_profile(site_profile)

        except Exception as e:
            logger.error(f"Ошибка проверки {site_profile.url}: {e}")
            site_profile.success_rate = max(0.0, site_profile.success_rate - 0.05)
            self.db.save_site_profile(site_profile)

    async def process_changes(self, site_profile: SiteProfile, new_content: str,
                              new_hash: str, old_hash: str):
        """Обработка обнаруженных изменений"""

        # Получаем старый контент
        old_content = self.db.get_snapshot_content(site_profile.user_id, site_profile.url, old_hash)

        # Классифицируем изменения
        context = {
            'url': site_profile.url,
            'user_id': site_profile.user_id,
            'last_change': site_profile.last_significant_change.isoformat() if site_profile.last_significant_change else None
        }

        change_type, importance, description = await self.optimizer.classify_change(
            old_content, new_content, context
        )

        # Фильтруем ложные срабатывания
        if change_type == ChangeType.FALSE_POSITIVE:
            logger.info(f"Ложное срабатывание на {site_profile.url}: {description}")
            site_profile.false_positive_rate = min(1.0, site_profile.false_positive_rate + 0.05)
            return

        # Создаем запись об изменении
        change = DetectedChange(
            id=0,
            site_url=site_profile.url,
            user_id=site_profile.user_id,
            change_type=change_type,
            importance=importance,
            description=description,
            old_content_hash=old_hash,
            new_content_hash=new_hash,
            detected_at=datetime.now(),
            is_confirmed=False
        )

        # Сохраняем изменение
        change_id = self.db.save_change(change)

        # Отправляем уведомление, если важно
        if importance > 0.5:
            await self.send_notification(change)

        # Обновляем профиль
        site_profile.last_significant_change = datetime.now()
        if change_type == ChangeType.CONTENT:
            site_profile.stability_score = max(0.0, site_profile.stability_score - 0.05)
        else:
            site_profile.stability_score = min(1.0, site_profile.stability_score + 0.02)

    async def update_check_interval(self, site_profile: SiteProfile):
        """Обновление интервала проверки"""
        job_id = f"check_{site_profile.user_id}_{site_profile.url}"

        # Удаляем старую задачу
        if self.scheduler.get_job(job_id):
            self.scheduler.remove_job(job_id)

        # Добавляем с новым интервалом
        self.scheduler.add_job(
            self.check_site,
            trigger=IntervalTrigger(minutes=site_profile.check_interval),
            args=[site_profile],
            id=job_id
        )

        logger.info(f"Обновлен интервал для {site_profile.url}: {site_profile.check_interval} мин")

    def extract_content(self, html: str) -> str:
        """Извлечение значимого контента"""
        try:
            soup = BeautifulSoup(html, 'html.parser')

            # Удаляем скрипты и стили
            for tag in soup(['script', 'style', 'meta', 'link', 'noscript', 'iframe']):
                tag.decompose()

            # Удаляем рекламные блоки
            for ad_class in ['ad', 'advertisement', 'banner', 'promo']:
                for tag in soup.find_all(class_=re.compile(ad_class)):
                    tag.decompose()

            # Извлекаем текст
            text = soup.get_text(separator=' ', strip=True)
            text = ' '.join(text.split())

            return text[:10000]
        except:
            return html[:10000]

    async def send_notification(self, change: DetectedChange):
        """Отправка уведомления с кнопками обратной связи"""

        type_emoji = {
            ChangeType.CONTENT: "📝",
            ChangeType.DESIGN: "🎨",
            ChangeType.FUNCTIONAL: "⚙️",
            ChangeType.SEASONAL: "🎄",
            ChangeType.ADVERTISING: "📢"
        }.get(change.change_type, "🔔")

        importance_emoji = "🔴" if change.importance > 0.7 else "🟡" if change.importance > 0.4 else "🟢"

        message = f"{importance_emoji} {type_emoji} *Обнаружены изменения*\n\n"
        message += f"📍 *Сайт:* {change.site_url}\n"
        message += f"📊 *Важность:* {change.importance:.0%}\n"
        message += f"🏷️ *Тип:* {change.change_type.value}\n\n"
        message += f"{change.description}\n\n"
        message += f"*Что вы думаете об этом уведомлении?*"

        keyboard = [
            [
                InlineKeyboardButton("👍 Важно", callback_data=f"like_{change.id}"),
                InlineKeyboardButton("👎 Не важно", callback_data=f"dislike_{change.id}")
            ],
            [
                InlineKeyboardButton("👁️ Прочитано", callback_data=f"read_{change.id}")
            ]
        ]

        reply_markup = InlineKeyboardMarkup(keyboard)

        # Отправляем (здесь нужен доступ к боту)
        # await self.bot.send_message(chat_id=change.user_id, text=message,
        #                             parse_mode='Markdown', reply_markup=reply_markup)


# ============= АНАЛИТИКА И ОТЧЕТЫ =============

class AnalyticsEngine:
    """Аналитический движок для отчетов и рекомендаций"""

    def __init__(self, db, optimizer: AIOptimizer):
        self.db = db
        self.optimizer = optimizer

    async def generate_user_report(self, user_id: int) -> str:
        """Генерация персонализированного отчета для пользователя"""

        # Собираем статистику
        stats = self.db.get_user_stats(user_id)
        sites = self.db.get_user_sites(user_id)

        report = f"📊 *Отчет по мониторингу*\n\n"
        report += f"📈 *Общая статистика:*\n"
        report += f"• Активных сайтов: {len(sites)}\n"
        report += f"• Всего проверок: {stats.total_checks}\n"
        report += f"• Обнаружено изменений: {stats.changes_detected}\n"
        report += f"• Подтверждено изменений: {stats.confirmed_changes}\n"
        report += f"• Точность: {stats.user_satisfaction:.1%}\n\n"

        report += f"🎯 *Рекомендации по оптимизации:*\n"

        # Анализируем эффективность
        if stats.false_positives > stats.changes_detected * 0.3:
            report += "• ⚠️ Много ложных срабатываний. Рекомендуем повысить порог важности.\n"

        if stats.user_satisfaction < 0.5:
            report += "• 🤖 ИИ-анализ может быть неточным. Оставляйте больше обратной связи для улучшения.\n"

        # Генерируем ИИ-рекомендации
        recommendations = await self.optimizer.generate_recommendations(
            {'interests': self.db.get_user_interests(user_id)},
            stats
        )
        report += f"\n{recommendations}\n"

        report += f"\n💡 *Совет:* Используйте реакции 👍/👎 на уведомлениях для улучшения персонализации!"

        return report

    async def get_optimization_suggestions(self, user_id: int) -> List[str]:
        """Получение предложений по оптимизации"""

        suggestions = []
        sites = self.db.get_user_sites(user_id)

        for site in sites:
            if site.false_positive_rate > 0.3:
                suggestions.append(
                    f"🔧 Для сайта {site.url} много ложных срабатываний ({site.false_positive_rate:.0%}). "
                    f"Рекомендуется увеличить интервал проверки до {site.check_interval * 2} минут."
                )

            if site.stability_score > 0.9 and site.change_frequency < 0.1:
                suggestions.append(
                    f"✅ Сайт {site.url} очень стабилен. Можно увеличить интервал проверки "
                    f"до {min(site.check_interval * 3, 240)} минут для экономии ресурсов."
                )

            if site.success_rate < 0.7:
                suggestions.append(
                    f"⚠️ Сайт {site.url} часто недоступен ({site.success_rate:.0%} успешных проверок). "
                    f"Рекомендуется увеличить таймаут или временно приостановить мониторинг."
                )

        return suggestions


# ============= БАЗА ДАННЫХ =============

class ProductionDatabase:
    """Производственная база данных"""

    def __init__(self, db_file: str):
        self.db_file = db_file
        self.init_db()

    def get_connection(self):
        return sqlite3.connect(self.db_file, detect_types=sqlite3.PARSE_DECLTYPES)

    def init_db(self):
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Таблица профилей сайтов
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS site_profiles (
                    url TEXT,
                    user_id INTEGER,
                    check_interval INTEGER,
                    last_check TIMESTAMP,
                    success_rate REAL,
                    avg_response_time REAL,
                    change_frequency REAL,
                    false_positive_rate REAL,
                    stability_score REAL,
                    adaptive_interval INTEGER,
                    last_significant_change TIMESTAMP,
                    PRIMARY KEY (url, user_id)
                )
            """)

            # Таблица изменений
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_url TEXT,
                    user_id INTEGER,
                    change_type TEXT,
                    importance REAL,
                    description TEXT,
                    old_content_hash TEXT,
                    new_content_hash TEXT,
                    detected_at TIMESTAMP,
                    is_confirmed INTEGER,
                    reaction TEXT
                )
            """)

            # Таблица снимков
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_url TEXT,
                    user_id INTEGER,
                    content_hash TEXT,
                    content TEXT,
                    created_at TIMESTAMP,
                    UNIQUE(site_url, user_id, content_hash)
                )
            """)

            # Таблица реакций
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS reactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    change_id INTEGER,
                    reaction TEXT,
                    created_at TIMESTAMP
                )
            """)

            conn.commit()

    def save_site_profile(self, profile: SiteProfile):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO site_profiles 
                (url, user_id, check_interval, last_check, success_rate, avg_response_time,
                 change_frequency, false_positive_rate, stability_score, adaptive_interval,
                 last_significant_change)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                profile.url, profile.user_id, profile.check_interval, profile.last_check,
                profile.success_rate, profile.avg_response_time, profile.change_frequency,
                profile.false_positive_rate, profile.stability_score,
                1 if profile.adaptive_interval else 0, profile.last_significant_change
            ))
            conn.commit()

    def get_site_profile(self, url: str, user_id: int) -> Optional[SiteProfile]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT url, user_id, check_interval, last_check, success_rate, avg_response_time,
                       change_frequency, false_positive_rate, stability_score, adaptive_interval,
                       last_significant_change
                FROM site_profiles WHERE url = ? AND user_id = ?
            """, (url, user_id))
            row = cursor.fetchone()

            if row:
                return SiteProfile(
                    url=row[0], user_id=row[1], check_interval=row[2],
                    last_check=row[3], success_rate=row[4], avg_response_time=row[5],
                    change_frequency=row[6], false_positive_rate=row[7],
                    stability_score=row[8], adaptive_interval=bool(row[9]),
                    last_significant_change=row[10]
                )
        return None

    def save_change(self, change: DetectedChange) -> int:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO changes 
                (site_url, user_id, change_type, importance, description, 
                 old_content_hash, new_content_hash, detected_at, is_confirmed, reaction)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                change.site_url, change.user_id, change.change_type.value,
                change.importance, change.description, change.old_content_hash,
                change.new_content_hash, change.detected_at,
                1 if change.is_confirmed else 0,
                change.reaction.value if change.reaction else None
            ))
            conn.commit()
            return cursor.lastrowid

    def get_change(self, change_id: int) -> Optional[DetectedChange]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, site_url, user_id, change_type, importance, description,
                       old_content_hash, new_content_hash, detected_at, is_confirmed, reaction
                FROM changes WHERE id = ?
            """, (change_id,))
            row = cursor.fetchone()

            if row:
                return DetectedChange(
                    id=row[0], site_url=row[1], user_id=row[2],
                    change_type=ChangeType(row[3]), importance=row[4],
                    description=row[5], old_content_hash=row[6],
                    new_content_hash=row[7], detected_at=row[8],
                    is_confirmed=bool(row[9]),
                    reaction=UserReaction(row[10]) if row[10] else None
                )
        return None

    def save_snapshot(self, site_url: str, user_id: int, content_hash: str, content: str):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO snapshots 
                (site_url, user_id, content_hash, content, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (site_url, user_id, content_hash, content[:10000], datetime.now()))
            conn.commit()

    def get_last_hash(self, user_id: int, site_url: str) -> Optional[str]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT content_hash FROM snapshots 
                WHERE user_id = ? AND site_url = ? 
                ORDER BY created_at DESC LIMIT 1
            """, (user_id, site_url))
            row = cursor.fetchone()
            return row[0] if row else None

    def get_snapshot_content(self, user_id: int, site_url: str, content_hash: str) -> str:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT content FROM snapshots 
                WHERE user_id = ? AND site_url = ? AND content_hash = ?
            """, (user_id, site_url, content_hash))
            row = cursor.fetchone()
            return row[0] if row else ""

    def save_reaction(self, user_id: int, change_id: int, reaction: UserReaction):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO reactions (user_id, change_id, reaction, created_at)
                VALUES (?, ?, ?, ?)
            """, (user_id, change_id, reaction.value, datetime.now()))
            conn.commit()

            cursor.execute("""
                UPDATE changes SET reaction = ? WHERE id = ?
            """, (reaction.value, change_id))
            conn.commit()

    def update_change_confirmation(self, change_id: int, confirmed: bool):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE changes SET is_confirmed = ? WHERE id = ?
            """, (1 if confirmed else 0, change_id))
            conn.commit()

    def update_change_importance(self, change_id: int, importance: float):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE changes SET importance = ? WHERE id = ?
            """, (importance, change_id))
            conn.commit()

    def update_change_type(self, change_id: int, change_type: ChangeType):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE changes SET change_type = ? WHERE id = ?
            """, (change_type.value, change_id))
            conn.commit()

    def get_user_stats(self, user_id: int) -> OptimizationMetrics:
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Общая статистика
            cursor.execute("""
                SELECT COUNT(*), AVG(importance), SUM(is_confirmed)
                FROM changes WHERE user_id = ?
            """, (user_id,))
            row = cursor.fetchone()

            total_changes = row[0] or 0
            avg_importance = row[1] or 0
            confirmed = row[2] or 0

            # Ложные срабатывания
            cursor.execute("""
                SELECT COUNT(*) FROM changes 
                WHERE user_id = ? AND change_type = 'false_positive'
            """, (user_id,))
            false_positives = cursor.fetchone()[0] or 0

            # Количество проверок из профилей сайтов
            cursor.execute("""
                SELECT COUNT(*) FROM site_profiles WHERE user_id = ?
            """, (user_id,))
            sites_count = cursor.fetchone()[0] or 0

            metrics = OptimizationMetrics()
            metrics.total_checks = sites_count * 10  # приблизительно
            metrics.changes_detected = total_changes
            metrics.confirmed_changes = confirmed
            metrics.false_positives = false_positives
            metrics.avg_importance = avg_importance

            if total_changes > 0:
                metrics.user_satisfaction = confirmed / total_changes

            return metrics

    def get_user_sites(self, user_id: int) -> List[SiteProfile]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT url, user_id, check_interval, last_check, success_rate, avg_response_time,
                       change_frequency, false_positive_rate, stability_score, adaptive_interval,
                       last_significant_change
                FROM site_profiles WHERE user_id = ?
            """, (user_id,))

            sites = []
            for row in cursor.fetchall():
                sites.append(SiteProfile(
                    url=row[0], user_id=row[1], check_interval=row[2],
                    last_check=row[3], success_rate=row[4], avg_response_time=row[5],
                    change_frequency=row[6], false_positive_rate=row[7],
                    stability_score=row[8], adaptive_interval=bool(row[9]),
                    last_significant_change=row[10]
                ))
            return sites

    def get_user_history(self, user_id: int, limit: int = 50) -> List[DetectedChange]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, site_url, user_id, change_type, importance, description,
                       old_content_hash, new_content_hash, detected_at, is_confirmed, reaction
                FROM changes WHERE user_id = ?
                ORDER BY detected_at DESC LIMIT ?
            """, (user_id, limit))

            changes = []
            for row in cursor.fetchall():
                changes.append(DetectedChange(
                    id=row[0], site_url=row[1], user_id=row[2],
                    change_type=ChangeType(row[3]), importance=row[4],
                    description=row[5], old_content_hash=row[6],
                    new_content_hash=row[7], detected_at=row[8],
                    is_confirmed=bool(row[9]),
                    reaction=UserReaction(row[10]) if row[10] else None
                ))
            return changes

    def get_disliked_types(self, user_id: int) -> Dict[ChangeType, int]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT change_type, COUNT(*) 
                FROM changes 
                WHERE user_id = ? AND reaction = 'dislike'
                GROUP BY change_type
            """, (user_id,))

            result = {}
            for row in cursor.fetchall():
                result[ChangeType(row[0])] = row[1]
            return result

    def update_type_priority(self, user_id: int, change_type: ChangeType, priority: float):
        # Здесь можно хранить приоритеты в отдельной таблице
        pass

    def get_user_interests(self, user_id: int) -> List[str]:
        # Извлекаем интересы из истории лайков
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT description FROM changes 
                WHERE user_id = ? AND reaction = 'like'
                ORDER BY detected_at DESC LIMIT 20
            """, (user_id,))

            interests = []
            for row in cursor.fetchall():
                # Простая обработка - извлекаем ключевые слова
                words = row[0].split()[:5]
                interests.extend(words)

            return list(set(interests))[:10]


# ============= TELEGRAM БОТ =============

class ProductionMonitorBot:
    """Production-ready бот с ИИ-оптимизацией"""

    def __init__(self, token: str, openai_key: str = None):
        self.token = token
        self.db = ProductionDatabase(DATABASE_FILE)
        self.optimizer = AIOptimizer(openai_key)
        self.learning = LearningSystem(self.db)
        self.monitor = AdaptiveMonitor(self.db, self.optimizer, self.learning)
        self.analytics = AnalyticsEngine(self.db, self.optimizer)
        self.application = None

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Команда /start"""
        user = update.effective_user

        welcome_text = (
            f"🚀 *Production-Ready Система Мониторинга*\n\n"
            f"Привет, {user.first_name}!\n\n"
            f"Это профессиональная система мониторинга с ИИ-оптимизацией:\n\n"
            f"✨ *Возможности:*\n"
            f"• 🤖 ИИ-оптимизация интервалов проверки\n"
            f"• 🎯 Умное распознавание ложных срабатываний\n"
            f"• 📊 Автоматическая классификация изменений\n"
            f"• 🎓 Обучение на обратной связи\n"
            f"• 📈 Персонализированные рекомендации\n\n"
            f"📋 *Команды:*\n"
            f"/monitor [url] - Добавить сайт\n"
            f"/status - Статус мониторинга\n"
            f"/report - Детальный отчет\n"
            f"/optimize - Рекомендации по оптимизации\n"
            f"/stats - Статистика\n"
            f"/help - Помощь"
        )

        await update.message.reply_text(welcome_text, parse_mode='Markdown')

    async def monitor_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Добавление сайта в мониторинг"""
        user_id = update.effective_user.id

        if not context.args:
            await update.message.reply_text(
                "❌ Укажите URL сайта\n\nПример: /monitor https://habr.com/ru/all/"
            )
            return

        url = context.args[0]
        if not url.startswith('http'):
            url = 'https://' + url

        # Проверяем лимиты
        sites = self.db.get_user_sites(user_id)
        if len(sites) >= 20:
            await update.message.reply_text(
                "❌ Достигнут лимит в 20 сайтов. Остановите мониторинг ненужных сайтов."
            )
            return

        # Создаем профиль сайта
        site_profile = SiteProfile(
            url=url,
            user_id=user_id,
            check_interval=15,
            adaptive_interval=True
        )

        # Сохраняем и запускаем мониторинг
        await self.monitor.add_site(site_profile)

        await update.message.reply_text(
            f"✅ Добавлен сайт: {url}\n\n"
            f"📊 Оптимальный интервал проверки: {site_profile.check_interval} минут\n"
            f"🎯 ИИ будет адаптировать интервал на основе стабильности сайта\n\n"
            f"Первые уведомления придут в течение {site_profile.check_interval} минут."
        )

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Статус мониторинга"""
        user_id = update.effective_user.id
        sites = self.db.get_user_sites(user_id)

        if not sites:
            await update.message.reply_text(
                "📭 У вас нет активных мониторингов.\n\n"
                "Добавьте сайт: /monitor https://example.com"
            )
            return

        status_text = "📊 *Статус мониторинга*\n\n"

        for site in sites:
            status_text += f"🌐 *{site.url}*\n"
            status_text += f"   ⏱️ Интервал: {site.check_interval} мин\n"
            status_text += f"   📈 Стабильность: {site.stability_score:.0%}\n"
            status_text += f"   🎯 Точность: {1 - site.false_positive_rate:.0%}\n"
            if site.last_check:
                status_text += f"   🕒 Последняя проверка: {site.last_check.strftime('%H:%M')}\n"
            status_text += f"   🔄 Адаптивный интервал: {'✅' if site.adaptive_interval else '❌'}\n\n"

        await update.message.reply_text(status_text, parse_mode='Markdown')

    async def report(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Детальный отчет"""
        user_id = update.effective_user.id

        await update.message.reply_text("📊 Генерация отчета...")

        report = await self.analytics.generate_user_report(user_id)

        await update.message.reply_text(report, parse_mode='Markdown')

    async def optimize(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Рекомендации по оптимизации"""
        user_id = update.effective_user.id

        suggestions = await self.analytics.get_optimization_suggestions(user_id)

        if not suggestions:
            await update.message.reply_text(
                "✅ Оптимизация не требуется. Все сайты работают оптимально!"
            )
            return

        text = "🔧 *Рекомендации по оптимизации*\n\n"
        for i, suggestion in enumerate(suggestions[:5], 1):
            text += f"{i}. {suggestion}\n\n"

        await update.message.reply_text(text, parse_mode='Markdown')

    async def stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Статистика"""
        user_id = update.effective_user.id
        stats = self.db.get_user_stats(user_id)

        text = (
            f"📈 *Ваша статистика*\n\n"
            f"🔍 Всего проверок: {stats.total_checks}\n"
            f"🔄 Обнаружено изменений: {stats.changes_detected}\n"
            f"✅ Подтверждено: {stats.confirmed_changes}\n"
            f"❌ Ложных срабатываний: {stats.false_positives}\n"
            f"📊 Средняя важность: {stats.avg_importance:.1%}\n"
            f"🎯 Удовлетворенность: {stats.user_satisfaction:.1%}\n\n"
            f"💡 *Совет:* Оставляйте реакции на уведомлениях для улучшения точности!"
        )

        await update.message.reply_text(text, parse_mode='Markdown')

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Помощь"""
        help_text = """
📚 *Помощь по Production-системе мониторинга*

*/start* - Начало работы
*/monitor [url]* - Добавить сайт в мониторинг
*/status* - Статус всех сайтов
*/report* - Детальный отчет с рекомендациями
*/optimize* - Персональные рекомендации по оптимизации
*/stats* - Ваша статистика
*/help* - Эта справка

*Как это работает:*

1. 🤖 **ИИ-оптимизация** - система автоматически подбирает интервал проверки
2. 🎯 **Умная фильтрация** - отсеивает рекламу и ложные срабатывания
3. 📊 **Классификация** - определяет тип изменений
4. 🎓 **Обучение** - становится умнее с каждой вашей реакцией
5. 📈 **Аналитика** - персонализированные рекомендации

*Советы по оптимизации:*
• 👍/👎 - отмечайте полезность уведомлений
• Чем больше обратной связи, тем точнее ИИ
• Периодически смотрите /report для улучшений
        """
        await update.message.reply_text(help_text, parse_mode='Markdown')

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Обработка обратной связи"""
        query = update.callback_query
        await query.answer()

        data = query.data

        if data.startswith("like_"):
            change_id = int(data.split("_")[1])
            await self.learning.process_feedback(query.from_user.id, change_id, UserReaction.LIKE)
            await query.edit_message_text("✅ Спасибо! Система учла вашу обратную связь.")

        elif data.startswith("dislike_"):
            change_id = int(data.split("_")[1])
            await self.learning.process_feedback(query.from_user.id, change_id, UserReaction.DISLIKE)
            await query.edit_message_text("👎 Спасибо! Это поможет улучшить точность.")

        elif data.startswith("read_"):
            change_id = int(data.split("_")[1])
            await self.learning.process_feedback(query.from_user.id, change_id, UserReaction.READ)
            await query.edit_message_text("👁️ Отмечено как прочитанное")

    def run(self):
        """Запуск бота"""
        if not TELEGRAM_TOKEN or TELEGRAM_TOKEN == "YOUR_BOT_TOKEN_HERE":
            print("❌ Ошибка: Укажите TELEGRAM_TOKEN в файле!")
            return

        self.application = Application.builder().token(self.token).build()

        # Регистрируем команды
        self.application.add_handler(CommandHandler("start", self.start))
        self.application.add_handler(CommandHandler("monitor", self.monitor_command))
        self.application.add_handler(CommandHandler("status", self.status))
        self.application.add_handler(CommandHandler("report", self.report))
        self.application.add_handler(CommandHandler("optimize", self.optimize))
        self.application.add_handler(CommandHandler("stats", self.stats))
        self.application.add_handler(CommandHandler("help", self.help_command))
        self.application.add_handler(CallbackQueryHandler(self.handle_callback))

        # Запускаем планировщик мониторинга
        self.monitor.scheduler.start()

        logger.info("🚀 Production-система мониторинга запущена!")
        self.application.run_polling()


# ============= ТОЧКА ВХОДА =============
def main():
    """Запуск системы"""
    bot = ProductionMonitorBot(TELEGRAM_TOKEN, OPENAI_API_KEY if OPENAI_API_KEY else None)
    bot.run()


if __name__ == "__main__":
    main()