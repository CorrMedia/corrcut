"""Library noise stays out of the Generate Suggestions banner."""

import logging

from corrcut.ai.job_log import is_ocr_noise, quiet_bitmap_ocr_logs, visible_job_log_line


def test_hides_ccache_warning_source_line() -> None:
    assert visible_job_log_line("  warnings.warn(warning_message)") is None


def test_hides_ccache_warning_message() -> None:
    line = (
        r"C:\venv\Lib\site-packages\paddle\utils\cpp_extension\extension_utils.py:712: "
        "UserWarning: No ccache found. Please be aware that recompiling all source files "
        "may be required."
    )
    assert visible_job_log_line(line) is None


def test_hides_colored_paddlex_connectivity_notice() -> None:
    line = (
        "\x1b[33mConnectivity check to the model hoster has been skipped because "
        "`PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK` is enabled.\x1b[0m"
    )
    assert visible_job_log_line(line) is None


def test_hides_paddlex_cached_model_notice() -> None:
    line = (
        "\x1b[32mModel files already exist. Using cached files. "
        "To redownload, please delete the directory manually: "
        r"`C:\Users\me\.paddlex\official_models\en_PP-OCRv4_mobile_rec`."
        "\x1b[0m"
    )
    assert visible_job_log_line(line) is None
    assert is_ocr_noise(
        "Model files already exist. Using cached files. To redownload, please delete "
        "the directory manually."
    )


def test_hides_windows_where_miss() -> None:
    assert visible_job_log_line("INFO: Could not find files for the given pattern(s).") is None


def test_keeps_real_progress_text() -> None:
    assert visible_job_log_line("Extracting PGS subtitle stream…") == (
        "Extracting PGS subtitle stream…"
    )


def test_paddlex_filter_drops_hoster_notice() -> None:
    quiet_bitmap_ocr_logs()
    record = logging.LogRecord(
        name="paddlex",
        level=logging.WARNING,
        pathname="",
        lineno=0,
        msg=(
            "Connectivity check to the model hoster has been skipped because "
            "`PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK` is enabled."
        ),
        args=(),
        exc_info=None,
    )
    logger = logging.getLogger("paddlex")
    assert any(not item.filter(record) for item in logger.filters)
    assert is_ocr_noise("No ccache found. Please be aware")
