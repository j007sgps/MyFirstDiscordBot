"""Size-bounded bot log files."""
import os
from logging.handlers import RotatingFileHandler

MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 5


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        stream = super()._open()
        os.chmod(self.baseFilename, 0o600)
        return stream


def build_log_handler(directory):
    """logs/bot.log 加 5 份舊檔，總量約 12 MiB 封頂。"""
    directory.mkdir(mode=0o700, exist_ok=True)
    return PrivateRotatingFileHandler(directory / "bot.log", maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
