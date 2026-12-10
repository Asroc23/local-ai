"""Indicador ligero y reutilizable durante la espera de generación."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget, QLabel, QHBoxLayout


class Puntos(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.fase = 0
        self.setFixedSize(24, 20)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.avanzar)

    def avanzar(self):
        self.fase = (self.fase + 1) % 3
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            color = QColor('#3b82f6')
            color.setAlpha(255 if i == self.fase else 90)
            painter.setBrush(color)
            painter.drawEllipse(2 + 7 * i, 8, 5, 5)


class IndicadorGeneracion(QWidget):
    TEXTOS = {'pendiente': 'Esperando turno...', 'generando': 'Generando respuesta...',
              'deteniendo': 'Deteniendo respuesta...'}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('indicador_generacion')
        self.estado = None
        self.setFixedHeight(24)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.puntos = Puntos(self)
        self.texto = QLabel()
        self.texto.setObjectName('texto_generacion')
        layout.addWidget(self.puntos)
        layout.addWidget(self.texto)
        layout.addStretch()
        self.hide()

    def establecer(self, estado):
        self.estado = estado if estado in self.TEXTOS else None
        if estado not in self.TEXTOS:
            self.puntos.timer.stop()
            self.hide()
            return
        self.texto.setText(self.TEXTOS[estado])
        self.show()
        if not self.puntos.timer.isActive():
            self.puntos.timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        if self.estado is not None and not self.puntos.timer.isActive():
            self.puntos.timer.start()

    def hideEvent(self, event):
        self.puntos.timer.stop()
        super().hideEvent(event)
