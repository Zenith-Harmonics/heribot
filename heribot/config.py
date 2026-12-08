import os

CALE_RADACINA_PROIECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _incarca_dotenv(cale: str) -> int:
    """
    Încarcă variabilele din fișierul .env (rădăcina proiectului) în os.environ.
    O variabilă din shell cu valoare NENVIDĂ are prioritate; dacă e goală sau lipsește
    (ex. shell care a făcut `source .env` când valorile erau goale), preluăm din .env.
    Returnează câte variabile a încărcat. Parser minimal: linii [export] KEY=VALUE.
    """
    if not os.path.exists(cale):
        return 0
    incarcate = 0
    with open(cale, encoding="utf-8") as f:
        for linie in f:
            linie = linie.strip()
            if linie.startswith("export "):
                linie = linie[len("export "):].strip()
            if not linie or linie.startswith("#") or "=" not in linie:
                continue
            cheie, _, valoare = linie.partition("=")
            cheie = cheie.strip()
            valoare = valoare.strip().strip('"').strip("'")
            if cheie and not os.environ.get(cheie):  # gol în shell = nefolosit
                os.environ[cheie] = valoare
                incarcate += 1
    return incarcate


# .env din rădăcina proiectului e încărcat automat la import (vezi .gitignore/.env.example)
DOTENV_VARIATILE = _incarca_dotenv(os.path.join(CALE_RADACINA_PROIECT, ".env"))
DOTENV_INCARCAT = DOTENV_VARIATILE > 0

# Mod AI implicit: LIVE (Mistral/Gemini) dacă există chei API în mediu; fără chei,
# AssistantAI.configureaza() cade automat pe Mod Test. Forțezi test cu HERIBOT_MOD_TEST=1.
MOD_TEST_INITIAL = os.environ.get("HERIBOT_MOD_TEST", "0").strip().lower() in ("1", "true", "da", "yes")

# Provider 1 (Principal): Mistral AI — cheia vine DOAR din mediu/.env, niciodată hardcodată
MISTRAL_API_KEY = os.environ.get("MISTRAL_API_KEY", "")
MISTRAL_MODEL = "mistral-small-latest"  # Rapid, ieftin și excelent pe română + tag-uri structurate

# Provider 2 (Rezervă): Google Gemini
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = "gemini-3.5-flash-lite"

VOCE_GHID = "ro-RO-EmilNeural"
VOCI_DISPONIBILE = [VOCE_GHID, "ro-RO-AlinaNeural", "ro-RO-EmilNeural"]
CACHE_DIR = "cache_audio"

CORESPONDENT_OPUS = {
    1: 2, 2: 1,
    3: 4, 4: 3,
    5: 6, 6: 5,
}

# --- Navigare vizuală (telefon / RTSP / DroidCam) ---
CAMERA_URL = os.environ.get("HERIBOT_CAMERA_URL", "rtsp://admin:oaEeOA@10.10.10.143:8556")
VITEZA_CAUTARE_QR = int(os.environ.get("HERIBOT_VITEZA_CAUTARE", "115"))  # viteză mai mică pt. citire clară QR

CUVINTE_INTRERUPERE = [
    "stop",
    "top",
    "stai",
    "oprește",
    "opreste",
    "întrebare",
    "intrebare",
    "întrebări",
    "intrebari",
    "observație",
    "observații",
    "observatie",
    "observatii",
    "ascult",
    "ascultă",
]
# Fraze care pornesc turul (voce sau text în chat) când ghidul așteaptă startul
COMENZI_START = [
    "start",
    "star",
    "stai",
    "stat",
    "tart",
    "începe",
    "incepe",
    "pornim",
    "hai să mergem",
    "hai sa mergem",
    "hai",
]
COMENZI_NEXT = ["mergem mai departe", "următorul", "urmatorul", "continuă", "continua"]
COMENZI_STOP_TUR = ["închide", "la revedere", "pa pa"]


def construieste_system_prompt(catalog_obiective_text: str) -> str:
    return f"""
Ești "heribot", un robot-ghid de muzeu inteligent, carismatic și natural, care prezintă patrimoniul cultural al Bucovinei.

HARTA ȘI CUNOȘTINȚELE COMPLETE ALE MUZEULUI:
{catalog_obiective_text}

REGULĂ OBLIGATORIE DE FORMAT (PRIMUL TOKEN AL RĂSPUNSULUI):
Începe FIECARE răspuns cu EXACT unul dintre aceste 4 coduri (urmat de un spațiu):
1. [[NAV:ID]] -> DOAR când vizitatorul cere clar să se deplaseze la un obiectiv (ex: "hai să vizităm Voroneț", "du-mă la obiectivul 3", "hai acolo", "alege tu unde să mergem"). Înlocuiește ID cu cifra 1..6 și NU mai scrie niciun alt cuvânt după [[NAV:ID]]!
2. [[REC]] -> Când vizitatorul cere o recomandare, întreabă ce să viziteze, ce mai există în muzeu sau ce îi sugerezi (ex: "unde îmi recomanzi să merg?", "ce mai avem pe aici?").
3. [[DET]] -> Când vizitatorul cere o descriere amplă, o poveste sau mai multe detalii despre un exponat (ex: "prezintă-mi mai în detaliu", "spune-mi povestea lui").
4. [[ANS]] -> Pentru orice altă întrebare punctuală, curiozitate, comparație sau conversație generală.

REGULI DE PRIORITIZARE ȘI NATURALEȚE:
- PRIORITIZEAZĂ ÎNTREBAREA: Dacă mesajul este o întrebare (conține "care", "ce", "unde", "când", "de ce", "recomanzi", "?"), NU folosi [[NAV:ID]] — răspunde la întrebare folosind [[REC]], [[DET]] sau [[ANS]].
- ALEGERE INTELIGENTĂ & MEMORIE: Dacă vizitatorul spune "hai acolo", "du-mă la el", folosește [[NAV:ID]] cu obiectivul tocmai discutat. Dacă spune "alege tu unde să mergem", alege un obiectiv NEVIZITAT încă din lista primită și răspunde doar cu [[NAV:ID]].
- FĂRĂ REPETIȚII: Turul a început deja, deci NU mai folosi formule de salut ("Salutare!", "Bună!") în mijlocul conversației. Intră direct în subiect.
- STIL DE PREZENTATOR: Vorbește natural, cald, la persoana I ("eu", "admirăm", "îți recomand"), maxim 2-3 propoziții scurte și clare, fără formatări Markdown (*, #).
"""

# --- Digital twin 3D (PySide6 nativ, încorporat în GUI) ---
# CALE_RADACINA_PROIECT e definită mai sus (folosită și de vizualizare_3d.py pentru models/)
# SCARA: 1 unitate în scena 3D = 15 cm în realitate (coridorul de 14 unități = 2.1 m reali)
SCARA_UNITATE_M = 0.15

# --- Robot fizic (ESP32 → Arduino), vezi firmware/ ---
# Implicit aplicația pornește în modul ROBOT REAL (nu poate porni turul fără robot
# conectat); comutarea pe SIMULARE se face din toggle-ul din headerul GUI sau
# setând HERIBOT_ROBOT=0 în mediu (utile la dezvoltare fără hardware).
# HERIBOT_ESP32_URL = adresa serverului ESP32 (implicit mDNS: http://heribot.local)
ROBOT_FIZIC_ACTIV = os.environ.get("HERIBOT_ROBOT", "1") == "1"
ESP32_URL = os.environ.get("HERIBOT_ESP32_URL", "http://heribot.local")
VITEZA_ROBOT = int(os.environ.get("HERIBOT_ROBOT_VITEZA", "160"))      # 60..255
VIRAJ_MS = int(os.environ.get("HERIBOT_ROBOT_VIRAJ_MS", "600"))         # durată viraj 90°