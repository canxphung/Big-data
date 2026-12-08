"""Actuator adapters with lazy imports."""
__all__ = ["WaterPumpController"]


def __getattr__(name):
    if name == "WaterPumpController":
        from .actuators import WaterPumpController
        return WaterPumpController
    raise AttributeError(name)
