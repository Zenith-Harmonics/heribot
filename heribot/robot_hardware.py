"""
robot_hardware.py — Integrarea cu robotul fizic: client HTTP pentru serverul
ESP32 (vezi firmware/esp32/esp32.ino), care la rândul lui controlează Arduino
prin UART (firmware/arduino/arduino.ino).

Serverul ESP32 (implicit http://heribot.local, vezi mDNS în firmware) expune:
    GET /cmd?c=<cod>            comenzi raw către Arduino: F/B/L/R (mișcare),
                                S (stop), C (reset odometrie), V<viteză> (60-255),
                                M<metri> (deplasare exactă, ex. M1.5 / M-0.5)
    GET /move?dir=forward|backward|left|right|stop[&speed=NNN]
    GET /move?meters=1.5[&speed=NNN]
    GET /reset                  reset odometrie la 0
    GET /status                 telemetrie JSON: {distance_m, target_m, remaining_m, front_cm, speed, state, event}
    GET /events                 stream SSE cu aceleași JSON-uri, push la fiecare update Arduino (folosit
                                de aplicație pentru sincronizare în timp real; /status rămâne fallback de polling)

Activare prin variabile de mediu (vezi .env.example):
    HERIBOT_ROBOT=1                 pornește integrarea
    HERIBOT_ESP32_URL=http://...    adresa serverului ESP32

Demo fără robot fizic (pornește un server mock și trimite comenzi):
    python -m heribot.robot_hardware
"""

import json
import threading
import time

import httpx

from config import (
    ESP32_URL,
    ROBOT_FIZIC_ACTIV,
    VITEZA_ROBOT,
    VIRAJ_MS,
)

# Distanțele pe coridor (în metri, de la intrare) până la fiecare obiectiv,
# corespunzătoare pozițiilor exponatelor L1..L3 / R1..R3 din muzeu_bucovina.glb.
DISTANTE_OBIECTIVE = {
    1: 2.50,
    2: 2.72,
    3: 6.00,
    4: 6.00,
    5: 9.50,
    6: 9.50,
}

# Limite fizice ale coridorului (scena 3D: 1 unitate = 1 m, coridorul z ∈ [0, -14]).
# Robotul se oprește la ~0.55 m de perete/exponat, deci ținta maximă e 13.5 m.
# Folosite ca gard-rails: niciodată nu trimitem un delta care ar depăși coridorul.
CORIDOR_MIN_M = 0.0
CORIDOR_MAX_M = 13.5


class RobotFizic:
    """
    Client thread-safe pentru robotul fizic (ESP32 → Arduino).

    Parametri:
        on_log: callback opțional `on_log(expeditor, mesaj, tag)` pentru mesaje
                (ex. către jurnalul din GUI).
        activ: dacă False, toate comenzile sunt no-op (mod doar simulare).
    """

    def __init__(self, on_log=None, activ: bool | None = None, on_pozitie=None):
        """
        on_pozitie: callback opțional `on_pozitie(distanta_m, stare, event)` apelat la fiecare
        telemetrie — sursa de adevăr pentru poziția robotului (folosită și pentru
        sincronizarea digital twin-ului).
        """
        self.on_log = on_log
        self.on_pozitie = on_pozitie
        self.activ = ROBOT_FIZIC_ACTIV if activ is None else activ
        self.conectat = False  # actualizat de _ping / este_conectat / bucla de telemetrie
        self._baza_url = ESP32_URL.rstrip("/")
        self._client = httpx.Client(timeout=5.0)
        self._z_curenta = 0.0  # poziția curentă pe coridor, calculată din comenzi (m)
        self._distanta_telemetrie: float | None = None  # ultima distanță raportată de encodere
        self._lock = threading.Lock()
        self._telemetrie_event = threading.Event()
        self._telemetrie_thread: threading.Thread | None = None
        self._sse_thread: threading.Thread | None = None
        self._ultima_stare = ""

        if self.activ:
            self.conectat = self._ping()
            if self.conectat:
                self._log("Robot fizic conectat la " + self._baza_url)
            else:
                self._log(f"Robotul fizic NU răspunde la {self._baza_url} — comenzile vor fi ignorate (verifică HERIBOT_ESP32_URL).")

    def seteaza_activ(self, activ: bool) -> bool:
        """
        Comută la runtime între robot real (True) și mod simulare (False).
        Returnează True dacă robotul fizic răspunde (doar în modul real).
        """
        with self._lock:
            self.activ = activ
        if not activ:
            self.conectat = False
            self.opreste_telemetrie()
            return False
        self.conectat = self._ping()
        if self.conectat:
            self._log("Robot fizic conectat la " + self._baza_url)
        else:
            self._log(f"Robotul fizic NU răspunde la {self._baza_url}.")
        return self.conectat

    def este_conectat(self) -> bool:
        """Ping rapid către /status; actualizează și flag-ul `conectat`."""
        if not self.activ:
            self.conectat = False
            return False
        self.conectat = self._ping()
        return self.conectat

    def _log(self, mesaj: str, tag: str = "sys"):
        if self.on_log:
            self.on_log("Robot", mesaj, tag)

    # --- Comenzi de bază -------------------------------------------------------

    def cmd(self, cod: str) -> bool:
        """Trimite un cod raw către Arduino prin ESP32 (/cmd?c=)."""
        if not self.activ:
            return False
        try:
            r = self._client.get(f"{self._baza_url}/cmd", params={"c": cod})
            r.raise_for_status()
            return True
        except httpx.HTTPError as e:
            self._log(f"Eroare comandă '{cod}': {e}")
            return False

    def stop(self) -> bool:
        """Oprire imediată (S)."""
        return self.cmd("S")

    def set_viteza(self, viteza: int) -> bool:
        """Setează viteza (V<60..255>)."""
        viteza = max(60, min(255, int(viteza)))
        return self.cmd(f"V{viteza}")

    def reset_odometrie(self) -> bool:
        """Resetează distanța măsurată la 0 (C)."""
        ok = self.cmd("C")
        with self._lock:
            self._z_curenta = 0.0
        return ok

    def drive_meters(self, metri: float) -> bool:
        """Deplasare exactă înainte/înapoi (M<metri>) — blocantă pe Arduino, nu pe noi."""
        if not self.activ or abs(metri) < 0.01:
            return False
        try:
            r = self._client.get(
                f"{self._baza_url}/move",
                params={"meters": f"{metri:.3f}", "speed": VITEZA_ROBOT},
            )
            r.raise_for_status()
            with self._lock:
                self._z_curenta += metri
            self._log(f"Deplasare {metri:+.2f} m (poziție curentă ~{self._z_curenta:.2f} m)")
            return True
        except httpx.HTTPError as e:
            self._log(f"Eroare deplasare {metri} m: {e}")
            return False

    def viraj(self, directie: str, dur_ms: int | None = None):
        """
        Viraj la 90°: trimite L/R, așteaptă, apoi S (în thread separat, nu blochează).
        Arduino are failsafe, dar trimitem S explicit pentru oprire promptă.
        """
        if not self.activ:
            return
        cod = "L" if directie == "L" else "R"
        dur = (VIRAJ_MS if dur_ms is None else dur_ms) / 1000.0

        def _executa():
            self.cmd(cod)
            time.sleep(dur)
            self.cmd("S")

        threading.Thread(target=_executa, daemon=True, name="robot-viraj").start()

    # --- Integrare tur muzeal ---------------------------------------------------

    def mergi_la_obiectiv(self, obiectiv: dict, index: int, total: int):
        """
        Deplasează robotul fizic la obiectivul curent: distanța rămasă pe coridor
        + viraj spre partea exponatului. Apelabil din worker thread.
        """
        if not self.activ:
            return
        id_ob = obiectiv.get("id", 1)
        if id_ob not in DISTANTE_OBIECTIVE:
            return
        with self._lock:
            # dacă avem telemetrie de la encodere, ea e sursa de adevăr; altfel folosim
            # poziția calculată din comenzile trimise
            baza = self._distanta_telemetrie if self._distanta_telemetrie is not None else self._z_curenta
            if baza < CORIDOR_MIN_M - 0.5 or baza > CORIDOR_MAX_M + 0.5:
                # telemetrie în afara coridorului = probabil stricată; revenim la poziția din comenzi
                self._log(
                    f"Telemetrie în afara coridorului ({baza:.2f} m) — ignorată, folosesc poziția din comenzi ({self._z_curenta:.2f} m)."
                )
                baza = self._z_curenta
            delta = DISTANTE_OBIECTIVE[id_ob] - baza
            # gard-rail: niciodată în afara coridorului
            delta_limitat = max(CORIDOR_MIN_M - baza, min(CORIDOR_MAX_M - baza, delta))
        if abs(delta_limitat - delta) > 0.01:
            self._log(
                f"Delta {delta:+.2f} m limitat la {delta_limitat:+.2f} m "
                f"(coridor [{CORIDOR_MIN_M}, {CORIDOR_MAX_M}] m, bază {baza:.2f} m) — robotul nu iese din sală."
            )
        self.drive_meters(delta_limitat)
        parte = str(obiectiv.get("parte", "")).lower()
        self.viraj("L" if "stânga" in parte or "stanga" in parte else "R")
        self._log(f"Merg la obiectivul {id_ob} ({obiectiv.get('nume', '')}, partea {obiectiv.get('parte', '?')})")

    # --- Telemetrie ---------------------------------------------------------------

    def status(self) -> dict | None:
        """Citește telemetria de la ESP32 (/status); None dacă nu răspunde."""
        if not self.activ:
            return None
        try:
            r = self._client.get(f"{self._baza_url}/status")
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            return None

    def _proceseaza_status(self, stare: dict):
        """Procesează un pachet de telemetrie (din /status sau din stream-ul SSE /events)."""
        self.conectat = True
        self._distanta_telemetrie = float(stare.get("distance_m", 0.0))
        if self.on_pozitie:
            try:
                self.on_pozitie(
                    self._distanta_telemetrie,
                    stare.get("state", ""),
                    stare.get("event", ""),
                )
            except Exception as e:
                self._log(f"Eroare callback poziție: {e}")
        if stare.get("state") != self._ultima_stare:
            self._ultima_stare = stare.get("state", "")
            self._log(
                f"Telemetrie: {stare.get('state')} | distanță {stare.get('distance_m')} m "
                f"| țintă {stare.get('target_m')} m | viteză {stare.get('speed')}"
            )

    def porneste_telemetrie(self, interval: float = 2.0):
        """
        Pornește telemetria bidirecțională: thread SSE pe /events (push la fiecare update
        Arduino, ~200ms când robotul se mișcă) + thread de polling pe /status ca fallback.
        """
        if not self.activ:
            return

        if self._sse_thread is None:
            def _bucla_sse():
                while not self._telemetrie_event.is_set():
                    try:
                        # stream infinit; read fără timeout — reconectăm dacă pică
                        cu_timeout = httpx.Timeout(connect=5.0, read=None, write=5.0, pool=5.0)
                        with self._client.stream("GET", f"{self._baza_url}/events", timeout=cu_timeout) as r:
                            r.raise_for_status()
                            for linie in r.iter_lines():
                                if self._telemetrie_event.is_set():
                                    break
                                if linie.startswith("data:"):
                                    try:
                                        self._proceseaza_status(json.loads(linie[5:].strip()))
                                    except ValueError:
                                        continue
                    except httpx.HTTPError:
                        self.conectat = False
                        self._telemetrie_event.wait(2.0)

            self._sse_thread = threading.Thread(target=_bucla_sse, daemon=True, name="robot-sse")
            self._sse_thread.start()

        if self._telemetrie_thread is None:
            def _bucla_poll():
                while not self._telemetrie_event.is_set():
                    stare = self.status()
                    self.conectat = stare is not None
                    if stare is not None:
                        self._proceseaza_status(stare)
                    self._telemetrie_event.wait(interval)

            self._telemetrie_thread = threading.Thread(target=_bucla_poll, daemon=True, name="robot-telemetrie")
            self._telemetrie_thread.start()

    def opreste_telemetrie(self):
        self._telemetrie_event.set()
        for nume in ("_telemetrie_thread", "_sse_thread"):
            th = getattr(self, nume)
            if th is not None:
                th.join(timeout=3)
                setattr(self, nume, None)

    def inchide(self):
        """La închiderea aplicației: oprește robotul și telemetria."""
        if self.activ:
            self.stop()
        self.opreste_telemetrie()
        self._client.close()

    def _ping(self) -> bool:
        try:
            r = self._client.get(f"{self._baza_url}/status", timeout=2.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    @property
    def adresa(self) -> str:
        return self._baza_url


if __name__ == "__main__":
    # Demo fără hardware: server HTTP mock local + comenzi trimise către el.
    import json as _json
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlparse, parse_qs

    primite = []

    class Mock(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            primite.append(self.path)
            if self.path.startswith("/status"):
                body = _json.dumps({"robot": "Heribot", "distance_m": 1.23, "target_m": 2.5, "speed": 160, "state": "IDLE"}).encode()
            elif self.path.startswith("/cmd") or self.path.startswith("/move") or self.path.startswith("/reset"):
                body = b'{"ok":true}'
            else:
                body = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 18080), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    robot = RobotFizic(on_log=lambda e, m, t: print(f"[{e}] {m}"), activ=True)
    robot._baza_url = "http://127.0.0.1:18080"  # override pentru demo
    print("status:", robot.status())
    robot.reset_odometrie()
    robot.mergi_la_obiectiv({"id": 3, "nume": "Vitrina Marginea", "parte": "Stânga"}, 2, 6)
    time.sleep(0.8)  # virajul rulează în fundal
    robot.stop()
    time.sleep(0.2)
    robot.inchide()
    server.shutdown()
    print("Comenzi primite de mock:", primite)
