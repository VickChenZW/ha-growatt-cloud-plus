"""Constants for Growatt Cloud Plus."""

DOMAIN = "growatt_cloud_plus"
NAME = "Growatt Cloud Plus"
CONF_AUTH_TYPE = "auth_type"
CONF_PLANT_ID = "plant_id"
CONF_PLANT_NAME = "plant_name"
AUTH_TOKEN = "token"
AUTH_PASSWORD = "password"
AUTH_MODBUS = "modbus"
DEFAULT_INTERVAL = 300
MODBUS_INTERVALS = {"shine": 120, "gateway": 60}
REGIONS = {
    "china": "https://openapi-cn.growatt.com/",
    "global": "https://openapi.growatt.com/",
    "north_america": "https://openapi-us.growatt.com/",
    "australia": "https://openapi-au.growatt.com/",
}
