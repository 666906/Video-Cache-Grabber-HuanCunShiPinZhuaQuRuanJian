"""可选 JS 运行时（py_mini_racer）加载器。

抖音/拼多多/腾讯频道的 JS 签名与 WAF 挑战需要 py_mini_racer；
未安装时解析器仍可导入，只在真正调用签名时抛错或由调用方降级。
"""
from typing import Any


def load_mini_racer() -> Any:
    try:
        from py_mini_racer._mini_racer import MiniRacer  # type: ignore
        return MiniRacer
    except Exception:
        pass
    try:
        from py_mini_racer import MiniRacer  # type: ignore
        return MiniRacer
    except Exception:
        pass
    return None


def require_mini_racer() -> Any:
    cls = load_mini_racer()
    if cls is None:
        raise RuntimeError("需要可选依赖 py_mini_racer 才能执行 JS 签名/挑战解析")
    return cls
