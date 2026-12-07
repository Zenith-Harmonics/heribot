import re
import json
import time
import httpx
from typing import Iterator
from google import genai
from google.genai import types
from .config import (
    MISTRAL_API_KEY,
    MISTRAL_MODEL,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    construieste_system_prompt,
)
from .obiective import ManagerTraseu

TAG_INTENTIE_PATTERN = re.compile(r"\[\[(NAV|REC|DET|ANS)(?::(\d+))?\]\]")


class MockResponse:
    def __init__(self, text: str):
        self.text = text


class MockChat:
    def __init__(self, traseu: ManagerTraseu):
        self.traseu = traseu
        self.ultimul_obiectiv_recomandat: int | None = None

    def send_message(self, prompt: str) -> MockResponse:
        intrebare = prompt.split("Întrebare vizitator:")[-1].strip().lower()
        obiectiv = self.traseu.obtine_curent()
        time.sleep(0.15)

        este_intrebare = "?" in intrebare or any(
            q in intrebare for q in ["care", "ce ", "unde", "când", "cand", "de ce", "cum", "recomanzi", "sugerezi"]
        )

        if este_intrebare and any(w in intrebare for w in ["recomanzi", "sugerezi", "vizitez", "mai sunt", "obiective"]):
            self.ultimul_obiectiv_recomandat = 5
            return MockResponse(
                "[[REC]] Îți recomand din suflet stâlpul sculptat cu rama de frescă de la Voroneț, la obiectivul 5, "
                "unde poți admira celebrul Albastru de Voroneț vechi de peste 470 de ani!"
            )

        if any(f in intrebare for f in ["acolo", "la el", "recomandat"]) and self.ultimul_obiectiv_recomandat:
            return MockResponse(f"[[NAV:{self.ultimul_obiectiv_recomandat}]]")

        verbe_miscare = ["hai să vizităm", "hai sa vizitam", "mergem la", "du-mă", "du-ma", "vreau la", "sari la", "obiectivul"]
        if not este_intrebare and any(v in intrebare for v in verbe_miscare):
            cuvinte_cheie_obiective = [
                (1, ["1", "unu", "ștefan", "stefan", "bust"]),
                (2, ["2", "doi", "ouă", "oua", "încondeiate", "incondeiate"]),
                (3, ["3", "trei", "marginea", "ceramica", "ceramică", "vase"]),
                (4, ["4", "patru", "scut", "bour", "scoarță", "scoarta"]),
                (5, ["5", "cinci", "voroneț", "voronet", "stâlp", "stalp", "frescă", "fresca"]),
                (6, ["6", "șase", "sase", "linguri", "ulcioare"]),
            ]
            for obj_id, chei in cuvinte_cheie_obiective:
                if any(k in intrebare for k in chei):
                    return MockResponse(f"[[NAV:{obj_id}]]")

        if any(d in intrebare for d in ["detaliu", "detalii", "prezintă", "prezinta", "povestește"]):
            return MockResponse(f"[[DET]] {obiectiv['detalii_ai']}")

        return MockResponse(
            f"[[ANS]] Ne aflăm la {obiectiv['nume']} ({obiectiv['parte']}). "
            "Întreabă-mă orice despre exponatele noastre sau spune-mi unde vrei să mergem!"
        )


class AssistantAI:
    def __init__(self, traseu: ManagerTraseu, mod_test_initial: bool = True):
        self.traseu = traseu
        self.mock_backup = MockChat(traseu)
        self.mod_test = mod_test_initial
        self.gemini_client = None
        self.gemini_chat = None
        self.system_prompt = construieste_system_prompt(traseu.genereaza_catalog_complet())
        self.istoric_mistral: list[dict[str, str]] = []
        self.configureaza(mod_test_initial)

    @property
    def are_chei_api(self) -> bool:
        return bool(MISTRAL_API_KEY or GEMINI_API_KEY)

    def configureaza(self, mod_test: bool) -> bool:
        if mod_test or not self.are_chei_api:
            self.mod_test = True
            self.gemini_client = None
            self.gemini_chat = None
            return mod_test

        self.mod_test = False
        self.istoric_mistral = [{"role": "system", "content": self.system_prompt}]

        # Inițializăm și rezerva Gemini dacă există cheie
        if GEMINI_API_KEY:
            try:
                self.gemini_client = genai.Client(api_key=GEMINI_API_KEY)
                self.gemini_chat = self.gemini_client.chats.create(
                    model=GEMINI_MODEL,
                    config=types.GenerateContentConfig(
                        system_instruction=self.system_prompt,
                        temperature=0.55,
                    ),
                )
            except Exception as e:
                print(f"⚠️ Nu s-a putut inițializa rezerva Gemini: {e}")
                self.gemini_client = None
                self.gemini_chat = None

        return True

    def _construieste_prompt(self, text_utilizator: str, obiectiv: dict) -> str:
        nevizitate = [
            f"{o['id']} ({o['nume']})"
            for o in self.traseu.obiective
            if o["id"] not in self.traseu.vizitate
        ]
        stare_vizita = (
            f"Obiective nevizitate încă: {', '.join(nevizitate)}"
            if nevizitate
            else "Toate obiectivele au fost deja vizitate cel puțin o dată."
        )
        return (
            f"[Poziție curentă: Obiectivul {obiectiv['id']} - {obiectiv['nume']} (Partea {obiectiv.get('parte', '')}) | {stare_vizita}]\n"
            f"Întrebare vizitator: {text_utilizator}"
        )

    def _parseaza_tag_initial(self, buffer: str, stare_navigare: dict) -> tuple[str, bool]:
        match = TAG_INTENTIE_PATTERN.search(buffer)
        if match:
            tip = match.group(1)
            stare_navigare["intentie"] = tip
            if tip == "NAV" and match.group(2):
                stare_navigare["goto_id"] = int(match.group(2))
            curatat = TAG_INTENTIE_PATTERN.sub("", buffer).strip()
            return curatat, True
        return buffer, False

    def _proceseaza_chunkuri_text(
        self, chunk_iter: Iterator[str], stare_navigare: dict
    ) -> Iterator[str]:
        """Primește fragmente brute de text (de la Mistral sau Gemini) și emite propoziții curate."""
        buffer = ""
        tag_detectat = False
        raspuns_complet: list[str] = []

        for chunk_text in chunk_iter:
            if not chunk_text:
                continue
            raspuns_complet.append(chunk_text)
            curat = chunk_text.replace("*", "").replace("#", "")
            buffer += curat

            if not tag_detectat:
                buffer, tag_detectat = self._parseaza_tag_initial(buffer, stare_navigare)
                if tag_detectat:
                    stare_navigare["intentie_gata"].set()
                    if stare_navigare["intentie"] == "NAV":
                        self._salveaza_raspuns_mistral("".join(raspuns_complet))
                        return

            if tag_detectat:
                while True:
                    match = re.search(r"(?<=[.!?])\s+", buffer)
                    if not match:
                        break
                    propozitie = buffer[: match.start()].strip()
                    buffer = buffer[match.end() :]
                    propozitie, _ = self._parseaza_tag_initial(propozitie, stare_navigare)
                    if re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]", propozitie):
                        yield propozitie

        buffer, _ = self._parseaza_tag_initial(buffer, stare_navigare)
        stare_navigare["intentie_gata"].set()
        rest = buffer.strip()
        if re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]", rest):
            yield rest

        self._salveaza_raspuns_mistral("".join(raspuns_complet))

    def _salveaza_raspuns_mistral(self, text_complet: str):
        if text_complet.strip():
            self.istoric_mistral.append({"role": "assistant", "content": text_complet.strip()})
            # Păstrăm ultimele 12 mesaje + system prompt ca să rămână rapid
            if len(self.istoric_mistral) > 13:
                self.istoric_mistral = [self.istoric_mistral[0]] + self.istoric_mistral[-12:]

    def _stream_mistral(self, prompt: str) -> Iterator[str]:
        if not MISTRAL_API_KEY:
            raise RuntimeError("MISTRAL_API_KEY lipsește.")

        self.istoric_mistral.append({"role": "user", "content": prompt})
        headers = {
            "Authorization": f"Bearer {MISTRAL_API_KEY}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        payload = {
            "model": MISTRAL_MODEL,
            "messages": self.istoric_mistral,
            "temperature": 0.55,
            "stream": True,
        }

        try:
            with httpx.Client(timeout=12.0) as client:
                with client.stream(
                    "POST",
                    "https://api.mistral.ai/v1/chat/completions",
                    headers=headers,
                    json=payload,
                ) as response:
                    response.raise_for_status()
                    for linie in response.iter_lines():
                        if not linie or not linie.startswith("data: "):
                            continue
                        data_str = linie[6:].strip()
                        if data_str == "[DONE]":
                            break
                        data_json = json.loads(data_str)
                        delta = data_json["choices"][0].get("delta", {})
                        if "content" in delta and delta["content"]:
                            yield delta["content"]
        except Exception:
            # Scoatem mesajul user nefinalizat dacă cererea a eșuat
            if self.istoric_mistral and self.istoric_mistral[-1]["role"] == "user":
                self.istoric_mistral.pop()
            raise

    def _stream_gemini(self, prompt: str) -> Iterator[str]:
        if not GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY lipsește.")

        if self.gemini_chat is None:
            self.gemini_client = genai.Client(api_key=GEMINI_API_KEY)
            self.gemini_chat = self.gemini_client.chats.create(
                model=GEMINI_MODEL,
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    temperature=0.55,
                ),
            )

        for chunk in self.gemini_chat.send_message_stream(prompt):
            if chunk.text:
                yield chunk.text

    def intreaba_stream(
        self, text_utilizator: str, obiectiv: dict, stare_navigare: dict
    ) -> Iterator[str]:
        """
        Lanț de execuție:
        1. Mod Test -> MockChat
        2. Mistral AI (Principal)
        3. Google Gemini (Fallback 1)
        4. MockChat local (Fallback 2)
        """
        prompt = self._construieste_prompt(text_utilizator, obiectiv)

        if self.mod_test:
            raspuns = self.mock_backup.send_message(prompt).text
            raspuns, _ = self._parseaza_tag_initial(raspuns, stare_navigare)
            stare_navigare["intentie_gata"].set()
            for prop in re.split(r"(?<=[.!?])\s+", raspuns):
                if re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]", prop):
                    yield prop
            return

        # 1. Încercăm Mistral (Principal)
        if MISTRAL_API_KEY:
            try:
                yield from self._proceseaza_chunkuri_text(
                    self._stream_mistral(prompt), stare_navigare
                )
                return
            except Exception as e_mistral:
                print(f"⚠️ Eroare Mistral ({e_mistral}), comut pe rezerva Gemini...")

        # 2. Fallback pe Gemini
        if GEMINI_API_KEY:
            try:
                yield from self._proceseaza_chunkuri_text(
                    self._stream_gemini(prompt), stare_navigare
                )
                return
            except Exception as e_gemini:
                print(f"⚠️ Eroare Gemini ({e_gemini}), comut pe Mock local...")

        # 3. Fallback final pe Mock local
        raspuns = self.mock_backup.send_message(prompt).text
        raspuns, _ = self._parseaza_tag_initial(raspuns, stare_navigare)
        stare_navigare["intentie_gata"].set()
        for prop in re.split(r"(?<=[.!?])\s+", raspuns):
            if re.search(r"[a-zA-ZăâîșțĂÂÎȘȚ0-9]", prop):
                yield prop