"""uvicorn 入口：python -m uvicorn services.control.app:app --host 127.0.0.1 --port 8765"""
from __future__ import annotations

from libs.config import load_config
from services.control.main import attach_log_handler, create_app
from services.supervisor import Supervisor

attach_log_handler()
_cfg = load_config("configs/default.yaml")
_sup = Supervisor("configs/default.yaml")
_sup.start()
app = create_app(_cfg, _sup)
