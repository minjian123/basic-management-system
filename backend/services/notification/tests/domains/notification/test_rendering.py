"""模板沙箱渲染：结构拦截、参数归一、严格渲染、输出上限与超时。

渲染器是邮件 / 短信共用的唯一入口：保存期用宽松未定义做冒烟、发送期用严格未定义——
一条模板里能写什么、参数能传什么、输出能有多长，全在这里定死，错了就是注入面或发送期事故。
"""

from __future__ import annotations

import concurrent.futures
import dataclasses

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import TemplateRenderError, TemplateSyntaxInvalidError
from bms_notification.domains.notification import rendering
from bms_notification.domains.notification.rendering import (
    MAX_PARAMS,
    RenderedTemplate,
    render_template,
    validate_template,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3410)

_MAX = 60000


def _params(**values: object) -> ConcurrentStableDict[str, object]:
    """构造渲染参数（标量值）。

    Args:
        **values: 参数键值。

    Returns:
        ConcurrentStableDict[str, object]: 参数字典。
    """
    return ConcurrentStableDict(values)


class TestStructure(ServiceUnitCase):
    """保存期结构校验（语法 + 危险结构 + 长度）。"""

    def test_plain_template_passes(self) -> None:
        """普通模板（变量 + 白名单过滤器）通过校验。"""
        validate_template("您好 {{ name }}（{{ code | upper }}）", max_bytes=_MAX)

    def test_syntax_error_rejected(self) -> None:
        """语法错误按 70302 拒绝，消息带行号。"""
        with pytest.raises(TemplateSyntaxInvalidError) as exc:
            validate_template("{% if %}x{% endif %}", max_bytes=_MAX)

        assert "第 1 行" in str(exc.value)

    def test_forbidden_structures_rejected(self) -> None:
        """文件 / 宏 / 代码块类结构一律拒绝（无 loader，不允许跨模板引用）。"""
        sources = (
            '{% include "other.html" %}',
            '{% extends "base.html" %}',
            "{% import 'm.html' as m %}",
            "{% from 'm.html' import x %}",
            "{% macro block() %}{% endmacro %}",
            "{% call block() %}{% endcall %}",
            "{% filter upper %}x{% endfilter %}",
        )
        for source in sources:
            with pytest.raises(TemplateSyntaxInvalidError):
                validate_template(source, max_bytes=_MAX)

    def test_too_many_set_statements_rejected(self) -> None:
        """单模板 `set` 语句超过 20 条即拒绝（防滥用）。"""
        source = "".join(f"{{% set v{index} = 1 %}}" for index in range(21))

        with pytest.raises(TemplateSyntaxInvalidError) as exc:
            validate_template(source, max_bytes=_MAX)

        assert "set 语句过多" in str(exc.value)

    def test_underscore_attribute_rejected(self) -> None:
        """下划线属性 / 键一律拒绝（沙箱逃逸的第一道口）。"""
        with pytest.raises(TemplateSyntaxInvalidError):
            validate_template("{{ row._private }}", max_bytes=_MAX)
        with pytest.raises(TemplateSyntaxInvalidError):
            validate_template("{{ row['_private'] }}", max_bytes=_MAX)

    def test_source_over_limit_rejected(self) -> None:
        """正文超过字节上限直接拒绝（不进解析）。"""
        with pytest.raises(TemplateSyntaxInvalidError) as exc:
            validate_template("x" * 20, max_bytes=10)

        assert "超过 10 字节" in str(exc.value)

    def test_sample_params_render_strictly(self) -> None:
        """提供样例参数时保存前严格渲染：缺参即失败（70303）。"""
        validate_template("{{ title }}", max_bytes=_MAX, sample_params=_params(title="待办"))

        with pytest.raises(TemplateRenderError):
            validate_template("{{ title }}", max_bytes=_MAX, sample_params=_params(other="x"))

    def test_without_sample_params_allows_undefined(self) -> None:
        """不提供样例参数时宽松渲染（空值占位，不因缺参拒绝保存）。"""
        validate_template("{{ title }} / {{ content }}", max_bytes=_MAX)


class TestParams(ServiceUnitCase):
    """参数归一（扁平 / 键合法 / 值只允许标量）。"""

    def test_none_params_become_empty(self) -> None:
        """None 与空字典等价（渲染期按无参处理）。"""
        assert dict(rendering._normalize_params(None)) == {}  # pyright: ignore[reportPrivateUsage]
        empty: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        assert dict(rendering._normalize_params(empty)) == {}  # pyright: ignore[reportPrivateUsage]

    def test_too_many_params_rejected(self) -> None:
        """参数超过 50 个即拒绝。"""
        params: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {f"k{index}": "v" for index in range(MAX_PARAMS + 1)}
        )

        with pytest.raises(TemplateRenderError) as exc:
            rendering._normalize_params(params)  # pyright: ignore[reportPrivateUsage]

        assert "超过" in str(exc.value)

    def test_invalid_key_rejected(self) -> None:
        """键须为标识符形态（禁止点号 / 中文 / 空白）。"""
        with pytest.raises(TemplateRenderError) as exc:
            rendering._normalize_params(ConcurrentStableDict({"bad-key": "v"}))  # pyright: ignore[reportPrivateUsage]

        assert "参数名非法" in str(exc.value)

    def test_non_scalar_value_rejected(self) -> None:
        """值只允许标量：字典 / 列表一律拒绝（避免模板里遍历他人数据）。"""
        with pytest.raises(TemplateRenderError) as exc:
            rendering._normalize_params(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict({"row": {"a": 1}})
            )

        assert "只允许标量" in str(exc.value)


class TestSendRender(ServiceUnitCase):
    """发送期严格渲染。"""

    async def test_renders_scalars_and_escapes(self) -> None:
        """标量插值可用，HTML 自动转义（`<` 变实体）。"""
        content = await render_template(
            "<p>{{ title }}</p>", _params(title="<b>x</b>"), max_bytes=_MAX, timeout_seconds=5
        )

        assert "&lt;b&gt;" in content

    async def test_missing_param_fails(self) -> None:
        """严格未定义：缺参即 70303。"""
        with pytest.raises(TemplateRenderError):
            await render_template("{{ title }}", _params(), max_bytes=_MAX, timeout_seconds=5)

    async def test_output_over_limit_fails(self) -> None:
        """流式输出累加超过上限立即失败（不做静默截断）。"""
        with pytest.raises(TemplateRenderError) as exc:
            await render_template("{{ text }}", _params(text="x" * 32), max_bytes=16, timeout_seconds=5)

        assert "超过" in str(exc.value)

    async def test_timeout_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """渲染超过超时即失败（线程结果丢弃，不阻塞事件循环）。"""

        class _PendingExecutor:
            """永不完成的执行器：把超时分支变成确定行为。"""

            def submit(self, *args: object, **kwargs: object) -> concurrent.futures.Future[str]:
                """回一个永远 pending 的 future。

                Args:
                    *args: 忽略。
                    **kwargs: 忽略。

                Returns:
                    concurrent.futures.Future[str]: 未完成的 future。
                """
                del args, kwargs
                return concurrent.futures.Future()

        monkeypatch.setattr(rendering, "_EXECUTOR", _PendingExecutor())

        with pytest.raises(TemplateRenderError) as exc:
            await render_template("{{ title }}", _params(title="x"), max_bytes=_MAX, timeout_seconds=0.05)

        assert "超时" in str(exc.value)

    async def test_structure_rechecked_before_render(self) -> None:
        """发送期再校验一次结构（模板可能在保存后被绕过写入）。"""
        with pytest.raises(TemplateSyntaxInvalidError):
            await render_template("{{ row._private }}", _params(), max_bytes=_MAX, timeout_seconds=5)


class TestSyncEdges(ServiceUnitCase):
    """同步渲染的异常分类（沙箱拒绝 / 编译断言）。"""

    def test_sandbox_denied_attribute(self) -> None:
        """沙箱拒绝未白名单属性（即便绕过结构校验也拿不到类对象）。"""
        with pytest.raises(TemplateRenderError) as exc:
            rendering._render_sync(  # pyright: ignore[reportPrivateUsage]
                "{{ ''.__class__ }}", ConcurrentStableDict(), max_bytes=_MAX, strict=True
            )

        assert "沙箱拒绝" in str(exc.value)

    def test_template_compile_error_wrapped(self) -> None:
        """编译期模板错误（重复 block）包装为 70303，不冒泡成 500。"""
        source = "{% block a %}x{% endblock %}{% block a %}y{% endblock %}"

        with pytest.raises(TemplateRenderError) as exc:
            rendering._render_sync(  # pyright: ignore[reportPrivateUsage]
                source, ConcurrentStableDict(), max_bytes=_MAX, strict=True
            )

        assert "渲染失败" in str(exc.value)


class TestRenderedValue(ServiceUnitCase):
    """渲染结果值对象。"""

    def test_defaults_and_frozen(self) -> None:
        """`truncated` 缺省 False 且结果不可变（超限直接失败，不做截断）。"""
        result = RenderedTemplate(content="x")

        assert result.truncated is False
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.content = "y"  # pyright: ignore[reportAttributeAccessIssue]


class TestDynamicKey(ServiceUnitCase):
    """动态键取值（`Getitem` 的参数不是常量时不触发下划线拦截）。"""

    def test_dynamic_key_passes_structure(self) -> None:
        """`row[key]` 允许（键名运行期才知道，拦截只针对字面量下划线键）。"""
        rendering._check_structure("{{ row[key] }}")  # pyright: ignore[reportPrivateUsage]
        rendering._check_structure("{{ row[0] }}")  # pyright: ignore[reportPrivateUsage]
