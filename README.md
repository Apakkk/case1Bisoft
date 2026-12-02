# Taşıyıcı Seçimi

Bir konteyner siparişi için en uygun taşıyıcı firmayı seçen ve seçimin gerekçesini Türkçe yazan uygulama.
Zorunlu kısıtlar, ücret, mesafe, sıralama ve gerekçe metni deterministik koddadır. TypeSafe Jev yalnızca
verinin serbest metin olduğu yerde kullanılır: sipariş açıklamasını firma açıklamalarıyla karşılaştırır ve
siparişte boş bırakılan alanları doldurur. Firma seçmez, ücret ya da mesafe hesaplamaz.

- Vitrin (`/`): her firma, adı römorkuna yazılmış bir tır; yeni firma yeni bir tır olarak görünür
- REST API: `POST /api/v1/quotes`, `/api/v1/carriers`, `GET /api/v1/cities` (Swagger: `/docs`)
- Yönetim ekranı: firma ekleme/düzenleme/silme, teklif formu ve Kurallar sayfası; şehir kutuları yazarken
  ABD şehri önerir, yanlış yazılan şehre "bunu mu demek istediniz" der
- Mesafe: mesafe tablosu her zaman kazanır; tabloda olmayan rotalar OpenRouteService'ten bir kez alınıp saklanır
- Kurallar `config/rules.yaml`'da: ücreti ikinci plana almak Kurallar sayfasında sürükle-bırak, kod değişikliği değil
- 7 örnek sipariş birim, servis, API ve PostgreSQL'e karşı uçtan uca testlerde doğrulanır

Python 3.12 · FastAPI · PostgreSQL 16 (psycopg 3, ORM yok) · Jinja2 + HTMX · Docker Compose

## Çalıştırma

Gerekenler: Docker, [uv](https://docs.astral.sh/uv/) ve make.

```bash
cp .env.example .env    # ADMIN_EMAIL + ADMIN_PASSWORD (giriş hesabı), TYPESAFE_API_KEY, isteğe bağlı ORS_API_KEY
make run                # PostgreSQL + uygulama Docker'da; şema ve örnek veri ilk açılışta yüklenir
make case-orders        # 7 örnek siparişi çalışan uygulamaya gönderir ve sonuçları karşılaştırır
```

- Vitrin: http://localhost:8000/ (girişsiz)
- Firmalar: http://localhost:8000/admin/carriers
- Teklif: http://localhost:8000/admin/quote
- Kurallar: http://localhost:8000/admin/rules
- API dokümanı: http://localhost:8000/docs

Yerel geliştirme: `make install`, `make dev` (veritabanı Docker'da, uygulama kod değişince yeniden yüklenir;
ikisi de 8000 portunu kullandığı için önce Docker'daki uygulamayı durdurur), `make check` (ruff + mypy --strict
+ hızlı testler).

## Giriş

Tek bir hesap her şeyi korur. `app/auth.py`'deki tek middleware geçerli oturumu olmayan her isteği reddeder;
sonradan eklenen bir sayfa da ek kod olmadan korunur. Açık olanlar: `/`, `/a-logistics` gibi firma vitrin
adresleri, `/login`, `/logout`, `/static/*` ve `/health` (Docker sağlık kontrolü).

- Tarayıcı: `/login` imzalı bir çerez verir (standart kütüphaneyle HMAC-SHA256, HttpOnly, SameSite=Lax, 8 saat).
  Girişten sonra istenen sayfaya dönülür (yalnızca yerel yollar).
- API istemcileri: aynı hesapla HTTP Basic, `curl -u "$ADMIN_EMAIL:$ADMIN_PASSWORD" …`.
- Reddedilen istek: sayfa `/login?next=…`'e yönlenir, `/api/*` `401` JSON döner, HTMX isteği `HX-Redirect` alır.
- Aynı adresten 15 dakika içinde 5 hatalı şifre girilirse giriş 15 dakika kilitlenir (`429`); kilitliyken doğru
  şifre de kabul edilmez. API'nin Basic girişi aynı sayacı kullanır.
- `ADMIN_EMAIL` ve `ADMIN_PASSWORD` yalnızca `.env`'de durur (git'e girmez); yoksa uygulama açılmaz.
  `SESSION_SECRET` verilmezse anahtar her açılışta rastgele üretilir ve yeniden başlatma herkesi çıkarır.

## Mimari

Katmanlı yapı: Controller → Service → Repository. Seçim kuralları veritabanına, HTTP'ye ve Jev'e hiç dokunmayan
saf bir modülde (`app/selection/`). Her dış bağımlılık bir arayüzün arkasında ve tek yerde bağlanır
(`app/dependencies.py`); bu yüzden seçim testleri veritabanı, ağ ya da Jev istemez.

```mermaid
flowchart TB
  C["Controller'lar<br/>API + Jinja2/HTMX ekranlar"] --> S["QuoteService · CarrierService · CityService"]
  S --> SEL["selection/ (saf)<br/>kısıtlar · kriterler · sıralama · gerekçe"]
  S --> DP[DistanceProvider] & JC[JevClient] & CR[CarrierRepository] & RS[RulesSource]
  DP --> ORS[(OpenRouteService)]
  JC --> JEV[(Jev API)]
  CR --> PG[(PostgreSQL)]
  RS --> YAML[(config/rules.yaml)]
```

- `app/controllers/` ince HTTP katmanı, `app/views/` şablonlar ve form modelleri, `app/services/` iş akışı
- `app/clients/` Jev istemcisi, cevap önbelleği, mesafe zinciri ve ORS
- `config/` kurallar, mesafe tablosu, şehir kataloğu ve 5.105 ABD şehri (`us_cities.csv`)
- `db/init/` şema + örnek veri (boş volume'da bir kez), `db/migrations/` sonraki değişiklikler

## Bir teklif nasıl hazırlanır

1. Sipariş doğrulanır ve normalleştirilir: şehir takma adları (`Ft. Lauderdale` → `Fort Lauderdale`), katalog
   değerleri (`reefer` → `Reefer`). Bilinmeyen şehir tahmin edilmez, öneriyle reddedilir.
2. Boş alanlar açıklamadan doldurulur: önce düzenli ifade (`40 ft`, `40'lık`, `2x40HC`; birim şart, yani
   "20 ton" asla 20 ft değildir), sonra Jev. Girilen alan açıklamayla çelişirse sessizce değiştirilmez,
   kullanıcıya sorulur.
3. Mesafe aşağıdaki zincirden alınır (hiçbir zaman modele tahmin ettirilmez).
4. Her firma her zorunlu kısıttan geçer: mesafe aralığı, konteyner ölçüsü, yük tipi. Tüm ret nedenleri saklanır.
5. Uygun firmaların ücreti `Decimal` ile hesaplanır, kuruşa yuvarlanır.
6. Açıklama varsa Jev'e tek istekte sorulur: açıklama hangi firmanın açıklamasıyla çelişiyor, belirli bir firma
   isteniyor mu? Kesin çelişen firma elenir ("S-Logistics ile çalışmak istemiyorum").
7. Sıralama: açıklamada istenen ve uygun olan firma her zaman ilk (kural değil, sabit öncelik); diğerleri
   `rules.yaml`'a göre: toplam ücret → merkezin çıkış noktasına uzaklığı → firma adı. Bir kriter yalnızca
   üstündekiler birebir eşitse devreye girer.
8. Sonuç durumu: `selected`, `needs_review`, `needs_input`, `needs_confirmation` ya da `no_carrier`; gerekçe metni
   karar izinden şablonla Türkçe üretilir.

## Jev nerede kullanılır

Jev bir karar modelidir: seçim ve evet/hayır sorularına olasılıkla cevap verir, metin ya da sayı üretmez.
Verdiği her cevap API yanıtında `jev_calls` içinde görünür.

| Adım | Jev'e sorulan | Ne zaman |
|---|---|---|
| Siparişi yorumlama | Bu metin hangi yük tipini / ölçüyü anlatıyor? (`not_stated` etiketi dahil) | Alan boşsa ve düzenli ifade bulamadıysa; ya da açıklama varken yük tipi girildiyse (kontrol için) |
| Uyum | Sipariş açıklaması bu firmanın açıklamasıyla çelişiyor mu? (firma başına bir soru, tek istekte) | Açıklama varsa her uygun firma için; yoksa yalnızca açıklaması kısıt içerebilecek firmalar için |
| İstenen firma | Açıklama belirli bir firma istiyor mu, hangisi? | Açıklama varsa, uyumla aynı istekte |
| Firma notu ön kontrolü | Bu açıklama firmanın kabul ettiği siparişleri sınırlıyor mu? | Firma açıklaması değişip kaydedildiğinde bir kez |

Kısıtlar, ücret, mesafe, sıralama, istenen firmanın uygun olup olmadığı, gerekçe metni ve sonuç durumu Jev'e
bırakılmaz. Firmalar ekranında her firmanın notu için bir rozet görünür: Kısıt yok / Belirsiz / Kısıt içeriyor.

Maliyet: her istekte ~290 giriş token'ı sabit, karşılaştırılan firma başına ~130 eklenir. Sorular tek istekte
toplanır; açıklaması olmayan bir sipariş (7 örnek sipariş dahil) Jev'e hiç gitmez. Aynı soru 24 saat bellekten
cevaplanır (en fazla 1.000 cevap); Jev hata verirse 30 saniye boyunca tekrar sorulmaz. Her teklifin `jev_usage`
alanı istek sayısını, token'ı, cevaplayan modeli ve önbellekten gelen cevapları gösterir.

## Düşük güven

Eşikler `config/rules.yaml`'ın `confidence` bölümündedir; sabitlenmiş model sürümü (`jev-1.14.0`) için başlangıç
değerleridir.

| Durum | Sonuç |
|---|---|
| Alan güveni ≥ 0,85 | Kullanılır, `inferred: jev` olarak işaretlenir |
| 0,60 ≤ güven < 0,85 | Kullanılır, sonuç hesaplanır, durum `needs_review` |
| Güven < 0,60 ya da `not_stated` | Tahmin edilmez: firma seçilmez, `needs_input` |
| Kazanan başka tip ama P(Hazardous) ≥ 0,15 | `needs_review` (tehlikeli yükü kaçırmak en pahalı hata) |
| Uyum: P(çelişki) ≥ 0,85 | Firma elenir, karşılaştırılan iki metin gerekçeye yazılır |
| Uyum: kazananda 0,15 < P(çelişki) < 0,85 | Kazanan kalır, `needs_review` |
| Girilen alan açıklamayla çelişiyor | `needs_confirmation`; `confirm_mismatch: true` ile girilen değerle devam |
| Açıklamada adet var ("3 adet", "2x40HC") | Tek konteyner fiyatlanır, uyarıyla `needs_review` |
| Yaklaşık mesafe, uygun bir firmanın sınırına %10'dan yakın | `needs_review`: gerçek yol mesafesi uygunluğu değiştirebilir |
| Jev'e ulaşılamıyor | Eksik alan → `needs_input`, kontrol edilemeyen açıklama → `needs_review`; hiçbir şey sessizce atlanmaz |

## Mesafe

`DistanceProvider` sırayla dener:

1. Aynı şehir → 0
2. Mesafe tablosu (`config/distances.yaml`, iki yönlü). Değişince bir sonraki istekte okunur; bozuk düzenleme
   son geçerli tabloyu korur ve teklife uyarı ekler
3. Daha önce alınmış rotaların PostgreSQL önbelleği
4. OpenRouteService sürüş mesafesi (`ORS_API_KEY` varsa)
5. Haversine × 1,2; `approximate: true` olarak işaretlenir

Tablodaki çiftler hiçbir yazımda (`Ft. Lauderdale`, `MIAMI, FL`) servise gitmez. Neden her mesafe servisten
alınmıyor? Bir kez ölçüldü (7 ORS isteği):

| Rota | Tablo | ORS | Fark |
|---|---|---|---|
| Miami – Fort Lauderdale | 30 | 29,1 | −%3,0 |
| Miami – Orlando | 235 | 235,6 | +%0,3 |
| Miami – Atlanta | 660 | 663,4 | +%0,5 |
| Jacksonville – Savannah | 140 | 139,2 | −%0,6 |
| Tampa – Jacksonville | 200 | 198,7 | −%0,6 |
| Miami – Houston | 1190 | 1188,2 | −%0,2 |
| Tampa – Orlando | 85 | 84,2 | −%0,9 |

Fark %3'ün altında ama bu sayılarla 7 siparişin 6'sının fiyatı değişir (kazanan aynı kalır). Mesafe sınırları da
tablo değerlerinin üstünde duruyor (A-Logistics en fazla 200 mil, Tampa – Jacksonville 200), bu yüzden tablo esas,
servis yalnızca boşlukları doldurur.

## Şehirler

Şehir, sipariş ya da firma kaydedilirken bilinen bir ABD şehrine bir kez çözülür: önce katalog ve takma adlar,
sonra `config/us_cities.csv` (nüfusu 5.000'i geçen 5.105 şehir; aynı addan en kalabalığı), sonra daha önce
öğrenilen şehirler, en son OpenRouteService (yalnızca yazılan adla birebir eşleşirse kabul edilir ve saklanır).
Bulunamazsa Jev'e hiç gitmeden `422 UNKNOWN_LOCATION` ve öneri döner: `Tamap` → Tampa, FL;
`Amsterdam, Netherlands` → yalnızca ABD şehirleri; `Portland, ME` → bu ad Portland, OR.

Şehir kutuları yazarken en fazla 5 şehir önerir: baş harfle başlayanlar nüfusa göre önce, 3 harften sonra kelime
başı da eşleşir. Büyük/küçük harf, nokta ve Türkçe İ fark etmez. ORS'a yalnızca yerelde hiç eşleşme yoksa sorulur.

## Vitrin

`/` her firmayı aynı tır fotoğrafıyla gösterir; firma adı römork perdesine perspektifle yazılır. Sayfa yalnızca
firma listesini okur, Jev'e ya da ORS'a gitmez. Tırlar sürükleme, tekerlek, kaydırma ya da ok tuşlarıyla gezilir;
ortadaki tıra tıklayınca ayrıntı açılır ve kamera değerin tırda yazıldığı yere gider: ücret, mesafe aralığı
(kabin kapısı), ekipman, yük tipleri. Her firmanın kendi adresi var (`/a-logistics`). Kütüphane ve build adımı
yok; JavaScript kapalıyken de firmalar listelenir.

## API

| Metot | Yol | Not |
|---|---|---|
| POST | `/api/v1/quotes` | İş sonuçları ("uygun firma yok" dahil) `200` ve `status` ile döner |
| GET, POST | `/api/v1/carriers` | Aynı ad (büyük/küçük harf fark etmez) `409 DUPLICATE_CARRIER` |
| GET, PUT, DELETE | `/api/v1/carriers/{id}` | `404 CARRIER_NOT_FOUND` |
| GET | `/api/v1/cities?q=orl&limit=5` | Şehir önerileri |
| GET | `/health` | Veritabanı kontrolü dahil, girişsiz |

```bash
set -a; . ./.env; set +a
curl -s -u "$ADMIN_EMAIL:$ADMIN_PASSWORD" localhost:8000/api/v1/quotes -H 'content-type: application/json' \
  -d '{"origin": "Miami", "destination": "Orlando", "container_size": 40, "cargo_type": "Dry",
       "description": "S-Logistics ile çalışmak istemiyorum"}'
```

Hatalar `{"error": KOD, "detail": ...}` biçimindedir: `UNKNOWN_LOCATION`, `INVALID_ORDER`, `INVALID_CARRIER`
(422), `TOO_MANY_LOGIN_ATTEMPTS` (429), `INVALID_RULES` (500; yalnızca `rules.yaml` açılıştan beri hiç geçerli
olmadıysa). Bilinmeyen alan 422 ile reddedilir. Para ve mil string olarak döner, float'tan geçmez.

## Kod değiştirmeden yapılabilenler

- Firma eklemek, düzenlemek, silmek. Konteyner ölçüsü serbest (1–99 ft); bir firmanın taşıdığı ölçü siparişte
  hemen seçilebilir.
- Ücreti ikinci plana almak: Kurallar sayfasında "toplam ücret"i "merkezin çıkış noktasına uzaklığı"nın altına
  sürükleyip kaydetmek. Yalnızca `rules.yaml`'ın `ranking` bloğu yazılır, yeniden başlatma gerekmez.
- Yeni yük tipi eklemek (`catalog` satırı) ve güven eşiklerini ayarlamak (`confidence`).

Bozuk bir `rules.yaml` düzenlemesi servisi durdurmaz: son geçerli kurallar kullanılır, her teklif sorunu bir
uyarıyla söyler ve Kurallar sayfası dosya düzelene kadar gösterir.

Kod gerektirenler:

- Mevcut veriden yeni sıralama kriteri: `app/selection/criteria.py`'ye bir kayıt, sonra Kurallar sayfasından ekleme.
- Firmaya yeni nitelik gerektiren kriter (ör. puan): migration, model, şema, repository, servis, form ve kriter.
  Sıra önemli: önce `make migrate` ve kod (`make run`), en son kural.
- Yeni zorunlu kısıt: `app/selection/constraints.py`'de Türkçe gerekçe döndüren bir fonksiyon + `filters`'a adı.

## Testler

```bash
make test        # 524 test; veritabanı, ağ ve Jev gerekmez
make test-db     # 29 test, PostgreSQL'e karşı (her test geri alınır)
make test-live   # 2 gerçek Jev isteği (token harcar, isteğe bağlı)
```

Testlerde Jev ve harita servisi sahtedir. 7 örnek siparişin beklenen sonuçları:

| # | Rota | Sipariş | Sonuç |
|---|---|---|---|
| 1 | Miami → Fort Lauderdale | 40 ft Reefer | M-Logistics, $30.00 |
| 2 | Miami → Orlando | 40 ft Dry | S-Logistics, $94.00 |
| 3 | Miami → Atlanta | 20 ft Reefer | B-Logistics, $660.00 (M ile eşit; merkez 30 mil / 1190 mil) |
| 4 | Jacksonville → Savannah | 45 ft Hazardous | A-Logistics, $280.00 |
| 5 | Tampa → Jacksonville | 45 ft Dry | S-Logistics, $80.00 |
| 6 | Miami → Houston | 45 ft Reefer | Uygun firma yok, her firma için gerekçeyle |
| 7 | Tampa → Orlando | 20 ft Hazardous | M-Logistics, $85.00 |

## Yapılandırma

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `DATABASE_URL` | `postgresql://carrier:carrier@localhost:5433/carrier` | 5433, yereldeki PostgreSQL ile çakışmasın diye |
| `TYPESAFE_API_KEY` | – | Jev; yoksa serbest metin bilgi ister, kısıtlı notlar incelemeye düşer |
| `JEV_MODEL` | `jev-1.14.0` | Eşiklerin ölçüldüğü sürüm; başka sürüm cevaplarsa `warnings`'te yazar |
| `JEV_TIMEOUT_SECONDS` | `5` | İstek başına; bir yeniden deneme |
| `ORS_API_KEY` | – | Yoksa tablo dışı rotalar Haversine ile, öneriler yalnızca yerel |
| `RULES_PATH` | `config/rules.yaml` | |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | – (zorunlu) | Giriş hesabı |
| `SESSION_SECRET` | her açılışta rastgele | Oturum çerezini imzalar |

## Önemli kararlar

- Karar kodda, Jev yalnızca metinde: aynı sipariş her zaman aynı sonucu vermeli, test edilebilmeli ve açıklanabilmeli.
- Ağırlıklı puan yerine öncelik sırası: yakınlık hiçbir zaman daha ucuz bir firmanın önüne geçemez.
- Girilen bilgi serbest metinle sessizce değiştirilmez: çelişki sorulur; Jev açıklamayı girilen değeri görmeden okur.
- Emin olunmayan yerde tahmin yok: düşük güven incelemeye ya da bilgi istemeye düşer.
- ORM yok: üç küçük tablo için parametreli SQL yeterli; `NUMERIC` para ve `CHECK` kısıtları doğrudan kullanılır.
- Sunucuda çizilen Jinja2 + HTMX: build adımı yok, tek süreç, API ile aynı servisler.
- Python 3.12 + FastAPI: resmi Jev SDK'sı Python; Pydantic tek modelden doğrulama ve Swagger verir.
