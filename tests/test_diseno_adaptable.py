"""Pruebas de geometría real Qt sin red ni acceso a SQLite."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget, QVBoxLayout, QTextBrowser
from gui.chat_bubble import ChatBubble
from gui.main_window import MainWindow
from test_seguridad_generacion import ControladorSimulado

APP = QApplication.instance() or QApplication([])
TABLA = "| A | B |\n| --- | --- |\n| uno | dos |"
CODIGO = "```python\n" + "codigo_largo_" * 100 + "\n```"


class PruebasDisenoAdaptable(unittest.TestCase):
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

    def area_con_mensajes(self, mensaje="Texto\n\n" + TABLA + "\n\n" + CODIGO):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        contenedor = QWidget()
        layout = QVBoxLayout(contenedor)
        asistente = ChatBubble(mensaje, "assistant")
        usuario = ChatBubble("Hola", "user")
        layout.addWidget(asistente)
        layout.addWidget(usuario)
        layout.addStretch()
        area.setWidget(contenedor)
        area.resize(1100, 700)
        area.show()
        QTest.qWait(30)
        self.widgets.append(area)
        return area, contenedor, asistente, usuario

    def test_ancho_y_alineacion_en_varios_tamanos(self):
        area, contenedor, asistente, usuario = self.area_con_mensajes()
        for ancho in (1500, 1100, 700, 350):
            with self.subTest(ancho=ancho):
                area.resize(ancho, 700)
                QTest.qWait(30)
                viewport = area.viewport().width()
                self.assertLessEqual(contenedor.width(), viewport)
                self.assertGreater(asistente.mensaje.width(), asistente.width() - 55)
                self.assertLessEqual(asistente.mensaje.width(), asistente.width())
                margen_derecho = usuario.width() - usuario.mensaje.mapTo(usuario, usuario.mensaje.rect().topRight()).x() - 1
                self.assertLessEqual(margen_derecho, 26)
                self.assertLessEqual(usuario.mensaje.width(), 750)
                self.assertLessEqual(usuario.mensaje.width(), usuario.width() - 48)
                if ancho >= 1100:
                    self.assertLess(usuario.mensaje.width(), asistente.mensaje.width())
                self.assertLessEqual(asistente.mensaje.bloques_codigo[0].width(), asistente.mensaje.width())
                self.assertLessEqual(asistente.mensaje.bloques_tabla[0].width(), asistente.mensaje.width())
                self.assertGreater(asistente.mensaje.bloques_codigo[0].width(), asistente.mensaje.width() - 4)
                self.assertGreater(asistente.mensaje.bloques_tabla[0].width(), asistente.mensaje.width() - 4)

    def test_texto_corto_y_extenso_mismo_ancho_util(self):
        for texto in ("Corto", "Texto largo " * 250):
            with self.subTest(largo=len(texto)):
                area, contenedor, asistente, _ = self.area_con_mensajes(texto)
                self.assertGreater(asistente.mensaje.width(), 750)
                self.assertLessEqual(contenedor.width(), area.viewport().width())
                self.assertGreater(asistente.mensaje.width(), asistente.width() - 55)

    def test_streaming_y_final_conservan_geometria_y_fondo(self):
        area, _, asistente, _ = self.area_con_mensajes("")
        asistente.mensaje.agregar_texto_streaming("**Mensaje**")
        QTest.qWait(20)
        navegador = asistente.mensaje.streaming_browser
        ancho = asistente.mensaje.width()
        self.assertEqual(navegador.viewport().grab().toImage().pixelColor(2, 2).alpha(), 0)
        asistente.actualizar_contenido("**Mensaje**\n\n" + TABLA)
        QTest.qWait(20)
        self.assertEqual(asistente.mensaje.width(), ancho)
        texto = next(asistente.mensaje.layout_contenido.itemAt(i).widget() for i in range(asistente.mensaje.layout_contenido.count()) if isinstance(asistente.mensaje.layout_contenido.itemAt(i).widget(), QTextBrowser))
        self.assertEqual(texto.viewport().grab().toImage().pixelColor(2, 2).alpha(), 0)
        self.assertEqual(asistente.mensaje.bloques_tabla[0].navegador.viewport().grab().toImage().pixelColor(2, 2).alpha(), 255)

    def test_redimensionamiento_no_reconstruye_y_copia_funciona(self):
        area, _, asistente, _ = self.area_con_mensajes()
        codigo = asistente.mensaje.bloques_codigo[0]
        tabla = asistente.mensaje.bloques_tabla[0]
        for ancho in (450, 1000, 350, 1300):
            area.resize(ancho, 700)
            QTest.qWait(20)
            self.assertIs(asistente.mensaje.bloques_codigo[0], codigo)
            self.assertIs(asistente.mensaje.bloques_tabla[0], tabla)
        codigo.copiar_codigo()
        self.assertEqual(APP.clipboard().text(), "codigo_largo_" * 100 + "\n")
        tabla.copiar_tabla()
        self.assertEqual(APP.clipboard().text(), "A\tB\nuno\tdos")
        self.assertGreater(codigo.editor.horizontalScrollBar().maximum(), 0)

    def test_conversacion_recuperada_con_servicios_simulados(self):
        class Conexion:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def execute(self, sql, args): return self
            def fetchall(self):
                return [(1, "user", "Pregunta"), (2, "assistant", "Respuesta\n\n" + TABLA + "\n\n" + CODIGO)]
        class Controlador(ControladorSimulado):
            def __init__(self, mensaje):
                super().__init__(mensaje)
                self.local_ai = SimpleNamespace(db=SimpleNamespace(connect=Conexion, get_conversation_files=lambda _: []))
            def abrir_conversacion(self, identificador):
                self.conversation_id = identificador
                return {"conversation_id": identificador}
        with patch("gui.main_window.GUIController", Controlador):
            ventana = MainWindow()
        self.widgets.append(ventana)
        ventana.resize(1400, 800)
        ventana.show()
        ventana.seleccionar_conversacion(ventana.historial.item(0))
        QTest.qWait(50)
        burbujas = [ventana.layout_mensajes.itemAt(i).widget() for i in range(ventana.layout_mensajes.count()) if isinstance(ventana.layout_mensajes.itemAt(i).widget(), ChatBubble)]
        self.assertEqual([b.role for b in burbujas], ["user", "assistant"])
        asistente = burbujas[1]
        self.assertEqual(len(asistente.mensaje.bloques_tabla), 1)
        self.assertEqual(len(asistente.mensaje.bloques_codigo), 1)
        self.assertGreater(asistente.mensaje.width(), asistente.width() - 55)
        self.assertLessEqual(ventana.contenedor_mensajes.width(), ventana.area_mensajes.viewport().width())


if __name__ == "__main__":
    unittest.main()
