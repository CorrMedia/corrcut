"""The cached picture model must be the ONNX file, not an HTML download page."""

from __future__ import annotations

from pathlib import Path

from corrcut.ai.picture_detect import (
    MIN_MODEL_BYTES,
    _cached_model_ok,
    _onnx_payload_ok,
)


def test_html_login_page_is_not_an_onnx_model() -> None:
    page = b"\n<!DOCTYPE html>\n<html><title>Sign in to GitHub</title></html>"
    assert _onnx_payload_ok(page) is False
    assert _onnx_payload_ok(page + b"\x00" * MIN_MODEL_BYTES) is False


def test_short_payload_is_not_an_onnx_model() -> None:
    assert _onnx_payload_ok(b"\x08" * 100) is False


def test_cached_html_file_is_rejected(tmp_path: Path) -> None:
    dest = tmp_path / "320n.onnx"
    dest.write_bytes(b"\n<!DOCTYPE html>\n" + b" " * MIN_MODEL_BYTES)
    assert _cached_model_ok(dest) is False


def test_cached_onnx_file_is_accepted(tmp_path: Path) -> None:
    dest = tmp_path / "320n.onnx"
    dest.write_bytes(b"\x08" * MIN_MODEL_BYTES)
    assert _cached_model_ok(dest) is True
