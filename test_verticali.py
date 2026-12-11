"""Prove senza rete della logica di verticali.py (dati costruiti a mano).  python -I test_verticali.py"""
import datetime as dt, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verticali as V  # noqa: E402

C = V.cfg()
T0 = 1_800_000_000          # istante qualsiasi
M5 = 300


def serie(valori, fine=T0):
    ts = [fine - M5 * (len(valori) - 1 - i) for i in range(len(valori))]
    return ts, valori


def test_regola():
    piatto = [16.9, 16.85, 16.9, 16.95, 16.9, 16.88, 16.9, 16.92, 16.9, 16.95]
    # 1) caso Matthews: base piatta, poi +14% in 20 minuti -> avviso
    ts, px = serie(piatto + [17.0, 18.2, 18.8, 19.3])
    v = V.trova_verticale(ts, px, 16.87, T0 + 60, C)
    assert v and v["tipo"] == "verticale" and 13 < v["salita"] < 15, v
    # 2) stesso titolo due ore dopo, fermo in alto -> nessun avviso (ha gia' scontato)
    ts, px = serie(piatto + [17.0, 18.2, 18.8, 19.3] + [19.3, 19.25, 19.3, 19.28] * 6)
    assert V.trova_verticale(ts, px, 16.87, T0 + 60, C) is None
    # 3) salita lenta e continua (+6% in 2 ore) -> nessun avviso
    ts, px = serie([100 + i * 0.25 for i in range(24)])
    assert V.trova_verticale(ts, px, 100, T0 + 60, C) is None
    # 4) rimbalzo dopo un crollo (base non piatta) -> nessun avviso
    ts, px = serie([100, 99, 97, 95, 93, 91, 90, 89.5, 90, 92, 94])
    assert V.trova_verticale(ts, px, 100, T0 + 60, C) is None
    # 5) picco gia' rientrato per piu' di meta' -> nessun avviso
    ts, px = serie(piatto + [18.5, 19.5, 17.6])
    assert V.trova_verticale(ts, px, 16.87, T0 + 60, C) is None
    # 6) dato vecchio (ultima barra di 30 minuti fa) -> nessun avviso
    ts, px = serie(piatto + [17.0, 18.2, 18.8, 19.3])
    assert V.trova_verticale(ts, px, 16.87, T0 + 1800, C) is None
    # 7) gap alla prima quotazione (+40% sulle prime due barre) -> avviso di tipo gap
    ts, px = serie([6.0, 6.05])
    v = V.trova_verticale(ts, px, 4.27, T0 + 60, C)
    assert v and v["tipo"] == "gap" and v["var_ieri"] > 40, v
    # 7b) titolo USA in seduta regolare: il gap d'apertura non e' una partenza -> nessun avviso
    assert V.trova_verticale(ts, px, 4.27, T0 + 60, C, gap=False) is None
    # 8) apertura di seduta: base vicina a ieri, +6% nelle prime tre barre (caso Micron) con buchi None
    ts, px = serie([727, None, 745, 760, 772])
    v = V.trova_verticale(ts, px, 739.08, T0 + 60, C)
    assert v and v["tipo"] == "verticale" and v["salita"] > 6, v
    # 9) soglia piu' bassa per i titoli con notizia: +3,4% passa solo con soglia 3
    ts, px = serie(piatto + [17.1, 17.48])
    assert V.trova_verticale(ts, px, 16.87, T0 + 60, C) is None
    assert V.trova_verticale(ts, px, 16.87, T0 + 60, C, C["soglia_salita_notizia_pct"])
    # 10) salita a zig-zag (+8% ma con forti passi indietro) -> nessun avviso: non e' dritta
    ts, px = serie(piatto + [17.9, 17.2, 18.3, 17.6, 18.4])
    assert V.trova_verticale(ts, px, 16.87, T0 + 60, C) is None
    print("regola: ok")


def test_formati():
    a = {"spark": {"result": [{"symbol": "MATW", "response": [{"meta": {"chartPreviousClose": 16.87},
         "timestamp": [1, 2], "indicators": {"quote": [{"close": [17.0, 19.3]}]}}]}]}}
    b = {"MATW": {"symbol": "MATW", "timestamp": [1, 2], "close": [17.0, 19.3], "chartPreviousClose": 16.87}}
    assert V.leggi_spark(a) == V.leggi_spark(b) == {"MATW": ([1, 2], [17.0, 19.3], 16.87)}
    nasdaq = ("Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
              "MATW|Matthews International Corporation - Class A Common Stock|Q|N|N|100|N|N\n"
              "QQQ|Invesco QQQ Trust|Q|N|N|100|Y|N\n"
              "ZTEST|Test Company|Q|Y|N|100|N|N\n"
              "ABCDW|ABCD Corp - Warrant|Q|N|N|100|N|N\n"
              "File Creation Time: 1210202609:00|||||||\n")
    altri = ("ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
             "MU.W|Something Warrant|N|MU.W|N|100|N|MU+\n"
             "VXX|iPath Series B S&P 500 VIX Short-Term Futures ETN|Z|VXX|N|100|N|VXX\n"
             "BHC|Bausch Health Companies Inc. Common Stock|N|BHC|N|100|N|BHC\n")
    assert V.leggi_elenco_usa(nasdaq) == ["MATW"] and V.leggi_elenco_usa(altri) == ["BHC"]
    ora = dt.datetime(2026, 12, 10, 14, 0, tzinfo=dt.timezone.utc)
    feed = """<?xml version="1.0" encoding="ISO-8859-1" ?><feed xmlns="http://www.w3.org/2005/Atom">
    <entry><title>8-K - MATTHEWS INTERNATIONAL CORP (0000063296) (Filer)</title>
      <link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/63296/x-index.htm"/>
      <summary type="html">&lt;b&gt;Filed:&lt;/b&gt; 2026-12-10 Item 1.01: Entry into a Material Definitive Agreement Item 9.01: Exhibits</summary>
      <updated>2026-12-10T08:00:12-05:00</updated></entry>
    <entry><title>8-K - OLD NEWS INC (0000000999) (Filer)</title><summary>Item 2.02</summary>
      <updated>2026-12-09T08:00:12-05:00</updated></entry>
    <entry><title>4 - SOMEONE (0000000111) (Reporting)</title><updated>2026-12-10T08:00:12-05:00</updated></entry></feed>"""
    n = V.leggi_feed_8k(feed, {63296: "MATW", 999: "OLD"}, ora, 3)
    assert list(n) == ["MATW"] and n["MATW"]["voci"] == ["1.01", "9.01"], n
    v = {"tipo": "verticale", "salita": 13.5, "base": 16.98, "t_base": 1796907600, "prezzo": 19.27, "var_ieri": 14.3, "minuti": 20}
    d = {"nome": "Matthews International", "valuta": "USD", "borsa": "NasdaqGS", "sessione": "pre-market"}
    m = V.messaggio("MATW", v, d, n["MATW"])
    assert "VERTICALE APPENA PARTITA" in m and "accordo rilevante firmato" in m and "19,27" in m and len(m) < 900
    assert "Affidabilità A" in m
    st = {"titolo": "Bausch Health offers to buy Vanda for $7 a share", "fonte": "Bloomberg", "ora": 1796907600}
    assert "Affidabilità B" in V.messaggio("VNDA", v, d, None, False, st) and "Affidabilità C" in V.messaggio("X", v, d)
    a = {"simbolo": "MATW", "nome": "Matthews", "prezzo": 19.0, "base": 17.0, "quando": 1000, "fatte": set()}
    assert V.esito_verifica(a, 19.6)[0] == "✅ PROSEGUE" and V.esito_verifica(a, 18.7)[0] == "✅ TIENE"
    assert V.esito_verifica(a, 18.0)[0] == "⚠️ IN CALO" and V.esito_verifica(a, 17.3)[0] == "❌ SGONFIATA"
    aperti = [a]
    assert V.verifiche(aperti, {"MATW": ([1], [17.3], 16.87)}, 1000 + 300) == []          # troppo presto
    r1 = V.verifiche(aperti, {"MATW": ([1], [18.9, None], 16.87)}, 1000 + 601)
    r2 = V.verifiche(aperti, {"MATW": ([1], [17.3], 16.87)}, 1000 + 1801)
    assert len(r1) == 1 and "TIENE dopo 10 min" in r1[0] and "SGONFIATA dopo 30 min" in r2[0] and aperti == []
    print("formati: ok\n\n" + m + "\n\n" + r2[0])


def test_orari():
    R = V.ROMA
    f = lambda *a: V.mercati_aperti(dt.datetime(*a, tzinfo=R))
    assert f(2026, 12, 10, 9, 0) and f(2026, 12, 10, 15, 40) and f(2026, 12, 10, 23, 30)
    assert not f(2026, 12, 10, 7, 30) and not f(2026, 12, 12, 12, 0) and not f(2026, 12, 11, 2, 30)
    g = lambda *a: V.fuori_seduta_usa(dt.datetime(*a, tzinfo=R))
    assert g(2026, 12, 10, 14, 0) and g(2026, 12, 10, 23, 0) and not g(2026, 12, 10, 16, 0) and not g(2026, 12, 10, 9, 30)
    w = lambda *a: V.stato_finestre(C, dt.datetime(*a, tzinfo=R))
    assert w(2026, 12, 10, 9, 0) == (True, 0) and w(2026, 12, 10, 17, 44) == (True, 0) and w(2026, 12, 10, 22, 30) == (True, 0)
    assert w(2026, 12, 10, 11, 45) == (False, 60) and w(2026, 12, 10, 18, 0) == (False, 240)
    assert w(2026, 12, 10, 23, 40) == (False, None) and w(2026, 12, 12, 13, 0) == (False, None)
    print("orari: ok")


if __name__ == "__main__":
    test_regola(); test_orari(); test_formati()
