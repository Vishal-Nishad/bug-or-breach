import os

# Which release this process runs. It is on every request metric and log line, so
# v1 and v2 can be compared.
VERSION = os.getenv("APP_VERSION", "unknown")
