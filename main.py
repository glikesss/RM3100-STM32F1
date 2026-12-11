# -*- coding: utf-8 -*-

import sys
import time
import csv
import os
import statistics

from pathlib import Path
from datetime import datetime
from collections import deque

import serial
import serial.tools.list_ports
import pyqtgraph as pg

from PySide6.QtCore import Qt, QTimer, QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QSplitter,
    QSizePolicy,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QFileDialog,
    QMessageBox,
    QHeaderView,
    QCheckBox,
    QSpinBox,
    QAbstractItemView,
)

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

from visualization3d import Vector3DWidget
from calibration_widget import CalibrationWidget


DEVICE_MAX_RATE = 120


class SerialReader(QThread):
    line_received = Signal(str)
    error_occurred = Signal(str)

    def __init__(self, serial_port, parent=None):
        super().__init__(parent)
        self.serial_port = serial_port
        self._stop_requested = False

    def run(self):
        try:
            while not self._stop_requested:
                raw = self.serial_port.readline()

                if raw:
                    line = raw.decode(
                        "ascii",
                        errors="ignore",
                    ).strip()

                    self.line_received.emit(line)

        except (serial.SerialException, OSError) as error:
            if not self._stop_requested:
                self.error_occurred.emit(str(error))

    def stop(self):
        self._stop_requested = True
        self.wait(1000)


class MagnetometerApp(QMainWindow):

    CALIBRATION_ACTIVE_STATES = {
        "awaiting_raw",
        "collecting",
        "fitting",
        "applying_offset",
        "applying_matrix",
        "applying_mode",
        "reading_back",
    }

    def __init__(self):
        super().__init__()

        self.setWindowTitle("RM3100 | Magnetometer")
        self.resize(1500, 950)
        self.setMinimumSize(1000, 650)

        self.serial = None
        self.reader = None

        self.latest_measurement = None
        self.recovery_path = None
        self.recovery_file = None
        self.recovery_writer = None

        self.last_recovery_flush = 0.0
        self.start_time = time.monotonic()

        self.history_size = 500
        self.requested_rate = 20
        self.applied_rate = None
        self.rate_request_time = None

        self.last_visual_update = 0.0
        self.last_plot_update = 0.0

        self.pending_table_records = []
        self.max_table_rows = 2000

        self.calibration_lock = False

        self.times = deque(maxlen=self.history_size)

        self.values = [
            deque(maxlen=self.history_size)
            for _ in range(4)
        ]

        self.recording = False
        self.recording_start = None
        self.records = []

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_data)

        self.record_timer = QTimer(self)
        self.record_timer.timeout.connect(
            self.update_record_status
        )

        self.table_refresh_timer = QTimer(self)
        self.table_refresh_timer.setInterval(250)
        self.table_refresh_timer.timeout.connect(
            self.flush_record_table
        )

        self.init_ui()
        self.refresh_ports()
        self.offer_recovery()

    # ---------------------------------------------------------
    # Interface
    # ---------------------------------------------------------

    def init_ui(self):
        root = QWidget()
        self.setCentralWidget(root)

        layout = QVBoxLayout(root)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        # Header
        header = QHBoxLayout()

        title = QLabel("RM3100 Magnetometer")
        title.setObjectName("appTitle")

        header.addWidget(title)
        header.addStretch()

        self.port_box = QComboBox()
        self.port_box.setMinimumWidth(110)

        refresh_button = QPushButton("Обновить порты")
        refresh_button.clicked.connect(self.refresh_ports)

        self.connect_button = QPushButton("Подключить")
        self.connect_button.setObjectName("primaryButton")
        self.connect_button.clicked.connect(
            self.toggle_connection
        )

        header.addWidget(QLabel("COM-порт:"))
        header.addWidget(self.port_box)
        header.addWidget(refresh_button)
        header.addWidget(self.connect_button)

        header.addSpacing(12)
        header.addWidget(QLabel("Частота:"))

        self.rate_box = QSpinBox()
        self.rate_box.setRange(1, DEVICE_MAX_RATE)
        self.rate_box.setValue(20)
        self.rate_box.setSuffix(" Гц")
        self.rate_box.setMinimumWidth(105)
        self.rate_box.setKeyboardTracking(False)
        self.rate_box.setAccelerated(True)
        self.rate_box.setEnabled(False)
        self.rate_box.valueChanged.connect(
            self.apply_measurement_rate
        )

        header.addWidget(self.rate_box)

        self.rate_status = QLabel("Не подключено")
        header.addWidget(self.rate_status)

        layout.addLayout(header)

        # Measurement cards
        metrics = QGridLayout()
        metrics.setSpacing(10)

        self.labels = []

        names = [
            "Bx",
            "By",
            "Bz",
            "Magnitude",
        ]

        for i, name in enumerate(names):
            group = QGroupBox(name)
            group_layout = QVBoxLayout(group)

            label = QLabel("0.000")
            label.setObjectName("metricValue")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)

            unit = QLabel("µT")
            unit.setObjectName("metricUnit")
            unit.setAlignment(Qt.AlignmentFlag.AlignCenter)

            group_layout.addWidget(label)
            group_layout.addWidget(unit)

            metrics.addWidget(group, 0, i)
            self.labels.append(label)

        layout.addLayout(metrics)

        # Recording controls
        recording_group = QGroupBox("Запись измерений")
        recording_layout = QHBoxLayout(recording_group)

        self.record_button = QPushButton("● Начать запись")
        self.record_button.setObjectName("recordButton")
        self.record_button.setEnabled(False)
        self.record_button.clicked.connect(
            self.start_recording
        )

        self.stop_button = QPushButton("■ Остановить")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(
            self.stop_recording
        )

        self.csv_button = QPushButton("Экспорт CSV")
        self.csv_button.setEnabled(False)
        self.csv_button.clicked.connect(self.export_csv)

        self.excel_button = QPushButton("Экспорт Excel")
        self.excel_button.setEnabled(False)
        self.excel_button.clicked.connect(self.export_excel)

        self.record_count_label = QLabel("Измерений: 0")
        self.record_time_label = QLabel(
            "Время записи: 00:00:00"
        )

        self.statistics_enabled = QCheckBox(
            "Статистика в экспорте"
        )
        self.statistics_enabled.setChecked(True)

        self.statistics_interval = QComboBox()

        self.statistics_interval.addItem("0,5 с", 0.5)
        self.statistics_interval.addItem("1 с", 1.0)
        self.statistics_interval.addItem("2 с", 2.0)
        self.statistics_interval.addItem("5 с", 5.0)
        self.statistics_interval.addItem("10 с", 10.0)
        self.statistics_interval.addItem("30 с", 30.0)
        self.statistics_interval.addItem(
            "Только после остановки",
            0,
        )

        self.statistics_interval.setCurrentIndex(
            self.statistics_interval.findData(0)
        )

        self.statistics_interval.currentIndexChanged.connect(
            self.reset_statistics_interval
        )

        recording_layout.addWidget(self.record_button)
        recording_layout.addWidget(self.stop_button)
        recording_layout.addSpacing(12)
        recording_layout.addWidget(self.record_count_label)
        recording_layout.addWidget(self.record_time_label)
        recording_layout.addWidget(self.statistics_enabled)
        recording_layout.addWidget(QLabel("Интервал:"))
        recording_layout.addWidget(self.statistics_interval)
        recording_layout.addStretch()
        recording_layout.addWidget(self.csv_button)
        recording_layout.addWidget(self.excel_button)

        layout.addWidget(recording_group)

        # Tabs
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # Monitoring tab
        monitor_tab = QWidget()
        monitor_layout = QVBoxLayout(monitor_tab)
        monitor_layout.setContentsMargins(0, 6, 0, 0)

        self.plot_panel = QWidget()
        plot_layout = QVBoxLayout(self.plot_panel)
        plot_layout.setContentsMargins(0, 0, 0, 0)

        self.plot = pg.PlotWidget()
        self.plot.setBackground("#171c26")
        self.plot.setLabel(
            "left",
            "Magnetic field",
            units="µT",
        )
        self.plot.setLabel(
            "bottom",
            "Time",
            units="s",
        )
        self.plot.showGrid(
            x=True,
            y=True,
            alpha=0.25,
        )
        self.plot.addLegend()

        self.plot.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )

        colors = [
            "#ff6666",
            "#62d68b",
            "#62a6ff",
            "#eeeeee",
        ]

        self.curves = []

        for name, color in zip(names, colors):
            curve = self.plot.plot(
                pen=pg.mkPen(color, width=2),
                name=name,
            )

            self.curves.append(curve)

        plot_layout.addWidget(self.plot)

        self.vector_widget = Vector3DWidget()

        self.splitter = QSplitter(
            Qt.Orientation.Horizontal
        )
        self.splitter.setChildrenCollapsible(False)

        self.splitter.addWidget(self.plot_panel)
        self.splitter.addWidget(self.vector_widget)

        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([700, 700])

        monitor_layout.addWidget(self.splitter, 1)

        controls = QHBoxLayout()

        controls.addWidget(
            QLabel("Режим отображения:")
        )

        self.split_button = QPushButton("Рядом")
        self.plot_button = QPushButton("Только графики")
        self.view3d_button = QPushButton("Только 3D")

        self.split_button.clicked.connect(
            lambda: self.set_view_mode("split")
        )

        self.plot_button.clicked.connect(
            lambda: self.set_view_mode("plot")
        )

        self.view3d_button.clicked.connect(
            lambda: self.set_view_mode("3d")
        )

        controls.addWidget(self.split_button)
        controls.addWidget(self.plot_button)
        controls.addWidget(self.view3d_button)
        controls.addStretch()

        self.status = QLabel("Отключено")
        self.status.setObjectName("statusLabel")

        controls.addWidget(self.status)
        monitor_layout.addLayout(controls)

        self.tabs.addTab(
            monitor_tab,
            "Мониторинг",
        )

        # Measurement table tab
        table_tab = QWidget()
        table_layout = QVBoxLayout(table_tab)

        table_info = QLabel(
            "Показаны последние 2000 измерений для плавной "
            "работы интерфейса. Полная запись без ограничений "
            "сохраняется в CSV и Excel."
        )

        table_info.setStyleSheet(
            "color: #9ba8ba;"
        )

        table_layout.addWidget(table_info)

        self.table = QTableWidget(0, 6)

        self.table.setHorizontalHeaderLabels([
            "Дата и время",
            "Время записи, с",
            "Bx, µT",
            "By, µT",
            "Bz, µT",
            "Модуль, µT",
        ])

        self.table.setAlternatingRowColors(True)

        self.table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )

        self.table.setSelectionMode(
            QTableWidget.SelectionMode.ExtendedSelection
        )

        self.table.verticalHeader().setVisible(False)

        self.table.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )

        self.table.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )

        self.table.verticalScrollBar().setSingleStep(12)
        self.table.horizontalScrollBar().setSingleStep(12)

        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )

        self.table.horizontalHeader().setStretchLastSection(True)

        table_layout.addWidget(self.table)

        self.tabs.addTab(
            table_tab,
            "Таблица измерений",
        )

        # Statistics tab
        stats_tab = QWidget()
        stats_layout = QVBoxLayout(stats_tab)

        stats_description = QLabel(
            "Статистика текущей записи. "
            "Используется выборочное стандартное отклонение."
        )

        stats_description.setStyleSheet(
            "color: #9ba8ba;"
        )

        stats_layout.addWidget(stats_description)

        self.statistics_table = QTableWidget(10, 5)

        self.statistics_table.setHorizontalHeaderLabels([
            "Показатель",
            "Bx (µT)",
            "By (µT)",
            "Bz (µT)",
            "Magnitude (µT)",
        ])

        self.statistics_table.verticalHeader().setVisible(False)

        self.statistics_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.statistics_table.setAlternatingRowColors(True)

        self.statistics_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )

        self.statistics_table.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )

        stats_layout.addWidget(self.statistics_table)

        self.tabs.addTab(
            stats_tab,
            "Статистика",
        )

        # Calibration tab
        self.calibration_widget = CalibrationWidget()

        self.calibration_widget.command_requested.connect(
            self.send_device_command
        )

        self.tabs.addTab(
            self.calibration_widget,
            "Калибровка",
        )

        self.set_view_mode("split")

    # ---------------------------------------------------------
    # View
    # ---------------------------------------------------------

    def set_view_mode(self, mode):
        if mode == "split":
            self.plot_panel.show()
            self.vector_widget.show()
            self.splitter.setSizes([700, 700])

        elif mode == "plot":
            self.vector_widget.hide()
            self.plot_panel.show()
            self.splitter.setSizes([1, 0])

        elif mode == "3d":
            self.plot_panel.hide()
            self.vector_widget.show()
            self.splitter.setSizes([0, 1])

    # ---------------------------------------------------------
    # Serial connection
    # ---------------------------------------------------------

    def refresh_ports(self):
        if self.serial is not None:
            return

        current = self.port_box.currentText()
        self.port_box.clear()

        for port in serial.tools.list_ports.comports():
            self.port_box.addItem(port.device)

        index = self.port_box.findText(current)

        if index >= 0:
            self.port_box.setCurrentIndex(index)

    def toggle_connection(self):
        if self.serial is not None:
            self.timer.stop()

            if self.recording:
                self.stop_recording()

            self.calibration_widget.on_disconnect()
            self.calibration_lock = False

            if self.reader is not None:
                self.reader.stop()
                self.reader = None

            try:
                self.serial.close()
            except (serial.SerialException, OSError):
                pass

            self.serial = None

            self.connect_button.setText("Подключить")
            self.record_button.setEnabled(False)
            self.rate_box.setEnabled(False)
            self.rate_status.setText("Не подключено")
            self.applied_rate = None
            self.rate_request_time = None
            self.status.setText("Отключено")

            return

        port = self.port_box.currentText()

        if not port:
            self.status.setText("COM-порт не найден")
            return

        try:
            self.serial = serial.Serial(
                port,
                115200,
                timeout=0.01,
            )

            self.serial.reset_input_buffer()

            self.start_time = time.monotonic()
            self.timer.start(33)

            self.reader = SerialReader(
                self.serial,
                self,
            )

            self.reader.line_received.connect(
                self.handle_serial_line
            )

            self.reader.error_occurred.connect(
                self.handle_serial_error
            )

            self.reader.start()

            self.connect_button.setText("Отключить")

            self.calibration_widget.on_connect()
            self.calibration_lock = False

            self.record_button.setEnabled(True)
            self.rate_box.setEnabled(True)
            self.rate_status.setText(
                "Отправка команды..."
            )

            self.status.setText(
                f"Подключено: {port}"
            )

            QTimer.singleShot(
                500,
                self.apply_measurement_rate,
            )

        except (serial.SerialException, OSError) as error:
            self.serial = None

            self.calibration_widget.on_disconnect()
            self.calibration_lock = False

            self.status.setText(
                f"Ошибка: {error}"
            )

    def send_device_command(self, command):
        """Отправляет команды через уже открытый COM-порт."""

        if self.serial is None or not self.serial.is_open:
            self.calibration_lock = False

            self.calibration_widget.handle_device_line(
                "ERROR,Нет подключения к STM32"
            )

            self.record_button.setEnabled(False)
            return

        if command == "MODE=RAW":
            if self.recording:
                self.calibration_widget.state = "idle"

                self.calibration_widget.start_button.setEnabled(
                    True
                )

                self.calibration_widget.stop_button.setEnabled(
                    False
                )

                self.calibration_widget.progress.setFormat(
                    "Сначала остановите запись измерений"
                )

                self.calibration_widget.status_label.setText(
                    "Состояние: запись активна"
                )

                return

            self.calibration_lock = True
            self.record_button.setEnabled(False)

        try:
            self.serial.write(
                (command + "\n").encode("ascii")
            )

            self.serial.flush()

            if command == "MODE=RAW":
                self.status.setText(
                    "Подготовка калибровки: RAW"
                )

            elif command == "MODE=CAL":
                self.status.setText(
                    "Возврат устройства в режим CAL"
                )

                if self.calibration_widget.state == "failed":
                    self.calibration_lock = False

                    self.record_button.setEnabled(
                        True
                    )

        except (serial.SerialException, OSError) as error:
            self.calibration_widget.handle_device_line(
                f"ERROR,Ошибка отправки команды: {error}"
            )

            self.calibration_lock = False

            self.record_button.setEnabled(
                self.serial is not None
            )

            self.status.setText(
                f"Ошибка команды калибровки: {error}"
            )

    def apply_measurement_rate(self, *_):
        if self.serial is None:
            return

        rate = self.rate_box.value()

        try:
            self.serial.write(
                f"RATE={int(rate)}\n".encode("ascii")
            )

            self.serial.flush()

            self.requested_rate = int(rate)
            self.rate_request_time = time.monotonic()

            self.rate_status.setText(
                f"Запрошено: {rate} Гц"
            )

        except (serial.SerialException, OSError) as error:
            self.rate_status.setText(
                "Ошибка отправки"
            )

            self.status.setText(
                f"Ошибка команды частоты: {error}"
            )

    def handle_device_message(self, line):
        parts = line.split(",")

        if (
            len(parts) >= 3
            and parts[0] == "ACK"
            and parts[1] == "RATE"
        ):
            try:
                rate = int(parts[2])
            except ValueError:
                return

            self.applied_rate = rate
            self.rate_request_time = None

            self.rate_status.setText(
                f"Установлено: {rate} Гц"
            )

            return

        if parts and parts[0] == "ERROR":
            self.rate_request_time = None

            self.rate_status.setText(
                f"Ошибка STM32: {','.join(parts[1:])}"
            )

            return

        if (
            len(parts) >= 3
            and parts[0] == "INFO"
            and parts[1] == "MAX_RATE"
        ):
            try:
                device_limit = max(
                    1,
                    int(parts[2]),
                )
            except ValueError:
                return

            self.rate_box.setMaximum(
                min(
                    DEVICE_MAX_RATE,
                    device_limit,
                )
            )

            if self.rate_box.value() > self.rate_box.maximum():
                self.rate_box.setValue(
                    self.rate_box.maximum()
                )

            self.rate_status.setText(
                f"Предел платы: {self.rate_box.maximum()} Гц"
            )

    # ---------------------------------------------------------
    # Recording
    # ---------------------------------------------------------
#2

## Часть 2/3 — запись, восстановление, статистика и экспорт


    def open_recovery_backup(self):
        folder = Path("records")
        folder.mkdir(parents=True, exist_ok=True)

        filename = datetime.now().strftime(
            "RM3100_%Y%m%d_%H%M%S_%f.partial.csv"
        )

        self.recovery_path = folder / filename
        self.recovery_file = open(
            self.recovery_path,
            "w",
            newline="",
            encoding="utf-8-sig"
        )

        self.recovery_writer = csv.writer(
            self.recovery_file,
            delimiter=";"
        )

        self.recovery_writer.writerow([
            "Timestamp",
            "Elapsed time (s)",
            "Bx (uT)",
            "By (uT)",
            "Bz (uT)",
            "Magnitude (uT)"
        ])

        self.recovery_file.flush()
        os.fsync(self.recovery_file.fileno())
        self.last_recovery_flush = time.monotonic()

    def close_recovery_backup(self, keep_backup=False):
        if self.recovery_file is not None:
            self.recovery_file.flush()
            os.fsync(self.recovery_file.fileno())
            self.recovery_file.close()

            self.recovery_file = None
            self.recovery_writer = None

        if self.recovery_path is not None and self.recovery_path.exists():
            if keep_backup:
                backup_path = self.recovery_path.with_name(
                    self.recovery_path.name.replace(
                        ".partial.csv",
                        ".backup.csv"
                    )
                )
                os.replace(self.recovery_path, backup_path)

            elif self.recovery_path.stat().st_size <= 100:
                self.recovery_path.unlink(missing_ok=True)

        self.recovery_path = None

    def offer_recovery(self):
        folder = Path("records")

        if not folder.exists():
            return

        candidates = sorted(
            folder.glob("*.partial.csv"),
            key=lambda path: path.stat().st_mtime,
            reverse=True
        )

        if not candidates:
            return

        path = candidates[0]

        answer = QMessageBox.question(
            self,
            "Найдена незавершённая запись",
            f"Обнаружен файл после аварийного завершения:\n"
            f"{path.name}\n"
            "Восстановить измерения?"
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        recovered = []

        with open(
            path,
            "r",
            newline="",
            encoding="utf-8-sig"
        ) as file:
            reader = csv.reader(file, delimiter=";")
            next(reader, None)

            for row in reader:
                if len(row) != 6:
                    continue

                try:
                    recovered.append((
                        row[0],
                        float(row[1]),
                        float(row[2]),
                        float(row[3]),
                        float(row[4]),
                        float(row[5])
                    ))
                except ValueError:
                    continue

        self.records = recovered
        self.csv_button.setEnabled(bool(recovered))
        self.excel_button.setEnabled(bool(recovered))

        self.record_count_label.setText(
            f"Измерений: {len(recovered)}"
        )

        if recovered:
            self.pending_table_records = list(
                recovered[-self.max_table_rows:]
            )

            self.flush_record_table()

            recovered_path = path.with_name(
                path.name.replace(
                    ".partial.csv",
                    ".recovered.csv"
                )
            )

            os.replace(path, recovered_path)

            self.status.setText(
                f"Восстановлено {len(recovered)} измерений"
            )

    def start_recording(self):
        if self.serial is None:
            return

        if self.calibration_lock:
            self.status.setText(
                "Запись недоступна во время калибровки"
            )
            return

        if (
            self.calibration_widget.state
            in self.CALIBRATION_ACTIVE_STATES
        ):
            self.status.setText(
                "Запись недоступна во время калибровки"
            )
            return

        self.open_recovery_backup()

        self.recording = True
        self.recording_start = time.monotonic()
        self.last_statistics_update = 0

        self.records.clear()
        self.pending_table_records.clear()
        self.table.setRowCount(0)
        self.statistics_table.clearContents()

        self.record_button.setEnabled(False)
        self.stop_button.setEnabled(True)

        self.csv_button.setEnabled(False)
        self.excel_button.setEnabled(False)

        self.record_count_label.setText("Измерений: 0")
        self.record_time_label.setText(
            "Время записи: 00:00:00"
        )

        self.record_timer.start(500)
        self.table_refresh_timer.start()

        self.status.setText("Идёт запись измерений")

    def stop_recording(self, auto_save=True):
        if not self.recording:
            return

        self.recording = False

        self.record_timer.stop()
        self.table_refresh_timer.stop()
        self.flush_record_table()

        self.record_button.setEnabled(
            self.serial is not None
            and not self.calibration_lock
        )

        self.stop_button.setEnabled(False)

        has_records = bool(self.records)

        if has_records:
            self.update_statistics_table()

        self.csv_button.setEnabled(has_records)
        self.excel_button.setEnabled(has_records)

        self.status.setText("Запись остановлена")

        if auto_save and has_records:
            try:
                path = self.save_csv_automatic()

                self.status.setText(
                    f"Запись сохранена: {path.name}"
                )

                self.close_recovery_backup(keep_backup=True)

            except (OSError, csv.Error) as error:
                QMessageBox.warning(
                    self,
                    "Ошибка автосохранения",
                    str(error)
                )

        # Keep the partial file if autosave failed.
        if self.recovery_file is not None:
            self.close_recovery_backup(keep_backup=False)

    def reset_statistics_interval(self, index):
        self.last_statistics_update = time.monotonic()

        if self.recording and self.records:
            self.update_statistics_table()

    def update_record_status(self):
        if not self.recording or self.recording_start is None:
            return

        elapsed = int(
            time.monotonic() - self.recording_start
        )

        hours = elapsed // 3600
        minutes = (elapsed % 3600) // 60
        seconds = elapsed % 60

        self.record_time_label.setText(
            f"Время записи: {hours:02}:{minutes:02}:{seconds:02}"
        )

        self.record_count_label.setText(
            f"Измерений: {len(self.records)}"
        )

        interval = self.statistics_interval.currentData()

        if (
            self.recording
            and self.records
            and interval > 0
            and time.monotonic() - self.last_statistics_update >= interval
        ):
            self.update_statistics_table()
            self.last_statistics_update = time.monotonic()

    def add_measurement_to_record(self, measurements):
        if not self.recording:
            return

        elapsed = time.monotonic() - self.recording_start

        timestamp = datetime.now().astimezone().isoformat(
            timespec="milliseconds"
        )

        record = (
            timestamp,
            elapsed,
            *measurements
        )

        self.records.append(record)
        self.pending_table_records.append(record)

        if self.recovery_writer is not None:
            self.recovery_writer.writerow(record)

            now = time.monotonic()

            if now - self.last_recovery_flush >= 1.0:
                self.recovery_file.flush()
                os.fsync(self.recovery_file.fileno())
                self.last_recovery_flush = now

        self.csv_button.setEnabled(True)
        self.excel_button.setEnabled(True)

    def flush_record_table(self):
        if not self.pending_table_records:
            return

        self.table.setUpdatesEnabled(False)

        try:
            for record in self.pending_table_records:
                row = self.table.rowCount()
                self.table.insertRow(row)

                display_values = [
                    record[0],
                    f"{record[1]:.3f}",
                    *(f"{value:.3f}" for value in record[2:])
                ]

                for column, value in enumerate(display_values):
                    item = QTableWidgetItem(value)

                    if column > 0:
                        item.setTextAlignment(
                            Qt.AlignmentFlag.AlignRight
                            | Qt.AlignmentFlag.AlignVCenter
                        )

                    self.table.setItem(row, column, item)

            self.pending_table_records.clear()

            excess = (
                self.table.rowCount() - self.max_table_rows
            )

            if excess > 0:
                self.table.removeRows(0, excess)

            self.table.scrollToBottom()

        finally:
            self.table.setUpdatesEnabled(True)

    # ---------------------------------------------------------
    # Statistics
    # ---------------------------------------------------------

    def calculate_statistics(self):
        if not self.records:
            return []

        names = ["Bx", "By", "Bz", "Magnitude"]
        result = []

        for index, name in enumerate(names):
            data = [
                record[index + 2]
                for record in self.records
            ]

            count = len(data)
            mean = statistics.mean(data)

            std = (
                statistics.stdev(data)
                if count > 1
                else None
            )

            variance = (
                statistics.variance(data)
                if count > 1
                else None
            )

            relative = None

            if std is not None and abs(mean) > 1e-12:
                relative = std / abs(mean) * 100.0

            result.append({
                "name": name,
                "count": count,
                "mean": mean,
                "std": std,
                "variance": variance,
                "minimum": min(data),
                "maximum": max(data),
                "range": max(data) - min(data),
                "median": statistics.median(data),
                "standard_error": (
                    std / (count ** 0.5)
                    if std is not None
                    else None
                ),
                "relative": relative
            })

        return result

    def update_statistics_table(self):
        results = self.calculate_statistics()

        if not results:
            return

        rows = [
            ("Количество", "count"),
            ("Среднее", "mean"),
            ("Стандартное отклонение", "std"),
            ("Дисперсия", "variance"),
            ("Минимум", "minimum"),
            ("Максимум", "maximum"),
            ("Размах", "range"),
            ("Медиана", "median"),
            ("Стандартная ошибка среднего", "standard_error"),
            ("Относительное отклонение (%)", "relative")
        ]

        for row, (label, key) in enumerate(rows):
            self.statistics_table.setItem(
                row,
                0,
                QTableWidgetItem(label)
            )

            for column, result in enumerate(results, start=1):
                value = result[key]

                if value is None:
                    text = "—"
                elif key == "count":
                    text = str(value)
                else:
                    text = f"{value:.6f}"

                item = QTableWidgetItem(text)

                item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight
                    | Qt.AlignmentFlag.AlignVCenter
                )

                self.statistics_table.setItem(
                    row,
                    column,
                    item
                )

    def write_statistics_csv(self, path):
        results = self.calculate_statistics()

        with open(
            path,
            "w",
            newline="",
            encoding="utf-8-sig"
        ) as file:
            writer = csv.writer(file, delimiter=";")

            writer.writerow([
                "Parameter",
                "Bx",
                "By",
                "Bz",
                "Magnitude"
            ])

            rows = [
                ("Count", "count"),
                ("Mean (uT)", "mean"),
                ("Standard deviation (uT)", "std"),
                ("Variance (uT^2)", "variance"),
                ("Minimum (uT)", "minimum"),
                ("Maximum (uT)", "maximum"),
                ("Range (uT)", "range"),
                ("Median (uT)", "median"),
                ("Standard error (uT)", "standard_error"),
                ("Relative deviation (%)", "relative")
            ]

            for label, key in rows:
                values = []

                for result in results:
                    value = result[key]

                    values.append(
                        "" if value is None else f"{value:.6f}"
                    )

                writer.writerow([label, *values])

    # ---------------------------------------------------------
    # CSV export
    # ---------------------------------------------------------

    def write_csv(self, path):
        with open(
            path,
            "w",
            newline="",
            encoding="utf-8-sig"
        ) as file:
            writer = csv.writer(file, delimiter=";")

            writer.writerow([
                "Timestamp",
                "Elapsed time (s)",
                "Bx (uT)",
                "By (uT)",
                "Bz (uT)",
                "Magnitude (uT)"
            ])

            for record in self.records:
                writer.writerow([
                    record[0],
                    f"{record[1]:.6f}",
                    *(f"{value:.6f}" for value in record[2:])
                ])

        if self.statistics_enabled.isChecked():
            stats_path = Path(path).with_name(
                Path(path).stem + "_statistics.csv"
            )

            self.write_statistics_csv(stats_path)

    def save_csv_automatic(self):
        folder = Path("records")
        folder.mkdir(parents=True, exist_ok=True)

        filename = datetime.now().strftime(
            "RM3100_%Y%m%d_%H%M%S.csv"
        )

        path = folder / filename
        self.write_csv(path)

        return path

    def export_csv(self):
        if not self.records:
            return

        filename = datetime.now().strftime(
            "RM3100_%Y%m%d_%H%M%S.csv"
        )

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт измерений в CSV",
            filename,
            "CSV files (*.csv)"
        )

        if not path:
            return

        if not path.lower().endswith(".csv"):
            path += ".csv"

        try:
            self.write_csv(path)

            QMessageBox.information(
                self,
                "Экспорт завершён",
                f"Файл сохранён:\n{path}"
            )

        except (OSError, csv.Error) as error:
            QMessageBox.critical(
                self,
                "Ошибка экспорта",
                str(error)
            )

    # ---------------------------------------------------------
    # Excel export
    # ---------------------------------------------------------

    def export_excel(self):
        if not self.records:
            return

        filename = datetime.now().strftime(
            "RM3100_%Y%m%d_%H%M%S.xlsx"
        )

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт измерений в Excel",
            filename,
            "Excel files (*.xlsx)"
        )

        if not path:
            return

        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"

        try:
            self.write_excel(path)

            QMessageBox.information(
                self,
                "Экспорт завершён",
                f"Файл сохранён:\n{path}"
            )

        except (OSError, ValueError, PermissionError) as error:
            QMessageBox.critical(
                self,
                "Ошибка экспорта",
                str(error)
            )

    def write_excel(self, path):
        workbook = Workbook()

        sheet = workbook.active
        sheet.title = "Measurements"

        headers = [
            "Timestamp",
            "Elapsed time (s)",
            "Bx (µT)",
            "By (µT)",
            "Bz (µT)",
            "Magnitude (µT)"
        ]

        sheet.append(headers)

        for record in self.records:
            sheet.append([
                record[0],
                round(record[1], 6),
                *(round(value, 6) for value in record[2:])
            ])

        header_fill = PatternFill(
            "solid",
            fgColor="26364D"
        )

        for cell in sheet[1]:
            cell.font = Font(
                bold=True,
                color="FFFFFF"
            )

            cell.fill = header_fill

            cell.alignment = Alignment(
                horizontal="center"
            )

        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions

        widths = [30, 20, 15, 15, 15, 18]

        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[
                chr(64 + index)
            ].width = width

        # Summary sheet
        summary = workbook.create_sheet("Summary")
        summary.append(["Parameter", "Value"])

        summary_data = [
            ("Number of measurements", len(self.records)),
            (
                "Recording duration (s)",
                round(
                    self.records[-1][1] - self.records[0][1],
                    3
                )
            )
        ]

        names = ["Bx", "By", "Bz", "Magnitude"]

        for index, name in enumerate(names):
            values = [
                record[index + 2]
                for record in self.records
            ]

            summary_data.extend([
                (f"{name} mean (µT)", statistics.mean(values)),
                (f"{name} minimum (µT)", min(values)),
                (f"{name} maximum (µT)", max(values)),
                (
                    f"{name} standard deviation (µT)",
                    statistics.stdev(values)
                    if len(values) > 1
                    else 0
                )
            ])

        for item in summary_data:
            summary.append(list(item))

        for cell in summary[1]:
            cell.font = Font(
                bold=True,
                color="FFFFFF"
            )
            cell.fill = header_fill

        summary.column_dimensions["A"].width = 34
        summary.column_dimensions["B"].width = 22

        if self.statistics_enabled.isChecked():
            stats_sheet = workbook.create_sheet("Statistics")

            stats_sheet.append([
                "Parameter",
                "Bx (µT)",
                "By (µT)",
                "Bz (µT)",
                "Magnitude (µT)"
            ])

            results = self.calculate_statistics()

            stat_rows = [
                ("Count", "count"),
                ("Mean", "mean"),
                ("Standard deviation", "std"),
                ("Variance", "variance"),
                ("Minimum", "minimum"),
                ("Maximum", "maximum"),
                ("Range", "range"),
                ("Median", "median"),
                ("Standard error", "standard_error"),
                ("Relative deviation (%)", "relative")
            ]

            for label, key in stat_rows:
                row = [label]

                for result in results:
                    value = result[key]

                    row.append(
                        None if value is None else round(value, 6)
                    )

                stats_sheet.append(row)

            for cell in stats_sheet[1]:
                cell.font = Font(
                    bold=True,
                    color="FFFFFF"
                )
                cell.fill = header_fill

            stats_sheet.column_dimensions["A"].width = 32

            for column in ["B", "C", "D", "E"]:
                stats_sheet.column_dimensions[column].width = 20

            stats_sheet.freeze_panes = "B2"

        workbook.save(path)

    # ---------------------------------------------------------
    # Data acquisition
    # ---------------------------------------------------------
    
 #3
    def handle_serial_line(self, line):
        if not line:
            return

        # First, pass protocol messages to the calibration state machine.
        calibration_handled = (
            self.calibration_widget.handle_device_line(line)
        )

        # Device errors must also be displayed in the main window.
        if line.startswith("ERROR,"):
            self.handle_device_message(line)

            self.calibration_lock = False
            self.record_button.setEnabled(
                self.serial is not None
            )
            return

        # Successful readback ends the calibration transaction.
        if line == "ACK,GET_CAL":
            self.calibration_lock = False
            self.record_button.setEnabled(
                self.serial is not None
            )

        # Do not unlock on ACK,MODE,CAL after fitting.
        # At this stage the user may still need to apply the coefficients.
        if calibration_handled:
            return

        parts = line.split(",")

        # RAW telemetry: three integer values.
        if len(parts) == 3:
            try:
                raw_sample = tuple(
                    int(value) for value in parts
                )
            except ValueError:
                self.handle_device_message(line)
                return

            if self.calibration_widget.is_collecting:
                self.calibration_widget.add_raw_sample(
                    *raw_sample
                )

            return

        # CAL telemetry: four floating-point values.
        if len(parts) != 4:
            self.handle_device_message(line)
            return

        try:
            measurements = tuple(
                map(float, parts)
            )
        except ValueError:
            return

        if not all(
            abs(value) < 1e6 and value == value
            for value in measurements
        ):
            return

        self.times.append(
            time.monotonic() - self.start_time
        )

        for buffer, value in zip(
            self.values,
            measurements
        ):
            buffer.append(value)

        self.latest_measurement = measurements
        self.add_measurement_to_record(measurements)

    def handle_serial_error(self, message):
        self.timer.stop()

        if self.recording:
            self.stop_recording()

        self.calibration_widget.on_disconnect()
        self.calibration_lock = False

        self.reader = None

        if self.serial is not None:
            try:
                self.serial.close()
            except (serial.SerialException, OSError):
                pass

        self.serial = None

        self.connect_button.setText("Подключить")
        self.record_button.setEnabled(False)
        self.rate_box.setEnabled(False)
        self.table_refresh_timer.stop()

        self.rate_status.setText("Нет соединения")
        self.applied_rate = None
        self.rate_request_time = None

        self.status.setText(
            f"Ошибка соединения: {message}"
        )

    def update_data(self):
        now = time.monotonic()

        if (
            self.rate_request_time is not None
            and now - self.rate_request_time > 2.0
        ):
            self.rate_request_time = None

            self.rate_status.setText(
                f"Нет ответа на запрос {self.requested_rate} Гц"
            )

        if self.latest_measurement is not None:
            for label, value in zip(
                self.labels,
                self.latest_measurement
            ):
                label.setText(f"{value:.3f}")

            self.vector_widget.update_vector(
                *self.latest_measurement[:3]
            )

        if self.times:
            x = list(self.times)

            for curve, values in zip(
                self.curves,
                self.values
            ):
                curve.setData(
                    x,
                    list(values)
                )

    # ---------------------------------------------------------
    # Shutdown
    # ---------------------------------------------------------

    def closeEvent(self, event):
        self.timer.stop()
        self.table_refresh_timer.stop()

        if self.recording:
            self.stop_recording()

        self.calibration_widget.on_disconnect()
        self.calibration_lock = False

        if self.reader is not None:
            self.reader.stop()
            self.reader = None

        if self.serial is not None:
            try:
                self.serial.close()
            except (serial.SerialException, OSError):
                pass

        event.accept()


def apply_style(app):
    app.setFont(QFont("Segoe UI", 10))

    app.setStyleSheet("""
        QMainWindow, QWidget {
            background-color: #11151d;
            color: #e6eaf0;
        }

        QLabel {
            color: #e6eaf0;
        }

        QLabel#appTitle {
            font-size: 22px;
            font-weight: 600;
        }

        QLabel#metricValue {
            font-size: 27px;
            font-weight: 600;
            color: #ffffff;
            padding-top: 8px;
        }

        QLabel#metricUnit {
            color: #9ba8ba;
            padding-bottom: 5px;
        }

        QLabel#statusLabel {
            color: #8fd6a7;
            padding-left: 10px;
        }

        QGroupBox {
            background-color: #1b2230;
            border: 1px solid #303b4d;
            border-radius: 9px;
            margin-top: 10px;
            padding: 8px;
            font-weight: 600;
        }

        QGroupBox::title {
            subcontrol-origin: margin;
            left: 12px;
            padding: 0 5px;
        }

        QPushButton, QComboBox {
            background-color: #252e3d;
            border: 1px solid #3b485c;
            border-radius: 6px;
            padding: 8px 12px;
            min-height: 20px;
        }

        QPushButton:hover {
            background-color: #34445a;
        }

        QPushButton:disabled {
            color: #687386;
            background-color: #1b2230;
        }

        QPushButton#primaryButton {
            background-color: #2867c7;
            border-color: #2867c7;
        }

        QPushButton#primaryButton:hover {
            background-color: #367bdd;
        }

        QPushButton#recordButton {
            background-color: #8d303b;
            border-color: #a94250;
        }

        QPushButton#recordButton:hover {
            background-color: #ae3948;
        }

        QComboBox {
            min-width: 90px;
        }

        QSplitter::handle {
            background-color: #303b4d;
            width: 4px;
        }

        QTabWidget::pane {
            border: 1px solid #303b4d;
            border-radius: 6px;
            top: -1px;
        }

        QTabBar::tab {
            background: #1b2230;
            color: #aeb9ca;
            padding: 9px 18px;
            margin-right: 3px;
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
        }

        QTabBar::tab:selected {
            background: #2867c7;
            color: white;
        }

        QTableWidget {
            background-color: #171c26;
            alternate-background-color: #1d2532;
            gridline-color: #303b4d;
            border: 1px solid #303b4d;
            selection-background-color: #28558c;
        }

        QHeaderView::section {
            background-color: #26364d;
            color: white;
            padding: 7px;
            border: none;
            border-right: 1px solid #3b485c;
        }
    """)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    apply_style(app)

    window = MagnetometerApp()
    window.show()

    sys.exit(app.exec())