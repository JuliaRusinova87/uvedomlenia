from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field
from enum import Enum

class ImportanceLevel(str, Enum):
    HIGH = "высокая"
    MEDIUM = "средняя"
    LOW = "низкая"

class Change(BaseModel):
    """Модель одного изменения"""
    type: str  # добавлено, удалено, изменено
    location: str  # где произошло изменение
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    description: str

class AnalysisResult(BaseModel):
    """Результат анализа изменений"""
    has_changes: bool = False
    importance: ImportanceLevel = ImportanceLevel.LOW
    summary: str = ""
    changes: List[Change] = Field(default_factory=list)
    ai_commentary: Optional[str] = None

class Snapshot(BaseModel):
    """Снимок состояния страницы"""
    url: str
    timestamp: datetime
    hash: str
    cleaned_html: Optional[str] = None
    title: Optional[str] = None
    article_count: Optional[int] = None

class MonitorLog(BaseModel):
    """Запись в логе мониторинга"""
    timestamp: datetime
    url: str
    success: bool
    status_code: Optional[int] = None
    error_message: Optional[str] = None
    changes_detected: bool = False
    analysis: Optional[AnalysisResult] = None
    duration_seconds: float