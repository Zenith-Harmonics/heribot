import math
import queue
import threading
from PySide6.QtCore import Qt, QTimer, Signal, QObject, QRectF, QPointF
from PySide6.QtGui import (
    QPainter,
    QColor,
    QPen,
    QBrush,
    QFont,
    QPolygonF,
    QKeySequence,
    QShortcut, QImage, QPixmap,
)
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
    sig_robot = Signal(bool, bool, str)
    sig_auzit = Signal(str)
    sig_inchide = Signal()


class BrauBucovinaWidget(QWidget):
    """
    Bandă ornamentală discretă inspirată din motivele geometrice de pe ouăle
    încondeiate din Ciocănești și scoarțele bucovinene (romburi și cruciulițe).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(10)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Fundal negru de Marginea
        painter.fillRect(self.rect(), QColor("#141210"))

        pas = 24
        cy = self.height() / 2.0
        pen_aur = QPen(QColor("#8C6A2B"), 1.2)
        brush_rosu = QBrush(QColor("#9E3333"))
        brush_albastru = QBrush(QColor("#1D5B9E"))

        x = 12.0
        idx = 0
        while x < self.width():
            # Romb central
            romb = QPolygonF([
                QPointF(x, cy - 3.2),
                QPointF(x + 4.2, cy),
                QPointF(x, cy + 3.2),
                QPointF(x - 4.2, cy),
            ])
            painter.setPen(pen_aur)
            painter.setBrush(brush_albastru if idx % 2 == 0 else brush_rosu)
            painter.drawPolygon(romb)

            # Puncte laterale discrete
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor("#C8963E")))
            painter.drawEllipse(QPointF(x + pas / 2.0, cy), 1.3, 1.3)

            x += pas
            idx += 1


class AvatarWidget(QWidget):
    """
    Avatarul lui heribot: estetică de instrument muzeal cu accente de Albastru de Voroneț,
    Aur de frescă și Verde-brad, încadrat de o rozetă solară discretă în fundal.
    """

    CULORI = {
        "INIT": "#C8963E",           # Aur de frescă
        "CALIBRARE": "#C8963E",      # Aur de frescă
        "ASCULTA": "#3B8D6E",        # Verde-brad Bucovina
        "CAPTEAZA_VOCE": "#52B788",  # Verde luminos când te aude
        "PROCESEAZA": "#C8963E",     # Aur patinat
        "VORBESTE": "#2B72BE",       # Albastru de Voroneț
        "INTRERUPT": "#B83B3B",      # Roșu-garanță
        "MUT": "#6E655D",            # Piatră / cenușă
        "ASTEAPTA_START": "#C8963E", # Aur patinat
        "DEPLASARE": "#D97736",      # Ocru-arămiu
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(268, 178)
        self.stare = "INIT"
        self.anim_phase = 0.0
        self.nivel_audio = 0.0

    def avanseaza_animatia(self, stare: str, nivel_audio: float):
        self.stare = stare
        self.nivel_audio = nivel_audio
        self.anim_phase += 0.26
        self.update()

    def _deseneaza_rozeta_fundal(self, painter: QPainter, cx: float, cy: float):
        """Rozetă solară bucovineană foarte discretă pe fundalul ecranului."""
        painter.save()
        pen = QPen(QColor(200, 150, 62, 22), 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), 68, 68)
        painter.drawEllipse(QPointF(cx, cy), 52, 52)
        for k in range(12):
            ang = math.radians(k * 30)
            p1 = QPointF(cx + math.cos(ang) * 52, cy + math.sin(ang) * 52)
            p2 = QPointF(cx + math.cos(ang) * 68, cy + math.sin(ang) * 68)
            painter.drawLine(p1, p2)
        painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        culoare_hex = self.CULORI.get(self.stare, "#2B72BE")
        culoare = QColor(culoare_hex)

        # Fundal ceramică neagră + dublu chenar muzeal (exterior fin auriu, interior culoarea stării)
        rect_ext = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        painter.setBrush(QBrush(QColor("#13110F")))
        painter.setPen(QPen(QColor("#3D352E"), 1.5))
        painter.drawRoundedRect(rect_ext, 12, 12)

        rect_int = QRectF(5, 5, self.width() - 10, self.height() - 10)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(culoare, 2.0))
        painter.drawRoundedRect(rect_int, 9, 9)

        cx = self.width() / 2.0
        self._deseneaza_rozeta_fundal(painter, cx, self.height() / 2.0)

        # Clipire naturală
        clipeste = (int(self.anim_phase * 10) % 48) == 0
        inaltime_ochi = 3.5 if clipeste else (32.0 if self.stare == "CAPTEAZA_VOCE" else 26.0)
        latime_ochi = 32.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(culoare))

        # Ochi ușor rotunjiți (stil instrument optic / scut)
        painter.drawRoundedRect(
            QRectF(72, 58 - inaltime_ochi / 2, latime_ochi, inaltime_ochi), 8, 8
        )
        painter.drawRoundedRect(
            QRectF(164, 58 - inaltime_ochi / 2, latime_ochi, inaltime_ochi), 8, 8
        )

        cy = 124.0

        if self.stare == "VORBESTE":
            pen = QPen(culoare, 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for i in range(-3, 4):
                x = cx + i * 13
                amp = 6.0 + abs(math.sin(self.anim_phase + i * 0.8)) * 19.0
                painter.drawLine(QPointF(x, cy - amp), QPointF(x, cy + amp))

        elif self.stare == "CAPTEAZA_VOCE":
            pen = QPen(culoare, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            nivel = max(0.35, self.nivel_audio)
            for i in range(-4, 5):
                x = cx + i * 12
                factor = 1.0 - (abs(i) * 0.14)
                amp = (8.0 + abs(math.sin(self.anim_phase * 1.4 + i * 0.7)) * 22.0) * nivel * factor
                painter.drawLine(QPointF(x, cy - amp), QPointF(x, cy + amp))

        elif self.stare == "ASCULTA":
            r1 = 9.0 + math.sin(self.anim_phase * 0.7) * 3.5
            r2 = 17.0 + math.sin(self.anim_phase * 0.7) * 4.5
            painter.setBrush(QBrush(culoare))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(cx, cy), r1, r1)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(culoare, 1.8))
            painter.drawEllipse(QPointF(cx, cy), r2, r2)

        elif self.stare == "PROCESEAZA":
            painter.setBrush(QBrush(culoare))
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(-1, 2):
                dy = math.sin(self.anim_phase + i) * 5.0
                painter.drawEllipse(QPointF(cx + i * 18, cy + dy), 4.5, 4.5)

        elif self.stare == "MUT":
            pen = QPen(culoare, 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 26, cy), QPointF(cx + 26, cy))
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            painter.drawText(QRectF(0, 140, self.width(), 22), Qt.AlignmentFlag.AlignCenter, "MOD DOAR CHAT")

        else:
            pen = QPen(culoare, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(cx - 28, cy - 14, 56, 26), 200 * 16, 140 * 16)


class HeribotGUI(QWidget):
    STYLESHEET = """
        QWidget#MainWindow {
            background-color: #12100E;
            color: #F4EFE6;
            font-family: "Segoe UI", sans-serif;
        }
        QFrame#Card {
            background-color: #1C1916;
            border: 1px solid #322C26;
            border-radius: 10px;
        }
        QFrame#ObjCard {
            background-color: #1C1916;
            border: 1px solid #3D352D;
            border-left: 4px solid #2B72BE;
            border-radius: 10px;
        }
        QFrame#HeaderBar {
            background-color: #181512;
            border-bottom: 1px solid #322C26;
        }
        QLabel#TitleLabel {
            font-family: "Georgia", "Palatino Linotype", serif;
            font-size: 21px;
            font-weight: bold;
            color: #F4EFE6;
            letter-spacing: 0.6px;
        }
        QLabel#SubtitleLabel {
            font-size: 12px;
            color: #C8963E;
            font-weight: 600;
            letter-spacing: 0.4px;
        }
        QLabel#SectionHeader {
            font-size: 10px;
            font-weight: bold;
            color: #C8963E;
            letter-spacing: 1.0px;
        }
        QLabel#ObjStepLabel {
            font-size: 11px;
            font-weight: bold;
            color: #5FA2E8;
            letter-spacing: 0.6px;
        }
        QLabel#ObjTitleLabel {
            font-family: "Georgia", "Palatino Linotype", serif;
            font-size: 19px;
            font-weight: bold;
            color: #F7F2E9;
        }
        QLabel#ObjDescLabel {
            font-size: 13px;
            color: #CFC6B8;
            line-height: 1.35;
        }
        QTextEdit#ChatLog {
            background-color: #13110F;
            color: #F4EFE6;
            border: 1px solid #2E2924;
            border-radius: 8px;
            padding: 10px;
            font-size: 13px;
        }
        QLineEdit#ChatInput {
            background-color: #13110F;
            color: #F4EFE6;
            border: 1px solid #3A332C;
            border-radius: 8px;
            padding: 9px 12px;
            font-size: 13px;
        }
        QLineEdit#ChatInput:focus {
            border: 1.5px solid #2B72BE;
        }
        QComboBox#ObjCombo {
            background-color: #13110F;
            color: #F4EFE6;
            border: 1px solid #3A332C;
            border-radius: 7px;
            padding: 7px 10px;
            font-size: 12px;
        }
        QComboBox#ObjCombo::drop-down {
            border: none;
            width: 24px;
        }
        QComboBox#ObjCombo QAbstractItemView {
            background-color: #1C1916;
            color: #F4EFE6;
            border: 1px solid #3A332C;
            selection-background-color: #2B72BE;
            selection-color: #F4EFE6;
        }
        QProgressBar {
            background-color: #13110F;
            border: 1px solid #2E2924;
            border-radius: 4px;
            height: 8px;
        }
        QProgressBar::chunk {
            background-color: #2B72BE;
            border-radius: 3px;
        }
        QPushButton {
            border: 1px solid transparent;
            border-radius: 7px;
            font-weight: bold;
            padding: 9px 13px;
            font-size: 12px;
        }
        QSplitter::handle {
            background-color: #26221E;
            width: 3px;
            margin: 8px 2px;
            border-radius: 1px;
        }
        QSplitter::handle:hover {
            background-color: #C8963E;
        }
    """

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
        self.robot_real = robot_real_initial
        self.on_stare_3d = on_stare_3d_fn

        self.mod_test = mod_test_initial
        self.mic_activ = mic_activ_initial
        self.stare_curenta = "INIT"
        self.nivel_audio = 0.0
        self._blocare_semnal_combo = False
        self._istoric_mic: list[str] = []

        self.setObjectName("MainWindow")
        self.setWindowTitle("heribot — Ghid Muzeal • Patrimoniul Bucovinei")
        self.resize(1120, 720)
        self.setMinimumSize(900, 620)
        self.setStyleSheet(self.STYLESHEET)

        self.bridge = _UIBridge()
        self.bridge.sig_stare.connect(self._slot_seteaza_stare)
        self.bridge.sig_log.connect(self._slot_adauga_log)
        self.bridge.sig_obiectiv.connect(self._slot_actualizeaza_obiectiv)
        self.bridge.sig_robot.connect(self._slot_stare_robot)
        self.bridge.sig_auzit.connect(self._slot_adauga_auzit)
        self.bridge.sig_inchide.connect(self.close)

        self.twin_widget = Twin3DWidget()
        if self.on_stare_3d is None:
            self.on_stare_3d = self.twin_widget.seteaza_stare

        self._construieste_interfata()
        self._configureaza_scurtaturi()

        self.timer_animatie = QTimer(self)
        self.timer_animatie.timeout.connect(
            lambda: self.avatar.avanseaza_animatia(self.stare_curenta, self.nivel_audio)
        )
        self.timer_animatie.start(45)

    def actualizeaza_cadru_camera(self, frame_bgr):
        self.bridge.sig_cadru.emit(frame_bgr)

    def _slot_actualizeaza_cadru(self, frame_bgr):
        h, w, ch = frame_bgr.shape
        rgb = frame_bgr[:, :, ::-1].copy()
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        pix = QPixmap.fromImage(qimg).scaled(
            self.lbl_camera_preview.width(),
            self.lbl_camera_preview.height(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.lbl_camera_preview.setPixmap(pix)

    def _construieste_interfata(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # === HEADER MUZEAL ===
        header = QFrame()
        header.setObjectName("HeaderBar")
        header.setFixedHeight(60)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 0, 20, 0)
        header_layout.setSpacing(10)

        lbl_titlu = QLabel("heribot")
        lbl_titlu.setObjectName("TitleLabel")
        header_layout.addWidget(lbl_titlu)

        sep_header = QLabel("•")
        sep_header.setStyleSheet("color: #C8963E; font-size: 16px; font-weight: bold;")
        header_layout.addWidget(sep_header)

        lbl_sub = QLabel("GHID PATRIMONIU CULTURAL — BUCOVINA")
        lbl_sub.setObjectName("SubtitleLabel")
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

        self.lbl_robot = QLabel()
        self.lbl_robot.setStyleSheet("font-size: 12px; font-weight: bold; color: #9E9589; padding: 0 6px;")
        header_layout.addWidget(self.lbl_robot)

        self.btn_robot = QPushButton()
        self.btn_robot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_robot.setToolTip("Comută între robotul fizic (ESP32) și modul simulare")
        self.btn_robot.clicked.connect(self._click_comuta_robot)
        header_layout.addWidget(self.btn_robot)

        root_layout.addWidget(header)

        # Bandă ornamentală discretă (motive tradiționale din Bucovina)
        root_layout.addWidget(BrauBucovinaWidget())

        # === CORP PRINCIPAL (3 ZONE REDIMENSIONABILE) ===
        body_widget = QWidget()
        body_layout = QHBoxLayout(body_widget)
        body_layout.setContentsMargins(18, 14, 18, 18)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # --- BARA LATERALĂ STÂNGA ---
        sidebar = QWidget()
        sidebar.setFixedWidth(300)
        left_col = QVBoxLayout(sidebar)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(12)

        # Card Avatar
        avatar_card = QFrame()
        avatar_card.setObjectName("Card")
        avatar_layout = QVBoxLayout(avatar_card)
        avatar_layout.setContentsMargins(16, 14, 16, 14)
        avatar_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.avatar = AvatarWidget()
        avatar_layout.addWidget(self.avatar, alignment=Qt.AlignmentFlag.AlignCenter)

        self.lbl_stare = QLabel("⏳ INIȚIALIZARE...")
        self.lbl_stare.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_stare.setStyleSheet("font-size: 13px; font-weight: bold; color: #C8963E; margin-top: 6px;")
        avatar_layout.addWidget(self.lbl_stare)

        self.lbl_sub_stare = QLabel("Pregătire sistem...")
        self.lbl_sub_stare.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sub_stare.setWordWrap(True)
        self.lbl_sub_stare.setStyleSheet("font-size: 11px; color: #A69D90;")
        avatar_layout.addWidget(self.lbl_sub_stare)

        left_col.addWidget(avatar_card)

        # Card Control Rapid
        ctrl_card = QFrame()
        ctrl_card.setObjectName("Card")
        ctrl_layout = QVBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(16, 14, 16, 14)
        ctrl_layout.setSpacing(8)

        lbl_ctrl = QLabel("PUPITRU DE CONTROL")
        lbl_ctrl.setObjectName("SectionHeader")
        ctrl_layout.addWidget(lbl_ctrl)

        self.btn_mic_ctrl = QPushButton()
        self.btn_mic_ctrl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_ctrl.clicked.connect(self._click_toggle_mic)
        ctrl_layout.addWidget(self.btn_mic_ctrl)

        # Rând dublu: START TUR + STOP VOCE
        row_start_stop = QHBoxLayout()
        row_start_stop.setSpacing(8)

        self.btn_start = QPushButton("▶ START")
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.setStyleSheet(
            "background-color: #2E6F56; color: #F4EFE6; border: 1px solid #3B8D6E;"
        )
        self.btn_start.clicked.connect(self.comanda_start)
        row_start_stop.addWidget(self.btn_start)

        self.btn_stop = QPushButton("■ STOP (Space)")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setStyleSheet(
            "background-color: #8C2D2D; color: #F4EFE6; border: 1px solid #B83B3B;"
        )
        self.btn_stop.clicked.connect(self.comanda_stop)
        row_start_stop.addWidget(self.btn_stop)

        ctrl_layout.addLayout(row_start_stop)

        self.btn_next = QPushButton("URMĂTORUL EXPONAT  →")
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.setStyleSheet(
            "background-color: #1D5B9E; color: #F4EFE6; border: 1px solid #2B72BE;"
        )
        self.btn_next.clicked.connect(self.comanda_urmatorul)
        ctrl_layout.addWidget(self.btn_next)

        self.btn_repeta = QPushButton("↻ REPETĂ PREZENTAREA")
        self.btn_repeta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_repeta.setStyleSheet(
            "background-color: #29241F; color: #E2D9C8; border: 1px solid #3D352E;"
        )
        self.btn_repeta.clicked.connect(self.comanda_repeta)
        ctrl_layout.addWidget(self.btn_repeta)

        lbl_goto = QLabel("SELECȚIE DIRECTĂ EXPONAT")
        lbl_goto.setObjectName("SectionHeader")
        lbl_goto.setContentsMargins(0, 6, 0, 0)
        ctrl_layout.addWidget(lbl_goto)

        self.combo_obj = QComboBox()
        self.combo_obj.setObjectName("ObjCombo")
        self.combo_obj.addItems([
            "1. Bustul lui Ștefan cel Mare (Stânga)",
            "2. Vitrină cu Ouă Încondeiate (Dreapta)",
            "3. Ceramică Neagră de Marginea (Stânga)",
            "4. Scut Cap de Bour & Scoarță (Dreapta)",
            "5. Stâlp Sculptat & Frescă Voroneț (Stânga)",
            "6. Linguri de Lemn & Ulcioare (Dreapta)",
        ])
        self.combo_obj.currentIndexChanged.connect(self._on_select_obiectiv_combo)
        ctrl_layout.addWidget(self.combo_obj)

        left_col.addWidget(ctrl_card)

        # Card Monitor Microfon (Stânga Jos)
        mic_mon_card = QFrame()
        mic_mon_card.setObjectName("Card")
        mic_mon_layout = QVBoxLayout(mic_mon_card)
        mic_mon_layout.setContentsMargins(14, 10, 14, 10)
        mic_mon_layout.setSpacing(4)

        lbl_mon_title = QLabel("MONITOR ACUSTIC (LIVE)")
        lbl_mon_title.setObjectName("SectionHeader")
        mic_mon_layout.addWidget(lbl_mon_title)

        self.lbl_mic_debug = QLabel("Aștept semnal vocal...")
        self.lbl_mic_debug.setWordWrap(True)
        self.lbl_mic_debug.setStyleSheet(
            "font-size: 11px; color: #B8AFA2; background-color: #13110F; "
            "border: 1px solid #2E2924; border-radius: 6px; padding: 6px 8px;"
        )
        self.lbl_mic_debug.setMinimumHeight(54)
        self.lbl_mic_debug.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        mic_mon_layout.addWidget(self.lbl_mic_debug)

        # În mic_mon_card (imediat sub self.lbl_mic_debug):
        self.lbl_camera_preview = QLabel("Flux cameră în așteptare...")
        self.lbl_camera_preview.setFixedHeight(140)
        self.lbl_camera_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_camera_preview.setStyleSheet(
            "font-size: 11px; color: #7C7368; background-color: #13110F; "
            "border: 1px solid #2E2924; border-radius: 6px;"
        )
        mic_mon_layout.addWidget(self.lbl_camera_preview)

        left_col.addWidget(mic_mon_card)
        left_col.addStretch()

        splitter.addWidget(sidebar)

        # --- ZONA CENTRALĂ: SALA EXPOZIȚIONALĂ 3D ---
        card_3d = QFrame()
        card_3d.setObjectName("Card")
        layout_3d = QVBoxLayout(card_3d)
        layout_3d.setContentsMargins(12, 10, 12, 12)
        layout_3d.setSpacing(8)

        header_3d = QHBoxLayout()
        lbl_3d = QLabel("GALERIA MUZEALĂ 3D • VEDERE LIVE")
        lbl_3d.setObjectName("SectionHeader")
        header_3d.addWidget(lbl_3d)
        header_3d.addStretch()

        self.btn_camera_3d = QPushButton("Cameră: Urmărire")
        self.btn_camera_3d.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_camera_3d.setStyleSheet(
            "background-color: #29241F; color: #E2D9C8; border: 1px solid #3D352E; padding: 5px 10px; font-size: 11px;"
        )
        self.btn_camera_3d.clicked.connect(self._click_camera_3d)
        header_3d.addWidget(self.btn_camera_3d)
        layout_3d.addLayout(header_3d)

        self.twin_widget.setMinimumSize(460, 360)
        layout_3d.addWidget(self.twin_widget, stretch=1)
        splitter.addWidget(card_3d)

        # --- PANOUL DREPT: FIȘA EXPONATULUI + CONVERSAȚIE ---
        right_panel = QWidget()
        right_panel.setFixedWidth(430)
        right_col = QVBoxLayout(right_panel)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(12)

        # Card Obiectiv Curent (cu accent lateral Albastru de Voroneț)
        obj_card = QFrame()
        obj_card.setObjectName("ObjCard")
        obj_layout = QVBoxLayout(obj_card)
        obj_layout.setContentsMargins(18, 14, 18, 14)
        obj_layout.setSpacing(6)

        top_obj_row = QHBoxLayout()
        self.lbl_pas = QLabel("EXPONAT 1 / 6")
        self.lbl_pas.setObjectName("ObjStepLabel")
        top_obj_row.addWidget(self.lbl_pas)

        top_obj_row.addStretch()

        self.progress = QProgressBar()
        self.progress.setFixedWidth(160)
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
        chat_layout.setContentsMargins(16, 14, 16, 14)
        chat_layout.setSpacing(10)

        chat_header = QHBoxLayout()
        lbl_jurnal = QLabel("CRONICA DIALOGULUI")
        lbl_jurnal.setObjectName("SectionHeader")
        chat_header.addWidget(lbl_jurnal)

        chat_header.addStretch()

        self.lbl_mod_input = QLabel("Voce + Chat")
        self.lbl_mod_input.setStyleSheet("font-size: 11px; font-weight: bold; color: #52B788;")
        chat_header.addWidget(self.lbl_mod_input)
        chat_layout.addLayout(chat_header)

        self.txt_chat = QTextEdit()
        self.txt_chat.setObjectName("ChatLog")
        self.txt_chat.setReadOnly(True)
        chat_layout.addWidget(self.txt_chat)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        self.entry_intrebare = QLineEdit()
        self.entry_intrebare.setObjectName("ChatInput")
        self.entry_intrebare.setPlaceholderText("Adresează o întrebare ghidului (ex. «Hai la Voroneț»)...")
        self.entry_intrebare.returnPressed.connect(self.trimite_intrebare_scrisa)
        input_row.addWidget(self.entry_intrebare)

        btn_send = QPushButton("Trimite")
        btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_send.setStyleSheet(
            "background-color: #1D5B9E; color: #F4EFE6; border: 1px solid #2B72BE; padding: 9px 18px;"
        )
        btn_send.clicked.connect(self.trimite_intrebare_scrisa)
        input_row.addWidget(btn_send)

        chat_layout.addLayout(input_row)
        right_col.addWidget(chat_card)

        splitter.addWidget(right_panel)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([300, 780, 430])

        body_layout.addWidget(splitter)
        root_layout.addWidget(body_widget)

        self._actualizeaza_stil_butoane_mod()
        self._actualizeaza_stil_butoane_mic()
        self._actualizeaza_stil_buton_robot()
        self._slot_stare_robot(self.robot_real, False, "verificare...")

    def _click_camera_3d(self):
        actual = "ansamblu" if self.btn_camera_3d.text() == "Cameră: Ansamblu" else "urmarire"
        nou = "urmarire" if actual == "ansamblu" else "ansamblu"
        self.twin_widget.seteaza_camera(nou)
        self.btn_camera_3d.setText("Cameră: Urmărire" if nou == "urmarire" else "Cameră: Ansamblu")

    def _configureaza_scurtaturi(self):
        sc_full = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        sc_full.activated.connect(self._toggle_fullscreen)

        sc_stop = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        sc_stop.activated.connect(self._on_space_shortcut)

        sc_next = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        sc_next.activated.connect(self._on_right_shortcut)

        sc_mic = QShortcut(QKeySequence(Qt.Key.Key_M), self)
        sc_mic.activated.connect(self._on_mic_shortcut)

    # --------------------------------------------------------------------------
    # API PUBLIC THREAD-SAFE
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

    def adauga_detectie_mic(self, text: str):
        self.bridge.sig_auzit.emit(text)

    def inchide_din_cod(self):
        QTimer.singleShot(500, self.bridge.sig_inchide.emit)

    # --------------------------------------------------------------------------
    # SLOTS QT
    # --------------------------------------------------------------------------
    def _slot_seteaza_stare(self, stare: str, text_afisat: str, sub_text: str, nivel: float):
        culoare = AvatarWidget.CULORI.get(stare, "#F4EFE6")
        self.lbl_stare.setText(text_afisat)
        self.lbl_stare.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {culoare}; margin-top: 6px;")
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
            html = f'<p style="color:#C8963E; font-style:italic; margin:4px 0 10px 0;">• {mesaj_html}</p>'
        elif tag == "ghid":
            html = (
                f'<p style="margin:4px 0 10px 0;">'
                f'<b style="color:#5FA2E8;">{expeditor}:</b> '
                f'<span style="color:#F4EFE6;">{mesaj_html}</span></p>'
            )
        else:
            html = (
                f'<p style="margin:4px 0 10px 0;">'
                f'<b style="color:#52B788;">{expeditor}:</b> '
                f'<span style="color:#F4EFE6;">{mesaj_html}</span></p>'
            )

        self.txt_chat.append(html)
        scrollbar = self.txt_chat.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _slot_adauga_auzit(self, text: str):
        self._istoric_mic.append(text)
        if len(self._istoric_mic) > 3:
            self._istoric_mic.pop(0)
        self.lbl_mic_debug.setText("\n".join(self._istoric_mic))

    def _slot_actualizeaza_obiectiv(self, obiectiv: dict, index: int, total: int):
        parte = obiectiv.get("parte", "").upper()
        sageata = "◄" if parte == "STÂNGA" else "►"
        self.lbl_pas.setText(f"EXPONAT {index + 1} DIN {total}   •   {sageata} PARTEA {parte}")
        self.progress.setMaximum(total)
        self.progress.setValue(index + 1)
        self.lbl_nume_obj.setText(obiectiv["nume"])
        self.lbl_desc_obj.setText(obiectiv["introducere"])

        self._blocare_semnal_combo = True
        if 0 <= index < self.combo_obj.count():
            self.combo_obj.setCurrentIndex(index)
        self._blocare_semnal_combo = False

    # --------------------------------------------------------------------------
    # ACȚIUNI UTILIZATOR & STIL BUTOANE
    # --------------------------------------------------------------------------
    def _actualizeaza_stil_butoane_mod(self):
        if self.mod_test:
            self.btn_mod.setText("MOD TEST (Local)")
            self.btn_mod.setStyleSheet(
                "background-color: #29241F; color: #C8963E; border: 1px solid #C8963E; padding: 6px 12px;"
            )
        else:
            self.btn_mod.setText("AI LIVE (Mistral / Gemini)")
            self.btn_mod.setStyleSheet(
                "background-color: #1D5B9E; color: #F4EFE6; border: 1px solid #2B72BE; padding: 6px 12px;"
            )

    def _actualizeaza_stil_butoane_mic(self):
        if self.mic_activ:
            self.btn_mic_header.setText("Microfon: ACTIV")
            self.btn_mic_header.setStyleSheet(
                "background-color: #2E6F56; color: #F4EFE6; border: 1px solid #3B8D6E; padding: 6px 12px;"
            )
            self.btn_mic_ctrl.setText("MICROFON: ACTIV (M)")
            self.btn_mic_ctrl.setStyleSheet(
                "background-color: #2E6F56; color: #F4EFE6; border: 1px solid #3B8D6E;"
            )
            self.lbl_mod_input.setText("Voce + Chat")
            self.lbl_mod_input.setStyleSheet("font-size: 11px; font-weight: bold; color: #52B788;")
        else:
            self.btn_mic_header.setText("Microfon: OPRIT")
            self.btn_mic_header.setStyleSheet(
                "background-color: #29241F; color: #9E9589; border: 1px solid #3D352E; padding: 6px 12px;"
            )
            self.btn_mic_ctrl.setText("MICROFON: OPRIT (M)")
            self.btn_mic_ctrl.setStyleSheet(
                "background-color: #29241F; color: #9E9589; border: 1px solid #3D352E;"
            )
            self.lbl_mod_input.setText("Exclusiv Chat")
            self.lbl_mod_input.setStyleSheet("font-size: 11px; font-weight: bold; color: #C8963E;")

    def _click_comuta_mod(self):
        self.mod_test = self.on_comuta_mod()
        self._actualizeaza_stil_butoane_mod()

    def seteaza_stare_robot(self, robot_real: bool, conectat: bool, detaliu: str = ""):
        self.bridge.sig_robot.emit(robot_real, conectat, detaliu)

    def _slot_stare_robot(self, robot_real: bool, conectat: bool, detaliu: str):
        if not robot_real:
            self.lbl_robot.setText("SIMULARE")
            self.lbl_robot.setStyleSheet("font-size: 11px; font-weight: bold; color: #9E9589; padding: 0 4px;")
        elif conectat:
            self.lbl_robot.setText(f"● CONECTAT{detaliu}")
            self.lbl_robot.setStyleSheet("font-size: 11px; font-weight: bold; color: #52B788; padding: 0 4px;")
        else:
            self.lbl_robot.setText("○ DECONECTAT")
            self.lbl_robot.setStyleSheet("font-size: 11px; font-weight: bold; color: #D9534F; padding: 0 4px;")

    def _actualizeaza_stil_buton_robot(self):
        if self.robot_real:
            self.btn_robot.setText("Robot: REAL")
            self.btn_robot.setStyleSheet(
                "background-color: #1D5B9E; color: #F4EFE6; border: 1px solid #2B72BE; padding: 6px 12px;"
            )
        else:
            self.btn_robot.setText("Robot: SIMULARE")
            self.btn_robot.setStyleSheet(
                "background-color: #29241F; color: #E2D9C8; border: 1px solid #3D352E; padding: 6px 12px;"
            )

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
        self.comenzi_ui.put(("START", ""))

    def comanda_stop(self):
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.seteaza_stare("INTRERUPT", "OPRIT MANUAL", "Redare oprită")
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