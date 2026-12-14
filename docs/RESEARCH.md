# RESEARCH — referans ücretsiz TikTok API: mekanizma, ücretli eşdeğer, yerel yollar ve canlı spike'lar

Tarih: 2026-12-10 · Kapsam: yalnız bu aday (araştırma); kod sonraki adaylarda.
Not: Bu belge kamuya açık kaynakları inceleyen iç araştırma kaydıdır; proje hiçbir
şirketle bağlantılı değildir ve marka iddiası taşımaz. Kaynak URL'leri kanıt
zinciri için korunur.
Önemli sınır: referans servisin ücretsiz route'unun iç implementasyonu kamuya açık değil.
Bu yüzden "birebir" ancak **sözleşme düzeyinde** taklit edilebilir: aynı 6 endpoint adı,
alanlar ve limit semantiği. Sunucu kodu kopyalanamaz.

## 1. Monid mekanizması (doğrulanmış)

1. Landing (`monid.ai/lp/free-tiktok-api`, `monid.ai/lp/free-social-api`): 6 TikTok ucu —
   `/free/tiktok/search` (çağrı başına ≤20 video), `/free/tiktok/profile`,
   `/free/tiktok/videos` (son 10), `/free/tiktok/video`, `/free/tiktok/comments`,
   `/free/tiktok/transcript`. Limit: **50 çağrı/saat, 200/gün** (ücretsiz sosyal uçlar
   arasında paylaşılır). (Landing metninde ayrıca 00:00 UTC sıfırlama, boş sonuç
   istisnası, search ≤20 ve videos son-10 belirtiliyor; bu ayrıntıların repo
   loglarında yakalanmış kanıtı yok.)
2. Herkese açık katalog (`api.monid.ai/public/v1/endpoints?provider=sft&limit=100`):
   22 endpoint; sağlayıcı `sft` = **"Simple Free Tools"** — açıklama: *"Monid's own free
   tools … public social media data"*. Fiyat 0 USD. Kural: *"Public data only: a private,
   deleted or unavailable target is a 404."*
3. Genel API (`monid.ai/docs/api/overview`): taban `https://api.monid.ai`,
   `Authorization: Bearer monid_live_...`, `POST /v1/discover|inspect|run`,
   sonuç `GET /v1/runs`, cüzdan `GET /v1/wallet/balance|activities`;
   hata biçimi `{code, message}`.
4. Akış (`monid.ai/SKILL.md`, `docs/guide/how-it-works.md`): discover → inspect → run;
   bağlantı CLI (`@monid-ai/cli`) veya MCP (`mcp.monid.ai/v1`); tek cüzdan, çağrı/sonuç
   başına ücret. Ücretsiz uçlar bu ücretin 0'a çekilmiş hâlidir.
5. **OSS repo kontrolü:** `monid-ai/monid` recursive git tree taraması kanıtı
   `docs/spikes/outputs/monid_oss.log` içinde: 5692 path, `truncated=false`,
   anahtar kelime sayımları `tikhub=0`, `sft=0`, `simple-free=0`, **`tiktok=70`**.
   TikTok path'leri var ama `sft` karşılığı değil: `connectors/apify/endpoints/tiktok/…`
   ve `connectors/mrscraper/endpoints/tiktok-…` altında. Yani **OSS'te `sft`/`tikhub`
   connector'ı yok**; ücretsiz `sft` uçlarının implementasyonu yayımlanmamış
   (hosted/kapalı çıkarımı; bu tarama yalnız path adlarına bakar, connector
   içerikleri okunmadı — sonuç path düzeyindedir).

Çıkarım (işaretli): resmi TikTok API'si genel arama, keyfi hesabın videoları ve yorumları
bu biçimde vermez; arkadaki toplayıcı resmi olmayan iç web/app API'sini kullanır.

## 2. Ücretli eşdeğerler: Monid kataloğu + TikHub App V3 örneği

Kanıt: `docs/spikes/outputs/tikhub.log` (2026-12-10). Monid'in herkese açık
katalog sorgusu (`category=tiktok&limit=100`, 50 item) sağlayıcıları
`apify, crawl4ai, litescrape, mrscraper, scrapecreators, sft` olarak döndürdü;
 **`tikhub_items=[]`** — yani TikHub, Monid kataloğunda bulunan bir sağlayıcı
değil (en azından bu sorguda). TikHub bu yüzden Monid'in sağlayıcısı olarak
değil, **harici ücretli eşdeğer örneği** olarak incelendi: herkese açık OpenAPI
beyanında aşağıdaki 5 App V3 path'i ve query parametreleriyle mevcut,
fiyat sayfasında `$0.001 per request` ve "App V3 API (recommended)" ifadeleri
regex ile doğrulandı (logdaki bayraklar). İstemcide Bearer API key kullanımı
dokümante; sunucu tarafı imzalaması bu kanıtta doğrulanmadı.

Aşağıdaki tablo yalnız `tikhub.log`'da doğrulanan 5 path ve query parametre
adlarını kullanır (enum değerleri, varsayılanlar ve yanıt alanları logda yok):

| Monid ucu | TikHub App V3 karşılığı | Query parametreleri (log) |
|---|---|---|
| search | `GET /api/v1/tiktok/app/v3/fetch_video_search_result` | `keyword, offset, count, sort_type, publish_time, region` |
| profile | `GET /api/v1/tiktok/app/v3/handler_user_profile` | `user_id, sec_user_id, unique_id` |
| videos | `GET /api/v1/tiktok/app/v3/fetch_user_post_videos` | `sec_user_id, unique_id, max_cursor, count, sort_type, region` |
| video | `GET /api/v1/tiktok/app/v3/fetch_one_video` | `aweme_id` |
| comments | `GET /api/v1/tiktok/app/v3/fetch_video_comments` | `aweme_id, cursor, count` |
| transcript | — (logda doğrulanmış doğrudan uç yok) | — |

Bu tablo, Monid sözleşmesinin alan düzeyinde neye karşılık geldiğini gösterir ama
**bulut/ücretli yol bu projede kullanılmaz**; yalnızca sözleşme kanıtı olarak durur.

## 3. İki yerel yol nasıl çalışıyor?

**TikTokApi (davidteather, MIT; spike sürümü 7.3.6)** — Playwright/Chromium oturumu açar,
tiktok.com'u ziyaret edip tarayıcı bağlamından `msToken` gibi değerleri alır
(`library_sources.log` yalnızca `msToken` desen eşleşmelerini sayıyor),
istekleri tarayıcı oturumu üzerinden yollar (imzalama ayrıntısı ve diğer
cookie değerleri bu spike'larda doğrulanmadı). Resmi örnek akışı:
`create_sessions(ms_tokens=[...], browser="chromium")` → `api.user(u).info()` /
`user.videos(count)` / `api.video(url|id).info()` / `video.comments(count)`.
Kendi `ms_token` cookie'miz gerekir; kütüphane kaynağı da uyarır: token daha önce
arama yapmış olmalı (search.py: "Your ms_token needs to have done a search before").

**yt-dlp (spike sürümü 2026.12.06)** — `library_sources.log`'daki kaynak taraması
TikTok extractor'ında `/aweme/v1/web/aweme/detail/`, `caption_infos` ve
`subtitleInfos` desenlerinin bulunduğunu sayıyor (yalnız eşleşme sayıları;
iç çalışma bu kanıt setinde ayrıca çözümlenmedi). Spike çıktılarında doğrulanan
kısımlar §5'tedir (metrikler, eng-US altyazı içeriği); format URL'leri bu kanıt
setinde iddia edilmiyor. Kimlik/cookie istemez (spike'larda cookiesiz çalıştı)
ama kapsamı tek video ağırlıklıdır.

## 4. Yetenek matrisi — 6 uç × 2 yol

| Endpoint | Monid vaadi | TikTokApi yolu | yt-dlp yolu | Güven |
|---|---|---|---|---|
| /free/tiktok/search | kelime + pencere + sıralama, ≤20 video | `search_type(term,"item")` içte var (bkz. §5); `search.videos` **yok** | destek yok (canlı: "Unsupported URL") | orta (token şart) |
| /free/tiktok/profile | takipçi, toplam beğeni, sayı, bio | `user.info()` | non-flat FAIL (logda); düz liste yalnız id listesi (istatistik bu spike'ta yakalanmadı; yokluğu kanıtlanmaz) | orta (token şart) |
| /free/tiktok/videos | hesabın son 10 videosu | `user.videos(count=10)` | `tiktok:user` düz liste: `entry_count=3` + ilk id'ler (metrik bu spike'ta çıkarılmadı; yokluğu kanıtlanmaz) | orta; yt-dlp yalnız liste fallback'i |
| /free/tiktok/video | URL ile tek video metrikleri | `video.info(url=…)` logda OK; `id=…` FAIL (url gerekli) | tek video çıkarımı çalıştı (canlı) | yüksek (iki yol da URL ile) |
| /free/tiktok/comments | yorum + beğeni + yanıt sayısı | `video.comments(count=3)` spike'ta FAIL (≤20 yerel seçimdir, Monid sınırı değil) | `write_comments` ile `n_comments=0` (logda) | orta (token şart) |
| /free/tiktok/transcript | zaman damgalı metin | — (bu spike'ta denenmedi) | `subtitle_langs=["eng-US"]`; içerik OK (HTTP 200, WEBVTT) | yüksek (bu videoda) / orta (genelde) |

## 5. Canlı spike sonuçları (2026-12-10, bu makine)

Kanıt seti repo'dadır: `docs/spikes/spike_ytdlp.py`, `spike_tiktokapi.py`,
`check_*.py` ve ham çıktıları `docs/spikes/outputs/*.log` (tarih/sürüm log
başlıklarında: yt-dlp 2026.12.06, TikTokApi 7.3.6; TikTokApi koşusu
`ms_token_env_present=false`). Aşağıdaki spike iddiaları yalnız bu loglarda
yakalanan alanlara dayanır; logda olmayan alan (formatlar, repost/save, kayıt
başı kullanıcı-listesi metrikleri) iddia edilmez. Paket kaynağı alıntıları
(yalnız `search.py` notu) ayrıca "kaynak incelemesi" olarak işaretlidir ve
log kanıtı sayılmaz. Kapsam notu: bu adayın çıktısı `docs/RESEARCH.md` +
`docs/spikes/**` kanıt setidir; repo kökündeki `IMPLEMENTATION_PLAN.md` bu
adayda üretilmedi/değiştirilmedi (önceki planlama turlarının çıktısıdır).

**yt-dlp — `ytdlp.log`:**
- Tek video (`@techbyrena/video/7707108966790221087`, OK 1.4s): yalnız
  `like_count=103500`, `view_count=744400`, `comment_count=727`, `duration=12`
  yakalandı. `subtitle_langs=["eng-US"]` ve
  `automatic_caption_langs_sample=[]` — bu videoda eng-US altyazı izi var,
  otomatik altyazı örneği yok.
- Altyazı içeriği (OK 1.3s): eng-US track URL'i mevcut, HTTP 200,
  `starts_with_webvtt=true`, 267 bayt (200K sınırının altında, 15 satır) →
  bu videoda altyazı içeriği indirilebiliyor; genelleme için ASR fallback sürer.
- Kullanıcı sayfası düz liste (`@duolingo`, OK 4.0s): `_type=playlist`,
  `extractor=tiktok:user`, `entry_count=3`, `first_ids=[7717007249297640718,
  7716667517984345358, 7715527998023208206]`. Script kayıt başı metrik yakalamadı
  → kanıtlanan yalnız liste çıkarımı; metrikler için tekil video çıkarımı gerekir.
- Profil non-flat (`@duolingo` tekil çıkarım): FAIL 131.1s `DownloadError`
  ("Video not available, status code 100001") → profil istatistikleri yt-dlp
  ile bu yolla alınamadı.
- Yorumlar (`write_comments=True`, OK 1.2s): `n_comments=0`,
  `comment_count_field=727` → yt-dlp bu spike'ta yorum döndürmedi.
- Arama sayfası (`tiktok.com/search?q=duolingo`): FAIL `DownloadError:
  ERROR: Unsupported URL` → yt-dlp ile `/search` yapılamaz.

**TikTokApi — `tiktokapi.log` (token'sız):**
- Oturum: `session_seconds=18.9`; log başında iki kez
  `ERROR - Got an unexpected status code: {'userInfo': {'user': {}, 'stats': {}, 'shareMeta': {}}}`.
- `user_info` FAIL `KeyError: 'id'`; `user_videos` FAIL `KeyError: 'id'`
  (`result_before_failure.count=0`).
- `video_info_url` **OK** (2.0s, `keys_sample` içinde `author`, `authorStats`,
  `authorStatsV2` vb.); `video_info_id` FAIL `TypeError: To call video.info()
  you need to set the video's url.` → URL formu çalışıyor, id formu çalışmıyor.
- `video_comments` FAIL `EmptyResponseException` (bot/boş yanıt metni logda);
  `search_users` ve `search_type_item` de aynı şekilde FAIL (token'sız deneme
  kayda geçti; token'lı davranış hâlâ doğrulanmadı).
- Arama: `search_methods_exposed=["search_type", "users"]`. Spike `search_videos`'u
  yalnız exposed listede varsa deneyecekti (`spike_tiktokapi.py:120-121`);
  listede olmadığı için **canlı çağrılmadı** — yokluk bu liste ile kanıtlı.
  Ayrıca 7.3.6 paket kaynağı incelemesi: `search.py` içinde `search_type(term,
  "item")` dalı `item_list`'i işliyor ama docstring *"Currently only supports
  searching for users, other endpoints require auth"* diyor. Yani arama,
  geçerli ms_token ile `search_type("item")` üzerinden denenir; olmazsa
  Playwright ağ yakalama yedeği gerekir (sonraki adaylarda zaten kuyrukta).

## 6. Karar (stack seçimi)

Hibrit, uç bazında:

1. **search** → TikTokApi `search_type("item")` (kullanıcının ms_token'ı ile), yedek:
   Playwright sayfa ağ yakalama. yt-dlp elendi (canlı kanıt).
2. **profile** → TikTokApi `user.info()` tek kaynak adayı (yt-dlp spike'ında
   istatistik yakalanmadı; yokluğu kanıtlanmadığından bu bir aday seçimidir,
   token'lı doğrulama sonraki adayda).
3. **videos** → TikTokApi `user.videos()` birincil (token şart); yt-dlp düz liste
   yalnız fallback (logda yalnız `entry_count`/id'ler kanıtlı; metrikler için
   kayıt başına tekil çıkarım gerekir).
4. **video** → yt-dlp birincil (logda OK) ve TikTokApi `video.info(url=…)` eş
   yedek (logda OK); id formu TikTokApi'de çalışmıyor, URL formu kullanılır.
5. **comments** → yalnız TikTokApi; token/bot blokajında dürüst 502 degrade.
6. **transcript** → yt-dlp altyazısı önce (`eng-US` içeriği logda HTTP 200 +
   WEBVTT ile indirildi); altyazı yoksa ses + yerel faster-whisper fallback'i.

Sözleşme sabitleri: yollar yukarıdaki gibidir; search ≤20 ve videos 10 varsayılanları
Monid sayfasındaki değerlerdir. Comments için Monid'de yakalanmış bir üst sınır
kanıtı yok (spike `count=3` kullandı); yerel varsayılan 20 bu projenin seçimi
olacaktır, Monid limiti olarak iddia edilmez. Gizli/silinmiş hedef 404; hata
gövdesi `{code, message}`.
Yerelde Monid limiti uygulanmaz (anahtar/kota yok) ama platformu yormamak için aynı
varsayılanlar korunur.

## 7. Elenen hipotezler

- Resmi TikTok API yeterli — elendi, bu veri biçimlerini kamuya vermiyor.
- Sadece yt-dlp yeterli — elendi: arama `Unsupported URL`, profil non-flat FAIL,
  yorumlar `n_comments=0` (hepsi canlı spike logunda).
- Sadece TikTokApi yeterli — elendi: aramada `search.videos` yok; her şey ms_token'a
  ve bot blokajına bağlı, cookiesiz tek-video yolu yok.
- Ücretli upstream (TikHub vb.) — elendi (§2 yalnız kanıt amaçlı): direktif bulutsuz istiyor.

## Kaynaklar

- https://monid.ai/lp/free-tiktok-api · https://monid.ai/lp/free-social-api
- https://api.monid.ai/public/v1/endpoints?provider=sft&limit=100
- https://monid.ai/docs/api/overview · https://monid.ai/docs/guide/how-it-works.md · https://monid.ai/SKILL.md
- https://github.com/monid-ai/monid (git tree taraması, 2026-12-10)
- https://tikhub.io/tiktok-api · https://docs.tikhub.io/186826113e0 (fetch_video_search_result)
- https://github.com/davidteather/TikTok-Api (README + examples + 7.3.6 kaynak teyidi)
- Canlı spike'lar: yt-dlp 2026.12.06 ve TikTokApi 7.3.6, 2026-12-10 (yukarıda)
