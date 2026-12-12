import logging
import re
from typing import Any


class SensitiveDataFilter(logging.Filter):
    """Redacts API keys, authorization bearer tokens, and database credentials from log messages."""

    _PATTERNS = [
        (re.compile(r"(AIza[0-9A-Za-z\-_]{35})"), "[REDACTED_API_KEY]"),
        (re.compile(r"(Bearer\s+[A-Za-z0-9\-._~+/]+=*)", re.IGNORECASE), "Bearer [REDACTED_TOKEN]"),
        (
            re.compile(r"(GEMINI_API_KEY|API_KEY|Authorization|X-API-Key)\s*[:=]\s*\S+", re.IGNORECASE),
            r"\1=[REDACTED]",
        ),
        # Redact credentials inside database URLs (e.g. postgresql://user:pass@host/db)
        (re.compile(r"([a-zA-Z0-9+._-]+:///?[^:\s/@]+):([^@\s/]+)@"), r"\1:[REDACTED]@"),
    ]

    def _redact(self, text: str) -> str:
        for pattern, replacement in self._PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = self._redact(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            if isinstance(record.msg, str):
                record.msg = self._redact(record.msg)
                record.args = ()

        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)
        elif record.exc_info:
            try:
                formatter = logging.Formatter()
                record.exc_text = self._redact(formatter.formatException(record.exc_info))
            except Exception:
                pass
        return True


logger = logging.getLogger("agentforge")


def redact_sensitive_text(text: str) -> str:
    """Redact API keys, tokens, and database URL credentials from arbitrary strings."""
    return SensitiveDataFilter()._redact(text)


def configure_logging(level: str = "INFO") -> None:
    """Configure application logging with sensitive data redaction."""
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
        )
        root_logger.addHandler(handler)

    redaction_filter = SensitiveDataFilter()
    for handler in root_logger.handlers:
        if not any(isinstance(f, SensitiveDataFilter) for f in handler.filters):
            handler.addFilter(redaction_filter)

    for sql_logger_name in ("sqlalchemy.engine", "sqlalchemy.pool"):
        sql_logger = logging.getLogger(sql_logger_name)
        sql_logger.setLevel(logging.WARNING)
