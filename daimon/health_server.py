"""轻量级健康检查 HTTP 服务器"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from loguru import logger


class HealthCheckHandler(BaseHTTPRequestHandler):
    """健康检查请求处理器"""

    def do_GET(self) -> None:
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"OK")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args) -> None:
        """禁用默认日志输出"""
        pass


class HealthServer:
    """健康检查服务器"""

    def __init__(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        self.host = host
        self.port = port
        self._server: HTTPServer | None = None
        self._thread: Thread | None = None

    def start(self) -> None:
        """启动健康检查服务器"""
        self._server = HTTPServer((self.host, self.port), HealthCheckHandler)
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        logger.info(f"Health check server started on {self.host}:{self.port}")

    def stop(self) -> None:
        """停止健康检查服务器"""
        if self._server:
            self._server.shutdown()
            logger.info("Health check server stopped")
