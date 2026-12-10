# ==========================================
# VENTANA PRINCIPAL
# ==========================================

import asyncio
import threading
import os
import hashlib
from dataclasses import replace
from contextlib import aclosing
from uuid import uuid4

from PySide6.QtCore import (
    QThread,
    Signal,
    Qt,
    QTimer,
    QEvent,
    QSettings,
    QPropertyAnimation,
    QEasingCurve,
)
from PySide6.QtGui import QRegion, QIcon

from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QLineEdit,
    QLabel,
    QListWidget,
    QListView,
    QStyledItemDelegate,
    QMessageBox,
    QInputDialog,
    QScrollArea,
    QDialog,
    QFileDialog,
    QMenu,
    QStyle,
    QStyleOptionViewItem,
)

from gui.composer import Composer
from gui.theme import stylesheet, apply_theme, ASSETS, icon_for
from gui.config_service import ConfigService
from gui.controller import GUIController
from gui import performance
from backend.generation_control import CONTROL_ACTUAL, ControlRecepcion, ResultadoGeneracion
from backend.secondary_coordinator import Coordinador, Trabajo
from backend.summary_work import capturar_trabajo_memoria
from backend.lmstudio_errors import LMStudioProtocolError, LMStudioTimeout
from gui.memory_window import MemoryWindow
from gui.chat_bubble import ChatBubble
from gui.document_widgets import DocumentoIncorporado
from gui.empty_state import EmptyState
from gui.custom_dialog import (
    ConfirmDialog,
    RenameDialog,
)

# ==========================================
# CONFIGURACIÓN
# ==========================================

SYSTEM_MESSAGE = {
    "role": "system",
    "content": (
        "Eres un asistente de inteligencia artificial "
        "útil, claro y preciso. "
        "Mantén el contexto de la conversación."
    )
}


class DelegadoHistorial(QStyledItemDelegate):
    """Limita la anchura de cada elemento al área visible del historial."""

    def paint(self, painter, option, index):
        opcion = QStyleOptionViewItem(option)
        self.initStyleOption(opcion, index)
        opcion.text = ''
        self.parent().style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opcion, painter, self.parent())

    def sizeHint(self, option, index):
        tamano = super().sizeHint(option, index)
        tamano.setWidth(min(tamano.width(), max(1, self.parent().viewport().width())))
        return tamano


# ==========================================
# WORKER
# ==========================================

class DocumentWorker(QThread):
    incorporado = Signal(str, object)
    fallo = Signal(str, str)

    def __init__(self, controller, conversation_id, rutas):
        super().__init__()
        self.controller, self.conversation_id, self.rutas = controller, conversation_id, rutas
        self.cancelado = threading.Event()

    def run(self):
        vistos = set()
        for doc in self.controller.document_service.documentos:
            try:
                with open(doc['ruta'], 'rb') as archivo:
                    vistos.add(hashlib.file_digest(archivo, 'sha256').digest())
            except OSError:
                continue
        for ruta in self.rutas:
            if self.cancelado.is_set():
                break
            try:
                with open(ruta, 'rb') as archivo:
                    huella = hashlib.file_digest(archivo, 'sha256').digest()
                if huella in vistos:
                    raise ValueError('El documento ya está asociado a esta conversación.')
                if self.cancelado.is_set():
                    break
                with self.controller._bloqueo_generacion:
                    if self.controller.conversation_id != self.conversation_id:
                        raise RuntimeError('La conversación activa cambió.')
                    documento = self.controller.adjuntar_pdf(ruta)
                vistos.add(huella)
                self.incorporado.emit(ruta, documento)
            except Exception as exc:
                self.fallo.emit(ruta, str(exc))


class ChatWorker(QThread):

    fragmento = Signal(str, object, str)
    recepcion_completada = Signal(str, object)
    principal_persistida = Signal(str, object)

    def __init__(
        self,
        controller,
        prompt,
        generacion_id,
        conversation_id
    ):

        super().__init__()

        self.controller = controller
        self.prompt = prompt
        self.generacion_id = generacion_id
        self.conversation_id = conversation_id
        self.error_mensaje = None
        self.error_detalle = None
        self.resultado = None
        self._fragmentos_recibidos = []
        self.solo_principal = False
        self.datos_principal = {}
        self._control_recepcion = ControlRecepcion(generacion_id, conversation_id, self.recepcion_completada.emit,
                                                   self._notificar_persistencia)

    def _notificar_persistencia(self, generacion_id, conversation_id):
        performance.marca(generacion_id, "persistencia")
        if not self.solo_principal:
            self.principal_persistida.emit(generacion_id, conversation_id)

    def solicitar_cancelacion(self, generacion_id, conversation_id):
        return self._control_recepcion.solicitar(generacion_id, conversation_id)

    def run(self):

        performance.marca(self.generacion_id, "inicio_worker")

        async def consumir():
            if self.solo_principal:
                generador = self.controller._generar_principal(
                    self.prompt, self.generacion_id, self.conversation_id, self.datos_principal)
            else:
                generador = self.controller.enviar_mensaje(
                    self.prompt, self.generacion_id, self.conversation_id)
            async with aclosing(generador) as flujo:
                async for texto in flujo:
                    self._fragmentos_recibidos.append(texto)
                    self.fragmento.emit(self.generacion_id, self.conversation_id, texto)

        async def ejecutar():
            token = CONTROL_ACTUAL.set(self._control_recepcion)
            estado = "error"
            error_principal = None
            error_persistencia = None
            error_procesamiento = None
            categoria_error = None
            etapa_procesamiento = None
            try:
                preparar = getattr(self.controller, 'preparar_persistencia_generacion', None)
                if preparar is not None:
                    preparar(self.prompt, self.generacion_id, self.conversation_id)
                tarea = asyncio.create_task(consumir())
                self._control_recepcion.publicar(asyncio.get_running_loop(), tarea)
                try:
                    await tarea
                    estado = "completa"
                except asyncio.CancelledError:
                    estado = "cancelada"
                except Exception as e:
                    causa = e.__context__
                    while causa is not None and not isinstance(causa, asyncio.CancelledError):
                        causa = causa.__context__
                    if self._control_recepcion.cancelada and causa is not None:
                        self._control_recepcion.registrar_incidencia_limpieza(type(e).__name__)
                        estado = 'cancelada'
                    elif self._control_recepcion.confirmada and not self._control_recepcion.persistida:
                        estado = 'completa'
                        error_persistencia = f'No se pudo guardar el resultado: {e}'
                        self.error_mensaje = error_persistencia
                    else:
                        self.error_mensaje = str(e)
                        causa = e.__cause__
                        self.error_detalle = (f'{type(e).__name__}: {e}' +
                            (f' · Causa: {type(causa).__name__}: {causa}' if causa else ''))[:600]
                        estado = "completa" if self._control_recepcion.persistida else "error"
                        error_principal = str(e)  # Compatibilidad del campo histórico de diagnóstico.
                        if estado == 'completa':
                            error_procesamiento = str(e)
                            etapa_procesamiento = getattr(e, 'operacion_secundaria', None)
                        else:
                            categoria_error = e.categoria if isinstance(e, (LMStudioTimeout, LMStudioProtocolError)) else None
                            if isinstance(e, LMStudioProtocolError):
                                performance.valor(self.generacion_id, 'error_categoria', e.categoria)
                        if isinstance(e, LMStudioTimeout):
                            if e.fallo_limpieza:
                                self._control_recepcion.registrar_incidencia_limpieza(e.fallo_limpieza)
                            categorias = {'timeout_connect','timeout_write','timeout_pool','timeout_read',
                                          'timeout_first_content','timeout_idle','timeout_finish','timeout_total'}
                            etapas = {'apertura_cliente','encabezados','primer_contenido','contenido',
                                      'finalizacion','memoria','resumen','modelos'}
                            performance.valor(self.generacion_id, 'timeout_categoria', e.categoria if e.categoria in categorias else 'otra')
                            performance.valor(self.generacion_id, 'timeout_etapa', e.etapa if e.etapa in etapas else 'otra')
                            performance.valor(self.generacion_id, 'timeout_limite_s', e.limite)
                            performance.valor(self.generacion_id, 'timeout_transcurrido_s', e.transcurrido)
            finally:
                incidencia = self._control_recepcion.incidencia_limpieza
                self._control_recepcion.cerrar()
                CONTROL_ACTUAL.reset(token)
                self.resultado = ResultadoGeneracion(
                    self.generacion_id, self.conversation_id, estado,
                    "".join(self._fragmentos_recibidos), error_principal, incidencia,
                    error_persistencia, error_procesamiento, categoria_error,
                    etapa_procesamiento, self._control_recepcion.persistida
                )
                persistir = getattr(self.controller, 'persistir_resultado_generacion', None)
                if persistir is not None and error_persistencia is None:
                    try:
                        guardado = persistir(self.resultado)
                        if guardado is True:
                            self.resultado = replace(self.resultado, persistida=True)
                        elif guardado is False:
                            self.error_mensaje = 'No se pudo guardar el resultado: estado terminal incompatible.'
                            self.resultado = replace(self.resultado, error_persistencia=self.error_mensaje, persistida=False)
                    except Exception as e:
                        self.error_mensaje = f'No se pudo guardar el resultado: {e}'
                        self.resultado = replace(self.resultado, error_persistencia=self.error_mensaje, persistida=False)
                if incidencia:
                    aviso = f'Incidencia de limpieza ({incidencia}).'
                    self.error_mensaje = f'{self.error_mensaje} {aviso}' if self.error_mensaje else aviso
                performance.valor(self.generacion_id, 'tiene_parcial', int(bool(self.resultado.texto)))
                performance.valor(self.generacion_id, 'incidencia_limpieza', int(bool(incidencia)))
                performance.valor(self.generacion_id, 'persistencia_confirmada', int(bool(self.resultado.persistida)))
                performance.valor(self.generacion_id, 'incidencia_secundaria', int(bool(error_procesamiento)))

        try:

            asyncio.run(
                ejecutar()
            )

        except Exception as e:

            self.error_mensaje = str(e)
            self.resultado = ResultadoGeneracion(
                self.generacion_id, self.conversation_id, "error",
                "".join(self._fragmentos_recibidos), self.error_mensaje
            )
        finally:
            self._control_recepcion.cerrar()
            if (self.solo_principal and self.resultado is not None
                    and self.resultado.estado == 'completa' and self.resultado.persistida
                    and not self.resultado.error_persistencia):
                self.principal_persistida.emit(self.generacion_id, self.conversation_id)
            performance.marca(self.generacion_id, "fin_worker")


# ==========================================
# VENTANA PRINCIPAL
# ==========================================

class SecondaryWorker(QThread):
    def __init__(self, controller, trabajo):
        super().__init__()
        self.controller = controller
        self.trabajo = trabajo
        self.error = None
        self.resultado = None
        self.cancelada = False
        self._lock_cancelacion = threading.Lock()
        self._loop = None
        self._tarea = None
        self._solicitada = False

    def solicitar_cancelacion(self):
        with self._lock_cancelacion:
            self._solicitada = True
            if self._loop is not None and self._tarea is not None:
                try:
                    self._loop.call_soon_threadsafe(self._tarea.cancel)
                except RuntimeError:
                    pass

    def run(self):
        tipo, generacion = self.trabajo.tipo, self.trabajo.generacion_id
        performance.marca(generacion, 'inicio_' + tipo)

        async def ejecutar():
            with self._lock_cancelacion:
                self._loop = asyncio.get_running_loop()
                self._tarea = asyncio.current_task()
                solicitada = self._solicitada
            if solicitada:
                raise asyncio.CancelledError()
            if tipo == 'memoria':
                trabajo, migrada, captura = self.trabajo.datos
                await self.controller._extraer_memoria(trabajo, migrada, captura, True)
            else:
                self.resultado = await self.controller._actualizar_resumen(self.trabajo)

        try:
            asyncio.run(ejecutar())
        except asyncio.CancelledError:
            self.cancelada = True
        except Exception as exc:
            self.error = str(exc)
        finally:
            with self._lock_cancelacion:
                self._loop = None
                self._tarea = None
            performance.marca(generacion, 'fin_' + tipo)



class MainWindow(QMainWindow):

    # Margen de tolerancia para pequeños movimientos de rueda y de geometría.
    UMBRAL_FINAL = 48

    def __init__(self):

        super().__init__()

        self.setWindowTitle(
            "Local AI"
        )

        self.resize(
            1100,
            700
        )

        # ==========================================
        # CONTROLADOR
        # ==========================================

        self.controller = GUIController(
            SYSTEM_MESSAGE
        )

        self.worker = None
        self.coordinador = Coordinador()
        self._trabajo_actual = None
        self._worker_secundario = None
        self._consultas_modelos = set()
        self._documentos_pendientes = {}
        self._document_worker = None
        self._enviar_tras_documentos = False
        self.setAcceptDrops(True)
        self.ventana_configuracion = None
        self._cerrando = False
        self._metricas_secundarias = {}
        self._generacion_activa = None
        self._estado_generacion = 'disponible'
        self._stop_habilitado = False
        self._estado_controles_generacion = None
        self._seguir_final = True
        self._scroll_programatico = False
        self._version_navegacion = 0
        self._ancla_lectura = None
        self._ajuste_pendiente = None

        # ==========================================
        # STREAMING SUAVE
        # ==========================================

        self._texto_respuesta = ""
        self._fragmentos_pendientes = []

        self._timer_streaming = QTimer(self)
        self._timer_streaming.setInterval(40)

        self._timer_streaming.timeout.connect(
            self.actualizar_streaming
        )

        # ==========================================
        # INTERFAZ
        # ==========================================

        self.crear_interfaz()
        self._iniciar_navegacion()

        self.cargar_conversaciones()

        # Seleccionar la conversación activa al iniciar
        self.seleccionar_conversacion_activa()

    # ==========================================
    # CREAR INTERFAZ
    # ==========================================

    def crear_interfaz(self):

        contenedor = QWidget()

        layout_principal = QHBoxLayout()

        layout_principal.setContentsMargins(
            0,
            0,
            0,
            0
        )

        layout_principal.setSpacing(
            0
        )

        # ==========================================
        # PANEL LATERAL
        # ==========================================

        panel_lateral = QVBoxLayout()

        panel_lateral.setContentsMargins(
            12,
            12,
            12,
            12
        )

        panel_lateral.setSpacing(
            10
        )

        titulo = QLabel(
            "Local AI"
        )

        titulo.setObjectName(
            "titulo_lateral"
        )

        boton_nueva = QPushButton(
            "Nueva conversación"
        )

        boton_nueva.setObjectName(
            "boton_nueva"
        )

        boton_memorias = QPushButton(
            "Memorias"
        )

        boton_memorias.setObjectName("boton_secundario")

        historial = QListWidget()
        historial.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        historial.setTextElideMode(Qt.TextElideMode.ElideRight)
        historial.setResizeMode(QListView.ResizeMode.Adjust)
        historial.setItemDelegate(DelegadoHistorial(historial))

        historial.setObjectName(
            "historial"
        )

        boton_eliminar = QPushButton("Eliminar conversación")
        boton_eliminar.setObjectName("boton_secundario")

        boton_renombrar = QPushButton("Renombrar conversación")
        boton_renombrar.setObjectName("boton_secundario")

        panel_lateral.addWidget(
            titulo
        )

        panel_lateral.addWidget(
            boton_nueva
        )


        panel_lateral.addWidget(
            historial
        )

        buscador = QLineEdit()
        buscador.setPlaceholderText("Buscar conversaciones")
        panel_lateral.insertWidget(2, buscador)
        panel_lateral.addWidget(boton_memorias)
        boton_tema = QPushButton("Cambiar tema")
        panel_lateral.addWidget(boton_tema)
        boton_eliminar.hide()
        boton_renombrar.hide()

        panel_lateral_widget = QWidget()

        panel_lateral_widget.setLayout(
            panel_lateral
        )

        panel_lateral_widget.setObjectName("panel_lateral")
        panel_lateral_widget.setMinimumWidth(220)
        panel_lateral_widget.setMaximumWidth(280)

        # ==========================================
        # PANEL DE CHAT
        # ==========================================

        panel_chat = QVBoxLayout()

        panel_chat.setContentsMargins(
            0,
            0,
            0,
            0
        )

        panel_chat.setSpacing(
            0
        )

        titulo_chat = QLabel(
            "Conversación"
        )

        titulo_chat.setObjectName(
            "titulo_chat"
        )

        area_mensajes = QScrollArea()

        area_mensajes.setWidgetResizable(
            True
        )

        area_mensajes.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded
        )

        area_mensajes.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff
        )

        area_mensajes.setObjectName(
            "area_mensajes"
        )

        contenedor_mensajes = QWidget()

        contenedor_mensajes.setObjectName(
            "contenedor_mensajes"
        )

        layout_mensajes = QVBoxLayout(
            contenedor_mensajes
        )

        layout_mensajes.setContentsMargins(
            10,
            10,
            10,
            10
        )

        layout_mensajes.setSpacing(
            4
        )

        layout_mensajes.addStretch()

        area_mensajes.setWidget(
            contenedor_mensajes
        )

        # ==========================================
        # ENTRADA DE MENSAJE
        # ==========================================

        entrada = Composer()

        entrada.setPlaceholderText(
            "Escribe un mensaje..."
        )

        entrada.returnPressed.connect(
            self.enviar_mensaje
        )

        # ==========================================
        # BOTÓN ADJUNTAR ARCHIVO
        # ==========================================

        boton_archivo = QPushButton(
            ""
        )

        boton_archivo.setFixedSize(
            46,
            46
        )

        boton_archivo.setToolTip(
            "Adjuntar archivo"
        )

        # ==========================================
        # BOTÓN ENVIAR
        # ==========================================

        boton_enviar = QPushButton(
            ""
        )

        boton_enviar.setFixedSize(
            46,
            46
        )

        boton_enviar.setToolTip(
            "Enviar mensaje"
        )
        boton_enviar.setAccessibleName('Enviar mensaje')

        # ==========================================
        # PANEL DE ENTRADA
        # ==========================================

        panel_entrada = QHBoxLayout()

        panel_entrada.setContentsMargins(
            12,
            10,
            12,
            14
        )

        panel_entrada.setSpacing(
            10
        )

        compositor = QWidget()
        compositor.setObjectName('compositor')
        contenido_compositor = QHBoxLayout(compositor)
        contenido_compositor.setContentsMargins(6, 4, 6, 4)
        contenido_compositor.setSpacing(4)
        boton_archivo.setObjectName('adjuntar')
        boton_enviar.setObjectName('enviar')
        contenido_compositor.addWidget(boton_archivo, 0, Qt.AlignmentFlag.AlignBottom)
        contenido_compositor.addWidget(entrada, 1)
        entrada.pdfDropped.connect(self.agregar_adjuntos)
        contenido_compositor.addWidget(boton_enviar, 0, Qt.AlignmentFlag.AlignBottom)
        panel_entrada.addWidget(compositor)

        # ==========================================
        # ARMAR PANEL DE CHAT
        # ==========================================

        encabezado_widget = QWidget()
        encabezado_widget.setObjectName('encabezado_chat')
        encabezado_widget.setFixedHeight(64)
        encabezado = QHBoxLayout(encabezado_widget)
        encabezado.setContentsMargins(16, 5, 16, 5)
        boton_panel = QPushButton()
        boton_panel.setObjectName('boton_panel')
        boton_panel.setToolTip("Mostrar u ocultar barra lateral")
        encabezado.addWidget(boton_panel)
        titulos = QVBoxLayout()
        titulos.setContentsMargins(0, 0, 0, 0)
        titulos.setSpacing(1)
        titulos.addWidget(titulo_chat)
        cliente = getattr(getattr(self.controller, 'llm_service', None), 'client', None)
        modelo = QLabel(str(getattr(cliente, 'model', 'Modelo no configurado')))
        modelo.setObjectName('modelo_chat')
        titulos.addWidget(modelo)
        encabezado.addLayout(titulos)
        encabezado.addStretch()
        configuracion = QPushButton()
        configuracion.setObjectName('configuracion')
        configuracion.setToolTip("Configuración")
        configuracion.setAccessibleName("Configuración")
        configuracion.clicked.connect(self.abrir_configuracion)
        encabezado.addWidget(configuracion)
        panel_chat.addWidget(encabezado_widget)

        panel_chat.addWidget(
            area_mensajes
        )

        panel_chat.setStretch(
            1,
            1
        )

        self.panel_adjuntos = QWidget()
        self.panel_adjuntos.setObjectName('panel_adjuntos')
        self.lista_adjuntos = QVBoxLayout(self.panel_adjuntos)
        self.lista_adjuntos.setContentsMargins(12, 0, 12, 0)
        self.lista_adjuntos.setSpacing(4)
        self.panel_adjuntos.hide()
        panel_chat.addWidget(self.panel_adjuntos)
        panel_chat.addLayout(
            panel_entrada
        )

        # ==========================================
        # UNIR PANELES
        # ==========================================

        layout_principal.addWidget(
            panel_lateral_widget,
            1
        )

        layout_principal.addLayout(
            panel_chat,
            3
        )

        contenedor.setLayout(
            layout_principal
        )

        self.setCentralWidget(
            contenedor
        )

        # ==========================================
        # CONECTAR BOTONES
        # ==========================================

        boton_enviar.clicked.connect(
            self._accion_enviar_stop
        )

        boton_nueva.clicked.connect(
            self.nueva_conversacion
        )

        historial.itemClicked.connect(
            self.seleccionar_conversacion
        )

        boton_eliminar.clicked.connect(
            self.eliminar_conversacion
        )

        boton_renombrar.clicked.connect(
            self.renombrar_conversacion
        )

        boton_memorias.clicked.connect(
            self.abrir_memorias
        )

        boton_archivo.clicked.connect(
            self.adjuntar_archivo
        )

        # ==========================================
        # GUARDAR REFERENCIAS
        # ==========================================

        for boton, nombre in ((boton_nueva, 'plus'), (boton_memorias, 'memory'),
                              (boton_tema, 'theme'), (boton_panel, 'menu'),
                              (configuracion, 'settings'), (boton_archivo, 'attach'),
                              (boton_enviar, 'send')):
            boton.setProperty('local_ai_icon', nombre)
            boton.setIcon(icon_for(nombre, 'claro'))
        self.modelo_chat = modelo
        self.panel_lateral = panel_lateral_widget
        self.titulo_chat = titulo_chat
        self.buscador = buscador
        self.settings = QSettings('Local AI', 'Local AI')
        cliente = getattr(getattr(self.controller, 'llm_service', None), 'client', None)
        self.config_service = ConfigService(self.settings, cliente) if cliente is not None else None
        if self.config_service is not None:
            config = self.config_service.cargar()
            self.config_service.aplicar(config)
            activo, modelo_documental = self.config_service.cargar_documentos()
            self.controller.rag_habilitado = activo
            self.controller.modelo_embeddings = modelo_documental
            servicio = getattr(self.controller, 'document_service', None)
            if servicio is not None and hasattr(servicio, 'limites'):
                servicio.limites = self.config_service.cargar_limites_documentos()
            self.modelo_chat.setText(config.modelo)
        self.tema = self.settings.value('tema', 'claro')
        if self.tema not in ('claro', 'oscuro'):
            self.tema = 'claro'
        self.aplicar_tema()
        boton_tema.clicked.connect(self.cambiar_tema)
        self._panel_abierto = True
        self._animacion_panel = QPropertyAnimation(panel_lateral_widget, b'maximumWidth', self)
        self._animacion_panel.setDuration(160)
        self._animacion_panel.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animacion_panel.finished.connect(self._fin_animacion_panel)
        boton_panel.clicked.connect(self.alternar_panel)
        buscador.textChanged.connect(self.filtrar_conversaciones)
        historial.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        historial.customContextMenuRequested.connect(self.menu_conversacion)
        self.entrada = entrada

        self.area_mensajes = area_mensajes

        self.contenedor_mensajes = (
            contenedor_mensajes
        )

        self.layout_mensajes = (
            layout_mensajes
        )

        self.boton_enviar = boton_enviar

        self.boton_nueva = boton_nueva

        self.historial = historial

        self.boton_eliminar = (
            boton_eliminar
        )

        self.memory_window = None

        self.boton_archivo = boton_archivo

    def operaciones_pendientes(self):
        return bool(self._cerrando or self._generacion_activa is not None or self.worker is not None
                    or self._worker_secundario is not None or self._trabajo_actual is not None
                    or self._consultas_modelos or self.coordinador.ocupado())

    def abrir_configuracion(self):
        if self.config_service is None or self._cerrando:
            return
        from gui.settings_window import SettingsWindow
        if self.ventana_configuracion is None or not self.ventana_configuracion.isVisible():
            self.ventana_configuracion = SettingsWindow(self)
        self.ventana_configuracion.show()
        self.ventana_configuracion.raise_()
        self.ventana_configuracion.activateWindow()

    def alternar_panel(self):
        self._panel_abierto = not self._panel_abierto
        self.panel_lateral.setMinimumWidth(0)
        self._animacion_panel.stop()
        if self._panel_abierto:
            self.panel_lateral.show()
        self._animacion_panel.setStartValue(self.panel_lateral.width())
        self._animacion_panel.setEndValue(280 if self._panel_abierto else 0)
        self._animacion_panel.start()

    def _fin_animacion_panel(self):
        if not self._panel_abierto:
            self.panel_lateral.hide()

    def aplicar_tema(self):
        apply_theme(QApplication.instance(), self.tema)
        self.settings.setValue('tema', self.tema)
        self.settings.sync()

    def cambiar_tema(self):
        self.tema = 'oscuro' if self.tema == 'claro' else 'claro'
        self.aplicar_tema()
        if self.ventana_configuracion is not None and self.ventana_configuracion.isVisible():
            self.ventana_configuracion.tema.setCurrentIndex(1 if self.tema == 'oscuro' else 0)

    def filtrar_conversaciones(self, texto):
        for i in range(self.historial.count()):
            item = self.historial.item(i)
            item.setHidden(texto.casefold() not in item.text().casefold())

    def menu_conversacion(self, posicion):
        item = self.historial.itemAt(posicion)
        if item is None or self._generacion_activa is not None:
            return
        self.menu_item(item)

    def _abrir_item_historial(self, item):
        if self._generacion_activa is None:
            self.historial.setCurrentItem(item)
            self.seleccionar_conversacion(item)

    def menu_item(self, item):
        if self._generacion_activa is not None:
            return
        self.historial.setCurrentItem(item)
        menu = QMenu(self)
        renombrar = menu.addAction('Renombrar')
        eliminar = menu.addAction('Eliminar')
        accion = menu.exec(self.historial.viewport().mapToGlobal(self.historial.visualItemRect(item).bottomRight()))
        if accion == renombrar:
            self.renombrar_conversacion()
        elif accion == eliminar:
            self.eliminar_conversacion()

    def _iniciar_navegacion(self):
        viewport = self.area_mensajes.viewport()
        self.boton_ir_final = QPushButton("↓", viewport)
        self.boton_ir_final.setFixedSize(42, 42)
        self.boton_ir_final.setMask(QRegion(self.boton_ir_final.rect(), QRegion.RegionType.Ellipse))
        self.boton_ir_final.setToolTip("Ir al final de la conversación")
        self.boton_ir_final.setAccessibleName("Ir al final de la conversación")
        self.boton_ir_final.setCursor(Qt.CursorShape.PointingHandCursor)
        self.boton_ir_final.setObjectName('boton_ir_final')
        self.boton_ir_final.clicked.connect(self.ir_al_final)
        self.boton_ir_final.hide()
        viewport.installEventFilter(self)
        barra = self.area_mensajes.verticalScrollBar()
        barra.valueChanged.connect(self._actualizar_boton_final)
        barra.rangeChanged.connect(self._cambio_rango_scroll)
        barra.actionTriggered.connect(self._accion_scroll_usuario)
        barra.sliderMoved.connect(self._slider_movido_usuario)
        self._timer_navegacion = QTimer(self)
        self._timer_navegacion.setSingleShot(True)
        self._timer_navegacion.timeout.connect(self._ejecutar_ajuste_navegacion)
        self._posicionar_boton_final()

    def eventFilter(self, objeto, evento):
        if (hasattr(self, "area_mensajes")
                and objeto is self.area_mensajes.viewport()
                and evento.type() == QEvent.Type.Resize):
            self._posicionar_boton_final()
        return super().eventFilter(objeto, evento)

    def _posicionar_boton_final(self):
        if not hasattr(self, "boton_ir_final"):
            return
        viewport = self.area_mensajes.viewport()
        boton = self.boton_ir_final
        boton.move(max(0, (viewport.width() - boton.width()) // 2),
                   max(0, viewport.height() - boton.height() - 16))
        boton.raise_()

    def _actualizar_boton_final(self, *args):
        barra = self.area_mensajes.verticalScrollBar()
        hay_mensajes = any(
            isinstance(self.layout_mensajes.itemAt(i).widget(), ChatBubble)
            for i in range(self.layout_mensajes.count())
        )
        self.boton_ir_final.setVisible(
            hay_mensajes and barra.maximum() > barra.minimum()
            and barra.maximum() - barra.value() > self.UMBRAL_FINAL
        )

    def _mover_al_final(self):
        barra = self.area_mensajes.verticalScrollBar()
        self._scroll_programatico = True
        try:
            barra.setValue(barra.maximum())
        finally:
            self._scroll_programatico = False
        self._actualizar_boton_final()

    def ir_al_final(self):
        self._version_navegacion += 1
        self._ancla_lectura = None
        self._seguir_final = True
        # Al ocultar un botón enfocado, Qt podría enfocar un mensaje antiguo
        # y desplazar la vista de vuelta a él.
        if self.boton_ir_final.hasFocus():
            self.area_mensajes.setFocus(Qt.FocusReason.OtherFocusReason)
        self._mover_al_final()

    def _accion_scroll_usuario(self, accion):
        if not self._scroll_programatico:
            self._registrar_scroll_usuario(self.area_mensajes.verticalScrollBar().sliderPosition())

    def _slider_movido_usuario(self, posicion):
        if not self._scroll_programatico:
            self._registrar_scroll_usuario(posicion)

    def _registrar_scroll_usuario(self, posicion):
        barra = self.area_mensajes.verticalScrollBar()
        self._version_navegacion += 1
        self._ancla_lectura = None
        self._seguir_final = barra.maximum() - posicion <= self.UMBRAL_FINAL

    def _cambio_rango_scroll(self, minimo, maximo):
        if self._seguir_final:
            self._mover_al_final()
        else:
            self._restaurar_ancla()
        self._actualizar_boton_final()

    def _reiniciar_navegacion(self):
        self._version_navegacion += 1
        self._timer_navegacion.stop()
        self._ajuste_pendiente = None
        self._ancla_lectura = None
        self._seguir_final = True

    def _programar_ajuste_navegacion(self):
        self._ajuste_pendiente = (self._version_navegacion,
                                  self.controller.conversation_id)
        self._timer_navegacion.start(0)

    def _ejecutar_ajuste_navegacion(self):
        pendiente = self._ajuste_pendiente
        self._ajuste_pendiente = None
        if pendiente != (self._version_navegacion, self.controller.conversation_id):
            return
        if self._seguir_final:
            self._mover_al_final()
        else:
            self._restaurar_ancla()

    def _capturar_ancla(self):
        if self._seguir_final:
            return
        valor = self.area_mensajes.verticalScrollBar().value()
        for i in range(self.layout_mensajes.count()):
            widget = self.layout_mensajes.itemAt(i).widget()
            if widget is not None and widget.y() <= valor < widget.y() + widget.height():
                self._ancla_lectura = (widget, valor - widget.y())
                return
        self._ancla_lectura = None

    def _restaurar_ancla(self):
        if self._ancla_lectura is None:
            return
        widget, desplazamiento = self._ancla_lectura
        if not any(self.layout_mensajes.itemAt(i).widget() is widget
                   for i in range(self.layout_mensajes.count())):
            self._ancla_lectura = None
            return
        self._scroll_programatico = True
        try:
            self.area_mensajes.verticalScrollBar().setValue(widget.y() + desplazamiento)
        finally:
            self._scroll_programatico = False

    # ==========================================
    # ENVIAR MENSAJE
    # ==========================================

    def enviar_mensaje(self):

        if self._cerrando:
            return
        if self._generacion_activa is not None:
            return
        if self._document_worker is not None:
            return

        if self.controller.conversation_id is None:

            QMessageBox.information(
                self,
                "Sin conversación activa",
                (
                    "No hay una conversación activa.\n\n"
                    "Pulsa «Nueva conversación» "
                    "o selecciona una conversación del historial."
                )
            )

            return

        prompt = (
            self.entrada
            .text()
            .strip()
        )

        if self._documentos_pendientes.get(self.controller.conversation_id):
            self._enviar_tras_documentos = bool(prompt)
            self.incorporar_adjuntos()
            return

        if not prompt:

            return

        try:
            disponibilidad = getattr(self.controller, 'stop_disponible', None)
            self._stop_habilitado = bool(disponibilidad()) if disponibilidad else False
        except Exception as e:
            self.mostrar_error(str(e))
            return

        generacion_id = uuid4().hex
        conversation_id = self.controller.conversation_id
        trabajo = Trabajo('principal', generacion_id, conversation_id, prompt)
        if not self.coordinador.agregar(trabajo):
            self.mostrar_error('No se pudo programar la solicitud.')
            return
        if self._trabajo_actual is not None:
            self._stop_habilitado = True
            self.statusBar().showMessage('Solicitud en espera.')
        performance.iniciar(generacion_id)
        self._generacion_activa = (generacion_id, conversation_id)
        self._bloquear_controles_generacion()
        self._establecer_estado_generacion('esperando')
        self.ir_al_final()

        # ==========================================
        # LIMPIAR ENTRADA
        # ==========================================

        self.entrada.clear()

        # ==========================================
        # MOSTRAR USUARIO
        # ==========================================

        for indice in range(self.layout_mensajes.count() - 1, -1, -1):
            widget = self.layout_mensajes.itemAt(indice).widget()
            if isinstance(widget, EmptyState):
                self.layout_mensajes.removeWidget(widget)
                widget.deleteLater()

        burbuja_usuario = ChatBubble(
            prompt,
            "user"
        )
        self.burbuja_usuario_actual = burbuja_usuario

        self.layout_mensajes.insertWidget(
            self.layout_mensajes.count() - 1,
            burbuja_usuario
        )

        # ==========================================
        # PREPARAR BURBUJA DE LA IA
        # ==========================================

        self.burbuja_ia = ChatBubble(
            "",
            "assistant"
        )
        self.burbuja_ia.indicador_generacion.establecer(
            'pendiente' if self._trabajo_actual is not None else 'generando')

        self._texto_respuesta = ""
        self._fragmentos_pendientes.clear()

        self.layout_mensajes.insertWidget(
            self.layout_mensajes.count() - 1,
            self.burbuja_ia
        )
        self._programar_ajuste_navegacion()

        # ==========================================
        # DESACTIVAR BOTÓN
        # ==========================================

        self._iniciar_siguiente()

    def _iniciar_siguiente(self):
        if self._cerrando:
            self._completar_cierre_si_seguro()
            return
        trabajo = self.coordinador.siguiente()
        if trabajo is None:
            return
        self._trabajo_actual = trabajo
        if trabajo.tipo != 'principal':
            worker = SecondaryWorker(self.controller, trabajo)
            self._worker_secundario = worker
            worker.finished.connect(self._secundario_finalizado)
            worker.start()
            return
        generacion_id, conversation_id = trabajo.generacion_id, trabajo.conversation_id
        if self._generacion_activa == (generacion_id, conversation_id):
            self.burbuja_ia.indicador_generacion.establecer('generando')
        try:
            disponibilidad = getattr(self.controller, 'stop_disponible', None)
            self._stop_habilitado = bool(disponibilidad()) if disponibilidad else False
            self._establecer_estado_generacion('esperando')
            if self.statusBar().currentMessage() == 'Solicitud en espera.':
                self.statusBar().clearMessage()
            self.controller.iniciar_generacion(generacion_id, conversation_id)
            self.worker = ChatWorker(self.controller, trabajo.datos, generacion_id, conversation_id)
            self.worker.solo_principal = (hasattr(self.controller, '_generar_principal')
                                          and hasattr(self.controller, 'command_service'))
            self.worker.fragmento.connect(self.mostrar_fragmento)
            senal = getattr(self.worker, 'recepcion_completada', None)
            if senal is not None:
                senal.connect(self._recepcion_completada)
            senal = getattr(self.worker, 'principal_persistida', None)
            if senal is not None:
                senal.connect(self._principal_persistida)
            self.worker.finished.connect(self._worker_finalizado)
            self._timer_streaming.start()
            self.worker.start()
        except Exception as e:
            self._timer_streaming.stop()
            self.burbuja_ia.indicador_generacion.establecer(None)
            self.controller.finalizar_generacion(generacion_id, conversation_id)
            self._generacion_activa = None
            self.worker = None
            self.coordinador.terminar(trabajo)
            self._trabajo_actual = None
            self._restaurar_controles_generacion()
            self._establecer_estado_generacion('disponible')
            performance.emitir(generacion_id, "error_inicio")
            self.mostrar_error(str(e))
            self._iniciar_siguiente()

    def _secundario_finalizado(self):
        worker = self.sender()
        if worker is not self._worker_secundario:
            return
        trabajo = worker.trabajo
        performance.marca(trabajo.generacion_id, "fin_worker_" + trabajo.tipo)
        self._worker_secundario = None
        self.coordinador.terminar(trabajo)
        self._trabajo_actual = None
        if (trabajo.tipo == 'resumen' and worker.resultado is not None
                and self._generacion_activa is None
                and self.controller.conversation_id == trabajo.conversation_id
                and self.controller.messages == trabajo.datos):
            self.controller.messages = worker.resultado
        if worker.error:
            self.statusBar().showMessage('No se completó el procesamiento de ' + trabajo.tipo + '.', 10000)
        self._terminar_metrica_secundaria(trabajo)
        worker.deleteLater()
        self._iniciar_siguiente()

    def _terminar_metrica_secundaria(self, trabajo):
        generacion = trabajo.generacion_id
        if generacion in self._metricas_secundarias:
            self._metricas_secundarias[generacion] -= 1
            if self._metricas_secundarias[generacion] <= 0:
                del self._metricas_secundarias[generacion]
                QTimer.singleShot(100, lambda: performance.emitir(generacion, "ok"))

    def _principal_persistida(self, generacion_id, conversation_id):
        identidad = (generacion_id, conversation_id)
        worker = self.worker
        if (self._generacion_activa != identidad or worker is None
                or (worker.generacion_id, worker.conversation_id) != identidad):
            return
        datos = getattr(worker, 'datos_principal', {})
        resultado = getattr(worker, 'resultado', None)
        if resultado is None:
            return
        self._texto_respuesta = resultado.texto
        self._fragmentos_pendientes.clear()
        self.generacion_terminada()
        self.burbuja_ia.establecer_referencias(getattr(self.controller, 'ultimas_referencias', []))
        performance.marca(generacion_id, "finalizacion_visual")
        performance.marca(generacion_id, "puntos_ocultos")
        if datos.get('completa') and not self._cerrando:
            memoria = Trabajo('memoria', generacion_id, conversation_id, datos['prompt'])
            resumen = Trabajo('resumen', generacion_id, conversation_id,
                              [m.copy() for m in self.controller.messages])
            secundarios = [resumen]
            try:
                db = getattr(self.controller.conversation, 'db', None)
                if db is not None and callable(getattr(db, 'connect', None)):
                    captura = capturar_trabajo_memoria(db, generacion_id, conversation_id,
                                                      datos['prompt'], datos['migrada'])
                    if captura is not None:
                        secundarios.insert(0, Trabajo('memoria', generacion_id, conversation_id,
                                                     (memoria, datos['migrada'], captura)))
                    else:
                        self.statusBar().showMessage('Se descartó el trabajo de memoria sin contexto vigente.', 10000)
                else:
                    secundarios.insert(0, Trabajo('memoria', generacion_id, conversation_id,
                                                 (memoria, datos['migrada'], None)))
            except Exception:
                self.statusBar().showMessage('No se pudo capturar el trabajo de memoria.', 10000)
            for trabajo in secundarios:
                if not self.coordinador.agregar(trabajo):
                    self.statusBar().showMessage('No se pudo programar el trabajo de ' + trabajo.tipo + '.', 10000)
                else:
                    self._metricas_secundarias[generacion_id] = self._metricas_secundarias.get(generacion_id, 0) + 1
        self.controller.finalizar_generacion(*identidad)
        self._generacion_activa = None
        if not self._cerrando:
            self._restaurar_controles_generacion()
            performance.marca(generacion_id, 'escritura_habilitada')
            self._establecer_estado_generacion('disponible')
            performance.marca(generacion_id, 'envio_disponible')

    # ==========================================
    # STREAMING SUAVE
    # ==========================================

    def mostrar_fragmento(self, generacion_id, conversation_id, texto):
        """Recibe fragmentos sin redibujar la interfaz."""

        if self._generacion_activa != (generacion_id, conversation_id):
            return

        if self._estado_generacion == 'esperando' and texto.strip():
            self.burbuja_ia.indicador_generacion.establecer(None)
            self._establecer_estado_generacion('recibiendo')

        self._fragmentos_pendientes.append(texto)
        self._texto_respuesta += texto
        self.burbuja_ia.content = self._texto_respuesta

    def actualizar_streaming(self):
        """Muestra los fragmentos acumulados en un solo lote."""

        if not self._fragmentos_pendientes:
            return

        texto = "".join(
            self._fragmentos_pendientes
        )

        self._fragmentos_pendientes.clear()

        if not texto:
            return

        self.burbuja_ia.mensaje.agregar_texto_streaming(
            texto
        )

        if self._seguir_final:
            self._mover_al_final()
    # ==========================================
    # GENERACIÓN TERMINADA
    # ==========================================

    def generacion_terminada(self):

        self._timer_streaming.stop()
        self.burbuja_ia.indicador_generacion.establecer(None)

        # Mostrar cualquier fragmento pendiente.
        self.actualizar_streaming()

        # Aplicar el formato Markdown definitivo una sola vez.
        self._capturar_ancla()
        generacion_id = self._generacion_activa[0]
        self.burbuja_ia.mensaje._perf_generacion = generacion_id
        with performance.medir(generacion_id, "render_final_ms"):
            self.burbuja_ia.actualizar_contenido(
                self._texto_respuesta
            )

        self.cargar_conversaciones()

        self.seleccionar_conversacion_activa()

        if self.memory_window is not None:
            self.memory_window.cargar_memorias()

        self.entrada.setFocus()

        self._programar_ajuste_navegacion()
    # ==========================================
    # ERROR
    # ==========================================

    def mostrar_error(
        self,
        mensaje
    ):

        burbuja_error = ChatBubble(
            f"⚠️ Error: {mensaje}",
            "assistant"
        )

        self.layout_mensajes.insertWidget(
            self.layout_mensajes.count() - 1,
            burbuja_error
        )

        self.entrada.setFocus()

    def _bloquear_controles_generacion(self):
        controles = (self.boton_enviar, self.entrada, self.boton_nueva,
                     self.historial, self.boton_eliminar, self.boton_archivo)
        self._estado_controles_generacion = [(c, c.isEnabled()) for c in controles]
        for control in controles:
            control.setEnabled(False)

    def _restaurar_controles_generacion(self):
        for control, habilitado in self._estado_controles_generacion or []:
            control.setEnabled(habilitado)
        self._estado_controles_generacion = None

    def _establecer_estado_generacion(self, estado):
        self._estado_generacion = estado
        boton = self.boton_enviar
        if estado == 'disponible':
            boton.setText('')
            boton.setIcon(icon_for('send', self.tema))
            boton.setToolTip('Enviar mensaje')
            boton.setAccessibleName('Enviar mensaje')
        else:
            boton.setIcon(QIcon())
            boton.setText('…' if estado in ('deteniendo', 'finalizando') else '■')
            etiquetas = {'esperando': 'Detener generación', 'recibiendo': 'Detener generación',
                         'deteniendo': 'Deteniendo generación…', 'finalizando': 'Finalizando respuesta…'}
            texto = etiquetas.get(estado, 'Finalizando respuesta…')
            if not self._stop_habilitado and estado in ('esperando', 'recibiendo'):
                texto = 'Detener no está disponible sin migrar la base de datos.'
            boton.setToolTip(texto)
            boton.setAccessibleName(texto)
            boton.setEnabled(self._stop_habilitado and estado in ('esperando', 'recibiendo'))

    def _accion_enviar_stop(self):
        if self._generacion_activa is None:
            self.enviar_mensaje()
            return
        if self._estado_generacion not in ('esperando', 'recibiendo') or not self._stop_habilitado:
            return
        pendiente = self.coordinador.cancelar_pendiente(*self._generacion_activa)
        if pendiente is not None:
            self.burbuja_ia.indicador_generacion.establecer(None)
            self._timer_streaming.stop()
            self.layout_mensajes.removeWidget(self.burbuja_ia)
            self.burbuja_ia.deleteLater()
            self.burbuja_usuario_actual.establecer_estado_generacion('cancelada', None)
            self._generacion_activa = None
            self._restaurar_controles_generacion()
            self._establecer_estado_generacion('disponible')
            performance.emitir(pendiente.generacion_id, 'cancelada_en_espera')
            self.statusBar().showMessage('Solicitud en espera cancelada.', 5000)
            return
        worker = self.worker
        if worker is None:
            return
        try:
            aceptada = worker.solicitar_cancelacion(*self._generacion_activa)
        except Exception as exc:
            self._establecer_estado_generacion('finalizando')
            self.mostrar_error(str(exc))
            return
        self.burbuja_ia.indicador_generacion.establecer('deteniendo' if aceptada else None)
        self._establecer_estado_generacion('deteniendo' if aceptada else 'finalizando')

    def _recepcion_completada(self, generacion_id, conversation_id):
        if self._generacion_activa != (generacion_id, conversation_id):
            return
        self.burbuja_ia.indicador_generacion.establecer(None)
        self._establecer_estado_generacion('finalizando')

    def _worker_finalizado(self):
        worker = self.sender()
        if worker is None:
            return
        identidad = (worker.generacion_id, worker.conversation_id)
        performance.marca(identidad[0], "fin_worker")
        if worker is not self.worker:
            return
        if identidad != self._generacion_activa:
            self.worker = None
            if self._trabajo_actual is not None:
                self.coordinador.terminar(self._trabajo_actual)
                self._trabajo_actual = None
            resultado = getattr(worker, 'resultado', None)
            estado = 'ok' if resultado is not None and resultado.estado == 'completa' else 'error'
            if resultado is not None:
                performance.valor(identidad[0], 'estado_principal', resultado.estado)
            if identidad[0] not in self._metricas_secundarias:
                QTimer.singleShot(100, lambda: performance.emitir(identidad[0], estado))
            worker.deleteLater()
            self._iniciar_siguiente()
            return
        resultado = getattr(worker, "resultado", None)
        if resultado is not None and (resultado.generacion_id, resultado.conversation_id) == identidad:
            # El worker conserva incluso fragmentos aún pendientes en la cola Qt.
            self._texto_respuesta = resultado.texto
            self._fragmentos_pendientes.clear()
        elif resultado is not None:
            resultado = None
        try:
            self.burbuja_ia.indicador_generacion.establecer(None)
            if resultado is not None and resultado.estado in ('cancelada', 'error'):
                self._timer_streaming.stop()
                self._capturar_ancla()
                estado_indicador = ('error_guardado' if not resultado.categoria_error and worker.error_mensaje and
                                    worker.error_mensaje.startswith('No se pudo guardar el resultado:')
                                    else resultado.estado)
                if resultado.texto:
                    self.burbuja_ia.actualizar_contenido(resultado.texto)
                    destino = self.burbuja_ia
                else:
                    self.layout_mensajes.removeWidget(self.burbuja_ia)
                    self.burbuja_ia.deleteLater()
                    destino = self.burbuja_usuario_actual
                destino.establecer_estado_generacion(estado_indicador, resultado.categoria_error)
                avisos = []
                if resultado.estado == 'error' and getattr(worker, 'error_detalle', None):
                    avisos.append(worker.error_detalle)
                if resultado.error_persistencia:
                    avisos.append('No se pudo guardar la respuesta.')
                elif resultado.texto and resultado.persistida and resultado.estado == 'error':
                    avisos.append('La respuesta parcial se conservó.')
                if resultado.incidencia_limpieza:
                    avisos.append('Incidencia durante el cierre de la conexión. No se pudo confirmar el cierre correcto de todos los recursos HTTP.')
                destino.establecer_aviso_generacion('\n'.join(avisos))
                self._programar_ajuste_navegacion()
            elif resultado is not None and resultado.estado == 'completa':
                self.generacion_terminada()
                self.burbuja_ia.establecer_referencias(getattr(self.controller, 'ultimas_referencias', []))
                avisos = []
                if getattr(self.controller, 'documentos_alternativa_lexica', False):
                    avisos.append('No se pudieron utilizar embeddings; se usó búsqueda léxica.')
                if resultado.error_persistencia:
                    avisos.append('No se pudo guardar la respuesta.')
                elif resultado.error_procesamiento:
                    fase = resultado.etapa_procesamiento
                    avisos.append('No se completó el procesamiento de memoria.' if fase == 'memoria' else
                                  'No se completó la generación del resumen.' if fase == 'resumen' else
                                  'No se completó el procesamiento posterior.')
                    if resultado.persistida:
                        avisos.append('La respuesta se guardó correctamente.')
                if resultado.incidencia_limpieza:
                    avisos.append('Incidencia durante el cierre de la conexión. No se pudo confirmar el cierre correcto de todos los recursos HTTP.')
                self.burbuja_ia.establecer_aviso_generacion('\n'.join(avisos))
            elif worker.error_mensaje is None:
                self.generacion_terminada()
            else:
                self._timer_streaming.stop()
                self.actualizar_streaming()
                self._capturar_ancla()
                self.burbuja_ia.mensaje._perf_generacion = identidad[0]
                with performance.medir(identidad[0], "render_final_ms"):
                    self.burbuja_ia.actualizar_contenido(self._texto_respuesta)
                self.mostrar_error(worker.error_mensaje)
                self._programar_ajuste_navegacion()
        finally:
            self._timer_streaming.stop()
            self.controller.finalizar_generacion(*identidad)
            self._generacion_activa = None
            self.worker = None
            if self._trabajo_actual is not None:
                self.coordinador.terminar(self._trabajo_actual)
                self._trabajo_actual = None
            if not self._cerrando:
                self._restaurar_controles_generacion()
                self._establecer_estado_generacion('disponible')
            estado = ("cancelada" if resultado is not None and resultado.estado == "cancelada"
                      else "ok" if worker.error_mensaje is None else "error")
            if resultado is not None:
                performance.valor(identidad[0], 'estado_principal', resultado.estado)
            QTimer.singleShot(100, lambda: performance.emitir(identidad[0], estado))
            worker.deleteLater()
            self._iniciar_siguiente()

    def _completar_cierre_si_seguro(self):
        if (self._cerrando and self._trabajo_actual is None
                and self.worker is None and self._worker_secundario is None
                and not self._consultas_modelos):
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if (self._trabajo_actual is not None or self.worker is not None or self._worker_secundario is not None
                or self._consultas_modelos):
            event.ignore()
            if not self._cerrando:
                self._cerrando = True
                if self._document_worker is not None:
                    self._document_worker.cancelado.set()
                if self._generacion_activa is not None and hasattr(self, 'burbuja_ia'):
                    self.burbuja_ia.indicador_generacion.establecer(None)
                descartados, activa = self.coordinador.cerrar()
                for trabajo in descartados:
                    if trabajo.tipo == 'principal':
                        performance.emitir(trabajo.generacion_id, 'descartada')
                        if self._generacion_activa == (trabajo.generacion_id, trabajo.conversation_id):
                            self._generacion_activa = None
                    else:
                        self._terminar_metrica_secundaria(trabajo)
                self.setWindowTitle('Local AI — cerrando…')
                self.statusBar().showMessage(
                    f'Cierre en progreso. Trabajos pendientes descartados: {len(descartados)}.')
                self.entrada.setEnabled(False)
                self.boton_enviar.setEnabled(False)
                self.boton_nueva.setEnabled(False)
                self.historial.setEnabled(False)
                self.boton_eliminar.setEnabled(False)
                self.boton_archivo.setEnabled(False)
                if activa is not None and activa.tipo == 'principal' and self.worker is not None:
                    cancelar = getattr(self.worker, 'solicitar_cancelacion', None)
                    if cancelar is not None:
                        cancelar(activa.generacion_id, activa.conversation_id)
                elif self._worker_secundario is not None:
                    self._worker_secundario.solicitar_cancelacion()
            return
        super().closeEvent(event)
        if event.isAccepted():
            local_ai = getattr(self.controller, 'local_ai', None)
            db = getattr(local_ai, 'db', None)
            cerrar_db = getattr(db, 'close', None)
            if callable(cerrar_db):
                cerrar_db()
            if hasattr(self.controller, '_permiso_instancia'):
                self.controller._permiso_instancia = None

    # ==========================================
    # NUEVA CONVERSACIÓN
    # ==========================================

    def nueva_conversacion(self):

        if self._generacion_activa is not None or self._document_worker is not None:
            return

        self.controller.limpiar_documento()

        try:

            conversation_id = (
                self.controller.nueva_conversacion()
            )
            self._mostrar_adjuntos()
            self._reiniciar_navegacion()

            # ==========================================
            # LIMPIAR CHAT
            # ==========================================

            while self.layout_mensajes.count() > 1:

                elemento = (
                    self.layout_mensajes.takeAt(0)
                )

                widget = elemento.widget()

                if widget is not None:

                    widget.deleteLater()

            empty_state = EmptyState()

            self.layout_mensajes.insertWidget(
                self.layout_mensajes.count() - 1,
                empty_state
            )

            self.entrada.clear()

            self.entrada.setFocus()

            self.cargar_conversaciones()

            # Seleccionar visualmente la conversación activa
            for i in range(self.historial.count()):

                elemento = self.historial.item(i)

                if elemento.data(Qt.UserRole) == conversation_id:

                    self.historial.setCurrentRow(i)
                    self.titulo_chat.setText(elemento.toolTip() or elemento.text())

                    break

        except Exception as e:

            self.mostrar_error(
                str(e)
            )

    # ==========================================
    # ABRIR MEMORIAS
    # ==========================================

    def abrir_memorias(self):

        if self.memory_window is None:

            self.memory_window = MemoryWindow(
                self.controller
            )

        self.memory_window.show()

        self.memory_window.raise_()

        self.memory_window.activateWindow()

    # ==========================================
    # CARGAR CONVERSACIONES
    # ==========================================
    def seleccionar_conversacion_activa(self):

        conversation_id = self.controller.conversation_id

        if conversation_id is None:
            return

        for i in range(self.historial.count()):

            elemento = self.historial.item(i)

            if elemento.data(Qt.UserRole) == conversation_id:

                self.historial.setCurrentRow(i)
                self.titulo_chat.setText(elemento.toolTip() or elemento.text())

                break


    def cargar_conversaciones(self):

        try:

            conversaciones = (
                self.controller.listar_conversaciones()
            )

            self.historial.clear()

            for conversacion in conversaciones:

                conversation_id = conversacion[0]
                titulo = conversacion[1]

                self.historial.addItem(
                    f"💬  {titulo}"
                )

                elemento = (
                    self.historial.item(
                        self.historial.count() - 1
                    )
                )

                elemento.setData(
                    Qt.UserRole,
                    conversation_id
                )
                elemento.setToolTip(titulo)
                fila = QWidget()
                fila.setStyleSheet('background: transparent;')
                fila_layout = QHBoxLayout(fila)
                fila_layout.setContentsMargins(8, 0, 4, 0)
                etiqueta = QPushButton(titulo)
                etiqueta.setObjectName('titulo_conversacion')
                etiqueta.clicked.connect(lambda checked=False, item=elemento: self._abrir_item_historial(item))
                fila_layout.addWidget(etiqueta, 1)
                menu_boton = QPushButton()
                menu_boton.setProperty('local_ai_icon', 'more')
                menu_boton.setIcon(icon_for('more', self.tema))
                menu_boton.setObjectName('menu_conversacion')
                menu_boton.setFixedSize(30, 30)
                menu_boton.setToolTip('Opciones de conversación')
                menu_boton.setAccessibleName('Opciones de ' + titulo)
                menu_boton.clicked.connect(lambda checked=False, item=elemento: self.menu_item(item))
                fila_layout.addWidget(menu_boton)
                elemento.setSizeHint(fila.sizeHint())
                self.historial.setItemWidget(elemento, fila)
            self.filtrar_conversaciones(self.buscador.text())

        except Exception as e:

            self.mostrar_error(
                str(e)
            )

    # ==========================================
    # SELECCIONAR CONVERSACIÓN
    # ==========================================

    def seleccionar_conversacion(
        self,
        item
    ):

        if self._generacion_activa is not None or self._document_worker is not None:
            return

        try:

            conversation_id = item.data(
                Qt.UserRole
            )

            resultado = (
                self.controller.abrir_conversacion(
                    conversation_id
                )
            )

            if resultado is None:

                return

            self._mostrar_adjuntos()

            self._reiniciar_navegacion()
            self.titulo_chat.setText(item.toolTip() or item.text())

            # ==========================================
            # LIMPIAR MENSAJES
            # ==========================================

            while self.layout_mensajes.count():

                elemento = self.layout_mensajes.takeAt(0)

                widget = elemento.widget()

                if widget is not None:
                    widget.deleteLater()

            # Restaurar el espacio flexible al final.
            self.layout_mensajes.addStretch()

            # ==========================================
            # CARGAR MENSAJES Y PDF EN ORDEN CRONOLÓGICO
            # ==========================================

            db = self.controller.local_ai.db

            # Recuperar todos los mensajes con sus IDs,
            # únicamente para reconstruir la interfaz.
            with db.connect() as connection:

                mensajes_db = connection.execute("""
                    SELECT id, role, content
                    FROM messages
                    WHERE conversation_id = ?
                    ORDER BY id ASC
                """, (conversation_id,)).fetchall()

            archivos = db.get_conversation_files(
                conversation_id
            )
            consultar_estados = getattr(self.controller, 'estados_generaciones', None)
            estados = consultar_estados(conversation_id) if consultar_estados else {}
            from backend.document_references import leer_referencias
            from backend.database import Database
            referencias_por_mensaje = leer_referencias(db, conversation_id) if isinstance(db, Database) else {}

            # Agrupar los PDF por el ID del último mensaje
            # existente cuando se adjuntaron.
            archivos_por_mensaje = {}
            archivos_sin_referencia = []

            for archivo in archivos:

                archivo_id = archivo[0]
                nombre_archivo = archivo[2]
                caracteres = archivo[4]
                after_message_id = archivo[6]

                datos_archivo = (
                    nombre_archivo,
                    caracteres
                )

                if after_message_id is None:

                    # Compatibilidad con PDF antiguos.
                    archivos_sin_referencia.append(
                        datos_archivo
                    )

                else:

                    archivos_por_mensaje.setdefault(
                        after_message_id,
                        []
                    ).append(datos_archivo)

            def agregar_burbuja_pdf(
                nombre_archivo,
                caracteres
            ):

                burbuja_archivo = DocumentoIncorporado(nombre_archivo)

                self.layout_mensajes.insertWidget(
                    self.layout_mensajes.count() - 1,
                    burbuja_archivo
                )

            # Recorrer los mensajes en el orden original.
            for mensaje in mensajes_db:

                mensaje_id = mensaje[0]
                role = mensaje[1]
                content = mensaje[2]

                if role in ("user", "assistant"):

                    burbuja = ChatBubble(
                        content,
                        role
                    )
                    if role == 'assistant' and mensaje_id in referencias_por_mensaje:
                        burbuja.establecer_referencias(referencias_por_mensaje[mensaje_id])
                    if mensaje_id in estados:
                        detalle = estados[mensaje_id]
                        if isinstance(detalle, tuple):
                            burbuja.establecer_estado_generacion(*detalle)
                        else:
                            burbuja.establecer_estado_generacion(detalle)

                    self.layout_mensajes.insertWidget(
                        self.layout_mensajes.count() - 1,
                        burbuja
                    )

                # Mostrar los archivos adjuntados después
                # de este mensaje.
                for nombre_archivo, caracteres in (
                    archivos_por_mensaje.get(
                        mensaje_id,
                        []
                    )
                ):

                    agregar_burbuja_pdf(
                        nombre_archivo,
                        caracteres
                    )

            # Los archivos anteriores a esta mejora no
            # tienen referencia de mensaje.
            for nombre_archivo, caracteres in (
                archivos_sin_referencia
            ):

                agregar_burbuja_pdf(
                    nombre_archivo,
                    caracteres
                )

            self.entrada.clear()
            self.entrada.setFocus()

            # ==========================================
            # IR AL FINAL
            # ==========================================

            self._programar_ajuste_navegacion()

        except Exception as e:

            self.mostrar_error(
                str(e)
            )

    # ==========================================
    # ELIMINAR CONVERSACIÓN
    # ==========================================

    def eliminar_conversacion(self):

        if self._generacion_activa is not None or self._document_worker is not None:
            return

        item = self.historial.currentItem()

        if item is None:

            dialogo = ConfirmDialog(
                "Conversación",
                "Selecciona una conversación primero.",
                texto_confirmar="Entendido"
            )

            dialogo.exec()

            return

        conversation_id = item.data(
            Qt.UserRole
        )

        # ==========================================
        # OBTENER TÍTULO DE LA CONVERSACIÓN
        # ==========================================

        titulo = item.text()

        if "  " in titulo:

            titulo = titulo.split(
                "  ",
                1
            )[1]

        # ==========================================
        # CONFIRMAR ELIMINACIÓN
        # ==========================================

        dialogo = ConfirmDialog(
            "Eliminar conversación",
            "¿Quieres eliminar esta conversación?",
            f"«{titulo}»\n\nEsta acción no se puede deshacer.",
            texto_confirmar="Eliminar",
            texto_cancelar="Cancelar",
            peligro=True
        )

        if dialogo.exec() != QDialog.DialogCode.Accepted:
            return

        try:

            eliminado = (
                self.controller.eliminar_conversacion(
                    conversation_id
                )
            )

            if eliminado:
                descartados = self.coordinador.descartar_conversacion(conversation_id)
                for trabajo in descartados:
                    if trabajo.tipo != 'principal':
                        self._terminar_metrica_secundaria(trabajo)
                if descartados:
                    self.statusBar().showMessage(
                        f'Se descartaron {len(descartados)} trabajos pendientes de la conversación eliminada.', 10000)

            if not eliminado:

                QMessageBox.warning(
                    self,
                    "Eliminar conversación",
                    "No se pudo encontrar la conversación."
                )

                return

            self._documentos_pendientes.pop(conversation_id, None)

            # ==========================================
            # SI ERA LA CONVERSACIÓN ACTUAL
            # ==========================================

            if (
                self.controller.conversation_id
                == conversation_id
            ):

                self.controller.conversation_id = None
                self._mostrar_adjuntos()
                self._reiniciar_navegacion()

                self.controller.messages = [
                    self.controller.system_message.copy()
                ]

                while self.layout_mensajes.count() > 1:

                    elemento = (
                        self.layout_mensajes.takeAt(0)
                    )

                    widget = elemento.widget()

                    if widget is not None:

                        widget.deleteLater()

                empty_state = EmptyState()

                self.layout_mensajes.insertWidget(
                    self.layout_mensajes.count() - 1,
                    empty_state
                )

            self.cargar_conversaciones()

        except Exception as e:

            self.mostrar_error(
                str(e)
            )
    # ==========================================
    # RENOMBRAR CONVERSACIÓN
    # ==========================================

    def renombrar_conversacion(self):

        item = self.historial.currentItem()

        if item is None:

            dialogo = ConfirmDialog(
                "Conversación",
                "Selecciona una conversación primero.",
                texto_confirmar="Entendido"
            )

            dialogo.exec()

            return

        conversation_id = item.data(
            Qt.UserRole
        )

        conversacion = None

        for i in range(
            self.historial.count()
        ):

            elemento = self.historial.item(i)

            if (
                elemento.data(Qt.UserRole)
                == conversation_id
            ):

                texto = elemento.text()

                if "  " in texto:

                    titulo_actual = texto.split(
                        "  ",
                        1
                    )[1]

                else:

                    titulo_actual = texto

                break

        else:

            QMessageBox.warning(
                self,
                "Renombrar conversación",
                "No se pudo encontrar la conversación."
            )

            return

        dialogo = RenameDialog(
            titulo_actual
        )

        if dialogo.exec() != QDialog.DialogCode.Accepted:
            return

        nuevo_titulo = dialogo.nombre

        try:

            actualizado = (
                self.controller.renombrar_conversacion(
                    conversation_id,
                    nuevo_titulo
                )
            )

            if actualizado is False:

                QMessageBox.warning(
                    self,
                    "Renombrar conversación",
                    "No se pudo cambiar el nombre."
                )

                return

            item.setText(f"💬  {nuevo_titulo}")
            item.setToolTip(nuevo_titulo)
            fila = self.historial.itemWidget(item)
            if fila is not None:
                fila.findChild(QPushButton, 'titulo_conversacion').setText(nuevo_titulo)
            if conversation_id == self.controller.conversation_id:
                self.titulo_chat.setText(nuevo_titulo)

        except Exception as e:

            self.mostrar_error(
                str(e)
            )

    # ==========================================
    # ADJUNTAR ARCHIVO
    # ==========================================

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(url.isLocalFile() and url.toLocalFile().lower().endswith('.pdf') for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if self._generacion_activa is None and self._document_worker is None:
            self.agregar_adjuntos([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
            event.acceptProposedAction()

    def adjuntar_archivo(self):
        if self._generacion_activa is not None or self._document_worker is not None:
            return
        rutas, _ = QFileDialog.getOpenFileNames(self, 'Seleccionar PDF', '', 'Archivos PDF (*.pdf)')
        self.agregar_adjuntos(rutas)

    def agregar_adjuntos(self, rutas):
        cid = self.controller.conversation_id
        if cid is None or self._cerrando or self._document_worker is not None or self._generacion_activa is not None:
            return
        pendientes = self._documentos_pendientes.setdefault(cid, [])
        limites = getattr(getattr(self.controller, 'document_service', None), 'limites', {'max_documentos': 10, 'max_mb': 50})
        errores = []
        for ruta in rutas:
            ruta = os.path.realpath(ruta)
            if ruta in pendientes:
                errores.append(f'{os.path.basename(ruta)} ya está pendiente.')
            elif len(pendientes) >= limites['max_documentos']:
                errores.append(f"Se permiten hasta {limites['max_documentos']} documentos por envío.")
                break
            elif not ruta.lower().endswith('.pdf') or not os.path.isfile(ruta):
                errores.append(f'{os.path.basename(ruta)} no es un PDF válido.')
            elif os.path.getsize(ruta) > limites['max_mb'] * 1024 * 1024:
                errores.append(f"{os.path.basename(ruta)} supera {limites['max_mb']} MB.")
            else:
                pendientes.append(ruta)
        self._mostrar_adjuntos()
        if errores:
            self.statusBar().showMessage(' '.join(errores), 8000)

    def _mostrar_adjuntos(self):
        while self.lista_adjuntos.count():
            item = self.lista_adjuntos.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        cid = self.controller.conversation_id
        pendientes = self._documentos_pendientes.get(cid, [])
        for ruta in pendientes:
            tarjeta = QWidget()
            tarjeta.setObjectName('tarjeta_pdf')
            fila = QHBoxLayout(tarjeta)
            fila.setContentsMargins(8, 2, 8, 2)
            try:
                tamano = os.path.getsize(ruta)
            except OSError:
                tamano = 0
            estado = 'Preparando' if self._document_worker is not None else 'Pendiente'
            etiqueta = QLabel(f'📄  {os.path.basename(ruta)} · {tamano / 1024:.1f} KB · {estado}')
            etiqueta.setTextFormat(Qt.TextFormat.PlainText)
            etiqueta.setToolTip(ruta)
            fila.addWidget(etiqueta, 1)
            quitar = QPushButton('×')
            quitar.setAccessibleName('Quitar ' + os.path.basename(ruta))
            quitar.setEnabled(self._document_worker is None)
            quitar.clicked.connect(lambda _checked=False, r=ruta, c=cid: self._quitar_adjunto(c, r))
            fila.addWidget(quitar)
            self.lista_adjuntos.addWidget(tarjeta)
        if pendientes:
            incorporar = QPushButton('Incorporar documentos' if self._document_worker is None else 'Cancelar preparación')
            if self._document_worker is None:
                incorporar.clicked.connect(self.incorporar_adjuntos)
            else:
                incorporar.clicked.connect(self._cancelar_adjuntos)
            self.lista_adjuntos.addWidget(incorporar)
        self.panel_adjuntos.setVisible(bool(pendientes))

    def _quitar_adjunto(self, cid, ruta):
        pendientes = self._documentos_pendientes.get(cid, [])
        if ruta in pendientes:
            pendientes.remove(ruta)
        self._mostrar_adjuntos()

    def _cancelar_adjuntos(self):
        if self._document_worker is not None:
            self._enviar_tras_documentos = False
            self._document_worker.cancelado.set()
            self.statusBar().showMessage('Cancelando preparación…')

    def incorporar_adjuntos(self):
        cid = self.controller.conversation_id
        rutas = list(self._documentos_pendientes.get(cid, []))
        if not rutas or self._document_worker is not None or self._cerrando:
            return
        limites = getattr(getattr(self.controller, 'document_service', None), 'limites', {'max_documentos': 10})
        if len(rutas) > limites['max_documentos']:
            self._enviar_tras_documentos = False
            self.statusBar().showMessage(f"Se permiten hasta {limites['max_documentos']} documentos por envío.", 8000)
            return
        if self.coordinador.ocupado():
            self.statusBar().showMessage('Espera a que termine el trabajo actual.', 5000)
            self._enviar_tras_documentos = False
            return
        worker = DocumentWorker(self.controller, cid, rutas)
        self._document_worker = worker
        self._consultas_modelos.add(worker)
        self.entrada.setEnabled(False)
        self.boton_archivo.setEnabled(False)
        self.boton_enviar.setEnabled(False)
        worker.incorporado.connect(self._documento_incorporado)
        worker.fallo.connect(self._documento_fallo)
        worker.finished.connect(self._documentos_finalizados)
        self.statusBar().showMessage('Preparando documentos…')
        self._mostrar_adjuntos()
        worker.start()

    def _documento_incorporado(self, ruta, documento):
        worker = self.sender()
        pendientes = self._documentos_pendientes.get(worker.conversation_id, [])
        if ruta in pendientes:
            pendientes.remove(ruta)
        if worker.conversation_id == self.controller.conversation_id and not self._cerrando:
            burbuja = DocumentoIncorporado(documento['nombre'])
            self.layout_mensajes.insertWidget(self.layout_mensajes.count() - 1, burbuja)
        self._mostrar_adjuntos()

    def _documento_fallo(self, ruta, error):
        self._enviar_tras_documentos = False
        self.statusBar().showMessage(f'{os.path.basename(ruta)}: {error}', 10000)

    def _documentos_finalizados(self):
        worker = self.sender()
        self._consultas_modelos.discard(worker)
        if worker is self._document_worker:
            self._document_worker = None
        if not self._cerrando:
            self.entrada.setEnabled(True)
            self.boton_archivo.setEnabled(True)
            self.boton_enviar.setEnabled(True)
            if self.statusBar().currentMessage() in ('Preparando documentos…', 'Cancelando preparación…'):
                self.statusBar().clearMessage()
        self._mostrar_adjuntos()
        enviar = self._enviar_tras_documentos and not self._cerrando and not self._documentos_pendientes.get(worker.conversation_id)
        self._enviar_tras_documentos = False
        worker.deleteLater()
        self._completar_cierre_si_seguro()
        if enviar:
            self.enviar_mensaje()
# INICIAR GUI
# ==========================================

def iniciar_gui():

    app = QApplication([])

    from backend.database_lock import DatabaseLockedError
    from backend.generation_store import GenerationSchemaError
    try:
        ventana = MainWindow()
    except (DatabaseLockedError, GenerationSchemaError) as exc:
        QMessageBox.critical(None, 'Local AI', str(exc))
        return 1

    ventana.show()
    try:
        return app.exec()
    finally:
        ventana.controller.local_ai.db.close()
        ventana.controller._permiso_instancia = None


# ==========================================
# EJECUTAR
# ==========================================

if __name__ == "__main__":

    import sys
    sys.exit(iniciar_gui())
