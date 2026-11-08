"""Cloud adapters with lazy imports."""
__all__ = ["AdafruitIOClient", "WaterPumpController"]


def __getattr__(name):
    if name == "AdafruitIOClient":
        from .adafruit import AdafruitIOClient
        return AdafruitIOClient
    if name == "WaterPumpController":
        from .actuators import WaterPumpController
        return WaterPumpController
    raise AttributeError(name)
