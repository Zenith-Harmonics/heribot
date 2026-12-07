import io
import math
import time
import queue
import struct
import threading
import tkinter as tk
import speech_recognition as sr

from config import (
    MOD_TEST_INITIAL,
    API_KEY,
    CUVINTE_INTRERUPERE,
    COMENZI_NEXT,
    COMENZI_STOP_TUR,
)
from obiective import ManagerTraseu
from ai_client import AssistantAI
from audio_engine import MotorVocal
from digital_twin import DigitalTwin3D
from gui import HeribotGUI


def calculeaza_rms(raw_bytes: bytes) -> float:
    """Calculează energia (RMS) a unui buffer audio PCM 16-bit fără dependințe externe."""
    count = len(raw_bytes) // 2
    if count == 0:
        return 0.0
    shorts = struct.unpack(f"<{count}h", raw_bytes[: count * 2])
    sum_squares = sum(s * s for s in shorts)
    return math.sqrt(sum_squares / count)


class HeribotController:
    def __init__(self, root: tk.Tk):
        self.traseu = ManagerTraseu()
        self.motor_vocal = MotorVocal()
        self.ai = AssistantAI(self.traseu.obtine_curent, MOD_TEST_INITIAL)

        self.comenzi_ui: queue.Queue[tuple[str, str]] = queue.Queue()
        self.oprire_voce_event = threading.Event()
        self.inchide_app_event = threading.Event()

        # Controlează dacă microfonul este activ (True) sau dacă folosim doar chat-ul (False)
        self.mic_activ_event = threading.Event()
        self.mic_activ_event.set()
        self.necesita_recalibrare = False

        self.gui = HeribotGUI(
            root=root,
            comenzi_ui=self.comenzi_ui,
            oprire_voce_event=self.oprire_voce_event,
            inchide_app_event=self.inchide_app_event,
            on_opreste_audio_fn=self.motor_vocal.opreste,
            on_comuta_mod_fn=self._comuta_mod_ai,
            on_toggle_mic_fn=self._toggle_microfon,
            mod_test_initial=self.ai.mod_test,
            mic_activ_initial=True,
        )

        self.gui.actualizeaza_obiectiv(
            self.traseu.obtine_curent(),
            self.traseu.index_curent,
            self.traseu.total,
        )

        # Digital twin 3D live: proces Blender în fundal, frame-uri streamate în tab-ul „MUZEU 3D”
        self.twin_3d = DigitalTwin3D(
            on_log=self.gui.adauga_log,
            on_frame=self.gui.afiseaza_frame_3d,
        )
        # GUI-ul transmite starea curentă (și nivelul audio) către twin-ul 3D
        self.gui.on_stare_3d = self.twin_3d.seteaza_stare
        self.gui.on_camera_3d = self.twin_3d.seteaza_camera
        self.twin_3d.actualizeaza_obiectiv(
            self.traseu.obtine_curent(),
            self.traseu.index_curent,
            self.traseu.total,
        )

        threading.Thread(target=self._worker_principal, daemon=True).start()

    def _comuta_mod_ai(self) -> bool:
        if not API_KEY and self.ai.mod_test:
            self.gui.adauga_log(
                "Sistem",
                "Nu există GEMINI_API_KEY setată în mediu. Rămân în Mod Test.",
                "sys",
            )
            return True

        nou_mod_test = not self.ai.mod_test
        self.ai.configureaza(nou_mod_test)
        mod_txt = "Mod Test (Local)" if self.ai.mod_test else "Mod Gemini API (Live)"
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
        self.gui.adauga_log("Sistem", "Pre-încarc replicile fixe în RAM/disc...", "sys")

        replici = [
            "Te ascult!",
            "Spune, te ascult!",
            "Pentru a pune întrebări sau a adăuga ceva, spuneți stop sau întrebare.",
            "Am ajuns la finalul turului nostru prin patrimoniul Bucovinei! Vă mulțumesc pentru vizită!",
            "Vă mulțumesc pentru vizită! O zi frumoasă!",
        ]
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
                time.sleep(max(1.2, len(prop) * 0.04))
                continue

            self.motor_vocal.reda_buffer(audio_fp)
            while self.motor_vocal.este_activ():
                if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                    self.motor_vocal.opreste()
                    break
                time.sleep(0.05)

    def _vorbeste_cu_intrerupere(
        self, text: str, recognizer: sr.Recognizer, source: sr.Microphone | None
    ) -> bool:
        sub = (
            "Spune 'Stop' sau scrie în chat"
            if self.mic_activ_event.is_set()
            else "Microfon oprit — folosește chat-ul sau butonul Stop"
        )
        self.gui.seteaza_stare("VORBESTE", "🔊 heribot VORBEȘTE", sub)
        self.gui.adauga_log("heribot", text, "ghid")
        self.oprire_voce_event.clear()

        propozitii = self.motor_vocal.imparte_in_propozitii(text)
        audio_queue: queue.Queue[io.BytesIO | str | None] = queue.Queue()

        def producator_audio():
            try:
                for prop in propozitii:
                    if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                        break
                    audio_fp = self.motor_vocal.obtine_audio(prop)
                    audio_queue.put(audio_fp if audio_fp is not None else prop)
            except Exception as e:
                print(f"⚠️ Eroare neașteptată în producator_audio: {e}")
            finally:
                audio_queue.put(None)

        threading.Thread(target=producator_audio, daemon=True).start()

        while not self.inchide_app_event.is_set():
            item = audio_queue.get()
            if item is None or self.oprire_voce_event.is_set():
                break

            if isinstance(item, str):
                time.sleep(max(1.2, len(item) * 0.04))
                continue

            self.motor_vocal.reda_buffer(item)

            while self.motor_vocal.este_activ():
                if self.oprire_voce_event.is_set() or self.inchide_app_event.is_set():
                    self.motor_vocal.opreste()
                    return True

                # Dacă microfonul e oprit, nu ascultăm barge-in vocal, doar așteptăm redarea
                if not self.mic_activ_event.is_set() or source is None:
                    time.sleep(0.05)
                    continue

                try:
                    audio_scurt = recognizer.listen(source, timeout=0.35, phrase_time_limit=1.2)
                    if not self.motor_vocal.este_activ() or self.oprire_voce_event.is_set():
                        break

                    comanda = recognizer.recognize_google(audio_scurt, language="ro-RO").lower()
                    if any(cuv in comanda for cuv in CUVINTE_INTRERUPERE):
                        self.motor_vocal.opreste()
                        self.oprire_voce_event.set()
                        self.gui.seteaza_stare(
                            "INTRERUPT", "✋ ÎNTRERUPT DE VIZITATOR", "Pregătesc ascultarea..."
                        )
                        self.gui.adauga_log("Sistem", "Ghid întrerupt vocal de vizitator.", "sys")
                        return True
                except (sr.WaitTimeoutError, sr.UnknownValueError):
                    continue
                except sr.RequestError:
                    time.sleep(0.05)

        return self.oprire_voce_event.is_set()

    def _asculta_fraza_cu_indicator_clar(
        self, recognizer: sr.Recognizer, source: sr.Microphone
    ) -> sr.AudioData | None:
        """
        Monitorizează nivelul audio din microfon:
        - Sub prag -> Stare ASCULTA (așteaptă vocea)
        - Peste prag -> Stare CAPTEAZA_VOCE (utilizatorul vorbește activ și este înregistrat)
        Returnează AudioData când utilizatorul termină de vorbit sau None dacă s-a oprit microfonul / a apărut o comandă UI.
        """
        prag = recognizer.energy_threshold
        frames: list[bytes] = []
        vorbeste_acum = False
        timp_liniste = 0.0
        timp_start_vorbire = 0.0

        secunde_per_chunk = source.CHUNK / float(source.SAMPLE_RATE)
        pauza_maxima = recognizer.pause_threshold
        durata_maxima_fraza = 15.0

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
                # Păstrăm un mic buffer pre-roll (~0.3s) ca să nu tăiem prima silabă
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
                self.gui.seteaza_nivel_audio(nivel_norm)

                if energia > prag:
                    timp_liniste = 0.0
                else:
                    timp_liniste += secunde_per_chunk

                durata_curenta = time.time() - timp_start_vorbire
                if timp_liniste >= pauza_maxima or durata_curenta >= durata_maxima_fraza:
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
            self.gui.adauga_log(
                "Sistem", f"Trecere la obiectivul {urmatorul['id']}: {urmatorul['nume']}", "sys"
            )
            mesaj_tranzitie = (
                f"Pornim spre următorul obiectiv! {urmatorul['introducere']} "
                "Pentru a pune întrebări sau a adăuga ceva, spuneți stop sau întrebare."
            )
            return self._vorbeste_cu_intrerupere(mesaj_tranzitie, recognizer, source)

        self._vorbeste_simplu(
            "Am ajuns la finalul turului nostru prin patrimoniul Bucovinei! Vă mulțumesc pentru vizită!"
        )
        return False

    def _raspunde_la_intrebare(
        self, text_utilizator: str, recognizer: sr.Recognizer, source: sr.Microphone | None
    ) -> bool:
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

        self.gui.seteaza_stare("PROCESEAZA", "🧠 GÂNDESC RĂSPUNSUL...", "Consult AI-ul pentru detalii")
        obiectiv = self.traseu.obtine_curent()
        text_curat, eroare = self.ai.intreaba(text_utilizator, obiectiv)

        if eroare:
            self.gui.adauga_log("Sistem", f"Eroare API ({eroare}), folosesc răspunsul local.", "sys")

        return self._vorbeste_cu_intrerupere(text_curat, recognizer, source)

    def _worker_principal(self):
        self._preincarca_replici_fixe()
        if self.inchide_app_event.is_set():
            return

        recognizer = sr.Recognizer()
        recognizer.pause_threshold = 1.1
        recognizer.non_speaking_duration = 0.5
        recognizer.dynamic_energy_threshold = False

        with sr.Microphone() as source:
            if self.mic_activ_event.is_set():
                self.gui.seteaza_stare(
                    "CALIBRARE", "🎙️ CALIBRARE ZGOMOT (2s)...", "Păstrați liniștea un moment"
                )
                self.gui.adauga_log(
                    "Sistem", "Calibrare zgomot ambiental (2 secunde)... Păstrați liniștea.", "sys"
                )
                recognizer.adjust_for_ambient_noise(source, duration=2)
                recognizer.energy_threshold += 180

            primul_obiectiv = self.traseu.obtine_curent()
            mesaj_start = (
                f"Bun venit! Sunt heribot, ghidul vostru. {primul_obiectiv['introducere']} "
                "Pentru a pune întrebări sau a adăuga ceva, spuneți stop sau întrebare."
            )
            a_fost_intrerupt = self._vorbeste_cu_intrerupere(mesaj_start, recognizer, source)

            while not self.inchide_app_event.is_set():
                try:
                    # 1. Procesăm comenzile venite din UI (butoane sau mesaje scrise în chat)
                    if not self.comenzi_ui.empty():
                        tip_cmd, payload = self.comenzi_ui.get_nowait()
                        if tip_cmd == "STOP":
                            if self.mic_activ_event.is_set():
                                self._vorbeste_simplu("Te ascult!")
                            a_fost_intrerupt = False
                        elif tip_cmd == "NEXT":
                            a_fost_intrerupt = self._executa_urmatorul(recognizer, source)
                        elif tip_cmd == "REPEAT":
                            obj = self.traseu.obtine_curent()
                            a_fost_intrerupt = self._vorbeste_cu_intrerupere(
                                obj["introducere"], recognizer, source
                            )
                        elif tip_cmd == "TEXT_QUERY":
                            a_fost_intrerupt = self._raspunde_la_intrebare(
                                payload, recognizer, source
                            )
                        continue

                    if a_fost_intrerupt:
                        if self.mic_activ_event.is_set():
                            self._vorbeste_simplu("Te ascult!")
                        a_fost_intrerupt = False

                    # 2. Dacă microfonul este oprit, rămânem în modul exclusiv chat
                    if not self.mic_activ_event.is_set():
                        if self.gui.stare_curenta != "MUT":
                            self.gui.seteaza_stare(
                                "MUT",
                                "🔇 MICROFON OPRIT",
                                "Scrie întrebarea în chat-ul din dreapta",
                            )
                        time.sleep(0.1)
                        continue

                    # Recalibrare scurtă dacă utilizatorul tocmai a repornit microfonul
                    if self.necesita_recalibrare:
                        self.gui.seteaza_stare(
                            "CALIBRARE", "🎙️ CALIBRARE ZGOMOT (1s)...", "Ajustez nivelul ambiental"
                        )
                        recognizer.adjust_for_ambient_noise(source, duration=1)
                        recognizer.energy_threshold += 180
                        self.necesita_recalibrare = False

                    # 3. Ascultare cu feedback vizual live (ASCULTA vs. CAPTEAZA_VOCE)
                    audio = self._asculta_fraza_cu_indicator_clar(recognizer, source)
                    if audio is None:
                        continue

                    self.gui.seteaza_stare(
                        "PROCESEAZA", "⏳ PROCESEZ VOCEA...", "Transform vorbirea în text"
                    )
                    text_utilizator = recognizer.recognize_google(audio, language="ro-RO")
                    a_fost_intrerupt = self._raspunde_la_intrebare(
                        text_utilizator, recognizer, source
                    )

                except sr.UnknownValueError:
                    # S-a detectat un zgomot scurt care nu a fost vorbire clară
                    continue
                except sr.RequestError as e:
                    self.gui.adauga_log("Sistem", f"Eroare recunoaștere vocală: {e}", "sys")
                    time.sleep(1)


if __name__ == "__main__":
    root = tk.Tk()
    app = HeribotController(root)
    root.mainloop()
    app.twin_3d.inchide()