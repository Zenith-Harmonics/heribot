import os
import re
import io
import time
import hashlib
import asyncio
import edge_tts
import pygame
from config import VOCE_GHID, VOCI_DISPONIBILE, CACHE_DIR

try:
    import pyttsx3
    HAS_PYTTSX3 = True
except ImportError:
    HAS_PYTTSX3 = False


class MotorVocal:
    def __init__(self):
        pygame.mixer.init()
        self.cache_ram: dict[str, bytes] = {}
        os.makedirs(CACHE_DIR, exist_ok=True)

    @staticmethod
    def imparte_in_propozitii(text: str) -> list[str]:
        propozitii = re.split(r"(?<=[.!?])\s+", text.strip())
        return [p.strip() for p in propozitii if re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]", p)]

    async def _genereaza_mp3_async(self, text: str, voce: str) -> io.BytesIO:
        communicate = edge_tts.Communicate(text, voce, rate="+5%")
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
            engine.setProperty("rate", 165)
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
                time.sleep(0.35 * (incercare + 1))

        print("⚠️ Edge-TTS indisponibil. Folosesc fallback-ul vocal offline...")
        return self._genereaza_fallback_offline(text)

    def obtine_audio(self, text: str) -> io.BytesIO | None:
        if text in self.cache_ram:
            return io.BytesIO(self.cache_ram[text])

        cheie_hash = hashlib.md5(f"{VOCE_GHID}:{text}".encode("utf-8")).hexdigest()
        cale_fisier = os.path.join(CACHE_DIR, f"{cheie_hash}.audio")

        if os.path.exists(cale_fisier):
            with open(cale_fisier, "rb") as f:
                date_audio = f.read()
            self.cache_ram[text] = date_audio
            return io.BytesIO(date_audio)

        date_audio = self._genereaza_audio_rezilient(text)
        if date_audio:
            self.cache_ram[text] = date_audio
            try:
                with open(cale_fisier, "wb") as f:
                    f.write(date_audio)
            except OSError:
                pass
            return io.BytesIO(date_audio)

        return None

    def reda_buffer(self, audio_fp: io.BytesIO):
        pygame.mixer.music.load(audio_fp)
        pygame.mixer.music.play()

    @staticmethod
    def este_activ() -> bool:
        return pygame.mixer.music.get_busy()

    @staticmethod
    def opreste():
        if pygame.mixer.music.get_busy():
            pygame.mixer.music.stop()