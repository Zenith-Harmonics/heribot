# heribot

Robot-ghid de muzeu AI pentru patrimoniul cultural al Bucovinei — conversație vocală în română, chat text și **digital twin 3D live**.

## Structura proiectului

```
heribot/
├── pyproject.toml          # metadate + dependențe (instalabil: pip install -e .)
├── requirements.txt        # versiuni exacte fixate (pip freeze din .venv)
├── .env.example            # cheile API (MISTRAL_API_KEY / GEMINI_API_KEY) — .env e ignorat
├── models/                 # modelele 3D: muzeu_bucovina.glb, robot_mecanum.glb
├── firmware/               # firmware Arduino pentru platforma robotică
└── heribot/                # pachetul aplicației
    ├── __main__.py         # entry point: python -m heribot
    ├── main.py             # controller (worker thread, comenzi vocale/chat)
    ├── gui.py              # interfața PySide6 (tab „Panou ghid” + tab „Muzeu 3D”)
    ├── vizualizare_3d.py   # digital twin 3D nativ (QOpenGLWidget + PyOpenGL + trimesh)
    ├── ai_client.py        # Mistral (principal) + Gemini (rezervă) / mock local
    ├── audio_engine.py     # TTS (edge-tts, cache) + redare (pygame) + fallback pyttsx3
    ├── obiective.py        # cele 6 obiective ale turului muzeal
    └── config.py           # setări și căi
```

## Instalare și rulare

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt     # sau: pip install -e .
# pe Linux: sudo apt install python3-tk portaudio19-dev espeak
cp .env.example .env                          # completează cheile API (opțional; fără chei rulează în Mod Test)
set -a; source .env; set +a                   # sau exportă variabilele manual

python -m heribot                             # aplicația completă (GUI PySide6 + twin 3D live)
```

Digital twin-ul 3D standalone (fereastră proprie, primește stare prin socket TCP):

```bash
python -m heribot.vizualizare_3d --port 9878
python -m heribot.vizualizare_3d --self-test /tmp/frame.png   # măsoară fps și salvează un frame
```

## Digital twin 3D live (PySide6, nativ)

Mediul 3D al muzeului este construit din modelele din `models/` și rulează **în timp real** în tab-ul „🗺️ MUZEU 3D” din GUI, prin `heribot/vizualizare_3d.py` (widget `QOpenGLWidget` + PyOpenGL + trimesh, 30-60 fps pe GPU). Starea robotului (stare, nivel audio, obiectiv curent, cameră) îl conduce în timp real: robotul se deplasează lin la exponatul curent, baliza își schimbă culoarea după stare și pulsează cu nivelul audio, camera în modul „urmarire” poate fi orbitată cu mouse-ul (drag = orbitare, rotiță = zoom), iar vitrinele sunt transparente.
