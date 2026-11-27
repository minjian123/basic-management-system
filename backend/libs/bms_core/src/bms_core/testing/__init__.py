"""测试公共基座：基类体系 + 断言 / 日志 / 输出 + 事务 / 建表。

入口（《测试规范》14.4）：

- 基类体系：`Case`（根系）→ `UnitCase` / `DbCase` / `ApiCase` / `FlowCase`（能力层）
  → 服务中间层（产品仓 `tests_support` 继承）→ 具体用例；资源由基类持有，夹具只递 pytest 内建工具；
- 接线：`CaseProviders` / `register_case_providers` / `drive_case`；
- 断言：`assert_error` / `assert_no_error`；日志：`log_events` / `assert_logged`；
- 输出：`stdout_text` / `stderr_text` / `assert_output` / `CliResult` / `run_cli` / `assert_exit`；
- 事务：`write_session` / `rollback_session`（均为普通会话，不含门语义）；
- 夹具：经 `pytest -p bms_core.testing.plugin` 全局注册。

产品仓（mdm / biz）可直接 `from bms_core.testing import ...` 复用，不再复制第二套。
"""

from bms_core.testing.assertions import assert_error, assert_no_error
from bms_core.testing.case import (
    ApiCase,
    Case,
    CaseProviders,
    DbCase,
    FlowCase,
    UnitCase,
    drive_case,
    get_case_providers,
    register_case_providers,
    reset_case_providers,
)
from bms_core.testing.logs import assert_logged, log_events
from bms_core.testing.output import (
    CliResult,
    assert_exit,
    assert_output,
    run_cli,
    stderr_text,
    stdout_text,
)
from bms_core.testing.transaction import rollback_session, write_session

__all__ = (
    "ApiCase",
    "Case",
    "CaseProviders",
    "CliResult",
    "DbCase",
    "FlowCase",
    "UnitCase",
    "assert_error",
    "assert_exit",
    "assert_logged",
    "assert_no_error",
    "assert_output",
    "drive_case",
    "get_case_providers",
    "log_events",
    "register_case_providers",
    "reset_case_providers",
    "rollback_session",
    "run_cli",
    "stderr_text",
    "stdout_text",
    "write_session",
)
