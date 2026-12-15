# app/config.py
# One place for every setting the service needs, read from environment variables.
import os

from dotenv import load_dotenv

# Plain os.getenv only sees variables already set in the OS. It does NOT read a
# .env file by itself. load_dotenv() reads .env and puts its values into the
# environment first, so the lines below can see them.
# Variables already set in the OS (for example by Docker compose) win over .env.
load_dotenv()

# Where the geo-data service lives. Locally this is 127.0.0.1:8001; inside
# Docker it will be the compose service name instead (we set that later).
GEO_DATA_URL = os.getenv("GEO_DATA_URL", "http://127.0.0.1:8001")

# Seconds to wait for geo-data before giving up. Env vars are always strings,
# and HTTP libraries expect a number, so convert it to float.
GEO_DATA_TIMEOUT_S = float(os.getenv("GEO_DATA_TIMEOUT_S", "30"))

# How much detail the service logs (DEBUG, INFO, WARNING, ERROR).
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")