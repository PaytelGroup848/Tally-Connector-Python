"""
CtrlBooks - Subscription Plan Required Modal Dialog
----------------------------------------------------
Displayed when an account has no active plan or subscription (`plan` or `subscription` is null).
Directs the user to https://ctrlbooks.com/ to purchase/activate a plan.
"""

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame
)
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices


PLAN_PURCHASE_URL = "https://ctrlbooks.com/"


class PlanRequiredDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Active Plan Required - CtrlBooks")
        self.setFixedWidth(440)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setStyleSheet("""
            QDialog {
                background-color: #FFFFFF;
            }
        """)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        # Header row
        header_row = QHBoxLayout()
        header_row.setSpacing(10)

        badge_lbl = QLabel("🔒")
        badge_lbl.setFixedSize(36, 36)
        badge_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge_lbl.setStyleSheet("""
            QLabel {
                background-color: #FEF3C7;
                border: 1px solid #FDE68A;
                border-radius: 10px;
                font-size: 18px;
            }
        """)
        header_row.addWidget(badge_lbl)

        title_lbl = QLabel("Active Subscription Required")
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 800; color: #0F172A;")
        header_row.addWidget(title_lbl, 1)
        layout.addLayout(header_row)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("background-color: #E2E8F0; border: none; max-height: 1px;")
        layout.addWidget(divider)

        msg_lbl = QLabel(
            "No active plan or subscription was found for your account.\n"
            "Data synchronization with Tally Prime is disabled until a plan is activated."
        )
        msg_lbl.setWordWrap(True)
        msg_lbl.setStyleSheet("font-size: 13px; color: #334155; line-height: 1.45;")
        layout.addWidget(msg_lbl)

        # Highlighted portal URL card
        url_card = QFrame()
        url_card.setStyleSheet("""
            QFrame {
                background-color: #F8FAFC;
                border: 1px solid #CBD5E1;
                border-radius: 10px;
            }
        """)
        url_lay = QVBoxLayout(url_card)
        url_lay.setContentsMargins(14, 10, 14, 10)
        url_lay.setSpacing(4)

        url_hint = QLabel("Purchase or upgrade your plan at:")
        url_hint.setStyleSheet("font-size: 11px; font-weight: 700; color: #64748B; border: none; background: transparent;")
        url_lay.addWidget(url_hint)

        self.url_link = QLabel(f'<a href="{PLAN_PURCHASE_URL}" style="color: #059669; text-decoration: underline;">{PLAN_PURCHASE_URL}</a>')
        self.url_link.setOpenExternalLinks(True)
        self.url_link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.url_link.setStyleSheet("font-size: 13px; font-weight: 800; border: none; background: transparent;")
        url_lay.addWidget(self.url_link)

        layout.addWidget(url_card)

        # Action Buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_close = QPushButton("Close")
        self.btn_close.setFixedHeight(38)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setStyleSheet("""
            QPushButton {
                background-color: #F1F5F9;
                color: #475569;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
                font-size: 12px;
                font-weight: 700;
                padding: 0 18px;
            }
            QPushButton:hover {
                background-color: #E2E8F0;
                color: #1E293B;
            }
        """)
        self.btn_close.clicked.connect(self.reject)

        self.btn_buy_plan = QPushButton("Buy Plan Now  ➔")
        self.btn_buy_plan.setFixedHeight(38)
        self.btn_buy_plan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_buy_plan.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #10B981, stop:1 #059669);
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                font-size: 12px;
                font-weight: 800;
                padding: 0 20px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #059669, stop:1 #047857);
            }
            QPushButton:pressed {
                background-color: #047857;
            }
        """)
        self.btn_buy_plan.clicked.connect(self.open_purchase_portal)

        btn_row.addStretch()
        btn_row.addWidget(self.btn_close)
        btn_row.addWidget(self.btn_buy_plan)
        layout.addLayout(btn_row)

    def open_purchase_portal(self):
        QDesktopServices.openUrl(QUrl(PLAN_PURCHASE_URL))
        self.accept()


def show_plan_required_dialog(parent=None) -> int:
    """Opens the PlanRequiredDialog modal directing the user to https://ctrlbooks.com/."""
    dlg = PlanRequiredDialog(parent=parent)
    return dlg.exec()
