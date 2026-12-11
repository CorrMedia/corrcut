"""Job banner keeps the reason at the end of a long tool error."""

from corrcut.ui.job_progress_banner import clip_job_detail


def test_clip_job_detail_keeps_timeout_reason() -> None:
    command = (
        r"Bitmap subtitle OCR failed: Command '['C:\Users\CorrLabs\AppData\Local"
        r"\Programs\CorrCUT\python\Lib\site-packages\corrcut\resources\ffmpeg"
        r"\win-amd64\ffmpeg.exe', '-i', 'J:\Movies\Example.mkv']' "
        "timed out after 600 seconds"
    )
    clipped = clip_job_detail(command)
    assert len(clipped) <= 180
    assert clipped.startswith("Bitmap subtitle OCR failed")
    assert clipped.endswith("timed out after 600 seconds")


def test_clip_job_detail_leaves_short_lines() -> None:
    assert clip_job_detail("OCR converted 12 cue(s)") == "OCR converted 12 cue(s)"
