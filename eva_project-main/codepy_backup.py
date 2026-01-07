# code.py — BLE UART + DRV2605 haptics (music streaming only via RTP)

import time
import board
import busio
import digitalio
import adafruit_drv2605
from adafruit_ble import BLERadio
from adafruit_ble.advertising.standard import ProvideServicesAdvertisement
from adafruit_ble.services.nordic import UARTService

# -------------------- CONFIG --------------------
MOTOR_TYPE = "ERM"            # "ERM" or "LRA"
NAME = "HapticDevice"         # BLE name to advertise

STREAMING_ENABLED = True      # respond to A:<0..127> amplitude commands
# ------------------------------------------------

# Optional LED
try:
    led = digitalio.DigitalInOut(getattr(board, "LED", None))
    led.direction = digitalio.Direction.OUTPUT
except Exception:
    led = None

# BLE setup
ble = BLERadio()
try:
    ble.name = NAME
except Exception:
    pass

uart = UARTService()
adv = ProvideServicesAdvertisement(uart)
adv.complete_name = NAME
adv.connectable = True

# I2C + DRV2605
# (use SCL1/SDA1 if your board requires it; this matches your earlier code)
i2c = busio.I2C(scl=board.SCL1, sda=board.SDA1)
drv = adafruit_drv2605.DRV2605(i2c)

# Choose motor type
if MOTOR_TYPE.upper() == "LRA":
    try:
        drv.use_lra()
    except Exception:
        pass
else:
    try:
        drv.use_erm()
    except Exception:
        pass

# Enter Real-Time Playback (RTP) mode for streaming amplitude
try:
    drv.mode = adafruit_drv2605.MODE_REALTIME
    time.sleep(0.01)
    try:
        drv.realtime_value = 0
    except Exception:
        try:
            drv._write_u8(0x02, 0x00)  # direct write to RTP amplitude register
        except Exception:
            pass
except Exception as e:
    print("Failed to enter RTP mode:", e)

def rtp_set_amp(val: int):
    """Set 0..127 amplitude in RTP mode."""
    v = max(0, min(127, int(val)))
    try:
        drv.realtime_value = v
    except Exception:
        try:
            drv._write_u8(0x02, v)
        except Exception:
            pass

# State
buffer = ""
streaming_enabled = STREAMING_ENABLED

def handle_cmd(line: str):
    line = line.strip()
    if not line:
        return
    print("Received:", line)

    # Echo for host diagnostics
    try:
        uart.write(("OK: " + line + "\n").encode("utf-8"))
    except Exception as e:
        print("UART echo failed:", e)

    u = line.upper()

    # Optional: enable/disable streaming mode
    if u.startswith("AMODE:"):
        onoff = u.split(":", 1)[1].strip()
        global streaming_enabled
        streaming_enabled = (onoff == "ON")
        if not streaming_enabled:
            rtp_set_amp(0)
        return

    # Main streaming command: A:<0..127>
    if u.startswith("A:"):
        if streaming_enabled:
            try:
                v = int(line.split(":", 1)[1])
                rtp_set_amp(v)
            except Exception as e:
                print("Bad A:<val> format:", e)
                try:
                    uart.write(b"ERR: BAD_A\n")
                except Exception:
                    pass
        return

    # Ignore all other legacy commands (WRONG/RIGHT/BUZZ/STOP etc.)
    # This prevents any interruption of the music-driven RTP stream.

# Optional: clear old bonds once if you run into pairing issues
try:
    ble.erase_bonding()
    print("Cleared old BLE bonds")
except Exception as e:
    print("erase_bonding not supported:", e)

print("BLE ready; advertising as", NAME)

just_connected = False

# Main BLE connection loop
while True:
    if not ble.connected:
        try:
            ble.stop_advertising()
        except Exception:
            pass
        try:
            ble.start_advertising(adv)
            print("Advertising…")
        except Exception as e:
            print("start_advertising error:", e)
        just_connected = False

    if led:
        led.value = bool(ble.connected)

    while ble.connected:
        if not just_connected:
            print("Central connected")
            try:
                uart.write(b"READY\n")
            except Exception as e:
                print("UART READY write failed:", e)
            just_connected = True

        if uart.in_waiting:
            data = uart.read(uart.in_waiting)
            if data:
                buffer += data.decode("utf-8", "ignore")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    handle_cmd(line)
        time.sleep(0.005)  # small loop delay

    time.sleep(0.05)
