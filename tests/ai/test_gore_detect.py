"""Gore scoring and download guards without a model or video file."""

from __future__ import annotations

from pathlib import Path

from corrcut.ai.gore_detect import (
    MIN_MODEL_BYTES,
    cached_gore_model_ok,
    gore_hit_from_probs,
    nsfl_score,
    onnx_gore_payload_ok,
)
from corrcut.ai.picture_detect import _try_open_gore


def test_nsfl_at_threshold_becomes_gore_hit() -> None:
    hit = gore_hit_from_probs(1.5, [0.50, 0.25, 0.25], min_score=0.50)
    assert hit is not None
    assert hit.category == "gore"
    assert hit.label == "Gore"
    assert hit.class_name == "NSFL"
    assert hit.score == 0.50
    assert hit.box == {}
    assert hit.classes == "NSFL"
    assert hit.time_s == 1.5


def test_nsfl_below_threshold_is_ignored() -> None:
    assert gore_hit_from_probs(1.0, [0.49, 0.3, 0.21], min_score=0.50) is None


def test_nsfw_and_sfw_never_become_hits() -> None:
    assert gore_hit_from_probs(1.0, [0.1, 0.9, 0.0], min_score=0.50) is None
    assert gore_hit_from_probs(1.0, [0.1, 0.0, 0.9], min_score=0.50) is None


def test_nsfl_score_reads_first_class() -> None:
    assert nsfl_score([0.7, 0.2, 0.1]) == 0.7
    assert nsfl_score([]) == 0.0


def test_html_login_page_is_not_an_onnx_model() -> None:
    page = b"\n<!DOCTYPE html>\n<html><title>Sign in</title></html>"
    assert onnx_gore_payload_ok(page) is False
    assert onnx_gore_payload_ok(page + b"\x00" * MIN_MODEL_BYTES) is False


def test_short_payload_is_not_an_onnx_model() -> None:
    assert onnx_gore_payload_ok(b"\x08" * 100) is False


def test_cached_html_file_is_rejected(tmp_path: Path) -> None:
    dest = tmp_path / "image-safety-classifier-m.onnx"
    dest.write_bytes(b"\n<!DOCTYPE html>\n" + b" " * MIN_MODEL_BYTES)
    assert cached_gore_model_ok(dest) is False


def test_cached_onnx_file_is_accepted(tmp_path: Path) -> None:
    dest = tmp_path / "image-safety-classifier-m.onnx"
    dest.write_bytes(b"\x08" * MIN_MODEL_BYTES)
    assert cached_gore_model_ok(dest) is True


def test_gore_model_failure_leaves_nudity_scan_intact(monkeypatch) -> None:
    def boom(_cache_dir, *, progress=None):
        del progress
        raise RuntimeError("download blocked")

    monkeypatch.setattr("corrcut.ai.picture_detect.ensure_gore_model", boom)
    messages: list[str] = []
    session, input_name, gore_path = _try_open_gore(
        None,
        report=lambda _percent, message: messages.append(message),
        log=messages.append,
    )
    assert session is None
    assert input_name == ""
    assert gore_path is None
    assert any("Gore model unavailable" in message for message in messages)
