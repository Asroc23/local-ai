import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from gui.chat_bubble import ChatBubble
from gui.theme import apply_theme


TEXTO = ('# Título á\n\nPárrafo **fuerte** y *cursiva* con [enlace](https://example.org).\n\n'
         'Lista:\n* uno\n* dos\n\n1. primero\n2. segundo\n\n---\n\n'
         '| Nombre | Valor |\n| --- | --- |\n| niño | 東京 |\n\n'
         '```python\nprint("á & <>")\n```\n')


class PortapapelesUI71(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_mime_respuesta_con_formato_y_markdown_exacto(self):
        for tema in ('claro', 'oscuro'):
            apply_theme(self.app, tema)
            b = ChatBubble(TEXTO, 'assistant')
            b.boton_copiar_respuesta.click()
            mime = self.app.clipboard().mimeData()
            self.assertTrue(mime.hasHtml())
            self.assertTrue(mime.hasText())
            self.assertTrue(mime.hasFormat('text/markdown'))
            self.assertEqual(bytes(mime.data('text/markdown')).decode('utf-8'), TEXTO)
            for elemento in ('<h1>', '<strong>', '<em>', '<ul>', '<ol>', '<table>', '<pre><code', '<a href=', '<hr'):
                self.assertIn(elemento, mime.html())
            self.assertIn('東京', mime.html())
            self.assertIn('print(&quot;á &amp; &lt;&gt;&quot;)', mime.html())
            self.assertIn('Título á', mime.text())
            self.assertNotIn('**fuerte**', mime.text())
            self.assertNotIn('```', mime.text())
            self.assertNotIn('background-color', mime.html())
            self.assertEqual(b.boton_copiar_respuesta.text(), '¡Copiado!')
            self.assertFalse(b.boton_copiar_respuesta.icon().isNull())
            b.deleteLater()

    def test_opciones_y_tablas_recuperadas(self):
        b = ChatBubble('Tabla:\n| A | B |\n| --- | --- |\n| á | 值 |', 'assistant')
        b.menu_copia.actions()[1].trigger()
        mime = self.app.clipboard().mimeData()
        self.assertFalse(mime.hasHtml())
        self.assertNotIn('| ---', mime.text())
        b.menu_copia.actions()[2].trigger()
        self.assertEqual(self.app.clipboard().text(), b.content)
        b.menu_copia.actions()[0].trigger()
        self.assertIn('<table>', self.app.clipboard().mimeData().html())
        b.deleteLater()

    def test_control_dividido_y_geometria_en_ambos_temas(self):
        for tema in ('claro', 'oscuro'):
            apply_theme(self.app, tema)
            b = ChatBubble(TEXTO, 'assistant')
            b.resize(800, 700)
            b.show()
            QTest.qWait(30)
            original = b.control_copia.size()
            self.assertEqual(b.boton_copiar_respuesta.height(), b.boton_opciones_copia.height())
            self.assertFalse(b.boton_copiar_respuesta.icon().isNull())
            self.assertFalse(b.boton_opciones_copia.icon().isNull())
            self.assertTrue(all(not accion.icon().isNull() for accion in b.menu_copia.actions()))
            b.boton_copiar_respuesta.click()
            self.assertEqual(b.control_copia.size(), original)
            b.boton_opciones_copia.click()
            QTest.qWait(20)
            self.assertTrue(b.menu_copia.isVisible())
            b.menu_copia.close()
            b.confirmacion_respuesta.restaurar()
            self.assertEqual(b.control_copia.size(), original)
            b.close()
            b.deleteLater()

    def test_conversion_solo_al_copiar(self):
        from unittest.mock import patch
        from gui.chat_bubble import contenido_portapapeles
        with patch('gui.chat_bubble.contenido_portapapeles', wraps=contenido_portapapeles) as convertir, \
             patch('backend.lmstudio.LMStudioClient.chat_stream') as red:
            b = ChatBubble('', 'assistant')
            for fragmento in ('Hola ', '**mundo**', '\n'):
                b.mensaje.agregar_texto_streaming(fragmento)
            b.actualizar_contenido('Hola **mundo**\n')
            convertir.assert_not_called()
            red.assert_not_called()
            b.boton_copiar_respuesta.click()
            convertir.assert_called_once_with('Hola **mundo**\n')
            red.assert_not_called()
            b.deleteLater()

    def test_confirmacion_independiente_y_restauracion(self):
        b = ChatBubble(TEXTO, 'assistant')
        bloque = b.mensaje.bloques_codigo[0]
        tabla = b.mensaje.bloques_tabla[0]
        botones = (b.boton_copiar_respuesta, bloque.boton_copiar, tabla.boton_copiar)
        originales = [boton.text() for boton in botones]
        for boton in botones:
            boton.click()
            self.assertEqual(boton.text(), '¡Copiado!')
            self.assertFalse(boton.icon().isNull())
        self.assertEqual(self.app.clipboard().text(), 'Nombre\tValor\nniño\t東京')
        QTest.qWait(2150)
        self.assertEqual([boton.text() for boton in botones], originales)
        self.assertFalse(botones[0].icon().isNull())
        self.assertTrue(all(boton.icon().isNull() for boton in botones[1:]))
        b.deleteLater()
