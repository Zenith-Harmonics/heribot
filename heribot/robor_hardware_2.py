"""
robot_hardware.py — Integrarea cu robotul fizic (ESP32 → Arduino) și navigare vizuală.

Logica de navigare pe baza camerei orientate perpendicular spre peretele cu exponate:
  - Obiectivele 1, 3, 5 sunt pe Stânga; 2, 4, 6 pe Dreapta.
  - Orice QR citit actualizează automat poziția și peretele curent al robotului.
  - Dacă obiectivul țintă este pe același perete -> deplasare 'F'/'B' până la QR-ul țintă.
  - Dacă obiectivul țintă este pe peretele opus (ex. din dreptul lui 3 spre 4 sau 6) ->
    se aliniază în dreptul reperului de pe peretele curent (3 sau 5), apoi se rotește 180°.
  - La detecția peretelui limită (galben) -> inversează automat sensul de mers.
"""

import threading
import time

import httpx

from config import (
    CAMERA_URL,
    ESP32_URL,
    ROBOT_FIZIC_ACTIV,
    VIRAJ_MS,
    VITEZA_CAUTARE_QR,
    VITEZA_ROBOT,
)
from vision_nav import NavigatorVizual

PARTE_OBIECTIV = {
    1: "Stânga",
    2: "Dreapta",
    3: "Stânga",
    4: "Dreapta",
    5: "Stânga",
    6: "Dreapta",
}

CORESPONDENT_OPUS = {
    1: 2, 2: 1,
    3: 4, 4: 3,
    5: 6, 6: 5,
}


class RobotFizic:
    def __init__(self, on_log=None, activ: bool | None = None, on_pozitie=None, on_cadru=None):
        self.on_log = on_log
        self.on_pozitie = on_pozitie
        self.activ = ROBOT_FIZIC_ACTIV if activ is None else activ
        self.conectat = False
        self.in_miscare = False

        self._baza_url = ESP32_URL.rstrip("/")
        self._client = httpx.Client(timeout=5.0)
        self._distanta_telemetrie: float | None = None
        self._lock = threading.Lock()
        self._telemetrie_event = threading.Event()
        self._telemetrie_thread: threading.Thread | None = None
        self._ultima_stare = ""

        # Setează rotatie_grade=90 sau 270 dacă imaginea telefonului este pe verticală
        self.navigator = NavigatorVizual(
            sursa=CAMERA_URL,
            on_log=on_log,
            on_cadru=on_cadru,
            print_consola=True,
            rotatie_grade=0,
        )
        self._parte_curenta: str | None = None  # dedus automat din primul QR văzut
        self._id_curent: int | None = None
        self._anulare_navigare = threading.Event()

        if self.activ:
            self.conectat = self._ping()
            self.navigator.porneste()
            if self.conectat:
                self._log("Robot fizic conectat la " + self._baza_url)
            else:
                self._log(
                    f"Robotul fizic NU răspunde la {self._baza_url} — comenzile vor fi ignorate."
                )

    def seteaza_activ(self, activ: bool) -> bool:
        with self._lock:
            self.activ = activ
        if not activ:
            self.conectat = False
            self._anulare_navigare.set()
            self.in_miscare = False
            self.opreste_telemetrie()
            self.navigator.opreste()
            return False

        self.conectat = self._ping()
        self.navigator.porneste()
        if self.conectat:
            self._log("Robot fizic conectat la " + self._baza_url)
        else:
            self._log(f"Robotul fizic NU răspunde la {self._baza_url}.")
        return self.conectat

    def este_conectat(self) -> bool:
        if not self.activ:
            self.conectat = False
            return False
        self.conectat = self._ping()
        return self.conectat

    def _log(self, mesaj: str, tag: str = "sys"):
        if self.on_log:
            self.on_log("Robot", mesaj, tag)

    # --- Comenzi de bază către ESP32 / Arduino --------------------------------

    def cmd(self, cod: str) -> bool:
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
        self._anulare_navigare.set()
        self.in_miscare = False
        return self.cmd("S")

    def set_viteza(self, viteza: int) -> bool:
        viteza = max(60, min(255, int(viteza)))
        return self.cmd(f"V{viteza}")

    def reset_odometrie(self) -> bool:
        return self.cmd("C")

    # --- Localizare & Navigare Vizuală ----------------------------------------

    def _actualizeaza_localizare_din_qr(self, qr_id: int | None):
        """Actualizează instant ID-ul și peretele curent ori de câte ori camera vede un QR."""
        if qr_id in PARTE_OBIECTIV:
            self._id_curent = qr_id
            self._parte_curenta = PARTE_OBIECTIV[qr_id]

    def _roteste_180(self, id_tinta: int, parte_tinta: str):
        """Execută rotația de 180° (2 * VIRAJ_MS), oprind mai devreme dacă prinde QR-ul țintă."""
        if not self.activ or self._anulare_navigare.is_set():
            return

        durata_totala = (VIRAJ_MS * 2) / 1000.0
        self._log(f"🔄 Mă rotesc 180° spre peretele {parte_tinta} ({durata_totala:.2f}s)...")
        self.set_viteza(VITEZA_ROBOT)
        self.cmd("R")

        t_start = time.time()
        ultim_keepalive = t_start
        while not self._anulare_navigare.is_set() and (time.time() - t_start) < durata_totala:
            acum = time.time()
            # Keep-alive la 0.25s pentru a preveni timeout-ul de siguranță din Arduino
            if (acum - ultim_keepalive) >= 0.25:
                self.cmd("R")
                ultim_keepalive = acum

            if (acum - t_start) >= durata_totala * 0.65:
                stare = self.navigator.obtine_stare()
                if stare.qr_obiectiv_id == id_tinta:
                    self._log(f"✅ QR #{id_tinta} prins în timpul rotației!")
                    break

            time.sleep(0.03)

        self.cmd("S")
        self._parte_curenta = parte_tinta
        time.sleep(0.30)

    def _calculeaza_directie_deplasare(self, id_reper: int, parte_curenta: str) -> str:
        """
        Determină sensul de deplasare ('F' sau 'B') spre `id_reper` pe peretele `parte_curenta`.
        """
        if self._id_curent is None:
            inainte_pe_coridor = True
        else:
            inainte_pe_coridor = id_reper >= self._id_curent

        if parte_curenta == "Stânga":
            return "F" if inainte_pe_coridor else "B"
        return "B" if inainte_pe_coridor else "F"

    def _aliniere_fina_qr(self, id_qr: int):
        """Centrează codul QR pe axa orizontală a camerei."""
        for _ in range(5):
            if self._anulare_navigare.is_set():
                return
            stare = self.navigator.obtine_stare()
            if stare.qr_obiectiv_id != id_qr:
                return
            if abs(stare.qr_centru_x) <= 0.25:
                return

            cmd_fin = "F" if stare.qr_centru_x > 0 else "B"
            self.set_viteza(max(95, VITEZA_CAUTARE_QR))
            self.cmd(cmd_fin)
            time.sleep(0.18)
            self.cmd("S")
            time.sleep(0.25)

    def mergi_la_obiectiv(self, obiectiv: dict, index: int, total: int):
        if not self.activ:
            return

        id_tinta = int(obiectiv.get("id", 1))
        parte_tinta = PARTE_OBIECTIV.get(id_tinta, str(obiectiv.get("parte", "Stânga")))

        self._anulare_navigare.set()
        time.sleep(0.06)
        self._anulare_navigare.clear()
        self.in_miscare = True

        def _bucla_navigare():
            try:
                stare_init = self.navigator.obtine_stare()
                self._actualizeaza_localizare_din_qr(stare_init.qr_obiectiv_id)

                # Caz A: Suntem deja în fața obiectivului țintă
                if stare_init.qr_obiectiv_id == id_tinta:
                    self._aliniere_fina_qr(id_tinta)
                    self.cmd("S")
                    self._log(f"✅ Deja în fața obiectivului #{id_tinta} ({parte_tinta}) — nu mă deplasez.")
                    return

                # Caz B: Vedem obiectivul vizavi pe peretele opus (ex. vedem 3 și vrem 4) -> rotație directă
                if stare_init.qr_obiectiv_id == CORESPONDENT_OPUS[id_tinta]:
                    self._aliniere_fina_qr(stare_init.qr_obiectiv_id)
                    self._roteste_180(id_tinta, parte_tinta)
                    stare_dupa = self.navigator.obtine_stare()
                    if stare_dupa.qr_obiectiv_id == id_tinta:
                        self._actualizeaza_localizare_din_qr(id_tinta)
                        self._aliniere_fina_qr(id_tinta)
                        self._log(f"✅ Rotit direct de la #{stare_init.qr_obiectiv_id} la #{id_tinta}!")
                        return

                if self._parte_curenta is None:
                    self._parte_curenta = "Stânga"

                # Stabilim reperul de pe peretele la care privim acum
                necesita_rotatie = (parte_tinta != self._parte_curenta)
                reper_pe_perete = CORESPONDENT_OPUS[id_tinta] if necesita_rotatie else id_tinta

                directie = self._calculeaza_directie_deplasare(reper_pe_perete, self._parte_curenta)
                self._log(
                    f"Caut QR #{reper_pe_perete} pe peretele {self._parte_curenta} "
                    f"(poziție cunoscută: {self._id_curent}, direcție: '{directie}')..."
                )

                self.set_viteza(VITEZA_CAUTARE_QR)
                self.cmd(directie)
                ultim_keepalive = time.time()
                timp_ultima_inversare = 0.0

                t_start = time.time()
                while not self._anulare_navigare.is_set() and (time.time() - t_start) < 25.0:
                    acum = time.time()
                    stare = self.navigator.obtine_stare()

                    # Reîmprospătăm comanda la 0.25s pentru a evita oprirea din failsafe Arduino
                    if (acum - ultim_keepalive) >= 0.25:
                        self.set_viteza(VITEZA_CAUTARE_QR)
                        self.cmd(directie)
                        ultim_keepalive = acum

                    # 1. Am citit un cod QR pe perete
                    if stare.qr_obiectiv_id is not None:
                        qr_id = stare.qr_obiectiv_id
                        self._actualizeaza_localizare_din_qr(qr_id)

                        necesita_rotatie = (parte_tinta != self._parte_curenta)
                        reper_pe_perete = CORESPONDENT_OPUS[id_tinta] if necesita_rotatie else id_tinta

                        if qr_id == reper_pe_perete:
                            self.cmd("S")
                            self._aliniere_fina_qr(reper_pe_perete)
                            self._log(f"📍 Ajuns în dreptul reperului #{reper_pe_perete}.")
                            break
                        else:
                            noua_dir = self._calculeaza_directie_deplasare(
                                reper_pe_perete, self._parte_curenta
                            )
                            if noua_dir != directie:
                                directie = noua_dir
                                self._log(f"↪️ Văzut QR #{qr_id}, ajustez sensul spre '{directie}'.")
                                self.cmd(directie)
                                ultim_keepalive = acum

                    # 2. Am atins peretele limită (GALBEN) -> inversăm sensul de mers
                    if stare.limita_in_fata and (acum - timp_ultima_inversare) > 2.0:
                        self.cmd("S")
                        directie = "B" if directie == "F" else "F"
                        timp_ultima_inversare = acum
                        self._log(f"🔄 Perete limită (galben) detectat — inversez sensul spre '{directie}'.")
                        time.sleep(0.20)
                        self.cmd(directie)
                        ultim_keepalive = time.time()

                    time.sleep(0.05)

                self.cmd("S")
                if self._anulare_navigare.is_set():
                    return

                # 3. Dacă obiectivul final e pe peretele opus, ne rotim 180°
                if necesita_rotatie:
                    self._roteste_180(id_tinta, parte_tinta)
                    self._id_curent = id_tinta
                    stare_finala = self.navigator.obtine_stare()
                    if stare_finala.qr_obiectiv_id == id_tinta:
                        self._aliniere_fina_qr(id_tinta)
                        self._log(f"✅ Obiectivul #{id_tinta} confirmat vizual după rotație!")
                    else:
                        self._log(f"ℹ️ Rotit spre peretele {parte_tinta} (în dreptul lui #{id_tinta}).")

            finally:
                self.cmd("S")
                self.in_miscare = False

        threading.Thread(target=_bucla_navigare, daemon=True, name="robot-nav-vizual").start()

    # --- Telemetrie & Conexiune -------------------------------------------------

    def status(self) -> dict | None:
        if not self.activ:
            return None
        try:
            r = self._client.get(f"{self._baza_url}/status")
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            return None

    def porneste_telemetrie(self, interval: float = 1.0):
        if not self.activ or self._telemetrie_thread is not None:
            return

        def _bucla():
            while not self._telemetrie_event.is_set():
                stare = self.status()
                self.conectat = stare is not None
                if stare is not None:
                    self._distanta_telemetrie = float(stare.get("distance_m", 0.0))
                    if self.on_pozitie:
                        try:
                            self.on_pozitie(self._distanta_telemetrie, stare.get("state", ""))
                        except Exception as e:
                            self._log(f"Eroare callback poziție: {e}")
                    if stare.get("state") != self._ultima_stare:
                        self._ultima_stare = stare.get("state", "")
                self._telemetrie_event.wait(interval)

        self._telemetrie_thread = threading.Thread(target=_bucla, daemon=True, name="robot-telemetrie")
        self._telemetrie_thread.start()

    def opreste_telemetrie(self):
        self._telemetrie_event.set()
        if self._telemetrie_thread is not None:
            self._telemetrie_thread.join(timeout=3)
            self._telemetrie_thread = None

    def inchide(self):
        if self.activ:
            self.stop()
        self.opreste_telemetrie()
        self.navigator.opreste()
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