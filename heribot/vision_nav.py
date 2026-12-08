"""
vision_nav.py — Navigare vizuală și identificare în timp real pentru heribot:
- Citește fluxul camerei de pe telefon (RTSP, HTTP MJPEG sau index DroidCam).
- Detectează coduri QR (ex. "obiectiv 1", "OBJ:3", "3") cu memorie anti-flicker de 0.6s.
- Clasifică peretele din față/lateral în spațiul HSV:
    * Pereții cu obiective: NEGRU
    * Pereții limită (capăt de hol): GALBEN
- Oferă previzualizare live cu HUD și calibrator interactiv HSV.

Testare directă în consolă:
    python vision_nav.py --sursa "rtsp://admin:admin@10.10.10.143:8556" --afiseaza

Calibrare culori HSV în sala de concurs:
    python vision_nav.py --calibreaza --sursa "rtsp://admin:admin@10.10.10.143:8556"
"""

import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import cv2
import numpy as np

from obiective import OBIECTIVE_MUZEU

CALE_CONFIG_HSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hsv_config.json")

# Valori implicite HSV:
# - Pereții cu obiective = NEGRU
# - Pereții limită (capăt de hol) = GALBEN
CONFIG_HSV_IMPLICIT = {
    "perete_obiective": {"lower": [0, 0, 0], "upper": [179, 140, 55]},
    "perete_limita": {"lower": [18, 85, 85], "upper": [38, 255, 255]},
}

INDEX_OBIECTIVE = {obj["id"]: obj for obj in OBIECTIVE_MUZEU}


@dataclass
class StareViziune:
    tinta_vizuala: str = "NECUNOSCUT (Fără marcaje vizibile)"
    tip_perete: str = "Fără perete marcat"
    qr_text_brut: str | None = None
    qr_obiectiv_id: int | None = None
    qr_obiectiv_nume: str | None = None
    qr_centru_x: float = 0.0          # -1.0 (stânga) .. 0.0 (centru) .. +1.0 (dreapta)
    qr_arie_relativa: float = 0.0     # proporția din cadru ocupată de QR (0.0 .. 1.0)
    eroare_centrare_hol: float = 0.0  # -1.0 .. +1.0
    limita_in_fata: bool = False      # True când banda galbenă (limită) ocupă zona centrală
    fps: float = 0.0
    cadru_debug: np.ndarray | None = None


def incarca_config_hsv() -> dict:
    if os.path.exists(CALE_CONFIG_HSV):
        try:
            with open(CALE_CONFIG_HSV, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return json.loads(json.dumps(CONFIG_HSV_IMPLICIT))


def interpreteaza_cod_qr(text_qr: str) -> tuple[int | None, str]:
    """
    Interpretează textul înscris pe codul QR.
    Acceptă: "obiectiv 1", "Obiectiv 3", "OBJ:2", "OBJ_4", "5" sau numele exponatului.
    """
    curat = text_qr.strip()
    match_id = re.match(r"^(?:obj(?:ectiv)?\s*[:_\-]?\s*)?(\d+)$", curat, re.IGNORECASE)
    if match_id:
        obj_id = int(match_id.group(1))
        obj = INDEX_OBIECTIVE.get(obj_id)
        if obj:
            return obj_id, f"Obiectivul #{obj_id}: {obj['nume']} (Partea {obj['parte']}) [cod: «{curat}»]"
        return obj_id, f"Obiectiv necunoscut #{obj_id} [cod: «{curat}»]"

    curat_mic = curat.lower()
    for obj in OBIECTIVE_MUZEU:
        if curat_mic in obj["nume"].lower() or obj["nume"].lower() in curat_mic:
            return obj["id"], f"Obiectivul #{obj['id']}: {obj['nume']} (Partea {obj['parte']}) [cod: «{curat}»]"

    return None, f"Cod QR: «{curat}»"


class NavigatorVizual:
    """
    Procesează fluxul video în thread separat, identifică la ce se uită robotul
    (cod QR sau tipul peretelui) și actualizează starea thread-safe.
    """

    def __init__(
        self,
        sursa: str | int = 0,
        on_log=None,
        on_cadru=None,
        print_consola: bool = True,
        rotatie_grade: int = 0,  # 0, 90, 180 sau 270 dacă telefonul e montat vertical
    ):
        self.sursa = int(sursa) if str(sursa).isdigit() else str(sursa)
        self.on_log = on_log
        self.on_cadru = on_cadru
        self.print_consola = print_consola
        self.rotatie_grade = rotatie_grade
        self.hsv_cfg = incarca_config_hsv()
        self.stare = StareViziune()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._qr_detector = cv2.QRCodeDetector()
        self._ultima_tinta_raportata: str = ""

        # Memorie scurtă anti-flicker: păstrează ultima detecție QR 0.6s peste cadre blurate
        self._ultim_qr_valid: tuple[float, int | None, str | None, str | None, float, float] | None = None

    def _raporteaza_vizual(self, stare_noua: StareViziune):
        descriere = stare_noua.tinta_vizuala
        if descriere == self._ultima_tinta_raportata:
            return
        self._ultima_tinta_raportata = descriere

        mesaj_consola = f"👁️ [VIZIUNE] Se uită la: {descriere}"
        if stare_noua.qr_text_brut:
            mesaj_consola += f" | Perete fundal: {stare_noua.tip_perete}"

        if self.print_consola:
            print(mesaj_consola, flush=True)
        if self.on_log:
            self.on_log("Viziune", f"Se uită la: {descriere}", "sys")

    def porneste(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._bucla_procesare, daemon=True, name="vision-nav")
        self._thread.start()

    def opreste(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def obtine_stare(self) -> StareViziune:
        with self._lock:
            return StareViziune(
                tinta_vizuala=self.stare.tinta_vizuala,
                tip_perete=self.stare.tip_perete,
                qr_text_brut=self.stare.qr_text_brut,
                qr_obiectiv_id=self.stare.qr_obiectiv_id,
                qr_obiectiv_nume=self.stare.qr_obiectiv_nume,
                qr_centru_x=self.stare.qr_centru_x,
                qr_arie_relativa=self.stare.qr_arie_relativa,
                eroare_centrare_hol=self.stare.eroare_centrare_hol,
                limita_in_fata=self.stare.limita_in_fata,
                fps=self.stare.fps,
                cadru_debug=None if self.stare.cadru_debug is None else self.stare.cadru_debug.copy(),
            )

    def _normalizeaza_url_sursa(self) -> list[str | int]:
        if isinstance(self.sursa, int):
            return [self.sursa]

        url = self.sursa.strip().rstrip("/")
        parti = urlsplit(url)
        are_path = bool(parti.path and parti.path != "/")

        if parti.scheme.lower() == "rtsp":
            if are_path:
                return [url]
            baza = urlunsplit((parti.scheme, parti.netloc, "", parti.query, ""))
            return [
                baza,
                f"{baza}/h264_ulaw.sdp",
                f"{baza}/h264.sdp",
                f"{baza}/live",
            ]

        if are_path:
            return [url]

        return [
            f"{url}/video",
            f"{url}/videofeed",
            f"{url}/mjpeg",
            url,
        ]

    def _deschide_camera(self) -> cv2.VideoCapture:
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"

        for candidat in self._normalizeaza_url_sursa():
            cap = (
                cv2.VideoCapture(candidat)
                if isinstance(candidat, int)
                else cv2.VideoCapture(candidat, cv2.CAP_FFMPEG)
            )
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if cap.isOpened():
                if self.print_consola:
                    print(f"✅ [VIZIUNE] Conectat la fluxul video: {candidat}", flush=True)
                self.sursa = candidat
                return cap
            cap.release()

        return cv2.VideoCapture()

    def _analizeaza_cadru(self, frame: np.ndarray) -> StareViziune:
        if self.rotatie_grade == 90:
            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
        elif self.rotatie_grade == 180:
            frame = cv2.rotate(frame, cv2.ROTATE_180)
        elif self.rotatie_grade == 270:
            frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)

        h_orig, w_orig = frame.shape[:2]
        scala = 640.0 / max(1, w_orig)
        frame_mic = cv2.resize(frame, (640, int(h_orig * scala)))
        h, w = frame_mic.shape[:2]
        debug = frame_mic.copy()

        # 1. Detecție cod QR + persistență 0.6s
        qr_text = None
        qr_obj_id = None
        qr_obj_desc = None
        qr_cx = 0.0
        qr_arie = 0.0
        acum = time.time()

        try:
            data, puncte, _ = self._qr_detector.detectAndDecode(frame_mic)
            if data and puncte is not None:
                qr_text = data.strip()
                qr_obj_id, qr_obj_desc = interpreteaza_cod_qr(qr_text)

                pts = puncte[0].astype(np.int32)
                cv2.polylines(debug, [pts], True, (0, 255, 0), 3)
                cx_px = float(pts[:, 0].mean())
                qr_cx = (cx_px - w / 2.0) / (w / 2.0)
                qr_arie = cv2.contourArea(pts) / float(w * h)
                self._ultim_qr_valid = (acum, qr_obj_id, qr_text, qr_obj_desc, qr_cx, qr_arie)

                cv2.putText(
                    debug,
                    f"QR: {qr_text} (dx={qr_cx:+.2f})",
                    (pts[0][0], max(24, pts[0][1] - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (0, 255, 0),
                    2,
                )
        except cv2.error:
            pass

        if qr_text is None and self._ultim_qr_valid is not None:
            t_qr, u_id, u_txt, u_desc, u_cx, u_arie = self._ultim_qr_valid
            if (acum - t_qr) <= 0.60:
                qr_obj_id, qr_text, qr_obj_desc, qr_cx, qr_arie = u_id, u_txt, u_desc, u_cx, u_arie

        # 2. Analiză benzi colorate pe pereți (Negru = obiective, Galben = perete limită)
        hsv = cv2.cvtColor(frame_mic, cv2.COLOR_BGR2HSV)
        roi_y0, roi_y1 = int(h * 0.20), int(h * 0.85)
        hsv_roi = hsv[roi_y0:roi_y1, :]
        arie_roi = float(hsv_roi.shape[0] * hsv_roi.shape[1])

        lo_ob = np.array(self.hsv_cfg["perete_obiective"]["lower"], dtype=np.uint8)
        hi_ob = np.array(self.hsv_cfg["perete_obiective"]["upper"], dtype=np.uint8)
        masca_ob = cv2.inRange(hsv_roi, lo_ob, hi_ob)

        treime = w // 3
        arie_stanga = float(np.count_nonzero(masca_ob[:, :treime]))
        arie_centru = float(np.count_nonzero(masca_ob[:, treime : 2 * treime]))
        arie_dreapta = float(np.count_nonzero(masca_ob[:, 2 * treime :]))
        total_ob = arie_stanga + arie_centru + arie_dreapta
        procent_ob = total_ob / max(1.0, arie_roi)

        if (arie_stanga + arie_dreapta) > 300:
            eroare_hol = (arie_stanga - arie_dreapta) / (arie_stanga + arie_dreapta)
        else:
            eroare_hol = 0.0

        lo_lim = np.array(self.hsv_cfg["perete_limita"]["lower"], dtype=np.uint8)
        hi_lim = np.array(self.hsv_cfg["perete_limita"]["upper"], dtype=np.uint8)
        masca_lim = cv2.inRange(hsv_roi, lo_lim, hi_lim)

        zona_centrala_lim = masca_lim[:, int(w * 0.20) : int(w * 0.80)]
        procent_limita = np.count_nonzero(zona_centrala_lim) / float(max(1, zona_centrala_lim.size))
        limita_in_fata = procent_limita > 0.16

        if limita_in_fata:
            tip_perete = f"PERETE LIMITĂ GALBEN ({procent_limita * 100:.0f}%)"
        elif procent_ob > 0.03:
            tip_perete = f"PERETE OBIECTIVE NEGRU ({procent_ob * 100:.0f}%)"
        else:
            tip_perete = "Zonă fără marcaje detectate"

        tinta_vizuala = qr_obj_desc if qr_obj_desc is not None else tip_perete

        # HUD + linie de centrare pe cadru
        cv2.line(debug, (w // 2, 36), (w // 2, h), (200, 150, 62), 1)
        cv2.rectangle(debug, (0, 0), (w, 34), (18, 16, 14), -1)
        culoare_hud = (
            (0, 255, 0)
            if qr_obj_desc
            else ((0, 220, 255) if limita_in_fata else (210, 210, 210))
        )
        cv2.putText(
            debug,
            tinta_vizuala[:66],
            (10, 23),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            culoare_hud,
            2,
        )

        return StareViziune(
            tinta_vizuala=tinta_vizuala,
            tip_perete=tip_perete,
            qr_text_brut=qr_text,
            qr_obiectiv_id=qr_obj_id,
            qr_obiectiv_nume=qr_obj_desc,
            qr_centru_x=qr_cx,
            qr_arie_relativa=qr_arie,
            eroare_centrare_hol=eroare_hol,
            limita_in_fata=limita_in_fata,
            cadru_debug=debug,
        )

    def _bucla_procesare(self):
        cap = self._deschide_camera()
        t_anterior = time.perf_counter()
        ultim_emit_gui = 0.0

        while not self._stop_event.is_set():
            if not cap.isOpened():
                if self.print_consola:
                    print(f"⚠️ [VIZIUNE] Reconectare la camera ({self.sursa})...", flush=True)
                time.sleep(1.0)
                cap = self._deschide_camera()
                continue

            ok, frame = cap.read()
            if not ok or frame is None:
                cap.release()
                time.sleep(0.3)
                continue

            stare_noua = self._analizeaza_cadru(frame)
            acum = time.perf_counter()
            stare_noua.fps = 1.0 / max(1e-3, acum - t_anterior)
            t_anterior = acum

            self._raporteaza_vizual(stare_noua)

            if self.on_cadru and stare_noua.cadru_debug is not None and (acum - ultim_emit_gui) >= 0.08:
                ultim_emit_gui = acum
                try:
                    self.on_cadru(stare_noua.cadru_debug)
                except Exception:
                    pass

            with self._lock:
                self.stare = stare_noua

        cap.release()


def ruleaza_calibrator(sursa: str | int):
    """Utilitar interactiv cu slidere HSV pentru calibrarea benzilor în sala de concurs."""
    src = int(sursa) if str(sursa).isdigit() else str(sursa)
    cap = cv2.VideoCapture(src)
    cfg = incarca_config_hsv()

    cv2.namedWindow("Calibrare HSV", cv2.WINDOW_NORMAL)
    tinta = "perete_obiective"

    def seteaza_trackbars(nume_zona: str):
        lo = cfg[nume_zona]["lower"]
        hi = cfg[nume_zona]["upper"]
        cv2.setTrackbarPos("H min", "Calibrare HSV", lo[0])
        cv2.setTrackbarPos("S min", "Calibrare HSV", lo[1])
        cv2.setTrackbarPos("V min", "Calibrare HSV", lo[2])
        cv2.setTrackbarPos("H max", "Calibrare HSV", hi[0])
        cv2.setTrackbarPos("S max", "Calibrare HSV", hi[1])
        cv2.setTrackbarPos("V max", "Calibrare HSV", hi[2])

    for nume, lim in [
        ("H min", 179),
        ("S min", 255),
        ("V min", 255),
        ("H max", 179),
        ("S max", 255),
        ("V max", 255),
    ]:
        cv2.createTrackbar(nume, "Calibrare HSV", 0, lim, lambda _: None)
    seteaza_trackbars(tinta)

    print("Taste: [1] Perete obiective (Negru) | [2] Perete limită (Galben) | [S] Salvează JSON | [Q] Ieșire")

    while True:
        ok, frame = cap.read()
        if not ok:
            time.sleep(0.1)
            continue
        frame = cv2.resize(frame, (640, int(frame.shape[0] * (640.0 / frame.shape[1]))))
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

        lo = [
            cv2.getTrackbarPos("H min", "Calibrare HSV"),
            cv2.getTrackbarPos("S min", "Calibrare HSV"),
            cv2.getTrackbarPos("V min", "Calibrare HSV"),
        ]
        hi = [
            cv2.getTrackbarPos("H max", "Calibrare HSV"),
            cv2.getTrackbarPos("S max", "Calibrare HSV"),
            cv2.getTrackbarPos("V max", "Calibrare HSV"),
        ]
        cfg[tinta] = {"lower": lo, "upper": hi}

        masca = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
        rezultat = cv2.bitwise_and(frame, frame, mask=masca)
        cv2.putText(rezultat, f"Calibrezi: {tinta}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
        cv2.imshow("Calibrare HSV", np.hstack([frame, rezultat]))

        key = cv2.waitKey(1) & 0xFF
        if key == ord("1"):
            tinta = "perete_obiective"
            seteaza_trackbars(tinta)
        elif key == ord("2"):
            tinta = "perete_limita"
            seteaza_trackbars(tinta)
        elif key == ord("s"):
            with open(CALE_CONFIG_HSV, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
            print(f"✅ Salvat în {CALE_CONFIG_HSV}")
        elif key == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    sursa_arg = "0"
    if "--sursa" in sys.argv:
        idx = sys.argv.index("--sursa")
        if idx + 1 < len(sys.argv):
            sursa_arg = sys.argv[idx + 1]

    if "--calibreaza" in sys.argv:
        ruleaza_calibrator(sursa_arg)
    else:
        nav = NavigatorVizual(sursa=sursa_arg, print_consola=True)
        nav.porneste()
        print("Rulez detecția vizuală. Apasă Q în fereastra video (sau Ctrl+C) pentru oprire.")
        try:
            while True:
                st = nav.obtine_stare()
                if "--afiseaza" in sys.argv and st.cadru_debug is not None:
                    cv2.imshow("heribot — Viziune Live", st.cadru_debug)
                    if (cv2.waitKey(16) & 0xFF) == ord("q"):
                        break
                else:
                    time.sleep(0.05)
        except KeyboardInterrupt:
            pass
        finally:
            nav.opreste()
            cv2.destroyAllWindows()