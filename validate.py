import re
import urllib.request
import numpy as np
from html.parser import HTMLParser

URL = "https://toolsina.com/ru/paste-share-text/p/cmx38ta6e0f8aq0vb5q0282h7/"

CENTER = np.array([72.470, 43.565, -18.245])

MATRIX = np.array([
    [ 1.001378,  0.004415, -0.008825],
    [ 0.003579,  1.007212, -0.006520],
    [-0.004877, -0.004445,  0.997336]
])

class Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

print("Downloading independent dataset...")
req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")

parser = Parser()
parser.feed(html)
page = "\n".join(parser.parts)

rows = re.findall(
    r"(\d+\.\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)",
    page
)
rows = list(dict.fromkeys(rows))

data = np.array([[int(r[1]), int(r[2]), int(r[3])] for r in rows], dtype=float)

if len(data) < 100:
    raise RuntimeError("Not enough measurements")

corrected = (data - CENTER) @ MATRIX
magnitudes = np.linalg.norm(corrected, axis=1)

print(f"\nUnique samples: {len(data)}")
print("RAW MIN:", data.min(axis=0))
print("RAW MAX:", data.max(axis=0))

print("\n--- INDEPENDENT VALIDATION ---")
print(f"Mean magnitude: {magnitudes.mean():.2f}")
print(f"Std deviation:  {magnitudes.std():.2f}")
print(f"Relative error: {100 * magnitudes.std() / magnitudes.mean():.2f}%")
print(f"5th percentile: {np.percentile(magnitudes, 5):.2f}")
print(f"95th percentile: {np.percentile(magnitudes, 95):.2f}")

print("\n--- RESULT ---")
print("Calibration matrix was NOT refitted.")
print("Validation complete.")
