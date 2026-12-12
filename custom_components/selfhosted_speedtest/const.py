"""Constants for the Self-hosted Speedtest integration."""

from datetime import timedelta
import logging

DOMAIN = "selfhosted_speedtest"
LOGGER = logging.getLogger(__package__)

CONF_INTERVAL = "interval_minutes"
DEFAULT_INTERVAL = 360  # minutes: a test moves ~2.5 GB on a 1 Gbit/s line
MIN_INTERVAL = 1
MAX_INTERVAL = 7 * 24 * 60

# /info is tiny: poll it for the "Test available" sensor and to notice a deleted key.
INFO_INTERVAL = timedelta(minutes=5)
# Never test right at Home Assistant start.
STARTUP_DELAY = timedelta(minutes=10)

STORAGE_VERSION = 1
