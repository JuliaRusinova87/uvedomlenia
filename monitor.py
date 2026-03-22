import hashlib
import json
import time
import logging
import asyncio
import sys
import signal
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, asdict
from enum import Enum
import httpx
from bs4 import BeautifulSoup, Comment
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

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

# Настройки для фильтрации
IGNORE_ELEMENTS = [
    'script', 'style', 'meta', 'link', 'noscript',
    'iframe', 'svg', 'canvas', 'aside'
]

# Telegram (опционально)
TELEGRAM_BOT_TOKEN = ""  # Заполни если нужно
TELEGRAM_CHAT_ID = ""  # Заполни если нужно


# ============= МОДЕЛИ ДАННЫХ =============
class ImportanceLevel(str, Enum):
    HIGH = "высокая"
    MEDIUM = "средняя"
    LOW = "низкая"


@dataclass
class Change:
    """Модель изменения"""
    type: str
    location: str
    description: str
    old_value: Optional[str] = None
    new_value: Optional[str] = None


@dataclass
class AnalysisResult:
    """Результат анализа"""
    has_changes: bool = False
    importance: ImportanceLevel = ImportanceLevel.LOW
    summary: str = ""
    changes: List[Change] = None

    def __post_init__(self):
        if self.changes is None:
            self.changes = []


@dataclass
class Snapshot:
    """Снимок страницы"""
    url: str
    timestamp: datetime
    hash: str
    title: str = ""
    article_count: int = 0
    articles: List[str] = None

    def __post_init__(self):
        if self.articles is None:
            self.articles = []


# ============= ОСНОВНОЙ КЛАСС МОНИТОРИНГА =============
class HabrMonitor:
    """Мониторинг изменений на Habr"""

    def __init__(self):
        self.url = MONITORED_URL

    async def fetch_page(self) -> tuple:
        """Загрузка страницы"""
        try:
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                response = await client.get(
                    self.url,
                    headers={
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                    }
                )
                return response.text, response.status_code, None
        except Exception as e:
            return None, None, str(e)

    def clean_html(self, html: str) -> str:
        """Очистка HTML от мусора"""
        try:
            soup = BeautifulSoup(html, 'html.parser')

            # Удаляем комментарии
            for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
                comment.extract()

            # Удаляем ненужные элементы
            for selector in IGNORE_ELEMENTS:
                for element in soup.find_all(selector):
                    element.decompose()

            return str(soup)
        except Exception as e:
            logger.error(f"Ошибка очистки HTML: {e}")
            return html

    def extract_content(self, html: str) -> Dict[str, Any]:
        """Извлечение основного контента"""
        try:
            soup = BeautifulSoup(html, 'html.parser')

            # Заголовок
            title = ""
            title_tag = soup.find('title')
            if title_tag:
                title = title_tag.get_text(strip=True)

            # Извлекаем статьи для habr.com
            articles = []

            # Пробуем разные варианты поиска статей
            article_selectors = [
                'article.tm-article-snippet',
                'div.tm-article-snippet',
                'article',
                'div.article'
            ]

            for selector in article_selectors:
                article_elements = soup.select(selector)
                if article_elements:
                    break

            for article in article_elements[:10]:  # Берем первые 10 статей
                # Ищем заголовок статьи
                title_element = (
                        article.find('h2') or
                        article.find('a', class_='tm-article-snippet__title-link') or
                        article.find('a', class_='post__title_link') or
                        article.find('a', class_='article-title')
                )

                if title_element:
                    article_title = title_element.get_text(strip=True)
                    articles.append(article_title)

            # Если не нашли статьи, пробуем извлечь основной текст
            if not articles:
                main_content = soup.find('main') or soup.find('div', class_='content') or soup.find('body')
                if main_content:
                    text = main_content.get_text(separator=' ', strip=True)
                    # Берем первые 500 слов как "статьи"
                    words = text.split()[:500]
                    articles = [' '.join(words[i:i + 50]) for i in range(0, len(words), 50)][:5]

            return {
                'title': title,
                'article_count': len(articles),
                'articles': articles
            }
        except Exception as e:
            logger.error(f"Ошибка извлечения контента: {e}")
            return {'title': '', 'article_count': 0, 'articles': []}

    def compute_hash(self, content: Dict[str, Any]) -> str:
        """Вычисление хеша контента"""
        content_str = f"{content['title']}|{content['article_count']}|{'|'.join(content['articles'])}"
        return hashlib.sha256(content_str.encode('utf-8')).hexdigest()

    def analyze_changes(self, old_content: Dict, new_content: Dict) -> AnalysisResult:
        """Анализ изменений"""
        changes = []

        # Проверяем заголовок
        if old_content.get('title') != new_content.get('title'):
            changes.append(Change(
                type="изменено",
                location="заголовок страницы",
                description="Изменился заголовок страницы",
                old_value=old_content.get('title', '')[:100],
                new_value=new_content.get('title', '')[:100]
            ))

        # Проверяем количество статей
        old_count = old_content.get('article_count', 0)
        new_count = new_content.get('article_count', 0)

        if old_count != new_count:
            diff = abs(new_count - old_count)
            if new_count > old_count:
                changes.append(Change(
                    type="добавлено",
                    location="список статей",
                    description=f"Добавлено {diff} {'новая статья' if diff == 1 else 'новых статей'}",
                    old_value=str(old_count),
                    new_value=str(new_count)
                ))

                # Показываем новые статьи
                new_articles = new_content.get('articles', [])
                old_articles = old_content.get('articles', [])
                for article in new_articles:
                    if article not in old_articles:
                        changes.append(Change(
                            type="добавлено",
                            location="новая статья",
                            description=f"Статья: {article[:100]}"
                        ))
            else:
                changes.append(Change(
                    type="удалено",
                    location="список статей",
                    description=f"Удалено {diff} статей",
                    old_value=str(old_count),
                    new_value=str(new_count)
                ))

        # Определяем важность
        importance = ImportanceLevel.LOW
        if len(changes) >= 5:
            importance = ImportanceLevel.HIGH
        elif len(changes) >= 2:
            importance = ImportanceLevel.MEDIUM

        # Генерируем описание
        if changes:
            summary_parts = [f"Обнаружено {len(changes)} изменение(й)"]
            if new_count != old_count:
                summary_parts.append(f"количество статей: {old_count} → {new_count}")
            summary = ", ".join(summary_parts)
        else:
            summary = "Изменений не обнаружено"

        return AnalysisResult(
            has_changes=bool(changes),
            importance=importance,
            summary=summary,
            changes=changes
        )

    async def save_snapshot(self, snapshot: Snapshot):
        """Сохранение снимка"""
        try:
            # Сохраняем последний снимок
            latest_file = SNAPSHOTS_DIR / "latest.json"
            data = {
                'url': snapshot.url,
                'timestamp': snapshot.timestamp.isoformat(),
                'hash': snapshot.hash,
                'title': snapshot.title,
                'article_count': snapshot.article_count,
                'articles': snapshot.articles
            }
            with open(latest_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            # Сохраняем в историю
            history_file = SNAPSHOTS_DIR / f"snapshot_{snapshot.timestamp.strftime('%Y%m%d_%H%M%S')}.json"
            with open(history_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            logger.debug(f"Снимок сохранен")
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
                        url=data['url'],
                        timestamp=datetime.fromisoformat(data['timestamp']),
                        hash=data['hash'],
                        title=data.get('title', ''),
                        article_count=data.get('article_count', 0),
                        articles=data.get('articles', [])
                    )
        except Exception as e:
            logger.error(f"Ошибка загрузки снимка: {e}")
        return None

    async def check(self) -> Dict[str, Any]:
        """Основная проверка"""
        start_time = time.time()
        result = {
            'timestamp': datetime.now(),
            'url': self.url,
            'success': False,
            'changes_detected': False,
            'error': None,
            'duration': 0
        }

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
                title=content['title'],
                article_count=content['article_count'],
                articles=content['articles']
            )

            # Анализируем изменения
            if old_snapshot:
                old_content = {
                    'title': old_snapshot.title,
                    'article_count': old_snapshot.article_count,
                    'articles': old_snapshot.articles
                }

                analysis = self.analyze_changes(old_content, content)
                result['changes_detected'] = analysis.has_changes
                result['analysis'] = analysis

                if analysis.has_changes:
                    await self.save_snapshot(new_snapshot)
                    logger.info(f"✅ ИЗМЕНЕНИЯ ОБНАРУЖЕНЫ! Важность: {analysis.importance}")
                    logger.info(f"📝 {analysis.summary}")

                    # Показываем изменения
                    for change in analysis.changes[:5]:
                        logger.info(f"  • {change.type}: {change.description}")
                else:
                    logger.info(f"✓ Изменений не обнаружено")
                    # Обновляем временную метку
                    await self.save_snapshot(new_snapshot)
            else:
                # Первая проверка
                await self.save_snapshot(new_snapshot)
                result['changes_detected'] = True
                result['analysis'] = AnalysisResult(
                    has_changes=True,
                    importance=ImportanceLevel.MEDIUM,
                    summary="Начало мониторинга сайта. Создан первый снимок."
                )
                logger.info("📸 Создан первый снимок сайта")

            result['success'] = True

        except Exception as e:
            result['error'] = str(e)
            logger.error(f"❌ Ошибка: {e}")

        result['duration'] = time.time() - start_time
        logger.info(f"⏱️  Время выполнения: {result['duration']:.2f} сек.")

        return result

    async def send_telegram_notification(self, result: Dict[str, Any]):
        """Отправка уведомления в Telegram"""
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            return

        if result.get('changes_detected') and result.get('analysis'):
            analysis = result['analysis']

            emoji = {
                'высокая': '🔴',
                'средняя': '🟡',
                'низкая': '🟢'
            }.get(analysis.importance, '🔵')

            message = f"{emoji} ИЗМЕНЕНИЯ НА HABR!\n\n"
            message += f"Важность: {analysis.importance}\n"
            message += f"📝 {analysis.summary}\n\n"

            if analysis.changes:
                message += "📊 Детали:\n"
                for change in analysis.changes[:5]:
                    message += f"• {change.type}: {change.description}\n"

            message += f"\n🕒 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

            try:
                async with httpx.AsyncClient() as client:
                    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
                    await client.post(url, json={
                        'chat_id': TELEGRAM_CHAT_ID,
                        'text': message[:4096]
                    })
                logger.info("📱 Уведомление отправлено в Telegram")
            except Exception as e:
                logger.error(f"Ошибка отправки в Telegram: {e}")


# ============= ОСНОВНОЕ ПРИЛОЖЕНИЕ =============
class MonitorApplication:
    """Основное приложение"""

    def __init__(self):
        self.monitor = HabrMonitor()
        self.scheduler = AsyncIOScheduler()
        self.running = True

    async def scheduled_check(self):
        """Запланированная проверка"""
        logger.info("=" * 60)
        logger.info(f"🔄 Плановая проверка - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

        result = await self.monitor.check()

        # Отправляем уведомление если есть изменения
        if result.get('changes_detected'):
            await self.monitor.send_telegram_notification(result)

        logger.info("=" * 60)

    async def run_once(self):
        """Однократная проверка"""
        logger.info("🚀 Запуск однократной проверки")
        await self.scheduled_check()
        logger.info("✅ Проверка завершена")

    async def run_continuous(self):
        """Непрерывный мониторинг"""
        logger.info("=" * 60)
        logger.info("🚀 ЗАПУСК МОНИТОРИНГА HABR")
        logger.info(f"📊 Интервал: каждые {CHECK_INTERVAL_MINUTES} минут")
        logger.info(f"🌐 URL: {self.monitor.url}")
        logger.info("=" * 60)

        # Запускаем первую проверку
        await self.scheduled_check()

        # Добавляем задачу в планировщик
        self.scheduler.add_job(
            self.scheduled_check,
            trigger=IntervalTrigger(minutes=CHECK_INTERVAL_MINUTES),
            id="habr_monitor"
        )

        # Запускаем планировщик
        self.scheduler.start()
        logger.info(f"⏰ Следующая проверка через {CHECK_INTERVAL_MINUTES} минут")

        # Ждем сигнал завершения
        try:
            while self.running:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass
        finally:
            self.scheduler.shutdown()

    def stop(self):
        """Остановка"""
        logger.info("🛑 Остановка мониторинга...")
        self.running = False


# ============= ТОЧКА ВХОДА =============
async def main():
    """Точка входа"""
    app = MonitorApplication()

    # Обработка сигналов для корректного завершения
    loop = asyncio.get_event_loop()

    def signal_handler():
        asyncio.create_task(app.stop())
        loop.stop()

    # Регистрируем обработчики сигналов
    if sys.platform != "win32":
        # Для Linux/Mac
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, signal_handler)

    # Проверяем аргументы командной строки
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