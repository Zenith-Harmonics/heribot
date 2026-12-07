import time
from google import genai
from google.genai import types
from config import API_KEY, GEMINI_MODEL, SYSTEM_PROMPT


class MockResponse:
    def __init__(self, text: str):
        self.text = text


class MockChat:
    def __init__(self, get_obiectiv_fn):
        self.get_obiectiv = get_obiectiv_fn

    def send_message(self, prompt: str) -> MockResponse:
        intrebare = prompt.split("Întrebare vizitator:")[-1].strip().lower()
        obiectiv = self.get_obiectiv()
        time.sleep(0.3)

        if any(cuv in intrebare for cuv in ["cine ești", "cine esti", "despre tine", "robot"]):
            return MockResponse(
                "Sunt heribot, un ghid digital montat pe o platformă robotică Arduino. "
                "Rolul meu este să vă prezint poveștile patrimoniului cultural din Bucovina."
            )
        if any(cuv in intrebare for cuv in ["când", "cand", "an", "construit", "istorie", "detalii"]):
            prima_propozitie = obiectiv["detalii_ai"].split(".")[0]
            return MockResponse(f"Despre {obiectiv['nume']}: {prima_propozitie}.")

        return MockResponse(
            f"Mod test activ. Ai întrebat despre {obiectiv['nume']}: {intrebare}. "
            "Spune mergem mai departe pentru următorul obiectiv."
        )


class AssistantAI:
    def __init__(self, get_obiectiv_fn, mod_test_initial: bool = True):
        self.get_obiectiv = get_obiectiv_fn
        self.mock_backup = MockChat(get_obiectiv_fn)
        self.mod_test = mod_test_initial
        self.chat = None
        self.configureaza(mod_test_initial)

    def configureaza(self, mod_test: bool) -> bool:
        """Returnează True dacă modul cerut a fost activat cu succes."""
        if mod_test or not API_KEY:
            self.mod_test = True
            self.chat = self.mock_backup
            return mod_test

        try:
            client = genai.Client(api_key=API_KEY)
            self.chat = client.chats.create(
                model=GEMINI_MODEL,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.7,
                ),
            )
            self.mod_test = False
            return True
        except Exception:
            self.mod_test = True
            self.chat = self.mock_backup
            return False

    def intreaba(self, text_utilizator: str, obiectiv: dict) -> tuple[str, str | None]:
        """
        Returnează (raspuns_curat, mesaj_eroare_fallback).
        Dacă API-ul eșuează, revine automat pe răspunsul local.
        """
        prompt_contextual = (
            f"[Obiectiv curent: {obiectiv['nume']}]\n"
            f"[Informații de referință despre obiectiv: {obiectiv['detalii_ai']}]\n"
            f"Întrebare vizitator: {text_utilizator}"
        )

        eroare = None
        try:
            raspuns = self.chat.send_message(prompt_contextual)
        except Exception as e:
            eroare = str(e)
            raspuns = self.mock_backup.send_message(prompt_contextual)

        text_curat = raspuns.text.replace("*", "").replace("#", "")
        return text_curat, eroare