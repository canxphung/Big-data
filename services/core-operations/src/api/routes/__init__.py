"""
Đăng ký tất cả API routes.
"""

def register_routes(app):
    """
    Đăng ký tất cả routes API với ứng dụng FastAPI.
    
    Args:
        app: Đối tượng FastAPI app
    """
    # Import routes ở đây để tránh circular import
    from .sensor_routes import router as sensor_router
    from .control_routes import router as control_router
    from .system_routes import router as system_router
    from .simulator_routes import router as simulator_router
    from .bigdata_routes import router as bigdata_router
    from .greenhouse_routes import router as greenhouse_router
    from .audit_routes import router as audit_router
    from .irrigation_analytics_routes import router as irrigation_analytics_router
    
    # Đăng ký routers với ứng dụng
    app.include_router(sensor_router, prefix="/api/sensors", tags=["sensors"])
    app.include_router(control_router, prefix="/api/control", tags=["control"])
    app.include_router(system_router, prefix="/api/system", tags=["system"])
    app.include_router(bigdata_router, prefix="/api/bigdata", tags=["bigdata"])
    app.include_router(greenhouse_router, prefix="/api/greenhouses", tags=["greenhouses"])
    app.include_router(audit_router, prefix="/api/audit-log", tags=["audit"])
    app.include_router(irrigation_analytics_router, prefix="/api/irrigation-analytics", tags=["irrigation-analytics"])
    app.include_router(simulator_router, prefix="/api/simulator", tags=["simulator"])
