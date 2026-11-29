"""Constants for the Shark Local integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "shark_local"

DEFAULT_NAME: Final = "Shark"
DEFAULT_PORT: Final = 1883
MANUFACTURER: Final = "SharkNinja"
ISSUE_URL: Final = "https://github.com/InfinitumNox/ha-shark-local/issues"

# Poll for a fresh status this often when the robot has not pushed a change.
UPDATE_INTERVAL: Final = timedelta(seconds=30)
# Seconds to wait for the TCP connection and the MQTT handshake.
CONNECT_TIMEOUT: Final = 10.0
# Seconds to wait for a status message after asking for one.
STATUS_TIMEOUT: Final = 10.0
# Keep the last known state through short silences up to this many seconds.
STALE_AFTER: Final = 120.0
