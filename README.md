# heribot

Robot-ghid de muzeu AI pentru patrimoniul cultural al Bucovinei — conversație vocală în română, chat text și **digital twin 3D live**.

## Structura proiectului

```
heribot/
├── pyproject.toml          # metadate + dependențe (instalabil: pip install -e .)
├── requirements.txt        # versiuni exacte fixate (pip freeze din .venv)
├── .env.example            # cheile API (MISTRAL_API_KEY / GEMINI_API_KEY) — .env e ignorat
├── models/                 # modelele 3D: muzeu_bucovina.glb, robot_mecanum.glb
├── firmware/               # firmware: ESP32 (server HTTP) + Arduino (motoare)
└── heribot/                # pachetul aplicației
    ├── __main__.py         # entry point: python -m heribot
    ├── main.py             # controller (worker thread, comenzi vocale/chat)
    ├── gui.py              # interfața PySide6 (tab „Panou ghid” + tab „Muzeu 3D”)
    ├── vizualizare_3d.py   # digital twin 3D nativ (QOpenGLWidget + PyOpenGL + trimesh)
    ├── ai_client.py        # Mistral (principal) + Gemini (rezervă) / mock local
    ├── audio_engine.py     # TTS (edge-tts, cache) + redare (pygame) + fallback pyttsx3
    ├── obiective.py        # cele 6 obiective ale turului muzeal
    ├── robot_hardware.py   # client HTTP către ESP32 (robotul fizic)
    └── config.py           # setări și căi
```

## Robot fizic (ESP32 → Arduino)

`firmware/esp32/esp32.ino` pornește un server HTTP pe ESP32 (implicit `http://heribot.local`, mDNS), iar `firmware/arduino/arduino.ino` controlează motoarele prin UART. Aplicația se integrează prin `heribot/robot_hardware.py` (`RobotFizic`, client `httpx`):

- la fiecare schimbare de obiectiv (NEXT / NAV) se trimite deplasarea pe coridor (`/move?meters=…`) + virajul spre partea exponatului (`L`/`R`);
- la STOP / barge-in vocal robotul primește `S` (oprire imediată);
- telemetria (`/status`: distanță, viteză, stare) este sondată la 1s și afișată în jurnal.

**Mod implicit: ROBOT REAL.** În headerul GUI apar un indicator de conexiune (`🤖 ● conectat` / `🤖 ○ deconectat` / `🖥️ SIMULARE`, sondat la 2s) și un toggle 🤖 ROBOT: REAL ↔ SIMULARE. În mod real, turul **nu pornește** (nici vocal, nici din UI) până când ESP32 nu răspunde la `/status`; în mod simulare robotul fizic nu este atins, doar twin-ul 3D. Setări în `.env`: `HERIBOT_ROBOT=1` (implicit; `0` = pornește direct în simulare), `HERIBOT_ESP32_URL=http://<ip-esp32>`. Demo cu server mock: `python -m heribot.robot_hardware`.

### Localizare, navigație și sincronizare

- **Scară:** în scena 3D **1 unitate = 15 cm în realitate** (`SCARA_UNITATE_M = 0.15` în `config.py`; coridorul de 14 unități = **2.1 m reali**). Conversia unități↔metri se face doar la granița cu hardware-ul în `robot_hardware.py` (telemetria `distance_m` vine în metri reali și e împărțită la scară; comenzile `M` primesc metri reali). La fizic: roată Ø60 mm → 18.85 cm/rotație, 1440 tick/rotație → **1 tick = 0.0131 cm**.
- **Deplasare progresivă, fără teleport:** twin-ul glidează liniar spre țintă cu viteză constantă (`_viteza_glide`), iar la `seteaza_distanta` nu se mai sare direct în poziție.
- **Fără mers cu spatele** (nu avem senzori pe spate): dacă delta e negativ, robotul face **rotire 180° (2×90°), merge înainte, apoi rotire 180° înapoi** (`intoarcere_180`).
- **Viraje closed-loop:** comenzile `Q`/`P` (stânga/dreapta) — virajul pe Arduino e măsurat pe **encodere** (`TURN_90_TICKS`, calibrabil) până la 90° exact. Dacă firmware-ul e vechi (fără `Q`/`P`, detectat prin lipsa `TURN_STARTED` în telemetrie), aplicația face automat fallback la virajul temporizat `L`/`R`+`S`. Twin-ul se rotește progresiv cu aceeași viteză (90° / `VIRAJ_MS`), ca să nu avanseze în simulare înaintea fizicului. `TURN_90_TICKS` se calibrează măsurând tick-urile după un viraj real de 90°.
- **Gard-rails (robotul nu iese din sală):** aplicația limitează orice delta `M` la coridorul `[0, 13.5] m` (`CORIDOR_MIN_M/CORIDOR_MAX_M` în `robot_hardware.py`, cu log când se aplică) și twin-ul e clamp-uit la `z ∈ [0, -14]` în `seteaza_distanta()`. Pe robot: senzor frontal HC-SR04 (`OBSTACLE_WAIT`), `S` de urgență procesat și în timpul unei mișcări `M`, failsafe 2.5 s.

- **Unde știe robotul că e:** odometrie 1-DOF din 4 encodere (1440 ticks/rot, roți 60 mm), media pe cele 4 roți, **absolută pe coridor** (zeroată doar la intrare cu `C`); raportată ca `DATA,distance_m,target_m,remaining_m,front_cm,speed,state,event` → ESP32. `M<delta>` e **delta relativ** peste odometria absolută (nu mai face reset la fiecare mișcare). Nu există senzor de orientare — virajele `L`/`R` sunt deschise (temporizate) și eroarea se acumulează la derapaje. (Îmbunătățire viitoare: IMU pentru heading sau marcaje/fiduciali la fiecare exponat.)
- **Unde trebuie să meargă / când se oprește:** aplicația are harta (distanța pe coridor până la fiecare obiectiv + partea). Delta = `țintă − distanța curentă din telemetrie` (sursa de adevăr), trimisă ca `M<delta>`; Arduino oprește la atingerea țintei pe encodere (`MOVING_DIST` → `IDLE` + `TARGET_REACHED`), cu `S` de urgență (procesat și în timpul unei mișcări `M`), senzor frontal HC-SR04 (`OBSTACLE_WAIT`) și failsafe 2.5 s. Virajul spre exponat e temporizat (`L`/`R` + `S`).
- **Sincronizare twin ↔ fizic (bidirecțională):** comenzi App → ESP32 (`/cmd`, `/move`, `/reset`) → UART → Arduino; telemetrie Arduino → ESP32 → App prin **SSE push `/events`** (~200 ms când robotul se mișcă), cu polling `/status` ca fallback. Fiecare pachet împinge `distance_m` în `Twin3DWidget.seteaza_distanta()` și **`heading_deg`** în `seteaza_heading()` — twin-ul se rotește cât și cât se rotește fizicul. **Translație vs rotație din encodere:** la translație toate cele 4 roți au același sens (media crește); la rotație stânga/dreapta au sensuri opuse (media ~0, diferențialul crește) — heading-ul iese din diferențial: `unghi = (dreapta−stânga) × METERS_PER_TICK / TRACK_WIDTH_M` (`TRACK_WIDTH_M` calibrabil în Arduino). La `TARGET_REACHED` twin-ul face **snap absolut pe ancora obiectivului**; `OBSTACLE_WAIT` apare în UI. În simulare pură (fără hardware) ancorele sunt harta și conduc poziția+rotația.
- **Pornirea turului:** pornește doar la comandă — voce («start», «începe», «hai») sau text (butonul ▶️ START / «start» în chat), prin starea `ASTEAPTA_START`.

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

Mediul 3D al muzeului este construit din modelele din `models/` și rulează **în timp real** în  panoul „🗺️ MUZEU 3D” din panoul principal al GUI, prin `heribot/vizualizare_3d.py` (widget `QOpenGLWidget` + PyOpenGL + trimesh, 30-60 fps pe GPU). Starea robotului (stare, nivel audio, obiectiv curent, cameră) îl conduce în timp real: robotul se deplasează lin la exponatul curent, baliza își schimbă culoarea după stare și pulsează cu nivelul audio, camera în modul „urmarire” poate fi orbitată cu mouse-ul (drag = orbitare, rotiță = zoom), iar vitrinele sunt transparente.
