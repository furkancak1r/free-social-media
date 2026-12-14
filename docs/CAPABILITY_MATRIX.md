# Araştırma: referans servis mekanizması ve TikTok yetenek matrisi

Tarih: 2026-12-10 · Durum: araştırma adayı çıktısı. Kapsam yalnız TikTok 6 ucu;
diğer platformlar bu adayın dışında (kapsam genişletme yok). Kanıtlar:
`RESEARCH.md` + `docs/spikes/outputs/*.log`.
Not: Bu belge kamuya açık kaynakları inceleyen iç araştırma kaydıdır; proje hiçbir
şirketle bağlantılı değildir ve marka iddiası taşımaz. Kaynak URL'leri kanıt
zinciri için korunur.

## 1. Monid nasıl çalışıyor? (doğrulanmış kanıt zinciri)

| # | Kaynak | Doğrulanan gerçek |
|---|---|---|
| 1 | `https://monid.ai/lp/free-tiktok-api` | TikTok için 6 bedava endpoint: `/free/tiktok/search`, `/profile`, `/videos`, `/video`, `/comments`, `/transcript`. Limit: 50/saat, 200/gün. (≤20 search, son-10 videos ve 00:00 UTC sıfırlama değerleri landing metninden; repo loglarında yakalanmış kanıtı yok.) |
| 2 | `https://api.monid.ai/public/v1/endpoints?provider=sft&limit=100` | Katalogda sağlayıcı `sft` = "Simple Free Tools", Monid'in kendi araçları; fiyat 0 USD. Kural: *"Public data only: a private, deleted or unavailable target is a 404."* |
| 3 | `https://monid.ai/docs/api/overview` | Genel API: `Authorization: Bearer …`, `POST /v1/discover|inspect|run`, sonuç `GET /v1/runs`; hata biçimi `{code, message}`. |
| 4 | `https://monid.ai/SKILL.md` | Akış: discover → inspect → run; bağlantı CLI veya MCP. |
| 5 | `monid-ai/monid` git tree (`docs/spikes/outputs/monid_oss.log`) | 5692 path; sayımlar `tikhub=0`, `sft=0`, `simple-free=0`, `tiktok=70`. TikTok path'leri `connectors/apify/…` ve `connectors/mrscraper/…` altında; **`sft`/`tikhub` connector'ı OSS'te yok.** |
| 6 | `https://monid.ai/blog/guides/tiktok-scraper-which-endpoint` | Aynı katalogda ücretli yollar da var (Apify vb.) — Monid bir gateway; bedava `sft` uçları Monid'in kendi toplayıcıları. |

**Çıkarım (işaretli):** Resmi TikTok API'si bu veri biçimlerini kamuya vermez; arkadaki
toplayıcı resmi olmayan iç API/kazıyıcı kullanır. Sunucu kodu kapalı → parite yalnız
sözleşme düzeyinde: aynı 6 yol, alanlar, limit semantiği.

## 2. Yerel ortam ve spike kanıtı

- Spike'lar repo'da: `docs/spikes/spike_ytdlp.py`, `spike_tiktokapi.py`, `check_*.py`;
  ham çıktılar `docs/spikes/outputs/*.log` (yt-dlp 2026.12.06, TikTokApi 7.3.6).
- TikTokApi koşusu token'sızdı (`ms_token_env_present=false`, oturum 18.9s).

## 3. Yetenek matrisi (TikTok 6 uç)

Güven: 🟢 logda OK · 🟡 koşullu (token/bot) · 🔴 logda FAIL/destek yok.
Kural: logda yakalanmayan alan iddia edilmez; degrade = dürüst hata.

### TikTokApi (Playwright/Chromium + ms_token)

| Endpoint | Monid vaadi | Yerel yol | Spike sonucu (token'sız) | Güven |
|---|---|---|---|---|
| `/free/tiktok/search` | kelime, ≤20 video | `search_type(term, "item")` (paket kaynağında var; docstring auth uyarısı) | `search_methods_exposed=["search_type","users"]`; `search_type_item` token'sız FAIL `EmptyResponseException` | 🔴 token'sız; token'lı unproven |
| `/free/tiktok/profile` | takipçi, toplam beğeni, sayı, bio | `api.user(u).info()` | FAIL `KeyError: 'id'` (boş `userInfo`) | 🔴 token'sız |
| `/free/tiktok/videos` | son 10 video | `user.videos(count=10)` | FAIL `KeyError: 'id'`, count=0 | 🔴 token'sız |
| `/free/tiktok/video` | URL ile tek video | `api.video(url=…).info()` | **OK** (author/authorStats anahtarları); `id=` formu FAIL `TypeError` (url gerekli) | 🟢 URL ile |
| `/free/tiktok/comments` | yorum + beğeni + yanıt sayısı | `video.comments(count=3)` (≤20 yerel seçimdir, Monid sınırı değil) | FAIL `EmptyResponseException` (bot/boş yanıt) | 🔴 token'sız |
| `/free/tiktok/transcript` | zaman damgalı metin | — | denenmedi (bu spike'ta çağrılmadı) | 🔴 kanıt yok |

### yt-dlp

| Endpoint | Yerel yol | Spike sonucu (`ytdlp.log`) | Güven |
|---|---|---|---|
| `/free/tiktok/search` | — | FAIL `DownloadError: Unsupported URL` | 🔴 destek yok |
| `/free/tiktok/profile` | düz liste kimlik alanları (istatistik/bio bu spike'ta yakalanmadı; yokluğu kanıtlanmaz) | non-flat FAIL `DownloadError` (131.1s, status 100001); düz liste yalnız id'ler | 🔴 parite için yetersiz |
| `/free/tiktok/videos` | `tiktok:user` düz liste | OK: `entry_count=3`, ilk id'ler; kayıt başı metrik yakalanmadı | 🟡 liste kanıtlı |
| `/free/tiktok/video` | tek video çıkarımı | OK: `like_count`, `view_count`, `comment_count`, `duration` | 🟢 |
| `/free/tiktok/comments` | `write_comments=True` denemesi | OK çağrı ama `n_comments=0` (`comment_count=727`) | 🔴 destek yok (bu spike'ta) |
| `/free/tiktok/transcript` | altyazı → ASR fallback | `subtitle_langs=["eng-US"]`; içerik OK HTTP 200 + WEBVTT (267 bayt) | 🟢 bu videoda / 🟡 genelde |

## 4. Hipotez eleme

- **H1 — Resmi TikTok API yeterli:** Eldeniyor; bu veri biçimlerini kamuya vermiyor.
- **H-short — Sadece `yt-dlp` yeterli:** Eldeniyor: arama `Unsupported URL`,
  yorum yok, profil istatistiği yok (spike logları).
- **H-short2 — Sadece `TikTokApi` yeterli:** Eldeniyor: `search.videos` metodu yok;
  token'sız profile/videos/comments FAIL; yalnız `video.info(url=…)` OK.
- **H3 (güncel) — Hibrit:** search/profile/comments için TikTokApi (token'lı),
  video için yt-dlp + TikTokApi URL formu, videos için TikTokApi + yt-dlp liste
  fallback'i, transcript için altyazı→Whisper. Ayrıntı: `RESEARCH.md` §6.
- **H4 — Ücretli upstream (TikHub bkz. RESEARCH §2):** Eldeniyor; sözleşme kanıtı
  olarak durur, projede kullanılmaz.

## 5. Sözleşme sabitleri (sonraki adaylar için)

1. Yollar aynen: `/free/tiktok/{search,profile,videos,video,comments,transcript}`.
2. Varsayılanlar: search ≤20 ve videos 10 Monid sayfasından; comments üst sınırı
   için yakalanmış Monid kanıtı yok (yerel seçim ayrıca belirtilecek).
3. Gizli/silinmiş hedef 404; hata gövdesi `{code, message}`.
4. Cookie yalnız ortam değişkeninde; loglara/repo'ya girmez.
5. Transcript: altyazı izi önce, yoksa yerel ASR.

## 6. Kaynaklar

- Monid landing + katalog + docs (bkz. §1)
- `docs/spikes/outputs/{monid_catalog,monid_oss,library_sources,ytdlp,tiktokapi}.log`
- TikTokApi: https://github.com/davidteather/TikTok-Api (README + examples + 7.3.6 kaynağı)
- TikHub App V3 (yalnız sözleşme kanıtı): https://tikhub.io/tiktok-api
