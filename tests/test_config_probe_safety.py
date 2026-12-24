"""Settings, running ffprobe, the SABnzbd script, and the rules the code itself must keep."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from builders import audio, ffprobe, video
from conftest import ROOT
from upgradarr import probe
from upgradarr.__main__ import SAMPLE, main
from upgradarr.config import Config, ConfigError, ensure_password, load_config, map_path
from upgradarr.probe import ProbeError, ProbeSettings, analyse_file, find_video_files

SRC = os.path.join(ROOT, "src", "upgradarr")
SCRIPT = os.path.join(ROOT, "scripts", "upgradarr-sabnzbd.py")


# ---- settings ------------------------------------------------------------------------------

def write(tmp_path, text):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_defaults_are_the_safe_ones(tmp_path):
    cfg = load_config(None, env={})
    assert cfg.mode == "report" and cfg.dry_run is True and cfg.acts is False
    assert cfg.instances == [] and cfg.auth_enabled is True
    assert load_config(str(tmp_path / "missing.yml"), env={}).mode == "report"


def test_the_sample_config_loads_and_is_report_only():
    cfg = load_config(SAMPLE, env={})
    assert cfg.mode == "report" and cfg.dry_run is True and cfg.instances == []
    assert cfg.hold_on == ["downgrade", "suspicious", "different_cut"] and cfg.reject_on == ["suspicious"]


def test_file_and_environment_settings(tmp_path):
    path = write(tmp_path, """
mode: hold
dry_run: false
languages: [ENG, fra]
hold_on_flags: [loses_commentary]
instances:
  - name: Radarr
    url: http://radarr:7878/
    api_key: abc123
    path_maps:
      - from: /movies
        to: /media/movies
download_path_maps:
  - from: /downloads
    to: /data/downloads
rules:
  different_cut_seconds: 90
""")
    cfg = load_config(path, env={})
    assert cfg.mode == "hold" and cfg.acts is True and cfg.languages == ["eng", "fra"]
    radarr = cfg.instance("radarr")
    assert radarr.type == "radarr" and radarr.url == "http://radarr:7878" and radarr.path_maps == [("/movies", "/media/movies")]
    assert cfg.rules["different_cut_seconds"] == 90 and cfg.download_path_maps == [("/downloads", "/data/downloads")]

    env = {"UPGRADARR_MODE": "report", "UPGRADARR_PORT": "8123", "UPGRADARR_INSTANCE_RADARR_API_KEY": "from-env",
           "UPGRADARR_INSTANCE_SONARR_URL": "http://sonarr:8989", "UPGRADARR_INSTANCE_SONARR_API_KEY": "s-key"}
    cfg = load_config(path, env=env)
    assert cfg.mode == "report" and cfg.acts is False and cfg.port == 8123
    assert cfg.instance("radarr").api_key == "from-env"
    assert cfg.instance("sonarr").type == "sonarr" and cfg.instance("sonarr").api_key == "s-key"
    assert "abc123" not in repr(cfg) and "from-env" not in repr(cfg)


@pytest.mark.parametrize("text, words", [
    ("mode: delete-everything", "mode must be one of"),
    ("dry_run: maybe", "true or false"),
    ("hold_on: [upgrades]", "is not known"),
    ("reject_on: [real_upgrade]", "is not known"),
    ("hold_on_flags: [anything]", "is not known"),
    ("port: 99999", "between"),
    ("instances: [{name: radarr, url: 'radarr:7878', api_key: k}]", "http://"),
    ("instances: [{name: radarr, url: 'http://radarr:7878'}]", "API key is missing"),
    ("instances: [{name: 'bad name!', url: 'http://x', api_key: k}]", "letters, digits and dashes"),
    ("instances: [{name: x, type: plex, url: 'http://x', api_key: k}]", "radarr or sonarr"),
    ("rules: {no_such_rule: 1}", "unknown rule"),
    ("download_path_maps: [{from: /a}]", "“from” and a “to”"),
    ("- just\n- a list", "name: value"),
    ("mode: [unclosed", "not valid YAML"),
])
def test_mistakes_in_the_settings_are_explained(tmp_path, text, words):
    with pytest.raises(ConfigError) as caught:
        load_config(write(tmp_path, text), env={})
    assert words in str(caught.value)


def test_path_mapping():
    maps = [("/movies", "/media/movies"), ("/movies/4k", "/media/uhd")]
    assert map_path("/movies/A/a.mkv", maps) == "/media/movies/A/a.mkv"
    assert map_path("/movies/4k/B/b.mkv", maps) == "/media/uhd/B/b.mkv", "the longest match wins"
    assert map_path("/moviesX/c.mkv", maps) == "/moviesX/c.mkv", "only whole folder names match"
    assert map_path("/tv/d.mkv", maps) == "/tv/d.mkv" and map_path("", maps) == ""
    assert map_path("D:\\media\\e.mkv", [("D:/media", "/mnt")]) == "/mnt/e.mkv"


def test_a_password_is_generated_once_and_reused(tmp_path):
    cfg = Config(data_dir=str(tmp_path))
    assert ensure_password(cfg) is True and len(cfg.password) >= 20
    again = Config(data_dir=str(tmp_path))
    assert ensure_password(again) is False and again.password == cfg.password
    assert ensure_password(Config(data_dir=str(tmp_path), password="chosen")) is False
    assert ensure_password(Config(data_dir=str(tmp_path / "x"), auth_enabled=False)) is False


# ---- running ffprobe -----------------------------------------------------------------------

class Done:
    def __init__(self, code=0, out=b"", err=b""):
        self.returncode, self.stdout, self.stderr = code, out, err


def fake_ffprobe(monkeypatch, answers):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(probe.subprocess, "run", run)
    return calls


def test_analyse_file_runs_ffprobe_safely(tmp_path, monkeypatch):
    film = tmp_path / "-i evil; rm -rf $(x).mkv"
    film.write_bytes(b"\0" * 2048)
    answer = json.dumps(ffprobe([video("h264", 1920, 1080, 20_000_000), audio("ac3", channels=6, bitrate=640_000)])).encode()
    calls = fake_ffprobe(monkeypatch, [Done(out=answer), Done(out=b'{"frames": []}')])
    result = analyse_file(str(film), ProbeSettings(ffprobe="ffprobe", timeout=7))
    assert result.facts.video.width == 1920 and result.facts.size == 2048 and result.raw["size"] == 2048
    assert len(calls) == 2
    for args, kwargs in calls:
        assert isinstance(args, list) and args[0] == "ffprobe" and kwargs["shell"] is False and kwargs["timeout"] == 7
        assert args[-2] == "-i" and args[-1] == str(film) and os.path.isabs(args[-1])
        assert sum(1 for a in args if "evil" in a) == 1, "the file name is one argument, never split or interpreted"


def test_analyse_file_failures_are_plain_errors(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"\0" * 100)
    with pytest.raises(ProbeError) as caught:
        analyse_file(str(tmp_path / "missing.mkv"))
    assert "folder mappings" in str(caught.value) and not caught.value.unreadable

    fake_ffprobe(monkeypatch, [Done(1, err=b"film.mkv: Invalid data found when processing input\n")])
    with pytest.raises(ProbeError) as caught:
        analyse_file(str(film))
    assert caught.value.unreadable and "Invalid data" in str(caught.value)

    fake_ffprobe(monkeypatch, [Done(out=b'{"format": {}}')])
    with pytest.raises(ProbeError) as caught:
        analyse_file(str(film))
    assert caught.value.unreadable

    for error, words in ((subprocess.TimeoutExpired("ffprobe", 5), "did not answer"),
                         (FileNotFoundError(), "not installed"), (Done(out=b"not json"), "could not be understood")):
        fake_ffprobe(monkeypatch, [error])
        with pytest.raises(ProbeError) as caught:
            analyse_file(str(film))
        assert words in str(caught.value) and not caught.value.unreadable

    good = json.dumps(ffprobe([video(), audio()])).encode()
    fake_ffprobe(monkeypatch, [Done(out=good), Done(1, err=b"frame probe failed")])
    assert analyse_file(str(film)).facts.video is not None, "the optional second probe may fail"


def test_find_video_files(tmp_path):
    folder = tmp_path / "job"
    (folder / "Sample").mkdir(parents=True)
    (folder / "film.mkv").write_bytes(b"\0" * 10_000)
    (folder / "Sample" / "sample.mkv").write_bytes(b"\0" * 500)
    (folder / "extras.mp4").write_bytes(b"\0" * 5_000)
    (folder / "film.nfo").write_bytes(b"\0" * 20_000)
    names = [os.path.basename(p) for p in find_video_files(str(folder))]
    assert names == ["film.mkv", "extras.mp4"]
    assert find_video_files(str(folder / "film.mkv")) == [str(folder / "film.mkv")]
    assert find_video_files(str(tmp_path / "empty")) == []


def test_command_line_compare(tmp_path, monkeypatch, capsys):
    new, old = tmp_path / "new.mkv", tmp_path / "old.mkv"
    new.write_bytes(b"\0" * 10)
    old.write_bytes(b"\0" * 10)
    remux = json.dumps(ffprobe([video("h264", 1920, 1080, 30_000_000), audio("dts", "DTS-HD MA", 6, 3_800_000)])).encode()
    small = json.dumps(ffprobe([video("h264", 1920, 1080, 6_000_000), audio("ac3", channels=6, bitrate=640_000)])).encode()
    fake_ffprobe(monkeypatch, [Done(out=small), Done(out=b"{}"), Done(out=remux), Done(out=b"{}")])
    code = main(["--config", str(tmp_path / "none.yml"), "compare", str(new), str(old)])
    out = capsys.readouterr().out
    assert code == 0 and "DOWNGRADE" in out and "loses lossless sound" in out and "EXISTING" in out


def test_command_line_reports_a_settings_mistake(tmp_path, capsys):
    bad = write(tmp_path, "mode: nonsense")
    assert main(["--config", bad, "selftest"]) == 2
    assert "Configuration problem" in capsys.readouterr().err


# ---- the SABnzbd script --------------------------------------------------------------------

class Catcher(BaseHTTPRequestHandler):
    seen: list = []
    answer = {"action": "continue", "headline": "Downgrade: heavily compressed picture.", "upgradarr_action": "held"}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Catcher.seen.append((self.path, self.headers.get("X-Upgradarr-Token"), body))
        data = json.dumps(Catcher.answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def run_script(env, args=()):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("SAB_", "UPGRADARR_"))}
    return subprocess.run([sys.executable, SCRIPT, *args], env={**clean, **env}, capture_output=True, text=True, timeout=60)


def test_sabnzbd_script_asks_upgradarr_and_always_succeeds():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Catcher)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        Catcher.seen.clear()
        done = run_script({"UPGRADARR_URL": url, "UPGRADARR_PASSWORD": "pw", "SAB_NZO_ID": "SABnzbd_nzo_abc",
                           "SAB_COMPLETE_DIR": "/downloads/complete/Job", "SAB_FINAL_NAME": "Job", "SAB_CAT": "movies",
                           "SAB_PP_STATUS": "0"})
        assert done.returncode == 0 and "Downgrade: heavily compressed picture. [held]" in done.stdout
        path, token, body = Catcher.seen[0]
        assert path == "/hook/download" and token == "pw"
        assert body == {"client": "sabnzbd", "download_id": "SABnzbd_nzo_abc", "path": "/downloads/complete/Job",
                        "name": "Job", "category": "movies"}

        Catcher.seen.clear()
        failed = run_script({"UPGRADARR_URL": url, "SAB_NZO_ID": "x", "SAB_COMPLETE_DIR": "/d", "SAB_PP_STATUS": "1"})
        assert failed.returncode == 0 and Catcher.seen == [] and "not checked" in failed.stdout
        positional = run_script({"UPGRADARR_URL": url, "SAB_NZO_ID": "x"}, ["/d/Job", "job.nzb", "Job", "", "tv", "", "0"])
        assert positional.returncode == 0 and Catcher.seen[0][2]["path"] == "/d/Job" and Catcher.seen[0][2]["category"] == "tv"
    finally:
        server.shutdown()

    for env in ({}, {"UPGRADARR_URL": "http://127.0.0.1:9", "SAB_NZO_ID": "x", "SAB_COMPLETE_DIR": "/d", "UPGRADARR_TIMEOUT": "1"},
                {"UPGRADARR_URL": "http://127.0.0.1:9"}):
        done = run_script(env)
        assert done.returncode == 0, "the script must never fail a download"
        assert done.stdout.startswith("Upgradarr:")


# ---- rules the code itself must keep -------------------------------------------------------

# Calls that delete, move, rename or overwrite files. Upgradarr must not contain them,
# apart from the two listed writes into its own config folder.
BANNED = {"remove", "unlink", "rmdir", "removedirs", "rename", "renames", "replace", "truncate", "rmtree", "move",
          "copy", "copy2", "copyfile", "copytree", "write_bytes", "write_text", "chmod", "chown", "symlink", "link",
          "system", "popen", "startfile"}
ALLOWED = {("__main__.py", "copyfile"),     # copies the sample settings file into an empty config folder
           ("cleanup.py", "rmtree"), ("cleanup.py", "unlink"),   # opt-in: delete a download the user rejected
           ("config.py", "replace"),        # str.replace on a path string
           ("judge.py", "replace"), ("facts.py", "replace"), ("probe.py", "replace"), ("service.py", "replace")}


def python_files():
    for folder in (SRC, os.path.join(ROOT, "scripts")):
        for name in sorted(os.listdir(folder)):
            if name.endswith(".py"):
                yield name, os.path.join(folder, name)


def test_no_code_path_can_delete_move_or_overwrite_a_file():
    problems = []
    for name, path in python_files():
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if called in BANNED and (name, called) not in ALLOWED:
                problems.append(f"{name}:{node.lineno} calls {called}()")
            if called == "open" and not isinstance(func, ast.Attribute):
                mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
                text = mode.value if isinstance(mode, ast.Constant) else "r" if mode is None else "?"
                if any(letter in str(text) for letter in "wax+?"):
                    problems.append(f"{name}:{node.lineno} opens a file for writing")
            for keyword in node.keywords:
                if keyword.arg == "shell" and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False):
                    problems.append(f"{name}:{node.lineno} may run a shell")
    assert problems == []


def test_str_replace_exceptions_really_are_string_replaces():
    """The allow-list above lets `.replace(` through in a few files; make sure none is os.replace."""
    for name, path in python_files():
        text = open(path, encoding="utf-8").read()
        assert "os.replace" not in text and "shutil.move" not in text and "os.remove" not in text, name


def test_only_the_api_module_talks_to_the_apps_and_writes_go_through_one_gate():
    arr = open(os.path.join(SRC, "arr.py"), encoding="utf-8").read()
    tree = ast.parse(arr)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_call":
            method = node.args[0]
            if isinstance(method, ast.Constant):
                assert method.value == "GET", f"line {node.lineno}: only _get and _write may call _call directly"
    assert arr.count("self._call(") == 2
    for name, path in python_files():
        if name not in ("arr.py",):
            assert "/api/v3" not in open(path, encoding="utf-8").read(), f"{name} must not build API addresses"


def test_the_docker_example_mounts_media_read_only():
    compose = open(os.path.join(ROOT, "docker-compose.example.yml"), encoding="utf-8").read()
    mounts = [line.strip() for line in compose.splitlines() if line.strip().startswith("- /") and ":" in line]
    assert mounts, "the example must show the folders"
    for line in mounts:
        if "/config" in line.split(":")[1]:
            continue
        assert line.endswith(":ro"), f"media and downloads must be read-only: {line}"
