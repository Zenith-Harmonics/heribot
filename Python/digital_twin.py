"""
digital_twin.py — Puntea LIVE dintre controller-ul heribot și mediul 3D (digital twin)
construit din modelele din `models/`.

Două moduri (config.MOD_TWIN_3D):
  - "qt" (implicit): pornește `vizualizare_3d.py` — fereastră PySide6 cu OpenGL nativ
    (QOpenGLWidget), 30-60 fps, fără stream de imagini.
  - "blender": pornește `blender/twin_live.py` — proces Blender în fundal care
    transmite frame-uri PNG prin socket TCP (afișate în tab-ul 3D din GUI).

Ambele moduri primesc aceleași mesaje de stare prin socket TCP local, iar twin-ul
reflectă în timp real: robotul se deplasează la exponatul curent, baliza își
schimbă culoarea după stare și pulsează cu nivelul audio.

API thread-safe (apelabile din thread-ul worker/UI, ca restul aplicației):
    seteaza_stare(stare, nivel_audio=0.0)
    actualizeaza_obiectiv(obiectiv, index, total)
    seteaza_camera(mod)   # "urmarire" | "ansamblu"
    inchide()

Demo fără GUI (mod blender, numără frame-urile primite):
    python Python/digital_twin.py
"""

import json
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

from config import (
    CALE_SCRIPT_LIVE_3D,
    CALE_SCRIPT_VIZ_3D,
    COMANDA_BLENDER,
    MOD_TWIN_3D,
    PORT_TWIN_3D,
    PORT_VIZ_3D,
)
from obiective import OBIECTIVE_MUZEU


class DigitalTwin3D:
    """
    Client live al twin-ului 3D.

    Parametri:
        on_log: callback opțional `on_log(expeditor, mesaj, tag)` pentru mesaje de stare.
        on_frame: callback opțional `on_frame(date_png)` — folosit doar în mod "blender"
                  (stream de frame-uri; în GUI se marshaliază cu `root.after`).
        pornire: dacă False, nu pornește procesul de vizualizare (util doar pentru testare).
        mod: "qt" (implicit) = fereastră PySide6 cu OpenGL nativ (vizualizare_3d.py);
             "blender" = proces Blender care transmite frame-uri PNG (twin_live.py).
    """

    def __init__(self, on_log=None, on_frame=None, pornire: bool = True, mod: str | None = None):
        self.on_log = on_log
        self.on_frame = on_frame
        self.mod = mod or MOD_TWIN_3D
        self._coada_mesaje: queue.Queue[bytes] = queue.Queue()
        self._inchide_event = threading.Event()
        self._socket: socket.socket | None = None
        self._proces: subprocess.Popen | None = None
        self._thread_receptie: threading.Thread | None = None
        self._thread_trimitere: threading.Thread | None = None

        if pornire:
            self._porneste()

    def _log(self, mesaj: str, tag: str = "sys"):
        if self.on_log:
            self.on_log("Twin3D", mesaj, tag)

    # --- API publică (thread-safe) -------------------------------------------

    def seteaza_stare(self, stare: str, nivel_audio: float = 0.0):
        """Anunță twin-ului starea curentă a robotului (INIT, ASCULTA, VORBESTE, ...)."""
        self._trimite({"tip": "stare", "stare": stare, "nivel": nivel_audio})

    def actualizeaza_obiectiv(self, obiectiv: dict, index: int, total: int):
        """Anunță twin-ului obiectivul curent — robotul se deplasează lin spre exponat."""
        self._trimite({"tip": "obiectiv", "id": obiectiv["id"]})

    def seteaza_camera(self, mod: str):
        """Comută camera twin-ului: "urmarire" (robot) sau "ansamblu"."""
        self._trimite({"tip": "camera", "mod": mod})

    def inchide(self):
        """Oprește thread-urile, închide socket-ul și termină procesul Blender."""
        self._inchide_event.set()
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
        if self._proces is not None:
            self._proces.terminate()
            try:
                self._proces.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proces.kill()
        for thread in (self._thread_receptie, self._thread_trimitere):
            if thread is not None:
                thread.join(timeout=5)

    # --- Implementare internă -------------------------------------------------

    def _porneste(self):
        if self.mod == "qt":
            self._porneste_qt()
        else:
            self._porneste_blender()

    def _porneste_qt(self):
        """Pornește vizualizarea 3D nativă PySide6 (OpenGL) într-un proces separat."""
        if not os.path.exists(CALE_SCRIPT_VIZ_3D):
            self._log(f"Lipsește scriptul de vizualizare {CALE_SCRIPT_VIZ_3D}.")
            return
        comanda = [sys.executable, CALE_SCRIPT_VIZ_3D, "--port", str(PORT_VIZ_3D)]
        self._log(f"Pornesc twin-ul 3D nativ (PySide6/OpenGL, portul {PORT_VIZ_3D})...")
        self._proces = subprocess.Popen(
            comanda, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self._conecteaza(PORT_VIZ_3D, eticheta="vizualizarea 3D Qt")
        if self._socket is not None:
            # doar trimitere de mesaje; randarea e nativă, nu primim frame-uri
            self._thread_trimitere = threading.Thread(target=self._bucla_trimitere, daemon=True, name="twin-3d-tx")
            self._thread_trimitere.start()

    def _porneste_blender(self):
        """Pornește serverul Blender live (stream de frame-uri PNG)."""
        if not shutil.which(COMANDA_BLENDER):
            self._log(f"Blender nu este instalat ({COMANDA_BLENDER!r}) — twin-ul 3D este dezactivat.")
            return
        if not os.path.exists(CALE_SCRIPT_LIVE_3D):
            self._log(f"Lipsește scriptul live {CALE_SCRIPT_LIVE_3D}.")
            return

        comanda = [
            COMANDA_BLENDER,
            "--background",
            "--factory-startup",
            "--python",
            CALE_SCRIPT_LIVE_3D,
            "--",
            "--port",
            str(PORT_TWIN_3D),
        ]
        self._log(f"Pornesc twin-ul 3D live (Blender pe portul {PORT_TWIN_3D})...")
        self._proces = subprocess.Popen(
            comanda, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if self._conecteaza(PORT_TWIN_3D, eticheta="twin-ul Blender") and self.on_frame is not None:
            self._thread_receptie = threading.Thread(target=self._bucla_receptie, daemon=True, name="twin-3d-rx")
            self._thread_receptie.start()
        if self._socket is not None:
            self._thread_trimitere = threading.Thread(target=self._bucla_trimitere, daemon=True, name="twin-3d-tx")
            self._thread_trimitere.start()

    def _conecteaza(self, port: int, eticheta: str) -> bool:
        """Așteaptă până serverul de vizualizare acceptă conexiunea TCP."""
        deadline = time.time() + 40
        while time.time() < deadline and not self._inchide_event.is_set():
            if self._proces is not None and self._proces.poll() is not None:
                self._log(f"Procesul pentru {eticheta} a ieșit prematur.")
                return False
            try:
                self._socket = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        if self._socket is None:
            self._log(f"Nu m-am putut conecta la {eticheta} (timeout).")
            return False
        self._socket.settimeout(None)
        self._log(f"Twin 3D live conectat ({eticheta}).")
        return True

    def _trimite(self, mesaj: dict):
        """Pune mesajul JSON (linie) în coada de trimitere — thread-ul dedicat face sendall."""
        linie = (json.dumps(mesaj, ensure_ascii=False) + "\n").encode("utf-8")
        self._coada_mesaje.put(linie)

    def _bucla_trimitere(self):
        while not self._inchide_event.is_set():
            try:
                linie = self._coada_mesaje.get(timeout=0.5)
            except queue.Empty:
                continue
            if self._socket is None:
                continue
            try:
                self._socket.sendall(linie)
            except OSError:
                break

    def _bucla_receptie(self):
        """Citește frame-urile: [4 octeți lungime big-endian][payload PNG]."""
        while not self._inchide_event.is_set():
            try:
                header = self._citeste_exact(4)
                if header is None:
                    break
                (lungime,) = struct.unpack(">I", header)
                payload = self._citeste_exact(lungime)
                if payload is None:
                    break
            except OSError:
                break
            if self.on_frame:
                try:
                    self.on_frame(payload)
                except Exception as e:
                    print(f"⚠️ Eroare în callback-ul on_frame al twin-ului: {e}")
        self._inchide_event.set()

    def _citeste_exact(self, n: int) -> bytes | None:
        """Citește exact n octeți de pe socket; None dacă conexiunea s-a închis."""
        buf = b""
        while len(buf) < n:
            try:
                bucata = self._socket.recv(n - len(buf))
            except OSError:
                return None
            if not bucata:
                return None
            buf += bucata
        return buf


if __name__ == "__main__":
    # Demo fără GUI: pornește twin-ul live, parcurge stările și obiectivele turului
    # și numără frame-urile primite (verificare că stream-ul live funcționează).
    contor = {"frame": 0}

    def on_frame(date_png: bytes):
        contor["frame"] += 1
        if contor["frame"] == 30:  # salvăm un frame de probă
            with open("/tmp/twin_frame_proba.png", "wb") as f:
                f.write(date_png)

    twin = DigitalTwin3D(
        on_log=lambda expeditor, mesaj, tag: print(f"[{expeditor}] {mesaj}"),
        on_frame=on_frame,
        mod="blender",  # demo-ul numără frame-uri, deci are nevoie de stream-ul Blender
    )
    time.sleep(2)
    for stare, nivel in [("ASCULTA", 0.0), ("CAPTEAZA_VOCE", 0.8), ("PROCESEAZA", 0.0), ("VORBESTE", 0.4)]:
        twin.seteaza_stare(stare, nivel)
        time.sleep(0.6)
    for index, obiectiv in enumerate(OBIECTIVE_MUZEU):
        twin.actualizeaza_obiectiv(obiectiv, index, len(OBIECTIVE_MUZEU))
        twin.seteaza_stare("VORBESTE", 0.3)
        time.sleep(1.2)
    twin.seteaza_camera("ansamblu")
    time.sleep(2)
    twin.inchide()
    print(f"Demo terminat. Frame-uri primite: {contor['frame']}")
