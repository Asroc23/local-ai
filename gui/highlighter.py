"""Resaltado local mediante los léxicos instalados de Pygments."""
from PySide6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import QApplication
from pygments import lex
from pygments.lexers import get_lexer_by_name
from pygments.lexers.special import TextLexer
from pygments.token import Token


class CodeHighlighter(QSyntaxHighlighter):
    def __init__(self, document, language):
        super().__init__(document)
        try:
            self.lexer = get_lexer_by_name(language.lower(), stripnl=False, ensurenl=False)
        except Exception:
            self.lexer = TextLexer(stripnl=False, ensurenl=False)

    def highlightBlock(self, text):
        offset = 0
        dark = QApplication.instance() and QApplication.instance().property('local_ai_theme') == 'oscuro'
        colors = ('#a5b4fc', '#86efac', '#b0b9c7', '#fbbf24') if dark else ('#4338ca', '#166534', '#596579', '#92400e')
        for token, value in lex(text, self.lexer):
            color = (colors[0] if token in Token.Keyword else
                     colors[1] if token in Token.Literal.String else
                     colors[2] if token in Token.Comment else
                     colors[3] if token in Token.Literal.Number else None)
            length = len(value.encode('utf-16-le')) // 2
            if color:
                fmt = QTextCharFormat()
                fmt.setForeground(QColor(color))
                self.setFormat(offset, length, fmt)
            offset += length
