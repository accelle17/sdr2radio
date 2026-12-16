"""Publish dongle status to Home Assistant as sensors, through the Supervisor.

Needs `homeassistant_api: true` in config.yaml, which gives the app a
SUPERVISOR_TOKEN for http://supervisor/core/api. States set this way have no
unique_id, so they can't be renamed in the UI and disappear when Home Assistant
restarts until the next update (at most PUBLISH_EVERY seconds later).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Callable

import aiohttp

_LOGGER = logging.getLogger("rtlsdr_radio.sensors")

API = os.environ.get("HA_API", "http://supervisor/core/api")
PREFIX = "rtl_sdr_radio"
CHECK_EVERY = 5  # seconds between change checks
PUBLISH_EVERY = 60  # re-send everything at least this often


def build_states(status: dict) -> dict[str, dict[str, Any]]:
    """entity_id -> {"state": ..., "attributes": {...}} from /api/status data."""
    tuners = status["tuners"]
    states: dict[str, dict[str, Any]] = {}
    for t in tuners:
        n = t["number"]
        if t["error"]:
            state = "error"
        elif t["tuned"]:
            state = t["title"]
        else:
            state = "idle"
        states[f"sensor.{PREFIX}_dongle_{n}"] = {"state": state, "attributes": {
            "friendly_name": f"RTL-SDR dongle {n}",
            "icon": "mdi:radio-tower" if t["tuned"] else "mdi:radio-off",
            "device": t["device"],
            "frequency_mhz": t["frequency_mhz"],
            "mode": t["mode"],
            "listeners": t["listeners"],
            "settings": t["settings"],
            "restarts": t["restarts"],
            "error": t["error"],
        }}
        states[f"sensor.{PREFIX}_dongle_{n}_listeners"] = {"state": t["listeners"], "attributes": {
            "friendly_name": f"RTL-SDR dongle {n} listeners",
            "icon": "mdi:account-music", "unit_of_measurement": "listeners",
            "state_class": "measurement",
        }}
    states[f"sensor.{PREFIX}_listeners"] = {
        "state": sum(t["listeners"] for t in tuners), "attributes": {
            "friendly_name": "RTL-SDR Radio listeners", "icon": "mdi:account-music",
            "unit_of_measurement": "listeners", "state_class": "measurement"}}
    states[f"sensor.{PREFIX}_free_dongles"] = {
        "state": sum(1 for t in tuners if t["listeners"] == 0 and not t["error"]),
        "attributes": {"friendly_name": "RTL-SDR Radio free dongles", "icon": "mdi:usb",
                       "dongles": len(tuners)}}
    problems = [f"dongle {t['number']}: {t['error']}" for t in tuners if t["error"]]
    states[f"binary_sensor.{PREFIX}_problem"] = {
        "state": "on" if problems else "off", "attributes": {
            "friendly_name": "RTL-SDR Radio problem", "device_class": "problem",
            "problems": problems}}
    return states


async def publish_forever(get_status: Callable[[], dict]) -> None:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        _LOGGER.info("No SUPERVISOR_TOKEN: not publishing Home Assistant sensors")
        return
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    sent: dict[str, str] = {}
    since_full = PUBLISH_EVERY
    warned = False
    async with aiohttp.ClientSession(headers=headers) as session:
        while True:
            full = since_full >= PUBLISH_EVERY
            for entity_id, body in build_states(get_status()).items():
                payload = json.dumps(body, sort_keys=True)
                if not full and sent.get(entity_id) == payload:
                    continue
                try:
                    async with session.post(f"{API}/states/{entity_id}", data=payload,
                                            timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        if resp.status >= 400:
                            raise aiohttp.ClientResponseError(
                                resp.request_info, (), status=resp.status, message=await resp.text())
                    sent[entity_id] = payload
                    warned = False
                except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                    if not warned:
                        _LOGGER.warning("Could not update Home Assistant sensors: %s", err)
                        warned = True
                    sent.pop(entity_id, None)
            since_full = 0 if full else since_full + CHECK_EVERY
            await asyncio.sleep(CHECK_EVERY)
