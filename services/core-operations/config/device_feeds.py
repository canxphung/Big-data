"""
Tên feed của cảm biến/thiết bị zone chính; adapter Big Data map tên feed sang loại cảm biến.
"""

DEVICE_FEEDS = {
    # Định nghĩa các feed cảm biến
    "sensor_feeds": {
        "light": "light-sensor",
        "temperature": "dht20-temperature",
        "humidity": "dht20-humidity",
        "soil_moisture": "soil-moisture"
    },
    
    # Định nghĩa các feed điều khiển
    "actuator_feeds": {
        "water_pump": "water-pump-control"
    },
    
    # Cấu hình thu thập dữ liệu
    "data_collection": {
        "default_limit": 10,  # Số lượng điểm dữ liệu mặc định khi truy vấn
        "interval": 60,  # Thời gian giữa các lần thu thập dữ liệu (giây)
    }
}