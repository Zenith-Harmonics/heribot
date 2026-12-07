# heribot

## Digital twin 3D live (Blender)

Mediul 3D al muzeului este construit din modelele din `models/` (`muzeu_bucovina.glb` — coridorul cu exponatele L1..L3/R1..R3, și `robot_mecanum.glb` — platforma robotică) și rulează **în timp real** în tab-ul „🗺️ MUZEU 3D” din GUI:

- `blender/mediu_3d.py` — construiește scena twin-ului: ancore `Obiectiv_1..6` în fața fiecărui exponat (conform ordinii din `Python/obiective.py`), robotul `heribot`, cameră și iluminare. Poate salva și o scenă statică animată (`blender/heribot_digital_twin.blend` + `blender/randari/preview.png`):

  ```bash
  blender --background --factory-startup --python blender/mediu_3d.py
  ```

- `blender/twin_live.py` — server Blender live: randează scena în buclă și transmite frame-urile PNG prin socket TCP local (`127.0.0.1:9877`); primește de la aplicație starea robotului (`stare` + `nivel` audio), obiectivul curent (robotul se deplasează lin la exponat) și modul camerei (urmărire robot / ansamblu). Baliza robotului își schimbă culoarea după stare și pulsează cu nivelul audio. Implicit randează cu motorul **Workbench** (rapid ~10fps chiar și pe randare software); cu `-- --motor eevee` obții lumină/umbrii mai realiste (mai rapid cu GPU dedicat).

- `Python/vizualizare_3d.py` — widget 3D **nativ PySide6** (`QOpenGLWidget` + PyOpenGL + trimesh): încarcă cele două GLB-uri și le randează direct pe GPU (30-60 fps). Este încorporat ca tab-ul „🗺️ Muzeu 3D (live)” în GUI (`gui.py`), iar starea robotului (stare, nivel audio, obiectiv curent, cameră) îl conduce în timp real. Poate rula și standalone într-o fereastră proprie, caz în care primește aceleași mesaje live prin socket: `python Python/vizualizare_3d.py --port 9878`. Self-test cu măsurare fps: `python Python/vizualizare_3d.py --self-test /tmp/frame.png`.

- `Python/digital_twin.py` — clientul live `DigitalTwin3D`: pornește vizualizarea (implicit mod `qt` = fereastră PySide6; mod `blender` = stream de frame-uri în tab-ul din GUI, vezi `MOD_TWIN_3D` în `config.py`) și îi trimite starea robotului. Demo fără GUI (mod blender, numără frame-urile): `python Python/digital_twin.py`.
