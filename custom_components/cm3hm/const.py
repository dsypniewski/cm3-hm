"""Constants for the CM3-HM integration."""

DOMAIN = "cm3hm"
DEVICE_NAME = "CM3-HM"
MANUFACTURER_ID = 0xA0AC          # ICOMON broadcast fat scale, flags 0xA0

CONF_HEIGHT = "height"
CONF_BIRTHDATE = "birthdate"
CONF_SEX = "sex"
CONF_MIN_WEIGHT = "min_weight"
CONF_MAX_WEIGHT = "max_weight"

SEX_MALE = "male"
SEX_FEMALE = "female"

EVENT_MEASUREMENT = f"{DOMAIN}_measurement"
STORAGE_VERSION = 1
