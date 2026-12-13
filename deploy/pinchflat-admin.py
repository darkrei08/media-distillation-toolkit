#!/usr/bin/env python3
"""Host-side Pinchflat-NGX admin: no browser, no manual UI steps.

Pinchflat-NGX has no REST API for sources/profiles (routes return 404);
the web forms are plain Phoenix form POSTs, so this script replays them
with a cookie-jar session taken from deploy/pinchflat-runtime/.env.

Commands:
  profiles                                     list media profiles
  profile-create NAME SUB_LANGS [--force]      create profile (subs+thumb+meta on)
  source-create URL NAME PROFILE_ID --gate PATH [--subdir D] [--dry-run]
  retry-failed SOURCE_ID --gate PATH [--dry-run]   GET force_download per failed item (gate required)
  stats SOURCE_ID                              Downloaded/Pending/Failed counts

Known limits (verified 2026-12-13): LiveView-only actions (bulk
"Retry Transient Failed", table pagination past page 1) are not covered;
retry-failed walks page 1 of the Failed tab and warns when more exist.
"""
import argparse, base64, http.cookiejar, json, re, sys, urllib.error, urllib.parse, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8945"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def _identity_url(value: str) -> str:
    # Strict coverage identity: full netloc (userinfo included), path and
    # query preserved; only the fragment is dropped.
    parts = urllib.parse.urlsplit(value)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def _scope_url(value: str) -> str:
    parts = urllib.parse.urlsplit(value)
    host = parts.netloc.rsplit("@", 1)[-1]
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, parts.query, ""))


def _submitted_url(value: str) -> str:
    parts = urllib.parse.urlsplit(_scope_url(value))
    kept = [(qk, qv) for qk, qv in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            if qk.lower() in ("v", "list", "id", "video_id") and re.fullmatch(r"[\w\-]+", qv)]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(kept), ""))


def _check_gate(gate_path: str) -> tuple[bool, list[str], dict, str]:
    """Validate-first rights gate (deny by default, private use only)."""
    from media_distill.rights_gate import validate_gate
    from datetime import datetime, timezone

    try:
        record = json.loads(Path(gate_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, ["gate_unreadable"], {}, ""
    ok, reasons, normalized = validate_gate(record, datetime.now(timezone.utc))
    raw_url = record.get("source_url") if isinstance(record, dict) else ""
    if not isinstance(raw_url, str):
        raw_url = ""
    if ok and normalized.get("intended_use") != "private":
        return False, ["gate_intended_use_not_private"], normalized, raw_url
    return ok, reasons, normalized, raw_url


def _find_by_id(payload: object, wanted_id: str) -> dict | None:
    """First object whose own id matches, in payload or known wrappers."""
    candidates = [payload]
    if isinstance(payload, dict):
        for wrap_key in ("data", "media"):
            wrapped = payload.get(wrap_key)
            if isinstance(wrapped, dict):
                candidates.append(wrapped)
            elif isinstance(wrapped, list):
                candidates.extend(wrapped)
    elif isinstance(payload, list):
        candidates.extend(payload)
    for candidate in candidates:
        if isinstance(candidate, dict) and str(candidate.get("id")) == wanted_id:
            return candidate
    return None


def _dry_value(k: str, v: str) -> str:
    if re.search(r"(?i)(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session|csrf)", k):
        return "<redacted>"
    if re.search(r"(?i)\b(Bearer|Basic)\s+\S+", urllib.parse.unquote(v)):
        return "<redacted>"
    if re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?[\"']?\s*[:=]", urllib.parse.unquote(v)):
        return "<redacted>"
    if "://" in v:
        parts = urllib.parse.urlsplit(_scope_url(v))
        kept = [(qk, qv) for qk, qv in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                if qk.lower() in ("v", "list", "id", "video_id") and re.fullmatch(r"[\w\-]+", qv)]
        sanitized = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(kept), ""))
        _segments = [s for s in urllib.parse.unquote(parts.path).split("/") if s]
        if any(re.fullmatch(r"(?i)(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(s|Id|ID)?", s) for s in _segments):
            return "<redacted>"
        if re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?[\"']?\s*[:=]", urllib.parse.unquote(sanitized)):
            return "<redacted>"
        return sanitized
    return v


def _item_original_url(payload: object, media_id: str) -> str | None:
    # Bind the URL to this media item: only a candidate object whose own
    # id matches may supply original_url (never a nested unrelated URL).
    candidates = [payload]
    if isinstance(payload, dict):
        for wrap_key in ("data", "media"):
            wrapped = payload.get(wrap_key)
            if isinstance(wrapped, dict):
                candidates.append(wrapped)
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if str(candidate.get("id")) != media_id:
            continue
        value = candidate.get("original_url")
        if isinstance(value, str) and value:
            return value
    return None


def _deny(reasons: list[str]) -> int:
    for reason in reasons:
        print(f"denied: {reason}", file=sys.stderr)
    return 1


def load_env(path: Path) -> dict:
    env = {}
    for ln in path.read_text().splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and "=" in ln:
            k, v = ln.split("=", 1)
            env[k] = v
    return env


class _StripCrossHostAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never forward Authorization cross-host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old_parts = urllib.parse.urlsplit(req.full_url)
            new_parts = urllib.parse.urlsplit(newurl)
            if (old_parts.hostname, old_parts.port) != (new_parts.hostname, new_parts.port):
                new.remove_header("Authorization")
        return new


class Client:
    def __init__(self, env_file: Path):
        env = load_env(env_file)
        user = env.get("PINCHFLAT_USERNAME", "ema")
        pw = env["PINCHFLAT_PASSWORD"]
        self.auth = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            _StripCrossHostAuthRedirect(),
            urllib.request.HTTPCookieProcessor(self.cj))

    def get(self, path: str) -> tuple[int, str, str]:
        req = urllib.request.Request(BASE + path, headers={"Authorization": self.auth})
        try:
            r = self.opener.open(req, timeout=30)
            return r.status, r.url, r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            return e.code, BASE + path, e.read().decode("utf-8", "ignore")

    def post(self, path: str, pairs: list) -> tuple[int, str, str]:
        body = urllib.parse.urlencode(pairs).encode()
        req = urllib.request.Request(
            BASE + path, data=body,
            headers={"Authorization": self.auth,
                     "Content-Type": "application/x-www-form-urlencoded"})
        try:
            r = self.opener.open(req, timeout=30)
            return r.status, r.url, r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            return e.code, BASE + path, e.read().decode("utf-8", "ignore")


def form_pairs(html: str, check_on: set, overrides: dict) -> list:
    """Browser-style submission pairs from the first form in the page."""
    pairs = []
    for m in re.finditer(r"<(input|select|textarea)[^>]*>", html):
        t, tag = m.group(0), m.group(1)
        nm = re.search(r'name="([^"]+)"', t)
        if not nm:
            continue
        name = nm.group(1)
        if tag == "input":
            typ = (re.search(r'type="([^"]+)"', t) or [None, "text"])[1]
            val = (re.search(r'value="([^"]*)"', t) or [None, ""])[1]
            if typ == "checkbox":
                if name in check_on:
                    pairs.append((name, "true"))
                continue
            if typ in ("submit", "button", "file"):
                continue
            if typ == "radio" and "checked" not in t:
                continue
            pairs.append((name, overrides.get(name, val)))
        elif tag == "textarea":
            vm = re.search(r">(.*?)</textarea>", html[m.start():m.start() + 3000], re.S)
            pairs.append((name, overrides.get(name, vm.group(1).strip() if vm else "")))
        else:
            seg = html[m.start():m.start() + 4000]
            sel = re.search(r'<option[^>]*selected[^>]*value="([^"]*)"', seg) or \
                  re.search(r'<option[^>]*value="([^"]*)"[^>]*selected', seg)
            opts = re.findall(r'<option[^>]*value="([^"]*)"[^>]*>', seg)
            pairs.append((name, overrides.get(name, sel.group(1) if sel else (opts[0] if opts else ""))))
    return pairs


PROFILE_CHECK_ON = {
    "media_profile[download_subs]", "media_profile[embed_subs]",
    "media_profile[download_auto_subs]", "media_profile[download_thumbnail]",
    "media_profile[embed_thumbnail]", "media_profile[download_metadata]",
    "media_profile[embed_metadata]",
}
# No automatic downloads at creation: a gate covering the source URL does
# not cover every future media item a channel/playlist source would pull.
# Download per media item through the gate-checked CLI enqueue/retry instead.
SOURCE_CHECK_ON: set[str] = set()


def cmd_profiles(c: Client) -> int:
    _, _, html = c.get("/media_profiles")
    by_id = {}
    for m in re.finditer(r'href="/media_profiles/(\d+)"[^>]*>([^<]{2,60})<', html):
        name = m.group(2).strip()
        if name and not name.startswith("/"):
            by_id[m.group(1)] = name
    for pid in sorted(by_id, key=int):
        print(f"{pid}\t{by_id[pid]}")
    print(f"# {len(by_id)} profile(s)")
    return 0


def cmd_profile_create(c: Client, name: str, langs: str) -> int:
    _, _, html = c.get("/media_profiles/new")
    pairs = form_pairs(html, PROFILE_CHECK_ON,
                       {"media_profile[name]": name, "media_profile[sub_langs]": langs})
    status, url, _ = c.post("/media_profiles", pairs)
    print(f"POST /media_profiles -> {status} {_dry_value('url', url)}")
    return 0 if status == 200 else 1


def cmd_source_create(c: Client, args) -> int:
    ok, reasons, normalized, raw_gate_url = _check_gate(args.gate)
    if not ok:
        return _deny(reasons)
    gate_scope = _scope_url(raw_gate_url)
    submitted_url = _submitted_url(args.url)
    if _identity_url(args.url) != _identity_url(raw_gate_url) or _scope_url(submitted_url) != gate_scope or _identity_url(submitted_url) != _identity_url(raw_gate_url):
        return _deny(["gate_does_not_cover_source"])
    form_status, _, html = c.get("/sources/new")
    if form_status != 200 or not html:
        print("denied: source_form_unavailable", file=sys.stderr)
        return 1
    overrides = {
        "source[original_url]": submitted_url,
        "source[custom_name]": args.name,
        "source[media_profile_id]": str(args.profile_id),
        "source[cookie_behaviour]": "when_needed",
        "source[download_subdirectory]": args.subdir or "",
    }
    pairs = form_pairs(html, SOURCE_CHECK_ON, overrides)
    if not set(overrides) <= {k for k, _ in pairs}:
        print("denied: source_form_incomplete", file=sys.stderr)
        return 1
    # Hidden inputs / checked radios can also carry download switches:
    # drop them so creation never auto-downloads (gate is per-media).
    pairs = [(k, v) for k, v in pairs
             if k not in ("source[download_media]", "source[download_public_media]")]
    if args.dry_run:
        for k, v in pairs:
            print(f"{k}={_dry_value(k, v)}")
        print("# dry-run: no POST sent")
        return 0
    ok_now, reasons_now, _, raw_now = _check_gate(args.gate)
    if not ok_now:
        return _deny(reasons_now)
    if _identity_url(args.url) != _identity_url(raw_now) or _scope_url(submitted_url) != _scope_url(raw_now) or _identity_url(submitted_url) != _identity_url(raw_now):
        return _deny(["gate_does_not_cover_source"])
    status, url, _ = c.post("/sources", pairs)
    print(f"POST /sources -> {status} {_dry_value('url', url)}")
    return 0 if status == 200 else 1


def cmd_retry_failed(c: Client, args) -> int:
    ok, reasons, normalized, raw_gate_url = _check_gate(args.gate)
    if not ok:
        return _deny(reasons)
    gate_scope = _identity_url(raw_gate_url)
    _, _, html = c.get(f"/sources/{args.source_id}?tab=failed")
    ids = []
    for m in re.finditer(rf'href="/sources/{args.source_id}/media/(\d+)"', html):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    more = "Next page" in html
    print(f"# failed item(s) on page 1: {len(ids)}{' (WARNING: more pages exist, LiveView pagination not covered)' if more else ''}")
    denied_any = False
    for mid in ids:
        status, _, body = c.get(f"/api/media/{mid}")
        item_obj = None
        if status == 200:
            try:
                item_obj = _find_by_id(json.loads(body), mid)
            except json.JSONDecodeError:
                item_obj = None
        item_url = item_obj.get("original_url") if item_obj else None
        if not isinstance(item_url, str):
            item_url = None
        if not item_url or _identity_url(item_url) != gate_scope:
            print(f"denied: gate_does_not_cover_media (media {mid})", file=sys.stderr)
            denied_any = True
            continue
        path = f"/sources/{args.source_id}/media/{mid}/force_download"
        if args.dry_run:
            print(f"DRY-RUN GET {path}")
            continue
        ok_now, reasons_now, _, raw_now = _check_gate(args.gate)
        if not ok_now:
            for reason in reasons_now:
                print(f"denied: {reason}", file=sys.stderr)
            denied_any = True
            continue
        if _identity_url(item_url) != _identity_url(raw_now):
            print(f"denied: gate_does_not_cover_media (media {mid})", file=sys.stderr)
            denied_any = True
            continue
        status, url, _ = c.get(path)
        print(f"GET {path} -> {status} {_dry_value('url', url)}")
    return 1 if denied_any else 0


def cmd_stats(c: Client, args) -> int:
    _, _, html = c.get(f"/sources/{args.source_id}")
    for label, key in (("Downloaded", "downloaded"), ("Pending", "pending"),
                       ("Failed", "failed"), ("Skipped", "skipped")):
        m = re.search(rf"{label}:\s*(\d+)", html)
        print(f"{key}={m.group(1) if m else '?'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env-file", type=Path, default=HERE / "pinchflat-runtime" / ".env")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("profiles")
    p = sub.add_parser("profile-create"); p.add_argument("name"); p.add_argument("langs")
    s = sub.add_parser("source-create")
    s.add_argument("url"); s.add_argument("name"); s.add_argument("profile_id", type=int)
    s.add_argument("--gate", required=True); s.add_argument("--subdir", default=""); s.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("retry-failed"); r.add_argument("source_id", type=int); r.add_argument("--gate", required=True)
    r.add_argument("--dry-run", action="store_true")
    t = sub.add_parser("stats"); t.add_argument("source_id", type=int)
    args = ap.parse_args()
    if args.cmd in ("source-create", "retry-failed"):
        ok, reasons, _, _ = _check_gate(args.gate)
        if not ok:
            return _deny(reasons)
    c = Client(args.env_file)
    if args.cmd == "profiles":
        return cmd_profiles(c)
    if args.cmd == "profile-create":
        return cmd_profile_create(c, args.name, args.langs)
    if args.cmd == "source-create":
        return cmd_source_create(c, args)
    if args.cmd == "retry-failed":
        return cmd_retry_failed(c, args)
    if args.cmd == "stats":
        return cmd_stats(c, args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
