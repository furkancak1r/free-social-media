# LIVE_CHECKS — canlı doğrulama kayıt defteri

Bu dosya `scripts/verify_live.py` çıktısıdır; her koşu tarihli bir bölüm ekler. Token/state değerleri asla yazılmaz, yalnızca varlıkları (set/unset) işaretlenir.

## 2026-12-10T18:34:31Z

- MS_TOKEN: unset
- FREE_SOCIAL_STATE_FILE: unset

| op | status | elapsed_ms | detail |
|---|---|---|---|
| search | 502 | 67863 | upstream_blocked: TikTok search returned no video results (login/search challenge or bot detection suspected); a fresh MS_TOKEN that has p |
| profile | 404 | 32988 | not_found: profile not found or unavailable (private, deleted, or blocked) |
| videos | 404 | 33755 | not_found: profile not found or unavailable (private, deleted, or blocked) |
| video | 200 | 15307 | id=7707108966790221087 likes=103600 views=745900 |
| comments | 502 | 12798 | upstream_blocked: TikTok returned an empty or invalid response (bot detection suspected). Check MS_TOKEN is fresh, headless setting, or tr |
| transcript | 200 | 2572 | source=tiktok-captions language=eng-US segments=4 |
