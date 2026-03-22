import hashlib
import json
import time
import logging
import asyncio
import sys
import signal
import re
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple, Union
from dataclasses import dataclass, field
from enum import Enum
import httpx
from bs4 import BeautifulSoup, Comment
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

# Проверяем наличие OpenAI
try:
    from openai import OpenAI

    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False
    print("⚠️ OpenAI не установлен. Установите: pip install openai")

# ============= КОНФИГУРАЦИЯ =============
MONITORED_URL = "https://habr.com/ru/all/"
CHECK_INTERVAL_MINUTES = 10
SNAPSHOTS_DIR = Path("snapshots")
LOG_FILE = Path("monitor.log")

# Создаем необходимые директории
SNAPSHOTS_DIR.mkdir(exist_ok=True)

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# В начале файла, после импортов
OPENAI_API_KEY = "sk-aitunnel-EvDg3cE6gN23lyotZlzhPH4jCkqESIuu"  # Вставь свой OpenAI API ключ
TELEGRAM_BOT_TOKEN = "8595773105:AAGRN9C2P_rLBjBXWd5XqmPYxsVEiFzmEUI"       # Опционально: для Telegram
TELEGRAM_CHAT_ID = "1344201529"       # Опционально: для Telegram

# Настройки для фильтрации незначительных изменений
IGNORE_ELEMENTS = [
    'script', 'style', 'meta', 'link', 'noscript',
    'iframe', 'svg', 'canvas', 'aside', 'footer',
    'nav', 'header'
]

# Паттерны для определения важности
HIGH_PRIORITY_PATTERNS = [
    r'(срочно|важно|критически|немедленно)',
    r'(уязвимость|безопасность|взлом|атака)',
    r'(новый\s+релиз|обновление\s+версии)',
    r'(закон|постановление|приказ)',
]

MEDIUM_PRIORITY_PATTERNS = [
    r'(обновление|изменение|добавлено|удалено)',
    r'(новая\s+статья|новый\s+пост)',
    r'(анонс|новость|событие)',
]


# ============= МОДЕЛИ ДАННЫХ =============
class PriorityLevel(str, Enum):
    HIGH = "высокий"
    MEDIUM = "средний"
    LOW = "низкий"


@dataclass
class Change:
    """Модель изменения"""
    type: str
    location: str
    description: str
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    importance_score: float = 0.0


@dataclass
class AINotification:
    """Умное уведомление от ИИ"""
    title: str
    message: str
    priority: PriorityLevel
    summary: str
    details: List[str] = field(default_factory=list)
    suggested_action: Optional[str] = None
    ai_insights: Optional[str] = None


@dataclass
class AnalysisResult:
    """Результат анализа с ИИ"""
    has_changes: bool = False
    priority: PriorityLevel = PriorityLevel.LOW
    notification: Optional[AINotification] = None
    changes: List[Change] = field(default_factory=list)
    filtered_changes: List[Change] = field(default_factory=list)
    ai_analysis: Optional[str] = None


@dataclass
class Snapshot:
    """Снимок страницы"""
    url: str
    timestamp: datetime
    hash: str
    title: str = ""
    article_count: int = 0
    articles: List[Dict] = field(default_factory=list)
    main_content: str = ""


# ============= КЛАСС ИИ-АНАЛИЗАТОРА =============
class AIAnalyzer:
    """ИИ-анализ изменений с использованием OpenAI"""

    def __init__(self, api_key: str):
        self.enabled = bool(api_key) and OPENAI_AVAILABLE
        self.client = None

        if self.enabled:
            try:
                self.client = OpenAI(api_key=api_key)
                logger.info("✅ ИИ-анализ включен (OpenAI)")
            except Exception as e:
                logger.error(f"Ошибка инициализации OpenAI: {e}")
                self.enabled = False
        else:
            if not OPENAI_AVAILABLE:
                logger.warning("⚠️ OpenAI не установлен. ИИ-анализ будет работать в базовом режиме")
            elif not api_key:
                logger.warning("⚠️ OpenAI API ключ не указан. ИИ-анализ будет работать в базовом режиме")

    async def analyze_changes(self, old_content: Dict, new_content: Dict,
                              changes: List[Change]) -> Tuple[PriorityLevel, AINotification, str]:
        """
        Анализ изменений с помощью ИИ
        Возвращает: (приоритет, уведомление, анализ)
        """
        if not self.enabled or not self.client or not changes:
            # Если ИИ отключен или нет изменений, возвращаем базовый анализ
            priority = self._calculate_basic_priority(changes, new_content)
            notification = self._create_basic_notification(priority, changes, new_content)
            return priority, notification, "ИИ-анализ отключен"

        try:
            # Подготавливаем данные для ИИ
            prompt = self._create_analysis_prompt(old_content, new_content, changes)

            # Запрашиваем анализ у ИИ
            response = self.client.chat.completions.create(
                model="gpt-3.5-turbo",  # Используем более доступную модель
                messages=[
                    {
                        "role": "system",
                        "content": """Ты - интеллектуальный ассистент для мониторинга изменений на сайте Habr.
                        Твоя задача: анализировать изменения и создавать понятные, информативные уведомления для пользователя.

                        Правила:
                        1. Фильтруй незначительные изменения (реклама, счетчики, технические обновления)
                        2. Определяй реальную важность изменений для читателя
                        3. Создавай краткие, но информативные сообщения
                        4. Если изменения важные - добавляй контекст

                        Важность определяется:
                        - Высокий: срочные новости, важные объявления, критические уязвимости
                        - Средний: новые статьи, обновления контента, анонсы
                        - Низкий: косметические изменения, правки, незначительные обновления"""
                    },
                    {"role": "user", "content": prompt}
                ],
                temperature=0.5,
                max_tokens=500,
                timeout=30.0
            )

            # Парсим ответ ИИ
            ai_result = json.loads(response.choices[0].message.content)

            # Создаем уведомление
            priority_str = ai_result.get('priority', 'низкий')
            # Нормализуем строку приоритета
            if priority_str == 'высокий':
                priority = PriorityLevel.HIGH
            elif priority_str == 'средний':
                priority = PriorityLevel.MEDIUM
            else:
                priority = PriorityLevel.LOW

            notification = AINotification(
                title=ai_result.get('title', 'Обнаружены изменения на Habr'),
                message=ai_result.get('message', ''),
                priority=priority,
                summary=ai_result.get('summary', ''),
                details=ai_result.get('details', []),
                suggested_action=ai_result.get('suggested_action'),
                ai_insights=ai_result.get('insights')
            )

            ai_analysis = ai_result.get('analysis', '')

            logger.info(f"🤖 ИИ-анализ завершен. Приоритет: {priority.value}")

            return priority, notification, ai_analysis

        except Exception as e:
            logger.error(f"Ошибка при ИИ-анализе: {e}")
            # Падаем на базовый анализ
            priority = self._calculate_basic_priority(changes, new_content)
            notification = self._create_basic_notification(priority, changes, new_content)
            return priority, notification, f"Ошибка ИИ-анализа: {str(e)}"

    def _create_analysis_prompt(self, old_content: Dict, new_content: Dict,
                                changes: List[Change]) -> str:
        """Создание промпта для ИИ"""

        changes_text = "\n".join([
            f"- {c.type}: {c.description}"
            for c in changes[:10]
        ])

        old_articles = []
        for a in old_content.get('articles', [])[:3]:
            if isinstance(a, dict):
                old_articles.append(a.get('title', ''))
            else:
                old_articles.append(str(a))

        new_articles = []
        for a in new_content.get('articles', [])[:3]:
            if isinstance(a, dict):
                new_articles.append(a.get('title', ''))
            else:
                new_articles.append(str(a))

        return f"""
        Проанализируй изменения на сайте Habr:

        ИЗМЕНЕНИЯ:
        {changes_text}

        СТАРЫЙ КОНТЕНТ:
        Заголовок: {old_content.get('title', '')}
        Количество статей: {old_content.get('article_count', 0)}
        Первые статьи: {', '.join(old_articles)}

        НОВЫЙ КОНТЕНТ:
        Заголовок: {new_content.get('title', '')}
        Количество статей: {new_content.get('article_count', 0)}
        Первые статьи: {', '.join(new_articles)}

        ОТВЕТЬ В ФОРМАТЕ JSON (только JSON, без других пояснений):
        {{
            "priority": "высокий/средний/низкий",
            "title": "Краткий заголовок уведомления",
            "message": "Основное сообщение для пользователя",
            "summary": "Краткое описание изменений (1-2 предложения)",
            "details": ["Деталь 1", "Деталь 2"],
            "suggested_action": "Рекомендуемое действие (если нужно)",
            "insights": "Дополнительная аналитика",
            "analysis": "Технический анализ изменений"
        }}
        """

    def _calculate_basic_priority(self, changes: List[Change], content: Dict) -> PriorityLevel:
        """Базовый расчет приоритета без ИИ"""
        if not changes:
            return PriorityLevel.LOW

        # Проверяем ключевые слова в контенте
        text = f"{content.get('title', '')} "

        # Добавляем заголовки статей
        for article in content.get('articles', []):
            if isinstance(article, dict):
                text += article.get('title', '')
            else:
                text += str(article)

        text = text.lower()

        for pattern in HIGH_PRIORITY_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return PriorityLevel.HIGH

        for pattern in MEDIUM_PRIORITY_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return PriorityLevel.MEDIUM

        # По количеству изменений
        if len(changes) >= 5:
            return PriorityLevel.HIGH
        elif len(changes) >= 2:
            return PriorityLevel.MEDIUM

        return PriorityLevel.LOW

    def _create_basic_notification(self, priority: PriorityLevel,
                                   changes: List[Change], content: Dict) -> AINotification:
        """Создание базового уведомления без ИИ"""

        emoji = {
            PriorityLevel.HIGH: "🔴",
            PriorityLevel.MEDIUM: "🟡",
            PriorityLevel.LOW: "🟢"
        }.get(priority, "🔵")

        title = f"{emoji} Изменения на Habr"

        # Генерируем сообщение в зависимости от изменений
        added = [c for c in changes if 'добавлен' in c.type or 'новая' in c.type]
        removed = [c for c in changes if 'удален' in c.type]

        if added:
            message = f"Обнаружено {len(added)} новых статей"
        elif removed:
            message = f"Обнаружено {len(removed)} удаленных статей"
        else:
            message = f"Обнаружено {len(changes)} изменение(й) на сайте"

        details = []
        for change in changes[:5]:
            details.append(f"• {change.type}: {change.description}")

        return AINotification(
            title=title,
            message=message,
            priority=priority,
            summary=f"На сайте обнаружено {len(changes)} изменение(й)",
            details=details,
            suggested_action="Проверьте сайт для получения подробной информации"
        )


# ============= КЛАСС МОНИТОРИНГА =============
class SmartHabrMonitor:
    """Умный мониторинг Habr с ИИ-анализом"""

    def __init__(self, openai_api_key: str = None):
        self.url = MONITORED_URL
        self.ai_analyzer = AIAnalyzer(openai_api_key or "")
        self.last_analysis: Optional[AnalysisResult] = None

    async def fetch_page(self) -> Tuple[Optional[str], Optional[int], Optional[str]]:
        """Загрузка страницы"""
        try:
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                response = await client.get(
                    self.url,
                    headers={
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                        'Accept-Language': 'ru-RU,ru;q=0.8,en-US;q=0.5,en;q=0.3',
                    }
                )
                return response.text, response.status_code, None
        except Exception as e:
            return None, None, str(e)

    def clean_html(self, html: str) -> str:
        """Очистка HTML от незначительных элементов"""
        try:
            soup = BeautifulSoup(html, 'html.parser')

            # Удаляем комментарии
            for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
                comment.extract()

            # Удаляем незначительные элементы
            for selector in IGNORE_ELEMENTS:
                for element in soup.find_all(selector):
                    element.decompose()

            return str(soup)
        except Exception as e:
            logger.error(f"Ошибка очистки HTML: {e}")
            return html

    def extract_content(self, html: str) -> Dict[str, Any]:
        """Извлечение значимого контента"""
        try:
            soup = BeautifulSoup(html, 'html.parser')

            # Заголовок
            title = ""
            title_tag = soup.find('title')
            if title_tag:
                title = title_tag.get_text(strip=True)

            # Извлекаем статьи
            articles = []

            # Пробуем разные селекторы для habr.com
            article_selectors = [
                'article.tm-article-snippet',
                'div.tm-article-snippet',
                'article',
                'div.article'
            ]

            article_elements = []
            for selector in article_selectors:
                article_elements = soup.select(selector)
                if article_elements:
                    break

            for article in article_elements[:15]:
                try:
                    # Ищем заголовок
                    title_element = None
                    for selector in ['h2', 'h3', 'a.tm-article-snippet__title-link', 'a.post__title_link']:
                        title_element = article.find('a', class_=selector.split('.')[
                            -1] if '.' in selector else None) or article.find(selector)
                        if title_element:
                            break

                    if title_element:
                        article_title = title_element.get_text(strip=True)

                        # Ищем ссылку
                        link = ""
                        if title_element.name == 'a':
                            link = title_element.get('href', '')
                        else:
                            link_element = article.find('a', href=True)
                            if link_element:
                                link = link_element.get('href', '')

                        articles.append({
                            'title': article_title,
                            'link': link
                        })
                except Exception as e:
                    logger.debug(f"Ошибка при обработке статьи: {e}")
                    continue

            # Основной текст для анализа
            main_text = soup.get_text(separator=' ', strip=True)[:5000]

            return {
                'title': title,
                'article_count': len(articles),
                'articles': articles,
                'main_content': main_text
            }
        except Exception as e:
            logger.error(f"Ошибка извлечения контента: {e}")
            return {'title': '', 'article_count': 0, 'articles': [], 'main_content': ''}

    def compute_hash(self, content: Dict[str, Any]) -> str:
        """Вычисление хеша контента"""
        try:
            # Безопасное преобразование статей в строку
            articles_str = ""
            for article in content.get('articles', []):
                if isinstance(article, dict):
                    articles_str += article.get('title', '') + "|"
                else:
                    articles_str += str(article) + "|"

            content_str = f"{content.get('title', '')}|{content.get('article_count', 0)}|{articles_str}"
            return hashlib.sha256(content_str.encode('utf-8')).hexdigest()
        except Exception as e:
            logger.error(f"Ошибка вычисления хеша: {e}")
            return hashlib.sha256(str(time.time()).encode()).hexdigest()

    def detect_changes(self, old_content: Dict, new_content: Dict) -> List[Change]:
        """Детектирование изменений"""
        changes = []

        try:
            # Проверяем заголовок
            if old_content.get('title') != new_content.get('title'):
                changes.append(Change(
                    type="изменен",
                    location="заголовок страницы",
                    description="Изменился заголовок",
                    old_value=old_content.get('title', '')[:100],
                    new_value=new_content.get('title', '')[:100]
                ))

            # Проверяем количество статей
            old_count = old_content.get('article_count', 0)
            new_count = new_content.get('article_count', 0)

            if old_count != new_count:
                diff = abs(new_count - old_count)
                change_type = "добавлено" if new_count > old_count else "удалено"
                changes.append(Change(
                    type=change_type,
                    location="список статей",
                    description=f"{change_type} {diff} {'статья' if diff == 1 else 'статей'}",
                    old_value=str(old_count),
                    new_value=str(new_count)
                ))

            # Проверяем конкретные статьи
            old_titles = set()
            for a in old_content.get('articles', []):
                if isinstance(a, dict):
                    old_titles.add(a.get('title', ''))
                else:
                    old_titles.add(str(a))

            new_titles = set()
            for a in new_content.get('articles', []):
                if isinstance(a, dict):
                    new_titles.add(a.get('title', ''))
                else:
                    new_titles.add(str(a))

            # Новые статьи
            for title in new_titles - old_titles:
                if title:
                    changes.append(Change(
                        type="добавлена",
                        location="статьи",
                        description=f"Новая статья: {title[:100]}",
                        new_value=title
                    ))

            # Удаленные статьи
            for title in old_titles - new_titles:
                if title:
                    changes.append(Change(
                        type="удалена",
                        location="статьи",
                        description=f"Удалена статья: {title[:100]}",
                        old_value=title
                    ))

        except Exception as e:
            logger.error(f"Ошибка при детектировании изменений: {e}")

        return changes

    def filter_minor_changes(self, changes: List[Change]) -> List[Change]:
        """Фильтрация незначительных изменений"""
        filtered = []

        # Ключевые слова незначительных изменений
        minor_keywords = [
            'реклама', 'баннер', 'счетчик', 'пиксель', 'аналитика',
            'cookie', 'модальное', 'окно', 'меню', 'навигация'
        ]

        for change in changes:
            description_lower = change.description.lower()
            location_lower = change.location.lower()

            is_minor = any(
                keyword in description_lower or keyword in location_lower
                for keyword in minor_keywords
            )

            if not is_minor:
                filtered.append(change)

        return filtered

    async def analyze_with_ai(self, old_content: Dict, new_content: Dict,
                              changes: List[Change]) -> AnalysisResult:
        """Полный анализ с использованием ИИ"""

        # Сначала фильтруем незначительные изменения
        filtered_changes = self.filter_minor_changes(changes)

        if not filtered_changes:
            logger.info("Все изменения отфильтрованы как незначительные")
            return AnalysisResult(has_changes=False)

        # Анализируем с ИИ
        priority, notification, ai_analysis = await self.ai_analyzer.analyze_changes(
            old_content, new_content, filtered_changes
        )

        return AnalysisResult(
            has_changes=True,
            priority=priority,
            notification=notification,
            changes=changes,
            filtered_changes=filtered_changes,
            ai_analysis=ai_analysis
        )

    async def save_snapshot(self, snapshot: Snapshot):
        """Сохранение снимка"""
        try:
            latest_file = SNAPSHOTS_DIR / "latest.json"
            data = {
                'url': snapshot.url,
                'timestamp': snapshot.timestamp.isoformat(),
                'hash': snapshot.hash,
                'title': snapshot.title,
                'article_count': snapshot.article_count,
                'articles': snapshot.articles,
                'main_content': snapshot.main_content[:1000]
            }
            with open(latest_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            # Сохраняем в историю
            history_file = SNAPSHOTS_DIR / f"snapshot_{snapshot.timestamp.strftime('%Y%m%d_%H%M%S')}.json"
            with open(history_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

        except Exception as e:
            logger.error(f"Ошибка сохранения снимка: {e}")

    async def load_last_snapshot(self) -> Optional[Snapshot]:
        """Загрузка последнего снимка"""
        try:
            latest_file = SNAPSHOTS_DIR / "latest.json"
            if latest_file.exists():
                with open(latest_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    return Snapshot(
                        url=data.get('url', ''),
                        timestamp=datetime.fromisoformat(data.get('timestamp', datetime.now().isoformat())),
                        hash=data.get('hash', ''),
                        title=data.get('title', ''),
                        article_count=data.get('article_count', 0),
                        articles=data.get('articles', []),
                        main_content=data.get('main_content', '')
                    )
        except Exception as e:
            logger.error(f"Ошибка загрузки снимка: {e}")
        return None

    async def check(self) -> AnalysisResult:
        """Основная проверка с ИИ-анализом"""
        start_time = time.time()

        try:
            logger.info(f"🔍 Проверяю {self.url}...")

            # Загружаем страницу
            html, status_code, error = await self.fetch_page()

            if error:
                raise Exception(error)

            if status_code != 200:
                raise Exception(f"HTTP {status_code}")

            # Извлекаем контент
            content = self.extract_content(html)
            current_hash = self.compute_hash(content)

            logger.info(f"📄 Найдено статей: {content['article_count']}")

            # Загружаем предыдущий снимок
            old_snapshot = await self.load_last_snapshot()

            # Создаем новый снимок
            new_snapshot = Snapshot(
                url=self.url,
                timestamp=datetime.now(),
                hash=current_hash,
                title=content.get('title', ''),
                article_count=content.get('article_count', 0),
                articles=content.get('articles', []),
                main_content=content.get('main_content', '')
            )

            # Анализируем изменения
            if old_snapshot:
                old_content = {
                    'title': old_snapshot.title,
                    'article_count': old_snapshot.article_count,
                    'articles': old_snapshot.articles,
                    'main_content': old_snapshot.main_content
                }

                # Детектируем изменения
                changes = self.detect_changes(old_content, content)

                if changes:
                    # Анализируем с ИИ
                    analysis = await self.analyze_with_ai(old_content, content, changes)

                    if analysis.has_changes:
                        await self.save_snapshot(new_snapshot)

                        logger.info(f"✅ ИЗМЕНЕНИЯ ОБНАРУЖЕНЫ! Приоритет: {analysis.priority.value}")
                        logger.info(
                            f"📝 {analysis.notification.summary if analysis.notification else 'Изменения найдены'}")

                        # Отправляем в Telegram если настроено
                        if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                            await self.send_telegram_notification(analysis)
                    else:
                        logger.info(f"✓ Изменения отфильтрованы как незначительные")
                        await self.save_snapshot(new_snapshot)
                else:
                    logger.info(f"✓ Изменений не обнаружено")
                    # Обновляем только время последней проверки
                    await self.save_snapshot(new_snapshot)
            else:
                # Первая проверка
                await self.save_snapshot(new_snapshot)
                analysis = AnalysisResult(
                    has_changes=True,
                    priority=PriorityLevel.MEDIUM,
                    notification=AINotification(
                        title="🚀 Мониторинг Habr запущен",
                        message="Система мониторинга запущена. Создан первый снимок сайта.",
                        priority=PriorityLevel.MEDIUM,
                        summary="Мониторинг Habr успешно запущен",
                        details=["Сайт добавлен в систему мониторинга"]
                    )
                )
                logger.info("📸 Создан первый снимок сайта")

            duration = time.time() - start_time
            logger.info(f"⏱️  Время выполнения: {duration:.2f} сек.")

            return analysis if 'analysis' in locals() else AnalysisResult(has_changes=False)

        except Exception as e:
            logger.error(f"❌ Ошибка: {e}", exc_info=True)
            return AnalysisResult(has_changes=False)

    async def send_telegram_notification(self, analysis: AnalysisResult):
        """Отправка умного уведомления в Telegram"""
        if not analysis.notification:
            return

        notif = analysis.notification

        # Выбираем эмодзи
        emoji = {
            PriorityLevel.HIGH: "🔴🔴🔴",
            PriorityLevel.MEDIUM: "🟡🟡",
            PriorityLevel.LOW: "🟢"
        }.get(notif.priority, "🔵")

        # Формируем сообщение
        message = f"{emoji} *{notif.title}*\n\n"
        message += f"*Важность:* {notif.priority.value}\n"
        message += f"*Кратко:* {notif.summary}\n\n"

        if notif.details:
            message += "*Детали:*\n"
            for detail in notif.details[:5]:
                message += f"• {detail}\n"
            message += "\n"

        if notif.suggested_action:
            message += f"*Рекомендация:* {notif.suggested_action}\n\n"

        if notif.ai_insights:
            message += f"*🤖 Анализ:* {notif.ai_insights}\n\n"

        message += f"🕒 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        message += f"🔗 {MONITORED_URL}"

        try:
            async with httpx.AsyncClient() as client:
                url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
                await client.post(url, json={
                    'chat_id': TELEGRAM_CHAT_ID,
                    'text': message[:4096],
                    'parse_mode': 'Markdown'
                })
            logger.info("📱 Уведомление отправлено в Telegram")
        except Exception as e:
            logger.error(f"Ошибка отправки в Telegram: {e}")


# ============= ОСНОВНОЕ ПРИЛОЖЕНИЕ =============
class SmartMonitorApp:
    """Основное приложение с умным мониторингом"""

    def __init__(self, openai_api_key: str = None):
        self.monitor = SmartHabrMonitor(openai_api_key)
        self.scheduler = AsyncIOScheduler()
        self.running = True

    async def scheduled_check(self):
        """Запланированная проверка"""
        logger.info("=" * 60)
        logger.info(f"🔄 Умная проверка - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

        result = await self.monitor.check()

        if result.has_changes and result.notification:
            logger.info(f"📊 Приоритет: {result.priority.value}")
            logger.info(f"💡 {result.notification.title}")

        logger.info("=" * 60)

    async def run_once(self):
        """Однократная проверка"""
        logger.info("🚀 Запуск однократной умной проверки")
        await self.scheduled_check()
        logger.info("✅ Проверка завершена")

    async def run_continuous(self):
        """Непрерывный мониторинг"""
        logger.info("=" * 60)
        logger.info("🤖 ЗАПУСК УМНОГО МОНИТОРИНГА HABR")
        logger.info(f"📊 Интервал: каждые {CHECK_INTERVAL_MINUTES} минут")
        logger.info(f"🌐 URL: {MONITORED_URL}")
        logger.info(f"🧠 ИИ-анализ: {'ВКЛЮЧЕН' if self.monitor.ai_analyzer.enabled else 'ВЫКЛЮЧЕН'}")
        logger.info("=" * 60)

        # Запускаем первую проверку
        await self.scheduled_check()

        # Добавляем задачу в планировщик
        self.scheduler.add_job(
            self.scheduled_check,
            trigger=IntervalTrigger(minutes=CHECK_INTERVAL_MINUTES),
            id="smart_habr_monitor"
        )

        self.scheduler.start()
        logger.info(f"⏰ Следующая проверка через {CHECK_INTERVAL_MINUTES} минут")

        try:
            while self.running:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass
        finally:
            self.scheduler.shutdown()

    def stop(self):
        """Остановка"""
        logger.info("🛑 Остановка умного мониторинга...")
        self.running = False


# ============= ТОЧКА ВХОДА =============
async def main():
    """Точка входа"""

    # Проверяем наличие API ключа OpenAI
    if not OPENAI_API_KEY:
        logger.warning("⚠️ OpenAI API ключ не указан")
        logger.warning("ИИ-анализ будет работать в базовом режиме")
        logger.warning("Для ИИ-анализа укажите OPENAI_API_KEY в файле")

    app = SmartMonitorApp(OPENAI_API_KEY if OPENAI_API_KEY else None)

    # Обработка сигналов
    loop = asyncio.get_event_loop()

    def signal_handler():
        asyncio.create_task(app.stop())
        loop.stop()

    if sys.platform != "win32":
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, signal_handler)

    # Проверяем аргументы
    if len(sys.argv) > 1 and sys.argv[1] == "--once":
        await app.run_once()
    else:
        await app.run_continuous()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("\n👋 Программа остановлена пользователем")
    except Exception as e:
        logger.error(f"💥 Критическая ошибка: {e}", exc_info=True)
        sys.exit(1)