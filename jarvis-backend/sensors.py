import requests
import asyncio
import os
from dotenv import load_dotenv

from modules.config import get_settings
from modules.log_redact import redact

# --- CONFIGURATION ---
load_dotenv(override=True)
API_KEY = os.getenv("OPENWEATHER_API_KEY")
CITY = "Ichhapur" # Your primary base of operations
BASE_URL = "https://api.openweathermap.org/data/2.5/weather"

def home_city() -> str:
    return get_settings().jarvis_city or CITY


async def get_weather_data():
    """Fetches real-time weather for the dashboard and brain."""
    # 'requests' is a blocking library: in a thread it doesn't block the async loop
    return await asyncio.to_thread(fetch_weather)


def fetch_weather():
    """The weather in his city right now, or None. Blocks for up to 5 s."""
    try:
        params = {
            "q": home_city(),
            "appid": API_KEY,
            "units": "metric" # For Celsius
        }
        
        response = requests.get(BASE_URL, params=params, timeout=5)
        data = response.json()
        
        if response.status_code == 200:
            weather = {
                "temp": round(data["main"]["temp"]),
                "condition": data["weather"][0]["main"],
                "humidity": data["main"]["humidity"],
                "city": params["q"]
            }
            print(f"[SENSORS] weather ok: {weather['city']} {weather['temp']} C, "
                  f"{weather['condition']}, humidity {weather['humidity']}%", flush=True)
            return weather
        else:
            print(f"[SENSORS] Weather API Error: {response.status_code} {redact(data.get('message'), API_KEY)}")
            return None
    except Exception as e:
        # the text of a requests error has the whole URL, the key included
        print(f"[SENSORS] Connection Error: {redact(e, API_KEY)}")
        return None

_cpu_primed = False
_prev_net = None  # (monotonic_ts, bytes_sent, bytes_recv)


def _psutil():
    import psutil
    return psutil


def get_system_telemetry():
    """Fetches real-time local system telemetry using psutil (non-blocking)."""
    global _cpu_primed, _prev_net
    import time

    try:
        psutil = _psutil()
        if not _cpu_primed:
            psutil.cpu_percent(interval=None)
            _cpu_primed = True
        cpu = psutil.cpu_percent(interval=None)
        per_core = [round(float(c), 1) for c in psutil.cpu_percent(interval=None, percpu=True)]
        ram = psutil.virtual_memory()
        disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
        uptime_seconds = time.time() - psutil.boot_time()
        uptime_hours = round(uptime_seconds / 3600, 1)

        up_kbps = down_kbps = 0.0
        try:
            net = psutil.net_io_counters()
            now = time.monotonic()
            if _prev_net is not None and now > _prev_net[0]:
                dt = now - _prev_net[0]
                up_kbps = max(0.0, (net.bytes_sent - _prev_net[1]) / dt / 1024.0)
                down_kbps = max(0.0, (net.bytes_recv - _prev_net[2]) / dt / 1024.0)
            _prev_net = (now, net.bytes_sent, net.bytes_recv)
        except Exception:
            pass

        battery = None
        try:
            b = psutil.sensors_battery()
            battery = None if b is None else round(float(b.percent), 1)
        except Exception:
            battery = None

        try:
            rss_mb = psutil.Process().memory_info().rss / (1024 ** 2)
        except Exception:
            rss_mb = 0.0

        # Dynamic status based on system health
        if cpu > 90 or ram.percent > 90:
            status = "CRITICAL"
        elif cpu > 70 or ram.percent > 75:
            status = "ELEVATED"
        else:
            status = "NOMINAL"

        return {
            "cpu_percent": round(cpu, 1),
            "cpu_per_core": per_core,
            "ram_percent": round(ram.percent, 1),
            "ram_used_gb": round(ram.used / (1024**3), 1),
            "ram_total_gb": round(ram.total / (1024**3), 1),
            "disk_percent": round(disk.percent, 1),
            "disk_free_gb": round(disk.free / (1024**3), 1),
            "net_up_kbps": round(up_kbps, 1),
            "net_down_kbps": round(down_kbps, 1),
            "battery_percent": battery,
            "uptime_hours": uptime_hours,
            "proc_rss_mb": round(rss_mb, 1),
            "status": status
        }
    except Exception as e:
        print(f"[SENSORS] Telemetry Error: {e}")
        return {
            "cpu_percent": 0, "ram_percent": 0, "ram_used_gb": 0,
            "ram_total_gb": 0, "disk_percent": 0, "disk_free_gb": 0,
            "uptime_hours": 0, "status": "OFFLINE"
        }
