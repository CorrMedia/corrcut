"""Hide library startup noise from job progress banners."""

from __future__ import annotations

import logging
import re
import warnings

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PY_WARNING_RE = re.compile(r":\d+:\s+\w+Warning\b")

# Paddle prints a ccache warning whose traceback line is ``warnings.warn(...)``.
# On Windows, ``where ccache`` / ``where nvcc`` write this when those tools are absent.
# PaddleX logs, in yellow, that its model-host connectivity check was skipped,
# and that a previously downloaded OCR model will be reused.
_NOISE_MARKERS = (
    "warnings.warn(",
    "No ccache found",
    "Could not find files for the given pattern",
    "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK",
    "Connectivity check to the model hoster",
    "Checking connectivity to the model hosters",
    "No model hoster is available",
    "Model files already exist",
)


def visible_job_log_line(line: str) -> str | None:
    """Return a banner line, or None when it is library noise."""
    text = _ANSI_RE.sub("", line).strip()
    if not text or is_ocr_noise(text):
        return None
    return text


def is_ocr_noise(text: str) -> bool:
    if _PY_WARNING_RE.search(text):
        return True
    return any(marker in text for marker in _NOISE_MARKERS)


class _DropOcrNoise(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not is_ocr_noise(record.getMessage())


def quiet_bitmap_ocr_logs() -> None:
    """Stop Paddle and PaddleX startup notices from being written to stderr."""
    warnings.filterwarnings("ignore", message=r".*No ccache found.*")
    logger = logging.getLogger("paddlex")
    if not any(isinstance(item, _DropOcrNoise) for item in logger.filters):
        logger.addFilter(_DropOcrNoise())
