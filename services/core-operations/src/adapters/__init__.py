"""Adapters, imported lazily so importing the package does not load device adapters."""
__all__ = ["WaterPumpController"]


def __getattr__(name):
    if name in __all__:
        from src.adapters import cloud
        return getattr(cloud, name)
    raise AttributeError(name)
