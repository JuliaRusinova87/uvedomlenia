from abc import ABC, abstractmethod
from typing import List, Dict, Any
from datetime import datetime
import asyncio


class Observer(ABC):
    """Абстрактный наблюдатель"""

    @abstractmethod
    async def update(self, event_type: str, data: Dict[str, Any]):
        """Обновление наблюдателя"""
        pass


class Subject(ABC):
    """Абстрактный субъект"""

    def __init__(self):
        self._observers: List[Observer] = []

    def attach(self, observer: Observer):
        """Добавить наблюдателя"""
        if observer not in self._observers:
            self._observers.append(observer)

    def detach(self, observer: Observer):
        """Удалить наблюдателя"""
        if observer in self._observers:
            self._observers.remove(observer)

    async def notify(self, event_type: str, data: Dict[str, Any]):
        """Уведомить всех наблюдателей"""
        tasks = [observer.update(event_type, data) for observer in self._observers]
        await asyncio.gather(*tasks, return_exceptions=True)


class LoggingObserver(Observer):
    """Наблюдатель для логирования"""

    async def update(self, event_type: str, data: Dict[str, Any]):
        """Логирование события"""
        from logger import monitor_logger
        monitor_logger.info(f"Событие {event_type}: {data.get('message', '')}")


class AlertObserver(Observer):
    """Наблюдатель для отправки уведомлений"""

    def __init__(self):
        self.last_alerts = {}

    async def update(self, event_type: str, data: Dict[str, Any]):
        """Отправка уведомлений"""
        if event_type == "changes_detected":
            await self._send_change_alert(data)
        elif event_type == "error":
            await self._send_error_alert(data)

    async def _send_change_alert(self, data: Dict[str, Any]):
        """Отправка уведомления об изменениях"""
        from logger import monitor_logger

        analysis = data.get('analysis')
        if not analysis:
            return

        # Проверяем, не отправляли ли уже уведомление
        last_alert = self.last_alerts.get(data['url'])
        if last_alert and (datetime.now() - last_alert).seconds < 300:
            monitor_logger.debug("Пропускаем уведомление (было отправлено менее 5 минут назад)")
            return

        self.last_alerts[data['url']] = datetime.now()

        # Формируем сообщение
        emoji = {
            'высокая': '🔴',
            'средняя': '🟡',
            'низкая': '🟢'
        }.get(analysis.importance, '🔵')

        message = f"""
{emoji} ИЗМЕНЕНИЯ НА HABR!
Важность: {analysis.importance}

📝 {analysis.summary}

📊 Детали:
        """

        for change in analysis.changes[:5]:  # Ограничиваем до 5 изменений
            message += f"\n• {change.type}: {change.description}"

        if analysis.ai_commentary:
            message += f"\n\n🤖 Анализ ИИ: {analysis.ai_commentary}"

        message += f"\n\n🕒 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

        monitor_logger.info(f"🔔 Уведомление: {analysis.summary[:100]}")

        # Здесь можно добавить отправку в Telegram
        await self._send_telegram(message)

    async def _send_error_alert(self, data: Dict[str, Any]):
        """Отправка уведомления об ошибке"""
        from logger import monitor_logger
        monitor_logger.error(f"❌ Ошибка: {data.get('error', 'Неизвестная ошибка')}")

    async def _send_telegram(self, message: str):
        """Отправка в Telegram (опционально)"""
        from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

        if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
            try:
                import httpx
                async with httpx.AsyncClient() as client:
                    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
                    await client.post(url, json={
                        'chat_id': TELEGRAM_CHAT_ID,
                        'text': message[:4096],
                        'parse_mode': 'HTML'
                    })
            except Exception as e:
                from logger import monitor_logger
                monitor_logger.error(f"Ошибка отправки в Telegram: {e}")


class AnalysisObserver(Observer):
    """Наблюдатель для анализа изменений"""

    async def update(self, event_type: str, data: Dict[str, Any]):
        """Анализ изменений"""
        if event_type == "changes_detected":
            from logger import monitor_logger
            analysis = data.get('analysis')
            if analysis:
                monitor_logger.info(
                    f"📊 Анализ: важность={analysis.importance}, "
                    f"изменений={len(analysis.changes)}"
                )