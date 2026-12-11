"""Disk cache of picture scans, keyed by source fingerprint."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from corrcut.domain.picture_scan import PictureScanCache
from corrcut.io.probe_cache import fingerprint_cache_key

logger = logging.getLogger(__name__)


def _cache_path(cache_root: Path, fingerprint: dict[str, object]) -> Path:
    return cache_root / "picture" / f"{fingerprint_cache_key(fingerprint)}.json"


def load_picture_scan_cache(
    cache_root: Path,
    fingerprint: dict[str, object],
) -> PictureScanCache | None:
    """Return the saved scan for *fingerprint*, or None on a miss or bad entry."""
    try:
        path = _cache_path(cache_root, fingerprint)
    except KeyError:
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring corrupt picture scan cache %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    return PictureScanCache.from_json(data)


def save_picture_scan_cache(cache_root: Path, scan: PictureScanCache) -> Path | None:
    """Write *scan*, including a completed scan that found nothing."""
    try:
        path = _cache_path(cache_root, scan.fingerprint)
    except KeyError:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(scan.to_json()), encoding="utf-8")
    return path


def delete_picture_scan_cache(cache_root: Path, fingerprint: dict[str, object]) -> bool:
    """Delete the file ``load_picture_scan_cache`` would read. False on a miss."""
    try:
        path = _cache_path(cache_root, fingerprint)
    except KeyError:
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("Could not delete picture scan cache %s: %s", path, exc)
        return False
    return True
