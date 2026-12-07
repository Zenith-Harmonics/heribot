OBIECTIVE_MUZEU = [
    {
        "id": 1,
        "parte": "Stânga",
        "nume": "Bustul lui Ștefan cel Mare",
        "introducere": (
            "Privind pe partea stângă, prima noastră oprire este dedicată bustului lui Ștefan cel Mare, "
            "cel mai cunoscut domnitor al Moldovei medievale. Domnia sa de 47 de ani a transformat Suceava "
            "într-un centru puternic de apărare, cultură și spiritualitate."
        ),
        "detalii_ai": (
            "Ștefan cel Mare a domnit între anii 1457 și 1504 (47 de ani), având capitala și reședința principală la Cetatea de Scaun a Sucevei. "
            "A purtat peste 36 de bătălii pentru apărarea Moldovei, printre care cele de la Vaslui (1475) și Codrii Cosminului (1497). "
            "A ctitorit zeci de biserici și mănăstiri în Bucovina și Moldova, printre care Putna și Voroneț."
        ),
    },
    {
        "id": 2,
        "parte": "Dreapta",
        "nume": "Vitrină cu Ouă Încondeiate",
        "introducere": (
            "Pe partea dreaptă descoperim vitrina cu ouă încondeiate din Bucovina, o artă tradițională "
            "păstrată cu sfințenie în localități precum Ciocănești și Vama. Fiecare motiv geometric "
            "transmite urări de sănătate, belșug și protecție."
        ),
        "detalii_ai": (
            "Tehnica folosește ceară de albine topită aplicată cu un instrument numit chișiță și băi succesive de vopsea. "
            "Comuna Ciocănești este celebră pentru ouăle încondeiate pe fond negru și pentru casele pictate cu aceleași motive tradiționale. "
            "Simboluri des întâlnite: calea rătăcită, spicul de grâu, crucea, steaua și frunza de stejar."
        ),
    },
    {
        "id": 3,
        "parte": "Stânga",
        "nume": "Vitrină cu Vase Ceramice Negre de Marginea",
        "introducere": (
            "Continuăm pe partea stângă cu vitrina dedicată ceramicii negre de Marginea, un meșteșug milenar "
            "unic în Europa. Culoarea neagră intensă nu provine din vopsea, ci dintr-o tehnică specială "
            "de ardere înăbușită a lutului."
        ),
        "detalii_ai": (
            "Comuna Marginea din județul Suceava păstrează o tehnică de olărit veche de peste 2000 de ani, de origine dacică. "
            "Vasele sunt modelate la roata olarului, lustruite cu o piatră de râu înainte de ardere, apoi arse în cuptoare acoperite cu lut și pământ. "
            "Lipsa oxigenului din timpul arderii transformă oxidul de fier din lut în oxid feros, oferind culoarea neagră naturală."
        ),
    },
    {
        "id": 4,
        "parte": "Dreapta",
        "nume": "Scut cu Cap de Bour și Scoarță Tradițională",
        "introducere": (
            "Pe partea dreaptă admirăm scutul cu cap de bour, simbolul istoric al Moldovei, alături de "
            "o scoarță tradițională bucovineană țesută la război. Împreună, ele ilustrează atât identitatea "
            "domnească, cât și măiestria textilelor din gospodăria țărănească."
        ),
        "detalii_ai": (
            "Capul de bour cu o stea între coarne, flancat de o roză și o semilună, este stema istorică a Principatului Moldovei încă din secolul al XIV-lea, de pe vremea lui Petru Mușat. "
            "Scoarța tradițională este un covor de perete țesut manual din lână vopsită cu plante naturale, folosit pentru a izola și împodobi casa bucovineană."
        ),
    },
    {
        "id": 5,
        "parte": "Stânga",
        "nume": "Stâlp Sculptat cu Ramă de Frescă Voroneț",
        "introducere": (
            "Tot pe partea stângă observăm stâlpul sculptat în lemn ce încadrează o ramă cu celebrul "
            "Albastru de Voroneț. Această compoziție îmbină arta cioplitului în lemn din Bucovina cu "
            "pictura murală exterioară a Mănăstirii Voroneț."
        ),
        "detalii_ai": (
            "Mănăstirea Voroneț, supranumită Capela Sixtină a Estului, a fost ctitorită de Ștefan cel Mare în 1488, iar frescele exterioare au fost pictate în 1547. "
            "Celebrul Albastru de Voroneț are la bază pigmentul natural azurit și și-a păstrat intensitatea de peste 470 de ani. "
            "Stâlpii sculptați din lemn cu motive solare și funia răsucită sunt specifici arhitecturii tradiționale din Bucovina."
        ),
    },
    {
        "id": 6,
        "parte": "Dreapta",
        "nume": "Vitrină cu Linguri de Lemn și Ulcioare Pictate",
        "introducere": (
            "Ultima oprire, pe partea dreaptă, prezintă o vitrină cu linguri de lemn sculptate și ulcioare "
            "ceramice pictate. Aceste obiecte îmbină utilitatea zilnică din gospodărie cu rafinamentul "
            "decorativ al meșterilor populari."
        ),
        "detalii_ai": (
            "Lingurile de lemn erau cioplite din esențe tari precum paltinul, fagul sau prunul și decorate cu motive simbolice precum cocoșul, șarpele casei sau rozeta solară. "
            "Ulcioarele pictate, specifice centrelor ceramice precum Rădăuți sau Kuty, sunt smălțuite și decorate cu motive florale și geometrice în culori calde de verde, galben și brun."
        ),
    },
]


class ManagerTraseu:
    def __init__(self):
        self.obiective = OBIECTIVE_MUZEU
        self.index_curent = 0
        self.vizitate: set[int] = {self.obiective[0]["id"]}

    @property
    def total(self) -> int:
        return len(self.obiective)

    def obtine_curent(self) -> dict:
        return self.obiective[self.index_curent]

    def trece_la_urmatorul(self) -> dict | None:
        if self.index_curent + 1 < self.total:
            self.index_curent += 1
            obj = self.obtine_curent()
            self.vizitate.add(obj["id"])
            return obj
        return None

    def mergi_la_id(self, obiectiv_id: int) -> dict | None:
        for idx, obj in enumerate(self.obiective):
            if obj["id"] == obiectiv_id:
                self.index_curent = idx
                self.vizitate.add(obj["id"])
                return obj
        return None

    def genereaza_catalog_complet(self) -> str:
        linii = []
        for obj in self.obiective:
            linii.append(
                f"- ID {obj['id']} | Partea {obj['parte']} | {obj['nume']}: {obj['detalii_ai']}"
            )
        return "\n".join(linii)