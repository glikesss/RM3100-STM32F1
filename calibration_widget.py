
import time

import numpy as np
import pyqtgraph.opengl as gl

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QSpinBox, QProgressBar,
    QGridLayout, QGroupBox
)


class CalibrationWidget(QWidget):
    command_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

        self.samples = []
        self.offset = None
        self.matrix = None
        self.coverage = None

        self.state = "idle"
        self.duration = 120
        self.deadline = 0
        self.last_render = 0

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.update_timer)

        self.build_ui()

    @property
    def is_collecting(self):
        return self.state == "collecting"

    def build_ui(self):
        root = QVBoxLayout(self)

        controls = QHBoxLayout()

        controls.addWidget(QLabel("Длительность:"))

        self.duration_box = QSpinBox()
        self.duration_box.setRange(10, 1800)
        self.duration_box.setSingleStep(10)
        self.duration_box.setValue(120)
        self.duration_box.setSuffix(" сек")

        controls.addWidget(self.duration_box)

        self.start_button = QPushButton("Начать калибровку")
        self.start_button.clicked.connect(self.start_calibration)
        controls.addWidget(self.start_button)

        self.stop_button = QPushButton("Завершить сбор")
        self.stop_button.clicked.connect(self.finish_collection)
        self.stop_button.setEnabled(False)
        controls.addWidget(self.stop_button)

        self.apply_button = QPushButton("Применить к STM32")
        self.apply_button.clicked.connect(self.apply_calibration)
        self.apply_button.setEnabled(False)
        controls.addWidget(self.apply_button)

        controls.addStretch()
        root.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        root.addWidget(self.progress)

        info = QHBoxLayout()

        self.time_label = QLabel("Время: —")
        self.count_label = QLabel("Измерений: 0")
        self.status_label = QLabel("Состояние: отключено")
        self.quality_label = QLabel("Покрытие: —")

        for label in (
            self.time_label,
            self.count_label,
            self.status_label,
            self.quality_label
        ):
            info.addWidget(label)

        root.addLayout(info)

        body = QHBoxLayout()

        self.view = gl.GLViewWidget()
        self.view.setBackgroundColor("#151b26")
        self.view.setCameraPosition(
            distance=550,
            elevation=25,
            azimuth=42
        )

        body.addWidget(self.view, 3)

        side = QVBoxLayout()

        stats = QGroupBox("Диапазоны измерений")
        grid = QGridLayout(stats)

        grid.addWidget(QLabel("Ось"), 0, 0)
        grid.addWidget(QLabel("Min"), 0, 1)
        grid.addWidget(QLabel("Max"), 0, 2)

        self.minimum_labels = []
        self.maximum_labels = []

        for i, axis in enumerate(("X", "Y", "Z")):
            grid.addWidget(QLabel(axis), i + 1, 0)

            minimum = QLabel("—")
            maximum = QLabel("—")

            grid.addWidget(minimum, i + 1, 1)
            grid.addWidget(maximum, i + 1, 2)

            self.minimum_labels.append(minimum)
            self.maximum_labels.append(maximum)

        side.addWidget(stats)

        self.description = QLabel(
            "Вращайте датчик вокруг всех трёх осей. "
            "Старайтесь охватить максимально разнообразные "
            "пространственные ориентации."
        )

        self.description.setWordWrap(True)
        self.description.setAlignment(Qt.AlignmentFlag.AlignTop)

        side.addWidget(self.description)
        side.addStretch()

        body.addLayout(side, 2)
        root.addLayout(body, 1)

        self.add_scene()

    def add_scene(self):
        grid = gl.GLGridItem()
        grid.setSize(600, 600)
        grid.setSpacing(50, 50)
        self.view.addItem(grid)

        axes = [
            ((260, 0, 0), (1, 0.3, 0.3, 1)),
            ((0, 260, 0), (0.3, 1, 0.3, 1)),
            ((0, 0, 260), (0.3, 0.5, 1, 1))
        ]

        for endpoint, color in axes:
            self.view.addItem(
                gl.GLLinePlotItem(
                    pos=np.array([[0, 0, 0], endpoint]),
                    color=color,
                    width=2,
                    antialias=True
                )
            )

        self.scatter = gl.GLScatterPlotItem(
            pos=np.zeros((1, 3)),
            color=(0.2, 0.8, 1, 0.8),
            size=3,
            pxMode=True
        )

        self.view.addItem(self.scatter)

    # ---------------------------------------------------------
    # Collection
    # ---------------------------------------------------------

    def start_calibration(self):
        if self.state not in ("idle", "finished", "failed"):
            return

        self.samples.clear()

        self.offset = None
        self.matrix = None
        self.coverage = None

        self.duration = self.duration_box.value()

        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.apply_button.setEnabled(False)

        self.progress.setValue(0)
        self.progress.setFormat("Переключение в RAW...")

        self.state = "awaiting_raw"
        self.status_label.setText("Состояние: ожидание RAW")

        self.command_requested.emit("MODE=RAW")

    def handle_device_line(self, line):
        if line.startswith("ERROR,"):
            self.state = "failed"
            self.start_button.setEnabled(True)
            self.stop_button.setEnabled(False)

            self.description.setText(
                f"Ошибка устройства: {line}"
            )
            return True

        if line == "ACK,MODE,RAW":
            if self.state == "awaiting_raw":
                self.state = "collecting"

                self.deadline = (
                    time.monotonic() + self.duration
                )

                self.timer.start()

                self.stop_button.setEnabled(True)

                self.status_label.setText(
                    "Состояние: сбор данных"
                )

                self.description.setText(
                    "Вращайте датчик во всех направлениях. "
                    "Точки отображаются в реальном времени."
                )

                return True

        if line == "ACK,OFFSET":
            if self.state == "applying_offset":
                values = ",".join(
                    f"{v:.9f}"
                    for v in self.matrix.reshape(-1)
                )

                self.state = "applying_matrix"
                self.command_requested.emit(
                    f"MATRIX={values}"
                )

                return True

        if line == "ACK,MATRIX":
            if self.state == "applying_matrix":
                self.state = "applying_mode"
                self.command_requested.emit("MODE=CAL")
                return True

        if line == "ACK,MODE,CAL":
            if self.state == "applying_mode":
                self.state = "reading_back"
                self.readback_offset = False
                self.readback_matrix = False

                self.command_requested.emit("GET_CAL")
                return True

        if line.startswith("CAL,OFFSET,"):
            if self.state == "reading_back":
                try:
                    values = np.array([
                        float(v) for v in line.split(",")[2:5]
                    ])

                    self.readback_offset = np.allclose(
                        values, self.offset,
                        rtol=1e-5, atol=1e-4
                    )
                except ValueError:
                    self.readback_offset = False

                return True

        if line.startswith("CAL,MATRIX,"):
            if self.state == "reading_back":
                try:
                    values = np.array([
                        float(v) for v in line.split(",")[2:11]
                    ]).reshape(3, 3)

                    self.readback_matrix = np.allclose(
                        values, self.matrix,
                        rtol=1e-5, atol=1e-4
                    )
                except (ValueError, IndexError):
                    self.readback_matrix = False

                return True

        if line == "ACK,GET_CAL":
            if self.state == "reading_back":
                success = (
                    self.readback_offset
                    and self.readback_matrix
                )

                self.state = "finished" if success else "failed"

                self.status_label.setText(
                    "Коэффициенты проверены"
                    if success
                    else "Ошибка проверки коэффициентов"
                )

                self.description.setText(
                    "Коэффициенты записаны и проверены."
                    if success
                    else "STM32 вернула коэффициенты, "
                         "отличающиеся от рассчитанных."
                )

                self.start_button.setEnabled(True)
                return True

        return False

    def add_raw_sample(self, x, y, z):
        if not self.is_collecting:
            return

        sample = np.array([x, y, z], dtype=float)

        if not np.all(np.isfinite(sample)):
            return

        self.samples.append(sample)

        if len(self.samples) % 10 != 0:
            return

        data = np.asarray(self.samples)

        self.count_label.setText(
            f"Измерений: {len(data)}"
        )

        minimum = data.min(axis=0)
        maximum = data.max(axis=0)

        for i in range(3):
            self.minimum_labels[i].setText(
                f"{minimum[i]:.0f}"
            )

            self.maximum_labels[i].setText(
                f"{maximum[i]:.0f}"
            )

        now = time.monotonic()

        # Limit OpenGL updates to approximately 8 FPS.
        if now - self.last_render >= 0.12:
            visible = data

            if len(visible) > 12000:
                step = max(1, len(visible) // 12000)
                visible = visible[::step]

            self.scatter.setData(
                pos=visible,
                size=3
            )

            self.last_render = now

    def update_timer(self):
        if self.state != "collecting":
            return

        remaining = max(
            0,
            self.deadline - time.monotonic()
        )

        elapsed = self.duration - remaining

        self.time_label.setText(
            f"Время: {elapsed:.1f} / {self.duration} сек"
        )

        self.progress.setValue(
            int(elapsed / self.duration * 1000)
        )

        if remaining <= 0:
            self.finish_collection()

    def finish_collection(self):
        if self.state != "collecting":
            return

        self.timer.stop()

        self.stop_button.setEnabled(False)

        self.state = "fitting"

        self.progress.setFormat("Расчёт эллипсоида...")

        self.calculate_calibration()

    # ---------------------------------------------------------
    # Ellipsoid fitting
    # ---------------------------------------------------------

    def calculate_calibration(self):
        data = np.asarray(self.samples, dtype=float)

        if len(data) < 100:
            self.fail(
                f"Недостаточно данных: {len(data)}. "
                "Необходимо минимум 100 измерений."
            )
            return

        try:
            mean = data.mean(axis=0)
            scale = data.std(axis=0)

            if np.any(scale <= 0):
                raise ValueError(
                    "Недостаточный разброс измерений."
                )

            u = (data - mean) / scale

            x, y, z = u.T

            design = np.column_stack((
                x*x,
                y*y,
                z*z,
                2*x*y,
                2*x*z,
                2*y*z,
                x,
                y,
                z
            ))

            parameters, *_ = np.linalg.lstsq(
                design,
                np.ones(len(data)),
                rcond=None
            )

            A = np.array([
                [
                    parameters[0],
                    parameters[3],
                    parameters[4]
                ],
                [
                    parameters[3],
                    parameters[1],
                    parameters[5]
                ],
                [
                    parameters[4],
                    parameters[5],
                    parameters[2]
                ]
            ])

            b = parameters[6:9]

            if abs(np.linalg.det(A)) < 1e-12:
                raise ValueError(
                    "Вырожденная матрица эллипсоида."
                )

            center_u = -0.5 * np.linalg.solve(A, b)

            rho = (
                1.0
                + center_u @ A @ center_u
            )

            if rho <= 0:
                raise ValueError(
                    "Некорректный эллипсоид."
                )

            Q = A / rho

            eigenvalues, eigenvectors = np.linalg.eigh(Q)

            if np.any(eigenvalues <= 0):
                raise ValueError(
                    "Эллипсоид не является положительно определённым."
                )

            sqrt_Q = (
                eigenvectors
                @ np.diag(np.sqrt(eigenvalues))
                @ eigenvectors.T
            )

            offset = mean + scale * center_u

            radius = np.linalg.norm(
                data - offset,
                axis=1
            ).mean()

            matrix = (
                radius
                * np.diag(1.0 / scale)
                @ sqrt_Q
            )

            corrected = (data - offset) @ matrix

            magnitudes = np.linalg.norm(
                corrected,
                axis=1
            )

            directions = (
                corrected
                / magnitudes[:, None]
            )

            coverage = np.linalg.eigvalsh(
                np.cov(directions.T)
            )

            coverage /= coverage.sum()

            quality = coverage[0] / coverage[-1]

            mean_magnitude = magnitudes.mean()
            std_magnitude = magnitudes.std()

            relative_error = (
                100 * std_magnitude / mean_magnitude
            )

            self.offset = offset
            self.matrix = matrix
            self.coverage = coverage

            self.quality_label.setText(
                f"Покрытие: {quality:.3f}"
            )

            self.description.setText(
                f"Расчёт завершён.\n\n"
                f"Средний модуль: {mean_magnitude:.2f} counts\n"
                f"СКО: {std_magnitude:.2f} counts\n"
                f"Относительный разброс: {relative_error:.3f}%\n\n"
                f"Собственные значения покрытия:\n"
                f"{coverage}\n\n"
                + (
                    "Покрытие приемлемое."
                    if quality >= 0.05
                    else "Покрытие недостаточное. "
                         "Рекомендуется повторить сбор."
                )
            )

            self.state = "finished"

            self.apply_button.setEnabled(
                bool(quality >= 0.05)
            )

            self.start_button.setEnabled(True)

            self.progress.setValue(1000)
            self.progress.setFormat("Сбор завершён")

            self.status_label.setText(
                "Состояние: расчёт завершён"
            )

            self.command_requested.emit("MODE=CAL")

        except (
            ValueError,
            np.linalg.LinAlgError,
            FloatingPointError
        ) as error:

            self.fail(str(error))

    def fail(self, message):
        self.state = "failed"

        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.apply_button.setEnabled(False)

        self.status_label.setText(
            "Состояние: ошибка"
        )

        self.progress.setFormat(
            "Калибровка не рассчитана"
        )

        self.description.setText(
            message + "\nПопробуйте собрать данные заново."
        )

        self.command_requested.emit("MODE=CAL")

    # ---------------------------------------------------------
    # Applying calibration
    # ---------------------------------------------------------

    def apply_calibration(self):
        if self.offset is None or self.matrix is None:
            return

        if self.coverage is None:
            return

        if self.coverage[0] / self.coverage[-1] < 0.05:
            return

        self.apply_button.setEnabled(False)
        self.start_button.setEnabled(False)

        self.state = "applying_offset"

        values = ",".join(
            f"{v:.9f}" for v in self.offset
        )

        self.command_requested.emit(
            f"OFFSET={values}"
        )

    def on_connect(self):
        self.start_button.setEnabled(True)
        self.status_label.setText("Состояние: готово")

    def on_disconnect(self):
        self.timer.stop()

        self.state = "idle"

        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.apply_button.setEnabled(False)

        self.status_label.setText(
            "Состояние: отключено"
        )
