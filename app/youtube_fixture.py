"""Networkless YouTube fixture provider.

Thin fixture mirror of the Instagram fixture data: the same deterministic
shapes, relabelled ``provider="youtube-fixture"`` (also the cache-key
namespace) with youtube.com watch URLs. Real YouTube access is a later
stage: any FREE_SOCIAL_YOUTUBE_PROVIDER value other than ``fixture``
returns a shaped 503.
"""
import json

from app.instagram_fixture import InstagramFixtureProvider


def _as_youtube(payload):
    text = json.dumps(payload, ensure_ascii=False)
    text = text.replace("instagram-fixture", "youtube-fixture")
    text = text.replace("https://www.instagram.com/p/", "https://www.youtube.com/watch?v=")
    return json.loads(text)


class YouTubeFixtureProvider(InstagramFixtureProvider):
    name = "youtube-fixture"

    @staticmethod
    def _yt_ref(video_id, url):
        # youtube.com/watch?v=<id> and youtu.be/<id> are the natural inputs.
        if (not video_id) and url:
            text = str(url)
            if "v=" in text:
                return text.split("v=", 1)[1].split("&")[0], None
            if "youtu.be/" in text:
                return text.split("youtu.be/", 1)[1].split("?")[0], None
        return video_id, url

    def search(self, *args, **kwargs):
        return _as_youtube(super().search(*args, **kwargs))

    def profile(self, *args, **kwargs):
        return _as_youtube(super().profile(*args, **kwargs))

    def videos(self, *args, **kwargs):
        return _as_youtube(super().videos(*args, **kwargs))

    def video(self, video_id, url):
        video_id, url = self._yt_ref(video_id, url)
        return _as_youtube(super().video(video_id, url))

    def comments(self, video_id, url, **kwargs):
        video_id, url = self._yt_ref(video_id, url)
        return _as_youtube(super().comments(video_id, url, **kwargs))

    def transcript(self, video_id, url, **kwargs):
        video_id, url = self._yt_ref(video_id, url)
        return _as_youtube(super().transcript(video_id, url, **kwargs))
