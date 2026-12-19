"""The explicit registry of credential fields.

Everything that can unlock an account or spend money is listed here, per provider. Nothing is
guessed from a field's name: a field is a credential only if it is in this table (a test checks
that every key-like field of config.DEFAULTS is registered).

kind:
  secret    never leaves the backend; the UI only learns "set" / "not set"
  identity  not secret on its own (a username or handle): shown in the UI, but still stored in the
            vault so the whole credential set is restored together
"""
from __future__ import annotations

SECRET, IDENTITY = "secret", "identity"

# provider -> {field: kind}.  The provider's label is what the "verify" report shows.
PROVIDERS: dict[str, dict] = {
    "danbooru": {"label": "Danbooru", "fields": {"danbooru_login": IDENTITY, "danbooru_api_key": SECRET},
                 "required": ("danbooru_login", "danbooru_api_key"), "optional": True},
    "gelbooru": {"label": "Gelbooru", "fields": {"gelbooru_user_id": SECRET, "gelbooru_api_key": SECRET},
                 "required": ("gelbooru_user_id", "gelbooru_api_key")},
    "rule34": {"label": "Rule34", "fields": {"rule34_user_id": SECRET, "rule34_api_key": SECRET},
               "required": ("rule34_user_id", "rule34_api_key")},
    "e621": {"label": "e621", "fields": {"e621_username": IDENTITY, "e621_api_key": SECRET},
             "required": ("e621_username", "e621_api_key"), "optional": True},
    "saucenao": {"label": "SauceNAO", "fields": {"saucenao_api_key": SECRET},
                 "required": ("saucenao_api_key",), "optional": True},
    "pixiv": {"label": "Pixiv", "fields": {"pixiv_refresh_token": SECRET, "pixiv_user": IDENTITY},
              "required": ("pixiv_refresh_token",)},
    "deviantart": {"label": "DeviantArt", "fields": {"deviantart_client_id": SECRET, "deviantart_client_secret": SECRET},
                   "required": ("deviantart_client_id", "deviantart_client_secret")},
    "tumblr": {"label": "Tumblr", "fields": {"tumblr_api_key": SECRET}, "required": ("tumblr_api_key",)},
    "reddit": {"label": "Reddit", "fields": {"reddit_client_id": SECRET}, "required": ("reddit_client_id",)},
    "bluesky": {"label": "Bluesky", "fields": {"bluesky_handle": IDENTITY, "bluesky_app_password": SECRET},
                "required": ("bluesky_handle", "bluesky_app_password")},
    "anthropic": {"label": "Anthropic (smarter tags)", "fields": {"anthropic_api_key": SECRET},
                  "required": ("anthropic_api_key",), "optional": True},
    "flickr": {"label": "Flickr", "fields": {"flickr_api_key": SECRET}, "required": ("flickr_api_key",)},
    "brave": {"label": "Brave Image Search", "fields": {"brave_api_key": SECRET}, "required": ("brave_api_key",)},
    "openverse": {"label": "Openverse", "fields": {"openverse_client_id": SECRET, "openverse_client_secret": SECRET},
                  "required": (), "optional": True},        # anonymous use works; keys only raise limits
    "derpibooru": {"label": "Derpibooru", "fields": {"derpibooru_api_key": SECRET},
                   "required": (), "optional": True},       # a key only unlocks the account's own filter
    "mastodon": {"label": "Mastodon", "fields": {"mastodon_token": SECRET}, "required": (), "optional": True},
    "dashscope": {"label": "Alibaba Model Studio (image generation)", "fields": {"dashscope_api_key": SECRET},
                  "required": ("dashscope_api_key",)},
    "phone": {"label": "Phone access password", "fields": {"lan_password": SECRET}, "required": (), "optional": True},
}

KIND: dict[str, str] = {f: k for p in PROVIDERS.values() for f, k in p["fields"].items()}
SECRET_FIELDS = frozenset(f for f, k in KIND.items() if k == SECRET)
IDENTITY_FIELDS = frozenset(f for f, k in KIND.items() if k == IDENTITY)
CREDENTIAL_FIELDS = frozenset(KIND)


def is_credential(name: str) -> bool:
    return name in CREDENTIAL_FIELDS


def is_secret(name: str) -> bool:
    return name in SECRET_FIELDS


def provider_report(values: dict, locked: bool = False) -> list[dict]:
    """Per provider: which credential fields are present (never their values)."""
    out = []
    for key, p in PROVIDERS.items():
        have = [f for f in p["fields"] if values.get(f)]
        need = list(p["required"])
        missing = [f for f in need if not values.get(f)]
        if locked:
            status = "locked"
        elif need and not missing:
            status = "ready"
        elif have and missing:
            status = "incomplete"
        elif have:
            status = "ready"
        else:
            status = "not set"
        out.append({"provider": key, "label": p["label"], "status": status, "has": have, "missing": missing,
                    "optional": bool(p.get("optional"))})
    return out
