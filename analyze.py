import re
import urllib.request
import numpy as np
from html.parser import HTMLParser

URL = "https://toolsina.com/ru/paste-share-text/p/cmx38k7wy0f83q0vbl1nkkcdc/"

class TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

print("Downloading measurements...")
request = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
html = urllib.request.urlopen(request, timeout=30).read().decode("utf-8")
parser = TextParser()
parser.feed(html)
page = "\n".join(parser.parts)

rows = re.findall(
    r"(\d+\.\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)",
    page
)

rows = list(dict.fromkeys(rows))
print(f"Unique samples: {len(rows)}")

if len(rows) < 100:
    raise RuntimeError(f"Too few measurements found: {len(rows)}")

data = np.array([[int(r[1]), int(r[2]), int(r[3])] for r in rows], dtype=float)

print(f"Samples: {len(data)}")
print("RAW MIN:", data.min(axis=0))
print("RAW MAX:", data.max(axis=0))

# Normalize coordinates for numerical stability.
mean = data.mean(axis=0)
scale = data.std(axis=0)
u = (data - mean) / scale

x, y, z = u.T

# Fit a general ellipsoid:
# u.T @ A @ u + b.T @ u = 1
D = np.column_stack([
    x*x, y*y, z*z,
    2*x*y, 2*x*z, 2*y*z,
    x, y, z
])

p, *_ = np.linalg.lstsq(D, np.ones(len(data)), rcond=None)

A = np.array([
    [p[0], p[3], p[4]],
    [p[3], p[1], p[5]],
    [p[4], p[5], p[2]]
])
b = p[6:9]

if np.linalg.det(A) == 0:
    raise RuntimeError("Invalid ellipsoid: singular matrix")

center_u = -0.5 * np.linalg.solve(A, b)
rho = 1.0 + center_u @ A @ center_u

if rho <= 0:
    raise RuntimeError("Invalid ellipsoid: non-positive radius")

Q = A / rho
eigenvalues, V = np.linalg.eigh(Q)

if np.any(eigenvalues <= 0):
    raise RuntimeError("Invalid ellipsoid: not positive definite")

sqrtQ = V @ np.diag(np.sqrt(eigenvalues)) @ V.T

center = mean + scale * center_u

# Preserve approximately the original average field magnitude.
radius = np.linalg.norm(data - center, axis=1).mean()

# Row-vector correction:
# corrected = (raw - center) @ MATRIX
M = radius * np.diag(1.0 / scale) @ sqrtQ

corrected = (data - center) @ M
norms = np.linalg.norm(corrected, axis=1)

directions = corrected / norms[:, None]
coverage = np.linalg.eigvalsh(np.cov(directions.T))
coverage /= coverage.sum()

print("\n--- HARD IRON CENTER ---")
print(np.round(center, 3))

print("\n--- SOFT IRON MATRIX ---")
print(np.round(M, 6))

print("\n--- CORRECTED FIELD ---")
print(f"Mean magnitude: {norms.mean():.2f}")
print(f"Std deviation:  {norms.std():.2f}")
print(f"Relative error: {100 * norms.std() / norms.mean():.2f}%")

print("\n--- DIRECTION COVERAGE ---")
print("Eigenvalue shares:", np.round(coverage, 4))
print("Smallest/largest:", round(coverage[0] / coverage[-1], 4))

print("\nAnalysis complete.")
