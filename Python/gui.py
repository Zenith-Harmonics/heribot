import base64
import math
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk

from config import CALE_PREVIEW_3D


class HeribotGUI:
    BG_MAIN = "#0F172A"
    BG_CARD = "#1E293B"
    BG_INPUT = "#0B1120"
    TEXT_PRIMARY = "#F8FAFC"
    TEXT_MUTED = "#94A3B8"
    ACCENT_BLUE = "#38BDF8"
    ACCENT_GREEN = "#34D399"
    ACCENT_LIME = "#A3E635"    # Când utilizatorul vorbește activ
    ACCENT_AMBER = "#FBBF24"
    ACCENT_RED = "#F87171"
    ACCENT_MUTED = "#64748B"   # Microfon oprit (Mod doar chat)

    def __init__(
        self,
        root: tk.Tk,
        comenzi_ui: queue.Queue,
        oprire_voce_event: threading.Event,
        inchide_app_event: threading.Event,
        on_opreste_audio_fn,
        on_comuta_mod_fn,
        on_toggle_mic_fn,
        mod_test_initial: bool = True,
        mic_activ_initial: bool = True,
        on_stare_3d_fn=None,
        on_camera_3d_fn=None,
    ):
        self.root = root
        self.comenzi_ui = comenzi_ui
        self.oprire_voce_event = oprire_voce_event
        self.inchide_app_event = inchide_app_event
        self.on_opreste_audio = on_opreste_audio_fn
        self.on_comuta_mod = on_comuta_mod_fn
        self.on_toggle_mic = on_toggle_mic_fn
        # Callback-uri către digital twin-ul 3D live (setate de controller după creare)
        self.on_stare_3d = on_stare_3d_fn
        self.on_camera_3d = on_camera_3d_fn
        self.camera_3d = "urmarire"

        self.mod_test = mod_test_initial
        self.mic_activ = mic_activ_initial

        # Stări posibile: INIT, CALIBRARE, ASCULTA, CAPTEAZA_VOCE, PROCESEAZA, VORBESTE, INTRERUPT, MUT
        self.stare_curenta = "INIT"
        self.anim_phase = 0.0
        self.nivel_audio = 0.0  # 0.0 -> 1.0 pentru vizualizarea vocii utilizatorului

        self.root.title("heribot — Ghid Muzeal AI")
        self.root.geometry("980x680")
        self.root.minsize(840, 580)
        self.root.configure(bg=self.BG_MAIN)

        self._construieste_interfata()

        self.root.bind("<space>", self._on_space_shortcut)
        self.root.bind("<Right>", lambda e: self.comanda_urmatorul())
        self.root.bind("<m>", self._on_mic_shortcut)
        self.root.protocol("WM_DELETE_WINDOW", self._la_inchidere)

        self._animeaza_avatar()

    def _construieste_interfata(self):
        # === HEADER ===
        header = tk.Frame(self.root, bg=self.BG_CARD, height=64, padx=20)
        header.pack(fill=tk.X, side=tk.TOP)
        header.pack_propagate(False)

        tk.Label(
            header,
            text="🤖 heribot",
            font=("Segoe UI", 16, "bold"),
            fg=self.TEXT_PRIMARY,
            bg=self.BG_CARD,
        ).pack(side=tk.LEFT)

        tk.Label(
            header,
            text="Ghid Patrimoniu Cultural — Bucovina",
            font=("Segoe UI", 11),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(side=tk.LEFT, padx=(12, 0))

        # Buton comutare Mod Test / Mod Real
        self.btn_mod = tk.Button(
            header,
            text=self._text_buton_mod(),
            font=("Segoe UI", 9, "bold"),
            fg=self.BG_MAIN,
            bg=self.ACCENT_AMBER if self.mod_test else self.ACCENT_GREEN,
            activebackground=self.TEXT_PRIMARY,
            relief=tk.FLAT,
            padx=12,
            pady=5,
            cursor="hand2",
            command=self._click_comuta_mod,
        )
        self.btn_mod.pack(side=tk.RIGHT, pady=14)

        # Buton Toggle Microfon în Header (accesibil instant)
        self.btn_mic_header = tk.Button(
            header,
            text=self._text_buton_mic(),
            font=("Segoe UI", 9, "bold"),
            fg=self.BG_MAIN if self.mic_activ else self.TEXT_PRIMARY,
            bg=self.ACCENT_GREEN if self.mic_activ else "#475569",
            activebackground=self.TEXT_PRIMARY,
            relief=tk.FLAT,
            padx=12,
            pady=5,
            cursor="hand2",
            command=self._click_toggle_mic,
        )
        self.btn_mic_header.pack(side=tk.RIGHT, pady=14, padx=(0, 10))

        # === CORP PRINCIPAL (tab-uri: panoul ghidului + digital twin 3D) ===
        stil = ttk.Style()
        stil.theme_use("clam")
        stil.configure("TNotebook", background=self.BG_MAIN, borderwidth=0)
        stil.configure(
            "TNotebook.Tab",
            background=self.BG_CARD,
            foreground=self.TEXT_MUTED,
            font=("Segoe UI", 10, "bold"),
            padding=(16, 8),
        )
        stil.map(
            "TNotebook.Tab",
            background=[("selected", self.BG_CARD)],
            foreground=[("selected", self.ACCENT_BLUE)],
        )
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        tab_principal = tk.Frame(self.notebook, bg=self.BG_MAIN)
        self.notebook.add(tab_principal, text="🎛️ PANOU GHID")
        body = tk.Frame(tab_principal, bg=self.BG_MAIN, padx=20, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        self._construieste_tab_3d()

        # --- COLOANA STÂNGĂ ---
        left_col = tk.Frame(body, bg=self.BG_MAIN, width=320)
        left_col.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 16))
        left_col.pack_propagate(False)

        avatar_card = tk.Frame(left_col, bg=self.BG_CARD, padx=16, pady=14)
        avatar_card.pack(fill=tk.X)

        self.canvas_avatar = tk.Canvas(
            avatar_card,
            width=260,
            height=180,
            bg=self.BG_INPUT,
            highlightthickness=3,
            highlightbackground=self.ACCENT_BLUE,
        )
        self.canvas_avatar.pack()

        # Badge Stare (mare și clar)
        self.lbl_stare = tk.Label(
            avatar_card,
            text="⏳ INIȚIALIZARE...",
            font=("Segoe UI", 11, "bold"),
            fg=self.ACCENT_AMBER,
            bg=self.BG_CARD,
            pady=8,
        )
        self.lbl_stare.pack()

        # Sub-indicator pentru detecția vocii utilizatorului / mod chat
        self.lbl_sub_stare = tk.Label(
            avatar_card,
            text="Pregătire sistem...",
            font=("Segoe UI", 9),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        )
        self.lbl_sub_stare.pack()

        ctrl_card = tk.Frame(left_col, bg=self.BG_CARD, padx=16, pady=14)
        ctrl_card.pack(fill=tk.BOTH, expand=True, pady=(14, 0))

        tk.Label(
            ctrl_card,
            text="CONTROL RAPID",
            font=("Segoe UI", 9, "bold"),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        self.btn_mic_ctrl = tk.Button(
            ctrl_card,
            text="🎤 MICROFON: ACTIV (M)",
            font=("Segoe UI", 10, "bold"),
            fg=self.BG_MAIN,
            bg=self.ACCENT_GREEN,
            relief=tk.FLAT,
            pady=9,
            cursor="hand2",
            command=self._click_toggle_mic,
        )
        self.btn_mic_ctrl.pack(fill=tk.X, pady=(0, 8))

        tk.Button(
            ctrl_card,
            text="✋ STOP VOCE (Space)",
            font=("Segoe UI", 10, "bold"),
            fg=self.BG_MAIN,
            bg=self.ACCENT_RED,
            relief=tk.FLAT,
            pady=9,
            cursor="hand2",
            command=self.comanda_stop,
        ).pack(fill=tk.X, pady=(0, 8))

        tk.Button(
            ctrl_card,
            text="➡️ URMĂTORUL OBIECTIV (→)",
            font=("Segoe UI", 10, "bold"),
            fg=self.BG_MAIN,
            bg=self.ACCENT_BLUE,
            relief=tk.FLAT,
            pady=9,
            cursor="hand2",
            command=self.comanda_urmatorul,
        ).pack(fill=tk.X, pady=(0, 8))

        tk.Button(
            ctrl_card,
            text="🔁 REPETĂ PREZENTAREA",
            font=("Segoe UI", 10, "bold"),
            fg=self.TEXT_PRIMARY,
            bg="#334155",
            relief=tk.FLAT,
            pady=8,
            cursor="hand2",
            command=self.comanda_repeta,
        ).pack(fill=tk.X)

        # --- COLOANA DREAPTĂ ---
        right_col = tk.Frame(body, bg=self.BG_MAIN)
        right_col.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        obj_card = tk.Frame(right_col, bg=self.BG_CARD, padx=18, pady=14)
        obj_card.pack(fill=tk.X)

        top_obj_row = tk.Frame(obj_card, bg=self.BG_CARD)
        top_obj_row.pack(fill=tk.X)

        self.lbl_pas = tk.Label(
            top_obj_row,
            text="OBIECTIV 1 / 4",
            font=("Segoe UI", 9, "bold"),
            fg=self.ACCENT_BLUE,
            bg=self.BG_CARD,
        )
        self.lbl_pas.pack(side=tk.LEFT)

        self.progress = ttk.Progressbar(
            top_obj_row, orient=tk.HORIZONTAL, length=160, mode="determinate"
        )
        self.progress.pack(side=tk.RIGHT)

        self.lbl_nume_obj = tk.Label(
            obj_card,
            text="",
            font=("Segoe UI", 15, "bold"),
            fg=self.TEXT_PRIMARY,
            bg=self.BG_CARD,
            anchor="w",
            pady=4,
        )
        self.lbl_nume_obj.pack(fill=tk.X)

        self.lbl_desc_obj = tk.Label(
            obj_card,
            text="",
            font=("Segoe UI", 10),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
            wraplength=560,
            justify=tk.LEFT,
            anchor="w",
        )
        self.lbl_desc_obj.pack(fill=tk.X)

        chat_card = tk.Frame(right_col, bg=self.BG_CARD, padx=16, pady=14)
        chat_card.pack(fill=tk.BOTH, expand=True, pady=(14, 0))

        chat_header = tk.Frame(chat_card, bg=self.BG_CARD)
        chat_header.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            chat_header,
            text="JURNAL CONVERSAȚIE LIVE",
            font=("Segoe UI", 9, "bold"),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
        ).pack(side=tk.LEFT)

        self.lbl_mod_input = tk.Label(
            chat_header,
            text="Mod: Voce + Chat",
            font=("Segoe UI", 9, "bold"),
            fg=self.ACCENT_GREEN,
            bg=self.BG_CARD,
        )
        self.lbl_mod_input.pack(side=tk.RIGHT)

        text_frame = tk.Frame(chat_card, bg=self.BG_INPUT)
        text_frame.pack(fill=tk.BOTH, expand=True)

        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.txt_chat = tk.Text(
            text_frame,
            bg=self.BG_INPUT,
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 10),
            wrap=tk.WORD,
            relief=tk.FLAT,
            padx=12,
            pady=10,
            state=tk.DISABLED,
            yscrollcommand=scrollbar.set,
        )
        self.txt_chat.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=self.txt_chat.yview)

        self.txt_chat.tag_config("ghid", foreground=self.ACCENT_BLUE, font=("Segoe UI", 10, "bold"))
        self.txt_chat.tag_config("user", foreground=self.ACCENT_GREEN, font=("Segoe UI", 10, "bold"))
        self.txt_chat.tag_config("sys", foreground=self.ACCENT_AMBER, font=("Segoe UI", 9, "italic"))

        input_frame = tk.Frame(chat_card, bg=self.BG_CARD, pady=10)
        input_frame.pack(fill=tk.X, side=tk.BOTTOM)

        self.entry_intrebare = tk.Entry(
            input_frame,
            bg=self.BG_INPUT,
            fg=self.TEXT_PRIMARY,
            insertbackground=self.TEXT_PRIMARY,
            font=("Segoe UI", 11),
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#334155",
            highlightcolor=self.ACCENT_GREEN,
        )
        self.entry_intrebare.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=8, padx=(0, 10))
        self.entry_intrebare.bind("<Return>", lambda e: self.trimite_intrebare_scrisa())

        tk.Button(
            input_frame,
            text="Trimite",
            font=("Segoe UI", 10, "bold"),
            fg=self.BG_MAIN,
            bg=self.ACCENT_GREEN,
            relief=tk.FLAT,
            padx=16,
            pady=6,
            cursor="hand2",
            command=self.trimite_intrebare_scrisa,
        ).pack(side=tk.RIGHT)

    def _construieste_tab_3d(self):
        """Tab-ul cu digital twin-ul 3D: afișează ultimul snapshot randat de Blender."""
        tab_3d = tk.Frame(self.notebook, bg=self.BG_MAIN)
        self.notebook.add(tab_3d, text="🗺️ MUZEU 3D")

        card = tk.Frame(tab_3d, bg=self.BG_CARD, padx=18, pady=14)
        card.pack(fill=tk.BOTH, expand=True, padx=20, pady=16)

        header_3d = tk.Frame(card, bg=self.BG_CARD)
        header_3d.pack(fill=tk.X)

        tk.Label(
            header_3d,
            text="DIGITAL TWIN 3D — LIVE",
            font=("Segoe UI", 9, "bold"),
            fg=self.TEXT_MUTED,
            bg=self.BG_CARD,
            anchor="w",
        ).pack(side=tk.LEFT)

        self.btn_camera_3d = tk.Button(
            header_3d,
            text="🎥 Cameră: Urmărire robot",
            font=("Segoe UI", 9, "bold"),
            fg=self.BG_MAIN,
            bg=self.ACCENT_BLUE,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._click_camera_3d,
        )
        self.btn_camera_3d.pack(side=tk.RIGHT)

        self.lbl_stare_3d = tk.Label(
            card,
            text="Se conectează la twin-ul 3D...",
            font=("Segoe UI", 10),
            fg=self.ACCENT_AMBER,
            bg=self.BG_CARD,
            anchor="w",
            pady=6,
        )
        self.lbl_stare_3d.pack(fill=tk.X)

        self.lbl_imagine_3d = tk.Label(
            card,
            bg=self.BG_INPUT,
            text="🤖",
            font=("Segoe UI", 40),
            fg=self.TEXT_MUTED,
        )
        self.lbl_imagine_3d.pack(fill=tk.BOTH, expand=True)

        # Referință păstrată împotriva garbage collection-ului (PhotoImage trebuie să „trăiască”)
        self._foto_3d: tk.PhotoImage | None = None

        # La pornire arătăm vederea de ansamblu a muzeului, dacă previzualizarea există
        if os.path.exists(CALE_PREVIEW_3D):
            self._incarca_imagine_3d(CALE_PREVIEW_3D)
            self.lbl_stare_3d.config(
                text="Vedere de ansamblu. La fiecare obiectiv apare poziția curentă a robotului.",
                fg=self.TEXT_MUTED,
            )

    def afiseaza_frame_3d(self, date_png: bytes):
        """
        Apelabil din thread-ul receptor al twin-ului (DigitalTwin3D.on_frame):
        afișează în tab-ul 3D un frame live randat de Blender.
        """

        def _update():
            try:
                foto = tk.PhotoImage(data=base64.b64encode(date_png))
            except tk.TclError:
                return
            self._foto_3d = foto  # referință păstrată împotriva GC
            self.lbl_imagine_3d.config(image=foto, text="")

        self.root.after(0, _update)

    def _click_camera_3d(self):
        """Comută camera twin-ului între urmărire robot și vedere de ansamblu."""
        self.camera_3d = "ansamblu" if self.camera_3d == "urmarire" else "urmarire"
        self.btn_camera_3d.config(
            text="🎥 Cameră: Ansamblu" if self.camera_3d == "ansamblu" else "🎥 Cameră: Urmărire robot"
        )
        if self.on_camera_3d:
            self.on_camera_3d(self.camera_3d)

    def _incarca_imagine_3d(self, cale: str) -> bool:
        """Încarcă un PNG de pe disc în tab-ul 3D; returnează False dacă nu poate fi citit."""
        try:
            foto = tk.PhotoImage(file=cale)
        except tk.TclError:
            return False
        self._foto_3d = foto
        self.lbl_imagine_3d.config(image=foto, text="")
        return True

    def _animeaza_avatar(self):
        if self.inchide_app_event.is_set():
            return

        c = self.canvas_avatar
        c.delete("all")
        self.anim_phase += 0.28

        culori = {
            "INIT": self.ACCENT_AMBER,
            "CALIBRARE": self.ACCENT_AMBER,
            "ASCULTA": self.ACCENT_GREEN,
            "CAPTEAZA_VOCE": self.ACCENT_LIME,
            "PROCESEAZA": self.ACCENT_AMBER,
            "VORBESTE": self.ACCENT_BLUE,
            "INTRERUPT": self.ACCENT_RED,
            "MUT": self.ACCENT_MUTED,
        }
        culoare = culori.get(self.stare_curenta, self.ACCENT_BLUE)
        c.configure(highlightbackground=culoare)

        # Clipire periodică
        clipeste = (int(self.anim_phase * 10) % 45) == 0
        inaltime_ochi = 4 if clipeste else (36 if self.stare_curenta == "CAPTEAZA_VOCE" else 30)

        # Ochi stâng & drept (mai mari/atenți când captează vocea utilizatorului)
        c.create_oval(68, 60 - inaltime_ochi // 2, 104, 60 + inaltime_ochi // 2, fill=culoare, outline="")
        c.create_oval(156, 60 - inaltime_ochi // 2, 192, 60 + inaltime_ochi // 2, fill=culoare, outline="")

        # Gură / Vizualizator audio
        if self.stare_curenta == "VORBESTE":
            for i in range(-3, 4):
                x = 130 + i * 14
                amp = 8 + abs(math.sin(self.anim_phase + i * 0.8)) * 22
                c.create_line(x, 128 - amp, x, 128 + amp, fill=culoare, width=5, capstyle=tk.ROUND)

        elif self.stare_curenta == "CAPTEAZA_VOCE":
            # Bare reactive la vocea utilizatorului (arată clar că te aude acum!)
            nivel = max(0.35, self.nivel_audio)
            for i in range(-4, 5):
                x = 130 + i * 13
                factor = 1.0 - (abs(i) * 0.14)
                amp = (10 + abs(math.sin(self.anim_phase * 1.4 + i * 0.7)) * 24) * nivel * factor
                c.create_line(x, 128 - amp, x, 128 + amp, fill=culoare, width=5, capstyle=tk.ROUND)

        elif self.stare_curenta == "ASCULTA":
            # Cercuri concentrice pulsând (radar de ascultare activ)
            r1 = 10 + math.sin(self.anim_phase * 0.7) * 4
            r2 = 18 + math.sin(self.anim_phase * 0.7) * 5
            c.create_oval(130 - r1, 128 - r1, 130 + r1, 128 + r1, fill=culoare, outline="")
            c.create_oval(130 - r2, 128 - r2, 130 + r2, 128 + r2, outline=culoare, width=2)

        elif self.stare_curenta == "PROCESEAZA":
            for i in range(-1, 2):
                dy = math.sin(self.anim_phase + i) * 6
                c.create_oval(126 + i * 20, 124 + dy, 134 + i * 20, 132 + dy, fill=culoare, outline="")

        elif self.stare_curenta == "MUT":
            # Linie dreaptă + simbol mic de microfon oprit
            c.create_line(102, 128, 158, 128, fill=culoare, width=4, capstyle=tk.ROUND)
            c.create_text(130, 156, text="DOAR CHAT", fill=culoare, font=("Segoe UI", 8, "bold"))

        else:
            c.create_arc(100, 110, 160, 140, start=190, extent=160, style=tk.ARC, outline=culoare, width=3)

        self.root.after(45, self._animeaza_avatar)

    def seteaza_stare(self, stare: str, text_afisat: str, sub_text: str = "", nivel: float = 0.0):
        self.stare_curenta = stare
        self.nivel_audio = nivel
        culori = {
            "INIT": self.ACCENT_AMBER,
            "CALIBRARE": self.ACCENT_AMBER,
            "ASCULTA": self.ACCENT_GREEN,
            "CAPTEAZA_VOCE": self.ACCENT_LIME,
            "PROCESEAZA": self.ACCENT_AMBER,
            "VORBESTE": self.ACCENT_BLUE,
            "INTRERUPT": self.ACCENT_RED,
            "MUT": self.ACCENT_MUTED,
        }

        # Reflectăm starea și în digital twin-ul 3D live (apel thread-safe)
        if self.on_stare_3d:
            self.on_stare_3d(stare, nivel)

        def _update():
            self.lbl_stare.config(text=text_afisat, fg=culori.get(stare, self.TEXT_PRIMARY))
            self.lbl_stare_3d.config(text=text_afisat, fg=culori.get(stare, self.TEXT_PRIMARY))
            if sub_text:
                self.lbl_sub_stare.config(text=sub_text)

        self.root.after(0, _update)

    def seteaza_nivel_audio(self, nivel: float):
        """Actualizează nivelul audio curent (0..1) și îl transmite twin-ului 3D live."""
        self.nivel_audio = nivel
        if self.on_stare_3d:
            self.on_stare_3d(self.stare_curenta, nivel)

    def adauga_log(self, expeditor: str, mesaj: str, tag: str = "sys"):
        def _insert():
            self.txt_chat.config(state=tk.NORMAL)
            if tag == "sys":
                self.txt_chat.insert(tk.END, f"• {mesaj}\n\n", "sys")
            else:
                self.txt_chat.insert(tk.END, f"{expeditor}: ", tag)
                self.txt_chat.insert(tk.END, f"{mesaj}\n\n")
            self.txt_chat.see(tk.END)
            self.txt_chat.config(state=tk.DISABLED)

        self.root.after(0, _insert)

    def actualizeaza_obiectiv(self, obiectiv: dict, index: int, total: int):
        def _update():
            parte = obiectiv.get("parte", "").upper()
            sageata = "⬅️" if parte == "STÂNGA" else "➡️"
            self.lbl_pas.config(text=f"OBIECTIV {index + 1} / {total}   •   {sageata} PARTEA {parte}")
            self.progress["value"] = ((index + 1) / total) * 100
            self.lbl_nume_obj.config(text=obiectiv["nume"])
            self.lbl_desc_obj.config(text=obiectiv["introducere"])

        self.root.after(0, _update)

    def _text_buton_mod(self) -> str:
        return "🧪 MOD TEST (Local)" if self.mod_test else "✨ MOD GEMINI (Live)"

    def _text_buton_mic(self) -> str:
        return "🎤 Microfon: PORNIT" if self.mic_activ else "🔇 Microfon: OPRIT (Doar Chat)"

    def _actualizeaza_stil_butoane_mic(self):
        if self.mic_activ:
            self.btn_mic_header.config(
                text="🎤 Microfon: PORNIT",
                fg=self.BG_MAIN,
                bg=self.ACCENT_GREEN,
            )
            self.btn_mic_ctrl.config(
                text="🎤 MICROFON: ACTIV (M)",
                fg=self.BG_MAIN,
                bg=self.ACCENT_GREEN,
            )
            self.lbl_mod_input.config(text="Mod: Voce + Chat", fg=self.ACCENT_GREEN)
        else:
            self.btn_mic_header.config(
                text="🔇 Microfon: OPRIT (Doar Chat)",
                fg=self.TEXT_PRIMARY,
                bg="#475569",
            )
            self.btn_mic_ctrl.config(
                text="🔇 MICROFON: OPRIT (M)",
                fg=self.TEXT_PRIMARY,
                bg="#475569",
            )
            self.lbl_mod_input.config(text="Mod: Exclusiv Chat", fg=self.ACCENT_AMBER)

    def _click_comuta_mod(self):
        self.mod_test = self.on_comuta_mod()
        self.btn_mod.config(
            text=self._text_buton_mod(),
            bg=self.ACCENT_AMBER if self.mod_test else self.ACCENT_GREEN,
        )

    def _click_toggle_mic(self):
        self.mic_activ = self.on_toggle_mic()
        self._actualizeaza_stil_butoane_mic()
        if not self.mic_activ:
            # Mutăm focusul pe caseta de chat ca să poți tasta imediat
            self.entry_intrebare.focus_set()

    def _on_space_shortcut(self, event):
        if self.root.focus_get() != self.entry_intrebare:
            self.comanda_stop()

    def _on_mic_shortcut(self, event):
        if self.root.focus_get() != self.entry_intrebare:
            self._click_toggle_mic()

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
        text = self.entry_intrebare.get().strip()
        if not text:
            return
        self.entry_intrebare.delete(0, tk.END)
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.comenzi_ui.put(("TEXT_QUERY", text))

    def inchide_din_cod(self):
        self.root.after(500, self._la_inchidere)

    def _la_inchidere(self):
        self.inchide_app_event.set()
        self.oprire_voce_event.set()
        self.on_opreste_audio()
        self.root.destroy()