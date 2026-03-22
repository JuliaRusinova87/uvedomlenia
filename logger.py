import logging
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
import colorlog
from config import LOG_FILE


class MonitorLogger:
    """Класс для логирования проверок"""

    def __init__(self):
        self.setup_logging()
        self.log_entries = []

    def setup_logging(self):
        """Настройка форматированного логирования"""
        # Создаем форматтер с цветами
        formatter = colorlog.ColoredFormatter(
            '%(log_color)s[%(asctime)s] %(levelname)s: %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S',
            log_colors={
                'DEBUG': 'cyan',
                'INFO': 'green',
                'WARNING': 'yellow',
                'ERROR': 'red',
                'CRITICAL': 'red,bg_white',
            }
        )

        # Настройка обработчика для консоли
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)

        # Настройка обработчика для файла
        file_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
        file_formatter = logging.Formatter(
            '[%(asctime)s] %(levelname)s: %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        file_handler.setFormatter(file_formatter)

        # Настройка корневого логгера
        self.logger = logging.getLogger('habr_monitor')
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(console_handler)
        self.logger.addHandler(file_handler)

    def log_check(self, log_data: Dict[str, Any]):
        """Логирование проверки"""
        self.log_entries.append(log_data)

        # Сохраняем в JSON файл для истории
        log_file = Path("logs") / f"check_{log_data['timestamp'].strftime('%Y%m%d_%H%M%S')}.json"
        log_file.parent.mkdir(exist_ok=True)

        with open(log_file, 'w', encoding='utf-8') as f:
            # Преобразуем datetime в строку для JSON
            log_copy = log_data.copy()
            log_copy['timestamp'] = log_copy['timestamp'].isoformat()
            if log_copy.get('analysis'):
                log_copy['analysis'] = log_copy['analysis'].model_dump()
            json.dump(log_copy, f, ensure_ascii=False, indent=2, default=str)

        # Формируем сообщение для консоли
        status = "✅ УСПЕШНО" if log_data['success'] else "❌ ОШИБКА"
        changes = "🔔 ИЗМЕНЕНИЯ" if log_data.get('changes_detected') else "✓ Нет изменений"

        self.logger.info(
            f"Проверка {log_data['url']} | "
            f"{status} | {changes} | "
            f"Время: {log_data['duration_seconds']:.2f}с"
        )

        if log_data.get('analysis') and log_data['analysis'].has_changes:
            analysis = log_data['analysis']
            self.logger.warning(
                f"  → Обнаружены изменения! Важность: {analysis.importance}\n"
                f"  → Краткое описание: {analysis.summary[:200]}"
            )

    def info(self, message: str):
        """Информационное сообщение"""
        self.logger.info(message)

    def error(self, message: str):
        """Сообщение об ошибке"""
        self.logger.error(message)

    def warning(self, message: str):
        """Предупреждение"""
        self.logger.warning(message)

    def debug(self, message: str):
        """Отладочное сообщение"""
        self.logger.debug(message)


# Глобальный экземпляр логгера
monitor_logger = MonitorLogger()