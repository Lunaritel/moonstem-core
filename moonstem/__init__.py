"""Moonstem: a self-organising memory network for AI.

The parts load lazily: `import moonstem` is nearly free, and `moonstem.Vault` pulls in the
engine the first time it's used. This matters for the per-message hook, which often decides
there's nothing to search ("ok", "/help") and should exit before loading anything heavy.
"""
__version__ = "0.1.11"
__all__ = ["Vault", "Node", "Edge", "Hit", "MoonstemError", "NotFound", "WallError", "SecretError"]

_WHERE = {"Node": "models", "Edge": "models", "Hit": "models"}


def __getattr__(name):            # PEP 562: called only for names not found the normal way
    if name in __all__:
        from importlib import import_module
        module = import_module(f".{_WHERE.get(name, 'vault')}", __name__)
        value = getattr(module, name)
        globals()[name] = value   # cache it, so this runs once per name
        return value
    raise AttributeError(f"module 'moonstem' has no attribute {name!r}")
