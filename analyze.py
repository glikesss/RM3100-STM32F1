import csv
import sys
from pathlib import Path

import numpy as np


def load_measurements(csv_path: Path) -> np.ndarray:
    required = {"x_raw", "y_raw", "z_raw"}

    with csv_path.open("r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(
                f"CSV must contain columns: {', '.join(sorted(required))}"
            )

        samples = []
        for line_number, row in enumerate(reader, start=2):
            try:
                sample = [float(row["x_raw"]), float(row["y_raw"]), float(row["z_raw"])]
            except (TypeError, ValueError):
                continue
            if np.all(np.isfinite(sample)):
                samples.append(sample)

    data = np.asarray(samples, dtype=float)
    if len(data) < 100:
        raise RuntimeError(
            f"Too few valid measurements in {csv_path}: {len(data)} (need at least 100)"
        )
    return data


def main() -> None:
    data_dir = Path(__file__).parent / "data"

    if len(sys.argv) > 1:
        csv_path = Path(sys.argv[1]).expanduser()
        if not csv_path.is_absolute():
            csv_path = Path.cwd() / csv_path
    else:
        csv_files = sorted(
            data_dir.glob("*.csv"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not csv_files:
            raise FileNotFoundError(
                f"No CSV files found in {data_dir}. Run collect.py first "
                "or pass a CSV path as an argument."
            )
        csv_path = csv_files[0]

    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    print(f"Loading measurements from: {csv_path}")
    data = load_measurements(csv_path)

    print(f"Samples: {len(data)}")
    print("RAW MIN:", data.min(axis=0))
    print("RAW MAX:", data.max(axis=0))

    # Normalize coordinates for numerical stability.
    mean = data.mean(axis=0)
    scale = data.std(axis=0)
    if np.any(scale <= 0):
        raise RuntimeError("Invalid dataset: at least one axis has no variation")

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

    if abs(np.linalg.det(A)) < 1e-12:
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

    if np.any(norms <= 0):
        raise RuntimeError("Invalid corrected measurements: zero magnitude")

    directions = corrected / norms[:, None]
    coverage = np.linalg.eigvalsh(np.cov(directions.T))
    coverage /= coverage.sum()

    print("\\n--- HARD IRON CENTER ---")
    print(np.round(center, 3))

    print("\\n--- SOFT IRON MATRIX ---")
    print(np.round(M, 6))

    print("\\n--- CORRECTED FIELD ---")
    print(f"Mean magnitude: {norms.mean():.2f}")
    print(f"Std deviation:  {norms.std():.2f}")
    print(f"Relative error: {100 * norms.std() / norms.mean():.2f}%")

    print("\\n--- DIRECTION COVERAGE ---")
    print("Eigenvalue shares:", np.round(coverage, 4))
    print("Smallest/largest:", round(coverage[0] / coverage[-1], 4))

    print("\\n--- FIRMWARE CONSTANTS ---")
    print(f"OFFSET_X = {center[0]:.3f}f;")
    print(f"OFFSET_Y = {center[1]:.3f}f;")
    print(f"OFFSET_Z = {center[2]:.3f}f;")
    for i in range(3):
        for j in range(3):
            print(f"M{i}{j} = {M[i, j]: .6f}f;")

    print("\\nAnalysis complete.")


if __name__ == "__main__":
    main()
