"""错误码文案种子一致性护栏（Kiwi 3534）：ErrorCode ↔ ERROR_MESSAGES 一一对应。

口径：每个业务错误码（五位数，排除 1~9 段位哨兵）必须有且仅有一条中文 + 英文文案；
中文非空、英文非空；不允许出现未登记的错误码。
"""

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.i18n.error_seed import ERROR_MESSAGES
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3534)


class TestErrorSeedCoverage(UnitCase):
    """错误码与中英双语文案的一致性。"""

    def test_every_business_code_has_bilingual_message(self) -> None:
        """业务码集合与文案 key 集合完全一致，且每条中英文都非空。"""
        business_codes = ConcurrentStableList(code.value for code in ErrorCode if code.value >= 10000)
        messages: ConcurrentStableDict[int, tuple[str, str]] = ConcurrentStableDict()
        duplicates: ConcurrentStableList[int] = ConcurrentStableList()
        for code, zh, en in ERROR_MESSAGES:
            if messages.get(code) is not None:
                duplicates.add(code)
            messages.set(code, (zh, en))

        assert not duplicates, f"错误码文案重复：{list(duplicates)}"
        assert set(business_codes) == set(messages), (
            f"缺文案：{sorted(set(business_codes) - set(messages))}；"
            f"多文案：{sorted(set(messages) - set(business_codes))}"
        )
        for code, (zh, en) in messages.items():
            assert zh.strip(), f"错误码 {code} 中文文案为空"
            assert en.strip(), f"错误码 {code} 英文文案为空"
            assert zh != en, f"错误码 {code} 中英文案相同（应为双语）"
