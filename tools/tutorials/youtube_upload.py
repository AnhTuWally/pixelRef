"""Direct YouTube Data API v3 upload (video, thumbnail, .srt captions) via OAuth 2.0 PKCE.

Credentials and tokens live under ``build/tutorials/_youtube/`` (gitignored):
  - ``client_secret.json`` (or ``YOUTUBE_CLIENT_SECRETS`` env var)
  - ``token.json`` (0600, auto-refreshed)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

try:
    import requests
except ImportError:  # only uploading needs it: the review page works without
    class requests:  # type: ignore[no-redef]  # noqa: N801
        """Stands in for the missing package: its calls say what to install."""

        @staticmethod
        def post(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("Uploading to YouTube needs the 'requests' package: pip install requests")

        put = post

from . import BUILD_DIR
from .publish import publish_fields
from .schema import EpisodeSpec, load_episode, load_manifest

YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload "
    "https://www.googleapis.com/auth/youtube.force-ssl"
)
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_VIDEO_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
UPLOAD_THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
UPLOAD_CAPTION_URL = "https://www.googleapis.com/upload/youtube/v3/captions"
PLAYLIST_ITEMS_URL = "https://www.googleapis.com/youtube/v3/playlistItems"
VALID_PRIVACY = frozenset({"unlisted", "private", "public"})
CHUNK_BYTES = 8 * 1024 * 1024  # 8 MB (must be a multiple of 256 KB for resumable upload)


def _youtube_dir(base_dir: Path | None = None) -> Path:
    return (base_dir or BUILD_DIR) / "_youtube"


def client_secrets_path(base_dir: Path | None = None) -> Path:
    env_path = os.environ.get("YOUTUBE_CLIENT_SECRETS", "").strip()
    if env_path and base_dir is None:
        return Path(env_path)
    return _youtube_dir(base_dir) / "client_secret.json"


def token_path(base_dir: Path | None = None) -> Path:
    return _youtube_dir(base_dir) / "token.json"


def pending_auth_path(base_dir: Path | None = None) -> Path:
    return _youtube_dir(base_dir) / "pending_auth.json"


def defaults_path(base_dir: Path | None = None) -> Path:
    return _youtube_dir(base_dir) / "defaults.json"


def load_upload_defaults(base_dir: Path | None = None) -> dict[str, str]:
    default_lang = "en-AU"
    try:
        default_lang = str(load_manifest().series.get("locale") or "en-AU")
    except Exception:
        pass
    out = {"language": default_lang, "playlist": ""}
    dpath = defaults_path(base_dir)
    if dpath.is_file():
        try:
            raw = json.loads(dpath.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if str(raw.get("language", "")).strip():
                    out["language"] = str(raw["language"]).strip()
                out["playlist"] = str(raw.get("playlist", "")).strip()
        except Exception:
            pass
    return out


def save_upload_defaults(language: str, playlist: str, base_dir: Path | None = None) -> Path:
    dpath = defaults_path(base_dir)
    dpath.parent.mkdir(parents=True, exist_ok=True)
    dpath.write_text(
        json.dumps({"language": language.strip(), "playlist": playlist.strip()}, indent=2) + "\n",
        encoding="utf-8",
    )
    return dpath


def parse_playlist_id(raw: str) -> str:
    """Extract a YouTube playlist ID from a URL (``?list=PL...``) or a bare ID."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if "://" in text or text.startswith("youtube.com") or text.startswith("www."):
        parsed = urllib.parse.urlparse(text if "://" in text else f"https://{text}")
        pid = urllib.parse.parse_qs(parsed.query).get("list", [""])[0].strip()
        if not pid:
            raise ValueError("Playlist URL must include a ?list=PL... parameter")
        return pid
    if any(ch.isspace() or ch in "/?&#" for ch in text):
        raise ValueError(f"Invalid playlist ID or URL: {text!r}")
    return text


def _load_client_config(base_dir: Path | None = None) -> dict[str, Any]:
    path = client_secrets_path(base_dir)
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing YouTube OAuth client secrets at {path}. "
            "Paste your Google Cloud OAuth Desktop Client JSON in the Publish tab first."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    cfg = data.get("installed") or data.get("web") or data
    if not isinstance(cfg, dict) or not cfg.get("client_id") or not cfg.get("client_secret"):
        raise ValueError("Invalid client_secret.json: missing client_id or client_secret")
    return cfg


def save_client_secrets(raw_json: str, base_dir: Path | None = None) -> Path:
    """Validate and save Google OAuth Desktop Client JSON to ``client_secret.json``."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON: {exc}") from exc
    cfg = data.get("installed") or data.get("web") or data
    if not isinstance(cfg, dict) or not cfg.get("client_id") or not cfg.get("client_secret"):
        raise ValueError("Expected Google OAuth client JSON containing 'installed' (or 'web') with client_id & client_secret")
    dest = _youtube_dir(base_dir) / "client_secret.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        dest.chmod(0o600)
    except OSError:
        pass
    return dest


def auth_status(base_dir: Path | None = None) -> dict[str, Any]:
    """Safe status summary for the UI (never returns secrets or tokens)."""
    cpath = client_secrets_path(base_dir)
    tpath = token_path(base_dir)
    has_secrets = False
    if cpath.is_file():
        try:
            _load_client_config(base_dir)
            has_secrets = True
        except Exception:
            has_secrets = False
    has_token = False
    if tpath.is_file():
        try:
            tok = json.loads(tpath.read_text(encoding="utf-8"))
            has_token = bool(tok.get("refresh_token") or tok.get("access_token"))
        except Exception:
            has_token = False
    pending_url = ""
    ppath = pending_auth_path(base_dir)
    if not (has_secrets and has_token) and ppath.is_file():
        try:
            pdata = json.loads(ppath.read_text(encoding="utf-8"))
            if float(pdata.get("expires_at", 0.0)) > time.time():
                pending_url = str(pdata.get("url", ""))
        except Exception:
            pending_url = ""
    return {
        "has_client_secrets": has_secrets,
        "has_token": has_token,
        "ready": has_secrets and has_token,
        "pending_auth_url": pending_url,
        "defaults": load_upload_defaults(base_dir),
        "client_secrets_path": str(cpath),
        "token_path": str(tpath),
    }


def disconnect_youtube(base_dir: Path | None = None) -> None:
    tpath = token_path(base_dir)
    if tpath.exists():
        tpath.unlink()


def _save_token(tok: dict[str, Any], base_dir: Path | None = None) -> Path:
    tpath = token_path(base_dir)
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(json.dumps(tok, indent=2) + "\n", encoding="utf-8")
    try:
        tpath.chmod(0o600)
    except OSError:
        pass
    return tpath


def run_oauth_flow(
    open_browser: bool = True,
    timeout: int = 180,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Run local loopback OAuth 2.0 PKCE flow and persist ``token.json``."""
    cfg = _load_client_config(base_dir)
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(24)

    result: dict[str, str] = {}

    class _Callback(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/oauth2callback":
                self.send_error(404)
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("state", [""])[0] != state:
                result["error"] = "OAuth state mismatch"
            elif "error" in qs:
                result["error"] = qs["error"][0]
            elif "code" in qs:
                result["code"] = qs["code"][0]
            else:
                result["error"] = "Missing authorization code"
            ok = "code" in result
            html_body = (
                "<h2>YouTube connected!</h2><p>You can close this tab and return to Review Studio.</p>"
                if ok
                else f"<h2>OAuth failed</h2><p>{result.get('error', 'Unknown error')}</p>"
            ).encode("utf-8")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_body)))
            self.end_headers()
            self.wfile.write(html_body)

    server = HTTPServer(("127.0.0.1", 0), _Callback)
    server.timeout = 1.0
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/oauth2callback"

    params = urllib.parse.urlencode({
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    })
    url = f"{AUTH_URL}?{params}"
    deadline = time.time() + max(10, timeout)
    ppath = pending_auth_path(base_dir)
    ppath.parent.mkdir(parents=True, exist_ok=True)
    ppath.write_text(json.dumps({"url": url, "expires_at": deadline}) + "\n", encoding="utf-8")
    print(f"Open this URL to authorize YouTube upload:\n{url}", flush=True)
    if open_browser:
        webbrowser.open(url)

    try:
        while not result and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
        if ppath.exists():
            ppath.unlink()

    if not result:
        raise TimeoutError(f"Timed out after {timeout}s waiting for Google OAuth callback")
    if "error" in result:
        raise RuntimeError(f"Google OAuth error: {result['error']}")

    resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "code": result["code"],
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(f"Token exchange failed ({resp.status_code}): {resp.text[:300]}")
    tok = resp.json()
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 3600))
    _save_token(tok, base_dir)
    return tok


def get_access_token(base_dir: Path | None = None) -> str:
    tpath = token_path(base_dir)
    if not tpath.is_file():
        raise RuntimeError("YouTube account is not connected yet. Connect in the Publish tab or run `youtube-auth`.")
    tok = json.loads(tpath.read_text(encoding="utf-8"))
    access = str(tok.get("access_token", ""))
    expires_at = float(tok.get("expires_at", 0.0))
    if access and time.time() < expires_at - 60.0:
        return access
    refresh = str(tok.get("refresh_token", ""))
    if not refresh:
        raise RuntimeError("YouTube token expired and has no refresh_token; reconnect YouTube.")
    cfg = _load_client_config(base_dir)
    resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(f"Failed to refresh YouTube token ({resp.status_code}): {resp.text[:300]}")
    updated = resp.json()
    tok["access_token"] = updated["access_token"]
    tok["expires_at"] = time.time() + float(updated.get("expires_in", 3600))
    if updated.get("refresh_token"):
        tok["refresh_token"] = updated["refresh_token"]
    _save_token(tok, base_dir)
    return str(tok["access_token"])


def upload_record_path(ep: EpisodeSpec, out_root: Path | None = None) -> Path:
    return (out_root or BUILD_DIR) / ep.id / "youtube_upload.json"


def load_upload_record(ep: EpisodeSpec, out_root: Path | None = None) -> dict[str, Any] | None:
    path = upload_record_path(ep, out_root)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _upload_resumable_video(
    token: str,
    video_path: Path,
    metadata: dict[str, Any],
) -> str:
    file_size = video_path.stat().st_size
    init_resp = requests.post(
        UPLOAD_VIDEO_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        },
        json=metadata,
        timeout=60,
    )
    if not init_resp.ok:
        raise RuntimeError(f"YouTube upload init failed ({init_resp.status_code}): {init_resp.text[:400]}")
    upload_url = init_resp.headers.get("Location")
    if not upload_url:
        raise RuntimeError("YouTube upload init did not return a resumable Location URL")

    offset = 0
    with video_path.open("rb") as fh:
        while offset < file_size:
            chunk = fh.read(CHUNK_BYTES)
            if not chunk:
                break
            end = offset + len(chunk) - 1
            put_resp = requests.put(
                upload_url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end}/{file_size}",
                    "Content-Type": "video/mp4",
                },
                data=chunk,
                timeout=300,
            )
            if put_resp.status_code in (200, 201):
                body = put_resp.json()
                vid = str(body.get("id", ""))
                if not vid:
                    raise RuntimeError("YouTube upload completed without a video id")
                return vid
            if put_resp.status_code != 308:
                raise RuntimeError(f"YouTube chunk upload failed ({put_resp.status_code}): {put_resp.text[:400]}")
            offset = end + 1
            pct = int(round((offset / max(1, file_size)) * 100))
            print(f"uploaded {pct}% ({offset}/{file_size} bytes)", flush=True)
    raise RuntimeError("YouTube resumable upload ended before receiving video id")


def _upload_thumbnail(token: str, video_id: str, thumb_path: Path) -> None:
    resp = requests.post(
        UPLOAD_THUMB_URL,
        params={"videoId": video_id, "uploadType": "media"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "image/png",
        },
        data=thumb_path.read_bytes(),
        timeout=60,
    )
    if not resp.ok:
        raise RuntimeError(f"Thumbnail upload failed ({resp.status_code}): {resp.text[:250]}")


def _upload_captions(token: str, video_id: str, srt_path: Path, language: str = "en-AU", name: str = "English") -> None:
    boundary = f"pxref_{secrets.token_hex(12)}"
    snippet = json.dumps({
        "snippet": {
            "videoId": video_id,
            "language": language,
            "name": name,
            "isDraft": False,
        }
    }).encode("utf-8")
    srt_bytes = srt_path.read_bytes()
    body = b"".join([
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("utf-8"),
        snippet,
        f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n".encode("utf-8"),
        srt_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ])
    resp = requests.post(
        UPLOAD_CAPTION_URL,
        params={"uploadType": "multipart", "part": "snippet"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        data=body,
        timeout=60,
    )
    if not resp.ok:
        raise RuntimeError(f"Captions upload failed ({resp.status_code}): {resp.text[:250]}")


def _add_to_playlist(token: str, video_id: str, playlist_id: str) -> None:
    resp = requests.post(
        PLAYLIST_ITEMS_URL,
        params={"part": "snippet"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        },
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(f"Playlist add failed ({resp.status_code}): {resp.text[:250]}")


def upload_episode(
    ep_id_or_slug: str,
    *,
    privacy: str = "unlisted",
    category_id: str = "27",
    language: str = "",
    playlist: str = "",
    upload_thumbnail: bool = True,
    upload_captions: bool = True,
    out_root: Path | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Upload the episode's final MP4, thumbnail and .srt captions to YouTube."""
    if privacy not in VALID_PRIVACY:
        raise ValueError(f"Invalid privacy {privacy!r}; expected one of {sorted(VALID_PRIVACY)}")
    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    video_path = ep_build / f"{ep.id}_final.mp4"
    if not video_path.is_file():
        raise FileNotFoundError(f"Missing final video at {video_path}; run `edit {ep.id}` first.")

    defs = load_upload_defaults(base_dir)
    lang = (language or defs.get("language") or "en-AU").strip()
    pid = parse_playlist_id(playlist) if str(playlist or "").strip() else ""

    fields = publish_fields(ep, out_root)
    token = get_access_token(base_dir)
    save_upload_defaults(lang, str(playlist or "").strip(), base_dir)

    metadata = {
        "snippet": {
            "title": str(fields["title"])[:100],
            "description": str(fields["description"])[:5000],
            "tags": [str(t) for t in fields.get("tags", [])][:30],
            "categoryId": str(category_id),
            "defaultLanguage": lang,
            "defaultAudioLanguage": lang,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }
    video_id = _upload_resumable_video(token, video_path, metadata)

    warnings: list[str] = []
    thumb_ok = False
    thumb_path = ep_build / f"{ep.id}_thumbnail.png"
    if upload_thumbnail and thumb_path.is_file():
        try:
            _upload_thumbnail(token, video_id, thumb_path)
            thumb_ok = True
        except Exception as exc:
            warnings.append(str(exc))

    cap_ok = False
    srt_path = ep_build / f"{ep.id}.srt"
    if upload_captions and srt_path.is_file():
        try:
            _upload_captions(token, video_id, srt_path, language=lang)
            cap_ok = True
        except Exception as exc:
            warnings.append(str(exc))

    playlist_ok = False
    if pid:
        try:
            _add_to_playlist(token, video_id, pid)
            playlist_ok = True
        except Exception as exc:
            warnings.append(str(exc))

    record = {
        "episode": ep.id,
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
        "privacy": privacy,
        "language": lang,
        "playlist_id": pid,
        "playlist_url": f"https://www.youtube.com/playlist?list={pid}" if pid else "",
        "playlist_added": playlist_ok,
        "title": metadata["snippet"]["title"],
        "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "thumbnail_uploaded": thumb_ok,
        "captions_uploaded": cap_ok,
        "warnings": warnings,
    }
    rec_path = upload_record_path(ep, out_root)
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    rec_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record
