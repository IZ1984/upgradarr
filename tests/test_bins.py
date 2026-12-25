"""The Recycle bins page deletes only inside a bin the setup file names, and only when asked."""
import re

from conftest import make_engine
from upgradarr import bins
from upgradarr.web import create_app


def setup(tmp_path, allow=True):
    engine, fake, _analyser, cfg = make_engine(mode="hold", dry_run=False, manual_override=True)
    recycle = tmp_path / "recycle"
    (recycle / "Old Film (2001)").mkdir(parents=True)
    (recycle / "Old Film (2001)" / "film.mkv").write_bytes(b"x" * 1000)
    (recycle / "loose.mkv").write_bytes(b"y" * 10)
    (tmp_path / "library").mkdir()
    fake.recycle_bin = recycle.as_posix()
    cfg.empty_bins_in = [recycle.as_posix()] if allow else []
    return engine, cfg, recycle


def test_the_bin_is_listed_and_one_item_or_everything_can_be_deleted(tmp_path):
    engine, cfg, recycle = setup(tmp_path)
    card = bins.look(engine)[0]
    assert [e["name"] for e in card["entries"]] == ["loose.mkv", "Old Film (2001)"] and card["size"] == 1010
    web = create_app(engine, cfg).test_client()
    page = web.get("/bins").get_data(as_text=True)
    assert "Old Film (2001)" in page and "Empty the whole bin" in page
    assert web.post("/bins", data={"app": "radarr"}).status_code == 403          # no page token
    token = re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)
    web.post("/bins", data={"csrf": token, "app": "radarr", "entry": "loose.mkv"})
    assert not (recycle / "loose.mkv").exists() and (recycle / "Old Film (2001)").exists()
    web.post("/bins", data={"csrf": token, "app": "radarr"})
    assert recycle.exists() and not list(recycle.iterdir())


def test_nothing_outside_the_bin_and_nothing_in_an_unlisted_bin(tmp_path):
    engine, _cfg, recycle = setup(tmp_path)
    for name in ("..", "../library", str(tmp_path / "library"), "."):
        bins.delete(engine, "radarr", name)
    assert (tmp_path / "library").exists() and (recycle / "loose.mkv").exists()
    engine, _cfg, recycle = setup(tmp_path / "second", allow=False)
    assert "not switched on" in bins.delete(engine, "radarr", None) and (recycle / "loose.mkv").exists()
