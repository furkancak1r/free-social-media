<div align="center">

# free-social-media

**Yerel, bulutsuz ve açık kaynak sosyal medya veri API'si**

6 uç · HTTP + CLI + MCP · varsayılan ağsız `fixture` sağlayıcı

[🇹🇷 **Türkçe**](README.md) · [🇬🇧 English](README.en.md)

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![6 endpoints](https://img.shields.io/badge/endpoints-6-ff0050)
![MCP stdio](https://img.shields.io/badge/MCP-stdio-8a2be2)
![No cloud](https://img.shields.io/badge/cloud-none-brightgreen)

</div>

---

TikTok'un herkese açık verilerini kendi makinenizde toplayan açık kaynak,
yerel bir sosyal medya veri API'si: `/free/tiktok/*` yollarıyla 6 işlem
(search, profile, videos, video, comments, transcript). Araştırma kanıtı ve
stack kararı: `docs/RESEARCH.md` (canlı spike logları: `docs/spikes/outputs/`).

> **Bağımsız proje:** Bu proje TikTok, ByteDance veya başka bir şirketle
> bağlantılı değildir ve onlar tarafından desteklenmez. Tüm ticari markalar
> sahiplerine aittir; adlar yalnızca tanımlama amacıyla kullanılır.

Aynı 6 işlemi açan **HTTP sunucusu**, **CLI** ve **MCP stdio sunucusu**;
üçünün de arkasında aynı provider protokolü var. Varsayılan provider
`fixture`: ağsız, deterministik örnek veri döner ve her cevabı
`"provider": "fixture"` ile işaretler. Gerçek sağlayıcı
(`FREE_SOCIAL_PROVIDER=tiktok`, TikTokApi+Playwright) profile/videos/video/
comments için hazırdır; transcript yt-dlp altyazı → yerel Whisper yedeğiyle
çalışır (`source` alanı: `tiktok-captions` veya `whisper`).
`FREE_SOCIAL_WHISPER_PRELOAD=1` ile seçili Whisper modeli açılışta yüklenir
(ilk altyazısız transcript hızlanır; model yoksa açılış yine de sürer).
Search, sayfa ağ yakalama ile çalışır; taze `MS_TOKEN` (daha önce arama
yapmış) gerekebilir, olmazsa 502 döner. Bilinmeyen provider değeri de 503
döner, uygulama çökmez.

Her yerde aynı 6 araç:

| MCP aracı | CLI komutu | HTTP (GET) |
|---|---|---|
| `tiktok_search` | `search` | `/free/tiktok/search` |
| `tiktok_profile` | `profile` | `/free/tiktok/profile` |
| `tiktok_videos` | `videos` | `/free/tiktok/videos` |
| `tiktok_video` | `video` | `/free/tiktok/video` |
| `tiktok_comments` | `comments` | `/free/tiktok/comments` |
| `tiktok_transcript` | `transcript` | `/free/tiktok/transcript` |

Normalize video şeması:
`id, url, author{username,nickname}, caption, likes, comments, shares, views, duration_ms, created_at`.
Hata gövdesi her arayüzde aynı: `{"code": <http>, "message": ..., "error": ...}`.

### Instagram (1. aşama: fixture)

`/free/instagram/*` altında da aynı 6 işlem var: `search`, `profile`,
`videos`, `video`, `comments`, `transcript` (GET + aynı alanlarla POST; örn.
`GET /free/instagram/profile?username=istanbulclips`). Şu an yalnızca ağsız
`fixture` sağlayıcı desteklenir (`FREE_SOCIAL_INSTAGRAM_PROVIDER=fixture`,
varsayılan): cevaplar `"provider": "instagram-fixture"` ile işaretlenir ve
transcript `source: "caption"` döner (ses transkripsiyonu değil, dürüst
etiket). `FREE_SOCIAL_INSTAGRAM_PROVIDER=instagram` girişsiz (anonim) gerçek
sağlayıcıyı seçer: yalnızca logged-out erişilebilen veriler (profile, videos,
video, transcript). Comments ve search Instagram'da giriş gerektirdiği için
şekilli 503 döner; başka değerler de 503 döner. Datacenter IP'leri genelde
login duvarına takılır, residential IP önerilir ve anonim erişim rate-limit'lidir.

CLI karşılıkları: `uv run free-social ig-search --q "istanbul"`,
`ig-profile --username istanbulclips`, `ig-videos`, `ig-video`,
`ig-comments`, `ig-transcript` (bayraklar TikTok komutlarıyla aynıdır).
MCP karşılıkları: `instagram_search`, `instagram_profile`, `instagram_videos`,
`instagram_video`, `instagram_comments`, `instagram_transcript`.

### X (1. aşama: fixture)

`/free/x/*` altında da aynı 6 işlem var: `search`, `profile`, `videos`,
`video`, `comments`, `transcript` (GET; örn. `GET /free/x/profile?username=...`).
Şu an yalnızca ağsız `fixture` sağlayıcı desteklenir (`FREE_SOCIAL_X_PROVIDER=fixture`,
varsayılan): cevaplar `"provider": "x-fixture"` ile işaretlenir ve gönderi
URL'leri `x.com/i/status/...` biçimindedir. Gerçek X erişimi sonraki aşamada
eklenecek; diğer değerler şekilli 503 döner.

### YouTube (1. aşama: fixture)

`/free/youtube/*` altında da aynı 6 işlem var: `search`, `profile`, `videos`,
`video`, `comments`, `transcript` (GET; örn. `GET /free/youtube/profile?username=...`).
Şu an yalnızca ağsız `fixture` sağlayıcı desteklenir (`FREE_SOCIAL_YOUTUBE_PROVIDER=fixture`,
varsayılan): cevaplar `"provider": "youtube-fixture"` ile işaretlenir ve video
URL'leri `youtube.com/watch?v=...` biçimindedir. Gerçek YouTube erişimi sonraki
aşamada eklenecek; diğer değerler şekilli 503 döner.

## İçindekiler

- [Kurulum](#kurulum)
- [Kullanım](#kullanım)
- [Ortam değişkenleri](#ortam-değişkenleri)
- [Test](#test)
- [Uyarılar: kamu verisi, ToS ve rate-limit](#uyarılar-kamu-verisi-tos-ve-rate-limit)
- [Provider seçimi](#provider-seçimi)

## Kurulum

```bash
uv sync --extra dev --python 3.12
```

Bu, `.venv` ve `uv.lock` oluşturur; `free-social` ve `free-social-mcp`
komutlarını kurar. (Sistem Python 3.14 de çalışır ancak 3.12 önerilir.)

Gerçek sağlayıcı adımı için (mevcut fixture iskeleti için gerekmez):

```bash
uv run playwright install chromium
```

### Oturum açma: `free-social login` (önerilen)

Uygulama headed bir Chromium açar, sen TikTok'a giriş yaparken bekler, sonra
ihtiyacı olan oturum bilgilerini kendisi kaydeder:

```bash
uv sync --extra tiktok
uv run playwright install chromium
uv run free-social login
```

- Giriş algılanınca `.free-social-state.json` (Playwright `storage_state`, `.gitignore`'da) yazılır; `msToken` cookie'si bulunduysa `.env` içindeki `MS_TOKEN` güncellenir (token değeri asla ekrana basılmaz).
- Bekleme sınırı `--timeout` (varsayılan 300 sn); farklı dosyalar için `--state-file` / `--env-file`; `.env` yazımı istemiyorsan `--no-env`.
- Sonra kullan: `FREE_SOCIAL_STATE_FILE=.free-social-state.json uv run free-social search --q "claude code"`

### MS_TOKEN alma (manuel alternatif)

1. Tarayıcınızda `tiktok.com`'a giriş yapın ve **önce bir arama yapın**
   (TikTokApi, token'ın daha önce arama yapmış olmasını ister).
2. Geliştirici Araçları → **Application → Cookies → tiktok.com** altında
   `msToken` değerini kopyalayın.
3. Repo kökünde yerel `.env` dosyasına yazın: `MS_TOKEN=...`
   (`.env` `.gitignore` içindedir; commit etmeyin, kimseyle paylaşmayın,
   loglara yazmayın. Cookie yalnızca kendi makinenizde kalır.)

### Girişli tarayıcı profili (opsiyonel, arama için)

Arama, login duvarına takılırsa kendi girişinizi yerel bir Playwright
`storage_state` dosyası olarak kaydedip gösterebilirsiniz (dosya yalnızca
yerel kalır, `.gitignore` içindedir; token/cookie repo'ya girmez):

```bash
uv run python -c "
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=False)
    ctx = b.new_context()
    page = ctx.new_page()
    page.goto('https://www.tiktok.com/login')
    input('Giriş yapıp Enter’a basın...')
    ctx.storage_state(path='.free-social-state.json')
    b.close()
"
FREE_SOCIAL_STATE_FILE=.free-social-state.json uv run free-social search --q "claude code"
```

Başlangıç modu `TIKTOK_HEADLESS` ile seçilir (varsayılan: headless).
Headless deneme sonuç vermezse arama bir kez headed modla yeniden denenir;
yine olmazsa dürüst 502 döner. Pencere hiç açılmasın istiyorsan
`TIKTOK_HEADED_FALLBACK=0` ver (gözetimsiz/arka plan koşuları için).
Pencerenin görünmemesi ama headed oturumun avantajının kalması için
`TIKTOK_HIDDEN_WINDOW=1` kullan (pencere ekran dışına konumlanır; macOS'ta
Dock simgesi kısa süre görünebilir).

## Kullanım

### CLI

```bash
uv run free-social search --q "claude code" --publish-window 30d --sort most_liked --limit 20 --json
uv run free-social profile --username duolingo --json
uv run free-social videos --username duolingo --limit 10 --json
uv run free-social video --url "https://www.tiktok.com/@user/video/7707108966790221087" --json
uv run free-social comments --id 7707108966790221087 --limit 20 --json
uv run free-social transcript --id 7707108966790221087 --json
```

Çıktı stdout'ta JSON; hatalar stderr'de aynı JSON gövdeyle ve çıkış kodu 1.

### MCP (stdio)

MCP istemci yapılandırmasına ekleyin:

```json
{
  "mcpServers": {
    "free-social-media": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/free-social-media", "free-social-mcp"]
    }
  }
}
```

`tools/list` tam 6 aracı döndürür; anahtar/OAuth gerekmez. Agent kurulum
talimatı: `SKILL.md` (sabit katalog; discover/inspect/run yok).

### HTTP

```bash
uv run python -m app --host 127.0.0.1 --port 8000
curl "http://127.0.0.1:8000/free/tiktok/search?q=claude%20code&limit=5"
curl "http://127.0.0.1:8000/health"
curl "http://127.0.0.1:8000/health/cache"   # hit/miss/corrupt sayaçları + giriş/boyut
```

Aynı uçlar POST ile de çalışır (JSON gövde; alanlar query ile birebir aynıdır).

Yalnız `127.0.0.1` üzerinde dinleyin; bu sunucu internete açmak için değildir.

## Ortam değişkenleri

Kodun okuduğu tüm değişkenler tek tabloda (değerler yalnızca yerel
ortamdan gelir; hiçbir sır repo'ya veya log'a girmez):

| Değişken | Varsayılan | Etki |
|---|---|---|
| `FREE_SOCIAL_INSTAGRAM_PROVIDER` | `fixture` | Instagram sağlayıcısı: `fixture` veya `instagram` (girişsiz, anonim); bilinmeyen değer isteklerde şekilli 503 döner |
| `FREE_SOCIAL_PROVIDER` | `fixture` | `fixture` (ağsız örnek veri) veya `tiktok`/`tiktokapi` (gerçek Playwright sağlayıcı); bilinmeyen değer açılışta işaretlenir, isteklerde şekilli 503 döner |
| `FREE_SOCIAL_CACHE` | açık | `off`/`0`/`false`/`no` disk önbelleğini tamamen kapatır |
| `FREE_SOCIAL_CACHE_DIR` | `.cache/free-social` | Ön belleğin dizini; dosyaya işaret ederse açılışta hata işaretlenir |
| `FREE_SOCIAL_CACHE_MAX_BYTES` | sınırsız | Pozitif tam sayı; yazma anında aşan en eski girişler silinir |
| `FREE_SOCIAL_CORS_ORIGINS` | (yalnız localhost) | CORS için virgülle ayrılmış ek kökenler; localhost/127.0.0.1 her zaman izinli, kimlik bilgisi kapalı |
| `FREE_SOCIAL_NEGATIVE_TTL_SECONDS` | `60` | 404 sonuçlarının negatif önbellek süresi (saniye, pozitif tam sayı) |
| `FREE_SOCIAL_RATE_LIMIT` | açık | `off`/`0`/`false`/`no` yerel hız sınırını kapatır |
| `FREE_SOCIAL_RATE_PER_HOUR` | `50` | Saatlik upstream çağrı kotası (pozitif tam sayı) |
| `FREE_SOCIAL_RATE_PER_DAY` | `200` | Günlük upstream çağrı kotası (pozitif tam sayı) |
| `FREE_SOCIAL_TIMEOUT_SECONDS` | tanımsız | Tanımlıysa her upstream denemesi bu süreyle sınırlıdır (pozitif tam sayı saniye); tanımsızsa işlemler sınırsız, search goto kapısı 60 sn |
| `FREE_SOCIAL_STATE_FILE` | tanımsız | Playwright `storage_state` JSON dosyasının yolu (girişli profil); yoksa/bozuksa oturum açılışı şekilli 503 döner |
| `FREE_SOCIAL_WHISPER_PRELOAD` | kapalı | `1`/`true`/`yes`/`on` seçili Whisper modelini açılışta yükler |
| `FREE_SOCIAL_GZIP` | açık | `off`/`0`/`false`/`no` yanıt sıkıştırmasını kapatır |
| `FREE_SOCIAL_FIXTURE_SEED` | tanımsız | Fixture veri tohumlarına tuz ekler; tanımsızsa varsayılan çıktılar birebir aynı |
| `FREE_SOCIAL_LOG` | açık | `off`/`0`/`false`/`no` yapılandırılmış istek loglarını kapatır |
| `FREE_SOCIAL_LOG_LEVEL` | `all` | `error` yalnızca 4xx/5xx isteklerini loglar |
| `MS_TOKEN` | tanımsız | TikTok oturum anahtarı (önce arama yapmış taze token); tanımsızsa token'sız mod |
| `TIKTOK_MS_TOKEN` | tanımsız | `MS_TOKEN` için alternatif ad (ikisi de yoksa token'sız) |
| `TIKTOK_REGION` | `US` | Tarayıcı oturum locale'i: `US`, `GB`, `TR`, `DE`, `JP`, `FR` |
| `TIKTOK_BROWSER` | `chromium` | Playwright tarayıcısı: `chromium`, `firefox`, `webkit` |
| `TIKTOK_HEADLESS` | headless | `0`/`false`/`no`/`off` headed mod; diğer değerler headless |
| `TIKTOK_HEADED_FALLBACK` | on | `0`/`false`/`no`/`off` boş headless yakalamada headed yeniden denemeyi kapatır (pencere açılmaz) |
| `TIKTOK_HIDDEN_WINDOW` | kapalı | `1`/`true`/`yes`/`on` headed pencereyi ekran dışına konumlandırır (görünmez oturum) |
| `WHISPER_BACKEND` | `auto` | `auto` (Apple Silicon'da mlx, yoksa faster), `mlx` veya `faster` |
| `WHISPER_MODEL` | platforma göre | mlx'te `mlx-community/whisper-small-mlx`, faster'da `small` |

Geçersiz değerler sunucu açılışında tek çalıştırmada denetlenir
(`invalid_configuration`); çalışma anında okunan değişkenlerde geçersiz
değerler güvenli varsayılana düşer.

### Docker (yerel, ince imaj)

```bash
docker compose up --build -d
curl http://127.0.0.1:8000/readyz
docker compose down        # cache volume korunur
```

İmaj yalnızca çekirdek çalışma zamanı bağımlılıklarını kurar ve
varsayılan `fixture` sağlayıcıyla çalışır; port yalnızca
`127.0.0.1`'e bağlanır, disk önbelleği `free-social-cache` volume'undadır
ve sağlık denetimi `/readyz` kullanır. `MS_TOKEN` yalnızca ortam
değişkeniyle verilir (imaja gömülmez). Gerçek TikTok sağlayıcısı
(Playwright/Whisper ekstraları) bu ince imajda yoktur; yukarıdaki uv
kurulumuyla yerel çalıştırılır.

## Test

```bash
uv run python -m pytest -q
```

Sözleşme testleri (`tests/test_server.py`, `tests/test_cli_mcp.py`) ağsızdır.

Aynı koşu GitHub Actions CI'da da yapılır (`.github/workflows/ci.yml`:
Python 3.12, `uv sync --locked --extra dev`, tam pytest). Bağımlılıklar
`uv.lock` ile sabitlenir; kurulumu tazelemek için `uv lock` çalıştırın.
CI, ağır `tiktok`/`transcript` ekstralarını kurmaz — testler sahte
oturum/fixture kullandığı için onlara gerek yoktur. Ayrıca CI, wheel/sdist
paketini build edip `twine check` ile doğrular.

## Uyarılar: kamu verisi, ToS ve rate-limit

- **Yalnız herkese açık veri:** Gizli, silinmiş veya erişilemeyen hedefler
  hata döner; uydurma/boş başarı üretilmez.
- **TikTok'un şartlarına (ToS) uyun:** Otomatik erişim platformun şartlarına
  tabidir; bu proje şartları baypas etmek için değildir. Yoğun/açgözlü
  istek atmayın; yerel varsayılanları koruyun (search ≤20, videos ≤10,
  comments yerel varsayılanı 20).
- **Hız sınırına saygı:** Yerelde ücretsiz katman kotası uygulanır
  (50/saat, 200/gün; aşımda şekilli 429). Cache-hit'ler kotaya sayılmaz.
  `FREE_SOCIAL_RATE_PER_HOUR`/`FREE_SOCIAL_RATE_PER_DAY` ile değiştirilir,
  `FREE_SOCIAL_RATE_LIMIT=off` ile kapatılır. Platform tarafında bot blokajı
  pratikte aynı sınırı koyar; blokajı aşmak için proxy/çoklu hesap gibi
  yöntemlere başvurmayın.
- **Cookie gizliliği:** `MS_TOKEN` bir oturum anahtarıdır. `.env`'i commit
  etmeyin, paylaşmayın, loglamayın. Şüphede token'ı yenileyin.
- **Bulut yok:** Barındırma/ücretli upstream yoktur; dış trafik yalnız
  tiktok.com'un kendisine, kendi makinenizden çıkar.

## Provider seçimi

Ortam değişkeni `FREE_SOCIAL_PROVIDER` (varsayılan: `fixture`). Bilinmeyen
değerler her arayüzde 503 `provider_unavailable` döner.

Gerçek sağlayıcı için:

```bash
uv sync --extra tiktok --extra transcript --python 3.12
uv run playwright install chromium
MS_TOKEN=... uv run free-social video --url "https://www.tiktok.com/@user/video/123"
```

`MS_TOKEN` ortam değişkeninden okunur (veya `TIKTOK_MS_TOKEN`), hiçbir
yerde loglanmaz. Oturum locale'i `TIKTOK_REGION` (varsayılan `US`) ile
seçilir; aramadaki `region` parametresi capture sayfasının locale'ini de
belirler (oturum locale'iyle aynıysa oturum context'i, değilse aynı
tarayıcıda kimlik cookie'leri aktarılmış yeni context kullanılır).
Tarayıcı türü `TIKTOK_BROWSER` (varsayılan `chromium`) ile değişir. TikTok
boş/bot yanıtı verirse sağlayıcı bir kez taze oturumla kurtarmayı dener;
yine olmazsa 502 `upstream_blocked` döner. Özel/silinmiş hedefler 404
`not_found` döner.

**Oturum ve önbellek:** HTTP/MCP sunucularında tek Playwright oturumu süreç
ömrü boyunca yeniden kullanılır (istek başına `create_sessions` yok).
Normalize cevaplar `.cache/free-social/` altında disk TTL önbelleğine
yazılır (video/profile 1 saat, videos 5 dk, search/comments 2 dk,
transcript 1 gün); cache-hit tarayıcıyı hiç başlatmaz. Taze veri için
CLI'da `--no-cache`, HTTP'de `?no_cache=true`, MCP'de `no_cache` argümanı
(baypas okumayı atlar ama taze sonucu yine de önbelleğe yazar); ortamda
`FREE_SOCIAL_CACHE=off` önbelleği tamamen kapatır. Dizin
`FREE_SOCIAL_CACHE_DIR` ile değişir. Boyut sınırı
`FREE_SOCIAL_CACHE_MAX_BYTES` ile verilir; yazma anında süresi dolmuş
girişler önce, sonra en eski girişler best-effort silinir (just-written
giriş korunur). Hit/miss/corrupt sayaçları `stats.json`'a periyodik
(100 olayda bir) ve kapanışta yazılır; restart sonrası korunur, bozuk
stats dosyası sessizce sıfırdan başlar. 404 sonuçları 60 saniyelik negatif
TTL ile saklanır (`FREE_SOCIAL_NEGATIVE_TTL_SECONDS`); negatif hit'ler
rate-limit kotasından sayılmaz. Videos'ta `publish_window` filtresi,
`min_duration_ms`/`max_duration_ms` süre aralığı, `hashtag` etiketi ile
`sort=newest|oldest|most_liked|least_liked|most_viewed|least_viewed|most_commented|least_commented|most_shared|least_shared`,
comments'te `sort=top|newest|oldest|most_replies|least_replies`,
`exclude_authors` yazar dışlaması, `hashtag` etiketi, `min_replies` yanıt
eşiği ve `max_likes` beğeni tavanı yalnızca çekilen sayfanın içinde
sıralar/filtreler (küresel sıralama değildir). Videos/comments uçları
`cursor` parametresi + yanıtta `next_cursor` ile sayfalanır (cursor opak bir
dizedir; önceki sayfanın `next_cursor` değerini aynen geri gönderin).
Search'te `offset` (sonuç atlama), `min_likes` (beğeni eşiği),
`exclude_authors` (virgüllü yazar dışlama listesi), `hashtag` (normalize
`hashtags` listesinde etiket içerme), `dedupe_authors` (yazar başına ilk
öğe), `created_after`/`created_before` (mutlak ISO tarih aralığı, yarı-açık
[after, before)), `min_duration_ms` (süre eşiği) ve `max_likes` (beğeni
tavanı) ile `max_shares` (paylaşım tavanı) istemci tarafında, yakalanan küme
üzerinde uygulanır; hepsi cache anahtarına girer. Sunucu açılışında env
değerleri bir kez doğrulanır; sorunlar stderr'e şekilli JSON
(`invalid_configuration`) olarak basılır ve istekler bu durumu yine şekilli
hatalarla yansıtır. HTTP istekleri stderr'e JSON satırı olarak loglanır
(yol/durum/süre/provider/cache/rate-limit; sorgu değerleri ve sırlar
loglanmaz); `FREE_SOCIAL_LOG=off` kapatır, `FREE_SOCIAL_LOG_LEVEL=error`
yalnız hataları basar.
