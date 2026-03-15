#!/usr/bin/env python3
"""MQTT <-> TinyTuya bridge for Enbrighten Vibe Wi-Fi string lights.

Exposes to Home Assistant via MQTT auto-discovery:
  - light.cafe_vibe         RGB color + 28 effects + brightness
  - number.cafe_vibe_speed  Effect speed slider (1-100%)
  - 24x switch entities      Per-bulb on/off
"""

import json
import os
import signal
import sys
import threading
import time
import logging

import tinytuya
import paho.mqtt.client as mqtt

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cafe_bridge")

# --- Configuration (from environment or .env file) ---
DEVICE_ID   = os.environ["TUYA_DEVICE_ID"]
DEVICE_IP   = os.environ["TUYA_DEVICE_IP"]
DEVICE_KEY  = os.environ["TUYA_LOCAL_KEY"]
DEVICE_VER  = float(os.environ.get("TUYA_PROTOCOL_VERSION", "3.5"))

MQTT_HOST   = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT   = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER   = os.environ.get("MQTT_USER", "")
MQTT_PASS   = os.environ.get("MQTT_PASS", "")

BULB_COUNT  = int(os.environ.get("BULB_COUNT", "24"))

POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "60"))

# --- Topics ---
PREFIX = "homeassistant"

# Light entity
LIGHT_DISCO  = f"{PREFIX}/light/cafe_vibe/config"
LIGHT_STATE  = f"{PREFIX}/light/cafe_vibe/state"
LIGHT_CMD    = f"{PREFIX}/light/cafe_vibe/set"
LIGHT_AVAIL  = f"{PREFIX}/light/cafe_vibe/availability"

# Speed number entity
SPEED_DISCO  = f"{PREFIX}/number/cafe_vibe_speed/config"
SPEED_STATE  = f"{PREFIX}/number/cafe_vibe_speed/state"
SPEED_CMD    = f"{PREFIX}/number/cafe_vibe_speed/set"

# --- Effect table ---
# (mode_hex, param_hex, default_speed, effect_name)
EFFECTS = [
    ("03", "01", "012c", "Rainbow"),
    ("02", "0f", "01f4", "Halloween"),
    ("04", "0c", "012c", "July 4th"),
    ("05", "05", "012c", "Christmas"),
    ("06", "0c", "01f4", "Mardi Gras"),
    ("07", "01", "012c", "Love"),
    ("08", "05", "00c8", "Fall"),
    ("09", "00", "0064", "Clover"),
    ("0a", "00", "012c", "Spring"),
    ("10", "09", "00c8", "Witches' Brew"),
    ("11", "0e", "01f4", "Frankenstein"),
    ("30", "01", "01f4", "Winter Wonderland"),
    ("31", "0d", "01f4", "Candy Cane"),
    ("32", "05", "012c", "Classic Christmas"),
    ("33", "01", "012c", "Bubbly"),
    ("34", "04", "00c8", "High Tide"),
    ("35", "04", "012c", "Cosmic"),
    ("36", "15", "01f4", "Mermaid"),
    ("37", "13", "01f4", "Aurora"),
    ("38", "01", "0064", "Tranquil"),
    ("39", "12", "0190", "Tropical Vibes"),
    ("3a", "15", "012c", "Santa's Helper"),
    ("3b", "05", "01f4", "Chroma"),
    ("3c", "09", "01f4", "Solar Flare"),
    ("3d", "0b", "0320", "Hero"),
    ("3e", "04", "012c", "Pop Art"),
    ("3f", "14", "0320", "Stormy Night"),
    ("40", "05", "0190", "Fiesta Glow"),
]

EFFECT_NAMES = [e[3] for e in EFFECTS]
EFFECT_BY_NAME = {e[3]: e for e in EFFECTS}
EFFECT_BY_MODE = {e[0]: e for e in EFFECTS}

SOLID_COLOR = "Solid Color"

# --- PID file ---
PID_FILE = "/tmp/cafe_bridge.pid"

# --- HA device info (shared across all entities) ---
HA_DEVICE = {
    "identifiers": ["cafe_vibe_lights"],
    "name": "Cafe String Lights",
    "manufacturer": "Enbrighten",
    "model": "Vibe Wi-Fi Color Changing String Lights",
    "suggested_area": "Backyard",
}

# --- Globals ---
device = None
mqtt_client = None
state_lock = threading.Lock()

current_state = {
    "power": False,
    "mode": "solid",          # "solid" or "effect"
    "color": {"r": 255, "g": 255, "b": 255},
    "effect": None,           # effect name or None
    "effect_mode": None,      # hex mode byte
    "effect_param": None,     # hex param byte
    "brightness": 1000,       # 10-1000
    "speed": 1000,            # 10-1000
    "bulbs": "1" * BULB_COUNT,
}


def ensure_single_instance():
    if os.path.exists(PID_FILE):
        try:
            old_pid = int(open(PID_FILE).read().strip())
            os.kill(old_pid, signal.SIGTERM)
            time.sleep(1)
        except (ProcessLookupError, ValueError):
            pass
    with open(PID_FILE, "w") as f:
        f.write(str(os.getpid()))


def connect_device():
    global device
    d = tinytuya.Device(DEVICE_ID, DEVICE_IP, DEVICE_KEY)
    d.set_version(DEVICE_VER)
    d.set_socketPersistent(True)
    device = d
    log.info("Tuya device connected at %s", DEVICE_IP)


# --- Value mapping ---

def brightness_to_ha(val):
    """Device 10-1000 -> HA 1-255."""
    return max(1, min(255, round((val - 10) * 254 / 990 + 1)))

def brightness_from_ha(val):
    """HA 1-255 -> Device 10-1000."""
    return max(10, min(1000, round((val - 1) * 990 / 254 + 10)))

def speed_to_pct(val):
    """Device 10-1000 -> 1-100."""
    return max(1, min(100, round((val - 10) * 99 / 990 + 1)))

def speed_from_pct(val):
    """1-100 -> Device 10-1000."""
    return max(10, min(1000, round((val - 1) * 990 / 99 + 10)))


# --- State reading ---

def read_state():
    try:
        data = device.status()
        if "dps" not in data:
            log.warning("No dps in status: %s", data)
            return False
        dps = data["dps"]
        with state_lock:
            current_state["power"] = dps.get("20", False)

            dp106 = dps.get("106", "")
            if "#" in dp106:
                # Solid color mode
                current_state["mode"] = "solid"
                current_state["effect"] = None
                hex_color = dp106.split("#")[1]
                if len(hex_color) >= 8:
                    current_state["color"] = {
                        "r": int(hex_color[2:4], 16),
                        "g": int(hex_color[4:6], 16),
                        "b": int(hex_color[6:8], 16),
                    }
            elif len(dp106) == 12:
                # Effect mode: MMPPSSSSBBBB
                mode_hex = dp106[0:2]
                param_hex = dp106[2:4]
                speed = int(dp106[4:8], 16)
                brightness = int(dp106[8:12], 16)
                current_state["mode"] = "effect"
                current_state["effect_mode"] = mode_hex
                current_state["effect_param"] = param_hex
                current_state["speed"] = speed
                current_state["brightness"] = brightness
                eff = EFFECT_BY_MODE.get(mode_hex)
                current_state["effect"] = eff[3] if eff else f"Unknown ({mode_hex})"

            dp104 = dps.get("104", "")
            if len(dp104) == BULB_COUNT:
                current_state["bulbs"] = dp104

        return True
    except Exception as e:
        log.error("Error reading state: %s", e)
        return False


# --- State publishing ---

def publish_light_state():
    with state_lock:
        msg = {
            "state": "ON" if current_state["power"] else "OFF",
            "color_mode": "rgb",
            "color": current_state["color"].copy(),
        }
        if current_state["mode"] == "effect" and current_state["effect"]:
            msg["effect"] = current_state["effect"]
            msg["brightness"] = brightness_to_ha(current_state["brightness"])
        elif current_state["mode"] == "solid":
            msg["effect"] = SOLID_COLOR
            msg["brightness"] = 255  # solid color brightness baked into DP 106

    mqtt_client.publish(LIGHT_STATE, json.dumps(msg), retain=True)
    log.info("Light state: %s", msg)


def publish_speed_state():
    with state_lock:
        pct = speed_to_pct(current_state["speed"])
    mqtt_client.publish(SPEED_STATE, str(pct), retain=True)


def publish_bulb_states():
    with state_lock:
        bulbs = current_state["bulbs"]
    for i in range(BULB_COUNT):
        topic = f"{PREFIX}/switch/cafe_bulb_{i+1}/state"
        mqtt_client.publish(topic, "ON" if bulbs[i] == "1" else "OFF", retain=True)


def publish_all():
    publish_light_state()
    publish_speed_state()
    publish_bulb_states()


# --- Commands ---

def build_effect_dp106(mode_hex, param_hex, speed, brightness):
    return f"{mode_hex}{param_hex}{speed:04x}{brightness:04x}"


def set_power(on):
    try:
        device.set_value("20", on)
        log.info("Power %s", "ON" if on else "OFF")
        with state_lock:
            current_state["power"] = on
        publish_light_state()
    except Exception as e:
        log.error("Error setting power: %s", e)


def set_color(r, g, b):
    hex_color = f"00{r:02x}{g:02x}{b:02x}"
    dp106_value = f"ff00012c03e80#{hex_color}"
    try:
        device.set_value("20", True)
        time.sleep(0.3)
        device.set_value("106", dp106_value)
        log.info("Set color #%02x%02x%02x", r, g, b)
        with state_lock:
            current_state["color"] = {"r": r, "g": g, "b": b}
            current_state["mode"] = "solid"
            current_state["effect"] = None
            current_state["power"] = True
        publish_light_state()
    except Exception as e:
        log.error("Error setting color: %s", e)


def set_effect(name, speed=None, brightness=None):
    eff = EFFECT_BY_NAME.get(name)
    if not eff:
        log.error("Unknown effect: %s", name)
        return
    mode_hex, param_hex, default_speed, _ = eff
    with state_lock:
        if speed is None:
            speed = current_state["speed"]
        if brightness is None:
            brightness = current_state["brightness"]
    dp106 = build_effect_dp106(mode_hex, param_hex, speed, brightness)
    try:
        device.set_value("20", True)
        time.sleep(0.3)
        device.set_value("106", dp106)
        log.info("Set effect %s: %s", name, dp106)
        with state_lock:
            current_state["mode"] = "effect"
            current_state["effect"] = name
            current_state["effect_mode"] = mode_hex
            current_state["effect_param"] = param_hex
            current_state["speed"] = speed
            current_state["brightness"] = brightness
            current_state["power"] = True
        publish_light_state()
        publish_speed_state()
    except Exception as e:
        log.error("Error setting effect: %s", e)


def set_effect_speed(speed):
    with state_lock:
        if current_state["mode"] != "effect" or not current_state["effect_mode"]:
            log.info("Not in effect mode, ignoring speed change")
            return
        mode_hex = current_state["effect_mode"]
        param_hex = current_state["effect_param"]
        brightness = current_state["brightness"]
    dp106 = build_effect_dp106(mode_hex, param_hex, speed, brightness)
    try:
        device.set_value("106", dp106)
        log.info("Set speed %d", speed)
        with state_lock:
            current_state["speed"] = speed
        publish_speed_state()
    except Exception as e:
        log.error("Error setting speed: %s", e)


def set_effect_brightness(brightness):
    with state_lock:
        if current_state["mode"] != "effect" or not current_state["effect_mode"]:
            log.info("Not in effect mode, ignoring brightness change")
            return
        mode_hex = current_state["effect_mode"]
        param_hex = current_state["effect_param"]
        speed = current_state["speed"]
    dp106 = build_effect_dp106(mode_hex, param_hex, speed, brightness)
    try:
        device.set_value("106", dp106)
        log.info("Set brightness %d", brightness)
        with state_lock:
            current_state["brightness"] = brightness
        publish_light_state()
    except Exception as e:
        log.error("Error setting brightness: %s", e)


def set_bulb(index, on):
    with state_lock:
        bulbs = list(current_state["bulbs"])
    bulbs[index] = "1" if on else "0"
    bulb_str = "".join(bulbs)
    try:
        device.set_value("104", bulb_str)
        log.info("Bulb %d %s", index + 1, "ON" if on else "OFF")
        with state_lock:
            current_state["bulbs"] = bulb_str
        topic = f"{PREFIX}/switch/cafe_bulb_{index+1}/state"
        mqtt_client.publish(topic, "ON" if on else "OFF", retain=True)
    except Exception as e:
        log.error("Error setting bulb %d: %s", index + 1, e)


# --- MQTT callbacks ---

def on_connect(client, userdata, flags, rc, properties=None):
    log.info("MQTT connected (rc=%s)", rc)

    # --- Light entity discovery ---
    light_disco = {
        "name": "Cafe String Lights",
        "unique_id": "cafe_vibe_rgb",
        "object_id": "cafe_vibe",
        "command_topic": LIGHT_CMD,
        "state_topic": LIGHT_STATE,
        "availability_topic": LIGHT_AVAIL,
        "schema": "json",
        "color_mode": True,
        "supported_color_modes": ["rgb"],
        "brightness": True,
        "brightness_scale": 255,
        "effect": True,
        "effect_list": [SOLID_COLOR] + EFFECT_NAMES,
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": HA_DEVICE,
    }
    client.publish(LIGHT_DISCO, json.dumps(light_disco), retain=True)

    # --- Speed number entity discovery ---
    speed_disco = {
        "name": "Cafe Lights Effect Speed",
        "unique_id": "cafe_vibe_speed",
        "object_id": "cafe_vibe_speed",
        "command_topic": SPEED_CMD,
        "state_topic": SPEED_STATE,
        "availability_topic": LIGHT_AVAIL,
        "min": 1,
        "max": 100,
        "step": 1,
        "unit_of_measurement": "%",
        "icon": "mdi:speedometer",
        "device": HA_DEVICE,
    }
    client.publish(SPEED_DISCO, json.dumps(speed_disco), retain=True)

    # --- Per-bulb switch discovery ---
    for i in range(BULB_COUNT):
        n = i + 1
        bulb_disco = {
            "name": f"Cafe Bulb {n}",
            "unique_id": f"cafe_vibe_bulb_{n}",
            "object_id": f"cafe_bulb_{n}",
            "command_topic": f"{PREFIX}/switch/cafe_bulb_{n}/set",
            "state_topic": f"{PREFIX}/switch/cafe_bulb_{n}/state",
            "availability_topic": LIGHT_AVAIL,
            "icon": "mdi:lightbulb-outline",
            "device": HA_DEVICE,
        }
        client.publish(f"{PREFIX}/switch/cafe_bulb_{n}/config", json.dumps(bulb_disco), retain=True)

    client.publish(LIGHT_AVAIL, "online", retain=True)

    # Subscribe to all command topics
    client.subscribe(LIGHT_CMD)
    client.subscribe(SPEED_CMD)
    for i in range(BULB_COUNT):
        client.subscribe(f"{PREFIX}/switch/cafe_bulb_{i+1}/set")

    log.info("Discovery published, subscribed to commands")

    read_state()
    publish_all()


def on_message(client, userdata, msg):
    topic = msg.topic
    payload_str = msg.payload.decode()

    try:
        # --- Speed command ---
        if topic == SPEED_CMD:
            pct = float(payload_str)
            speed = speed_from_pct(pct)
            set_effect_speed(speed)
            return

        # --- Bulb switch commands ---
        if topic.startswith(f"{PREFIX}/switch/cafe_bulb_"):
            parts = topic.split("/")
            bulb_id = parts[2]  # cafe_bulb_N
            n = int(bulb_id.split("_")[-1])
            on = payload_str.upper() == "ON"
            set_bulb(n - 1, on)
            return

        # --- Light commands (JSON) ---
        payload = json.loads(payload_str)
        log.info("Light command: %s", payload)

        state_cmd = payload.get("state")
        effect_cmd = payload.get("effect")
        color_cmd = payload.get("color")
        brightness_cmd = payload.get("brightness")

        # Power off
        if state_cmd == "OFF":
            set_power(False)
            return

        # Effect selection
        if effect_cmd:
            if effect_cmd == SOLID_COLOR:
                with state_lock:
                    r = current_state["color"]["r"]
                    g = current_state["color"]["g"]
                    b = current_state["color"]["b"]
                set_color(r, g, b)
                return
            else:
                brightness = None
                if brightness_cmd is not None:
                    brightness = brightness_from_ha(brightness_cmd)
                set_effect(effect_cmd, brightness=brightness)
                return

        # Brightness change (while in effect mode)
        if brightness_cmd is not None and color_cmd is None:
            with state_lock:
                mode = current_state["mode"]
            if mode == "effect":
                set_effect_brightness(brightness_from_ha(brightness_cmd))
                return

        # Color change
        if color_cmd:
            r = color_cmd.get("r", 255)
            g = color_cmd.get("g", 255)
            b = color_cmd.get("b", 255)
            set_color(r, g, b)
            return

        # Plain ON
        if state_cmd == "ON":
            set_power(True)
            return

    except Exception as e:
        log.error("Error handling command on %s: %s", topic, e)


def on_disconnect(client, userdata, flags, rc, properties=None):
    log.warning("MQTT disconnected (rc=%s)", rc)


def main():
    global mqtt_client

    ensure_single_instance()
    log.info("Starting cafe lights MQTT bridge (pid=%d)", os.getpid())
    connect_device()

    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="cafe_bridge")
    if MQTT_USER:
        mqtt_client.username_pw_set(MQTT_USER, MQTT_PASS)
    mqtt_client.will_set(LIGHT_AVAIL, "offline", retain=True)
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message
    mqtt_client.on_disconnect = on_disconnect
    mqtt_client.connect(MQTT_HOST, MQTT_PORT, 60)

    def state_loop():
        while True:
            time.sleep(POLL_INTERVAL)
            try:
                read_state()
                publish_all()
            except Exception as e:
                log.error("State refresh error: %s", e)
                try:
                    connect_device()
                except:
                    pass

    t = threading.Thread(target=state_loop, daemon=True)
    t.start()

    mqtt_client.loop_forever()


if __name__ == "__main__":
    main()
