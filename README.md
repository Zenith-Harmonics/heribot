# heribot

## Digital twin 3D live (PySide6, nativ)

Mediul 3D al muzeului este construit din modelele din `models/` (`muzeu_bucovina.glb` — coridorul cu exponatele L1..L3/R1..R3, și `robot_mecanum.glb` — platforma robotică) și rulează **în timp real** în tab-ul „🗺️ MUZEU 3D” din GUI:

- `Python/vizualizare_3d.py` — widget 3D **nativ PySide6** (`QOpenGLWidget` + PyOpenGL + trimesh): încarcă cele două GLB-uri și le randează direct pe GPU (30-60 fps). Este încorporat ca tab în GUI (`gui.py`), iar starea robotului (stare, nivel audio, obiectiv curent, cameră) îl conduce în timp real: robotul se deplasează lin la exponatul curent, baliza își schimbă culoarea după stare și pulsează cu nivelul audio, camera în modul „urmarire” poate fi orbitată cu mouse-ul (drag = orbitare, rotiță = zoom), iar vitrinele sunt transparente. Poate rula și standalone într-o fereastră proprie, caz în care primește starea prin socket TCP (mesaje JSON pe linie): `python Python/vizualizare_3d.py --port 9878`. Self-test cu măsurare fps și salvare frame: `python Python/vizualizare_3d.py --self-test /tmp/frame.png`.
