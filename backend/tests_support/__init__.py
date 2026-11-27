"""跨服务测试共用支持包（pytest `pythonpath = ["."]` 可导入；不随生产代码分发）。

导入即接线：把库地址 / 身份 / 参数实现注册给测试基座根系（`bms_core.testing.case`）。
为什么放在包入口而不是只在 `pytest_configure`：用例文件 `from tests_support.xxx import ...` 必然
先导入本包，接线时机与「谁先加载」解耦；注册函数幂等，`pytest_configure` 里再调一次也无副作用。
"""

from tests_support.case_providers import install_case_providers

install_case_providers()
