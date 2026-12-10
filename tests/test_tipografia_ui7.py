import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QTextBrowser
from gui.chat_bubble import ChatBubble, MensajeMarkdown


class TipografiaUI7(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_encabezados_y_negritas_en_documento_qt(self):
        mensaje = MensajeMarkdown()
        mensaje.establecer_markdown('# Uno\n\n## Dos\n\n### Tres\n\n#### Cuatro\n\n##### Cinco\n\n###### Seis\n\nTexto **fuerte**.')
        navegador = next(mensaje.layout_contenido.itemAt(i).widget() for i in range(mensaje.layout_contenido.count()) if isinstance(mensaje.layout_contenido.itemAt(i).widget(), QTextBrowser))
        bloques = {}
        bloque = navegador.document().begin()
        while bloque.isValid():
            it = bloque.begin()
            while not it.atEnd():
                f = it.fragment()
                if f.isValid():
                    bloques[f.text()] = (f.charFormat().font().pixelSize(), f.charFormat().fontWeight())
                it += 1
            bloque = bloque.next()
        for texto, size in [('Uno', 22), ('Dos', 19), ('Tres', 17), ('Cuatro', 15), ('Cinco', 15), ('Seis', 15)]:
            self.assertEqual(bloques[texto], (size, 600))
        self.assertEqual(bloques['fuerte'], (14, 600))
        self.assertEqual(bloques['Texto '], (14, 400))

    def test_lista_y_copia_conservan_original(self):
        texto = 'Lista:\n* primero\n* segundo'
        burbuja = ChatBubble(texto, 'assistant')
        self.assertIn('<ul>', burbuja.mensaje.html_renderizado)
        burbuja.boton_copiar_respuesta.click()
        self.assertEqual(bytes(self.app.clipboard().mimeData().data('text/markdown')).decode('utf-8'), texto)

    def test_codigo_y_tabla(self):
        mensaje = MensajeMarkdown()
        mensaje.establecer_markdown('```python\nx = 1\n```\n\n| A | B |\n| --- | --- |\n| uno | dos |')
        self.assertEqual(mensaje.bloques_codigo[0].editor.font().pixelSize(), 13)
        self.assertEqual(mensaje.bloques_tabla[0].navegador.document().defaultFont().pixelSize(), 14)
