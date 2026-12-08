"""Navegación y scrolling reales en Qt con conversaciones simuladas."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractSlider, QDialog, QTextBrowser
from gui.chat_bubble import ChatBubble
from gui.main_window import MainWindow
from test_seguridad_generacion import ControladorSimulado, WorkerSimulado

APP = QApplication.instance() or QApplication([])


class BaseSimulada:
    def __init__(self):
        self.conversacion = None
        self.mensajes = {}

    def connect(self): return self
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def execute(self, sql, params):
        self.conversacion = params[0]
        return self
    def fetchall(self): return self.mensajes.get(self.conversacion, [])
    def get_conversation_files(self, identificador): return []


class ControladorNavegacion(ControladorSimulado):
    def __init__(self, sistema):
        super().__init__(sistema)
        self.db = BaseSimulada()
        self.local_ai = SimpleNamespace(db=self.db)
    def abrir_conversacion(self, identificador):
        self.conversation_id = identificador
        return {"conversation_id": identificador}
    def nueva_conversacion(self):
        self.conversation_id = 99
        return 99


def mensajes_extensos(prefijo, cantidad=18):
    return [(i, "assistant" if i % 2 else "user", f"{prefijo} mensaje {i}\n\n" + ("Texto de referencia " * 30)) for i in range(cantidad)]


class NavegacionTests(unittest.TestCase):
    def setUp(self):
        self.controller_patch = patch("gui.main_window.GUIController", ControladorNavegacion)
        self.worker_patch = patch("gui.main_window.ChatWorker", WorkerSimulado)
        self.controller_patch.start()
        self.worker_patch.start()
        self.w = MainWindow()
        self.w.resize(900, 620)
        self.w.show()
        QTest.qWait(40)

    def tearDown(self):
        if self.w._generacion_activa is not None:
            self.w.worker.terminar()
        self.w.close()
        self.w.deleteLater()
        APP.clipboard().clear()
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()
        self.worker_patch.stop()
        self.controller_patch.stop()

    def abrir(self, identificador, mensajes):
        self.w.controller.db.mensajes[identificador] = mensajes
        item = next(self.w.historial.item(i) for i in range(self.w.historial.count()) if self.w.historial.item(i).data(Qt.ItemDataRole.UserRole) == identificador)
        self.w.seleccionar_conversacion(item)

    def barra(self): return self.w.area_mensajes.verticalScrollBar()

    def subir(self):
        self.barra().triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)
        APP.processEvents()

    def iniciar(self):
        self.w.entrada.setText("pregunta simulada")
        self.w.enviar_mensaje()
        QTest.qWait(40)
        return self.w.worker

    def test_vacia_y_conversacion_corta_sin_boton(self):
        self.assertTrue(self.w.boton_ir_final.isHidden())
        self.abrir(41, [(1, "user", "hola")])
        QTest.qWait(60)
        self.assertEqual(self.barra().maximum(), 0)
        self.assertTrue(self.w.boton_ir_final.isHidden())
        self.assertEqual(self.w.boton_ir_final.toolTip(), "Ir al final de la conversación")
        self.assertEqual(self.w.boton_ir_final.accessibleName(), "Ir al final de la conversación")

    def test_abrir_larga_y_boton_volver_al_final(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(100)
        self.assertGreater(self.barra().maximum(), 0)
        self.assertEqual(self.barra().value(), self.barra().maximum())
        self.assertTrue(self.w.boton_ir_final.isHidden())
        self.subir()
        self.assertFalse(self.w._seguir_final)
        self.assertTrue(self.w.boton_ir_final.isVisible())
        viewport = self.w.area_mensajes.viewport()
        self.assertIs(viewport.childAt(self.w.boton_ir_final.geometry().center()), self.w.boton_ir_final)
        self.assertIsNot(viewport.childAt(self.w.boton_ir_final.geometry().topLeft()), self.w.boton_ir_final)
        QTest.mouseClick(self.w.boton_ir_final, Qt.MouseButton.LeftButton)
        self.assertEqual(self.barra().value(), self.barra().maximum())
        self.assertTrue(self.w._seguir_final)
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_rueda_suspende_y_regresar_manual_reactiva(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        posicion = QPointF(100, 100)
        evento = QWheelEvent(posicion, posicion, QPoint(0, 0), QPoint(0, 120),
                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                             Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(self.w.area_mensajes.viewport(), evento)
        APP.processEvents()
        self.assertLess(self.barra().value(), self.barra().maximum())
        self.assertFalse(self.w._seguir_final)
        self.barra().triggerAction(QAbstractSlider.SliderAction.SliderToMaximum)
        APP.processEvents()
        self.assertTrue(self.w._seguir_final)
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_cambio_rango_no_se_interpreta_como_accion_del_usuario(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        self.assertTrue(self.w._seguir_final)
        version = self.w._version_navegacion
        self.barra().setMaximum(self.barra().maximum() + 200)
        self.assertEqual(self.w._version_navegacion, version)
        self.assertTrue(self.w._seguir_final)
        self.assertEqual(self.barra().value(), self.barra().maximum())
        self.subir()
        version = self.w._version_navegacion
        self.barra().setMaximum(self.barra().maximum() + 200)
        self.assertEqual(self.w._version_navegacion, version)
        self.assertFalse(self.w._seguir_final)
        self.assertEqual(self.barra().value(), self.barra().minimum())

    def test_umbral_reactiva_seguimiento_cerca_del_final(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        barra = self.barra()
        barra.setSliderPosition(barra.maximum() - self.w.UMBRAL_FINAL - 1)
        barra.triggerAction(QAbstractSlider.SliderAction.SliderMove)
        APP.processEvents()
        self.assertFalse(self.w._seguir_final)
        self.assertTrue(self.w.boton_ir_final.isVisible())
        barra.setSliderPosition(barra.maximum() - self.w.UMBRAL_FINAL)
        barra.triggerAction(QAbstractSlider.SliderAction.SliderMove)
        APP.processEvents()
        self.assertTrue(self.w._seguir_final)
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_vacia_no_muestra_boton_si_el_placeholder_desborda(self):
        self.barra().setRange(0, 500)
        self.barra().setValue(0)
        self.w._actualizar_boton_final()
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_streaming_sigue_y_respeta_lectura_y_render_final(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        worker = self.iniciar()
        worker.fragmento.emit(worker.generacion_id, 41, "línea\n" * 150)
        self.w.actualizar_streaming()
        QTest.qWait(60)
        self.assertEqual(self.barra().value(), self.barra().maximum())
        self.subir()
        valor = self.barra().value()
        worker.fragmento.emit(worker.generacion_id, 41, "más texto\n" * 150)
        self.w.actualizar_streaming()
        QTest.qWait(60)
        self.assertFalse(self.w._seguir_final)
        self.assertEqual(self.barra().value(), valor)
        worker.terminar()
        QTest.qWait(100)
        self.assertFalse(self.w._seguir_final)
        self.assertEqual(self.barra().value(), valor)
        self.assertTrue(self.w.boton_ir_final.isVisible())

    def test_render_final_siguiendo_con_ajustes_diferidos(self):
        self.abrir(41, mensajes_extensos("uno", 5))
        QTest.qWait(60)
        worker = self.iniciar()
        worker.fragmento.emit(worker.generacion_id, 41, "Texto\n\n" + ("| A | B |\n| --- | --- |\n| largo | " + "palabras " * 80 + " |\n\n") * 8)
        worker.terminar()
        QTest.qWait(120)
        self.assertTrue(self.w._seguir_final)
        self.assertEqual(self.barra().value(), self.barra().maximum())
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_cambio_rapido_invalida_ajuste_anterior_y_respeta_movimiento(self):
        self.abrir(41, mensajes_extensos("uno"))
        anterior = self.w._ajuste_pendiente
        self.abrir(42, mensajes_extensos("dos"))
        self.assertNotEqual(anterior[0], self.w._version_navegacion)
        QTest.qWait(100)
        self.assertEqual(self.barra().value(), self.barra().maximum())
        self.subir()
        self.w._ajuste_pendiente = anterior
        self.w._ejecutar_ajuste_navegacion()
        self.assertEqual(self.barra().value(), self.barra().minimum())
        self.assertFalse(self.w._seguir_final)
        self.assertEqual(self.w.controller.conversation_id, 42)

    def test_accion_manual_invalida_ajuste_diferido_de_la_misma_conversacion(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        self.w._programar_ajuste_navegacion()
        anterior = self.w._ajuste_pendiente
        self.subir()
        self.w._ajuste_pendiente = anterior
        self.w._ejecutar_ajuste_navegacion()
        self.assertEqual(self.barra().value(), self.barra().minimum())
        self.assertFalse(self.w._seguir_final)

    def test_nueva_conversacion_reinicia_y_no_aplica_ajuste_anterior(self):
        self.abrir(41, mensajes_extensos("uno"))
        anterior = self.w._ajuste_pendiente
        self.w.nueva_conversacion()
        self.w._ajuste_pendiente = anterior
        self.w._ejecutar_ajuste_navegacion()
        QTest.qWait(80)
        self.assertEqual(self.w.controller.conversation_id, 99)
        self.assertTrue(self.w._seguir_final)
        self.assertEqual(self.barra().maximum(), 0)
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_eliminar_conversacion_actual_reinicia_navegacion(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        self.subir()
        self.w.controller.eliminar_conversacion = lambda identificador: True
        with patch("gui.main_window.ConfirmDialog") as dialogo:
            dialogo.return_value.exec.return_value = QDialog.DialogCode.Accepted
            self.w.eliminar_conversacion()
        QTest.qWait(50)
        self.assertIsNone(self.w.controller.conversation_id)
        self.assertTrue(self.w._seguir_final)
        self.assertTrue(self.w.boton_ir_final.isHidden())

    def test_posicion_flotante_en_redimensionamiento(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        self.subir()
        for ancho, alto in ((1000, 700), (700, 500), (1200, 800)):
            self.w.resize(ancho, alto)
            QTest.qWait(40)
            boton = self.w.boton_ir_final
            viewport = self.w.area_mensajes.viewport()
            self.assertEqual(boton.parentWidget(), viewport)
            self.assertLessEqual(abs(boton.geometry().center().x() - viewport.rect().center().x()), 1)
            self.assertEqual(viewport.height() - boton.y() - boton.height(), 16)
            self.assertEqual(boton.size().width(), 42)

    def test_seleccion_y_copia_de_texto_en_mensaje_anterior(self):
        self.abrir(41, mensajes_extensos("uno"))
        QTest.qWait(80)
        worker = self.iniciar()
        self.subir()
        anterior = next(self.w.layout_mensajes.itemAt(i).widget() for i in range(self.w.layout_mensajes.count()) if isinstance(self.w.layout_mensajes.itemAt(i).widget(), ChatBubble))
        navegador = anterior.mensaje.findChildren(QTextBrowser)[0]
        cursor = navegador.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor, 5)
        navegador.setTextCursor(cursor)
        seleccionado = navegador.textCursor().selectedText()
        worker.fragmento.emit(worker.generacion_id, 41, "nuevo " * 200)
        self.w.actualizar_streaming()
        worker.terminar()
        QTest.qWait(80)
        self.assertEqual(navegador.textCursor().selectedText(), seleccionado)
        navegador.copy()
        self.assertEqual(APP.clipboard().text(), seleccionado)


if __name__ == "__main__": unittest.main()
