# IMPLEMENTATION_PLAN — free-social-media (yerel, bulutsuz sosyal medya veri API'si)

Son güncelleme: 2026-12-14

## Amaç
TikTok'un herkese açık verileri için (6 uç: search/profile/videos/video/comments/transcript) açık kaynaklı, **yerelde çalışan, bulutsuz ve ücretsiz** bir sosyal medya veri API'si yapmak. Birebir sunucu kopyası değil; işlevsel parite: aynı endpoint adları (`/free/tiktok/{name}`), sade/stable JSON şeması, dürüst hata modeli. Bu proje bağımsızdır; TikTok, ByteDance veya başka bir şirketle bağlantılı değildir. (22 endpointlik tam katalog genişlemesi bu delivered kapsamın dışındadır; bkz. Checkpoint'in altındaki not.)

## Değişmezler
- Barındırma/ücretli upstream/upstream API key yok; dış trafik yalnızca platformların kendisine, yerelden.
- Cookie/AK yalnızca yerel ortam değişkenlerinde/dosyalarda; koda/repo'ya/log'a girmez.
- Uydurma veri yasak: sağlayıcı blokajında/yoksa net hata (404/429/502/503), sessiz boş başarı yok.
- Tek çekirdek; REST + CLI + MCP aynı provider protokolünü kullanır.
- Varsayılan fixture provider (`FREE_SOCIAL_PROVIDER=fixture`) ağsız deterministiktir.

## Kabul kriterleri
1. ✅ TikTok 6 ucu REST'te (GET + POST takma adlarıyla), CLI'da ve MCP'de çalışır; fixture modda sözleşme testleri geçer.
2. ✅ Canlı kanıt: TikTok video detayı/transcript (altyazı) canlı koşuldu; token'sız arama 2026-12-11'de dalgalı ama çalışır halde yeniden doğrulandı (login duvarında dürüst 502).
3. ✅ TikTokApi kurulu ortamda profile/videos/video/comments/transcript canlı denendi; token'lı arama için kurulum adımları README'de, hata mesajları açık.
4. ✅ `pytest` yeşil (368 passed, 1 skipped); uvicorn boot E2E testi gerçek socket üzerinden geçer; `/health`, `/health/cache` ve `/endpoints` döner.
5. ✅ README: kurulum (uv sync + ekstralar), MS_TOKEN/storage_state alma adımları, güven/degrade ve rate-limit notları.

## Aşamalar
1. ✅ Araştırma + yetenek matrisi → `docs/RESEARCH.md`, `docs/CAPABILITY_MATRIX.md` (canlı spike logları `docs/spikes/outputs/`)
2. ✅ İskelet: `pyproject.toml` + `uv.lock` (3.12, çekirdek bağımlılıklar + `tiktok`/`transcript`/`dev` ekstraları), `app/` paketi, `.gitignore`, CI (`.github/workflows/ci.yml`)
3. ✅ Çekirdek: hata modeli, normalize yardımcılar, provider protokolü + dispatch, fixture sağlayıcı
4. ✅ Sağlayıcılar: `app/tiktok_provider.py` (TikTokApi+Playwright profile/videos/video/comments, yt-dlp altyazı + yerel Whisper transcript, Playwright ağ yakalamalı search) — YouTube/Reddit/Instagram/LinkedIn bu teslimde yok (aşağıdaki nota bakın)
5. ✅ Arayüzler: FastAPI app (GET+POST `/free/tiktok/...`, `/health`, `/health/cache`, `/endpoints`), CLI (`free-social ...` + `batch`), MCP stdio (`free-social-mcp`, 6 araç), `SKILL.md`
6. ✅ Doğrulama: 368 ağsız test (normalize/replay, cache, rate-limit, config, logging, cursor, E2E boot) + canlı smoke kayıtları (video/transcript başarılı; token'sız arama 2026-12-11'de dalgalı ama çalışır halde yeniden doğrulandı, profiller/videolar token'sız 404)
7. ✅ Kapanış: TR README, diff/edge-case gözden geçirmeleri turlar boyunca yapıldı; kalan tek doğrulama Checkpoint'te

## İzinli yollar
Bu repo kökü (`free-social-media/`) altındaki yeni dosyalar; sistem Python'una dokunulmaz (venv proje içinde). `AUTO_MISSION-*.md` plugin dosyasıdır, elle düzenlenmez.

## Kesin kontroller
- `uv sync --locked --extra dev --python 3.12` (CI ile aynı kilitli kurulum)
- `uv run --locked --extra dev python -m pytest -q` (368 passed, 1 skipped, ağsız; canlı Whisper smoke'u model yoksa skip)
- `uv run python -m app` + `/health`, `/health/cache`, `/endpoints`, örnek GET/POST'lar (E2E testi bunu otomatik doğrular)
- Canlı (2026-12-11 raporu): TikTok token'sız arama çalışıyor ama dalgalı (`kuyumcukent lab pırlanta` → gerçek sonuçlar; bazen ilk koşu boş, ikinci koşu dolu); profile/videos token'sız `userInfo` boş döndüğü için şekilli 404 (duolingo dahil). Arama için taze `MS_TOKEN`/storage_state ile tek seferlik doğrulama kalan iştir.

## Riskler
- TikTok/Reddit/Instagram bot blokajı ve uç değişiklikleri → degrade tasarımı, dürüst hatalar, fake mod.
- Playwright/Chromium ağırlığı → `tiktok` ekstrası opsiyonel; çekirdek onsuz da çalışır.
- LinkedIn/Instagram giriş duvarı → cookie'li best-effort; çalışmazsa 503 + gerekçe.
- Python 3.14 sistemde; 3.12 venv ile izole edilir.

## Checkpoint
- [x] Tur 1: araştırma + yetenek matrisi (`docs/RESEARCH.md`, ayrıntı: `docs/CAPABILITY_MATRIX.md`)
- [x] İskelet + çekirdek: FastAPI `app/` (6 GET route, fixture provider, provider protocol) + `tests/test_server.py` + `tests/test_cli_mcp.py` (toplam 21 test yeşil, 2026-12-10)
- [x] Sağlayıcılar: TikTokApi profile/videos/video/comments + transcript (yt-dlp altyazı → yerel Whisper) + Playwright ağ yakalamalı search (2026-12-10)
- [x] REST + CLI + MCP (stdio, 6 araç) + `SKILL.md` + TR README
- [x] Testler + canlı smoke: toplam 368 passed, 1 skipped (2026-12-14 koşusu); canlı video/transcript kayıtları ve 2026-12-11 token'sız arama (dalgalı ama çalışır) doğrulaması mevcut
- [x] Cache/rate-limit/logging/config/cursor/batch/POST takma adları + CI/uv.lock (2026-12-10)
- [x] Canlı token'lı arama doğrulaması: `free-social login` ile alınan `storage_state` profili kullanılarak 2026-12-14'te canlı `search --q "kuyumcukent lab pırlanta"` koşuldu ve 2 gerçek sonuç döndü (kuyumcukentofficial). (Token'sız yol 2026-12-11'de dalgalı çalışır halde doğrulanmıştı; profile/videos token'sız 404.)
- İleriye dönük opsiyonel (bu teslimin kapsamında değil): 22 endpointlik tam katalog genişlemesi (YouTube/Reddit/Instagram/LinkedIn sağlayıcıları).
