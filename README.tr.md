# Kripto Bot

BTC/USDT için kural tabanlı bir al-sat botu, strateji laboratuvarı ve deneme kontrol aracı.
Kripto stratejileri üzerine yapılan bir literatür araştırmasının önerileriyle kuruldu.

> Bu bir öğrenme projesi. Kâr garantisi yok, yatırım tavsiyesi değil.
> Gerçek paraya geçmeden önce laboratuvar + 2-3 aylık deneme yapılmalı ve
> tamamen kaybetmeyi göze alabileceğin bir tutarla başlanmalı.

## Ne var?

| Dosya | Ne işe yarar |
|---|---|
| `bot.py` | 4 saatte bir çalışan bot (seçili stratejiyle) |
| `laboratuvar.py` | Tüm adayları al-tut, düzenli alım (DCA) ve mevcut botla dürüstçe yarıştırır |
| `deneme_kontrol.py` | 2-3 aylık denemenin geç/kal kontrolü |
| `backtest.py` | Tek bir stratejiye hızlı geçmiş test |
| `panel.py` | Streamlit paneli: bot durumu, laboratuvar sonuçları, geçmiş test |

## Önerilen yol (sırayla)

```bash
./kur.sh                                    # 1. kurulum
.venv/bin/python laboratuvar.py             # 2. adayları yarıştır (ilk sefer veri indirir)
# 3. sonuca göre config.toml → strateji, baslangic_sermaye, risk limitleri
sudo ./systemd/kur-systemd.sh               # 4. deneme: 4 saatte bir otomatik çalışsın (demo ya da sanal)
.venv/bin/python deneme_kontrol.py          # 5. 60-90 gün sonra denemeyi kontrol et
```
Ancak hepsi geçerse: en küçük tutarla (örn. 25 USD) birkaç haftalık canlı aşama.

## Strateji adayları

`config.toml` → `strateji = "..."`. Parametreler araştırmadaki değerlerdir ve bilerek optimize edilmedi.

| Ad | Kural | Karar sıklığı | Stop |
|---|---|---|---|
| `aday0` | Mevcut bot: 4s EMA20 > EMA50 ise al, trend bitince sat. %1 risk | 4 saatte bir | 2.5×ATR iz süren, borsada |
| `aday1a` | aday0 + sadece günlük kapanış > günlük SMA(50) iken yeni giriş | 4 saatte bir | aday0 ile aynı |
| `aday1b` | aday0 + günlük EMA(150) filtresi | 4 saatte bir | aday0 ile aynı |
| `aday2a` | Haftalık: son 28 günün getirisi pozitifse BTC tut, değilse USDT | Haftada bir (pazartesi kapanışı) | Yok |
| `aday2b` | aday2a + giriş fiyatının 3×günlük ATR altında felaket stop'u | Haftada bir | Sabit, borsada |
| `aday3` | 9 farklı uzunlukta (5–360 gün) kırılımın oylaması, %25 oynaklık hedefi, kademeli pozisyon | Günde bir | En düşük alt sinyal stop'u, borsada |

Araştırmanın özeti: mevcut bot (3-8 günlük sinyaller) kanıtın en zayıf olduğu hızlı bölgede çalışıyor
ve her al-sat turunda %0,2 komisyon ödüyor. Yavaş adaylar (2 ve 3) kanıtın güçlü olduğu 1-4 haftalık
ufka taşıyor; laptop uykusuna da daha dayanıklı. Hangisinin daha iyi olduğuna laboratuvar karar verir.

**Risk bekçisi uyarısı:** `max_dusus_limiti` (varsayılan %15), zirveden bu kadar düşünce yeni alımı durdurur.
aday2 ve aday3'ün normal düşüşleri bundan büyük olabilir (laboratuvar bunu söyler). Bu adaylarla deneme
yapacaksan limiti laboratuvarın gösterdiği düşüşe göre ayarla, yoksa bot ilk normal düşüşte durur.

## Laboratuvar

```bash
.venv/bin/python laboratuvar.py                 # Binance'ten 2017'den bu yana 4s veri (önbelleğe alınır)
.venv/bin/python laboratuvar.py --kilidi-ac     # EN SONDA, bir kez
```

Nasıl çalışır:
- **Son 12 ay kilitli.** Hiçbir şey bu döneme bakarak seçilmez. Sadece en sonda, finalist için bir kez açılır.
- **İleriye kayan test (walk-forward):** 2 yıllık veriyle varyant seçilir (1a/1b, 2a/2b), sonraki 6 ayda
  sınanır, 6 ay kaydırılıp tekrarlanır. Sonuçlar sadece bu "görülmemiş" 6 aylık parçalardan hesaplanır.
- **Kıyaslar:** al-tut, DCA (her 6 ay nakitle başlar, haftada bir eşit alım) ve aday0.
- **Deneme günlüğü** (`sonuclar/deneme_gunlugu.csv`): her denenen varyant kaydedilir. Ne kadar çok şey
  denersen, "şansla" iyi çıkma ihtimali o kadar artar; DSR bunu düzeltir. Strateji kodunu değiştirip
  tekrar denedikçe sayı büyür. Bu bilerek böyle.

Her aday için 8 maddelik geç/kal tablosu:

| # | Ölçüt | Geçme koşulu |
|---|---|---|
| 1 | Risk başına getiri | Sharpe ve Calmar; al-tut, DCA ve aday0'dan düşük değil |
| 2 | Düşüş | En büyük düşüş, al-tut'unkinin en fazla %60'ı |
| 3 | Maliyete dayanıklılık | 2× maliyette Sharpe hâlâ al-tut'tan düşük değil |
| 4 | Parametre platosu | Tüm uzunluklar ±%25 değişince Sharpe pozitif ve en az %70'i |
| 5 | Yoğunlaşma | Tek işlem ya da tek 6 ay, kârın en fazla %50'si |
| 6 | Seçim düzeltmesi | DSR ≥ 0.95 |
| 7 | 2022 ayı piyasası | Al-tut'un kaybının en fazla yarısı kadar kayıp |
| 8 | Kilitli 12 ay | Beklenen bandın içinde ve düşüş al-tut'tan kötü değil |

**Hiçbir aday geçemezse** dürüst sonuç: mevcut botu koru ya da düzenli alım / al-tut. Bu da değerli bir bulgu.

Terimler: *Sharpe* = getiri / oynaklık. *Calmar* = yıllık getiri / en büyük düşüş.
*DSR* = denediğin strateji sayısını hesaba katınca sonucun şans olmama olasılığı.

## Deneme (2-3 ay)

**Hangi ortamda?** `config.toml` → `mod`:
- `"demo"` (önerilen): Binance Demo Mode. Sahte bakiye, gerçeğe yakın fiyatlar, canlıyla birebir aynı kurallar.
  Anahtar: https://demo.binance.com → API Management. `.env` → `DEMO_API_KEY`, `DEMO_API_SECRET`.
- `"sanal"`: hiç emir göndermez, gerçek fiyatlarla bilgisayarında hesaplar. Anahtar gerekmez.
- `"testnet"`: fiyatları gerçek piyasadan bağımsız, ayda bir sıfırlanır. Sadece emir akışını sınamak için.

Deneme **kârlılığı ölçmez.** Gerçekten iyi bir strateji bile 3 ayda yaklaşık %31 ihtimalle zarar eder.
Deneme kodun, emirlerin, stop'un ve uyku düzeninin doğru çalıştığını ölçer:

```bash
.venv/bin/python deneme_kontrol.py
```

| Kontrol | GEÇ |
|---|---|
| Sinyal uyumu | Aynı mumlarla yeniden oynatılan geçmiş testle bütün alım/satımlar aynı (uyku yüzünden en fazla 24 saat gecikme) |
| Uygulama kalitesi | Kayma medyanı ≤ varsayım (%0.05), 90. yüzdelik ≤ 2 katı (demo/testnet'te ölçülür) |
| Operasyon | Pozisyon açıkken stop her zaman borsada |
| Borsa kuralları | Reddedilen emir, satılamayan bakiye yok |
| İzleme hatası | Canlı kâr/zarar ile geçmiş test arasındaki fark maliyet bütçesi içinde |
| Akıl sağlığı | Getiri ve düşüş, laboratuvarın 90 günlük beklenen bandında |

Kurallar: denemenin başında kod sürümünü ve ayarları not et. Deneme sırasında strateji ya da parametre
değişirse deneme baştan başlar (eski `veri/<mod>.db` dosyasını yedekleyip sil).
**Kâr etmek "geçti", zarar etmek "kaldı" demek değildir.**

## Sermaye ve bütçe

- `sermaye_modu = "bilesik"`: güncel sermayeyle devam eder (kâr edince işlemler büyür).
  `"sabit"`: en fazla `baslangic_sermaye` kadarıyla; kâr kenarda bekler.
- Bot sadece kendi bütçesini bilir (`baslangic_sermaye` + kapanan işlemlerin kâr/zararı), hesaptaki diğer paraya dokunmaz.
- Binance'te en küçük işlem ~5 USDT ve BTC 0.00001'lik adımlarla. Stop emri de bu kurala uymalı.
  Kurala uymayan alımı bot **yapmaz** ve nedenini kararlara yazar. 25-50 USD için:
  aday0/1'de %1 risk kuralı bazen alımı engeller; aday3'te `aday3_kademe = 2` kullan (25 USD civarı).

## Kurulum ve otomatik çalışma (EndeavourOS)

```bash
./kur.sh
sudo ./systemd/kur-systemd.sh          # kaldırmak: sudo ./systemd/kur-systemd.sh --kaldir
systemctl list-timers kripto-bot.timer
journalctl -u kripto-bot.service -f
```
- Her 4 saatlik mum kapanışından 1 dakika sonra çalışır (Türkiye saatiyle 03:01, 07:01, ...).
- Uykudaysa bilgisayarı **uyandırır**; iş bitince **kapak kapalıysa** tekrar uyutur.
- Kapalıyken kaçan çalıştırmayı açılışta yapar. Disk şifresi ekranında beklerken çalışamaz.
- Proje klasörünü taşırsan `kur-systemd.sh`'ı tekrar çalıştır.
- Botu **sudo ile çalıştırma** (dosyalar root'a ait olur); bot buna izin vermez.

## Günlük kullanım

| Ne istiyorsun | Komut |
|---|---|
| Durumu gör | `.venv/bin/python bot.py --durum` |
| Panel | `.venv/bin/streamlit run panel.py` |
| Yeni işlem açılmasın | `touch DURDUR` (devam: `rm DURDUR`) |
| Açık pozisyonu hemen kapat | `.venv/bin/python bot.py --hepsini-kapat` |
| Düşüş limiti doldu, inceledim, devam | `.venv/bin/python bot.py --zirveyi-sifirla` |
| Tek strateji hızlı test | `.venv/bin/python backtest.py --baslangic 2021-01-01 --strateji aday2b` |
| Testler | `.venv/bin/python -m pytest -q tests` |

Veritabanı: `veri/<mod>.db` (SQLite). DBeaver'da *Yeni bağlantı → SQLite*, **salt okunur** aç.
SQL Server'la ilgisi yok. Tablolar: `islemler`, `kararlar`, `sermaye`, `pozisyon`, `durum`.

## Gerçek paraya geçmeden önce

- [ ] Laboratuvar: seçtiğin aday 1-7. maddeleri geçti, kilitli 12 ay bir kez açıldı ve 8. madde de geçti
      (ya da bilinçli olarak aday0 / DCA'da kaldın).
- [ ] Deneme: en az 60-90 gün, `deneme_kontrol.py` GEÇTİ.
- [ ] Hangi platformu kullanabileceğin netleşti. Araştırmaya göre Türkiye'de 7518 sayılı Kanun sonrası
      yabancı platformların durumu belirsiz; Binance TR, SPK'nın sadece geçici listesinde (bu bir yetki değil).
      Vergi düzenlemesi de netleşmiş değil. Bunları güncel kaynaktan kontrol et.
- [ ] API anahtarında **para çekme kapalı**, IP kısıtlaması açık.
- [ ] `config.toml`: `mod = "gercek"`, `gercek_para_onayi = true`, küçük `baslangic_sermaye`.

## Bilinen sınırlar

- Borsadaki stop "stop-limit"tir: çok ani düşüşte dolmayabilir; bot sonraki çalıştırmada fark edip piyasa
  fiyatından satar. Geçmiş test bu riski göstermez.
- Geçmiş test ve laboratuvar risk bekçisinin günlük/düşüş limitlerini uygulamaz; sadece stratejiyi ölçer.
- Laboratuvar her varyantı tüm dönemde bir kez çalıştırıp test pencerelerini uç uca ekler (yaygın yaklaşıklık).
- aday3'ün alt sinyal tanımı makale özetinden yapılmış bir uyarlamadır; kaldıraçsız, tek coinde ve spot.
- Canlıda en fazla ~166 günlük 4s ve ~2,7 yıllık günlük veri çekilir; çok uzun trendlerde başlangıç
  bilgisi önceki çalıştırmalardan hatırlanır.
- BNB ile ödenen komisyon kâr hesabına katılmaz.
- Komisyon sonrası kalan küçük BTC kırıntısı (toz) bir sonraki alışa eklenir.

## Dosyalar

```
bot.py, laboratuvar.py, deneme_kontrol.py, backtest.py, panel.py, config.toml
kripto/
  stratejiler.py    Strateji adayları (bot ve geçmiş test aynı kodu kullanır)
  gecmis_test.py    Geçmiş test motoru (canlı botla birebir aynı kurallar)
  laboratuvar.py    Walk-forward, DSR, bootstrap, geç/kal tabloları
  risk.py           Risk bekçisi
  borsa.py          Sanal ve Binance (demo/testnet/gerçek) emirleri
  veri.py, kayit.py, ayarlar.py, strateji.py
systemd/            Zamanlayıcı kurulumu
araclar/            Sentetik veri üretici (internetsiz deneme)
tests/              Testler (internet gerekmez; Binance taklit edilir)
```
