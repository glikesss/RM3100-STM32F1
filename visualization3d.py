# -*- coding: utf-8 -*-

import time

import numpy as np
import pyqtgraph.opengl as gl

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
)


class Vector3DWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.history = []
        self.max_history = 300
        self.vector_length = 42.0
        self.current_direction = np.array([0.0, 0.0, 1.0])
        self.target_direction = self.current_direction.copy()
        self.last_animation_time = time.monotonic()
        self.last_trace_update = 0.0

        self.setMinimumSize(400, 400)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        header = QHBoxLayout()

        title = QLabel("Ориентация магнитного поля")
        title.setStyleSheet(
            "color: #f0f3f8; font-size: 17px; font-weight: 600;"
        )

        self.compass_button = QPushButton("Компас: выкл.")
        self.compass_button.setCheckable(True)
        self.compass_button.setCursor(Qt.PointingHandCursor)
        self.compass_button.toggled.connect(self.set_compass_mode)
        self.compass_button.setStyleSheet("""
            QPushButton {
                color: #dce4ef;
                background: #303846;
                border: 1px solid #465267;
                border-radius: 6px;
                padding: 6px 12px;
            }
            QPushButton:checked {
                color: #ffffff;
                background: #245c72;
                border-color: #36b9df;
            }
        """)

        self.reset_button = QPushButton("Сбросить вид")
        self.reset_button.setCursor(Qt.PointingHandCursor)
        self.reset_button.clicked.connect(self.reset_camera)
        self.reset_button.setStyleSheet("""
            QPushButton {
                color: #dce4ef;
                background: #303846;
                border: 1px solid #465267;
                border-radius: 6px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                background: #3d495b;
            }
        """)

        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.compass_button)
        header.addWidget(self.reset_button)
        root.addLayout(header)

        subtitle = QLabel(
            "Стрелка показывает направление поля. "
            "Поверните сцену мышью для обзора."
        )
        subtitle.setStyleSheet("color: #9ba8ba; font-size: 11px;")
        root.addWidget(subtitle)

        self.angle_label = QLabel("Азимут: —    Угол места: —")
        self.angle_label.setStyleSheet(
            "color: #dce4ef; font-size: 12px; font-weight: 600; "
            "padding: 3px 0;"
        )
        root.addWidget(self.angle_label)

        self.view = gl.GLViewWidget()
        self.view.setBackgroundColor("#151b26")
        self.view.setCameraPosition(
            distance=125,
            elevation=25,
            azimuth=42
        )
        root.addWidget(self.view, 1)

        self._add_grid()
        self._add_axes()

        self.vector_item = gl.GLLinePlotItem(
            pos=np.zeros((2, 3)),
            color=(1.0, 0.72, 0.20, 1.0),
            width=4,
            antialias=True,
            mode="line_strip"
        )
        self.view.addItem(self.vector_item)

        self.arrow_head = gl.GLLinePlotItem(
            pos=np.zeros((4, 3)),
            color=(1.0, 0.72, 0.20, 1.0),
            width=3,
            antialias=True,
            mode="lines"
        )
        self.view.addItem(self.arrow_head)

        self.trace_item = gl.GLLinePlotItem(
            pos=np.zeros((1, 3)),
            color=(0.15, 0.82, 0.95, 0.75),
            width=2,
            antialias=True,
            mode="line_strip"
        )
        self.view.addItem(self.trace_item)

        # Compass convention in the sensor coordinate frame:
        # +Y = North, +X = East. This is not geographic alignment
        # until the sensor is physically aligned/calibrated.
        self.compass_items = []
        compass_ring = np.array([
            [18.0 * np.cos(a), 18.0 * np.sin(a), 0.0]
            for a in np.linspace(0.0, 2.0 * np.pi, 97)
        ])
        ring_item = gl.GLLinePlotItem(
            pos=compass_ring, color=(0.45, 0.78, 0.90, 0.8),
            width=2, antialias=True, mode="line_strip"
        )
        self.view.addItem(ring_item)
        self.compass_items.append(ring_item)

        for label, position, color in [
            ("С", (0, 24, 0), (1.0, 0.35, 0.30, 1.0)),
            ("СВ", (17, 17, 0), (0.75, 0.84, 0.94, 1.0)),
            ("В", (24, 0, 0), (0.35, 0.90, 0.55, 1.0)),
            ("ЮВ", (17, -17, 0), (0.75, 0.84, 0.94, 1.0)),
            ("Ю", (0, -24, 0), (0.85, 0.90, 0.98, 1.0)),
            ("ЮЗ", (-17, -17, 0), (0.75, 0.84, 0.94, 1.0)),
            ("З", (-24, 0, 0), (0.85, 0.90, 0.98, 1.0)),
            ("СЗ", (-17, 17, 0), (0.75, 0.84, 0.94, 1.0)),
        ]:
            item = gl.GLTextItem(
                pos=position, text=label, color=color,
                font=QFont("Segoe UI", 16, QFont.Bold)
            )
            self.view.addItem(item)
            self.compass_items.append(item)

        self.compass_pointer = gl.GLLinePlotItem(
            pos=np.zeros((2, 3)), color=(1.0, 0.35, 0.25, 1.0),
            width=3, antialias=True, mode="line_strip"
        )
        self.view.addItem(self.compass_pointer)
        self.compass_items.append(self.compass_pointer)
        self.set_compass_mode(False)

        self.animation_timer = QTimer(self)
        self.animation_timer.setInterval(16)
        self.animation_timer.timeout.connect(self._animate_vector)
        self.animation_timer.start()

        legend = QHBoxLayout()
        legend.setSpacing(16)

        legend.addWidget(self._legend_item("#ffb838", "Вектор поля"))
        legend.addWidget(self._legend_item("#26d1f2", "История направления"))
        legend.addStretch()

        root.addLayout(legend)

    def _legend_item(self, color, text):
        label = QLabel(f"●  {text}")
        label.setStyleSheet(
            f"color: {color}; font-size: 11px;"
        )
        return label

    def _add_grid(self):
        grid = gl.GLGridItem()
        grid.setSize(100, 100)
        grid.setSpacing(10, 10)
        grid.setColor((0.35, 0.42, 0.53, 0.30))
        grid.setDepthValue(10)
        self.view.addItem(grid)

    def _add_axes(self):
        axis_length = 52.0
        arrow_size = 4.0

        axes = [
            ("X", (1.0, 0.30, 0.30, 1.0), [1, 0, 0]),
            ("Y", (0.30, 0.90, 0.48, 1.0), [0, 1, 0]),
            ("Z", (0.35, 0.62, 1.0, 1.0), [0, 0, 1]),
        ]

        for name, color, direction in axes:
            direction = np.array(direction, dtype=float)
            end = direction * axis_length

            axis = gl.GLLinePlotItem(
                pos=np.array([
                    -end,
                    end
                ]),
                color=color,
                width=2.5,
                antialias=True,
                mode="line_strip"
            )
            self.view.addItem(axis)

            # Две линии наконечника положительного направления оси.
            if name == "X":
                wings = [
                    end + [-arrow_size, arrow_size, 0],
                    end,
                    end + [-arrow_size, -arrow_size, 0],
                ]
            elif name == "Y":
                wings = [
                    end + [arrow_size, -arrow_size, 0],
                    end,
                    end + [-arrow_size, -arrow_size, 0],
                ]
            else:
                wings = [
                    end + [arrow_size, 0, -arrow_size],
                    end,
                    end + [-arrow_size, 0, -arrow_size],
                ]

            head = gl.GLLinePlotItem(
                pos=np.array(wings),
                color=color,
                width=2.5,
                antialias=True,
                mode="lines"
            )
            self.view.addItem(head)

            text = gl.GLTextItem(
                pos=end * 1.12,
                text=name,
                color=color,
                font=QFont("Segoe UI", 13, QFont.Bold)
            )
            self.view.addItem(text)

        # Cardinal directions are attached directly to the positive and
        # negative ends of the sensor X/Y axes in the 3D scene.
        direction_labels = [
            ("Восток", (59, 0, 0), (1.0, 0.48, 0.40, 1.0)),
            ("Запад", (-59, 0, 0), (1.0, 0.48, 0.40, 1.0)),
            ("Север", (0, 59, 0), (0.40, 0.95, 0.58, 1.0)),
            ("Юг", (0, -59, 0), (0.40, 0.95, 0.58, 1.0)),
            ("Вверх", (0, 0, 59), (0.48, 0.70, 1.0, 1.0)),
            ("Вниз", (0, 0, -59), (0.48, 0.70, 1.0, 1.0)),
        ]
        for label, position, color in direction_labels:
            direction_text = gl.GLTextItem(
                pos=position,
                text=label,
                color=color,
                font=QFont("Segoe UI", 11, QFont.Bold)
            )
            self.view.addItem(direction_text)

        origin = gl.GLTextItem(
            pos=(0, 0, 0),
            text="0",
            color=(0.85, 0.89, 0.96, 1.0),
            font=QFont("Segoe UI", 9)
        )
        self.view.addItem(origin)

    def set_compass_mode(self, enabled):
        for item in self.compass_items:
            item.setVisible(enabled)
        self.compass_button.setText(
            "Компас: вкл." if enabled else "Компас: выкл."
        )

    def update_vector(self, bx, by, bz):
        vector = np.array([bx, by, bz], dtype=float)
        magnitude = np.linalg.norm(vector)
        if not np.isfinite(magnitude) or magnitude < 1e-9:
            return
        self.target_direction = vector / magnitude
        now = time.monotonic()
        if now - self.last_trace_update >= 0.08:
            self.history.append(self.target_direction * self.vector_length)
            if len(self.history) > self.max_history:
                self.history.pop(0)
            self.last_trace_update = now

    def _animate_vector(self):
        now = time.monotonic()
        dt = min(now - self.last_animation_time, 0.1)
        self.last_animation_time = now
        alpha = 1.0 - np.exp(-dt / 0.12)
        blended = (
            self.current_direction * (1.0 - alpha)
            + self.target_direction * alpha
        )
        norm = np.linalg.norm(blended)
        if norm > 1e-9:
            self.current_direction = blended / norm
        direction = self.current_direction
        endpoint = direction * self.vector_length
        horizontal = np.array([direction[0], direction[1], 0.0])
        horizontal_norm = np.linalg.norm(horizontal)
        if horizontal_norm > 1e-8:
            compass_end = horizontal / horizontal_norm * 25.0
            self.compass_pointer.setData(
                pos=np.array([[0.0, 0.0, 0.0], compass_end])
            )
            azimuth = (np.degrees(np.arctan2(direction[0], direction[1])) + 360.0) % 360.0
            azimuth_text = f"{azimuth:06.2f}°"
        else:
            self.compass_pointer.setData(pos=np.zeros((2, 3)))
            azimuth_text = "не определён"

        elevation = np.degrees(np.arctan2(direction[2], horizontal_norm))
        self.angle_label.setText(
            f"Азимут A: {azimuth_text}    "
            f"Угол места ε: {elevation:+.2f}°"
        )
        self.vector_item.setData(
            pos=np.array([[0.0, 0.0, 0.0], endpoint])
        )
        helper = np.array([0.0, 0.0, 1.0])
        if abs(np.dot(direction, helper)) > 0.9:
            helper = np.array([0.0, 1.0, 0.0])
        side = np.cross(direction, helper)
        side_norm = np.linalg.norm(side)
        if side_norm < 1e-9:
            return
        side /= side_norm
        back = endpoint - direction * 6.0
        wing1 = back + side * 2.8
        wing2 = back - side * 2.8
        self.arrow_head.setData(
            pos=np.array([endpoint, wing1, endpoint, wing2])
        )
        if self.history:
            self.trace_item.setData(pos=np.array(self.history))

    def reset_camera(self):
        self.view.setCameraPosition(
            distance=125,
            elevation=25,
            azimuth=42
        )
