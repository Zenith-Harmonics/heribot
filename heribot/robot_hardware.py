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
    SCARA_UNITATE_M,
)

# Distanțele pe coridor până la fiecare obiectiv, ÎN UNITĂȚI DE SCENĂ 3D
# (1 unitate = SCARA_UNITATE_M = 15 cm în realitate), corespunzătoare pozițiilor
# exponatelor L1..L3 / R1..R3 din muzeu_bucovina.glb.
DISTANTE_OBIECTIVE = {
    1: 2.50,
    2: 2.72,
    3: 6.00,
    4: 6.00,
    5: 9.50,
    6: 9.50,
}

# Limitele coridorului în UNITĂȚI de scenă (scena: z ∈ [0, -14]; robotul se oprește
# la ~0.55 unități de perete/exponat, deci ținta maximă e 13.5 unități = 2.025 m reali).
# Gard-rails: niciodată nu trimitem un delta care ar depăși coridorul.
CORIDOR_MIN_UNIT = 0.0
CORIDOR_UNIT = 14.0                      # lungimea coridorului în unități de scenă
CORIDOR_REAL_M = CORIDOR_UNIT * SCARA_UNITATE_M  # 2.1 m reali — referință absolută pt. peretele din capăt
CORIDOR_MAX_UNIT = 13.5


class RobotFizic:
    """
    Client thread-safe pentru robotul fizic (ESP32 → Arduino).

    Parametri:
        on_log: callback opțional `on_log(expeditor, mesaj, tag)` pentru mesaje
                (ex. către jurnalul din GUI).
        activ: dacă False, toate comenzile sunt no-op (mod doar simulare).
    """

    def __init__(self, on_log=None, activ: bool | None = None, on_pozitie=None, on_rotatie=None):
        """
        on_pozitie: callback opțional `on_pozitie(distanta_unitati, stare, event, heading_deg)`
        apelat la fiecare telemetrie — sursa de adevăr pentru poziția robotului.
        on_rotatie: callback opțional `on_rotatie(grade)` apelat când trimitem un viraj,
        cu unghiul ESTIMAT (comandat) — cu firmware-ul original (fără heading în
        telemetrie) ăsta e singurul mod să ținem twin-ul sincronizat la rotație.
        """
        self.on_log = on_log
        self.on_pozitie = on_pozitie
        self.on_rotatie = on_rotatie
        self.activ = ROBOT_FIZIC_ACTIV if activ is None else activ
        self.conectat = False  # actualizat de _ping / este_conectat / bucla de telemetrie
        self._baza_url = ESP32_URL.rstrip("/")
        self._client = httpx.Client(timeout=5.0)
        self._z_curenta = 0.0  # poziția curentă pe coridor, calculată din comenzi (UNITĂȚI de scenă)
        self._distanta_telemetrie: float | None = None  # poziția ABSOLUTĂ curentă (unități), dedusă din telemetrie
        # Firmware-ul original face resetOdometry() la fiecare M, deci distance_m din
        # telemetrie e RELATIVĂ la ultima deplasare. Reconstruim poziția absolută:
        #   absoluta = _baza_absoluta + _semn_telemetrie * distance_m / SCARA
        self._baza_absoluta = 0.0        # poziția absolută (unități) la începutul ultimului M
        self._semn_telemetrie = 1        # +1 robot orientat înainte, -1 după manevră 180°
        self._sens_deplasare = 1         # orientarea curentă a robotului (se inversează la fiecare 180°)
        self._heading_comandat = 0.0     # heading CUMULAT din virajele comandate (grade, 0 = spre interiorul coridorului)
        self._ultima_telemetrie_bruta_m: float | None = None
        self._slip_ema = 1.0              # factor de alunecare învățat (ground/encodere), EMA
        self._ultima_comanda_m = 0.0      # ultimul M comandat (m) — pt. măsurarea slip-ului
        self._poz_inainte_m = None        # poziția absolută (m) înainte de ultimul M
        self._lock = threading.RLock()  # reentrant: drive_meters apelează _pozitie_absoluta_curenta() ținând lock-ul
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
        """Resetează odometria la 0 (C) — la startul turului, robotul e la intrare (poziția 0)."""
        ok = self.cmd("C")
        with self._lock:
            self._z_curenta = 0.0
            self._baza_absoluta = 0.0
            self._semn_telemetrie = 1
            self._sens_deplasare = 1
            self._heading_comandat = 0.0
            self._ultima_telemetrie_bruta_m = 0.0
            self._distanta_telemetrie = 0.0
        return ok

    def _roteste_comandat(self, grade: float):
        """ Marchează o rotație COMANDATĂ (nu neapărat executată perfect) și anunță twin-ul. """
        with self._lock:
            self._heading_comandat = (self._heading_comandat + grade) % 360.0
        if self.on_rotatie:
            self.on_rotatie(grade)

    def _poz_din_telemetrie_bruta(self, bruta_m: float) -> float:
        """
        Reconstruiește poziția absolută (unități) din contorul brut de encodere.
        Encoderele supra-raportează când roțile alunecă, deci scalăm cu factorul de
        slip învățat (EMA) — altfel twin-ul ar depăși fizicul în timpul deplasării.
        Rezultatul e întotdeauna limitat în interiorul coridorului (guard-rail hard).
        """
        with self._lock:
            poz = self._baza_absoluta + self._semn_telemetrie * bruta_m * self._slip_ema / SCARA_UNITATE_M
            poz_limitat = min(CORIDOR_UNIT, max(CORIDOR_MIN_UNIT, poz))
            if abs(poz_limitat - poz) > 0.01:
                self._log(
                    f"Poziție din telemetrie {poz:.2f} unități limitată la {poz_limitat:.2f} "
                    f"(coridor [{CORIDOR_MIN_UNIT}, {CORIDOR_UNIT}]) — twin-ul nu iese din sală."
                )
            return poz_limitat

    def _pozitie_absoluta_curenta(self) -> float:
        """Poziția absolută pe coridor (unități de scenă), din telemetrie sau din comenzi."""
        with self._lock:
            if self._ultima_telemetrie_bruta_m is not None:
                return self._poz_din_telemetrie_bruta(self._ultima_telemetrie_bruta_m)
            return self._z_curenta

    def drive_meters(self, metri_real: float) -> bool:
        """Deplasare exactă (M<metri>) — ÎN METRI REALI hacia hardware; blocantă pe
        Arduino, nu pe noi. Pre-compensăm cu factorul de slip învățat (EMA): dacă roțile
        alunecă, encoderele văd mai mult decât deplasarea reală, deci comandăm mai puțin.
        Poziția internă o ținem în unități de scenă."""
        if not self.activ or abs(metri_real) < 0.005:
            return False
        with self._lock:
            comandat = metri_real / self._slip_ema
            self._ultima_comanda_m = comandat
            self._poz_inainte_m = self._pozitie_absoluta_curenta() * SCARA_UNITATE_M
        try:
            r = self._client.get(
                f"{self._baza_url}/move",
                params={"meters": f"{comandat:.3f}", "speed": VITEZA_ROBOT},
            )
            r.raise_for_status()
            with self._lock:
                # firmware-ul original resetează odometria la fiecare M: fixăm baza absolută
                # înainte de deplasare și memorăm în ce sens se rotește robotul acum
                self._baza_absoluta = self._pozitie_absoluta_curenta()
                self._semn_telemetrie = self._sens_deplasare
                self._z_curenta += self._semn_telemetrie * metri_real / SCARA_UNITATE_M
            self._log(f"Deplasare {metri_real:+.3f} m reali (poziție curentă ~{self._pozitie_absoluta_curenta():.2f} unități)")
            return True
        except httpx.HTTPError as e:
            self._log(f"Eroare deplasare {metri_real} m: {e}")
            return False

    def viraj(self, directie: str, dur_ms: int | None = None):
        """
        Viraj 90° — trimite comanda și detectează dacă firmware-ul o știe. Încearcă
        CLOSED-LOOP pe encodere (Q=stânga / P=dreapta): dacă în ~0.8s telemetria nu
        arată TURN_STARTED/LEFT/RIGHT, firmware-ul e vechi și face fallback la viraj
        deschis temporizat (L/R + așteaptă + S). Blocantă doar cât trimite comanda;
        finalizarea se așteaptă de apelant cu _asteapta_idle (fără race între thread-uri).
        """
        if not self.activ:
            return
        stanga = directie == "L"
        self._roteste_comandat(90.0 if stanga else -90.0)  # unghi comandat (estimat)
        self.cmd("Q" if stanga else "P")
        t0 = time.time()
        while time.time() - t0 < 0.8:
            st = self.status()
            if st and (
                st.get("state") in ("LEFT", "RIGHT")
                or st.get("event") in ("TURN_STARTED", "TURNING", "TURN_DONE")
            ):
                return  # firmware nou: virajul closed-loop e în curs
            time.sleep(0.1)
        # firmware vechi, fără Q/P: fallback la viraj temporizat
        self._log("Firmware fără Q/P (nu s-a văzut TURN_STARTED) — fallback la viraj temporizat L/R+S.")
        self.cmd("L" if stanga else "R")
        time.sleep((VIRAJ_MS if dur_ms is None else dur_ms) / 1000.0)
        self.cmd("S")

    def intoarcere_180(self, directie: str = "L"):
        """
        Rotire 180° = 2 viraje 90° SECVENȚIAL, fiecare așteptat până la IDLE — NU dăm
        cu spatele (nu avem senzori pe spate). Blocantă: apelată din worker thread, iar
        secvențialitatea garantează că comenzile nu se intercalează cu deplasarea.
        """
        if not self.activ:
            return
        for _ in range(2):
            self.viraj(directie)
            self._asteapta_idle(8.0)
            time.sleep(0.2)
        # fiecare viraj() de mai sus marchează deja +90° în _heading_comandat și la twin
        with self._lock:
            self._sens_deplasare *= -1  # după 180°, „înainte” = sens opus pe coridor

    # --- Integrare tur muzeal ---------------------------------------------------

    # La virajul spre exponat, robotul trebuie să ajungă la ~DISTANTA_ANCHORA de perete.
    # În metri reali: 0.55 unități * SCARA = ~8 cm — folosit ca referință pentru front_cm.
    FRONT_CM_ASTEPTAT = 0.55 * SCARA_UNITATE_M * 100.0

    def viraj_precis(self, directie: str, tol_cm: float = 4.0):
        """
        Viraj 90° spre exponat cu corecție closed-loop DIN APLICAȚIE (fără firmware nou):
        1) viraj bulk calibrat (viraj()); 2) dacă știm că trebuie să fim la ~FRONT_CM_ASTEPTAT
        de perete, măsurăm front_cm din telemetrie și corectăm cu pași mici până intră
        în toleranță — compensăm drift/lipsă de aderență la roți.
        """
        self.viraj(directie)
        self._asteapta_idle(8.0)
        stanga = directie == "L"
        for _ in range(4):  # max 4 pași de corecție
            st = self.status()
            fc = (st or {}).get("front_cm", -1)
            if fc is None or fc <= 0:
                break  # senzorul nu vede peretele (ex. în mijlocul coridorului) — doar timp calibrrat
            err = fc - self.FRONT_CM_ASTEPTAT
            if abs(err) <= tol_cm:
                break
            # err > 0: prea departe de perete => nu s-a rotit destul => mai mult în aceeași direcție
            # err < 0: prea aproape => supra-rotit => pași în direcția opusă
            directie_pas = directie if err > 0 else ("R" if stanga else "L")
            pas_ms = max(80.0, VIRAJ_MS * min(20.0, abs(err) * 2.0) / 90.0)
            self._roteste_comandat((90.0 if directie_pas == "L" else -90.0) * (pas_ms / max(1.0, VIRAJ_MS)))
            self.cmd("L" if directie_pas == "L" else "R")
            time.sleep(pas_ms / 1000.0)
            self.cmd("S")
            self._asteapta_idle(3.0)
        st = self.status()
        fc = (st or {}).get("front_cm", -1)
        if fc and fc > 0:
            self._log(f"Viraj spre exponat: front_cm={fc:.1f} cm (țintă ~{self.FRONT_CM_ASTEPTAT:.1f} cm)")

    def _corecteaza_poz_absoluta(self):
        """
        Corecție ABSOLUTĂ după oprire, doar din semnale existente (fără senzori noi):
        front_cm măsoară distanța până la peretele din capătul coridorului (lungime
        cunoscută CORIDOR_REAL_M). Față înăuntru: poz = coridor − front; față spre
        intrare: pos = front. Corectăm baza absolută și învățăm factorul de slip (EMA)
        pentru a pre-compensa următoarea deplasare M.

        Validări (fără ele twin-ul sare „prea departe"):
        - front_cm e de încredere DOAR când robotul e orientat ALUNGAT pe coridor
          (heading comandat % 180 == 0); orientat lateral, senzorul vede exponatul
          (~8 cm), nu capătul coridorului.
        - fc trebuie să fie în (5, CORIDOR_REAL_M*100 + 5) cm — peste lungimea
          coridorului înseamnă că senzorul vede în gol (ușă deschisă) sau e zgomot.
        - corecția mai mare de 2.5 unități e suspectă (trecător în fața senzorului).
        """
        st = self.status()
        if not st:
            return
        fc = st.get("front_cm", -1)
        with self._lock:
            heading = round(self._heading_comandat) % 360
            if heading % 180 != 0:
                self._log(f"Corecție din perete sărită: robotul e orientat lateral (heading {heading}°) — front_cm nu vede capătul coridorului.")
                return
            if fc is None or not (5 < fc < CORIDOR_REAL_M * 100.0 + 5.0):
                self._log(f"Corecție din perete sărită: front_cm={fc} în afara intervalului valid (5..{CORIDOR_REAL_M * 100.0 + 5.0:.0f} cm).")
                return
            if heading == 0:               # orientat spre interiorul coridorului
                poz_m = CORIDOR_REAL_M - fc / 100.0
            else:                          # heading 180 — orientat spre intrare
                poz_m = fc / 100.0
            poz_unit = poz_m / SCARA_UNITATE_M
            if not (CORIDOR_MIN_UNIT - 0.5 <= poz_unit <= CORIDOR_UNIT + 0.5):
                self._log(f"Corecție din perete sărită: poziția rezultată {poz_unit:.2f} unități e în afara coridorului.")
                return
            # estimarea curentă din telemetrie (scalată cu slip, ca afișajul)
            bruta = float(st.get("distance_m", 0.0))
            estimat = self._baza_absoluta + self._semn_telemetrie * bruta * self._slip_ema / SCARA_UNITATE_M
            corectie = poz_unit - estimat
            if abs(corectie) <= 0.03:
                return
            if abs(corectie) > 2.5:
                self._log(f"Corecție din perete prea mare ({corectie:+.2f} unități, front_cm={fc:.0f} cm) — probabil senzorul a văzut altceva; ignorată.")
                return
            self._baza_absoluta += corectie
            self._distanta_telemetrie = min(CORIDOR_UNIT, max(CORIDOR_MIN_UNIT, poz_unit))
            self._ultima_telemetrie_bruta_m = bruta
            # slip învățat: deplasare reală (din perete) vs comandată la ultimul M
            if self._poz_inainte_m is not None and abs(self._ultima_comanda_m) > 0.05:
                deplasare_reala = (poz_m - self._poz_inainte_m) * self._sens_deplasare
                slip = deplasare_reala / self._ultima_comanda_m
                if 0.5 < slip < 1.5:
                    self._slip_ema = 0.7 * self._slip_ema + 0.3 * slip
                    self._log(f"Slip măsurat {slip:.2f} (EMA {self._slip_ema:.2f}) — următoarea M pre-compensată")
            self._log(f"Corecție poziție din perete: {corectie:+.2f} unități (front_cm={fc:.0f} cm)")
            if self.on_pozitie:
                try:
                    self.on_pozitie(self._distanta_telemetrie, st.get("state", ""), st.get("event", ""), st.get("heading_deg"))
                except Exception:
                    pass

    def _asteapta_idle(self, timeout: float = 6.0) -> bool:
        """Așteaptă ca robotul să revină în IDLE după o manevră (poll /status)."""
        t0 = time.time()
        vazut_miscare = False
        while time.time() - t0 < timeout:
            st = self.status()
            if st is not None:
                if st.get("state") != "IDLE":
                    vazut_miscare = True
                elif vazut_miscare:
                    return True
            time.sleep(0.1)
        return False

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
            # dacă avem telemetrie de la encodere, ea e sursa de adevăr (deja convertită
            # în unități de scenă); altfel folosim poziția calculată din comenzi
            baza = self._distanta_telemetrie if self._distanta_telemetrie is not None else self._z_curenta
            if baza < CORIDOR_MIN_UNIT - 0.5 or baza > CORIDOR_MAX_UNIT + 0.5:
                # telemetrie în afara coridorului = probabil stricată; revenim la poziția din comenzi
                self._log(
                    f"Telemetrie în afara coridorului ({baza:.2f} unități) — ignorată, folosesc poziția din comenzi ({self._z_curenta:.2f} unități)."
                )
                baza = self._z_curenta
            delta = DISTANTE_OBIECTIVE[id_ob] - baza  # delta în UNITĂȚI de scenă
            # gard-rail: niciodată în afara coridorului
            delta_limitat = max(CORIDOR_MIN_UNIT - baza, min(CORIDOR_MAX_UNIT - baza, delta))
        if abs(delta_limitat - delta) > 0.01:
            self._log(
                f"Delta {delta:+.2f} unități limitat la {delta_limitat:+.2f} "
                f"(coridor [{CORIDOR_MIN_UNIT}, {CORIDOR_MAX_UNIT}] unități, bază {baza:.2f}) — robotul nu iese din sală."
            )
        if delta_limitat < -0.01:
            # NU dăm cu spatele (fără senzori pe spate): rotire 180°, mergem ÎNAINTE, rotire înapoi
            self._log(
                f"Deplasare înapoi cu {abs(delta_limitat):.2f} unități ({abs(delta_limitat) * SCARA_UNITATE_M:.3f} m reali) "
                "-> manevră 180° + mers înainte (fără recul)."
            )
            self.intoarcere_180()  # blocantă, secvențială: 2×90° cu așteptare între ele
            self.drive_meters(abs(delta_limitat) * SCARA_UNITATE_M)
            self._asteapta_idle(15.0)  # așteaptă ajungerea la țintă (TARGET_REACHED)
            self._corecteaza_poz_absoluta()  # față spre intrare: front_cm = poziția absolută
            self.intoarcere_180()  # rotire înapoi la orientarea inițială
        else:
            self.drive_meters(delta_limitat * SCARA_UNITATE_M)  # unități -> metri reali
            self._asteapta_idle(15.0)
        self._corecteaza_poz_absoluta()  # corecție absolută din perete înainte de viraj
        parte = str(obiectiv.get("parte", "")).lower()
        directie = "L" if "stânga" in parte or "stanga" in parte else "R"
        self.viraj_precis(directie)  # viraj 90° + corecție cu senzorul frontal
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
        # firmware original: distance_m e relativă la ultimul M și în METRI REALI →
        # reconstruim poziția absolută în UNITĂȚI de scenă
        bruta_m = float(stare.get("distance_m", 0.0))
        with self._lock:
            self._ultima_telemetrie_bruta_m = bruta_m
            # scalat cu slip_ema + limitat în coridor (vezi _poz_din_telemetrie_bruta)
            self._distanta_telemetrie = self._poz_din_telemetrie_bruta(bruta_m)
        if self.on_pozitie:
            try:
                self.on_pozitie(
                    self._distanta_telemetrie,
                    stare.get("state", ""),
                    stare.get("event", ""),
                    stare.get("heading_deg"),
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
    import sys as _sys

    if "--calibreaza-viraj" in _sys.argv:
        # Calibrare viraj fără să modifici firmware-ul: trimite L pentru VIRAJ_MS,
        # tu măsori cu telefonul/protractorul câte grade a rotit efectiv, iar scriptul
        # calculează HERIBOT_VIRAJ_MS corect pentru 90°.
        robot = RobotFizic(on_log=lambda e, m, t: print(f"[{e}] {m}"), activ=True)
        print(f"Trimit viraj stânga timp de {VIRAJ_MS} ms (L + S)...")
        robot.cmd("L")
        time.sleep(VIRAJ_MS / 1000.0)
        robot.cmd("S")
        time.sleep(0.5)
        try:
            unghi = float(input("Câte grade a rotit robotul efectiv (ex. 75)? ").replace(",", "."))
        except ValueError:
            unghi = 0.0
        if 5 < unghi < 360:
            sugerat = VIRAJ_MS * 90.0 / unghi
            print(f"Rată măsurată: {unghi / (VIRAJ_MS / 1000.0):.1f} grade/s.")
            print(f"Pentru 90° exact setează în .env:  HERIBOT_VIRAJ_MS={sugerat:.0f}")
        robot.inchide()
        _sys.exit(0)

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
