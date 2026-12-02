"""Keys, favourites and follows live in a per-user profile and carry over from earlier copies."""
import json
import os
import time

from puppytrinity import config, prefs, storage


def _install(root, folder, app="PUPPYTRINITY", keys=None, favs=None, age=0):
    d = root / folder / app
    d.mkdir(parents=True)
    (d / "settings.json").write_text(json.dumps(keys or {}))
    if favs is not None:
        (d / "favorites.json").write_text(json.dumps(favs))
        (d / "favorites_thumbs").mkdir()
        (d / "favorites_thumbs" / "danbooru_1.jpg").write_bytes(b"jpg")
    t = time.time() - age
    os.utime(d / "settings.json", (t, t))
    return d


def test_profile_holds_settings_favourites_follows_and_taste():
    for path in (config.SETTINGS_FILE, storage.FAV_FILE, storage.FOLLOW_FILE, storage.THUMB_DIR, prefs.FILE):
        assert path.parent == config.PROFILE_DIR or path == config.PROFILE_DIR / "favorites_thumbs"
    assert config.SAVE_DIR.parent == config.DATA_DIR          # saved images stay next to the app


def test_new_copy_finds_keys_from_the_previous_download(tmp_path):
    downloads = tmp_path / "Downloads"
    _install(downloads, "ArtFinder", "ArtFinder", {"rule34_api_key": "old"}, age=900)
    _install(downloads, "PUPPYTRINITY", keys={"rule34_api_key": "a" * 64, "rule34_user_id": "123"},
             favs=[{"key": "danbooru:1", "local_thumb": "danbooru_1.jpg"}], age=60)
    fresh = downloads / "PUPPYTRINITY (1)" / "PUPPYTRINITY"
    fresh.mkdir(parents=True)
    profile = tmp_path / "AppData" / "PUPPYTRINITY"
    profile.mkdir(parents=True)

    src = config.adopt_previous(profile, fresh, [fresh.parent.parent])
    assert src == downloads / "PUPPYTRINITY" / "PUPPYTRINITY"            # the most recently used copy
    assert json.loads((profile / "settings.json").read_text())["rule34_user_id"] == "123"
    assert json.loads((profile / "favorites.json").read_text())[0]["key"] == "danbooru:1"
    assert (profile / "favorites_thumbs" / "danbooru_1.jpg").read_bytes() == b"jpg"
    assert (src / "settings.json").exists()                              # the old copy is left alone


def test_adoption_runs_once_and_never_overwrites(tmp_path):
    old = _install(tmp_path, "PUPPYTRINITY", keys={"e621_api_key": "old"})
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "settings.json").write_text(json.dumps({"e621_api_key": "new"}))
    config.adopt_previous(profile, tmp_path / "fresh", [tmp_path])
    assert json.loads((profile / "settings.json").read_text())["e621_api_key"] == "new"
    (profile / "favorites.json").write_text("[]")
    (old / "favorites.json").write_text(json.dumps([{"key": "x"}]))
    assert config.adopt_previous(profile, tmp_path / "fresh", [tmp_path]) is None     # already done
    assert json.loads((profile / "favorites.json").read_text()) == []


def test_nothing_to_adopt_is_fine(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    assert config.adopt_previous(profile, tmp_path / "none", [tmp_path / "missing"]) is None
    assert (profile / ".adopted").exists() and not (profile / "settings.json").exists()


def test_saved_keys_go_to_the_profile():
    config.save({"rule34_user_id": "4242"})
    assert json.loads(config.SETTINGS_FILE.read_text())["rule34_user_id"] == "4242"
    assert config.load()["rule34_user_id"] == "4242"
    assert not (config.DATA_DIR / "settings.json").exists()
    config.save({"rule34_user_id": ""})


def test_profile_path_shown_only_to_this_computer():
    from fastapi.testclient import TestClient
    from puppytrinity import server
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        assert tc.get("/api/settings").json()["profile_dir"] == str(config.PROFILE_DIR)
