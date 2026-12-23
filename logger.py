"""日志系统模块：支持无控制台 GUI 模式、默认静默隐藏与按需开启本地 UTF-8 滚动日志文件。"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys


class _FlushingRotatingFileHandler(RotatingFileHandler):
    """每次写入后立即 flush，便于调试时实时查看日志文件。"""

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        self.flush()


class _FlushingStreamHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        self.flush()


def parse_log_level(level_name: str) -> int:
    mapping = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "WARN": logging.WARNING,
        "ERROR": logging.ERROR,
    }
    return mapping.get(level_name.strip().upper(), logging.INFO)


def _clear_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def setup_logging(
    log_file: Path,
    level_name: str = "DEBUG",
    enable_console: bool = False,
    enable_file: bool = False,
) -> logging.Logger:
    """初始化全局应用日志器（无控制台模式下安全禁用 stdout，按需写入文件）。"""
    logger = logging.getLogger("pvz_esp")
    level = parse_log_level(level_name)
    logger.setLevel(level)
    logger.propagate = False
    _clear_handlers(logger)

    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d [%(levelname)-5s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    added = False
    if enable_console and sys.stdout is not None:
        console_handler = _FlushingStreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        added = True

    if enable_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = _FlushingRotatingFileHandler(
            filename=str(log_file),
            mode="a",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        added = True

    if not added:
        logger.addHandler(logging.NullHandler())

    return logger


def update_log_level(logger: logging.Logger, level_name: str) -> None:
    level = parse_log_level(level_name)
    logger.setLevel(level)
    for handler in logger.handlers:
        handler.setLevel(level)


def close_logging(logger: logging.Logger) -> None:
    """关闭并释放日志器持有的所有文件句柄。"""
    _clear_handlers(logger)
    logger.addHandler(logging.NullHandler())
