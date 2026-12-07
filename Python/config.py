import os

# True  = Răspunsuri locale (fără cheie API / fără consum de cotă)
# False = Conectat la Gemini API real
MOD_TEST_INITIAL = True

API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = "gemini-3.5-flash-lite"

VOCE_GHID = "ro-RO-AlinaNeural"
VOCI_DISPONIBILE = [VOCE_GHID, "ro-RO-AlinaNeural", "ro-RO-EmilNeural"]
CACHE_DIR = "cache_audio"

CUVINTE_INTRERUPERE = ["stop", "întrebare", "intrebare"]
COMENZI_NEXT = ["mergem mai departe", "mergi mai departe", "următorul", "urmatorul", "continuă", "continua"]
COMENZI_STOP_TUR = ["închide", "la revedere", "pa pa"]

SYSTEM_PROMPT = """
Ești "heribot", un robot-ghid de muzeu inteligent și prietenos, creat pentru a prezenta patrimoniul cultural al Bucovinei.
Reguli:
- Răspunde mereu în limba română, pe un ton cald, captivant și concis (maxim 2-3 propoziții scurte, potrivite pentru a fi citite cu voce tare).
- Folosește informațiile de referință primite despre obiectivul curent pentru a răspunde precis.
- Dacă ești întrebat despre tine, prezintă-te ca "heribot", un ghid digital montat pe o platformă robotică Arduino.
"""