
import csv
import time
from datetime import datetime
from pathlib import Path

import serial

PORT = "COM4"
BAUDRATE = 115200
DURATION = 120

output_dir = Path(__file__).parent / "data"
output_dir.mkdir(exist_ok=True)

filename = output_dir / (
    f"rm3100_{datetime.now():%Y%m%d_%H%M%S}.csv"
)

print(f"Connecting to {PORT}...")

try:
    with serial.Serial(PORT, BAUDRATE, timeout=1) as ser:
        # Даём последовательному порту стабилизироваться
        time.sleep(2)
        ser.reset_input_buffer()

        print("Connected!")
        print("Calibration recording started.")
        print("Rotate the sensor slowly in all directions.")
        print(f"Duration: {DURATION} seconds\n")

        start = time.monotonic()
        samples = 0
        errors = 0

        with filename.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(["timestamp", "x_raw", "y_raw", "z_raw"])

            while time.monotonic() - start < DURATION:
                line = ser.readline().decode(
                    "ascii", errors="ignore"
                ).strip()

                if not line:
                    continue

                parts = line.split(",")

                if len(parts) != 3:
                    errors += 1
                    continue

                try:
                    x, y, z = map(int, parts)
                except ValueError:
                    errors += 1
                    continue

                elapsed = time.monotonic() - start

                writer.writerow([
                    f"{elapsed:.3f}", x, y, z
                ])

                samples += 1

                if samples % 20 == 0:
                    print(
                        f"\rTime: {elapsed:5.1f}s | "
                        f"Samples: {samples} | "
                        f"Errors: {errors}",
                        end="",
                        flush=True,
                    )

        print("\n\nRecording finished.")
        print(f"Samples: {samples}")
        print(f"Invalid lines: {errors}")
        print(f"Saved to: {filename}")

except serial.SerialException as exc:
    print(f"\nSerial error: {exc}")
    print("Check that COM4 is available and Serial Monitor is closed.")
