"""media_parsers 轻量日志配置（移植自 media-parser 的 configs/logging_config.py）。

不创建日志文件、不修改全局 logging root，避免干扰主程序 GUI/CLI 的日志。
设置环境变量 DY_MEDIA_PARSER_DEBUG=1 可在 stderr 输出 DEBUG 日志。
"""
import logging
import os

_PKG_LOGGER = logging.getLogger("media_parsers")
_PKG_LOGGER.propagate = False
if not _PKG_LOGGER.handlers:
    _h = logging.NullHandler()
    _PKG_LOGGER.addHandler(_h)
    if (os.getenv("DY_MEDIA_PARSER_DEBUG", "") or "").strip().lower() in ("1", "true", "yes", "on"):
        _sh = logging.StreamHandler()
        _sh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(name)s:%(lineno)d - %(message)s"))
        _PKG_LOGGER.addHandler(_sh)
        _PKG_LOGGER.setLevel(logging.DEBUG)


def get_logger(name: str) -> logging.Logger:
    if not name:
        return _PKG_LOGGER
    if name.startswith("media_parsers"):
        return logging.getLogger(name)
    return logging.getLogger(f"media_parsers.{name}")
