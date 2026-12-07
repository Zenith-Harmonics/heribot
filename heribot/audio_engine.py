import os
import re
import io
import time
import random
import hashlib
import asyncio
import threading
import edge_tts
import pygame
from .config import VOCE_GHID, VOCI_DISPONIBILE, CACHE_DIR

try:
    import pyttsx3
    HAS_PYTTSX3 = True
except ImportError:
    HAS_PYTTSX3 = False

CONECTORI_PE_INTENTIE = {
    "NAV": [
        "Cu mare drag, haideți să ne îndreptăm chiar acum spre acel exponat!",
        "Sigur că da, pornim imediat către oprirea cerută!",
        "Cu plăcere, vă conduc chiar acum la acest obiectiv din muzeu!",
        "Bineînțeles, haideți să mergem împreună să îl admirăm de aproape!",
        "Pe loc! Ne deplasăm imediat către acel punct din expoziție.",
        "Excelentă alegere, haideți să vedem despre ce este vorba acolo!",
        "Cu toată plăcerea, urmează o oprire cu adevărat memorabilă!",
    ],
    "REC": [
        "Cu mare drag, am o sugestie excelentă din colecția noastră!",
        "Cu plăcere, haideți să vedem ce comori mai ascunde muzeul nostru!",
        "Bineînțeles, vă recomand imediat o oprire cu totul specială!",
        "Cu toată plăcerea, știu exact ce v-ar captiva în continuare!",
        "Sigur că da, permiteți-mi să vă propun o piesă deosebită din expoziție!",
        "Cu drag, iată ce cred că v-ar plăcea cel mai mult să descoperiți acum!",
        "Desigur, avem câteva exponate remarcabile care merită toată atenția!",
    ],
    "DET": [
        "Cu mare plăcere, haideți să descoperim împreună povestea și detaliile acestui exponat.",
        "Desigur, vă prezint imediat cele mai fascinante detalii despre această piesă.",
        "Cu drag, iată ce face acest exponat atât de valoros în patrimoniul Bucovinei.",
        "Bineînțeles, această piesă ascunde o istorie și o măiestrie aparte.",
        "Cu toată plăcerea, haideți să privim mai atent simbolurile și tehnica din spatele ei.",
        "Sigur că da, vă spun imediat povestea completă a acestui obiect din colecție.",
        "Cu mare drag, merită să cunoașteți toate secretele acestui meșteșug tradițional.",
    ],
    "ANS": [
        "Cu drag vă răspund, iată informația pe care o căutați.",
        "Imediat vă ofer acest detaliu din istoria colecției noastre.",
        "Să clarificăm imediat acest aspect interesant!",
        "Bineînțeles, vă explic chiar acum despre ce este vorba.",
        "Cu plăcere, iată ce trebuie să știți legat de acest subiect.",
        "Sigur că da, am imediat răspunsul pentru dumneavoastră.",
        "Cu mare drag, haideți să lămurim această curiozitate!",
    ],
}

TOATE_REPLICILE_CONECTOR = [
    fraza for lista in CONECTORI_PE_INTENTIE.values() for fraza in lista
]


class MotorVocal:
    def __init__(self):
        # mixer-ul NU se inițializează aici (ALSA face probing lent la startup, cu erori
        # în consolă) — îl pornim lazy la prima redare, când chiar avem nevoie de sunet
        self._mixer_gata = False
        self.cache_ram: dict[str, bytes] = {}
        self._cache_lock = threading.Lock()  # preîncărcarea rulează în thread separat
        os.makedirs(CACHE_DIR, exist_ok=True)

    def _asigura_mixer(self):
        if not self._mixer_gata:
            pygame.mixer.init(frequency=24000, buffer=512)
            self._mixer_gata = True

    @staticmethod
    def imparte_in_propozitii(text: str) -> list[str]:
        propozitii = re.split(r"(?<=[.!?])\s+", text.strip())
        return [p.strip() for p in propozitii if re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]", p)]

    async def _genereaza_mp3_async(self, text: str, voce: str) -> io.BytesIO:
        communicate = edge_tts.Communicate(text, voce, rate="+8%")
        mp3_fp = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                mp3_fp.write(chunk["data"])
        if mp3_fp.getbuffer().nbytes == 0:
            raise RuntimeError("Stream audio gol primit de la Edge-TTS.")
        mp3_fp.seek(0)
        return mp3_fp

    def _genereaza_fallback_offline(self, text: str) -> bytes | None:
        if not HAS_PYTTSX3:
            return None
        try:
            temp_wav = os.path.join(CACHE_DIR, "temp_offline.wav")
            engine = pyttsx3.init()
            engine.setProperty("rate", 170)
            engine.save_to_file(text, temp_wav)
            engine.runAndWait()
            with open(temp_wav, "rb") as f:
                return f.read()
        except Exception:
            return None

    def _genereaza_audio_rezilient(self, text: str) -> bytes | None:
        voci_de_incercat = list(dict.fromkeys(VOCI_DISPONIBILE))

        for incercare in range(3):
            voce_curenta = voci_de_incercat[incercare % len(voci_de_incercat)]
            try:
                mp3_fp = asyncio.run(self._genereaza_mp3_async(text, voce_curenta))
                return mp3_fp.getvalue()
            except Exception as e:
                print(f"⚠️ Eroare Edge-TTS (încercarea {incercare + 1}/3, {voce_curenta}): {e}")
                time.sleep(0.25 * (incercare + 1))

        return self._genereaza_fallback_offline(text)

    def este_in_cache(self, text: str) -> bool:
        """True dacă fraza are deja audio gata (RAM sau disc) — fără generare, non-blocant."""
        with self._cache_lock:
            if text in self.cache_ram:
                return True
        cheie_hash = hashlib.md5(f"{VOCE_GHID}:{text}".encode("utf-8")).hexdigest()
        return os.path.exists(os.path.join(CACHE_DIR, f"{cheie_hash}.audio"))

    def obtine_audio(self, text: str) -> io.BytesIO | None:
        # thread-safe: poate fi apelat și din thread-ul de preîncărcare în fundal;
        # lock-ul acoperă doar cache-ul (generarea TTS rămâne în afara lock-ului,
        # ca să nu blocheze worker-ul când vorbește)
        with self._cache_lock:
            if text in self.cache_ram:
                return io.BytesIO(self.cache_ram[text])

        cheie_hash = hashlib.md5(f"{VOCE_GHID}:{text}".encode("utf-8")).hexdigest()
        cale_fisier = os.path.join(CACHE_DIR, f"{cheie_hash}.audio")

        if os.path.exists(cale_fisier):
            with open(cale_fisier, "rb") as f:
                date_audio = f.read()
            with self._cache_lock:
                self.cache_ram[text] = date_audio
            return io.BytesIO(date_audio)

        date_audio = self._genereaza_audio_rezilient(text)
        if date_audio:
            with self._cache_lock:
                self.cache_ram[text] = date_audio
            try:
                with open(cale_fisier, "wb") as f:
                    f.write(date_audio)
            except OSError:
                pass
            return io.BytesIO(date_audio)

        return None

    def obtine_conector_dupa_intentie(self, intentie: str) -> tuple[str, io.BytesIO | None]:
        cheie = intentie if intentie in CONECTORI_PE_INTENTIE else "ANS"
        text = random.choice(CONECTORI_PE_INTENTIE[cheie])
        return text, self.obtine_audio(text)

    def reda_buffer(self, audio_fp: io.BytesIO):
        self._asigura_mixer()
        pygame.mixer.music.load(audio_fp)
        pygame.mixer.music.play()

    def este_activ(self) -> bool:
        return self._mixer_gata and pygame.mixer.music.get_busy()

    def opreste(self):
        if self._mixer_gata and pygame.mixer.music.get_busy():
            pygame.mixer.music.stop()