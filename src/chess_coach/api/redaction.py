"""Discard sensitive log payloads before handler formatting, including tracebacks."""

import logging
import re


class RedactSecrets(logging.Filter):
    sensitive = re.compile(
        r"sk-|AIza|AQ\.|authorization|cookie|password|api[_-]?key|player[_-]?id|/player/",
        re.IGNORECASE,
    )

    def filter(self, record: logging.LogRecord) -> bool:
        if any(self.sensitive.search(field) for field in (
            record.getMessage(), record.exc_text or "", record.stack_info or ""
        )) or (
            record.exc_info
            and self.sensitive.search(logging.Formatter().formatException(record.exc_info))
        ):
            if record.name == "uvicorn.access":
                # Uvicorn's access formatter requires an intact five-element argument tuple.
                return False
            record.msg = "[redacted]"
            record.args = ()
            record.exc_info = record.exc_text = record.stack_info = None
        return True


FILTER = RedactSecrets()


def install_redaction() -> None:
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "fastapi", "httpx"):
        logger = logging.getLogger(name)
        logger.addFilter(FILTER)
        for handler in logger.handlers:
            handler.addFilter(FILTER)
