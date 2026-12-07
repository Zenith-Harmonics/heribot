import os
import shutil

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

# --- Digital twin 3D (Blender) ---
# Scena twin-ului este construită din modelele din ../models cu scriptul
# ../blender/mediu_3d.py și salvată ca heribot_digital_twin.blend.
CALE_RADACINA_PROIECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALE_BLENDER = os.path.join(CALE_RADACINA_PROIECT, "blender")
CALE_BLEND_3D = os.path.join(CALE_BLENDER, "heribot_digital_twin.blend")
CALE_SCRIPT_LIVE_3D = os.path.join(CALE_BLENDER, "twin_live.py")
CALE_PREVIEW_3D = os.path.join(CALE_BLENDER, "randari", "preview.png")
PORT_TWIN_3D = 9877  # port TCP local pentru stream-ul live al twin-ului (Blender)
COMANDA_BLENDER = shutil.which("blender") or "blender"

# Vizualizare 3D nativă în PySide6 (QOpenGLWidget) — fereastră separată, fără stream de frame-uri
CALE_SCRIPT_VIZ_3D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vizualizare_3d.py")
PORT_VIZ_3D = 9878
MOD_TWIN_3D = "qt"  # "qt" = PySide6 nativ (implicit) | "blender" = stream de frame-uri în tab-ul din GUI