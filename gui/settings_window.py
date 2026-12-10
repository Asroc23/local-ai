"""Diálogo de preferencias con consultas de modelos independientes de la GUI."""
import asyncio
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QTabWidget,
    QWidget, QFormLayout, QLineEdit, QComboBox, QPushButton, QLabel, QDialogButtonBox)
from backend.lmstudio import LMStudioClient
from gui.config_service import validar


class ModelQuery(QThread):
    resultado = Signal(int, object, object)

    def __init__(self, token, conexion, parent=None):
        super().__init__(parent)
        self.token, self.conexion = token, conexion

    def run(self):
        try:
            cliente = LMStudioClient()
            cliente.base_url = self.conexion.url
            datos = asyncio.run(cliente.get_models())
            if not isinstance(datos, dict) or not isinstance(datos.get('data'), list):
                raise ValueError('La respuesta de modelos no tiene el formato esperado.')
            modelos = []
            for entrada in datos['data']:
                if not isinstance(entrada, dict) or not isinstance(entrada.get('id'), str) or not entrada['id'].strip():
                    raise ValueError('La respuesta contiene un identificador de modelo inválido.')
                ident = entrada['id']
                # Solo el campo explícito indica la capacidad; el nombre no basta.
                tipo = entrada.get('type')
                modelos.append((ident, tipo == 'embedding'))
            self.resultado.emit(self.token, modelos, None)
        except Exception as exc:
            self.resultado.emit(self.token, None, f'{type(exc).__name__}: {exc}')


class SettingsWindow(QDialog):
    def __init__(self, ventana):
        super().__init__(ventana)
        self.ventana = ventana
        self.service = ventana.config_service
        self.config_inicial = self.service.cargar()
        self.token = 0
        self.setWindowTitle('Configuración — Local AI')
        self.resize(560, 430)
        layout = QVBoxLayout(self)
        titulo = QLabel('Configuración')
        titulo.setStyleSheet('font-size: 20px; font-weight: 600;')
        layout.addWidget(titulo)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        conexion = QWidget()
        form = QFormLayout(conexion)
        self.host = QLineEdit(self.config_inicial.host)
        self.puerto = QLineEdit(str(self.config_inicial.puerto))
        self.url = QLabel()
        self.url.setWordWrap(True)
        form.addRow('Servidor', self.host)
        form.addRow('Puerto', self.puerto)
        form.addRow('URL efectiva', self.url)
        self.probar = QPushButton('Probar conexión')
        form.addRow(self.probar)
        self.estado = QLabel('Sin comprobar')
        self.estado.setWordWrap(True)
        form.addRow('Estado', self.estado)
        self.tabs.addTab(conexion, 'Conexión')
        modelos = QWidget()
        mform = QFormLayout(modelos)
        self.modelo = QComboBox()
        self.modelo.setEditable(True)
        self.modelo.addItem(self.config_inicial.modelo)
        self.actualizar = QPushButton('Actualizar modelos')
        self.tipo_modelo = QLabel('Capacidades no indicadas por el servidor')
        self.tipo_modelo.setWordWrap(True)
        mform.addRow('Modelo', self.modelo)
        mform.addRow('Tipo', self.tipo_modelo)
        mform.addRow(self.actualizar)
        self.modelo.currentIndexChanged.connect(self.actualizar_tipo)
        self.modelo.editTextChanged.connect(self.actualizar_tipo)
        nota = QLabel('Se muestran los identificadores exactos devueltos por el servidor.')
        nota.setWordWrap(True)
        mform.addRow(nota)
        self.tabs.addTab(modelos, 'Modelo')
        apariencia = QWidget()
        aform = QFormLayout(apariencia)
        self.tema = QComboBox()
        self.tema.addItem('Claro', 'claro')
        self.tema.addItem('Oscuro', 'oscuro')
        self.tema.setCurrentIndex(1 if ventana.tema == 'oscuro' else 0)
        aform.addRow('Tema', self.tema)
        self.tabs.addTab(apariencia, 'Apariencia')
        acerca = QWidget()
        about = QVBoxLayout(acerca)
        about.addWidget(QLabel('Local AI'))
        about.addWidget(QLabel('Asistente local · interfaz PySide6'))
        about.addStretch()
        self.tabs.addTab(acerca, 'Acerca de')
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        botones = QDialogButtonBox()
        self.reset = botones.addButton('Restablecer', QDialogButtonBox.ButtonRole.ResetRole)
        self.cancelar = botones.addButton('Cancelar', QDialogButtonBox.ButtonRole.RejectRole)
        self.guardar = botones.addButton('Guardar', QDialogButtonBox.ButtonRole.AcceptRole)
        layout.addWidget(botones)
        self.cancelar.clicked.connect(self.reject)
        self.guardar.clicked.connect(self.aplicar)
        self.reset.clicked.connect(self.restablecer)
        self.probar.clicked.connect(self.consultar)
        self.actualizar.clicked.connect(self.consultar)
        self.host.textChanged.connect(self.cambio_servidor)
        self.puerto.textChanged.connect(self.cambio_servidor)
        self.actualizar_url()

    def valores(self):
        return validar(self.host.text(), self.puerto.text(), self.modelo.currentText())

    def actualizar_url(self):
        try:
            self.url.setText(self.valores().url)
        except ValueError:
            self.url.setText('Servidor o puerto inválido')

    def cambio_servidor(self):
        self.token += 1
        self.estado.setText('Sin comprobar')
        self.actualizar_url()

    def consultar(self):
        try:
            cfg = self.valores()
        except ValueError as exc:
            self.estado.setText(str(exc))
            return
        self.token += 1
        token = self.token
        self.estado.setText('Consultando modelos…')
        worker = ModelQuery(token, cfg, self.ventana)
        self.ventana._consultas_modelos.add(worker)
        worker.resultado.connect(self.recibir)
        def terminado():
            self.ventana._consultas_modelos.discard(worker)
            self.ventana._completar_cierre_si_seguro()
        worker.finished.connect(terminado)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def recibir(self, token, modelos, error):
        if token != self.token or not self.isVisible():
            return
        if error:
            self.estado.setText('Error de conexión: ' + error)
            return
        anterior = self.modelo.currentText()
        self.modelo.blockSignals(True)
        self.modelo.clear()
        for identificador, embedding in modelos:
            self.modelo.addItem(identificador, {'embedding': embedding})
            if embedding:
                from PySide6.QtCore import Qt
                self.modelo.setItemData(self.modelo.count() - 1, 'Modelo de embeddings', Qt.ItemDataRole.ToolTipRole)
        self.modelo.setEditText(anterior)
        self.modelo.blockSignals(False)
        self.actualizar_tipo()
        self.estado.setText(f'Conectado · {len(modelos)} modelos disponibles')

    def actualizar_tipo(self, *_):
        indice = self.modelo.findText(self.modelo.currentText())
        datos = self.modelo.itemData(indice) if indice >= 0 else None
        self.tipo_modelo.setText('Embeddings (indicado por el servidor)' if isinstance(datos, dict) and datos.get('embedding')
                                 else 'Capacidades no indicadas por el servidor')

    def restablecer(self):
        cfg = self.service.defaults
        self.host.setText(cfg.host)
        self.puerto.setText(str(cfg.puerto))
        self.modelo.setCurrentText(cfg.modelo)
        self.tema.setCurrentIndex(0)

    def aplicar(self):
        try:
            cfg = self.valores()
            actual = self.service.cargar()
            if cfg != actual and self.ventana.operaciones_pendientes():
                raise RuntimeError('Hay operaciones activas o pendientes. Espera a que terminen antes de cambiar la conexión o el modelo.')
            self.service.guardar(cfg)
            if cfg != actual:
                self.service.aplicar(cfg)
            self.ventana.modelo_chat.setText(cfg.modelo)
            self.ventana.tema = self.tema.currentData()
            self.ventana.aplicar_tema()
            self.accept()
        except (ValueError, RuntimeError) as exc:
            self.error.setText(str(exc))
