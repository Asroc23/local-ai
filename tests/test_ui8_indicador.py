import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout
from gui.generation_indicator import IndicadorGeneracion


class IndicadorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_temporizador_al_ocultar_y_mostrar_ventana(self):
        parent = QWidget()
        layout = QVBoxLayout(parent)
        indicador = IndicadorGeneracion(parent)
        layout.addWidget(indicador)
        parent.show()
        indicador.establecer('generando')
        self.app.processEvents()
        self.assertTrue(indicador.puntos.timer.isActive())
        parent.hide()
        self.app.processEvents()
        self.assertFalse(indicador.puntos.timer.isActive())
        parent.show()
        self.app.processEvents()
        self.assertTrue(indicador.puntos.timer.isActive())
        indicador.establecer(None)
        self.assertFalse(indicador.puntos.timer.isActive())
        parent.close()
