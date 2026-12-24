"""delete_rejected_from: Reject on a held download may delete that download, and nothing else."""
import os

import pytest

from conftest import make_engine
from test_service import download_folder, hook, lantern, queue_item
from upgradarr.cleanup import CleanupRefused, delete_rejected_download
from upgradarr.config import ConfigError, load_config
from upgradarr.web import create_app

SRC = os.path.join(os.path.dirname(__file__), "..", "src", "upgradarr")


def held(tmp_path, delete=True, **options):
    roots = [str(tmp_path / "complete")] if delete else []
    engine, fake, analyser, cfg = make_engine("hold", dry_run=False, hold_replacements=True,
                                              delete_rejected_from=roots, **options)
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    check_id = hook(engine, folder)["check_id"]
    fake.queue.clear()                              # an ignored download is no longer in the app's queue
    fake.calls.clear()
    return engine, fake, cfg, folder, check_id


@pytest.mark.parametrize("search", [True, False])
def test_reject_deletes_the_held_download_when_switched_on(tmp_path, search):
    engine, fake, _cfg, folder, check_id = held(tmp_path)
    other = tmp_path / "complete" / "Another.Download"
    other.mkdir()
    (other / "keep.mkv").write_bytes(b"x")
    if search:
        fake.history.append({"id": 900, "eventType": "grabbed", "downloadId": engine.store.get_check(check_id)["download_id"]})
    ok, message = engine.reject(check_id, search=search)
    assert ok and "deleted from your downloads folder" in message
    assert not folder.exists() and (other / "keep.mkv").exists() and (tmp_path / "complete").is_dir()
    check = engine.store.get_check(check_id)
    assert check["state"] == "rejected" and "deleted" in check["action"]
    assert any(a["action"] == "deleted" for a in engine.store.list_audit(check_id))


def test_without_the_setting_nothing_is_deleted(tmp_path):
    engine, _fake, _cfg, folder, check_id = held(tmp_path, delete=False)
    ok, message = engine.reject(check_id, search=False)
    assert ok and "still in your downloads folder" in message and (folder / "download.mkv").exists()


def test_a_failed_blocklist_deletes_nothing(tmp_path):
    engine, _fake, _cfg, folder, check_id = held(tmp_path)        # no grab in the history: blocklisting fails
    ok, _message = engine.reject(check_id, search=True)
    assert not ok and (folder / "download.mkv").exists()
    assert engine.store.get_check(check_id)["state"] == "held"


def test_a_download_outside_the_listed_folder_is_left_alone(tmp_path):
    engine, _fake, cfg, folder, check_id = held(tmp_path)
    cfg.delete_rejected_from = [str(tmp_path / "somewhere-else")]
    ok, message = engine.reject(check_id, search=False)
    assert ok and "NOT deleted" in message and (folder / "download.mkv").exists()
    assert "deleted" not in engine.store.get_check(check_id)["action"]


def test_the_cleanup_refuses_everything_but_a_download_inside_a_listed_folder(tmp_path):
    root = tmp_path / "complete"
    job = root / "Some.Job"
    job.mkdir(parents=True)
    (job / "a.mkv").write_bytes(b"x")
    library = tmp_path / "library" / "Film (1974)"
    library.mkdir(parents=True)
    (library / "film.mkv").write_bytes(b"x")
    for target, roots in ((str(root), [str(root)]),                       # the listed folder itself
                          (str(library), [str(root)]),                    # the library
                          (str(root / ".." / "library" / "Film (1974)"), [str(root)]),   # sneaking out with ..
                          (str(tmp_path), [str(root)]),                   # the parent
                          (str(job), []),                                 # switched off
                          ("", [str(root)]), ("relative/path", [str(root)])):
        with pytest.raises(CleanupRefused):
            delete_rejected_download(target, roots)
    assert (job / "a.mkv").exists() and (library / "film.mkv").exists()
    assert delete_rejected_download(str(job), [str(root)]) == "deleted" and not job.exists()
    assert delete_rejected_download(str(job), [str(root)]) == "gone"
    single = root / "single.mkv"
    single.write_bytes(b"x")
    assert delete_rejected_download(str(single), [str(root)]) == "deleted" and root.is_dir()


def test_a_link_to_the_library_is_never_followed(tmp_path):
    root = tmp_path / "complete"
    root.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    (library / "film.mkv").write_bytes(b"x")
    link = root / "Sneaky.Job"
    try:
        os.symlink(library, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow making links")
    with pytest.raises(CleanupRefused):
        delete_rejected_download(str(link), [str(root)])
    assert (library / "film.mkv").exists()


def test_the_setting_is_off_by_default_and_refuses_whole_drives(tmp_path):
    assert load_config(str(tmp_path / "config.yml"), env={}).delete_rejected_from == []
    cfg = load_config(str(tmp_path / "config.yml"), env={"UPGRADARR_DELETE_REJECTED_FROM": "/downloads/complete, /data/done/"})
    assert cfg.delete_rejected_from == ["/downloads/complete", "/data/done"]
    for bad in ("/", "C:/", "downloads/complete", "/downloads/../media"):
        with pytest.raises(ConfigError):
            load_config(str(tmp_path / "config.yml"), env={"UPGRADARR_DELETE_REJECTED_FROM": bad})


def test_the_page_warns_that_reject_deletes(tmp_path):
    engine, _fake, cfg, _folder, _check_id = held(tmp_path, manual_override=True)
    page = create_app(engine, cfg).test_client().get("/").get_data(as_text=True)
    assert "also deletes this download from your downloads folder" in page and "cannot be undone" in page
    engine2, _f, cfg2, _fo, _c = held(tmp_path / "second", delete=False, manual_override=True)
    page2 = create_app(engine2, cfg2).test_client().get("/").get_data(as_text=True)
    assert "also deletes this download" not in page2


def test_deleting_lives_in_one_module_with_one_caller():
    for name in sorted(os.listdir(SRC)):
        if name.endswith(".py") and name != "cleanup.py":
            text = open(os.path.join(SRC, name), encoding="utf-8").read()
            assert "rmtree" not in text and "unlink(" not in text, name
    service = open(os.path.join(SRC, "service.py"), encoding="utf-8").read()
    assert service.count("delete_rejected_download(") == 1
