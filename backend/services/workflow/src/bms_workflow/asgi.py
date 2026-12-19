"""ASGI 入口：模块级应用实例（`hypercorn bms_workflow.asgi:app`）。"""

from bms_workflow.main import ApplicationFactory

app = ApplicationFactory().create(None)
