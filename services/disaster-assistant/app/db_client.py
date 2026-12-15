# app/geo_client.py
# The ONLY file that talks to the geo-data service over HTTP.
import httpx

from app import config


async def resolve(query: str) -> dict:
    """Ask geo-data to turn a place name into coordinates."""
    # BLANK 1: open an httpx.AsyncClient with base_url=config.GEO_DATA_URL
    #          and timeout=config.GEO_DATA_TIMEOUT_S, using "async with".
    # BLANK 2: inside it, await client.get("/resolve", params={...}).
    #          Your endpoint reads the place name from the "q" parameter.
    # BLANK 3: call response.raise_for_status() so 4xx/5xx raise an error
    #          instead of being silently treated as data.
    # BLANK 4: return the parsed JSON body (response.json()).
