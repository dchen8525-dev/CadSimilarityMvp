#!/usr/bin/env python3
"""Local web server for the CAD similarity MVP."""

import os
import sys
import tempfile
import threading
import time
import json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn

# ── 路径 & 导入 ──────────────────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent if "__file__" in dir() else Path(os.getcwd())
sys.path.insert(0, str(SCRIPT_DIR))

from cad_similarity_mvp import (
    build_index,
    extract_engineering_features,
    make_record,
    query_index,
)
from cad_similarity_mvp import PartRecord

# ── 全局状态 ──────────────────────────────────────────────
freecad_lock = threading.Lock()
current_index_path: str | None = None
current_index_count: int = 0
index_busy: bool = False
INDEX_HTML = SCRIPT_DIR / "index.html"


# ── 工具函数 ──────────────────────────────────────────────
def _json_response(handler, data, status=200):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()
    handler.wfile.write(body)


def _html_response(handler, content_bytes):
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(content_bytes)))
    handler.end_headers()
    handler.wfile.write(content_bytes)


def _parse_multipart(handler):
    """解析 multipart/form-data，返回 (fields: dict, file_data: bytes|None, filename: str|None)"""
    content_type = handler.headers.get("Content-Type", "")
    if "multipart/form-data" not in content_type:
        return {}, None, None

    # 提取 boundary
    parts = content_type.split("boundary=")
    if len(parts) < 2:
        return {}, None, None
    boundary = parts[1].strip().encode("utf-8")

    content_length = int(handler.headers.get("Content-Length", 0))
    body = handler.rfile.read(content_length)

    fields = {}
    file_data = None
    filename = None

    segments = body.split(b"--" + boundary)
    for seg in segments:
        if not seg or seg == b"--\r\n" or seg == b"--":
            continue
        seg = seg.lstrip(b"\r\n")
        if b"\r\n\r\n" not in seg:
            continue
        header_bytes, content = seg.split(b"\r\n\r\n", 1)
        content = content.rstrip(b"\r\n")

        header_str = header_bytes.decode("utf-8", errors="replace")

        # 提取 name 和 filename
        name = None
        fname = None
        for line in header_str.split("\r\n"):
            line_lower = line.lower()
            if "content-disposition:" in line_lower:
                for part in line.split(";"):
                    part = part.strip()
                    if part.startswith("name="):
                        name = part[5:].strip('"')
                    elif part.startswith("filename="):
                        fname = part[9:].strip('"')

        if fname:
            file_data = content
            filename = fname
        elif name:
            fields[name] = content.decode("utf-8", errors="replace")

    return fields, file_data, filename


# ── 请求处理 ──────────────────────────────────────────────
class CADHandler(BaseHTTPRequestHandler):
    # 静默日志，减少输出噪音
    def log_message(self, fmt, *args):
        pass

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]
        try:
            if path == "/":
                self._serve_index()
            elif path == "/api/status":
                self._handle_status()
            elif path == "/api/index/list":
                self._handle_index_list()
            else:
                self.send_error(404)
        except Exception as e:
            _json_response(self, {"error": str(e)}, 500)

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            if path == "/api/index":
                self._handle_build_index()
            elif path == "/api/query":
                self._handle_query()
            elif path == "/api/inspect":
                self._handle_inspect()
            elif path == "/api/index/load":
                self._handle_load_index()
            else:
                self.send_error(404)
        except Exception as e:
            _json_response(self, {"error": str(e)}, 500)

    # ── GET handlers ─────────────────────────────────────
    def _serve_index(self):
        if not INDEX_HTML.exists():
            _json_response(self, {"error": "index.html 不存在"}, 404)
            return
        _html_response(self, INDEX_HTML.read_bytes())

    def _handle_status(self):
        _json_response(self, {
            "status": "ok",
            "indexed_count": current_index_count,
            "index_path": current_index_path,
            "busy": index_busy,
        })

    def _handle_index_list(self):
        global current_index_path
        if not current_index_path or not Path(current_index_path).exists():
            _json_response(self, {"count": 0, "entries": []})
            return
        import json as _json
        payload = _json.loads(Path(current_index_path).read_text(encoding="utf-8"))
        entries = []
        for rec in payload.get("records", []):
            meta = rec.get("metadata", {})
            entries.append({
                "file": rec.get("file", ""),
                "volume": meta.get("volume", 0),
                "area": meta.get("area", 0),
                "counts": meta.get("counts", {}),
            })
        _json_response(self, {"count": len(entries), "entries": entries})

    # ── POST handlers ────────────────────────────────────
    def _handle_build_index(self):
        global current_index_path, current_index_count, index_busy

        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        root = body.get("root", "")
        index_path = body.get("index_path", str(SCRIPT_DIR / "cad_index.json"))

        if not root or not Path(root).is_dir():
            _json_response(self, {"error": f"目录不存在: {root}"}, 400)
            return

        index_busy = True
        t0 = time.time()
        try:
            with freecad_lock:
                build_index(Path(root), Path(index_path))
            elapsed = round(time.time() - t0, 2)
            # 读取结果计数
            import json as _json
            payload = _json.loads(Path(index_path).read_text(encoding="utf-8"))
            count = payload.get("count", 0)
            failed = payload.get("failed", [])
            current_index_path = index_path
            current_index_count = count
            _json_response(self, {
                "success": True,
                "count": count,
                "failed": failed,
                "elapsed_sec": elapsed,
            })
        except Exception as e:
            _json_response(self, {"error": str(e)}, 500)
        finally:
            index_busy = False

    def _handle_query(self):
        global current_index_path
        fields, file_data, filename = _parse_multipart(self)

        if not file_data or not filename:
            _json_response(self, {"error": "请上传 STEP 文件"}, 400)
            return

        topk = int(fields.get("topk", 10))
        index_path = fields.get("index_path") or current_index_path

        if not index_path or not Path(index_path).exists():
            _json_response(self, {"error": "索引文件不存在，请先建索引"}, 400)
            return

        # 写入临时文件
        suffix = Path(filename).suffix or ".step"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        try:
            tmp.write(file_data)
            tmp.close()

            with freecad_lock:
                results = query_index(Path(tmp.name), Path(index_path), topk=topk)

            # 简化输出
            out = []
            for r in results:
                out.append({
                    "file": r["file"],
                    "score": r["score"],
                    "base_cosine": r["base_cosine"],
                    "reasons": r["reasons"],
                    "score_details": r["score_details"],
                    "candidate_metadata": r["candidate_metadata"],
                })
            _json_response(self, {"query": filename, "topk": topk, "results": out})
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    def _handle_inspect(self):
        fields, file_data, filename = _parse_multipart(self)

        if not file_data or not filename:
            _json_response(self, {"error": "请上传 STEP 文件"}, 400)
            return

        suffix = Path(filename).suffix or ".step"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        try:
            tmp.write(file_data)
            tmp.close()

            with freecad_lock:
                rec = make_record(Path(tmp.name))

            _json_response(self, asdict(rec))
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    def _handle_load_index(self):
        global current_index_path, current_index_count
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        index_path = body.get("index_path", "")

        if not index_path or not Path(index_path).exists():
            _json_response(self, {"error": f"索引文件不存在: {index_path}"}, 400)
            return

        import json as _json
        payload = _json.loads(Path(index_path).read_text(encoding="utf-8"))
        count = payload.get("count", 0)
        current_index_path = index_path
        current_index_count = count
        _json_response(self, {"success": True, "count": count})


# ── 服务器 ────────────────────────────────────────────────
class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    port = 8765
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), CADHandler)
    print(f"[Web] CAD 相似度检索服务已启动")
    print(f"[Web] 请在浏览器打开: http://127.0.0.1:{port}")
    print(f"[Web] 按 Ctrl+C 停止服务")
    sys.stdout.flush()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Web] 服务已停止")
        server.server_close()


if __name__ == "__main__":
    main()
