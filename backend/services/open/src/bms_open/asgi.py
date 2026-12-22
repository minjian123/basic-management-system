"""ASGI 入口：模块级应用实例（`hypercorn bms_open.asgi:app`）。"""

from bms_open.main import ApplicationFactory

app = ApplicationFactory().create(None)
