import hashlib
import json
from typing import Optional, Tuple, List, Dict
from datetime import datetime
import httpx
from bs4 import BeautifulSoup, Comment
from openai import OpenAI
from config import (
    OPENAI_API_KEY, AI_MODEL, IGNORE_ELEMENTS,
    HIGH_IMPORTANCE_KEYWORDS, MEDIUM_IMPORTANCE_KEYWORDS
)
from models import AnalysisResult, Change, ImportanceLevel, Snapshot


class HTMLAnalyzer:
    """Анализ HTML-страниц с использованием ИИ"""

    def __init__(self):
        self.client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

    async def fetch_page(self, url: str) -> Tuple[Optional[str], Optional[int], Optional[str]]:
        """Загрузка страницы"""
        try:
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                response = await client.get(url, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                })
                return response.text, response.status_code, None
        except Exception as e:
            return None, None, str(e)

    def clean_html(self, html: str) -> str:
        """Очистка HTML от незначительных элементов"""
        soup = BeautifulSoup(html, 'lxml')

        # Удаляем комментарии
        for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
            comment.extract()

        # Удаляем указанные элементы
        for selector in IGNORE_ELEMENTS:
            if selector.startswith('.'):
                for element in soup.select(selector):
                    element.decompose()
            else:
                for element in soup.find_all(selector):
                    element.decompose()

        # Удаляем атрибуты data-* и другие динамические атрибуты
        for tag in soup.find_all(True):
            attrs_to_remove = [attr for attr in tag.attrs if attr.startswith('data-')]
            for attr in attrs_to_remove:
                del tag[attr]

        # Извлекаем значимый текст
        for tag in soup.find_all(['script', 'style']):
            tag.decompose()

        return str(soup)

    def extract_important_content(self, html: str) -> Dict:
        """Извлечение важного контента"""
        soup = BeautifulSoup(html, 'lxml')

        # Извлекаем заголовок
        title = soup.find('title')
        title_text = title.get_text(strip=True) if title else ""

        # Извлекаем мета-описание
        meta_desc = soup.find('meta', {'name': 'description'})
        description = meta_desc.get('content', '') if meta_desc else ""

        # Извлекаем статьи (для habr.com)
        articles = []
        for article in soup.find_all('article', class_='tm-article-snippet'):
            article_data = {
                'title': article.find('h2'),
                'link': article.find('a', class_='tm-article-snippet__title-link'),
                'time': article.find('time'),
                'author': article.find('a', class_='tm-user-info__username')
            }

            # Очищаем данные
            for key, value in article_data.items():
                if value:
                    if key == 'title':
                        article_data[key] = value.get_text(strip=True)
                    elif key == 'link':
                        article_data[key] = value.get('href', '')
                    else:
                        article_data[key] = value.get_text(strip=True)

            articles.append(article_data)

        # Основной текст (без статей, для сравнения)
        main_text = soup.get_text(separator=' ', strip=True)
        # Ограничиваем размер текста для ИИ
        main_text = ' '.join(main_text.split()[:5000])

        return {
            'title': title_text,
            'description': description,
            'articles': articles,
            'article_count': len(articles),
            'main_text': main_text
        }

    def compute_hash(self, cleaned_html: str) -> str:
        """Вычисление хеша очищенного HTML"""
        return hashlib.sha256(cleaned_html.encode('utf-8')).hexdigest()

    async def detect_changes_with_ai(
            self,
            old_snapshot: Snapshot,
            new_content: Dict,
            old_content: Dict
    ) -> AnalysisResult:
        """Анализ изменений с помощью ИИ"""

        # Сначала простая проверка на наличие изменений
        if not old_snapshot:
            return AnalysisResult(
                has_changes=True,
                importance=ImportanceLevel.MEDIUM,
                summary="Первая проверка сайта",
                changes=[],
                ai_commentary="Начало мониторинга сайта Habr"
            )

        changes = []

        # Сравниваем заголовки
        if old_content.get('title') != new_content.get('title'):
            changes.append(Change(
                type="изменено",
                location="Заголовок страницы",
                old_value=old_content.get('title', '')[:100],
                new_value=new_content.get('title', '')[:100],
                description="Изменился заголовок страницы"
            ))

        # Сравниваем количество статей
        old_count = old_content.get('article_count', 0)
        new_count = new_content.get('article_count', 0)

        if old_count != new_count:
            change_type = "добавлено" if new_count > old_count else "удалено"
            diff = abs(new_count - old_count)
            changes.append(Change(
                type=change_type,
                location="Список статей",
                old_value=str(old_count),
                new_value=str(new_count),
                description=f"{change_type.capitalize()} {diff} {'статья' if diff == 1 else 'статей'}"
            ))

            # Определяем важность на основе количества изменений
            importance = ImportanceLevel.LOW
            if diff >= 5:
                importance = ImportanceLevel.HIGH
            elif diff >= 2:
                importance = ImportanceLevel.MEDIUM

        # Используем ИИ для анализа, если есть изменения
        ai_commentary = None
        summary = "Изменений не обнаружено"

        if changes:
            # Формируем промпт для ИИ
            prompt = self._create_ai_prompt(old_content, new_content, changes)

            if self.client:
                try:
                    response = self.client.chat.completions.create(
                        model=AI_MODEL,
                        messages=[
                            {"role": "system",
                             "content": "Ты эксперт по анализу контента новостных сайтов. Анализируй изменения и определяй их важность для читателей."},
                            {"role": "user", "content": prompt}
                        ],
                        temperature=0.3,
                        max_tokens=500
                    )

                    ai_analysis = json.loads(response.choices[0].message.content)
                    importance = ImportanceLevel(ai_analysis.get('importance', 'низкая'))
                    summary = ai_analysis.get('summary', 'Обнаружены изменения на сайте')
                    ai_commentary = ai_analysis.get('commentary', '')

                except Exception as e:
                    print(f"Ошибка при анализе ИИ: {e}")
                    summary = f"Обнаружено {len(changes)} изменение(й) на сайте"
            else:
                # Если нет API ключа, используем простую логику
                importance = self._determine_importance(changes, new_content)
                summary = self._generate_summary(changes)

        return AnalysisResult(
            has_changes=bool(changes),
            importance=importance if changes else ImportanceLevel.LOW,
            summary=summary,
            changes=changes,
            ai_commentary=ai_commentary
        )

    def _create_ai_prompt(self, old_content: Dict, new_content: Dict, changes: List[Change]) -> str:
        """Создание промпта для ИИ"""
        changes_text = "\n".join([
            f"- {c.type}: {c.description} (в {c.location})"
            for c in changes
        ])

        return f"""
        Проанализируй изменения на сайте Habr:

        Изменения:
        {changes_text}

        Новая информация:
        - Заголовок: {new_content.get('title', '')}
        - Количество статей: {new_content.get('article_count', 0)}
        - Первые 3 статьи: {', '.join([a.get('title', '') for a in new_content.get('articles', [])[:3]])}

        Старая информация:
        - Заголовок: {old_content.get('title', '')}
        - Количество статей: {old_content.get('article_count', 0)}

        Определи:
        1. Важность изменений (высокая/средняя/низкая)
        2. Краткое описание изменений (1-2 предложения)
        3. Комментарий для пользователя (что это значит для читателей)

        Ответ в формате JSON:
        {{
            "importance": "высокая",
            "summary": "Краткое описание",
            "commentary": "Комментарий для пользователя"
        }}
        """

    def _determine_importance(self, changes: List[Change], content: Dict) -> ImportanceLevel:
        """Определение важности изменений без ИИ"""
        # Проверяем ключевые слова в новом контенте
        text_for_check = content.get('main_text', '').lower()

        for keyword in HIGH_IMPORTANCE_KEYWORDS:
            if keyword.lower() in text_for_check:
                return ImportanceLevel.HIGH

        for keyword in MEDIUM_IMPORTANCE_KEYWORDS:
            if keyword.lower() in text_for_check:
                return ImportanceLevel.MEDIUM

        # По количеству изменений
        if len(changes) >= 5:
            return ImportanceLevel.HIGH
        elif len(changes) >= 2:
            return ImportanceLevel.MEDIUM

        return ImportanceLevel.LOW

    def _generate_summary(self, changes: List[Change]) -> str:
        """Генерация краткого описания изменений"""
        if not changes:
            return "Изменений не обнаружено"

        summaries = []
        for change in changes:
            if change.type == "добавлено":
                summaries.append(f"добавлено: {change.description}")
            elif change.type == "удалено":
                summaries.append(f"удалено: {change.description}")
            else:
                summaries.append(change.description)

        return f"Обнаружены изменения: {', '.join(summaries)}"