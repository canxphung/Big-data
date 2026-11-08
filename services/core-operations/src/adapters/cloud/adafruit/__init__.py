"""Adafruit client, loaded only in legacy mode."""
__all__ = ["AdafruitIOClient"]


def __getattr__(name):
    if name == "AdafruitIOClient":
        from .client import AdafruitIOClient
        return AdafruitIOClient
    raise AttributeError(name)
