"""Paletas, métricas y recursos locales compartidos."""
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / 'assets'
PALETTES = {
    'claro': dict(bg='#ffffff', sidebar='#f7f7f8', surface='#f1f5f9', border='#e2e5e9', text='#202124', muted='#71717a', hover='#e5eaf1', selected='#e4ebf5'),
    'oscuro': dict(bg='#171717', sidebar='#212121', surface='#2c2c2c', border='#363636', text='#ececec', muted='#a3a3a3', hover='#383838', selected='#343b46'),
}


def stylesheet(theme):
    p = PALETTES[theme]
    return f'''
    QWidget {{ color: {p['text']}; font-size: 14px; }}
    QMainWindow, QDialog, QWidget#contenedor_mensajes, QScrollArea#area_mensajes {{ background: {p['bg']}; }}
    QWidget#panel_lateral {{ background: {p['sidebar']}; border-right: 1px solid {p['border']}; }}
    QLabel#titulo_lateral {{ font-size: 20px; font-weight: 700; padding: 6px 4px; }}
    QLabel#titulo_chat {{ font-size: 15px; font-weight: 600; }}
    QLabel#modelo_chat {{ color: {p['muted']}; font-size: 11px; }}
    QLabel#texto_generacion {{ color: {p['muted']}; font-size: 13px; }}
    QWidget#encabezado_chat {{ background: {p['bg']}; border-bottom: 1px solid {p['border']}; }}
    QLineEdit, QPlainTextEdit, QSpinBox, QComboBox {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 9px; padding: 8px; selection-background-color: #3b82f6; }}
    QLineEdit:focus, QPlainTextEdit:focus {{ border: 1px solid #3b82f6; }}
    QPushButton {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 9px; padding: 7px 10px; }}
    QPushButton:hover {{ background: {p['hover']}; }}
    QPushButton:pressed {{ background: {p['selected']}; }}
    QPushButton:focus {{ border: 1px solid #3b82f6; }}
    QPushButton:disabled {{ color: {p['muted']}; }}
    QPushButton#titulo_conversacion {{ background: transparent; border: none; text-align: left; padding: 5px; }}
    QPushButton#menu_conversacion {{ background: transparent; border: none; padding: 4px; color: {p['text']}; }}
    QPushButton#menu_conversacion:hover {{ background: {p['hover']}; }}
    QPushButton#boton_nueva, QPushButton#enviar {{ background: #3b82f6; color: #ffffff; border: none; font-weight: 600; }}
    QPushButton#boton_nueva:hover, QPushButton#enviar:hover {{ background: #2563eb; }}
    QPushButton#boton_nueva:pressed, QPushButton#enviar:pressed {{ background: #1d4ed8; }}
    QPushButton#boton_nueva:disabled, QPushButton#enviar:disabled {{ background: {p['border']}; color: {p['muted']}; }}
    QListWidget {{ background: transparent; border: none; outline: none; }}
    QListWidget::item {{ padding: 3px; border-radius: 8px; }}
    QListWidget::item:hover {{ background: {p['hover']}; }}
    QListWidget::item:selected {{ background: {p['selected']}; color: {p['text']}; }}
    QScrollArea, QTextBrowser {{ background: {p['bg']}; color: {p['text']}; border: none; }}
    QWidget#mensajeUsuario QTextBrowser {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 14px; padding: 8px; }}
    QFrame#bloqueCodigo, QFrame#bloqueTabla {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 10px; }}
    QFrame#bloqueCodigo QPlainTextEdit {{ background: {p['surface']}; color: {p['text']}; border: none; font-family: monospace; font-size: 13px; padding: 6px; }}
    QWidget#compositor {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 18px; }}
    QWidget#tarjeta_pdf {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 8px; }}
    QWidget#documento_incorporado, QWidget#fuentes_documentales {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 9px; }}
    QLabel#documento_nombre, QLabel#fuentes_titulo {{ font-weight: 600; }}
    QLabel#documento_secundario, QLabel#fuentes_detalle, QLabel#fuentes_nota {{ color: {p['muted']}; font-size: 11px; }}
    QWidget#compositor QPlainTextEdit {{ background: transparent; border: none; padding: 7px; }}
    QPushButton#adjuntar, QPushButton#boton_panel, QPushButton#configuracion {{ background: transparent; border: none; padding: 6px; }}
    QPushButton#adjuntar:hover, QPushButton#boton_panel:hover, QPushButton#configuracion:hover {{ background: {p['hover']}; }}
    QPushButton#boton_ir_final {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 21px; font-size: 22px; padding: 0px; }}
    QPushButton#boton_ir_final:hover {{ background: {p['hover']}; }}
    QFrame#control_copia {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 9px; }}
    QFrame#control_copia QPushButton {{ background: transparent; border: none; border-radius: 0px; }}
    QFrame#control_copia QPushButton#copia_principal {{ border-top-left-radius: 8px; border-bottom-left-radius: 8px; }}
    QFrame#control_copia QPushButton#copia_opciones {{ border-left: 1px solid {p['border']}; border-top-right-radius: 8px; border-bottom-right-radius: 8px; padding: 6px; }}
    QFrame#control_copia QPushButton:hover {{ background: {p['hover']}; }}
    QFrame#control_copia QPushButton:pressed {{ background: {p['selected']}; }}
    QFrame#control_copia QPushButton:focus {{ border: 1px solid #3b82f6; }}
    QMenu {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; }}
    QMenu::item:selected {{ background: #3b82f6; color: white; }}
    '''



def icon_for(name, theme):
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QIcon, QPainter, QPixmap
    from PySide6.QtSvg import QSvgRenderer
    color = '#ffffff' if name in ('plus', 'send') else PALETTES[theme]['text']
    data = (ASSETS / 'icons' / (name + '.svg')).read_text().replace('#3b82f6', color).replace('#ffffff', color)
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(data.encode())).render(painter)
    painter.end()
    return QIcon(pixmap)

def apply_theme(app, theme):
    from PySide6.QtGui import QColor, QPalette
    p = PALETTES[theme]
    palette = QPalette()
    for role, color in ((QPalette.ColorRole.Window, p['bg']),
                        (QPalette.ColorRole.WindowText, p['text']),
                        (QPalette.ColorRole.Base, p['surface']),
                        (QPalette.ColorRole.AlternateBase, p['sidebar']),
                        (QPalette.ColorRole.Text, p['text']),
                        (QPalette.ColorRole.Button, p['surface']),
                        (QPalette.ColorRole.ButtonText, p['text']),
                        (QPalette.ColorRole.Highlight, '#3b82f6'),
                        (QPalette.ColorRole.HighlightedText, '#ffffff')):
        palette.setColor(role, QColor(color))
    app.setProperty('local_ai_theme', theme)
    app.setPalette(palette)
    app.setStyleSheet(stylesheet(theme))
    from PySide6.QtWidgets import QPlainTextEdit, QMenu
    from gui.highlighter import CodeHighlighter
    from gui.chat_bubble import BloqueTabla
    for widget in app.allWidgets():
        name = widget.property('local_ai_icon')
        if name and not (name == 'send' and widget.text()):
            widget.setIcon(icon_for(name, theme))
        if isinstance(widget, QMenu):
            for action in widget.actions():
                action_icon = action.property('local_ai_icon')
                if action_icon:
                    action.setIcon(icon_for(action_icon, theme))
        if isinstance(widget, BloqueTabla):
            widget.aplicar_tema()
        if isinstance(widget, QPlainTextEdit):
            for highlighter in widget.document().findChildren(CodeHighlighter):
                highlighter.rehighlight()
