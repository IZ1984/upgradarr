"""Command line: `upgradarr serve`, `upgradarr compare NEW [OLD]`, `upgradarr selftest`."""

from __future__ import annotations

import argparse
import copy
import logging
import os
import shutil
import sys

from . import APP_NAME, __version__, settings
from .config import Config, ConfigError, ensure_password, load_config
from .judge import VERDICTS
from .service import Engine
from .store import Store

DEFAULT_CONFIG = os.environ.get("UPGRADARR_CONFIG", "/config/config.yml")
SAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.sample.yml")


def _load(path: str, create: bool = False) -> Config:
    if create and not os.path.exists(path) and os.path.exists(SAMPLE):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        shutil.copyfile(SAMPLE, path)
        print(f"Created {path}. Edit it to connect Radarr and Sonarr, then restart.")
    cfg = load_config(path)
    if create and "UPGRADARR_DATA_DIR" not in os.environ:
        cfg.data_dir = os.path.dirname(os.path.abspath(path))
    return cfg


def cmd_serve(args: argparse.Namespace) -> int:
    from waitress import serve

    from .web import create_app

    cfg = _load(args.config, create=True)
    base = copy.deepcopy(cfg)                       # config.yml and environment, without the Settings page
    try:
        cfg = settings.build(base, settings.read(cfg.data_dir))
    except ConfigError as exc:
        print(f"[warn] The settings saved on the Settings page were ignored: {exc}")
    if ensure_password(cfg):
        print(f"A password was generated and saved in {os.path.join(cfg.data_dir, 'password.txt')}. "
              f"Sign in as “{cfg.username}” with it, and use it as the webhook password.")
    engine = Engine(cfg, Store(os.path.join(cfg.data_dir, "upgradarr.db")))
    for note in engine.run_startup_checks():
        print(f"[{note['level']}] {note['text']}")
    engine.start_queue_checks()
    print(f"{APP_NAME} {__version__} is listening on port {cfg.port}.")
    serve(create_app(engine, cfg, base), host=cfg.host, port=cfg.port, threads=8, ident=APP_NAME)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    cfg = _load(args.config) if os.path.exists(args.config) else Config()
    engine = Engine(cfg, Store(":memory:"), clients={})
    result, rows = engine.compare_paths(args.new, args.old, args.name)
    print(f"\n{VERDICTS[result.verdict].upper()}  (confidence: {result.confidence})")
    print(result.headline + "\n")
    for problem in result.problems:
        print(f"  ! {problem.text}")
    for finding in result.findings:
        print(f"  - {finding.text}")
    if rows:
        width = max(len(label) for label, _, _ in rows)
        new_width = max(len(new) for _, new, _ in rows + [("", "NEW", "")])
        print(f"\n  {'':<{width}}  {'NEW':<{new_width}}  EXISTING")
        for label, new, old in rows:
            print(f"  {label:<{width}}  {new:<{new_width}}  {old}")
    print("\nUpgradarr measures files. It cannot see the picture.")
    engine.shutdown()
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    cfg = _load(args.config) if os.path.exists(args.config) else Config()
    engine = Engine(cfg, Store(":memory:"))
    worst = "ok"
    for note in engine.run_startup_checks():
        print(f"[{note['level']}] {note['text']}")
        if note["level"] == "error":
            worst = "error"
    engine.shutdown()
    return 1 if worst == "error" else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="upgradarr", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="path to config.yml")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the web page and the hooks").set_defaults(func=cmd_serve)
    compare = sub.add_parser("compare", help="compare two files by path")
    compare.add_argument("new", help="the new file")
    compare.add_argument("old", nargs="?", help="the file you already have")
    compare.add_argument("--name", help="the release name, if it differs from the file name")
    compare.set_defaults(func=cmd_compare)
    sub.add_parser("selftest", help="check ffprobe and the connections").set_defaults(func=cmd_selftest)
    sub.add_parser("version", help="print the version").set_defaults(func=lambda _a: print(__version__) or 0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    if not getattr(args, "func", None):
        args.func = cmd_serve
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"Configuration problem: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
