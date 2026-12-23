import importlib
import pkgutil
import threading
from typing import Dict, Type
from media_parsers import parsers as _parsers_pkg
from media_parsers.base_parser import BaseParser


class ParserFactory:
    platform_to_parser: Dict[str, Type[BaseParser]] = {}
    _discovered = False
    _discover_errors = []
    _lock = threading.Lock()

    @classmethod
    def register(cls, platform: str, parser_class: Type[BaseParser]):
        """显式注册一个 Parser 类。"""
        cls.platform_to_parser[platform] = parser_class

    @classmethod
    def _discover(cls):
        """自动扫描并载入 media_parsers.parsers 下的所有解析器模块（线程安全）。

        单个平台模块缺少可选依赖（bs4 / pycryptodome / py_mini_racer 等）时只跳过该模块并
        记录原因，绝不拖垮其余平台；扫描结果只做一次，失败原因通过 discovery_errors() 暴露。
        """
        if cls._discovered:
            return
        with cls._lock:
            if cls._discovered:
                return
            package = _parsers_pkg
            errors = []
            mods = sorted(
                (module_name for _, module_name, _ in pkgutil.iter_modules(package.__path__)
                 if module_name != "base_parser" and not module_name.startswith("_"))
            )
            for module_name in mods:
                try:
                    importlib.import_module(f"media_parsers.parsers.{module_name}")
                except Exception as exc:
                    errors.append("%s: %s: %s" % (
                        module_name, type(exc).__name__, str(exc)[:160] or "导入失败"))
            cls._discover_errors = errors
            cls._discovered = True

    @classmethod
    def discovery_errors(cls):
        """返回本次扫描中导入失败的模块及原因列表（副本）。"""
        cls._discover()
        return list(cls._discover_errors)

    @classmethod
    def get_parser_class(cls, platform: str):
        cls._discover()
        return cls.platform_to_parser.get(platform)

    @classmethod
    def create_parser(cls, platform: str, real_url: str):
        cls._discover()
        parser_class = cls.platform_to_parser.get(platform)
        if parser_class is None:
            raise ValueError(f"不支持的平台：{platform}")
        return parser_class(real_url)


def register_parser(*platform_names: str):
    """用于装饰器注册 Parser 的方法。

    示例:
        @register_parser("抖音")
        class DouyinParser(BaseParser):
            ...
    """
    def decorator(cls):
        for name in platform_names:
            ParserFactory.register(name, cls)
        return cls
    return decorator


# 确保在需要时通过 get_parser_class/create_parser 懒加载发现解析器

