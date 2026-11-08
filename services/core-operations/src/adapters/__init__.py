"""Adapters, imported lazily so local mode does not load cloud clients."""
__all__ = ["AdafruitIOClient", "WaterPumpController"]


def __getattr__(name):
    if name in __all__:
        from src.adapters import cloud
        return getattr(cloud, name)
    raise AttributeError(name)
