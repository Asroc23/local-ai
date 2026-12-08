"""Geometría de tablas, historial y código con datos locales simulados."""
import os
import unittest
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QTextTable
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from gui.chat_bubble import ChatBubble, BloqueCodigo
from gui.main_window import MainWindow
from test_seguridad_generacion import ControladorSimulado

APP = QApplication.instance() or QApplication([])


def tabla(columnas, filas):
    cabecera = "| " + " | ".join(f"Título {i}" for i in range(columnas)) + " |"
    separador = "| " + " | ".join(["---"] * columnas) + " |"
    return "\n".join([cabecera, separador] + ["| " + " | ".join(fila) + " |" for fila in filas])


class GeometriaComponentes(unittest.TestCase):
    def setUp(self):
        self.widgets = []

    def tearDown(self):
        APP.clipboard().clear()
        for w in self.widgets:
            w.close()
            w.deleteLater()
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()

    def burbuja(self, contenido, ancho=800):
        w = ChatBubble(contenido, "assistant")
        self.widgets.append(w)
        w.resize(ancho, 700)
        w.show()
        QTest.qWait(60)
        return w

    def test_tablas_dos_y_tres_columnas_ajustan_texto_y_altura(self):
        for columnas in (2, 3):
            with self.subTest(columnas=columnas):
                fila = ["breve", ("Frase larga con palabras y más texto " * 12).rstrip()] + (["fin"] if columnas == 3 else [])
                b = self.burbuja(tabla(columnas, [fila]), 800)
                bloque = b.mensaje.bloques_tabla[0]
                navegador = bloque.navegador
                self.assertEqual(navegador.horizontalScrollBar().maximum(), 0)
                self.assertGreater(navegador.height(), 100)
                documento = navegador.document()
                t = next(x for x in documento.rootFrame().childFrames() if isinstance(x, QTextTable))
                self.assertEqual(t.columns(), columnas)
                self.assertGreater(t.cellAt(1, 1).firstCursorPosition().block().layout().lineCount(), 1)
                self.assertEqual(bloque.filas[1], fila)
                bloque.copiar_tabla()
                self.assertEqual(APP.clipboard().text().splitlines()[1], "\t".join(fila))
                self.assertEqual(APP.clipboard().mimeData().html(), bloque.tabla_html)

    def test_ocho_columnas_desplazan_solo_en_ventana_estrecha(self):
        fila = [f"valor{i}" for i in range(8)]
        b = self.burbuja(tabla(8, [fila]), 700)
        bloque = b.mensaje.bloques_tabla[0]
        self.assertGreater(bloque.navegador.horizontalScrollBar().maximum(), 0)
        ancho_celda = bloque.navegador.document().textWidth() / 8
        self.assertGreaterEqual(ancho_celda, 100)
        b.resize(1450, 700)
        QTest.qWait(80)
        self.assertEqual(bloque.navegador.horizontalScrollBar().maximum(), 0)
        self.assertLessEqual(b.mensaje.width(), b.width())
        self.assertIs(b.mensaje.bloques_tabla[0], bloque)

    def test_cuarenta_filas_codigo_unicode_vacias_y_palabra_larga(self):
        palabra = "á" * 350
        filas = [[f"índice{i}", "`a | b`" if i == 0 else palabra if i == 1 else "", "último"] for i in range(40)]
        b = self.burbuja(tabla(3, filas), 720)
        bloque = b.mensaje.bloques_tabla[0]
        self.assertEqual(len(bloque.filas), 41)
        self.assertEqual(bloque.filas[1][1], "a | b")
        self.assertEqual(bloque.filas[2][1], palabra)
        self.assertEqual(bloque.filas[3][1], "")
        self.assertLessEqual(bloque.navegador.height(), 420)
        self.assertGreater(bloque.navegador.verticalScrollBar().maximum(), 0)
        self.assertEqual(bloque.navegador.verticalScrollBar().value(), 0)
        documento = bloque.navegador.document()
        tabla_qt = next(x for x in documento.rootFrame().childFrames() if isinstance(x, QTextTable))
        self.assertGreater(tabla_qt.cellAt(2, 1).firstCursorPosition().block().layout().lineCount(), 1)
        bloque.copiar_tabla()
        self.assertIn(palabra, APP.clipboard().text())
        self.assertIn("<code>", APP.clipboard().mimeData().html())
        self.assertEqual(bloque.navegador.horizontalScrollBar().maximum(), 0)

    def test_codigo_corto_con_barra_horizontal_sin_barra_vertical(self):
        for lineas in (4, 8, 12, 20):
            with self.subTest(lineas=lineas):
                codigo = ("una_linea_muy_larga_" * 70 + "\n") * lineas
                b = BloqueCodigo(codigo)
                self.widgets.append(b)
                b.resize(400, 500)
                b.show()
                QTest.qWait(35)
                self.assertGreater(b.editor.horizontalScrollBar().maximum(), 0)
                self.assertEqual(b.editor.verticalScrollBar().maximum(), 0)
                self.assertLessEqual(b.editor.height(), 420)
                b.copiar_codigo()
                self.assertEqual(APP.clipboard().text(), codigo)

    def test_codigo_extenso_limita_altura_y_desplaza(self):
        b = BloqueCodigo("x\n" * 100)
        self.widgets.append(b)
        b.resize(500, 600)
        b.show()
        QTest.qWait(40)
        self.assertEqual(b.editor.height(), 420)
        self.assertGreater(b.editor.verticalScrollBar().maximum(), 0)
        self.assertEqual(b.editor.lineWrapMode(), b.editor.LineWrapMode.NoWrap)

    def test_redimensionamiento_repetido_se_estabiliza(self):
        b = self.burbuja(tabla(3, [["uno", "frase larga " * 20, "dos"]]), 900)
        bloque = b.mensaje.bloques_tabla[0]
        for ancho in (450, 1200, 600, 900, 400, 1000):
            b.resize(ancho, 700)
            QTest.qWait(30)
            self.assertIs(b.mensaje.bloques_tabla[0], bloque)
            self.assertLessEqual(bloque.width(), b.mensaje.width())
        QTest.qWait(80)
        self.assertFalse(bloque.temporizador_ajuste.isActive())

    def test_historial_elide_sin_alterar_datos_ni_navegacion(self):
        titulo_largo = "Título muy largo " * 40
        class Controlador(ControladorSimulado):
            def listar_conversaciones(self):
                return [(41, "Corto"), (42, titulo_largo)]
        with patch("gui.main_window.GUIController", Controlador):
            w = MainWindow()
        self.widgets.append(w)
        w.resize(800, 600)
        w.show()
        QTest.qWait(50)
        historial = w.historial
        corto, largo = historial.item(0), historial.item(1)
        self.assertEqual(historial.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assertEqual(historial.textElideMode(), Qt.TextElideMode.ElideRight)
        self.assertEqual(historial.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.assertEqual(corto.toolTip(), "Corto")
        self.assertEqual(largo.toolTip(), titulo_largo)
        self.assertEqual(largo.text(), "💬  " + titulo_largo)
        self.assertEqual(largo.data(Qt.ItemDataRole.UserRole), 42)
        self.assertGreater(historial.fontMetrics().horizontalAdvance(largo.text()), historial.viewport().width())
        self.assertLessEqual(historial.visualItemRect(largo).width(), historial.viewport().width())
        historial.setCurrentItem(largo)
        self.assertIs(historial.currentItem(), largo)
        self.assertEqual(historial.horizontalScrollBar().maximum(), 0)
        for ancho in (1000, 650, 900):
            w.resize(ancho, 600)
            QTest.qWait(30)
            self.assertLessEqual(historial.visualItemRect(largo).width(), historial.viewport().width())
            self.assertEqual(largo.toolTip(), titulo_largo)
            self.assertEqual(historial.currentItem().data(Qt.ItemDataRole.UserRole), 42)

    def test_historial_mantiene_desplazamiento_vertical(self):
        class Controlador(ControladorSimulado):
            def listar_conversaciones(self):
                return [(i, f"Conversación {i}") for i in range(80)]
        with patch("gui.main_window.GUIController", Controlador):
            w = MainWindow()
        self.widgets.append(w)
        w.resize(800, 500)
        w.show()
        QTest.qWait(40)
        self.assertGreater(w.historial.verticalScrollBar().maximum(), 0)
        self.assertEqual(w.historial.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)


if __name__ == "__main__":
    unittest.main()
