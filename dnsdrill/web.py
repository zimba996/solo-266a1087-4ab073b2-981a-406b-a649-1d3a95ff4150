"""Flask 应用：页面 + JSON API。

启动：
    python -m dnsdrill.web                 # 开发服务器，:8000
    gunicorn -w 1 -k gthread --threads 8 -b 0.0.0.0:8000 dnsdrill.web:create_app()

会话保存在进程内存中（演练用途）；Docker Compose 使用单 worker。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from flask import Flask, jsonify, render_template, request

from . import engine
from .presets import PRESETS

BASE_DIR = Path(__file__).resolve().parent


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config["JSON_AS_ASCII"] = False

    sessions: dict[str, dict] = {}
    store_lock = threading.Lock()

    def get_session(sid: str) -> dict | None:
        with store_lock:
            return sessions.get(sid)

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "service": "dns-repair-drill", "version": "1.0.0"})

    @app.get("/api/presets")
    def list_presets():
        return jsonify({
            key: {k: v for k, v in preset.items() if k in ("title", "story")}
            for key, preset in PRESETS.items()
        })

    @app.get("/api/presets/<name>")
    def get_preset(name: str):
        preset = PRESETS.get(name)
        if preset is None:
            return jsonify(engine.DrillError(f"未知样例：{name}", field="preset").to_dict()), 404
        return jsonify(preset)

    @app.post("/api/sessions")
    def create_session_route():
        config = request.get_json(silent=True)
        try:
            state = engine.create_session(config)
        except engine.DrillError as exc:
            return jsonify(exc.to_dict()), 400
        with store_lock:
            sessions[state["session_id"]] = state
        return jsonify(state), 201

    @app.get("/api/sessions/<sid>")
    def get_session_route(sid: str):
        state = get_session(sid)
        if state is None:
            return jsonify({"error": "演练会话不存在或已随进程重启丢失", "code": "not_found"}), 404
        return jsonify(state)

    @app.post("/api/sessions/<sid>/publish")
    def publish_route(sid: str):
        state = get_session(sid)
        if state is None:
            return jsonify({"error": "演练会话不存在或已随进程重启丢失", "code": "not_found"}), 404
        body = request.get_json(silent=True) or {}
        try:
            with store_lock:
                engine.apply_publish(
                    state,
                    body.get("serial"),
                    body.get("misses") or [],
                )
        except engine.DrillError as exc:
            return jsonify(exc.to_dict()), 400
        return jsonify(state)

    @app.post("/api/sessions/<sid>/repull")
    def repull_route(sid: str):
        state = get_session(sid)
        if state is None:
            return jsonify({"error": "演练会话不存在或已随进程重启丢失", "code": "not_found"}), 404
        body = request.get_json(silent=True) or {}
        try:
            with store_lock:
                engine.apply_repull(state, body.get("slave_id"))
        except engine.DrillError as exc:
            return jsonify(exc.to_dict()), 400
        return jsonify(state)

    @app.errorhandler(404)
    def not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "接口不存在", "code": "not_found"}), 404
        return render_template("index.html"), 404

    @app.errorhandler(405)
    def method_not_allowed(_err):
        return jsonify({"error": "请求方法不允许", "code": "method_not_allowed"}), 405

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
