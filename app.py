import re
import secrets
from datetime import datetime, timezone
from flask import Flask, request, jsonify, make_response
from flask_cors import CORS
from pymongo import MongoClient, ASCENDING
from pymongo.errors import DuplicateKeyError
import yt_dlp

# ==============================================================================
# DIRECT CONFIGURATION (Edit these values directly before deploying to Render)
# ==============================================================================
MONGO_URI = "mongodb+srv://kumaramarjit5538_db_user:C4nDO5Cdk59aTjl5@cluster0.onk404u.mongodb.net/?retryWrites=true&w=majority"
AUTO_DELETE_SECONDS = 259200  # 3 days default (172800 = 2 days, 432000 = 5 days)
MAX_IMAGE_BYTES = 110 * 1024  # 110 KB max Base64 payload limit
# ==============================================================================

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}})

# Lazy-initialized MongoDB collection so keep-alive routes never touch DB
_collection = None


def get_portraits_collection():
    global _collection
    if _collection is None:
        client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        db = client["living_ascii_portrait"]
        col = db["portraits"]
        col.create_index([("shareId", ASCENDING)], unique=True)
        col.create_index([("createdAt", ASCENDING)], expireAfterSeconds=AUTO_DELETE_SECONDS)
        _collection = col
    return _collection


# ==============================================================================
# UPTIMEROBOT KEEP-ALIVE ENDPOINTS (Zero DB calls, instant 200 OK)
# ==============================================================================
@app.route("/", methods=["GET", "HEAD"])
@app.route("/ping", methods=["GET", "HEAD"])
@app.route("/health", methods=["GET", "HEAD"])
def keep_alive():
    if request.method == "HEAD":
        resp = make_response("", 200)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    resp = jsonify({"status": "alive", "service": "living-ascii-backend"})
    resp.status_code = 200
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ==============================================================================
# YOUTUBE MUSIC SEARCH ENDPOINT
# ==============================================================================
@app.route("/api/search", methods=["GET"])
def search_youtube():
    query = (request.args.get("q") or "").strip()
    if not query:
        return jsonify({"error": "Missing query parameter 'q'"}), 400

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "noplaylist": True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch6:{query}", download=False)

        entries = info.get("entries") or []
        results = []
        for entry in entries:
            if not entry:
                continue
            video_id = entry.get("id")
            duration = entry.get("duration")
            if not video_id or not duration or duration < 15:
                continue
            thumbnails = entry.get("thumbnails") or []
            thumb_url = (
                thumbnails[-1].get("url")
                if thumbnails
                else f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            )
            results.append({
                "videoId": video_id,
                "title": entry.get("title", "Untitled Track"),
                "duration": int(duration),
                "thumbnail": thumb_url,
            })

        return jsonify({"results": results[:6]}), 200
    except Exception as exc:
        return jsonify({"error": f"Search failed: {str(exc)}"}), 500


# ==============================================================================
# CREATE SHAREABLE PORTRAIT ENDPOINT
# ==============================================================================
@app.route("/api/create", methods=["POST"])
def create_portrait():
    data = request.get_json(silent=True) or {}

    image = data.get("image", "")
    video_id = (data.get("videoId") or "").strip()
    song_title = (data.get("songTitle") or "").strip()[:160]
    lyrics = data.get("lyrics") or []

    if not isinstance(image, str) or not image.startswith("data:image/"):
        return jsonify({"error": "Valid Base64 image data URL is required."}), 400

    if len(image.encode("utf-8")) > MAX_IMAGE_BYTES:
        return jsonify({"error": "Image payload exceeds 110 KB limit."}), 413

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return jsonify({"error": "Invalid YouTube videoId."}), 400

    try:
        start_time = max(0.0, float(data.get("startTime", 0)))
        end_time = float(data.get("endTime", start_time + 30))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid startTime or endTime."}), 400

    if end_time - start_time < 5 or end_time - start_time > 60:
        return jsonify({"error": "Hook duration must be between 5 and 60 seconds."}), 400

    sanitized_lyrics = []
    if isinstance(lyrics, list):
        for item in lyrics[:120]:
            if isinstance(item, dict) and "time" in item and "text" in item:
                try:
                    t = float(item["time"])
                    txt = str(item["text"]).strip()[:140]
                    if txt:
                        sanitized_lyrics.append({"time": round(t, 2), "text": txt})
                except (TypeError, ValueError):
                    continue

    col = get_portraits_collection()

    for _ in range(5):
        share_id = secrets.token_urlsafe(5)
        doc = {
            "shareId": share_id,
            "image": image,
            "videoId": video_id,
            "songTitle": song_title,
            "startTime": round(start_time, 2),
            "endTime": round(end_time, 2),
            "lyrics": sanitized_lyrics,
            "createdAt": datetime.now(timezone.utc),
        }
        try:
            col.insert_one(doc)
            return jsonify({"id": share_id}), 201
        except DuplicateKeyError:
            continue

    return jsonify({"error": "Could not allocate unique share ID."}), 500


# ==============================================================================
# FETCH PORTRAIT BY SHARE ID ENDPOINT
# ==============================================================================
@app.route("/api/get/<share_id>", methods=["GET"])
def get_portrait(share_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,16}", share_id):
        return jsonify({"error": "Invalid portrait ID."}), 404

    col = get_portraits_collection()
    doc = col.find_one({"shareId": share_id}, {"_id": 0, "createdAt": 0})
    if not doc:
        return jsonify({"error": "Portrait not found or expired."}), 404

    return jsonify(doc), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
