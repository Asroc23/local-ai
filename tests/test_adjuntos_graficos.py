import os
import tempfile
import unittest
from threading import RLock
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import QMimeData, QUrl, QPoint, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from gui.main_window import MainWindow, DocumentWorker
from backend.document_service import DocumentService
from test_seguridad_generacion import ControladorSimulado
from test_rag_controlador import pdf

APP = QApplication.instance() or QApplication([])


class ControladorDocumental(ControladorSimulado):
    def __init__(self, mensaje):
        super().__init__(mensaje)
        self._bloqueo_generacion = RLock()
        self.document_service = DocumentService()
    def adjuntar_pdf(self, ruta):
        self.document_service.guardar(os.path.basename(ruta), '', ruta)
        return {'nombre': os.path.basename(ruta), 'ruta': ruta}
    def nueva_conversacion(self):
        self.document_service.limpiar()
        self.conversation_id += 1
        return self.conversation_id
    def limpiar_documento(self):
        self.document_service.limpiar()


class AdjuntosGraficos(unittest.TestCase):
    def setUp(self):
        self.carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(self.carpeta.cleanup)
        self.mock = patch('gui.main_window.GUIController', ControladorDocumental)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.ventana = MainWindow()
        self.addCleanup(self.ventana.close)
        self.rutas = [os.path.join(self.carpeta.name, f'{i}.pdf') for i in range(2)]
        for i, ruta in enumerate(self.rutas):
            pdf(ruta, f'Contenido sintetico numero {i}')

    def test_tarjetas_retirar_aislamiento_y_procesar_sin_pregunta(self):
        v = self.ventana
        v.agregar_adjuntos(self.rutas + [self.rutas[0]])
        self.assertEqual(v._documentos_pendientes[41], self.rutas)
        self.assertEqual(v.lista_adjuntos.count(), 3)
        v._quitar_adjunto(41, self.rutas[0])
        self.assertEqual(v._documentos_pendientes[41], [self.rutas[1]])
        v.controller.conversation_id = 42
        v.agregar_adjuntos([self.rutas[0]])
        self.assertEqual(v._documentos_pendientes[42], [self.rutas[0]])
        v.controller.conversation_id = 41
        v._mostrar_adjuntos()
        v.incorporar_adjuntos()
        for _ in range(200):
            APP.processEvents()
            if v._document_worker is None:
                break
            QTest.qWait(10)
        self.assertIsNone(v._document_worker)
        self.assertEqual(v._documentos_pendientes[41], [])
        self.assertEqual(v._documentos_pendientes[42], [self.rutas[0]])
        self.assertEqual(len(v.controller.document_service.documentos), 1)
        self.assertFalse(v.panel_adjuntos.isVisible())

    def test_limites(self):
        v = self.ventana
        rutas = []
        for i in range(11):
            ruta = os.path.join(self.carpeta.name, f'doc-{i}.pdf')
            with open(ruta, 'wb') as archivo:
                archivo.write(b'pdf')
            rutas.append(ruta)
        v.agregar_adjuntos(rutas)
        self.assertEqual(len(v._documentos_pendientes[41]), 10)
        self.assertIn('10 documentos', v.statusBar().currentMessage())

    def test_arrastrar_pdf(self):
        datos = QMimeData()
        datos.setUrls([QUrl.fromLocalFile(ruta) for ruta in self.rutas])
        entrada = QDragEnterEvent(QPoint(2, 2), Qt.DropAction.CopyAction, datos,
                                  Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.ventana.dragEnterEvent(entrada)
        self.assertTrue(entrada.isAccepted())
        soltar = QDropEvent(QPoint(2, 2), Qt.DropAction.CopyAction, datos,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.ventana.dropEvent(soltar)
        self.assertEqual(self.ventana._documentos_pendientes[41], self.rutas)
        self.ventana._documentos_pendientes[41].clear()
        soltar_editor = QDropEvent(QPoint(2, 2), Qt.DropAction.CopyAction, datos,
                                   Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.ventana.entrada.dropEvent(soltar_editor)
        self.assertEqual(self.ventana._documentos_pendientes[41], self.rutas)
        self.assertEqual(self.ventana.entrada.text(), '')

    def test_duplicado_por_contenido_y_cancelacion(self):
        with open(self.rutas[0], 'rb') as original, open(self.rutas[1], 'wb') as copia:
            copia.write(original.read())
        controlador = self.ventana.controller
        errores = []
        worker = DocumentWorker(controlador, 41, self.rutas)
        worker.fallo.connect(lambda ruta, error: errores.append(error))
        worker.run()
        self.assertEqual(len(controlador.document_service.documentos), 1)
        self.assertIn('ya está asociado', errores[0])
        worker = DocumentWorker(controlador, 41, self.rutas)
        worker.cancelado.set()
        worker.run()
        self.assertEqual(len(controlador.document_service.documentos), 1)
