"""Networkless X (Twitter) fixture provider.

Thin fixture mirror of the Instagram fixture data: the same deterministic
shapes, relabelled ``provider="x-fixture"`` (also the cache-key namespace)
with x.com status URLs. Real X access is a later stage: any
FREE_SOCIAL_X_PROVIDER value other than ``fixture`` returns a shaped 503.
"""
import json

from app.instagram_fixture import InstagramFixtureProvider


def _as_x(payload):
    text = json.dumps(payload, ensure_ascii=False)
    text = text.replace("instagram-fixture", "x-fixture")
    text = text.replace("https://www.instagram.com/p/", "https://x.com/i/status/")
    return json.loads(text)


class XFixtureProvider(InstagramFixtureProvider):
    name = "x-fixture"

    @staticmethod
    def _x_ref(video_id, url):
        # x.com/i/status/<id> URLs are the natural input; map them to the id.
        if (not video_id) and url and "/status/" in str(url):
            return str(url).split("/status/", 1)[1].split("/")[0].split("?")[0], None
        return video_id, url

    def search(self, *args, **kwargs):
        return _as_x(super().search(*args, **kwargs))

    def profile(self, *args, **kwargs):
        return _as_x(super().profile(*args, **kwargs))

    def videos(self, *args, **kwargs):
        return _as_x(super().videos(*args, **kwargs))

    def video(self, video_id, url):
        video_id, url = self._x_ref(video_id, url)
        return _as_x(super().video(video_id, url))

    def comments(self, video_id, url, **kwargs):
        video_id, url = self._x_ref(video_id, url)
        return _as_x(super().comments(video_id, url, **kwargs))

    def transcript(self, video_id, url, **kwargs):
        video_id, url = self._x_ref(video_id, url)
        return _as_x(super().transcript(video_id, url, **kwargs))
