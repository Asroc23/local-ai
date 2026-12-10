import os
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPixmap
from gui.composer import Composer
from gui.theme import ASSETS, PALETTES, stylesheet


class UI7Components(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_compositor_multilinea(self):
        editor = Composer()
        calls = []
        editor.returnPressed.connect(lambda: calls.append(True))
        QTest.keyClicks(editor, 'hola')
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClicks(editor, 'mundo')
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual(editor.text(), 'hola\nmundo')
        self.assertEqual(calls, [True])
        editor.setPlainText('\n'.join(['linea'] * 100))
        self.assertLessEqual(editor.height(), 150)

    def test_recursos_y_paletas(self):
        old = Path.cwd()
        try:
            os.chdir('/tmp')
            self.assertFalse(QPixmap(str(ASSETS / 'local_ai.png')).isNull())
        finally:
            os.chdir(old)
        for name, palette in PALETTES.items():
            self.assertIn(palette['bg'], stylesheet(name))
            self.assertIn('#3b82f6', stylesheet(name))


class StreamingEnriquecido(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_fragmentos_arbitrarios_y_reconciliacion(self):
        from gui.chat_bubble import MensajeMarkdown
        texto = ('# Título\n\n**negrita** y *cursiva* 中文 🌟\n\n'
                 '- uno\n- dos\n\n```python\nprint("á")\n```\n\n'
                 '| A | B |\n| --- | --- |\n| ñ | 值 |\n')
        for paso in (1, 2, 7, 31):
            mensaje = MensajeMarkdown()
            for indice in range(0, len(texto), paso):
                mensaje.agregar_texto_streaming(texto[indice:indice + paso])
            self.assertEqual(mensaje.streaming_browser.toPlainText(), texto)
            mensaje.establecer_markdown(texto)
            self.assertEqual(mensaje.bloques_codigo[0].codigo, 'print("á")\n')
            self.assertEqual(mensaje.bloques_tabla[0].filas[-1], ['ñ', '值'])
            self.assertIsNone(mensaje.streaming_browser)
            mensaje.deleteLater()

    def test_bloque_confirmado_reutilizado_y_delimitador_incompleto(self):
        from gui.chat_bubble import MensajeMarkdown
        mensaje = MensajeMarkdown()
        mensaje.agregar_texto_streaming('Primero **listo**\n\n')
        confirmado = mensaje.layout_contenido.itemAt(0).widget()
        mensaje.agregar_texto_streaming('```py')
        self.assertIs(mensaje.layout_contenido.itemAt(0).widget(), confirmado)
        mensaje.agregar_texto_streaming('thon\nx = 1\n```\n')
        self.assertIs(mensaje.layout_contenido.itemAt(0).widget(), confirmado)
        self.assertEqual(mensaje.streaming_browser.toPlainText(), 'Primero **listo**\n\n```python\nx = 1\n```\n')


class VentanaUI7(unittest.TestCase):
    def setUp(self):
        import tempfile
        from unittest.mock import patch
        from PySide6.QtCore import QSettings
        from gui.main_window import MainWindow
        from test_navegacion_conversacion import ControladorNavegacion
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, 'settings.ini')
        self.patches = [patch('gui.main_window.GUIController', ControladorNavegacion),
                        patch('gui.main_window.QSettings', lambda *args: QSettings(self.path, QSettings.Format.IniFormat))]
        for p in self.patches:
            p.start()
        self.w = MainWindow()
        self.w.show()
        QTest.qWait(20)

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        QApplication.processEvents()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_persistencia_tema_y_panel(self):
        from PySide6.QtCore import QSettings
        self.w.tema = 'claro'
        self.w.cambiar_tema()
        self.assertEqual(self.w.tema, 'oscuro')
        self.assertEqual(QSettings(self.path, QSettings.Format.IniFormat).value('tema'), 'oscuro')
        self.w.alternar_panel()
        QTest.qWait(220)
        self.assertTrue(self.w.panel_lateral.isHidden())
        self.w.alternar_panel()
        QTest.qWait(220)
        self.assertFalse(self.w.panel_lateral.isHidden())

    def test_busqueda_y_boton_menu_por_fila(self):
        from PySide6.QtWidgets import QPushButton
        self.assertGreater(self.w.historial.count(), 0)
        item = self.w.historial.item(0)
        titulo = item.toolTip()
        self.w.buscador.setText('texto-que-no-coincide')
        self.assertTrue(item.isHidden())
        self.w.buscador.setText(titulo)
        self.assertFalse(item.isHidden())
        fila = self.w.historial.itemWidget(item)
        self.assertTrue(any(b.toolTip() == 'Opciones de conversación' for b in fila.findChildren(QPushButton)))

    def test_tema_no_agrega_flecha_al_boton_stop(self):
        self.w._stop_habilitado = True
        self.w._establecer_estado_generacion('recibiendo')
        self.w.cambiar_tema()
        self.assertTrue(self.w.boton_enviar.icon().isNull())
        self.assertEqual(self.w.boton_enviar.text(), '■')
        self.w._establecer_estado_generacion('disponible')
        self.assertEqual(self.w.boton_enviar.text(), '')
        self.assertFalse(self.w.boton_enviar.icon().isNull())

    def test_copia_respuesta_original(self):
        from gui.chat_bubble import ChatBubble
        texto = 'Espacios  y Unicode 🌟\n```py\nx=1\n```\n'
        burbuja = ChatBubble(texto, 'assistant')
        burbuja.boton_copiar_respuesta.click()
        self.assertEqual(bytes(QApplication.clipboard().mimeData().data('text/markdown')).decode('utf-8'), texto)
        burbuja.deleteLater()

    def test_tema_colores_efectivos_y_cabecera(self):
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QWidget
        for tema in ('claro', 'oscuro'):
            self.w.tema = tema
            self.w.aplicar_tema()
            QApplication.processEvents()
            self.assertEqual(QApplication.palette().color(QPalette.ColorRole.Window), QColor(PALETTES[tema]['bg']))
            self.assertEqual(self.w.boton_nueva.palette().button().color(), QColor('#3b82f6'))
            self.assertEqual(self.w.boton_nueva.palette().buttonText().color(), QColor('#ffffff'))
            self.assertEqual(self.w.findChild(QWidget, 'encabezado_chat').height(), 64)

    def test_streaming_reutiliza_documento_y_seleccion(self):
        from gui.chat_bubble import MensajeMarkdown
        from PySide6.QtGui import QTextCursor
        mensaje = MensajeMarkdown()
        mensaje.agregar_texto_streaming('Inicio de respuesta')
        browser = mensaje.streaming_browser
        documento = browser.document()
        cursor = browser.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(6, QTextCursor.MoveMode.KeepAnchor)
        browser.setTextCursor(cursor)
        for _ in range(400):
            mensaje.agregar_texto_streaming(' á')
            self.assertIs(mensaje.streaming_browser, browser)
            self.assertIs(browser.document(), documento)
            self.assertEqual(mensaje.layout_contenido.count(), 1)
        self.assertEqual(browser.textCursor().selectedText(), 'Inicio')
        self.assertTrue(browser.toPlainText().endswith(' á' * 400))
        mensaje.deleteLater()


class LanzadorLMStudio(unittest.TestCase):
    def test_configuracion_real_sin_variables_heredadas(self):
        import subprocess
        import sys
        from unittest.mock import patch
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
        env.pop('LM_STUDIO_HOST', None)
        env.pop('LM_STUDIO_PORT', None)
        code = ("import runpy,sys; from PySide6.QtWidgets import QApplication; "
                "QApplication.exec=lambda self: 0; "
                "sys.argv=['tools/validar_ui_aislada.py','--lm-studio']; "
                "runpy.run_path('tools/validar_ui_aislada.py',run_name='__main__')")
        result = subprocess.run([sys.executable, '-c', code], env=env, cwd=str(ASSETS.parent),
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('http://172.16.0.40:1234/v1', result.stdout)
        self.assertIn('nvidia-nemotron-3.5-bolt-e4b', result.stdout)
