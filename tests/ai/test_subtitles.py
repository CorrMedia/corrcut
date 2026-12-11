"""Subtitle parse and stream selection."""

import subprocess
from fractions import Fraction
from pathlib import Path

from corrcut.ai.subtitles import (
    SubtitleCue,
    _SUBTITLE_COPY_TIMEOUT_S,
    extract_subtitle_sup,
    parse_srt,
    select_subtitle_stream_index,
    tokenize_cue_text,
    words_from_cues,
)
from corrcut.domain.time_point import TimePoint

SAMPLE_SRT = """1
00:00:01,000 --> 00:00:03,500
What the <i>fuck</i> is this?

2
00:00:10,000 --> 00:00:11,000
Damn.
"""


def test_parse_srt_cues() -> None:
    cues = parse_srt(SAMPLE_SRT)
    assert len(cues) == 2
    assert cues[0].start == Fraction(1)
    assert cues[0].end == Fraction(7, 2)
    assert "fuck" in cues[0].text


def test_tokenize_strips_tags() -> None:
    assert tokenize_cue_text("What the <b>hell</b>") == ["What", "the", "hell"]


def test_words_from_cues_interpolates_times() -> None:
    cues = [SubtitleCue(start=Fraction(0), end=Fraction(2), text="oh shit")]
    words = words_from_cues(cues, sample_rate=48000)
    assert len(words) == 2
    assert words[0].text == "oh"
    assert words[1].text == "shit"
    assert words[0].start.seconds < words[1].start.seconds
    assert words[1].end.seconds == TimePoint.from_seconds_float(2.0, 48000).seconds


def test_select_subtitle_prefers_language_match() -> None:
    streams = [
        {"index": 6, "codec": "dvd_subtitle", "language": "eng"},
        {"index": 9, "codec": "subrip", "language": "eng"},
        {"index": 10, "codec": "subrip", "language": "spa"},
    ]
    assert select_subtitle_stream_index(streams, preferred_index=None, audio_language="eng") == 9


def test_select_subtitle_skips_bitmap() -> None:
    streams = [{"index": 6, "codec": "dvd_subtitle", "language": "eng"}]
    assert select_subtitle_stream_index(streams, preferred_index=None, audio_language="eng") is None


def test_pgs_extract_timeout_names_the_action(tmp_path: Path, monkeypatch) -> None:
    def _timeout(*_args, **kwargs):
        raise subprocess.TimeoutExpired(["ffmpeg"], kwargs["timeout"])

    monkeypatch.setattr("corrcut.ai.subtitles.subprocess.run", _timeout)
    monkeypatch.setattr("corrcut.ai.subtitles.resolve_executable", lambda _name: "ffmpeg")

    try:
        extract_subtitle_sup(tmp_path / "movie.mkv", 8, tmp_path / "out.sup")
    except RuntimeError as exc:
        message = str(exc)
    else:
        raise AssertionError("expected timeout")

    assert message == f"PGS subtitle extract timed out after {_SUBTITLE_COPY_TIMEOUT_S} seconds"
    assert "Command" not in message


def test_pgs_extract_closes_stdin(tmp_path: Path, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def _ok(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["stdin"] = kwargs.get("stdin")
        seen["timeout"] = kwargs.get("timeout")
        Path(cmd[-1]).write_bytes(b"PG")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("corrcut.ai.subtitles.subprocess.run", _ok)
    monkeypatch.setattr("corrcut.ai.subtitles.resolve_executable", lambda _name: "ffmpeg")

    extract_subtitle_sup(tmp_path / "movie.mkv", 8, tmp_path / "out.sup")

    cmd = seen["cmd"]
    assert isinstance(cmd, list)
    assert "-nostdin" in cmd
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["timeout"] == _SUBTITLE_COPY_TIMEOUT_S
