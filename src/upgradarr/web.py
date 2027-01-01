"""The web page and the two hook addresses."""

from __future__ import annotations

import os
import copy
import datetime
import hashlib
import hmac
import ipaddress
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, url_for

from .arr import ArrError
from .match import MatchError
from .library import FILTERS, narrow, COLUMNS, SORTS, as_csv, choose, file_type, languages, next_sort, show_of
from . import APP_NAME, __version__
from .mediainfo import narrow as narrow_report
from . import bins, settings
from .config import KNOWN_FLAGS, ConfigError
from .config import Config
from .judge import VERDICTS, fmt_size
from .service import Engine

THEMES = [
    ("gold", "⚡ Gold (dark)"), ("volt", "🔋 Volt (dark)"), ("cyber", "🌆 Neon city"), ("ops", "🎯 Black ops"),
    ("gears", "⚙️ Legion"), ("pitch", "⚽ Matchday"), ("skull", "💀 Skull"), ("knight", "🦇 Dark knight"),
    ("colony", "👽 Colony"), ("cyborg", "🤖 Cyborg"), ("pulp", "🍔 Pulp"), ("gattaca", "🧬 Gattaca (light)"),
    ("green", "🌿 Green (light)"), ("carbon", "🪸 Carbon & coral"), ("violet", "🔮 Electric violet"),
    ("classic", "📄 Classic (light)"),
]

def _branding() -> dict[str, Any]:
    """A name for the footer and a logo of your own, both optional: UPGRADARR_BRAND_NAME, and
    UPGRADARR_BRAND_LOGO as a data:image/ address."""
    name = os.environ.get("UPGRADARR_BRAND_NAME", "").strip()[:40]
    logo = os.environ.get("UPGRADARR_BRAND_LOGO", "").strip()
    themes = [(THEMES[0][0], f"⚡ {name} (dark)"), *THEMES[1:]] if name else THEMES
    return {"brand_name": name, "brand_logo": logo if logo.startswith("data:image/") else "", "themes": themes}


_VERDICT_TONE = {
    "real_upgrade": "good", "equal_smaller": "good", "new_file": "info", "sidegrade": "muted",
    "could_not_check": "muted", "different_cut": "warn", "downgrade": "bad", "suspicious": "bad",
}
_GRADE_WORD = {2: "better", 1: "slightly better", 0: "same", -1: "slightly worse", -2: "worse", None: "note"}
_GRADE_TONE = {2: "good", 1: "good", 0: "muted", -1: "warn", -2: "bad", None: "info"}


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


_HOME_NAMES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localhost")


def _is_local_request() -> bool:
    """True for a request that plainly comes from the home network: used by auth_skip_local.

    Three things must hold. The caller's address is private or loopback. Nothing forwarded the
    request (behind a reverse proxy every caller looks local, so the password stays on). And the
    page was reached by an IP address or a home-network name, which stops a web site on the
    internet from pointing its own name at this address (DNS rebinding)."""
    if any(request.headers.get(h) for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP", "X-Forwarded-Host")):
        return False
    try:
        caller = ipaddress.ip_address((request.remote_addr or "").split("%")[0])
    except ValueError:
        return False
    if isinstance(caller, ipaddress.IPv6Address) and caller.ipv4_mapped:
        caller = caller.ipv4_mapped
    if not (caller.is_private or caller.is_loopback or caller.is_link_local):
        return False
    host = (urlsplit("//" + (request.host or "")).hostname or "").lower()
    try:
        named = ipaddress.ip_address(host)
        return named.is_private or named.is_loopback or named.is_link_local
    except ValueError:
        return bool(host) and ("." not in host or host == "localhost" or host.endswith(_HOME_NAMES))


def create_app(engine: Engine, cfg: Config, base: Config | None = None) -> Flask:
    base = base or copy.deepcopy(cfg)
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
    csrf_token = hmac.new((cfg.password or "no-auth").encode("utf-8"), b"upgradarr-csrf", hashlib.sha256).hexdigest()

    def authorised() -> bool:
        if not cfg.auth_enabled:
            return True
        if cfg.auth_skip_local and _is_local_request():
            return True
        token = request.headers.get("X-Upgradarr-Token", "")
        if token and _same(token, cfg.password):
            return True
        auth = request.authorization
        return bool(auth and auth.type == "basic" and _same(auth.password or "", cfg.password))

    @app.before_request
    def guard() -> Response | None:
        if request.endpoint in ("healthz", "static"):
            return None
        if not authorised():
            return Response("Password needed.", 401, {"WWW-Authenticate": f'Basic realm="{APP_NAME}"'})
        if request.method == "POST" and not (request.endpoint or "").startswith("hook_"):
            origin = request.headers.get("Origin")
            if origin and urlsplit(origin).netloc != request.host:
                abort(403)
            if not _same(request.form.get("csrf", ""), csrf_token):
                abort(403)
        return None

    @app.after_request
    def headers(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: https://image.tmdb.org; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        # "same-origin", not "no-referrer": with no-referrer a browser sends "Origin: null" on this
        # page's own buttons, and the same-site check in guard() would then refuse them.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = {"static": "public, max-age=3600",
                                             "poster": "private, max-age=604800"}.get(request.endpoint or "", "no-store")
        return response

    @app.context_processor
    def common() -> dict[str, Any]:
        if cfg.mode == "report":
            mode_text, mode_tone = "Report only. Upgradarr changes nothing.", "good"
            if cfg.manual_override:
                mode_text = "Report only. Upgradarr changes nothing by itself. Your Import anyway and Reject buttons are on."
        elif cfg.dry_run:
            mode_text, mode_tone = f"{cfg.mode.capitalize()} mode, dry run. It records what it would do and changes nothing.", "warn"
        else:
            mode_text, mode_tone = f"{cfg.mode.capitalize()} mode is live. Upgradarr can hold or reject downloads.", "warn"
        if cfg.suspicious_tag:
            mode_text += f" It does put the tag “{cfg.suspicious_tag}” on suspicious films in Radarr."
        return {"app_name": APP_NAME, "version": __version__, **_branding(), "csrf": csrf_token,
                "verdicts": VERDICTS, "tone": _VERDICT_TONE, "grade_word": _GRADE_WORD, "grade_tone": _GRADE_TONE,
                "mode_text": mode_text, "mode_tone": mode_tone, "can_press": cfg.can_write, "deletes_rejected": bool(cfg.delete_rejected_from),
                "good_verdicts": ("real_upgrade", "equal_smaller", "new_file")}

    @app.template_filter("when")
    def when(timestamp: float | None) -> str:
        if not timestamp:
            return ""
        return datetime.datetime.fromtimestamp(timestamp).strftime("%d %b %Y, %H:%M")

    # ---- pages ---------------------------------------------------------------------------
    @app.get("/")
    def index() -> str:
        verdict = request.args.get("verdict") or None
        if verdict not in VERDICTS:
            verdict = None
        waiting = (engine.store.list_checks(50, state="held", verdict=verdict)
                   + engine.store.list_checks(100, state="blocked", verdict=verdict))
        engine.confirm_landed()
        waiting = [engine.refresh_space(item) for item in waiting]
        copies = {item["id"]: len(engine.waiting_copies(item)) for item in waiting}
        waiting.sort(key=lambda item: (item["instance"], item["title"]))       # copies sit together
        sidegrades = len(engine.store.list_checks(100, state="held", verdict="sidegrade"))
        kinds = {i.name: i.type for i in cfg.instances}
        goes_to = {item["id"]: engine.destination(item) for item in waiting}
        return render_template("index.html", goes_to=goes_to, kinds=kinds, copies=copies, sidegrades=sidegrades, held=waiting, message=request.args.get("message", ""),
                               checks=engine.store.list_checks(200, verdict=verdict),
                               counts=engine.store.counts(), chosen=verdict,
                               has_instances=bool(cfg.instances))

    app.add_template_filter(narrow_report, "narrow")
    app.add_template_filter(languages)
    app.add_template_filter(file_type)

    @app.get("/check/<int:check_id>")
    def check(check_id: int) -> str:
        item = engine.store.get_check(check_id)
        if not item:
            abort(404)
        item = engine.refresh_space(engine.mediainfo_for_page(item))
        return render_template("check.html", item=item, result=item["detail"].get("result") or {},
                               rows=item["detail"].get("rows") or [], audit=engine.store.list_audit(check_id),
                               copies={check_id: len(engine.waiting_copies(item))},
                               scores=engine.scores_for_page(item), quality=engine.quality_for_page(item),
                               picture=engine.picture_for_page(item, again=request.args.get("picture") == "again"),
                               message=request.args.get("message", ""))

    def library_choice() -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, str]]:
        data = engine.store.get_library()
        args = {name: request.args.get(name, "") for name in ("kind", "drive", "q", "series", "season", *FILTERS)}
        if args["kind"] == "radarr":
            args["series"] = ""
        if not args["series"]:
            args["season"] = ""
        args["sort"] = request.args.get("sort") if request.args.get("sort") in SORTS else "worst"
        rows = narrow(choose(data["rows"], args["kind"], args["drive"], args["q"], args["sort"], args["series"], args["season"]), args) if data else []
        return data, rows, args

    @app.get("/library")
    def library() -> str:
        data, rows, args = library_choice()
        drives = sorted({r["drive"] for r in data["rows"] if r["drive"]}) if data else []
        shows: dict[str, set[int]] = {}
        for row in (data["rows"] if data else []):
            name, number = show_of(row)
            if name:
                shows.setdefault(name, set()).update([] if number is None else [number])
        seasons = [str(n) for n in sorted(shows.get(args["series"], ()))]
        if args["season"] not in seasons:
            args["season"] = ""
            rows = narrow(choose(data["rows"], args["kind"], args["drive"], args["q"], args["sort"], args["series"]), args) if data else []
        return render_template("library.html", filters=FILTERS, state=args, shows=sorted(shows, key=str.lower), seasons=seasons, data=data, rows=rows[:500], total=len(rows), drives=drives,
                               columns=COLUMNS, next_sort=next_sort, working=engine.reading_library, **args)

    @app.get("/library.csv")
    def library_csv() -> Response:
        rows = library_choice()[1]
        return Response("\ufeff" + as_csv(rows), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=library.csv"})

    @app.get("/library/file")
    def library_file() -> str:
        data = engine.store.get_library()
        row = next((r for r in (data["rows"] if data else []) if r["key"] == request.args.get("key")), None)
        if not row:
            abort(404)
        return render_template("library_file.html", row=row, quality=engine.library_breakdown(row))

    @app.get("/poster/<name>/<int:media_id>")
    def poster(name: str, media_id: int) -> Response:
        client = engine.clients.get(name)
        if client is None:
            abort(404)
        try:
            picture = client.poster(media_id)
        except ArrError:
            abort(404)
        if not picture.startswith((b"\xff\xd8", b"\x89PNG")):
            abort(404)
        kind = "image/png" if picture.startswith(b"\x89PNG") else "image/jpeg"
        return Response(picture, mimetype=kind)

    @app.get("/library/match")
    def library_match() -> str:
        try:
            row, term, found, problem = engine.match_search(request.args.get("key", ""),
                                                            request.args.get("term", "").strip())
        except MatchError:
            abort(404)
        return render_template("match.html", row=row, term=term, found=found, problem=problem,
                               can_fix=engine.cfg.can_write, message=request.args.get("message", ""))

    @app.post("/library/match")
    def library_match_fix() -> Response:
        key, term = request.form.get("key", ""), request.form.get("term", "")
        tmdb = request.form.get("tmdb", "")
        if request.form.get("confirm") != "yes" or not tmdb.isdigit():
            message = "Tick the box first. Nothing was changed."
        else:
            try:
                message = f"Done: Radarr now calls it {engine.fix_match(key, int(tmdb), term)}. No file was changed."
            except MatchError as exc:
                message = str(exc)
        return redirect(url_for("library_match", key=key, term=term, message=message))

    @app.post("/library/scan")
    def library_scan() -> Response:
        engine.scan_library(names="names" in request.form)
        return redirect(url_for("library"))

    @app.get("/bins")
    def bins_page() -> str:
        return render_template("bins.html", bins=bins.look(engine), message=request.args.get("message", ""))

    @app.post("/bins")
    def bins_delete() -> Response:
        message = bins.delete(engine, request.form.get("app", ""), request.form.get("entry") or None)
        return redirect(url_for("bins_page", message=message))

    @app.template_filter("size")
    def size(nbytes: float) -> str:
        return fmt_size(nbytes) if nbytes else "0 MB"

    @app.get("/status")
    def status() -> str:
        notes = engine.run_startup_checks() if request.args.get("refresh") else (engine.startup or engine.run_startup_checks())
        return render_template("status.html", notes=notes, cfg=cfg, audit=engine.store.list_audit(limit=50))

    def settings_page(message: str = "", error: str = "", notes: list[dict[str, str]] | None = None) -> str:
        saved = settings.current(cfg)
        return render_template("settings.html", s=saved, apps=saved["instances"], message=message, error=error,
                               notes=notes or [], folders=base.delete_rejected_from, judgeable=settings.JUDGEABLE,
                               flags=sorted(KNOWN_FLAGS), has_webhook=bool(cfg.notify_webhook_url),
                               has_discord=bool(cfg.notify_discord_url), has_phone=bool(cfg.notify_phone_url))

    @app.get("/settings")
    def settings_show() -> str:
        return settings_page(message=request.args.get("message", ""))

    @app.post("/settings")
    def settings_save() -> str:
        try:
            data = settings.from_form(cfg, request.form)
            new = settings.build(base, data)
            settings.write(cfg.data_dir, data)
        except ConfigError as exc:
            return settings_page(error=f"Nothing was saved. {exc}")
        except OSError as exc:
            return settings_page(error=f"Nothing was saved: the config folder could not be written ({exc.strerror or exc}).")
        engine.apply(new)
        engine.startup = engine.run_startup_checks()
        engine.store.add_audit(None, "settings", "changed on the Settings page")
        return settings_page(message="Saved. It is in use now.", notes=engine.startup)

    @app.post("/scan")
    def scan() -> Response:
        engine.scan_queue()
        return redirect(url_for("index", message="Checking the Radarr and Sonarr queues now. "
                                                 "Big files take a minute or two each; refresh this page shortly."))

    @app.post("/clear")
    def clear() -> Response:
        cleared = engine.store.clear_finished()
        return redirect(url_for("index", message=f"Cleared {cleared} finished check{'' if cleared == 1 else 's'}. "
                                                 "Anything still waiting for you is kept."))

    @app.post("/check/<int:check_id>/keep")
    def keep(check_id: int) -> Response:
        _ok, message = engine.keep_only(check_id)
        return redirect(url_for("index", message=message))

    @app.post("/reject-sidegrades")
    def reject_sidegrades() -> Response:
        if request.form.get("sure") != "1":
            return redirect(url_for("index", message="Tick the box first. Nothing was rejected."))
        _ok, message = engine.reject_sidegrades()
        return redirect(url_for("index", message=message))

    @app.post("/picked")
    def picked() -> Response:
        """One of the four buttons under a download, applied to every ticked one."""
        ids = [int(i) for i in request.form.getlist("pick") if i.isdigit()]
        action = request.form.get("action", "")
        if request.form.get("sure") != "1" or not ids or action not in ("import", "again", "stop", "ban"):
            return redirect(url_for("index", message="Tick at least one download and press OK when asked. "
                                                     "Nothing was changed."))
        if action == "import":
            _ok, message = engine.import_picked(ids)
        else:
            _ok, message = engine.reject_picked(ids, search=action == "again", blocklist=action == "ban")
        return redirect(url_for("index", message=message))

    @app.post("/check/<int:check_id>/release")
    def release(check_id: int) -> Response:
        _ok, message = engine.release(check_id)
        return redirect(url_for("check", check_id=check_id, message=message))

    @app.post("/check/<int:check_id>/reject")
    def reject(check_id: int) -> Response:
        _ok, message = engine.reject(check_id, search=request.form.get("search", "1") != "0",
                                     blocklist=request.form.get("blocklist") == "1")
        return redirect(url_for("check", check_id=check_id, message=message))

    # ---- hooks ---------------------------------------------------------------------------
    @app.post("/hook/arr/<name>")
    def hook_arr(name: str) -> Response:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(ok=False, message="Expected a JSON object."), 400  # type: ignore[return-value]
        try:
            return jsonify(engine.handle_arr_webhook(name.lower(), payload))
        except KeyError:
            return jsonify(ok=False, message=f"No app called “{name}” is set up in Upgradarr."), 404  # type: ignore[return-value]

    @app.post("/hook/download")
    def hook_download() -> Response:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(action="continue", message="Expected a JSON object."), 400  # type: ignore[return-value]
        return jsonify(engine.handle_download_hook(payload))

    @app.get("/api/checks")
    def api_checks() -> Response:
        items = engine.store.list_checks(min(int(request.args.get("limit", 100) or 100), 1000))
        keep = ("id", "created", "instance", "stage", "title", "release_name", "verdict", "confidence",
                "headline", "state", "action")
        return jsonify([{k: item[k] for k in keep} for item in items])

    @app.get("/healthz")
    def healthz() -> Response:
        return jsonify(ok=True, app=APP_NAME, version=__version__)

    return app
