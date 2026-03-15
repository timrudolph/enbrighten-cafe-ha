# Enbrighten Cafe → Home Assistant (MQTT Bridge)

Full local control of **Enbrighten Cafe Wi-Fi Color Changing String Lights** in Home Assistant — RGB colors, all 28 built-in effects with speed/brightness control, and individual bulb on/off toggling.

The official Tuya integration only exposes on/off for these lights. This bridge talks directly to the device over LAN using the local Tuya protocol (no cloud dependency) and exposes everything to HA via MQTT auto-discovery.

## What You Get

| Entity | Type | Controls |
|--------|------|----------|
| `light.cafe_vibe` | Light | On/off, RGB color picker, brightness, effect dropdown (28 effects + solid color) |
| `number.cafe_vibe_speed` | Number | Effect animation speed (1–100%) |
| `switch.cafe_bulb_1` – `switch.cafe_bulb_24` | Switch | Toggle individual bulbs on/off |

All entities appear under a single **"Cafe String Lights"** device in HA.

## Requirements

- **Home Assistant** with the [Mosquitto MQTT broker](https://github.com/home-assistant/addons/tree/master/mosquitto) add-on (or any MQTT broker)
- **Python 3.9+** on a machine that can reach the lights on your local network
- **Tuya device credentials** (device ID, IP, and local key)
- The lights must be set up in the **SmartLife** or **Tuya Smart** app first

## Getting Your Tuya Credentials

You need three things from your device: the **Device ID**, **Local IP**, and **Local Key**.

### Option A: TinyTuya Wizard (recommended)

1. Create a Tuya IoT developer account at [iot.tuya.com](https://iot.tuya.com)
2. Create a Cloud Project and link your SmartLife/Tuya Smart app account
3. Run the TinyTuya setup wizard:
   ```bash
   pip install tinytuya
   python -m tinytuya wizard
   ```
4. Follow the prompts — it will discover your devices and output the Device ID, IP, and Local Key

### Option B: Manual via Tuya IoT Platform

1. Log in to [iot.tuya.com](https://iot.tuya.com) → Cloud → your project → Devices
2. Find your string lights and note the **Device ID**
3. Get the **Local Key** from the device details (API Explorer → `GET /v1.0/devices/{device_id}` → `local_key` field)
4. Find the **Local IP** by checking your router's DHCP table or running `python -m tinytuya scan`

## Setup

### 1. Clone and configure

```bash
git clone https://github.com/timrudolph/enbrighten-cafe-ha.git
cd enbrighten-cafe-ha
cp .env.example .env
```

Edit `.env` with your credentials:

```bash
TUYA_DEVICE_ID=your_device_id
TUYA_DEVICE_IP=10.0.x.x
TUYA_LOCAL_KEY=your_local_key
MQTT_HOST=your_ha_ip
MQTT_USER=your_mqtt_user
MQTT_PASS=your_mqtt_password
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Run

```bash
# Load env and run
export $(grep -v '^#' .env | xargs) && python cafe_mqtt_bridge.py
```

The bridge will connect to the lights, publish MQTT discovery configs, and the entities will appear in HA automatically.

### 4. Make it persistent

The bridge needs to stay running. Here are a few options:

#### systemd (Linux / HA OS with SSH)

Create `/etc/systemd/system/cafe-bridge.service`:

```ini
[Unit]
Description=Cafe Lights MQTT Bridge
After=network.target mosquitto.service

[Service]
Type=simple
EnvironmentFile=/path/to/your/.env
ExecStart=/usr/bin/python3 /path/to/cafe_mqtt_bridge.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now cafe-bridge
```

#### Home Assistant SSH Add-on

If you run this on your HA box via the [SSH & Web Terminal add-on](https://github.com/hassio-addons/addon-ssh), add to the add-on's `init_commands`:

```yaml
init_commands:
  - pip install tinytuya paho-mqtt
  - >-
    TUYA_DEVICE_ID=xxx TUYA_DEVICE_IP=10.0.x.x TUYA_LOCAL_KEY=xxx
    MQTT_HOST=localhost MQTT_USER=homeassistant MQTT_PASS=xxx
    nohup python3 /homeassistant/scripts/cafe_mqtt_bridge.py &
```

Copy the script to `/homeassistant/scripts/` (accessible via Samba or SSH). The bridge will start automatically whenever the SSH add-on restarts.

#### Docker

```bash
docker run -d --restart=unless-stopped --name cafe-bridge \
  --env-file .env \
  python:3.12-slim \
  bash -c "pip install tinytuya paho-mqtt && python /app/cafe_mqtt_bridge.py"
```

(Mount the script with `-v $(pwd)/cafe_mqtt_bridge.py:/app/cafe_mqtt_bridge.py`)

## Network Notes

These lights are Tuya devices that typically land on a dedicated IoT VLAN if you've segmented your network. The bridge needs direct IP access to the lights — if your HA box and lights are on different subnets, the bridge must run on a host that can reach both the lights and the MQTT broker.

Common setups:
- **Flat network:** Everything on the same subnet — just run the bridge anywhere
- **IoT VLAN:** Run the bridge on a host with access to both VLANs (e.g., your HA box if it has a second NIC on the IoT VLAN)

## Protocol Reference

This bridge was built by reverse-engineering the Tuya data points (DPs) by sniffing traffic between the SmartLife app and the device using TinyTuya.

### DP 20 — Power

Simple boolean. `True` = on, `False` = off.

### DP 106 — Color & Effects

Two formats:

**Solid color:** `ff00012c03e80#00RRGGBB`
- Fixed prefix + `#` separator + `00` + RGB hex values

**Effects:** `MMPPSSSSBBBB` (12 hex characters)

| Position | Description | Range |
|----------|-------------|-------|
| `MM` | Effect mode ID | See table below |
| `PP` | Sub-parameter (effect-specific) | Varies |
| `SSSS` | Speed | `000a` (10) to `03e8` (1000) |
| `BBBB` | Brightness | `000a` (10) to `03e8` (1000) |

### DP 104 — Per-Bulb On/Off

A string of `1`s and `0`s, one character per bulb. Length matches your bulb count (24 for the standard string).

Example: `011111111111111111111111` = first bulb off, rest on.

### Complete Effect Table

| Mode | Param | Default Speed | Name |
|------|-------|---------------|------|
| `03` | `01` | `012c` | Rainbow |
| `02` | `0f` | `01f4` | Halloween |
| `04` | `0c` | `012c` | July 4th |
| `05` | `05` | `012c` | Christmas |
| `06` | `0c` | `01f4` | Mardi Gras |
| `07` | `01` | `012c` | Love |
| `08` | `05` | `00c8` | Fall |
| `09` | `00` | `0064` | Clover |
| `0a` | `00` | `012c` | Spring |
| `10` | `09` | `00c8` | Witches' Brew |
| `11` | `0e` | `01f4` | Frankenstein |
| `30` | `01` | `01f4` | Winter Wonderland |
| `31` | `0d` | `01f4` | Candy Cane |
| `32` | `05` | `012c` | Classic Christmas |
| `33` | `01` | `012c` | Bubbly |
| `34` | `04` | `00c8` | High Tide |
| `35` | `04` | `012c` | Cosmic |
| `36` | `15` | `01f4` | Mermaid |
| `37` | `13` | `01f4` | Aurora |
| `38` | `01` | `0064` | Tranquil |
| `39` | `12` | `0190` | Tropical Vibes |
| `3a` | `15` | `012c` | Santa's Helper |
| `3b` | `05` | `01f4` | Chroma |
| `3c` | `09` | `01f4` | Solar Flare |
| `3d` | `0b` | `0320` | Hero |
| `3e` | `04` | `012c` | Pop Art |
| `3f` | `14` | `0320` | Stormy Night |
| `40` | `05` | `0190` | Fiesta Glow |

## Compatibility

Tested with the **Enbrighten Cafe Wi-Fi Color Changing Vintage String Lights**. Should work with other Enbrighten Cafe string lights that use the SmartLife app and Tuya protocol 3.5. May also work with other Tuya-based string lights that use the same DP structure (106/104) — your mileage may vary.

## Troubleshooting

**Bridge can't connect to device**
- Verify the IP, Device ID, and Local Key are correct
- Make sure the device is on the same network (or reachable via routing)
- Try `python -m tinytuya scan` to find the device on your network

**Entities don't appear in HA**
- Check that your MQTT broker is running and the credentials are correct
- Look in HA → Settings → Devices → search "Cafe" — they should auto-discover
- Check the bridge logs for connection errors

**Commands work but state doesn't update**
- The bridge polls the device every 60 seconds (configurable via `POLL_INTERVAL`)
- If the SmartLife app is also controlling the lights, there may be a brief delay before HA reflects the change

**"Not in effect mode, ignoring speed change"**
- The speed slider only works when an effect is active — it doesn't apply to solid colors

## License

MIT
