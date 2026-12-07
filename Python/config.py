import os
import shutil

MOD_TEST_INITIAL = True

# Provider 1 (Principal): Mistral AI
MISTRAL_API_KEY = os.environ.get("MISTRAL_API_KEY", "")
MISTRAL_MODEL = "mistral-small-latest"  # Rapid, ieftin și excelent pe română + tag-uri structurate

# Provider 2 (Rezervă): Google Gemini
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = "gemini-3.5-flash-lite"

VOCE_GHID = "ro-RO-EmilNeural"
VOCI_DISPONIBILE = [VOCE_GHID, "ro-RO-AlinaNeural", "ro-RO-EmilNeural"]
CACHE_DIR = "cache_audio"

CUVINTE_INTRERUPERE = ["stop", "întrebare", "intrebare"]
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

# --- Digital twin 3D ---
# Vizualizare nativă PySide6 (implicit) sau stream de frame-uri din Blender.
CALE_RADACINA_PROIECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALE_BLENDER = os.path.join(CALE_RADACINA_PROIECT, "blender")
CALE_SCRIPT_LIVE_3D = os.path.join(CALE_BLENDER, "twin_live.py")
CALE_PREVIEW_3D = os.path.join(CALE_BLENDER, "randari", "preview.png")
PORT_TWIN_3D = 9877  # port TCP local pentru stream-ul live al twin-ului (Blender)
COMANDA_BLENDER = shutil.which("blender") or "blender"

CALE_SCRIPT_VIZ_3D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vizualizare_3d.py")
PORT_VIZ_3D = 9878
MOD_TWIN_3D = "qt"  # "qt" = PySide6 nativ (implicit) | "blender" = stream de frame-uri