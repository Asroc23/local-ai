"""Seguridad de generación con Qt y servicios simulados, sin red ni SQLite."""
import asyncio
import os
import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem

from gui.controller import GUIController
from gui.main_window import ChatWorker, MainWindow

APP = QApplication.instance() or QApplication([])


class ServicioConversacion:
    def __init__(self):
        self.guardados = []
        self.titulos = []

    def guardar_mensaje(self, conversacion, role, texto):
        self.guardados.append((conversacion, role, texto))

    def cambiar_titulo(self, conversacion, titulo):
        self.titulos.append((conversacion, titulo))


class WorkerSimulado(QObject):
    fragmento = Signal(str, object, str)
    finished = Signal()
    instancias = []

    def __init__(self, controller, prompt, generacion_id, conversation_id):
        super().__init__()
        self.controller = controller
        self.prompt = prompt
        self.generacion_id = generacion_id
        self.conversation_id = conversation_id
        self.error_mensaje = None
        self.iniciado = False
        self.instancias.append(self)

    def start(self):
        self.iniciado = True

    def terminar(self, error=None):
        self.error_mensaje = error
        self.finished.emit()


class ControladorSimulado:
    def __init__(self, system_message):
        self.conversation_id = 41
        self.activa = None
        self.messages = [system_message.copy()]
        self.system_message = system_message
        self.nuevas = self.abiertas = self.eliminadas = 0

    def iniciar_generacion(self, generacion, conversacion):
        if self.activa is not None or conversacion != self.conversation_id:
            raise RuntimeError("Reserva inválida")
        self.activa = (generacion, conversacion)

    def finalizar_generacion(self, generacion, conversacion):
        if self.activa == (generacion, conversacion):
            self.activa = None

    def listar_conversaciones(self):
        return [(41, "uno"), (42, "dos")]

    def limpiar_documento(self):
        pass

    def nueva_conversacion(self):
        self.nuevas += 1

    def abrir_conversacion(self, identificador):
        self.abiertas += 1

    def eliminar_conversacion(self, identificador):
        self.eliminadas += 1


class PruebasVentana(unittest.TestCase):
    def setUp(self):
        self.controlador = patch("gui.main_window.GUIController", ControladorSimulado)
        self.worker = patch("gui.main_window.ChatWorker", WorkerSimulado)
        self.controlador.start()
        self.worker.start()
        WorkerSimulado.instancias = []
        self.ventana = MainWindow()

    def tearDown(self):
        if self.ventana._generacion_activa is not None:
            self.ventana.worker.terminar()
        self.ventana.close()
        self.ventana.deleteLater()
        APP.processEvents()
        self.worker.stop()
        self.controlador.stop()

    def iniciar(self, texto="hola"):
        self.ventana.entrada.setText(texto)
        self.ventana.enviar_mensaje()
        return self.ventana.worker

    def test_identidad_unica_y_nueva_generacion(self):
        primero = self.iniciar()
        identidad = primero.generacion_id
        self.assertEqual(primero.conversation_id, 41)
        primero.terminar()
        segundo = self.iniciar("siguiente")
        self.assertNotEqual(identidad, segundo.generacion_id)
        self.assertTrue(segundo.iniciado)
        self.assertEqual(segundo.conversation_id, 41)

    def test_bloqueo_controles_y_metodos(self):
        worker = self.iniciar()
        ventana = self.ventana
        for control in (ventana.boton_enviar, ventana.entrada, ventana.boton_nueva,
                        ventana.historial, ventana.boton_eliminar, ventana.boton_archivo):
            self.assertFalse(control.isEnabled())
        ventana.nueva_conversacion()
        item = QListWidgetItem("dos")
        item.setData(Qt.ItemDataRole.UserRole, 42)
        ventana.seleccionar_conversacion(item)
        ventana.eliminar_conversacion()
        ventana.adjuntar_archivo()
        ventana.entrada.setText("intento")
        ventana.enviar_mensaje()
        self.assertEqual(len(WorkerSimulado.instancias), 1)
        self.assertIs(ventana.worker, worker)
        self.assertEqual((ventana.controller.nuevas, ventana.controller.abiertas,
                          ventana.controller.eliminadas), (0, 0, 0))

    def test_senales_tardias_y_conversacion_incorrecta(self):
        anterior = self.iniciar()
        anterior.terminar()
        actual = self.iniciar("otra")
        anterior.fragmento.emit(anterior.generacion_id, 41, "viejo")
        actual.fragmento.emit(actual.generacion_id, 42, "conversación incorrecta")
        anterior.terminar()
        anterior.terminar("error tardío")
        self.assertEqual(self.ventana._texto_respuesta, "")
        self.assertIs(self.ventana.worker, actual)
        self.assertFalse(self.ventana.boton_enviar.isEnabled())
        actual.fragmento.emit(actual.generacion_id, 41, "correcto")
        self.assertEqual(self.ventana._texto_respuesta, "correcto")
        actual.terminar()
        self.assertEqual(self.ventana.burbuja_ia.content, "correcto")

    def test_restauracion_en_exito_y_error(self):
        for error in (None, "falló"):
            with self.subTest(error=error):
                self.ventana.boton_archivo.setEnabled(False)
                worker = self.iniciar()
                worker.fragmento.emit(worker.generacion_id, 41, "respuesta")
                worker.terminar(error)
                self.assertIsNone(self.ventana._generacion_activa)
                self.assertIsNone(self.ventana.controller.activa)
                self.assertTrue(self.ventana.boton_enviar.isEnabled())
                self.assertTrue(self.ventana.boton_nueva.isEnabled())
                self.assertTrue(self.ventana.historial.isEnabled())
                self.assertFalse(self.ventana.boton_archivo.isEnabled())
                self.assertFalse(self.ventana._timer_streaming.isActive())

    def test_cierre_bloqueado_mientras_hay_generacion(self):
        worker = self.iniciar()
        evento = QCloseEvent()
        with patch("gui.main_window.QMessageBox.information") as aviso:
            self.ventana.closeEvent(evento)
        self.assertFalse(evento.isAccepted())
        aviso.assert_called_once()
        worker.terminar()
        evento = QCloseEvent()
        self.ventana.closeEvent(evento)
        self.assertTrue(evento.isAccepted())

    def test_error_al_iniciar_worker_restaura_controles(self):
        with patch("gui.main_window.ChatWorker", side_effect=RuntimeError("inicio")):
            self.ventana.entrada.setText("hola")
            self.ventana.enviar_mensaje()
        self.assertIsNone(self.ventana._generacion_activa)
        self.assertIsNone(self.ventana.controller.activa)
        self.assertTrue(self.ventana.boton_enviar.isEnabled())
        self.assertFalse(self.ventana._timer_streaming.isActive())

    def test_worker_real_emite_en_hilo_y_finaliza(self):
        async def enviar(prompt, generacion_id, conversation_id):
            yield "respuesta "
            yield "completa"
        self.ventana.controller.enviar_mensaje = enviar
        with patch("gui.main_window.ChatWorker", ChatWorker):
            self.ventana.entrada.setText("hola")
            self.ventana.enviar_mensaje()
            for _ in range(100):
                if self.ventana._generacion_activa is None:
                    break
                QTest.qWait(10)
        self.assertIsNone(self.ventana._generacion_activa)
        self.assertEqual(self.ventana.burbuja_ia.content, "respuesta completa")
        self.assertTrue(self.ventana.boton_enviar.isEnabled())

    def test_worker_real_con_error_conserva_parcial_y_restaura(self):
        async def enviar(prompt, generacion_id, conversation_id):
            yield "parcial"
            raise RuntimeError("error simulado")
        self.ventana.controller.enviar_mensaje = enviar
        with patch("gui.main_window.ChatWorker", ChatWorker):
            self.ventana.entrada.setText("hola")
            self.ventana.enviar_mensaje()
            for _ in range(100):
                if self.ventana._generacion_activa is None:
                    break
                QTest.qWait(10)
        self.assertIsNone(self.ventana._generacion_activa)
        self.assertEqual(self.ventana.burbuja_ia.content, "parcial")
        self.assertTrue(self.ventana.boton_enviar.isEnabled())


class PruebasControlador(unittest.TestCase):
    def setUp(self):
        c = GUIController.__new__(GUIController)
        c._bloqueo_generacion = RLock()
        c._generacion_activa = None
        c.conversation_id = 41
        c.system_message = {"role": "system", "content": "sistema"}
        c.messages = [c.system_message.copy()]
        c.conversation = ServicioConversacion()
        c.command_service = Mock()
        c.document_service = SimpleNamespace(tiene_documento=lambda: False)
        c.memory_service = SimpleNamespace(
            limitar_memoria=lambda mensajes, max_messages: mensajes,
            obtener_contexto_memoria=lambda prompt, limite: "",
            guardar_memoria_automatica=lambda resultado: None,
            contar_mensajes_conversacion=lambda identificador: 2,
        )
        c.summary_service = SimpleNamespace(obtener_ultimo_resumen=lambda identificador: 0)
        async def extraer(prompt):
            return {"guardar": False}
        c.memory_extractor = SimpleNamespace(analizar=extraer)
        self.c = c

    def test_bloqueos_y_reserva_unica(self):
        c = self.c
        c.iniciar_generacion("uno", 41)
        with self.assertRaises(RuntimeError):
            c.iniciar_generacion("dos", 41)
        with self.assertRaises(RuntimeError):
            c.nueva_conversacion()
        with self.assertRaises(RuntimeError):
            c.abrir_conversacion(42)
        with self.assertRaises(RuntimeError):
            c.eliminar_conversacion(41)
        with self.assertRaises(RuntimeError):
            c.adjuntar_pdf("irrelevante.pdf")
        c.finalizar_generacion("vieja", 41)
        self.assertEqual(c._generacion_activa, ("uno", 41))
        c.finalizar_generacion("uno", 41)
        self.assertIsNone(c._generacion_activa)
        with self.assertRaises(RuntimeError):
            c.iniciar_generacion("tres", 42)

    def test_persistencia_utiliza_conversacion_reservada(self):
        c = self.c
        async def streaming(mensajes):
            yield "primera "
            # Simula una mutación ajena que evita los métodos protegidos.
            c.conversation_id = 42
            yield "parte"
        c.llm_service = SimpleNamespace(chat_stream=streaming)
        c.iniciar_generacion("uno", 41)
        async def consumir():
            return [x async for x in c.enviar_mensaje("hola", "uno", 41)]
        self.assertEqual(asyncio.run(consumir()), ["primera ", "parte"])
        self.assertEqual(c.conversation.guardados, [(41, "user", "hola"),
                                                     (41, "assistant", "primera parte")])
        self.assertEqual(c.conversation.titulos[0][0], 41)

    def test_identidad_incorrecta_no_guarda_mensajes(self):
        c = self.c
        c.iniciar_generacion("uno", 41)
        async def consumir():
            return [x async for x in c.enviar_mensaje("hola", "otro", 41)]
        with self.assertRaises(RuntimeError):
            asyncio.run(consumir())
        self.assertEqual(c.conversation.guardados, [])


if __name__ == "__main__":
    unittest.main()
