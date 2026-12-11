"""Scanner delle salite verticali appena iniziate (solo avvisi di studio, nessun ordine).

Due livelli, senza costi e senza Claude:
1) NOTIZIE: comunicati 8-K appena depositati alla SEC (fonte ufficiale) -> i titoli coinvolti
   vengono sorvegliati per primi e con soglia piu' bassa.
2) PREZZI: serie a 5 minuti di tutto l'universo (universo.csv + elenco completo USA), pre-market
   e after-hours inclusi, lette da Yahoo a blocchi.
Un candidato viene confermato sul grafico completo (volumi, liquidita') e solo allora parte
l'avviso su Telegram. Regola chiave: la salita deve essere partita da pochi minuti da una base piatta.

Uso:  python -I verticali.py prova            un solo ciclo + messaggio di diagnosi
      python -I verticali.py sessione [min]   cicli continui per N minuti (default 330), solo nelle finestre
      python -I verticali.py forzata [min]    come sessione ma anche fuori dalle finestre
"""
import concurrent.futures as cf, csv, datetime as dt, html, json, os, re, sys, time, urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
ROMA, NY = ZoneInfo("Europe/Rome"), ZoneInfo("America/New_York")
YAHOO = "https://query1.finance.yahoo.com/v8/finance/"
SEC_FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include&count=100&output=atom"
SEC_TICKER = "https://www.sec.gov/files/company_tickers.json"
ELENCHI_USA = ["https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
               "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"]
VOCI_8K = {"1.01": "accordo rilevante firmato", "1.02": "accordo rilevante terminato", "2.01": "acquisizione o cessione conclusa",
           "2.02": "risultati trimestrali", "5.02": "cambio ai vertici", "7.01": "comunicazione al mercato",
           "8.01": "altro evento rilevante"}


def cfg():
    with open(os.path.join(BASE, "verticali_config.json"), encoding="utf-8") as f:
        return json.load(f)


def scarica(url, intestazioni=None, attesa=20):
    req = urllib.request.Request(url, headers=intestazioni or UA)
    with urllib.request.urlopen(req, timeout=attesa) as r:
        return r.read()


# ---------------------------------------------------------------- universo

def simboli_universo():
    """Simboli di universo.csv (Europa, USA, Asia) esclusi indici, cambi e crypto."""
    out = []
    with open(os.path.join(BASE, "universo.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            s = r["simbolo"].strip()
            if s and not s.startswith("^") and "=" not in s and not s.endswith("-EUR") and not s.endswith("-USD"):
                out.append(s)
    return out


def leggi_elenco_usa(testo):
    """Elenco ufficiale Nasdaq Trader (campi separati da |): solo azioni ordinarie, niente ETF ne' titoli di prova."""
    righe = testo.splitlines()
    if not righe:
        return []
    testa = righe[0].split("|")
    col = {n: i for i, n in enumerate(testa)}
    isim = col.get("Symbol", col.get("ACT Symbol", 0))
    out = []
    for riga in righe[1:]:
        c = riga.split("|")
        if len(c) < len(testa) or riga.startswith("File Creation Time"):
            continue
        if c[col["ETF"]] == "Y" or c[col["Test Issue"]] == "Y":
            continue
        s, nome = c[isim].strip(), c[col["Security Name"]].lower()
        if not re.fullmatch(r"[A-Z]{1,5}", s):          # esclude warrant, unit, privilegiate (simboli con . $ ecc.)
            continue
        if any(x in nome for x in (" warrant", " unit", " right", "preferred", "depositary shares each", " notes due", "% ",
                                   " etn", " etf", "futures", " fund", "ipath", "proshares", "direxion")):
            continue
        out.append(s)
    return out


def universo(c, diag):
    sim = simboli_universo()
    if c.get("usa_elenco_usa_completo"):
        usa = []
        for u in ELENCHI_USA:
            try:
                usa += leggi_elenco_usa(scarica(u).decode("utf-8", "replace"))
            except Exception as ex:
                diag["errori"].append(f"elenco USA non scaricato ({u.rsplit('/', 1)[-1]}): {type(ex).__name__}")
        diag["usa_completo"] = len(usa)
        sim += usa
    visti, out = set(), []
    for s in sim:
        if s not in visti:
            visti.add(s); out.append(s)
    return out


# ---------------------------------------------------------------- notizie (SEC, fonte ufficiale)

def leggi_feed_8k(xml_testo, cik_ticker, ora, ore):
    """Dal feed Atom dei depositi correnti: {ticker: {"ora", "voci", "link", "societa"}} per gli 8-K recenti."""
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = {}
    for e in ET.fromstring(xml_testo).findall("a:entry", ns):
        titolo = e.findtext("a:title", "", ns)
        m = re.match(r"8-K(?:/A)?\s*-\s*(.+?)\s*\((\d{6,10})\)", titolo)
        if not m:
            continue
        try:
            quando = dt.datetime.fromisoformat(e.findtext("a:updated", "", ns))
        except ValueError:
            continue
        if (ora - quando).total_seconds() > ore * 3600:
            continue
        t = cik_ticker.get(int(m.group(2)))
        if not t:
            continue
        voci = re.findall(r"Item (\d\.\d\d)", e.findtext("a:summary", "", ns))
        link = e.find("a:link", ns)
        if t not in out or quando > out[t]["ora"]:
            out[t] = {"ora": quando, "voci": voci, "societa": m.group(1), "link": link.get("href") if link is not None else ""}
    return out


def notizie(c, diag, memo={}):
    """8-K delle ultime ore. Serve SEC_CONTATTO (la SEC chiede un recapito nell'intestazione delle richieste)."""
    contatto = os.environ.get("SEC_CONTATTO", "").strip()
    if not contatto:
        diag["notizie"] = "saltate (manca SEC_CONTATTO)"
        return {}
    h = {"User-Agent": f"scanner-verticali {contatto}"}
    try:
        if "cik" not in memo:
            dati = json.loads(scarica(SEC_TICKER, h).decode())
            memo["cik"] = {int(v["cik_str"]): v["ticker"] for v in dati.values()}
        out = leggi_feed_8k(scarica(SEC_FEED, h).decode("utf-8", "replace"), memo["cik"],
                            dt.datetime.now(dt.timezone.utc), c["notizie_ore"])
        diag["notizie"] = f"{len(out)} titoli con 8-K recente"
        return out
    except Exception as ex:
        diag["notizie"] = f"errore {type(ex).__name__}"
        return {}


# ---------------------------------------------------------------- prezzi

def leggi_spark(dati):
    """Risposta 'spark' di Yahoo nei due formati noti -> {simbolo: (timestamp, chiusure, chiusura_precedente)}."""
    out = {}
    if isinstance(dati.get("spark"), dict):                      # formato con spark.result[].response[]
        for r in dati["spark"].get("result") or []:
            try:
                x = r["response"][0]
                out[r["symbol"]] = (x.get("timestamp") or [], x["indicators"]["quote"][0].get("close") or [],
                                    x["meta"].get("chartPreviousClose") or x["meta"].get("previousClose"))
            except (KeyError, IndexError, TypeError):
                continue
        return out
    for s, x in dati.items():                                    # formato con un oggetto per simbolo
        if isinstance(x, dict) and "close" in x:
            out[s] = (x.get("timestamp") or [], x.get("close") or [], x.get("chartPreviousClose") or x.get("previousClose"))
    return out


def blocco_spark(simboli):
    u = (YAHOO + "spark?symbols=" + urllib.request.quote(",".join(simboli))
         + "&range=1d&interval=5m")      # con includePrePost Yahoo rifiuta i blocchi di titoli USA (errore 400)
    for tentativo in range(2):
        try:
            return leggi_spark(json.loads(scarica(u).decode()))
        except Exception:
            time.sleep(1.5 * (tentativo + 1))
    return None


def serie_universo(simboli, c, diag):
    n = c["simboli_per_richiesta"]
    blocchi = [simboli[i:i + n] for i in range(0, len(simboli), n)]
    out, falliti = {}, 0
    with cf.ThreadPoolExecutor(c["richieste_parallele"]) as ex:
        for r in ex.map(blocco_spark, blocchi):
            if r is None:
                falliti += 1
            else:
                out.update(r)
    diag["blocchi"], diag["blocchi_falliti"], diag["serie"] = len(blocchi), falliti, len(out)
    return out


def fuori_seduta_usa(adesso=None):
    """True nel pre-market (04:00-09:30 di New York) e nell'after-hours (16:00-20:00), lun-ven."""
    n = (adesso or dt.datetime.now(dt.timezone.utc)).astimezone(NY)
    m = n.hour * 60 + n.minute
    return n.weekday() < 5 and (240 <= m < 570 or 960 <= m < 1200)


def serie_fuori_seduta(simboli, c, diag):
    """Pre-market e after-hours USA: un grafico per titolo (i blocchi non danno i prezzi fuori seduta)."""
    def uno(s):
        try:
            meta, ts, px, _ = grafico(s)
            prec = meta.get("chartPreviousClose") or meta.get("previousClose")
            inizio = (meta.get("currentTradingPeriod") or {}).get("regular", {}).get("start", 0)
            if time.time() < inizio and meta.get("regularMarketPrice"):
                # pre-market: il riferimento e' l'ultima chiusura di seduta (ieri), non quella del giorno prima.
                # Senza questo un titolo salito ieri sembrava "in gap" alla prima quotazione di oggi (falso avviso SEALSQ 11/12).
                prec = meta["regularMarketPrice"]
            return s, (ts, px, prec)
        except Exception:
            return s, None
    out, falliti = {}, 0
    with cf.ThreadPoolExecutor(c.get("grafici_paralleli", 10)) as ex:
        for s, r in ex.map(uno, simboli):
            if r is None:
                falliti += 1
            else:
                out[s] = r
    diag["grafici_usa"], diag["grafici_falliti"] = len(simboli), falliti
    return out


def grafico(simbolo, intervallo="5m", periodo="1d"):
    u = (YAHOO + "chart/" + urllib.request.quote(simbolo)
         + f"?range={periodo}&interval={intervallo}&includePrePost=true")
    r = json.loads(scarica(u).decode())["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    return r["meta"], r.get("timestamp") or [], q.get("close") or [], q.get("volume") or []


# ---------------------------------------------------------------- regola

def trova_verticale(ts, px, prec, ora, c, soglia=None, gap=True):
    """Cerca una salita ripida APPENA partita. ts in secondi, px con eventuali None, prec = chiusura precedente.
    Ritorna None oppure un dizionario con tipo ('verticale' o 'gap'), salita %, base, ora di partenza."""
    soglia = soglia if soglia is not None else c["soglia_salita_pct"]
    p = [(t, x) for t, x in zip(ts, px) if x]
    if len(p) < 2 or ora - p[-1][0] > c["dato_vecchio_min"] * 60:
        return None
    t_ult, ultimo = p[-1]
    fin = [(t, x) for t, x in p if t >= t_ult - c["finestra_min"] * 60]
    prima_fin = [(t, x) for t, x in p if t < fin[0][0]]
    if prima_fin:                       # il punto subito prima della finestra fa parte della possibile base
        fin = [prima_fin[-1]] + fin
    t_base, base = min(fin, key=lambda z: (z[1], -z[0]))          # minimo piu' recente nella finestra
    massimo = max(x for t, x in fin if t >= t_base)
    salita = (ultimo / base - 1) * 100
    var_ieri = (ultimo / prec - 1) * 100 if prec else None
    recente = t_ult - t_base <= (c["finestra_min"] + 10) * 60        # barre rade (titolo poco scambiato): base troppo vecchia
    tratto = [x for t, x in fin if t >= t_base]
    cali = sum(a - b for a, b in zip(tratto, tratto[1:]) if b < a)      # somma dei passi indietro lungo la salita
    dritta = ultimo > base and cali <= c.get("cali_max", 0.2) * (ultimo - base)
    if recente and dritta and salita >= soglia and massimo > base and (ultimo - base) / (massimo - base) >= c["tenuta_min"]:
        pre = [x for t, x in p if t_base - c["base_minuti"] * 60 <= t <= t_base]
        if len(pre) >= 3:
            piatta = (max(pre) / min(pre) - 1) * 100 <= c["base_piatta_max_pct"]
        else:                           # inizio giornata: la base deve essere vicina alla chiusura di ieri
            piatta = bool(prec) and abs(base / prec - 1) * 100 <= c["base_piatta_max_pct"]
        if piatta:
            return {"tipo": "verticale", "salita": salita, "base": base, "t_base": t_base, "prezzo": ultimo,
                    "var_ieri": var_ieri, "minuti": round((t_ult - t_base) / 60)}
    # gap: prime quotazioni della giornata gia' molto sopra la chiusura di ieri (notizia uscita a mercato chiuso).
    # gap=False per i titoli USA in seduta regolare: chi e' gia' salito nel pre-market "apre in gap" alle 15:30
    # senza che parta niente di nuovo (raffica di una ventina di avvisi l'11/12/2026).
    if gap and prec and t_ult - p[0][0] <= c["finestra_min"] * 60 and var_ieri >= c["soglia_gap_pct"] and ultimo >= max(x for _, x in p) * 0.97:
        return {"tipo": "gap", "salita": var_ieri, "base": prec, "t_base": p[0][0], "prezzo": ultimo,
                "var_ieri": var_ieri, "minuti": round((t_ult - p[0][0]) / 60)}
    return None


def conferma(simbolo, v, c, notizia=False):
    """Controlli sul grafico completo: prezzo minimo, liquidita' media, volume della salita. Ritorna (ok, dettagli)."""
    meta, ts, px, vol = grafico(simbolo)
    d = {"nome": meta.get("longName") or meta.get("shortName") or simbolo, "valuta": meta.get("currency") or "",
         "borsa": meta.get("fullExchangeName") or meta.get("exchangeName") or ""}
    tipo = (meta.get("instrumentType") or "EQUITY").upper()
    if tipo != "EQUITY" or re.search(r"\b(ETN|ETF|ETP|Fund|Futures|Trust)\b", d["nome"]):
        d["scarto"] = "non e' un'azione (ETF/ETN/fondo)"      # es. iPath VXX: non interessa e spesso non e' su Scalable
        return False, d
    if v["prezzo"] < c["prezzo_min"]:
        d["scarto"] = "prezzo basso"
        return False, d
    try:
        _, _, cg, vg = grafico(simbolo, "1d", "1mo")
        gg = [(a, b) for a, b in zip(cg[:-1], vg[:-1]) if a and b][-10:]
        d["liquidita"] = sum(a * b for a, b in gg) / len(gg) if gg else 0
        if d["valuta"] in ("GBp", "GBX", "ZAc", "ILA"):      # quotazioni in centesimi
            d["liquidita"] /= 100
    except Exception:
        d["liquidita"] = None
    if d["liquidita"] is not None and d["liquidita"] < c["liquidita_min_usd"]:
        d["scarto"] = f"liquidita' {d['liquidita'] / 1e6:.1f} mln"
        return False, d
    if v["tipo"] == "verticale":
        if d["liquidita"] is not None and d["liquidita"] >= c.get("liquidita_grande_usd", 1e9):
            minimo = c["soglia_salita_pct"]                    # colossi: un +4% in pochi minuti e' gia' eccezionale
        elif notizia:
            minimo = c.get("soglia_forte_notizia_pct", 5)
        else:
            minimo = c.get("soglia_forte_pct", 7)
        if v["salita"] < minimo:
            d["scarto"] = f"salita debole (+{v['salita']:.1f}% < {minimo}%)"
            return False, d
    reg = meta.get("currentTradingPeriod", {}).get("regular", {})
    in_seduta = reg.get("start", 0) <= v["t_base"] <= reg.get("end", 0)
    d["sessione"] = "seduta" if in_seduta else ("pre-market" if v["t_base"] < reg.get("start", 0) else "after-hours")
    barre = [(t, q) for t, q in zip(ts, vol) if q]
    dopo = [q for t, q in barre if t >= v["t_base"]]
    prima = [q for t, q in barre if t < v["t_base"]]
    d["volume_salita"] = sum(dopo)
    if in_seduta and len(prima) >= 3 and dopo:   # fuori seduta Yahoo spesso non da' i volumi: nessun filtro
        d["volume_multiplo"] = (sum(dopo) / len(dopo)) / (sum(prima) / len(prima))
        if d["volume_multiplo"] < c["volume_multiplo_min"]:
            d["scarto"] = f"volume {d['volume_multiplo']:.1f}x"
            return False, d
    return True, d


def titolo_notizia(simbolo, ore=6):
    """Notizia di stampa piu' recente sul titolo (ultime ore), oppure None. Fonte: ricerca Yahoo."""
    import urllib.parse
    u = "https://query2.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": simbolo, "quotesCount": 0, "newsCount": 8})
    try:
        voci = json.loads(scarica(u).decode()).get("news") or []
    except Exception:
        return None
    limite = time.time() - ore * 3600
    buone = [n for n in voci if (n.get("providerPublishTime") or 0) >= limite
             and (not n.get("relatedTickers") or simbolo in n["relatedTickers"])]
    if not buone:
        return None
    n = max(buone, key=lambda x: x["providerPublishTime"])
    return {"titolo": n.get("title", ""), "fonte": n.get("publisher", ""), "ora": n["providerPublishTime"]}


def grado(d, notizia_sec, stampa):
    """A = comunicato ufficiale (8-K); B = notizia di stampa oppure volumi forti in seduta; C = nessuna notizia trovata."""
    if notizia_sec:
        return "A", "comunicato ufficiale"
    if stampa:
        return "B", "notizia di stampa"
    if (d.get("volume_multiplo") or 0) >= 5:
        return "B", "volumi molto forti, notizia non trovata"
    return "C", "nessuna notizia trovata: possibile voce o movimento tecnico"


# ---------------------------------------------------------------- avviso

def num(x, dec=2):
    return f"{x:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def messaggio(simbolo, v, d, notizia=None, prosegue=False, stampa=None):
    e = html.escape
    g, perche = grado(d, notizia, stampa)
    hh = lambda t: dt.datetime.fromtimestamp(t, ROMA).strftime("%H:%M")
    testa = "📈 PROSEGUE" if prosegue else ("🚀 VERTICALE APPENA PARTITA" if v["tipo"] == "verticale" else "⚡ GAP ALLA PRIMA QUOTAZIONE")
    L = [f"<b>{testa}: {e(d['nome'])}</b> ({e(simbolo)}, {e(d['borsa'])})",
         f"{ {'A': '🟢', 'B': '🟡', 'C': '🔴'}[g] } <b>Affidabilità {g}</b>: {perche}",
         f"ora <b>{num(v['prezzo'])} {e(d['valuta'])}</b> · <b>+{num(v['salita'], 1)}%</b> in {v['minuti']} min"
         + (f" · {v['var_ieri']:+.1f}% da ieri".replace(".", ",") if v["var_ieri"] is not None else "")]
    if v["tipo"] == "verticale":
        L.append(f"partenza {hh(v['t_base'])} da {num(v['base'])} · base piatta · {d.get('sessione', '')}")
    else:
        L.append(f"prima quotazione {hh(v['t_base'])} · chiusura di ieri {num(v['base'])} · {d.get('sessione', '')}")
    if d.get("volume_multiplo"):
        L.append(f"volume {num(d['volume_multiplo'], 1)}× la media delle barre precedenti")
    elif d.get("sessione") != "seduta":
        L.append("volumi fuori seduta non disponibili: prezzo da verificare")
    if notizia:
        voci = ", ".join(VOCI_8K.get(x, f"voce {x}") for x in notizia["voci"]) or "comunicato"
        L.append(f"📰 8-K delle {notizia['ora'].astimezone(ROMA).strftime('%H:%M')}: {e(voci)}\n{e(notizia['link'])}")
    if stampa:
        L.append(f"🗞 {hh(stampa['ora'])} {e(stampa['fonte'])}: {e(stampa['titolo'][:160])}")
    L.append("<i>Tra 10 e 30 minuti ti scrivo se tiene o si sgonfia.</i>")
    L.append(f"grafico: https://www.tradingview.com/chart/?symbol={urllib.request.quote(simbolo.split('.')[0])}&interval=5")
    L.append("<i>Avviso a regole, per studio. Verifica che sia negoziabile su Scalable.</i>")
    return "\n".join(L)


def esito_verifica(a, prezzo):
    """Confronto col momento dell'avviso: quanto della salita iniziale e' rimasto."""
    tenuta = (prezzo - a["base"]) / (a["prezzo"] - a["base"]) if a["prezzo"] > a["base"] else 0
    var = (prezzo / a["prezzo"] - 1) * 100
    if var >= 2:
        return "✅ PROSEGUE", var, tenuta
    if tenuta >= 0.7:
        return "✅ TIENE", var, tenuta
    if tenuta >= 0.4:
        return "⚠️ IN CALO", var, tenuta
    return "❌ SGONFIATA", var, tenuta


def verifiche(aperti, serie, ora, minuti=(10, 30)):
    """Per ogni avviso inviato manda l'esito dopo 10 e dopo 30 minuti. Ritorna i messaggi da inviare."""
    out = []
    for a in aperti:
        ts_px = serie.get(a["simbolo"])
        if not ts_px:
            continue
        validi = [x for x in ts_px[1] if x]
        if not validi:
            continue
        for m in minuti:
            if m not in a["fatte"] and ora - a["quando"] >= m * 60:
                a["fatte"].add(m)
                et, var, tenuta = esito_verifica(a, validi[-1])
                out.append(f"<b>{et} dopo {m} min: {html.escape(a['nome'])}</b> ({html.escape(a['simbolo'])})\n"
                           f"ora {num(validi[-1])} · {var:+.1f}% dall'avviso ({num(a['prezzo'])}) · "
                           f"resta il {max(0, round(tenuta * 100))}% della salita iniziale".replace(".", ",", 1))
                break
    aperti[:] = [a for a in aperti if len(a["fatte"]) < len(minuti) and ora - a["quando"] < 3600]
    return out


def invia(testo):
    """Manda il testo su Telegram (segreti TELEGRAM_TOKEN e TELEGRAM_CHAT_ID); senza segreti stampa soltanto."""
    token, chat = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("--- (Telegram non configurato) ---\n" + re.sub(r"<[^>]+>", "", testo), flush=True)
        return
    dati = json.dumps({"chat_id": chat, "text": testo[:4000], "parse_mode": "HTML", "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=dati,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
    except Exception as ex:                     # mai stampare l'indirizzo: contiene il token
        print(f"invio Telegram non riuscito: {type(ex).__name__}", flush=True)


# ---------------------------------------------------------------- ciclo

def mercati_aperti(adesso=None):
    """Lun-ven dalle 08:00 ora italiana (Europa) alle 20:00 di New York (fine after-hours)."""
    a = adesso or dt.datetime.now(dt.timezone.utc)
    r, n = a.astimezone(ROMA), a.astimezone(NY)
    return r.weekday() < 5 and r.hour >= 8 and (n.hour < 20 or n.date() < r.date())


def stato_finestre(c, adesso=None):
    """Finestre di lavoro (ora italiana, lun-ven). Ritorna (attiva, minuti alla prossima apertura di oggi o None)."""
    r = (adesso or dt.datetime.now(dt.timezone.utc)).astimezone(ROMA)
    if r.weekday() >= 5:
        return False, None
    m = r.hour * 60 + r.minute
    prossima = None
    for inizio, fine in c.get("finestre") or [["08:00", "23:59"]]:
        a, b = (int(x[:2]) * 60 + int(x[3:]) for x in (inizio, fine))
        if a <= m < b:
            return True, 0
        if m < a and (prossima is None or a - m < prossima):
            prossima = a - m
    return False, prossima


def ciclo(simboli, c, avvisati, diag, aperti=None):
    aperti = aperti if aperti is not None else []
    ora = time.time()
    news = notizie(c, diag)
    extra = [t for t in news if t not in set(simboli)]
    serie = serie_universo(simboli + extra, c, diag)
    if fuori_seduta_usa():      # titoli USA con prezzo sufficiente: prezzi fuori seduta dal grafico singolo
        usa = [s for s, (ts, px, prec) in serie.items() if "." not in s and (prec or 0) >= c["prezzo_min"]]
        serie.update(serie_fuori_seduta(usa, c, diag))
    for testo in verifiche(aperti, serie, ora):
        invia(testo)
    candidati = []
    # Yahoo da' molte borse non americane con 15-20 minuti di ritardo: per quei titoli si accetta un dato piu' vecchio
    c_estero = dict(c, dato_vecchio_min=c.get("dato_vecchio_estero_min", 25))
    fuori = fuori_seduta_usa()
    eta = {"entro_12": 0, "entro_25": 0, "oltre": 0}
    for s, (ts, px, prec) in serie.items():
        estero = "." in s
        if estero and ts:
            ult = max((t for t, x in zip(ts, px) if x), default=0)
            eta["entro_12" if ora - ult <= 720 else "entro_25" if ora - ult <= 1500 else "oltre"] += 1
        soglia = c["soglia_salita_notizia_pct"] if s in news else c["soglia_salita_pct"]
        v = trova_verticale(ts, px, prec, ora, c_estero if estero else c, soglia, gap=estero or fuori)
        if not v:
            continue
        gia = avvisati.get(s)
        if gia and v["prezzo"] < gia * (1 + c["prosegue_pct"] / 100):
            continue
        candidati.append((s in news, v["salita"], s, v, bool(gia)))
    diag["eta_dati_esteri"] = eta
    candidati.sort(reverse=True)                      # prima quelli con notizia, poi per forza della salita
    diag["candidati"] = len(candidati)
    inviati = 0
    for _, _, s, v, prosegue in candidati:
        if inviati >= c["max_avvisi_per_ciclo"]:
            break
        try:
            ok, d = conferma(s, v, c, s in news)
        except Exception as ex:
            diag["errori"].append(f"conferma {s}: {type(ex).__name__}")
            continue
        stampa = None
        if ok:
            stampa = titolo_notizia(s)
            if grado(d, news.get(s), stampa)[0] == "C" and not c.get("avvisa_senza_notizia", False):
                # senza comunicato, senza notizia di stampa e senza volumi molto forti: l'11/12 erano quasi tutte
                # salite sgonfiate in pochi minuti. Si riprova ai cicli successivi: la notizia puo' uscire dopo.
                ok, d["scarto"] = False, "nessuna notizia ne' volumi forti"
        if ok or not d.get("scarto", "").startswith(("salita debole", "nessuna notizia")):
            avvisati[s] = v["prezzo"]                 # non riprovare a ogni ciclo (salvo salita debole: puo' accelerare)
        print(f"  candidato {s}: {v['tipo']} +{v['salita']:.1f}% in {v['minuti']} min a {v['prezzo']:.2f} -> "
              + ("AVVISO" if ok else "scartato (" + d.get("scarto", "?") + ")"), flush=True)
        if ok:
            invia(messaggio(s, v, d, news.get(s), prosegue, stampa))
            aperti.append({"simbolo": s, "nome": d["nome"], "prezzo": v["prezzo"], "base": v["base"], "quando": ora, "fatte": set()})
            inviati += 1
    diag["avvisi"] = inviati
    return inviati


def diagnosi(diag, durata):
    L = ["<b>🔧 Scanner verticali — diagnosi</b>",
         f"universo {diag.get('universo', 0)} simboli (elenco USA completo: {diag.get('usa_completo', '—')})",
         f"serie lette {diag.get('serie', 0)} · blocchi falliti {diag.get('blocchi_falliti', 0)}/{diag.get('blocchi', 0)}",
         (f"fuori seduta USA: {diag['grafici_usa']} grafici, {diag['grafici_falliti']} falliti" if "grafici_usa" in diag
          else "fuori seduta USA: non attivo in questo momento"),
         f"notizie SEC: {diag.get('notizie', '—')}" + (f" · stampa: {diag['stampa']}" if "stampa" in diag else ""),
         f"candidati {diag.get('candidati', 0)} · avvisi {diag.get('avvisi', 0)} · durata ciclo {durata:.0f} s"]
    L += [f"⚠️ {html.escape(x)}" for x in diag["errori"][:8]]
    return "\n".join(L)


def sonda(simboli):
    """Misura cosa accetta Yahoo: blocchi con e senza fuori seduta, ritmo dei grafici singoli. Solo stampa."""
    import urllib.error

    def prova(url, conta):
        try:
            return 200, conta(json.loads(scarica(url).decode()))
        except urllib.error.HTTPError as ex:
            return ex.code, (ex.read()[:120].decode("utf-8", "replace") if ex.code != 429 else "")
        except Exception as ex:
            return type(ex).__name__, ""

    def spark(blocco, extra):
        return prova(YAHOO + "spark?symbols=" + urllib.request.quote(",".join(blocco)) + "&range=1d&interval=5m" + extra,
                     lambda d: len(leggi_spark(d)))

    def chart(sim):
        return prova(YAHOO + "chart/" + sim + "?range=1d&interval=5m&includePrePost=true",
                     lambda d: len(d["chart"]["result"][0].get("timestamp") or []))[0]
    usa = [x for x in simboli if "." not in x]
    eur = [x for x in simboli if "." in x]
    print("USA con fuori seduta:", spark(usa[:20], "&includePrePost=true"), flush=True)
    print("USA senza fuori seduta:", spark(usa[:20], ""), spark(usa[3000:3020], ""), flush=True)
    print("Europa con fuori seduta:", spark(eur[:20], "&includePrePost=true"), flush=True)
    r = leggi_spark(json.loads(scarica(YAHOO + "spark?symbols=" + ",".join(usa[:3]) + "&range=1d&interval=5m").decode()))
    for k, (ts, px, prec) in r.items():
        print("esempio", k, len(ts), ts[:1], ts[-1:], px[-2:], prec, int(time.time()), flush=True)
    t0 = time.time()
    with cf.ThreadPoolExecutor(8) as ex:
        esiti = list(ex.map(lambda b: spark(b, "")[0], [usa[i:i + 20] for i in range(0, len(usa), 20)]))
    print(f"tutti i blocchi USA senza fuori seduta: ok {esiti.count(200)}/{len(esiti)}, codici {sorted(set(map(str, esiti)))}, {time.time() - t0:.0f}s", flush=True)
    for fili in (4, 10):
        t0 = time.time()
        with cf.ThreadPoolExecutor(fili) as ex:
            esiti = list(ex.map(chart, usa[200:600]))
        print(f"400 grafici singoli con fuori seduta, {fili} in parallelo: ok {esiti.count(200)}/400, "
              f"codici {sorted(set(map(str, esiti)))}, {time.time() - t0:.0f}s", flush=True)
        time.sleep(15)


def main():
    modo = sys.argv[1] if len(sys.argv) > 1 else "prova"
    minuti = int(sys.argv[2]) if len(sys.argv) > 2 else 330
    c = cfg()
    diag = {"errori": []}
    simboli = universo(c, diag)
    diag["universo"] = len(simboli)
    if modo == "sonda":
        return sonda(simboli)
    avvisati, aperti, fine, n = {}, [], time.time() + minuti * 60, 0
    while True:
        t0 = time.time()
        diag["errori"] = diag["errori"][-8:]
        attiva, attesa = stato_finestre(c)
        if modo == "sessione" and not attiva:       # "forzata" = sessione che ignora le finestre (avvio a mano)
            if attesa is None or attesa > 100 or time.time() + attesa * 60 > fine:
                print("fuori dalle finestre di lavoro: fine sessione", flush=True)
                break
            print(f"attendo l'apertura della finestra tra {attesa} min", flush=True)   # avvio anticipato contro i ritardi di GitHub
            time.sleep(min(attesa * 60, 300))
            continue
        ciclo(simboli, c, avvisati, diag, aperti)
        n += 1
        print(f"ciclo {n}: {json.dumps({k: v for k, v in diag.items() if k != 'errori'}, ensure_ascii=False)}", flush=True)
        if modo == "prova":       # controllo della fonte delle notizie di stampa su un titolo molto seguito
            st = titolo_notizia("MU", 48)
            diag["stampa"] = f"ok ({st['fonte']})" if st else "nessun titolo letto"
        guasto = diag.get("blocchi_falliti", 0) > diag.get("blocchi", 1) * 0.1
        if modo == "prova" or (guasto and not diag.get("guasto_segnalato")):
            diag["guasto_segnalato"] = guasto      # in sessione scrive solo se la lettura dei prezzi non funziona
            invia(diagnosi(diag, time.time() - t0))
        if modo == "prova" or time.time() + c["ciclo_secondi"] > fine:
            break
        time.sleep(max(5, c["ciclo_secondi"] - (time.time() - t0)))

if __name__ == "__main__":
    main()
