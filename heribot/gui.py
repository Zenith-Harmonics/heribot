import math
import queue
import threading
from PySide6.QtCore import Qt, QTimer, Signal, QObject, QRectF, QPointF
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QFrame,
    QLabel,
    QPushButton,
    QTextEdit,
    QLineEdit,
    QProgressBar,
    QComboBox,
    QSizePolicy,
    QSplitter,
)


from vizualizare_3d import Twin3DWidget
from config import COMENZI_START



class _UIBridge(QObject):
    """Punte Qt Signals/Slots pentru actualizări 100% thread-safe din worker-ul audio."""
    sig_stare = Signal(str, str, str, float)
    sig_log = Signal(str, str, str)
    sig_obiectiv = Signal(dict, int, int)
    sig_robot = Signal(bool, bool, str)  # (robot_real, conectat, detaliu)
    sig_auzit = Signal(str)
    sig_inchide = Signal()


class AvatarWidget(QWidget):
    """Widget dedicat pentru fața animată a robotului (randare vectorială cu antialiasing)."""

    CULORI = {
        "INIT": "#FBBF24",
        "CALIBRARE": "#FBBF24",
        "ASCULTA": "#34D399",
        "CAPTEAZA_VOCE": "#A3E635",
        "PROCESEAZA": "#FBBF24",
        "VORBESTE": "#38BDF8",
        "INTRERUPT": "#F87171",
        "MUT": "#64748B",
        "ASTEAPTA_START": "#A78BFA",
        "DEPLASARE": "#FB923C",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(268, 184)
        self.stare = "INIT"
        self.anim_phase = 0.0
        self.nivel_audio = 0.0

    def avanseaza_animatia(self, stare: str, nivel_audio: float):
        self.stare = stare
        self.nivel_audio = nivel_audio
        self.anim_phase += 0.28
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        culoare_hex = self.CULORI.get(self.stare, "#38BDF8")
        culoare = QColor(culoare_hex)

        # Fundal + chenar rotunjit dinamic
        rect = QRectF(2, 2, self.width() - 4, self.height() - 4)
        painter.setBrush(QBrush(QColor("#0B1120")))
        painter.setPen(QPen(culoare, 2.5))
        painter.drawRoundedRect(rect, 14, 14)

        # Clipire periodică
        clipeste = (int(self.anim_phase * 10) % 45) == 0
        inaltime_ochi = 4.0 if clipeste else (36.0 if self.stare == "CAPTEAZA_VOCE" else 30.0)
        latime_ochi = 36.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(culoare))

        # Ochi stâng și ochi drept
        painter.drawEllipse(QRectF(70, 60 - inaltime_ochi / 2, latime_ochi, inaltime_ochi))
        painter.drawEllipse(QRectF(162, 60 - inaltime_ochi / 2, latime_ochi, inaltime_ochi))

        cx = self.width() / 2.0
        cy = 128.0

        if self.stare == "VORBESTE":
            pen = QPen(culoare, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for i in range(-3, 4):
                x = cx + i * 14
                amp = 8.0 + abs(math.sin(self.anim_phase + i * 0.8)) * 22.0
                painter.drawLine(QPointF(x, cy - amp), QPointF(x, cy + amp))

        elif self.stare == "CAPTEAZA_VOCE":
            pen = QPen(culoare, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            nivel = max(0.35, self.nivel_audio)
            for i in range(-4, 5):
                x = cx + i * 13
                factor = 1.0 - (abs(i) * 0.14)
                amp = (10.0 + abs(math.sin(self.anim_phase * 1.4 + i * 0.7)) * 24.0) * nivel * factor
                painter.drawLine(QPointF(x, cy - amp), QPointF(x, cy + amp))

        elif self.stare == "ASCULTA":
            r1 = 10.0 + math.sin(self.anim_phase * 0.7) * 4.0
            r2 = 18.0 + math.sin(self.anim_phase * 0.7) * 5.0
            painter.setBrush(QBrush(culoare))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(cx, cy), r1, r1)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(culoare, 2.0))
            painter.drawEllipse(QPointF(cx, cy), r2, r2)

        elif self.stare == "PROCESEAZA":
            painter.setBrush(QBrush(culoare))
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(-1, 2):
                dy = math.sin(self.anim_phase + i) * 6.0
                painter.drawEllipse(QPointF(cx + i * 20, cy + dy), 5.0, 5.0)

        elif self.stare == "MUT":
            pen = QPen(culoare, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 28, cy), QPointF(cx + 28, cy))
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            painter.drawText(QRectF(0, 146, self.width(), 24), Qt.AlignmentFlag.AlignCenter, "DOAR CHAT")

        else:
            pen = QPen(culoare, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            # Arc de zâmbet neutru (în Qt unghiurile sunt în 1/16 de grad)
            painter.drawArc(QRectF(cx - 30, cy - 16, 60, 28), 200 * 16, 140 * 16)


class HeribotGUI(QWidget):
    STYLESHEET = """
        QWidget#MainWindow {
            background-color: #0F172A;
            color: #F8FAFC;
            font-family: "Segoe UI", sans-serif;
        }
        QFrame#Card {
            background-color: #1E293B;
            border-radius: 12px;
        }
        QFrame#HeaderBar {
            background-color: #1E293B;
            border-bottom: 1px solid #334155;
        }
        QLabel#TitleLabel {
            font-size: 20px;
            font-weight: bold;
            color: #F8FAFC;
        }
        QLabel#SubtitleLabel {
            font-size: 13px;
            color: #94A3B8;
        }
        QLabel#SectionHeader {
            font-size: 11px;
            font-weight: bold;
            color: #94A3B8;
            letter-spacing: 0.5px;
        }
        QLabel#ObjStepLabel {
            font-size: 12px;
            font-weight: bold;
            color: #38BDF8;
        }
        QLabel#ObjTitleLabel {
            font-size: 19px;
            font-weight: bold;
            color: #F8FAFC;
        }
        QLabel#ObjDescLabel {
            font-size: 13px;
            color: #CBD5E1;
        }
        QTextEdit#ChatLog {
            background-color: #0B1120;
            color: #F8FAFC;
            border: 1px solid #334155;
            border-radius: 8px;
            padding: 10px;
            font-size: 13px;
        }
        QLineEdit#ChatInput {
            background-color: #0B1120;
            color: #F8FAFC;
            border: 1px solid #334155;
            border-radius: 8px;
            padding: 9px 12px;
            font-size: 14px;
        }
        QLineEdit#ChatInput:focus {
            border: 1.5px solid #34D399;
        }
        QComboBox#ObjCombo {
            background-color: #0B1120;
            color: #F8FAFC;
            border: 1px solid #334155;
            border-radius: 8px;
            padding: 7px 10px;
            font-size: 12px;
        }
        QComboBox#ObjCombo::drop-down {
            border: none;
            width: 24px;
        }
        QComboBox#ObjCombo QAbstractItemView {
            background-color: #1E293B;
            color: #F8FAFC;
            selection-background-color: #38BDF8;
            selection-color: #0F172A;
        }
        QProgressBar {
            background-color: #0B1120;
            border: none;
            border-radius: 5px;
            height: 10px;
        }
        QProgressBar::chunk {
            background-color: #38BDF8;
            border-radius: 5px;
        }
        QPushButton {
            border: none;
            border-radius: 8px;
            font-weight: bold;
            padding: 10px 14px;
            font-size: 13px;
        }
        QPushButton:hover {
            opacity: 0.92;
        }
    """

    def adauga_detectie_mic(self, text: str):
        """Afișează în stânga-jos tot ce detectează microfonul (inclusiv în timpul vorbirii robotului)."""
        self.bridge.sig_auzit.emit(text)

    def _slot_adauga_auzit(self, text: str):
        if not hasattr(self, "_istoric_mic"):
            self._istoric_mic: list[str] = []
        self._istoric_mic.append(text)
        if len(self._istoric_mic) > 3:
            self._istoric_mic.pop(0)
        self.lbl_mic_debug.setText("\n".join(self._istoric_mic))

    def __init__(
        self,
        comenzi_ui: queue.Queue,
        oprire_voce_event: threading.Event,
        inchide_app_event: threading.Event,
        on_opreste_audio_fn,
        on_comuta_mod_fn,
        on_toggle_mic_fn,
        on_comuta_robot_fn=None,
        mod_test_initial: bool = True,
        mic_activ_initial: bool = True,
        robot_real_initial: bool = True,
        on_stare_3d_fn=None,
    ):
        super().__init__()
        self.comenzi_ui = comenzi_ui
        self.oprire_voce_event = oprire_voce_event
        self.inchide_app_event = inchide_app_event
        self.on_opreste_audio = on_opreste_audio_fn
        self.on_comuta_mod = on_comuta_mod_fn
        self.on_toggle_mic = on_toggle_mic_fn
        self.on_comuta_robot = on_comuta_robot_fn
        self.robot_real = robot_real_initial  # True = robot fizic, False = simulare
        # Callback către digital twin-ul 3D live (setat de controller după creare)
        self.on_stare_3d = on_stare_3d_fn

        self.mod_test = mod_test_initial
        self.mic_activ = mic_activ_initial
        self.stare_curenta = "INIT"
        self.nivel_audio = 0.0
        self._blocare_semnal_combo = False

        # Configurare fereastră
        self.setObjectName("MainWindow")
        self.setWindowTitle("heribot — Ghid Muzeal AI")
        self.resize(1020, 700)
        self.setMinimumSize(860, 600)
        self.setStyleSheet(self.STYLESHEET)

        # Conectare punte thread-safe
        self.bridge = _UIBridge()
        self.bridge.sig_stare.connect(self._slot_seteaza_stare)
        self.bridge.sig_log.connect(self._slot_adauga_log)
        self.bridge.sig_obiectiv.connect(self._slot_actualizeaza_obiectiv)

        self.bridge.sig_inchide.connect(self.close)

        self.bridge.sig_robot.connect(self._slot_stare_robot)
        self.bridge.sig_auzit.connect(self._slot_adauga_auzit)  # <-- NOU

        # Widget-ul digital twin 3D (OpenGL nativ), încorporat ca tab în interfață
        self.twin_widget = Twin3DWidget()
        if self.on_stare_3d is None:
            self.on_stare_3d = self.twin_widget.seteaza_stare

        self._construieste_interfata()
        self._configureaza_scurtaturi()

        # Timer animație avatar (~22 FPS)
        self.timer_animatie = QTimer(self)
        self.timer_animatie.timeout.connect(
            lambda: self.avatar.avanseaza_animatia(self.stare_curenta, self.nivel_audio)
        )
        self.timer_animatie.start(45)

    def _construieste_interfata(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # === HEADER ===
        header = QFrame()
        header.setObjectName("HeaderBar")
        header.setFixedHeight(64)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 0, 20, 0)

        lbl_titlu = QLabel("🤖 heribot")
        lbl_titlu.setObjectName("TitleLabel")
        header_layout.addWidget(lbl_titlu)

        lbl_sub = QLabel("Ghid Patrimoniu Cultural — Bucovina")
        lbl_sub.setObjectName("SubtitleLabel")
        lbl_sub.setContentsMargins(10, 0, 0, 0)
        header_layout.addWidget(lbl_sub)

        header_layout.addStretch()

        self.btn_mic_header = QPushButton()
        self.btn_mic_header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_header.clicked.connect(self._click_toggle_mic)
        header_layout.addWidget(self.btn_mic_header)

        self.btn_mod = QPushButton()
        self.btn_mod.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mod.clicked.connect(self._click_comuta_mod)
        header_layout.addWidget(self.btn_mod)

        # Indicator stare conexiune robot fizic (actualizat de controller prin semnal)
        self.lbl_robot = QLabel()
        self.lbl_robot.setStyleSheet("font-size: 12px; font-weight: bold; color: #94A3B8; padding: 0 6px;")
        header_layout.addWidget(self.lbl_robot)

        # Toggle robot real ↔ simulare
        self.btn_robot = QPushButton()
        self.btn_robot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_robot.setToolTip("Comută între robotul fizic (ESP32) și modul simulare")
        self.btn_robot.clicked.connect(self._click_comuta_robot)
        header_layout.addWidget(self.btn_robot)

        root_layout.addWidget(header)

        # === CORP PRINCIPAL (3 zone redimensionabile: bară laterală | twin 3D | panou drept) ===
        body_widget = QWidget()
        body_layout = QHBoxLayout(body_widget)
        body_layout.setContentsMargins(20, 16, 20, 20)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # --- BARA LATERALĂ STÂNGA (avatar + control rapid), lățime fixă ---
        sidebar = QWidget()
        sidebar.setFixedWidth(300)
        left_col = QVBoxLayout(sidebar)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(14)

        # Card Avatar
        avatar_card = QFrame()
        avatar_card.setObjectName("Card")
        avatar_layout = QVBoxLayout(avatar_card)
        avatar_layout.setContentsMargins(18, 16, 18, 16)
        avatar_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.avatar = AvatarWidget()
        avatar_layout.addWidget(self.avatar, alignment=Qt.AlignmentFlag.AlignCenter)

        self.lbl_stare = QLabel("⏳ INIȚIALIZARE...")
        self.lbl_stare.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_stare.setStyleSheet("font-size: 14px; font-weight: bold; color: #FBBF24; margin-top: 8px;")
        avatar_layout.addWidget(self.lbl_stare)

        self.lbl_sub_stare = QLabel("Pregătire sistem...")
        self.lbl_sub_stare.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sub_stare.setWordWrap(True)
        self.lbl_sub_stare.setStyleSheet("font-size: 12px; color: #94A3B8;")
        avatar_layout.addWidget(self.lbl_sub_stare)

        left_col.addWidget(avatar_card)

        # Card Control Rapid
        ctrl_card = QFrame()
        ctrl_card.setObjectName("Card")
        ctrl_layout = QVBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(18, 16, 18, 16)
        ctrl_layout.setSpacing(9)

        lbl_ctrl = QLabel("CONTROL RAPID")
        lbl_ctrl.setObjectName("SectionHeader")
        ctrl_layout.addWidget(lbl_ctrl)

        self.btn_mic_ctrl = QPushButton()
        self.btn_mic_ctrl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_ctrl.clicked.connect(self._click_toggle_mic)
        ctrl_layout.addWidget(self.btn_mic_ctrl)

        self.btn_start = QPushButton("▶️ START TUR")
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.setStyleSheet("background-color: #34D399; color: #0F172A;")
        self.btn_start.clicked.connect(self.comanda_start)
        ctrl_layout.addWidget(self.btn_start)

        self.btn_stop = QPushButton("✋ STOP VOCE (Space)")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setStyleSheet("background-color: #F87171; color: #0F172A;")
        self.btn_stop.clicked.connect(self.comanda_stop)
        ctrl_layout.addWidget(self.btn_stop)

        self.btn_next = QPushButton("➡️ URMĂTORUL OBIECTIV (→)")
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.setStyleSheet("background-color: #38BDF8; color: #0F172A;")
        self.btn_next.clicked.connect(self.comanda_urmatorul)
        ctrl_layout.addWidget(self.btn_next)

        self.btn_repeta = QPushButton("🔁 REPETĂ PREZENTAREA")
        self.btn_repeta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_repeta.setStyleSheet("background-color: #334155; color: #F8FAFC;")
        self.btn_repeta.clicked.connect(self.comanda_repeta)
        ctrl_layout.addWidget(self.btn_repeta)

        lbl_goto = QLabel("MERGI DIRECT LA OBIECTIV:")
        lbl_goto.setObjectName("SectionHeader")
        lbl_goto.setContentsMargins(0, 6, 0, 0)
        ctrl_layout.addWidget(lbl_goto)

        self.combo_obj = QComboBox()
        self.combo_obj.setObjectName("ObjCombo")
        self.combo_obj.addItems([
            "1. Bustul lui Ștefan cel Mare (Stânga)",
            "2. Vitrină cu Ouă Încondeiate (Dreapta)",
            "3. Vitrină cu Vase Ceramice Negre de Marginea (Stânga)",
            "4. Scut cu Cap de Bour și Scoarță Tradițională (Dreapta)",
            "5. Stâlp Sculptat cu Ramă de Frescă Voroneț (Stânga)",
            "6. Vitrină cu Linguri de Lemn și Ulcioare Pictate (Dreapta)",
        ])
        self.combo_obj.currentIndexChanged.connect(self._on_select_obiectiv_combo)
        ctrl_layout.addWidget(self.combo_obj)

        ctrl_layout.addStretch()
        left_col.addWidget(ctrl_card)

        ctrl_layout.addStretch()
        left_col.addWidget(ctrl_card)

        # --- CARD MONITOR MICROFON (STÂNGA JOS) ---
        mic_mon_card = QFrame()
        mic_mon_card.setObjectName("Card")
        mic_mon_layout = QVBoxLayout(mic_mon_card)
        mic_mon_layout.setContentsMargins(14, 10, 14, 10)
        mic_mon_layout.setSpacing(4)

        lbl_mon_title = QLabel("🎙️ DETECTAT DE MICROFON (LIVE)")
        lbl_mon_title.setStyleSheet(
            "font-size: 10px; font-weight: bold; color: #94A3B8; letter-spacing: 0.4px;"
        )
        mic_mon_layout.addWidget(lbl_mon_title)

        self.lbl_mic_debug = QLabel("Aștept sunet...")
        self.lbl_mic_debug.setWordWrap(True)
        self.lbl_mic_debug.setStyleSheet(
            "font-size: 11px; color: #CBD5E1; background-color: #0B1120; "
            "border: 1px solid #334155; border-radius: 6px; padding: 6px 8px;"
        )
        self.lbl_mic_debug.setMinimumHeight(54)
        self.lbl_mic_debug.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        mic_mon_layout.addWidget(self.lbl_mic_debug)

        left_col.addWidget(mic_mon_card)
        left_col.addStretch()

        splitter.addWidget(sidebar)

        # --- ZONA CENTRALĂ: digital twin 3D live, cel mai mare panou (ocupă tot spațiul rămas) ---
        card_3d = QFrame()
        card_3d.setObjectName("Card")
        layout_3d = QVBoxLayout(card_3d)
        layout_3d.setContentsMargins(12, 10, 12, 12)
        layout_3d.setSpacing(8)

        header_3d = QHBoxLayout()
        lbl_3d = QLabel("🗺️ MUZEU 3D (live)")
        lbl_3d.setObjectName("SectionHeader")
        header_3d.addWidget(lbl_3d)
        header_3d.addStretch()
        self.btn_camera_3d = QPushButton("🎥 Urmărire")
        self.btn_camera_3d.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_camera_3d.clicked.connect(self._click_camera_3d)
        header_3d.addWidget(self.btn_camera_3d)
        layout_3d.addLayout(header_3d)

        self.twin_widget.setMinimumSize(480, 360)
        layout_3d.addWidget(self.twin_widget, stretch=1)
        splitter.addWidget(card_3d)

        # --- PANOUL DREPT (obiectiv curent + chat) ---
        right_panel = QWidget()
        right_panel.setFixedWidth(430)
        right_col = QVBoxLayout(right_panel)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(14)

        # Card Obiectiv Curent
        obj_card = QFrame()
        obj_card.setObjectName("Card")
        obj_layout = QVBoxLayout(obj_card)
        obj_layout.setContentsMargins(20, 16, 20, 16)
        obj_layout.setSpacing(6)

        top_obj_row = QHBoxLayout()
        self.lbl_pas = QLabel("OBIECTIV 1 / 6")
        self.lbl_pas.setObjectName("ObjStepLabel")
        top_obj_row.addWidget(self.lbl_pas)

        top_obj_row.addStretch()

        self.progress = QProgressBar()
        self.progress.setFixedWidth(180)
        self.progress.setTextVisible(False)
        top_obj_row.addWidget(self.progress)
        obj_layout.addLayout(top_obj_row)

        self.lbl_nume_obj = QLabel("")
        self.lbl_nume_obj.setObjectName("ObjTitleLabel")
        self.lbl_nume_obj.setWordWrap(True)
        obj_layout.addWidget(self.lbl_nume_obj)

        self.lbl_desc_obj = QLabel("")
        self.lbl_desc_obj.setObjectName("ObjDescLabel")
        self.lbl_desc_obj.setWordWrap(True)
        obj_layout.addWidget(self.lbl_desc_obj)

        right_col.addWidget(obj_card)

        # Card Jurnal Conversație + Input Chat
        chat_card = QFrame()
        chat_card.setObjectName("Card")
        chat_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chat_layout = QVBoxLayout(chat_card)
        chat_layout.setContentsMargins(18, 16, 18, 16)
        chat_layout.setSpacing(10)

        chat_header = QHBoxLayout()
        lbl_jurnal = QLabel("JURNAL CONVERSAȚIE LIVE")
        lbl_jurnal.setObjectName("SectionHeader")
        chat_header.addWidget(lbl_jurnal)

        chat_header.addStretch()

        self.lbl_mod_input = QLabel("Mod: Voce + Chat")
        self.lbl_mod_input.setStyleSheet("font-size: 12px; font-weight: bold; color: #34D399;")
        chat_header.addWidget(self.lbl_mod_input)
        chat_layout.addLayout(chat_header)

        self.txt_chat = QTextEdit()
        self.txt_chat.setObjectName("ChatLog")
        self.txt_chat.setReadOnly(True)
        chat_layout.addWidget(self.txt_chat)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)

        self.entry_intrebare = QLineEdit()
        self.entry_intrebare.setObjectName("ChatInput")
        self.entry_intrebare.setPlaceholderText("Scrie o întrebare sau o comandă (ex. 'Hai la Voroneț')...")
        self.entry_intrebare.returnPressed.connect(self.trimite_intrebare_scrisa)
        input_row.addWidget(self.entry_intrebare)

        btn_send = QPushButton("Trimite")
        btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_send.setStyleSheet("background-color: #34D399; color: #0F172A; padding: 10px 20px;")
        btn_send.clicked.connect(self.trimite_intrebare_scrisa)
        input_row.addWidget(btn_send)

        chat_layout.addLayout(input_row)
        right_col.addWidget(chat_card)

        splitter.addWidget(right_panel)

        # Împărțire inițială: bară îngustă, twin 3D mare în centru, chat în dreapta.
        # Stretch factor 1 doar pe centru => tot spațiul suplimentar (ex. la maximizare)
        # merge către panoul 3D; utilizatorul poate oricum trage de handlerele splitter-ului.
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([300, 800, 430])

        body_layout.addWidget(splitter)
        root_layout.addWidget(body_widget)

        self._actualizeaza_stil_butoane_mod()
        self._actualizeaza_stil_butoane_mic()
        self._actualizeaza_stil_buton_robot()
        self._slot_stare_robot(self.robot_real, False, "verificare conexiune...")

    def _click_camera_3d(self):
        """Comută camera twin-ului între urmărire robot și vedere de ansamblu."""
        actual = "ansamblu" if self.btn_camera_3d.text() == "🎥 Ansamblu" else "urmarire"
        nou = "urmarire" if actual == "ansamblu" else "ansamblu"
        self.twin_widget.seteaza_camera(nou)
        self.btn_camera_3d.setText("🎥 Urmărire" if nou == "urmarire" else "🎥 Ansamblu")

    def _configureaza_scurtaturi(self):
        # F11 comută între maximized și normal (implicit e maximized, vezi main.py)
        sc_full = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        sc_full.activated.connect(self._toggle_fullscreen)

        sc_stop = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        sc_stop.activated.connect(self._on_space_shortcut)

        sc_next = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        sc_next.activated.connect(self._on_right_shortcut)

        sc_mic = QShortcut(QKeySequence(Qt.Key.Key_M), self)
        sc_mic.activated.connect(self._on_mic_shortcut)

    # --------------------------------------------------------------------------
    # API PUBLIC THREAD-SAFE (APELAT DIN WORKER-UL PRINCIPAL)
    # --------------------------------------------------------------------------
    def seteaza_stare(self, stare: str, text_afisat: str, sub_text: str = "", nivel: float = 0.0):
        self.stare_curenta = stare
        self.nivel_audio = nivel
        if self.on_stare_3d:
            self.on_stare_3d(stare, nivel)
        self.bridge.sig_stare.emit(stare, text_afisat, sub_text, nivel)

    def adauga_log(self, expeditor: str, mesaj: str, tag: str = "sys"):
        self.bridge.sig_log.emit(expeditor, mesaj, tag)

    def actualizeaza_obiectiv(self, obiectiv: dict, index: int, total: int):
        self.bridge.sig_obiectiv.emit(obiectiv, index, total)

    def inchide_din_cod(self):
        QTimer.singleShot(500, self.bridge.sig_inchide.emit)

    # --------------------------------------------------------------------------
    # SLOTS QT (RULATE PE FIRUL PRINCIPAL UI)
    # --------------------------------------------------------------------------
    def _slot_seteaza_stare(self, stare: str, text_afisat: str, sub_text: str, nivel: float):
        culoare = AvatarWidget.CULORI.get(stare, "#F8FAFC")
        self.lbl_stare.setText(text_afisat)
        self.lbl_stare.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {culoare}; margin-top: 8px;")
        if sub_text:
            self.lbl_sub_stare.setText(sub_text)

    def _slot_adauga_log(self, expeditor: str, mesaj: str, tag: str):
        mesaj_html = (
            mesaj.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
        )
        if tag == "sys":
            html = f'<p style="color:#FBBF24; font-style:italic; margin:4px 0 10px 0;">• {mesaj_html}</p>'
        elif tag == "ghid":
            html = (
                f'<p style="margin:4px 0 10px 0;">'
                f'<b style="color:#38BDF8;">{expeditor}:</b> '
                f'<span style="color:#F8FAFC;">{mesaj_html}</span></p>'
            )
        else:
            html = (
                f'<p style="margin:4px 0 10px 0;">'
                f'<b style="color:#34D399;">{expeditor}:</b> '
                f'<span style="color:#F8FAFC;">{mesaj_html}</span></p>'
            )

        self.txt_chat.append(html)
        scrollbar = self.txt_chat.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _slot_actualizeaza_obiectiv(self, obiectiv: dict, index: int, total: int):
        parte = obiectiv.get("parte", "").upper()
        sageata = "⬅️" if parte == "STÂNGA" else "➡️"
        self.lbl_pas.setText(f"OBIECTIV {index + 1} / {total}   •   {sageata} PARTEA {parte}")
        self.progress.setMaximum(total)
        self.progress.setValue(index + 1)
        self.lbl_nume_obj.setText(obiectiv["nume"])
        self.lbl_desc_obj.setText(obiectiv["introducere"])

        self._blocare_semnal_combo = True
        if 0 <= index < self.combo_obj.count():
            self.combo_obj.setCurrentIndex(index)
        self._blocare_semnal_combo = False

    # --------------------------------------------------------------------------
    # ACȚIUNI UTILIZATOR & SCURTĂTURI
    # --------------------------------------------------------------------------
    def _actualizeaza_stil_butoane_mod(self):
        if self.mod_test:
            self.btn_mod.setText("🧪 MOD TEST (Local)")
            self.btn_mod.setStyleSheet("background-color: #FBBF24; color: #0F172A; padding: 7px 14px;")
        else:
            self.btn_mod.setText("✨ MOD AI (Mistral / Gemini)")
            self.btn_mod.setStyleSheet("background-color: #34D399; color: #0F172A; padding: 7px 14px;")

    def _actualizeaza_stil_butoane_mic(self):
        if self.mic_activ:
            self.btn_mic_header.setText("🎤 Microfon: PORNIT")
            self.btn_mic_header.setStyleSheet("background-color: #34D399; color: #0F172A; padding: 7px 14px;")
            self.btn_mic_ctrl.setText("🎤 MICROFON: ACTIV (M)")
            self.btn_mic_ctrl.setStyleSheet("background-color: #34D399; color: #0F172A;")
            self.lbl_mod_input.setText("Mod: Voce + Chat")
            self.lbl_mod_input.setStyleSheet("font-size: 12px; font-weight: bold; color: #34D399;")
        else:
            self.btn_mic_header.setText("🔇 Microfon: OPRIT (Doar Chat)")
            self.btn_mic_header.setStyleSheet("background-color: #475569; color: #F8FAFC; padding: 7px 14px;")
            self.btn_mic_ctrl.setText("🔇 MICROFON: OPRIT (M)")
            self.btn_mic_ctrl.setStyleSheet("background-color: #475569; color: #F8FAFC;")
            self.lbl_mod_input.setText("Mod: Exclusiv Chat")
            self.lbl_mod_input.setStyleSheet("font-size: 12px; font-weight: bold; color: #FBBF24;")

    def _click_comuta_mod(self):
        self.mod_test = self.on_comuta_mod()
        self._actualizeaza_stil_butoane_mod()

    # --------------------------------------------------------------------------
    # ROBOT FIZIC ↔ SIMULARE
    # --------------------------------------------------------------------------
    def seteaza_stare_robot(self, robot_real: bool, conectat: bool, detaliu: str = ""):
        """Apelabil din worker thread — marchează în header dacă robotul fizic răspunde."""
        self.bridge.sig_robot.emit(robot_real, conectat, detaliu)

    def _slot_stare_robot(self, robot_real: bool, conectat: bool, detaliu: str):
        if not robot_real:
            self.lbl_robot.setText("🖥️ ROBOT: SIMULARE")
            self.lbl_robot.setStyleSheet("font-size: 12px; font-weight: bold; color: #94A3B8; padding: 0 6px;")
        elif conectat:
            self.lbl_robot.setText(f"🤖 ● conectat{detaliu}")
            self.lbl_robot.setStyleSheet("font-size: 12px; font-weight: bold; color: #34D399; padding: 0 6px;")
        else:
            self.lbl_robot.setText("🤖 ○ deconectat")
            self.lbl_robot.setStyleSheet("font-size: 12px; font-weight: bold; color: #F87171; padding: 0 6px;")

    def _actualizeaza_stil_buton_robot(self):
        if self.robot_real:
            self.btn_robot.setText("🤖 ROBOT: REAL")
            self.btn_robot.setStyleSheet("background-color: #38BDF8; color: #0F172A; padding: 7px 14px;")
        else:
            self.btn_robot.setText("🖥️ ROBOT: SIMULARE")
            self.btn_robot.setStyleSheet("background-color: #475569; color: #F8FAFC; padding: 7px 14px;")

    def _click_comuta_robot(self):
        if self.on_comuta_robot is not None:
            self.robot_real = self.on_comuta_robot()
            self._actualizeaza_stil_buton_robot()

    def _click_toggle_mic(self):
        self.mic_activ = self.on_toggle_mic()
        self._actualizeaza_stil_butoane_mic()
        if not self.mic_activ:
            self.entry_intrebare.setFocus()

    def _toggle_fullscreen(self):
        # F11 comută între maximized (cu decorații de fereastră) și normal
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _on_space_shortcut(self):
        if not self.entry_intrebare.hasFocus():
            self.comanda_stop()

    def _on_right_shortcut(self):
        if not self.entry_intrebare.hasFocus():
            self.comanda_urmatorul()

    def _on_mic_shortcut(self):
        if not self.entry_intrebare.hasFocus():
            self._click_toggle_mic()

    def _on_select_obiectiv_combo(self, idx: int):
        if self._blocare_semnal_combo:
            return
        obj_id = idx + 1
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.comenzi_ui.put(("GOTO", str(obj_id)))

    def comanda_start(self):
        """Pornește turul din interfață (alternativ la vocea «start»)."""
        self.comenzi_ui.put(("START", ""))

    def comanda_stop(self):
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.seteaza_stare("INTRERUPT", "✋ OPRIT MANUAL", "Redare oprită")
        self.comenzi_ui.put(("STOP", ""))

    def comanda_urmatorul(self):
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.comenzi_ui.put(("NEXT", ""))

    def comanda_repeta(self):
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.comenzi_ui.put(("REPEAT", ""))

    def trimite_intrebare_scrisa(self):
        text = self.entry_intrebare.text().strip()
        if not text:
            return
        self.entry_intrebare.clear()
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        # «start» în chat pornește turul, ca și comanda vocală
        if text.lower() in COMENZI_START:
            self.comenzi_ui.put(("START", ""))
        else:
            self.comenzi_ui.put(("TEXT_QUERY", text))

    def closeEvent(self, event):
        self.inchide_app_event.set()
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.timer_animatie.stop()
        event.accept()