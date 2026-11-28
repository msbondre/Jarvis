"""Logging setup: console + rotating file under data/logs."""

import logging
from logging.handlers import RotatingFileHandler

from jarvis.core.config import Settings

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class SafeRotatingFileHandler(RotatingFileHandler):
    """On Windows a log file cannot be renamed while another process has it open (a second JARVIS, a log viewer, antivirus).
    The stock handler then prints an error on EVERY line after the size limit; this one keeps appending and retries later."""

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:  # the failed rotation may have closed it: carry on writing to the same file
                self.stream = self._open()


def setup_logging(settings: Settings) -> None:
    root = logging.getLogger("jarvis")
    if root.handlers:  # already configured (e.g. app factory called twice in tests)
        return
    root.setLevel(settings.log_level.upper())
    formatter = logging.Formatter(_FORMAT)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)

    settings.log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = SafeRotatingFileHandler(
        settings.log_dir / "jarvis.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
