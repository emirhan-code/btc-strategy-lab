"""Bot paneli:  .venv/bin/streamlit run panel.py"""
from __future__ import annotations

import json
import sqlite3

import pandas as pd
import streamlit as st

from kripto.ayarlar import PROJE, yukle

st.set_page_config(page_title="Kripto Bot", layout="wide")
st.title("Kripto Bot Paneli")


def tarihe(seri: pd.Series) -> pd.Series:
    return pd.to_datetime(seri, unit="ms", utc=True).dt.tz_convert("Europe/Istanbul").dt.tz_localize(None)


def dusus(seri: pd.Series) -> float:
    return float((1 - seri / seri.cummax()).max()) if len(seri) else 0.0


try:
    ayar = yukle()
    baslangic = float(ayar.baslangic_sermaye)
except Exception as e:  # noqa: BLE001
    ayar, baslangic = None, None
    st.warning(f"config.toml okunamadı: {e}")

bot_sekmesi, lab_sekmesi, test_sekmesi = st.tabs(["Bot durumu", "Laboratuvar", "Tek geçmiş test"])

with bot_sekmesi:
    dbler = sorted((PROJE / "veri").glob("*.db"))
    if not dbler:
        st.info("Bot henüz hiç çalışmamış. Başlatmak için: `.venv/bin/python bot.py`")
    else:
        adlar = [d.stem for d in dbler]
        varsayilan = adlar.index(ayar.mod) if ayar and ayar.mod in adlar else 0
        mod = st.selectbox("Mod", adlar, index=varsayilan)
        con = sqlite3.connect(f"file:{PROJE / 'veri' / (mod + '.db')}?mode=ro", uri=True)
        sermaye = pd.read_sql("SELECT zaman, sermaye, fiyat FROM sermaye ORDER BY zaman", con)
        islemler = pd.read_sql("SELECT * FROM islemler ORDER BY id DESC", con)
        kararlar = pd.read_sql("SELECT * FROM kararlar ORDER BY id DESC LIMIT 100", con)
        poz = pd.read_sql("SELECT * FROM pozisyon", con)
        con.close()

        if sermaye.empty:
            st.info("Henüz kayıt yok.")
        else:
            ilk = baslangic or float(sermaye["sermaye"].iloc[0])
            simdi = float(sermaye["sermaye"].iloc[-1])
            satislar = islemler[islemler["yon"] == "SAT"]
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Sermaye", f"{simdi:,.2f}", f"%{(simdi / ilk - 1) * 100:+.2f}")
            c2.metric("En büyük düşüş", f"%{dusus(sermaye['sermaye']) * 100:.1f}")
            c3.metric("Kapanan işlem", len(satislar))
            kazanma = (satislar["kar"] > 0).mean() * 100 if len(satislar) else 0
            c4.metric("Kazanma oranı", f"%{kazanma:.0f}")

            if poz.empty:
                st.write("Açık pozisyon yok.")
            else:
                p = poz.iloc[0]
                anlik = float(sermaye["fiyat"].iloc[-1])
                stop = f"stop {p['stop']:,.2f}" if p["stop"] > 0 else "stop yok"
                st.success(f"Açık pozisyon: {p['miktar']:.5f} @ {p['giris_fiyati']:,.2f} | "
                           f"{stop} | son fiyat {anlik:,.2f}")

            grafik = sermaye.assign(tarih=tarihe(sermaye["zaman"])).set_index("tarih")
            st.subheader("Sermaye")
            st.line_chart(grafik[["sermaye"]])

            st.subheader("İşlemler")
            if islemler.empty:
                st.write("Henüz işlem yok.")
            else:
                st.dataframe(islemler.assign(zaman=tarihe(islemler["zaman"])).drop(columns="id"),
                             hide_index=True, width="stretch")

            st.subheader("Son kararlar")
            sutunlar = ["zaman", "mum", "strateji", "kapanis", "karar", "aciklama"]
            st.dataframe(
                kararlar.assign(zaman=tarihe(kararlar["zaman"]), mum=tarihe(kararlar["mum_zamani"]))
                .reindex(columns=sutunlar),
                hide_index=True, width="stretch",
            )

with lab_sekmesi:
    yol = PROJE / "sonuclar" / "laboratuvar_ozet.json"
    if not yol.exists():
        st.info("Henüz laboratuvar çalışmamış. Çalıştırmak için: `.venv/bin/python laboratuvar.py`")
    else:
        r = json.loads(yol.read_text(encoding="utf-8"))
        wf = r["walk_forward"]
        st.caption(f"{r['tarih']} · veri {r['veri']['bas']} → {r['veri']['bit']} · görülmemiş dönem "
                   f"{wf['oos_bas']} → {wf['oos_bit']} ({wf['pencere_sayisi']} pencere) · kilit "
                   f"{'AÇILDI' if r['kilit']['acildi'] else 'kapalı'} ({r['kilit']['bas']} sonrası)")
        st.info(r["oneri"])

        def yz(x):
            return "—" if x is None else f"%{x * 100:+.1f}"

        def sy(x):
            return "—" if x is None else f"{x:.2f}"

        satir = []
        for ad in ["al_tut", "dca", "aday0", "aday1", "aday2", "aday3"]:
            m = r["metrikler"][ad]
            satir.append({"": ad, "Yıllık": yz(m["cagr"]), "En büyük düşüş": yz(-(m["dusus"] or 0)),
                          "Sharpe": sy(m["sharpe"]), "Calmar": sy(m["calmar"]),
                          "Ort. BTC payı": "—" if "maruziyet" not in m else f"%{m['maruziyet'] * 100:.0f}",
                          "Satış": str(m.get("islem", "—")),
                          "Sonuç": r["gecme_tablolari"].get(ad, {}).get("sonuc", "kıyas")})
        st.dataframe(pd.DataFrame(satir), hide_index=True, width="stretch")

        e = pd.read_csv(PROJE / "sonuclar" / "laboratuvar_egriler.csv", index_col="tarih", parse_dates=True)
        st.subheader("Görülmemiş test dönemlerinde sermaye (1 = başlangıç)")
        st.line_chart(e)

        aile = st.selectbox("Geç/kal ayrıntısı", ["aday1", "aday2", "aday3", "aday0"])
        t = r["gecme_tablolari"][aile]
        st.write(f"**{t['sonuc']}** · seçilen varyantlar: {', '.join(r['secimler'][aile])}")
        st.dataframe(pd.DataFrame([{"#": s["no"], "Ölçüt": s["olcut"],
                                    "Durum": {True: "✓", False: "✗", None: "·"}[s["gecti"]],
                                    "Ayrıntı": s["aciklama"]} for s in t["satirlar"]]),
                     hide_index=True, width="stretch")
        st.caption(f"Deneme günlüğündeki deneme sayısı: {r['deneme_sayisi']}. Şansla beklenen en iyi Sharpe ≈ "
                   f"{sy(r['sansla_beklenen_en_iyi_sharpe'])}. Bu bir eğitim aracıdır, yatırım tavsiyesi değildir.")

with test_sekmesi:
    yol = PROJE / "sonuclar"
    if not (yol / "backtest_sermaye.csv").exists():
        st.info("Henüz geçmiş test yok. Çalıştırmak için: `.venv/bin/python backtest.py --baslangic 2021-01-01`")
    else:
        ozet = json.loads((yol / "backtest_ozet.json").read_text(encoding="utf-8"))
        s = pd.read_csv(yol / "backtest_sermaye.csv")
        st.caption(f"{ozet.get('strateji_adi', '')} · {ozet['baslangic']} → {ozet['bitis']} · {ozet['mum_sayisi']} mum")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Strateji getirisi", f"%{ozet['strateji_getiri'] * 100:+.1f}")
        c2.metric("Al-tut getirisi", f"%{ozet['al_tut_getiri'] * 100:+.1f}")
        c3.metric("Strateji en büyük düşüş", f"%{ozet['strateji_en_buyuk_dusus'] * 100:.1f}")
        c4.metric("Al-tut en büyük düşüş", f"%{ozet['al_tut_en_buyuk_dusus'] * 100:.1f}")

        st.line_chart(s.assign(tarih=tarihe(s["zaman"])).set_index("tarih")[["strateji", "al_tut"]])

        tablo = pd.DataFrame({
            "": ["İlk yarı", "İkinci yarı"],
            "Strateji": [f"%{ozet['ilk_yari_strateji'] * 100:+.1f}", f"%{ozet['ikinci_yari_strateji'] * 100:+.1f}"],
            "Al-tut": [f"%{ozet['ilk_yari_al_tut'] * 100:+.1f}", f"%{ozet['ikinci_yari_al_tut'] * 100:+.1f}"],
        })
        st.subheader("Dönemin iki yarısı")
        st.caption("Strateji sadece bir yarıda iyiyse, şansa ya da o döneme özel olabilir.")
        st.dataframe(tablo, hide_index=True)

        st.write(f"İşlem: {ozet['islem_sayisi']} · Kazanma oranı: %{ozet['kazanma_orani'] * 100:.0f} · "
                 f"Komisyon: {ozet['toplam_komisyon']:.2f} · Piyasada kalma: %{ozet['piyasada_kalma_orani'] * 100:.0f}")
        isl = pd.read_csv(yol / "backtest_islemler.csv")
        if not isl.empty:
            st.subheader("İşlemler")
            st.dataframe(isl.assign(zaman=tarihe(isl["zaman"])), hide_index=True, width="stretch")
