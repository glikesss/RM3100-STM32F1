# -*- coding: utf-8 -*-

import time

import numpy as np
import pyqtgraph.opengl as gl

from pyqtgraph.opengl import GLTextItem

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
)

from collections import deque

class Vector3DWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        self.view = gl.GLViewWidget()
        self.view.setCameraPosition(
            distance=150,
            elevation=25,
            azimuth=45
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.view)

        self.vector_item = None
        self.trail_item = None
        self.vector_history = deque(maxlen=150)
        self.compass_items = []

        self._add_grid()
        self._add_axes()
        self._add_origin()

    def _add_grid(self):
        grid = gl.GLGridItem()
        grid.setSize(100, 100)
        grid.setSpacing(10, 10)
        grid.setColor((0.45, 0.45, 0.45, 0.35))
        self.view.addItem(grid)

    def _add_axes(self):
        axis_length = 52.0
        arrow_size = 4.0

        axes = [
            ("X", np.array([1.0, 0.0, 0.0]), (1.0, 0.30, 0.30, 1.0)),
            ("Y", np.array([0.0, 1.0, 0.0]), (0.30, 0.90, 0.48, 1.0)),
            ("Z", np.array([0.0, 0.0, 1.0]), (0.35, 0.62, 1.0, 1.0)),
        ]

        for name, direction, color in axes:
            end = direction * axis_length

            # Основная линия оси
            axis = gl.GLLinePlotItem(
                pos=np.array([-end, end]),
                color=color,
                width=2,
                antialias=True,
                mode="lines"
            )
            self.view.addItem(axis)

            # Наконечник стрелки
            if name == "X":
                wing1 = np.array([0, arrow_size, 0])
                wing2 = np.array([0, -arrow_size, 0])
            elif name == "Y":
                wing1 = np.array([arrow_size, 0, 0])
                wing2 = np.array([-arrow_size, 0, 0])
            else:
                wing1 = np.array([arrow_size, 0, 0])
                wing2 = np.array([-arrow_size, 0, 0])

            head = gl.GLLinePlotItem(
                pos=np.array([
                    end,
                    end - direction * arrow_size + wing1,
                    end,
                    end - direction * arrow_size + wing2
                ]),
                color=color,
                width=2,
                antialias=True,
                mode="lines"
            )
            self.view.addItem(head)

            # Подпись непосредственно на оси
            # Буквы в локальных плоскостях 3D-сцены
            # Положение и ориентация подписей
            if name == "X":
                center = end * 0.90 + np.array([0, 4, 0])
                u = (0, 1, 0)
                v = (0, 0, 1)

            elif name == "Y":
                center = end * 0.90 + np.array([4, 0, 0])
                u = (1, 0, 0)
                v = (0, 0, 1)

            else:  # Z
                center = end * 0.90 + np.array([0, 4, 0])
                u = (0, 1, 0)
                v = (0, 0, 1)

            self._add_axis_letter(
                name,
                center,
                u,
                v,
                color
            )

    def _add_origin(self):
        origin = gl.GLScatterPlotItem(
            pos=np.array([[0.0, 0.0, 0.0]]),
            color=(1.0, 1.0, 1.0, 1.0),
            size=8,
            pxMode=True
        )
        self.view.addItem(origin)



    def _build_smooth_spherical_trail(self, points, subdivisions=10):
        points = np.asarray(points, dtype=float)

        if len(points) < 3:
            return points

        # Радиус сферы — медиана модулей измерений.
        radii = np.linalg.norm(points, axis=1)
        radius = float(np.median(radii))

        if not np.isfinite(radius) or radius < 1e-9:
            return points

        # Проекция исходных измерений на сферу.
        directions = points / np.maximum(
            radii[:, np.newaxis],
            1e-12
        )

        directions *= radius

        # Дублируем крайние точки для интерполяции концов.
        padded = np.vstack([
            directions[0],
            directions,
            directions[-1]
        ])

        smooth_points = []

        # Кубическая интерполяция Catmull–Rom.
        for i in range(1, len(padded) - 2):
            p0 = padded[i - 1]
            p1 = padded[i]
            p2 = padded[i + 1]
            p3 = padded[i + 2]

            for j in range(subdivisions):
                t = j / subdivisions
                t2 = t * t
                t3 = t2 * t

                point = 0.5 * (
                    2.0 * p1
                    + (-p0 + p2) * t
                    + (2*p0 - 5*p1 + 4*p2 - p3) * t2
                    + (-p0 + 3*p1 - 3*p2 + p3) * t3
                )

                # Повторная проекция на поверхность сферы.
                norm = np.linalg.norm(point)

                if norm > 1e-9:
                    point = point * (radius / norm)
                else:
                    point = p1.copy()

                smooth_points.append(point)

        smooth_points.append(directions[-1])

        return np.asarray(smooth_points, dtype=float)

    def update_vector(self, x, y=None, z=None):
        if y is None and z is None:
            vector = np.asarray(x, dtype=float)
        else:
            vector = np.asarray([x, y, z], dtype=float)

        if vector.shape != (3,) or not np.all(np.isfinite(vector)):
            return

        vector = vector.copy()
        vector = np.divide(vector, np.sqrt(vector[0]**2 + vector[1]**2 + vector[2]**2) / 60)

        self.vector_history.append(vector)

        # Удаляем предыдущий след.
        if self.trail_item is not None:
            self.view.removeItem(self.trail_item)
            self.trail_item = None

        # Строим сглаженный след на сфере.
        if len(self.vector_history) >= 3:
            smooth_trail = self._build_smooth_spherical_trail(
                list(self.vector_history),
                subdivisions=10
            )

            self.trail_item = gl.GLLinePlotItem(
                pos=smooth_trail,
                color=(0.35, 0.75, 1.0, 0.65),
                width=2,
                antialias=True,
                mode="line_strip"
            )

            self.view.addItem(self.trail_item)

        # Обновляем текущий вектор.
        if self.vector_item is not None:
            self.view.removeItem(self.vector_item)

        self.vector_item = gl.GLLinePlotItem(
            pos=np.array([
                [0.0, 0.0, 0.0],
                vector
            ]),
            color=(1.0, 0.85, 0.15, 1.0),
            width=4,
            antialias=True,
            mode="lines"
        )

        self.view.addItem(self.vector_item)


    def set_compass_mode(self, enabled):
        for item in self.compass_items:
            self.view.removeItem(item)

        self.compass_items.clear()

        if not enabled:
            return

        directions = [
            ("С", (0, 55, 0)),
            ("Ю", (0, -55, 0)),
            ("В", (55, 0, 0)),
            ("З", (-55, 0, 0)),
            ("СВ", (39, 39, 0)),
            ("СЗ", (-39, 39, 0)),
            ("ЮВ", (39, -39, 0)),
            ("ЮЗ", (-39, -39, 0)),
        ]

        for name, position in directions:
            item = gl.GLTextItem(
                pos=position,
                text=name,
                color=(1.0, 1.0, 1.0, 1.0),
                font=QFont("Segoe UI", 11, QFont.Weight.Bold)
            )
            item.setDepthValue(100)
            self.view.addItem(item)
            self.compass_items.append(item)
            
    def _add_axis_letter(self, name, center, u, v, color):
        # Буквы построены из отрезков в локальной плоскости.
        glyphs = {
            "X": [
                ((0, 0), (4, 6)),
                ((0, 6), (4, 0)),
            ],
            "Y": [
                ((0, 6), (2, 3)),
                ((4, 6), (2, 3)),
                ((2, 3), (2, 0)),
            ],
            "Z": [
                ((0, 6), (4, 6)),
                ((4, 6), (0, 0)),
                ((0, 0), (4, 0)),
            ],
        }

        scale = 1.2
        points = []

        for start, end in glyphs[name]:
            for x, y in (start, end):
                point = (
                    np.asarray(center, dtype=float)
                    + np.asarray(u, dtype=float) * (x - 2) * scale
                    + np.asarray(v, dtype=float) * (y - 3) * scale
                )
                points.append(point)

        item = gl.GLLinePlotItem(
            pos=np.asarray(points),
            color=color,
            width=4,
            antialias=True,
            mode="lines"
        )

        self.view.addItem(item)