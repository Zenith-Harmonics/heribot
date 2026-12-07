import io
import math
import time
import queue
import struct
import threading
import re
from typing import Iterable
import speech_recognition as sr
import sys
from PySide6.QtWidgets import QApplication

from config import (
    MOD_TEST_INITIAL,
    MISTRAL_API_KEY,
    GEMINI_API_KEY,
    CUVINTE_INTRERUPERE,
    COMENZI_NEXT,
    COMENZI_STOP_TUR,
    COMENZI_START,
    ROBOT_FIZIC_ACTIV,
    ESP32_URL,
)

from obiective import ManagerTraseu
from ai_client import AssistantAI
from audio_engine import MotorVocal, TOATE_REPLICILE_CONECTOR
from gui import HeribotGUI
from robot_hardware import RobotFizic, DISTANTE_OBIECTIVE



def calculeaza_rms(raw_bytes: bytes) -> float:
    count = len(raw_bytes) // 2
    if count == 0:
        return 0.0
    shorts = struct.unpack(f"<{count}h", raw_bytes[: count * 2])
    sum_squares = sum(s * s for s in shorts)
    return math.sqrt(sum_squares / count)


class HeribotController:
    def __init__(self):
        self.traseu = ManagerTraseu()
        self.motor_vocal = MotorVocal()
        self.ai = AssistantAI(self.traseu, MOD_TEST_INITIAL)

        self.comenzi_ui: queue.Queue[tuple[str, str]] = queue.Queue()
        self.oprire_voce_event = threading.Event()
        self.inchide_app_event = threading.Event()

        self.mic_activ_event = threading.Event()
        self.mic_activ_event.set()
        self.necesita_recalibrare = False

        # Modul implicit: ROBOT REAL (turul nu pornește fără robot conectat);
        # comutarea pe SIMULARE se face din toggle-ul din headerul GUI.
        self.robot_real = ROBOT_FIZIC_ACTIV

        self.gui = HeribotGUI(
            comenzi_ui=self.comenzi_ui,
            oprire_voce_event=self.oprire_voce_event,
            inchide_app_event=self.inchide_app_event,
            on_opreste_audio_fn=self.motor_vocal.opreste,
            on_comuta_mod_fn=self._comuta_mod_ai,
            on_toggle_mic_fn=self._toggle_microfon,
            on_comuta_robot_fn=self._comuta_robot,
            mod_test_initial=self.ai.mod_test,
            mic_activ_initial=True,
            robot_real_initial=self.robot_real,
        )

        self.gui.actualizeaza_obiectiv(
            self.traseu.obtine_curent(),
            self.traseu.index_curent,
            self.traseu.total,
        )

        # Digital twin 3D live: widget OpenGL încorporat în tab-ul „Muzeu 3D” din GUI
        self.twin_3d = self.gui.twin_widget
        self.gui.on_stare_3d = self.twin_3d.seteaza_stare
        self.twin_3d.actualizeaza_obiectiv(
            self.traseu.obtine_curent(),
            self.traseu.index_curent,
            self.traseu.total,
        )

        # Robot fizic (ESP32 → Arduino): activ în modul ROBOT REAL (implicit).
        # La pornire resetăm odometria și începem telemetria + monitorizarea
        # conexiunii; deplasarea propriu-zisă se trimite la fiecare schimbare de
        # obiectiv (NEXT / NAV).
        self.robot = RobotFizic(
            on_log=self.gui.adauga_log,
            on_pozitie=self._on_robot_telemetrie,
            on_rotatie=self._on_rotatie_estimata,
            activ=self.robot_real,
        )
        self._robot_conectat_ultim: bool | None = None
        self._start_blocat_anuntat = False  # anunțăm vocal/log blocarea doar o dată per episod
        self._heading_estimat = 0.0  # heading cumulat din virajele comandate (fără heading în telemetrie)
        if self.robot.activ:
            self.robot.reset_odometrie()
            self._heading_estimat = 0.0
            self.robot.porneste_telemetrie()
        self.gui.seteaza_stare_robot(
            self.robot_real, self.robot.conectat, f" ({self.robot.adresa})" if self.robot_real else ""
        )
        threading.Thread(target=self._bucla_conexiune_robot, daemon=True, name="robot-conexiune").start()
        threading.Thread(target=self._worker_principal, daemon=True).start()

    def _on_rotatie_estimata(self, grade: float):
        """Cu firmware-ul original nu avem heading în telemetrie — twin-ul primește
        unghiul COMANDAT (cumulat), rotit progresiv; simularea urmărește comenzile fizicului."""
        self._heading_estimat = (self._heading_estimat + grade) % 360
        self.gui.twin_widget.seteaza_heading(self._heading_estimat)

    def _comuta_robot(self) -> bool:
        """
        Toggle din GUI între robot real și simulare. Returnează noul mod
        (True = robot real). În mod real, turul poate porni doar dacă ESP32 răspunde.
        """
        self.robot_real = not self.robot_real
        self._start_blocat_anuntat = False
        conectat = self.robot.seteaza_activ(self.robot_real)
        if self.robot_real:
            if conectat:
                self.robot.reset_odometrie()
                self._heading_estimat = 0.0
                self.robot.porneste_telemetrie()
            self.gui.seteaza_stare_robot(True, conectat, f" ({self.robot.adresa})")
            self.gui.adauga_log(
                "Sistem",
                f"Mod ROBOT REAL — {'conectat la ' + self.robot.adresa if conectat else 'NU răspunde la ' + self.robot.adresa + ' (turul nu va porni până nu se conectează)'}",
                "sys",
            )
        else:
            self.gui.seteaza_stare_robot(False, False, "")
            self.gui.adauga_log("Sistem", "Mod SIMULARE — robotul fizic nu este folosit, doar twin-ul 3D.", "sys")
        return self.robot_real

    @staticmethod
    def _rezolva_ip(url: str) -> str:
        """Extrage host-ul din URL și încearcă rezoluția DNS (pt. mesajul de deconectare)."""
        import socket
        from urllib.parse import urlparse

        host = urlparse(url).hostname or ""
        try:
            return socket.gethostbyname(host)
        except OSError:
            return ""

    def _bucla_conexiune_robot(self):
        """Thread care verifică periodic dacă robotul fizic răspunde și afișează în header."""
        while not self.inchide_app_event.is_set():
            if self.robot_real and self.robot.activ:
                conectat = self.robot.este_conectat()
                if conectat != self._robot_conectat_ultim:
                    self._robot_conectat_ultim = conectat
                    self.gui.seteaza_stare_robot(True, conectat, f" ({self.robot.adresa})")
                    if conectat:
                        self.gui.adauga_log(
                            "Sistem",
                            f"Robot fizic conectat la {self.robot.adresa}",
                            "sys",
                        )
                    else:
                        ip = self._rezolva_ip(self.robot.adresa)
                        self.gui.adauga_log(
                            "Sistem",
                            f"Robot fizic deconectat de la {self.robot.adresa}"
                            + (f" (IP rezolvat: {ip})" if ip else "")
                            + " — verifică că ESP32 e pornit și în aceeași rețea WiFi; "
                              "dacă i s-a schimbat IP-ul, setează HERIBOT_ESP32_URL în .env. "
                              "Sau comută pe SIMULARE din header.",
                            "sys",
                        )
            time.sleep(2.0)

    def _poate_porni_turul(self) -> bool:
        """Poarta de start: în mod ROBOT REAL, turul pornește doar cu robotul conectat."""
        if self.robot_real and not self.robot.este_conectat():
            if not self._start_blocat_anuntat:
                # Anunțăm o singură dată per episod (log + răspuns vocal), ca să nu spamăm
                # dacă utilizatorul repetă «start» cât timp robotul e deconectat.
                self._start_blocat_anuntat = True
                self.gui.adauga_log(
                    "Sistem",
                    f"Robotul fizic NU răspunde la {ESP32_URL} — pornește robotul sau comută pe SIMULARE (butonul 🤖 din header), apoi spune «start».",
                    "sys",
                )
                self._vorbeste_simplu(
                    "Robotul fizic nu este conectat. Pornește robotul sau comută pe mod simulare, apoi spune din nou start."
                )
                self.gui.seteaza_stare(
                    "ASTEAPTA_START",
                    "▶️ ASTEAPT STARTUL TURULUI",
                    f"🤖 robot deconectat ({self.robot.adresa}) — comută pe SIMULARE sau conectează robotul",
                )
            return False
        self._start_blocat_anuntat = False
        return True

    def _on_robot_telemetrie(self, distanta_m: float, stare_robot: str, event: str = "", heading_deg=None):
        """
        Sincronizare digital twin ↔ robot fizic: poziția (odometrie) și orientarea
        (heading din diferențialul de encodere) vin din telemetria ESP32 prin
        /events (SSE) + /status — sursa de adevăr; simularea respectă fizicul.
        """
        self.gui.twin_widget.seteaza_distanta(distanta_m)
        if heading_deg is not None:
            self.gui.twin_widget.seteaza_heading(heading_deg)
        if stare_robot == "MOVING_DIST":
            self.gui.seteaza_stare(
                "DEPLASARE", "🚶 ROBOTUL SE DEPLASEAZĂ...", f"distanță parcursă: {distanta_m:.2f} m"
            )
        elif stare_robot == "OBSTACLE_WAIT":
            self.gui.seteaza_stare(
                "INTRERUPT", "⚠️ OBSTACOL ÎN FAȚĂ", f"aștept eliberarea — poziție {distanta_m:.2f} m"
            )
        elif stare_robot == "IDLE":
            if event == "TARGET_REACHED":
                # Snap absolut: la ajungerea la țintă, twin-ul sare exact pe ancora
                # obiectivului curent — anulează deriva acumulată a odometriei.
                obj = self.traseu.obtine_curent()
                ancora = DISTANTE_OBIECTIVE.get(obj.get("id"))
                if ancora is not None and abs(distanta_m - ancora) > 0.02:
                    self.gui.adauga_log(
                        "Sistem",
                        f"Corecție poziție twin: {distanta_m:.2f} m -> ancora {ancora:.2f} m (obiectiv {obj.get('id')}).",
                        "sys",
                    )
                    self.gui.twin_widget.seteaza_distanta(ancora)
            if self.gui.stare_curenta in ("DEPLASARE", "INTRERUPT"):
                self.gui.seteaza_stare("ASCULTA", "🎤 TE ASCULT", "Vorbește clar sau scrie în chat")

    def _comuta_mod_ai(self) -> bool:
        if not self.ai.are_chei_api and self.ai.mod_test:
            self.gui.adauga_log(
                "Sistem",
                "Nu există MISTRAL_API_KEY sau GEMINI_API_KEY setată în mediu. Rămân în Mod Test.",
                "sys",
            )
            return True

        nou_mod_test = not self.ai.mod_test
        self.ai.configureaza(nou_mod_test)
        if self.ai.mod_test:
            mod_txt = "Mod Test (Local)"
        elif MISTRAL_API_KEY:
            mod_txt = "Mod AI Live (Mistral Principal + Gemini Rezervă)"
        else:
            mod_txt = "Mod AI Live (Gemini)"

        self.gui.adauga_log("Sistem", f"Comutat pe: {mod_txt}", "sys")
        return self.ai.mod_test

    def _toggle_microfon(self) -> bool:
        if self.mic_activ_event.is_set():
            self.mic_activ_event.clear()
            self.gui.adauga_log(
                "Sistem",
                "Microfon OPRIT. Comunicarea se face exclusiv prin chat.",
                "sys",
            )
            self.gui.seteaza_stare(
                "MUT",
                "🔇 MICROFON OPRIT",
                "Scrie întrebarea în chat-ul din dreapta",
            )
            return False
        else:
            self.necesita_recalibrare = True
            self.mic_activ_event.set()
            self.gui.adauga_log(
                "Sistem",
                "Microfon PORNIT. Recalibrez scurt zgomotul ambiental...",
                "sys",
            )
            return True

    def _preincarca_replici_fixe(self):
        self.gui.seteaza_stare("INIT", "⚡ PRE-ÎNCĂRCARE VOCE...", "Pregătire replici în RAM/disc")
        self.gui.adauga_log("Sistem", "Pre-încarc replicile fixe și conectorii în RAM...", "sys")

        replici = [
                      "Te ascult!",
                      "Spune, te ascult!",
                      "Pentru a pune întrebări, spuneți stop sau întrebare.",
                      "Am ajuns la finalul turului nostru prin patrimoniul Bucovinei! Vă mulțumesc pentru vizită!",
                      "Vă mulțumesc pentru vizită! O zi frumoasă!",
        ] + TOATE_REPLICILE_CONECTOR

        for obj in self.traseu.obiective:
            replici.extend(self.motor_vocal.imparte_in_propozitii(obj["introducere"]))

        for replica in replici:
            if self.inchide_app_event.is_set():
                return
            self.motor_vocal.obtine_audio(replica)

    def _vorbeste_simplu(self, text: str):
        self.gui.seteaza_stare("VORBESTE", "🔊 heribot VORBEȘTE", "Redare răspuns vocal")
        self.gui.adauga_log("heribot", text, "ghid")
        self.oprire_voce_event.clear()

        for prop in self.motor_vocal.imparte_in_propozitii(text):
            if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                break
            audio_fp = self.motor_vocal.obtine_audio(prop)
            if audio_fp is None:
                time.sleep(max(1.0, len(prop) * 0.035))
                continue

            self.motor_vocal.reda_buffer(audio_fp)
            while self.motor_vocal.este_activ():
                if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                    self.motor_vocal.opreste()
                    break
                time.sleep(0.03)

    def _verifica_barge_in_rapid(
            self, recognizer: sr.Recognizer, source: sr.Microphone
    ) -> bool:
        prag_barge_in = recognizer.energy_threshold * 1.25
        secunde_per_chunk = source.CHUNK / float(source.SAMPLE_RATE)
        frames: list[bytes] = []
        capteaza = False
        timp_capteaza = 0.0
        timp_liniste = 0.0

        while self.motor_vocal.este_activ():
            if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                self.motor_vocal.opreste()
                return True

            if not self.mic_activ_event.is_set():
                time.sleep(0.03)
                continue

            try:
                buffer = source.stream.read(source.CHUNK)
                energia = calculeaza_rms(buffer)

                if not capteaza:
                    frames.append(buffer)
                    max_preroll = max(1, int(0.30 / secunde_per_chunk))
                    if len(frames) > max_preroll:
                        frames.pop(0)

                    if energia > prag_barge_in:
                        capteaza = True
                        timp_capteaza = 0.0
                        timp_liniste = 0.0
                        self.gui.adauga_detectie_mic(
                            f"🔊 Sunet peste prag ({int(energia)} > {int(prag_barge_in)})..."
                        )
                else:
                    frames.append(buffer)
                    timp_capteaza += secunde_per_chunk
                    if energia <= prag_barge_in:
                        timp_liniste += secunde_per_chunk
                    else:
                        timp_liniste = 0.0

                    # Trimitem la Google STT fie când ai terminat cuvântul (0.35s pauză), fie la max 1.3s
                    if (timp_capteaza >= 0.45 and timp_liniste >= 0.35) or timp_capteaza >= 1.3:
                        raw_data = b"".join(frames)
                        frames.clear()
                        capteaza = False
                        timp_capteaza = 0.0
                        timp_liniste = 0.0

                        audio_scurt = sr.AudioData(
                            raw_data, source.SAMPLE_RATE, source.SAMPLE_WIDTH
                        )
                        try:
                            comanda = recognizer.recognize_google(
                                audio_scurt, language="ro-RO"
                            ).lower()
                            self.gui.adauga_detectie_mic(f"🗣️ Barge-in auzit: «{comanda}»")

                            if any(cuv in comanda for cuv in CUVINTE_INTRERUPERE):
                                self.motor_vocal.opreste()
                                self.oprire_voce_event.set()
                                self.robot.stop()
                                self.gui.seteaza_stare(
                                    "INTRERUPT", "✋ ÎNTRERUPT DE VIZITATOR", "Te ascult..."
                                )
                                self.gui.adauga_log(
                                    "Sistem", f"Ghid întrerupt vocal («{comanda}»).", "sys"
                                )
                                return True
                        except sr.UnknownValueError:
                            self.gui.adauga_detectie_mic("❓ Sunet neinteligibil (peste voce)")
                        except sr.RequestError as e:
                            self.gui.adauga_detectie_mic(f"⚠️ Eroare STT: {e}")

            except Exception:
                time.sleep(0.03)

        return False

    def _vorbeste_din_stream(
        self,
        propozitii_iter: Iterable[str],
        recognizer: sr.Recognizer,
        source: sr.Microphone | None,
        foloseste_conector: bool = False,
        stare_navigare: dict | None = None,
    ) -> bool:
        sub = (
            "Vorbește peste mine sau apasă Stop pentru a mă întrerupe"
            if self.mic_activ_event.is_set()
            else "Microfon oprit — folosește chat-ul sau butonul Stop"
        )
        self.gui.seteaza_stare("VORBESTE", "🔊 heribot VORBEȘTE", sub)
        self.oprire_voce_event.clear()

        audio_queue: queue.Queue[tuple[str, io.BytesIO | None] | None] = queue.Queue()
        prima_propozitie_gata = threading.Event()

        def producator_streaming():
            try:
                for prop in propozitii_iter:
                    if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                        break
                    audio_fp = self.motor_vocal.obtine_audio(prop)
                    audio_queue.put((prop, audio_fp))
                    prima_propozitie_gata.set()
            except Exception as e:
                print(f"⚠️ Eroare în producator_streaming: {e}")
            finally:
                if stare_navigare and "intentie_gata" in stare_navigare:
                    stare_navigare["intentie_gata"].set()
                prima_propozitie_gata.set()
                audio_queue.put(None)

        threading.Thread(target=producator_streaming, daemon=True).start()

        if foloseste_conector and stare_navigare is not None:
            stare_navigare["intentie_gata"].wait(timeout=1.1)
            intentie_reala = stare_navigare.get("intentie", "ANS")

            # Redăm conectorul calibrat pe intenția REALĂ (ex. dacă e NAV, spune sigur "pornim imediat!")
            if intentie_reala == "NAV" or not prima_propozitie_gata.is_set():
                if not self.oprire_voce_event.is_set() and not self.inchide_app_event.is_set():
                    txt_conn, buf_conn = self.motor_vocal.obtine_conector_dupa_intentie(intentie_reala)
                    if buf_conn is not None:
                        self.gui.adauga_log("heribot", txt_conn, "ghid")
                        self.motor_vocal.reda_buffer(buf_conn)
                        if source is not None and self.mic_activ_event.is_set():
                            if self._verifica_barge_in_rapid(recognizer, source):
                                return True
                        else:
                            while self.motor_vocal.este_activ():
                                if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                                    self.motor_vocal.opreste()
                                    return True
                                time.sleep(0.03)

        while not self.inchide_app_event.is_set():
            item = audio_queue.get()
            if item is None or self.oprire_voce_event.is_set():
                break

            prop_text, audio_fp = item
            self.gui.adauga_log("heribot", prop_text, "ghid")

            if audio_fp is None:
                time.sleep(max(1.0, len(prop_text) * 0.035))
                continue

            self.motor_vocal.reda_buffer(audio_fp)

            if source is not None and self.mic_activ_event.is_set():
                if self._verifica_barge_in_rapid(recognizer, source):
                    return True
            else:
                while self.motor_vocal.este_activ():
                    if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                        self.motor_vocal.opreste()
                        return True
                    time.sleep(0.03)

        return self.oprire_voce_event.is_set()

    def _asculta_fraza_cu_indicator_clar(
        self, recognizer: sr.Recognizer, source: sr.Microphone
    ) -> sr.AudioData | None:
        prag = recognizer.energy_threshold
        frames: list[bytes] = []
        vorbeste_acum = False
        timp_liniste = 0.0
        timp_start_vorbire = 0.0

        secunde_per_chunk = source.CHUNK / float(source.SAMPLE_RATE)
        pauza_maxima = recognizer.pause_threshold  # 0.55s pentru răspuns rapid
        durata_maxima_fraza = 12.0

        self.gui.seteaza_stare(
            "ASCULTA",
            "🎤 MICROFON ACTIV — TE ASCULT",
            "Vorbește clar sau scrie în chat",
            nivel=0.0,
        )

        while (
            self.mic_activ_event.is_set()
            and not self.inchide_app_event.is_set()
            and self.comenzi_ui.empty()
        ):
            buffer = source.stream.read(source.CHUNK)
            energia = calculeaza_rms(buffer)
            nivel_norm = min(1.0, energia / max(1.0, prag * 2.5))

            if not vorbeste_acum:
                frames.append(buffer)
                max_preroll = int(0.35 / secunde_per_chunk)
                if len(frames) > max_preroll:
                    frames.pop(0)

                if energia > prag:
                    vorbeste_acum = True
                    timp_start_vorbire = time.time()
                    timp_liniste = 0.0
                    self.gui.seteaza_stare(
                        "CAPTEAZA_VOCE",
                        "🗣️ TE AUD — VORBEȘTI ACUM",
                        "Înregistrez întrebarea ta...",
                        nivel=nivel_norm,
                    )
            else:
                frames.append(buffer)
                self.gui.nivel_audio = nivel_norm

                if energia > prag:
                    timp_liniste = 0.0
                else:
                    timp_liniste += secunde_per_chunk

                durata_curenta = time.time() - timp_start_vorbire
                if timp_liniste >= pauza_maxima or durata_curenta >= durata_maxima_fraza:
                    # Ignoră pocniturile foarte scurte (<0.25s) care nu sunt cuvinte
                    if durata_curenta < 0.25:
                        vorbeste_acum = False
                        frames.clear()
                        self.gui.seteaza_stare(
                            "ASCULTA",
                            "🎤 MICROFON ACTIV — TE ASCULT",
                            "Vorbește clar sau scrie în chat",
                            nivel=0.0,
                        )
                        continue

                    raw_data = b"".join(frames)
                    return sr.AudioData(raw_data, source.SAMPLE_RATE, source.SAMPLE_WIDTH)

        return None

    def _executa_urmatorul(
            self, recognizer: sr.Recognizer, source: sr.Microphone | None
    ) -> bool:
        urmatorul = self.traseu.trece_la_urmatorul()
        if urmatorul:
            self.gui.actualizeaza_obiectiv(
                urmatorul, self.traseu.index_curent, self.traseu.total
            )
            self.twin_3d.actualizeaza_obiectiv(
                urmatorul, self.traseu.index_curent, self.traseu.total
            )
            self.robot.mergi_la_obiectiv(urmatorul, self.traseu.index_curent, self.traseu.total)
            self.gui.adauga_log(
                "Sistem",
                f"Trecere la obiectivul {urmatorul['id']} ({urmatorul['parte']}): {urmatorul['nume']}",
                "sys",
            )
            mesaj_tranzitie = f"Mergem mai departe! {urmatorul['introducere']}"
            propozitii = self.motor_vocal.imparte_in_propozitii(mesaj_tranzitie)
            return self._vorbeste_din_stream(propozitii, recognizer, source, foloseste_conector=False)

        self._vorbeste_simplu(
            "Am ajuns la finalul turului nostru prin patrimoniul Bucovinei! Vă mulțumesc pentru vizită!"
        )
        return False

    def _executa_goto(
            self,
            obiectiv_id: int,
            recognizer: sr.Recognizer,
            source: sr.Microphone | None,
            anunta_tranzitia: bool = True,
    ) -> bool:
        tinta = self.traseu.mergi_la_id(obiectiv_id)
        if not tinta:
            return False

        # Apelul către robotul fizic (ESP32 → Arduino)
        self.robot.mergi_la_obiectiv(tinta, self.traseu.index_curent, self.traseu.total)
        self.gui.actualizeaza_obiectiv(tinta, self.traseu.index_curent, self.traseu.total)
        self.twin_3d.actualizeaza_obiectiv(tinta, self.traseu.index_curent, self.traseu.total)
        self.gui.adauga_log(
            "Sistem",
            f"Deplasare la obiectivul {tinta['id']} ({tinta['parte']}): {tinta['nume']}",
            "sys",
        )

        mesaj = (
            f"Am ajuns la obiectivul {tinta['id']}! {tinta['introducere']}"
            if anunta_tranzitia
            else tinta["introducere"]
        )
        propozitii = self.motor_vocal.imparte_in_propozitii(mesaj)
        return self._vorbeste_din_stream(propozitii, recognizer, source, foloseste_conector=False)

    def _raspunde_la_intrebare(
            self, text_utilizator: str, recognizer: sr.Recognizer, source: sr.Microphone | None
    ) -> bool:
        # Ignorăm taste accidentale (ex. "\", ".", spații) care nu conțin cuvinte reale
        if not re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]{2,}", text_utilizator):
            return False

        self.gui.adauga_log("Vizitator", text_utilizator, "user")
        text_mic = text_utilizator.strip().lower()

        if text_mic in CUVINTE_INTRERUPERE:
            self._vorbeste_simplu("Spune, te ascult!")
            return False

        if any(cuv in text_mic for cuv in COMENZI_STOP_TUR):
            self._vorbeste_simplu("Vă mulțumesc pentru vizită! O zi frumoasă!")
            self.gui.inchide_din_cod()
            return False

        if any(cuv in text_mic for cuv in COMENZI_NEXT):
            return self._executa_urmatorul(recognizer, source)

        self.gui.seteaza_stare("PROCESEAZA", "🧠 GÂNDESC RĂSPUNSUL...", "Analizez intenția și contextul")
        obiectiv = self.traseu.obtine_curent()
        stare_navigare = {
            "intentie": "ANS",
            "goto_id": None,
            "intentie_gata": threading.Event(),
        }
        stream_propozitii = self.ai.intreaba_stream(text_utilizator, obiectiv, stare_navigare)

        intrerupt = self._vorbeste_din_stream(
            stream_propozitii,
            recognizer,
            source,
            foloseste_conector=True,
            stare_navigare=stare_navigare,
        )

        if not intrerupt and stare_navigare["goto_id"] is not None:
            return self._executa_goto(
                stare_navigare["goto_id"], recognizer, source, anunta_tranzitia=False
            )

        return intrerupt

    def _asteapta_start(self, recognizer: sr.Recognizer, source: sr.Microphone | None) -> bool:
        """
        Așteaptă startul turului: comandă START din UI (buton/chat) sau o frază
        de start recunoscută vocal (COMENZI_START). Returnează False la închidere.
        """
        while not self.inchide_app_event.is_set():
            while not self.comenzi_ui.empty():
                tip_cmd, _payload = self.comenzi_ui.get_nowait()
                if tip_cmd == "START":
                    if not self._poate_porni_turul():
                        continue
                    self.gui.adauga_log("Sistem", "Tur pornit din interfață.", "sys")
                    return True

            if self.mic_activ_event.is_set() and source is not None:
                audio = self._asculta_fraza_cu_indicator_clar(recognizer, source)
                if audio is None:
                    continue

                try:
                    self.gui.seteaza_stare(
                        "PROCESEAZA", "⏳ VERIFIC COMANDA...", "Procesez vorbirea"
                    )
                    text = recognizer.recognize_google(audio, language="ro-RO").lower()
                    self.gui.adauga_detectie_mic(f"🎤 Auzit (start): «{text}»")

                    if any(cuv in text for cuv in COMENZI_START):
                        self.gui.adauga_log("Vizitator", text, "user")
                        if not self._poate_porni_turul():
                            self.gui.seteaza_stare(
                                "ASTEAPTA_START",
                                "▶️ ASTEAPT STARTUL TURULUI",
                                "Spune «start» sau apasă ▶️ START / scrie «start» în chat",
                            )
                            continue
                        self.gui.adauga_log("Sistem", "Tur pornit vocal.", "sys")
                        return True
                except sr.UnknownValueError:
                    self.gui.adauga_detectie_mic("❓ Sunet neinteligibil (start)")
                except sr.RequestError as e:
                    self.gui.adauga_detectie_mic(f"⚠️ Eroare STT: {e}")
                    time.sleep(0.5)

                # Revenim vizual în starea de așteptare a startului
                self.gui.seteaza_stare(
                    "ASTEAPTA_START",
                    "▶️ ASTEAPT STARTUL TURULUI",
                    "Spune «start» sau apasă ▶️ START / scrie «start» în chat",
                )
            else:
                time.sleep(0.08)
        return False

    def _worker_principal(self):
        self._preincarca_replici_fixe()
        if self.inchide_app_event.is_set():
            return

        recognizer = sr.Recognizer()
        # Pauză scurtă (0.55s) pentru răspunsuri rapide după ce termini de vorbit
        recognizer.pause_threshold = 0.55
        recognizer.non_speaking_duration = 0.35
        recognizer.dynamic_energy_threshold = False

        # Microfonul poate lipsi (fără PyAudio / fără dispozitiv): atunci rulăm doar
        # cu chat + butoane (source=None), ca să nu moară worker-ul înainte de poarta START.
        class _MicrofonLipsa:
            def __enter__(self):
                return None

            def __exit__(self, *exc):
                return False

        try:
            context_microfon = sr.Microphone()
        except Exception as e:
            context_microfon = _MicrofonLipsa()
            self.mic_activ_event.clear()
            self.gui.adauga_log(
                "Sistem", f"Microfon indisponibil ({e}) — mod doar chat și butoane.", "sys"
            )

        with context_microfon as source:
            if source is not None and self.mic_activ_event.is_set():
                self.gui.seteaza_stare(
                    "CALIBRARE", "🎙️ CALIBRARE ZGOMOT (1.5s)...", "Păstrați liniștea un moment"
                )
                self.gui.adauga_log(
                    "Sistem", "Calibrare zgomot ambiental (1.5 secunde)...", "sys"
                )
                recognizer.adjust_for_ambient_noise(source, duration=1.5)
                recognizer.energy_threshold += 160
                self.gui.adauga_detectie_mic(
                    f"✅ Calibrat (prag: {int(recognizer.energy_threshold)})"
                )

            # Poartă de start: turul pornește doar la comandă — voce («start») sau
            # text (butonul ▶️ START / «start» în chat)
            self.gui.seteaza_stare(
                "ASTEAPTA_START",
                "▶️ ASTEAPT STARTUL TURULUI",
                "Spune «start» sau apasă ▶️ START / scrie «start» în chat",
            )
            self.gui.adauga_log(
                "Sistem", "Aștept startul turului — voce («start»), buton ▶️ START sau «start» în chat.", "sys"
            )
            if not self._asteapta_start(recognizer, source):
                return
            self.robot.mergi_la_obiectiv(
                self.traseu.obtine_curent(), self.traseu.index_curent, self.traseu.total
            )

            primul_obiectiv = self.traseu.obtine_curent()
            mesaj_start = (
                f"Bun venit! Sunt heribot, ghidul vostru. {primul_obiectiv['introducere']} "
                "Pentru a pune întrebări, spuneți stop sau întrebare."
            )
            propozitii_start = self.motor_vocal.imparte_in_propozitii(mesaj_start)
            a_fost_intrerupt = self._vorbeste_din_stream(
                propozitii_start, recognizer, source, foloseste_conector=False
            )

            while not self.inchide_app_event.is_set():
                try:
                    if not self.comenzi_ui.empty():
                        tip_cmd, payload = self.comenzi_ui.get_nowait()
                        if tip_cmd == "START":
                            pass  # turul e deja pornit; restartul vine cu funcționalitatea MCP
                        elif tip_cmd == "STOP":
                            self.robot.stop()  # oprire fizică imediată
                            if self.mic_activ_event.is_set():
                                self._vorbeste_simplu("Te ascult!")
                            a_fost_intrerupt = False
                        elif tip_cmd == "NEXT":
                            a_fost_intrerupt = self._executa_urmatorul(recognizer, source)
                        elif tip_cmd == "REPEAT":
                            obj = self.traseu.obtine_curent()
                            props = self.motor_vocal.imparte_in_propozitii(obj["introducere"])
                            a_fost_intrerupt = self._vorbeste_din_stream(
                                props, recognizer, source, foloseste_conector=False
                            )
                        elif tip_cmd == "TEXT_QUERY":
                            a_fost_intrerupt = self._raspunde_la_intrebare(
                                payload, recognizer, source
                            )
                        elif tip_cmd == "GOTO":
                            a_fost_intrerupt = self._executa_goto(
                                int(payload), recognizer, source, anunta_tranzitia=True
                            )
                        continue

                    if a_fost_intrerupt:
                        if self.mic_activ_event.is_set():
                            self._vorbeste_simplu("Te ascult!")
                        a_fost_intrerupt = False

                    if not self.mic_activ_event.is_set():
                        if self.gui.stare_curenta != "MUT":
                            self.gui.seteaza_stare(
                                "MUT",
                                "🔇 MICROFON OPRIT",
                                "Scrie întrebarea în chat-ul din dreapta",
                            )
                        time.sleep(0.08)
                        continue

                    if self.necesita_recalibrare:
                        self.gui.seteaza_stare(
                            "CALIBRARE", "🎙️ CALIBRARE ZGOMOT (1s)...", "Ajustez nivelul ambiental"
                        )
                        recognizer.adjust_for_ambient_noise(source, duration=1.0)
                        recognizer.energy_threshold += 160
                        self.necesita_recalibrare = False

                    audio = self._asculta_fraza_cu_indicator_clar(recognizer, source)
                    if audio is None:
                        continue

                    self.gui.seteaza_stare(
                        "PROCESEAZA", "⏳ PROCESEZ VOCEA...", "Transform vorbirea în text"
                    )
                    text_utilizator = recognizer.recognize_google(audio, language="ro-RO")
                    self.gui.adauga_detectie_mic(f"🎤 Auzit: «{text_utilizator}»")
                    a_fost_intrerupt = self._raspunde_la_intrebare(
                        text_utilizator, recognizer, source
                    )

                except sr.UnknownValueError:
                    continue
                except sr.RequestError as e:
                    self.gui.adauga_log("Sistem", f"Eroare recunoaștere vocală: {e}", "sys")
                    time.sleep(0.5)


def main():
    """Punct de intrare: python -m heribot (din rădăcina proiectului)."""
    app = QApplication(sys.argv)
    controller = HeribotController()
    controller.gui.show()
    controller.gui.showMaximized()  # maximized implicit (cu decorații); F11 comută (vezi gui.py)
    cod = app.exec()
    controller.twin_3d.inchide()
    controller.robot.inchide()  # oprește robotul fizic și telemetria
    sys.exit(cod)


if __name__ == "__main__":
    main()