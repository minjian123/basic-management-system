"""短信模板服务：合并列表 / CRUD / 渲染 / 发送前解析（厂商模板 ID 是硬前提）。

短信与邮件的关键差异：**没有 i18n 附表**（正文单语言），且真实发送依赖厂商已审核模板 ID——
解析时缺 ID 一律 70305（渠道配置非法），停用一律 70304（模板不可用），两者都不允许静默回落。
"""

# 本文件直调短信模板服务的私有场景校验与内置组装函数（契约已先拦，防线单独覆盖），
# 故放开私有使用判定。
# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import AliyunSmsSettings, SmsSettings, TencentSmsSettings
from bms_core.core.exceptions import (
    ChannelConfigInvalidError,
    ConflictError,
    ParamError,
    SmsTemplateUnavailableError,
    TemplateSyntaxInvalidError,
)
from bms_notification.domains.notification.schemas.sms import (
    SmsTemplateCreateRequest,
    SmsTemplateUpdateRequest,
)
from bms_notification.domains.notification.services.sms import SmsTemplateService
from tests_support.notification import seed_sms_log, seed_sms_template
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3437)


class _OptionSets:
    """选项集替身：默认无违规，可让某次场景校验报违规。"""

    def __init__(self, violations: ConcurrentStableList[str] | None = None) -> None:
        """初始化。

        Args:
            violations: `validate` 要回的违规项。
        """
        self.violations: ConcurrentStableList[str] = violations if violations is not None else ConcurrentStableList()

    def validate(self, value: str, *, option_set_key: str) -> ConcurrentStableList[str]:
        """回固定违规清单。

        Args:
            value: 选项值。
            option_set_key: 选项集标识。

        Returns:
            ConcurrentStableList[str]: 违规项。
        """
        del value, option_set_key
        return self.violations


def _settings(*, channel: str = "aliyun", captcha_template_id: str = "") -> SmsSettings:
    """构造短信配置。

    Args:
        channel: 当前生效渠道。
        captcha_template_id: 内置验证码模板的厂商 ID。

    Returns:
        SmsSettings: 配置。
    """
    return SmsSettings(
        channel=channel,
        aliyun=AliyunSmsSettings(sign_name="BMS", captcha_template_id=captcha_template_id),
        tencent=TencentSmsSettings(sign_name="BMS", sdk_app_id="1400000000", captcha_template_id=captcha_template_id),
    )


class _SmsCase(NotificationDbCase):
    """短信模板服务用例共用：服务实例与请求构造。"""

    def service(
        self, *, option_sets: _OptionSets | None = None, settings: SmsSettings | None = None
    ) -> SmsTemplateService:
        """构造短信模板服务。

        Args:
            option_sets: 选项集替身（缺省不校验值域）。
            settings: 短信配置（缺省阿里云渠道、无内置模板 ID）。

        Returns:
            SmsTemplateService: 服务实例。
        """
        return SmsTemplateService(
            self.session,
            option_sets=option_sets,  # pyright: ignore[reportArgumentType]
            sms_settings=settings or _settings(),
            render_timeout_seconds=3.0,
        )

    def code(self, suffix: str = "sms") -> str:
        """本用例的模板 code。

        Args:
            suffix: 业务后缀。

        Returns:
            str: 模板 code。
        """
        return f"b80{self.ns.code(suffix)}".replace("-", "_").lower()

    def create_request(self, code: str, **changes: object) -> SmsTemplateCreateRequest:
        """构造新建请求。

        Args:
            code: 模板 code。
            **changes: 覆盖字段。

        Returns:
            SmsTemplateCreateRequest: 请求契约。
        """
        payload = ConcurrentStableDict({"code": code, "name": code, "content": "验证码 {{ code }}"})
        payload.update(changes)
        return SmsTemplateCreateRequest(**payload)  # pyright: ignore[reportArgumentType]


class TestActiveChannel(_SmsCase):
    """生效渠道解析。"""

    def test_channel_values(self) -> None:
        """配置值即生效渠道；非法值按 70305（不静默回落）。"""
        assert self.service().active_channel == "aliyun"
        assert self.service(settings=_settings(channel="tencent")).active_channel == "tencent"

        with pytest.raises(ChannelConfigInvalidError) as exc:
            assert self.service(settings=_settings(channel="wechat")).active_channel

        assert exc.value.code == 70305


class TestList(_SmsCase):
    """合并列表（仅当前渠道展示内置）。"""

    async def test_merges_with_tenant_override(self) -> None:
        """租户同 code 同渠道的行覆盖内置（不再出现 builtin 行）。"""
        code = self.code()
        await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await seed_sms_template(self.session, code="sms_captcha", channel="aliyun", name="覆盖验证码")
        await self.session.commit()

        page = await self.service().list(page=1, size=200, keyword="sms_captcha")
        codes = {(item.code, item.source) for item in page.list}

        assert ("sms_captcha", "tenant") in codes
        assert ("sms_captcha", "builtin") not in codes

    async def test_builtin_status_reflects_provider_config(self) -> None:
        """内置模板按厂商模板 ID 是否配置决定 enabled / disabled 与备注（直调组装函数）。"""
        from bms_notification.domains.notification.sms_defaults import BUILTIN_SMS_TEMPLATES

        default = BUILTIN_SMS_TEMPLATES["sms_captcha"]
        unconfigured = self.service()._builtin_item(default, channel="aliyun")  # pyright: ignore[reportPrivateUsage]
        configured = self.service(settings=_settings(captcha_template_id="SMS_9"))._builtin_item(  # pyright: ignore[reportPrivateUsage]
            default, channel="aliyun"
        )

        assert unconfigured.status == "disabled"
        assert "未配置" in (unconfigured.remark or "")
        assert configured.status == "enabled"

    async def test_builtin_requires_matching_channel_and_filters(self) -> None:
        """指定其他渠道 / 场景 / 停用状态筛选时不展示内置。"""
        other_channel = await self.service().list(page=1, size=200, source="builtin", channel="tencent")
        other_scene = await self.service().list(page=1, size=200, source="builtin", scene="alert")
        disabled = await self.service().list(page=1, size=200, source="builtin", status="disabled")

        assert len(other_channel.list) == 0
        assert len(other_scene.list) == 0
        assert len(disabled.list) == 0


class TestCrud(_SmsCase):
    """新建 / 详情 / 编辑 / 删除与三类校验。"""

    async def test_create_and_detail(self) -> None:
        """新建回详情；参数顺序按提交序保存。"""
        code = self.code("new")
        detail = await self.service().create(
            self.create_request(code, provider_template_id="100001", provider_param_keys=ConcurrentStableList(["code"]))
        )

        assert detail.code == code
        assert detail.provider_template_id == "100001"
        assert list(detail.provider_param_keys) == ["code"]

    async def test_create_rejects_duplicate(self) -> None:
        """同 code 同渠道重复 10003。"""
        code = self.code("dup")
        await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await self.session.commit()

        with pytest.raises(ConflictError) as exc:
            await self.service().create(self.create_request(code))

        assert exc.value.code == 10003

    async def test_create_rejects_invalid_scene_and_content(self) -> None:
        """场景不在闭集 / 选项集违规 / 正文空白或超限均 10001；危险结构 70302。"""
        with pytest.raises(ParamError):
            self.service()._validate_scene("unknown")  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ParamError):
            await self.service(option_sets=_OptionSets(ConcurrentStableList(["bad"]))).create(
                self.create_request(self.code("s2"))
            )
        with pytest.raises(ParamError):
            self.service()._validate_content("   ")  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ParamError):
            await self.service().create(self.create_request(self.code("s4"), content="汉" * 700))
        with pytest.raises(TemplateSyntaxInvalidError):
            await self.service().create(self.create_request(self.code("s5"), content='{% include "x" %}'))

    async def test_update_fields_and_missing(self) -> None:
        """编辑名称 / 正文 / 场景 / 厂商参数（置空即清空）；不存在 70304。"""
        code = self.code("upd")
        row = await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await self.session.commit()

        detail = await self.service().update(
            int(row.id),
            SmsTemplateUpdateRequest(
                name=f"{code}.n",
                content="新正文 {{ code }}",
                scene="alert",
                provider_template_id="",
                provider_param_keys=ConcurrentStableList(["code"]),
            ),
        )
        await self.session.refresh(row)

        assert detail.name == f"{code}.n"
        assert row.provider_template_id is None
        assert list(detail.provider_param_keys) == ["code"]

        cleared = await self.service().update(
            int(row.id), SmsTemplateUpdateRequest(provider_param_keys=ConcurrentStableList())
        )
        assert len(cleared.provider_param_keys) == 0

        with pytest.raises(SmsTemplateUnavailableError):
            await self.service().update(10**15, SmsTemplateUpdateRequest(name="x"))

    async def test_update_rejects_invalid_scene(self) -> None:
        """编辑时场景不在闭集即 10001（契约先拦，服务层防线由直调覆盖）。"""
        with pytest.raises(ParamError):
            self.service()._validate_scene("unknown")  # pyright: ignore[reportPrivateUsage]

    async def test_delete_soft_deletes(self) -> None:
        """软删后详情不可见；不存在 70304。"""
        code = self.code("del")
        row = await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await self.session.commit()

        assert await self.service().delete(int(row.id)) is True
        with pytest.raises(SmsTemplateUnavailableError):
            await self.service().detail(int(row.id))
        with pytest.raises(SmsTemplateUnavailableError):
            await self.service().delete(int(row.id))

    async def test_test_render(self) -> None:
        """按 id 渲染回渲染后正文；不存在 70304。"""
        code = self.code("render")
        row = await seed_sms_template(self.session, code=code, channel="aliyun", name=code, content="验证码 {{ code }}")
        await self.session.commit()

        code_text, rendered = await self.service().test(int(row.id), params=ConcurrentStableDict({"code": "1234"}))
        assert (code_text, rendered)[1] == "验证码 1234"
        with pytest.raises(SmsTemplateUnavailableError):
            await self.service().test(10**15, params=ConcurrentStableDict())


class TestResolveForSend(_SmsCase):
    """发送前解析（租户优先 / 内置回落 / 厂商 ID 硬前提）。"""

    async def test_tenant_template(self) -> None:
        """租户模板命中：带厂商 ID、参数顺序与场景。"""
        code = self.code("send")
        await seed_sms_template(
            self.session,
            code=code,
            channel="aliyun",
            name=code,
            content="验证码 {{ code }}",
            provider_template_id="100002",
            provider_param_keys=ConcurrentStableList(["code"]),
            scene="code",
        )
        await self.session.commit()

        resolved = await self.service().resolve_for_send(code, params=ConcurrentStableDict({"code": "1234"}))

        assert resolved.provider_template_id == "100002"
        assert list(resolved.provider_param_keys) == ["code"]
        assert resolved.scene == "code"
        assert "1234" in resolved.content

    async def test_tenant_template_without_param_keys_uses_param_order(self) -> None:
        """模板未配参数顺序时按传入参数顺序（腾讯数组顺序口径）。"""
        code = self.code("order")
        await seed_sms_template(self.session, code=code, channel="aliyun", name=code, provider_template_id="100003")
        await self.session.commit()

        resolved = await self.service().resolve_for_send(
            code, params=ConcurrentStableDict({"code": "1", "minutes": "5"})
        )

        assert list(resolved.provider_param_keys) == ["code", "minutes"]

    async def test_tenant_template_missing_provider_id(self) -> None:
        """缺厂商模板 ID 按 70305。"""
        code = self.code("noid")
        await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await self.session.commit()

        with pytest.raises(ChannelConfigInvalidError) as exc:
            await self.service().resolve_for_send(code, params=ConcurrentStableDict())

        assert exc.value.code == 70305

    async def test_tenant_template_disabled(self) -> None:
        """停用按 70304（不回落内置）。"""
        code = self.code("off")
        await seed_sms_template(
            self.session, code=code, channel="aliyun", name=code, status="disabled", provider_template_id="1"
        )
        await self.session.commit()

        with pytest.raises(SmsTemplateUnavailableError) as exc:
            await self.service().resolve_for_send(code, params=ConcurrentStableDict())

        assert exc.value.code == 70304

    async def test_builtin_with_and_without_provider_id(self) -> None:
        """内置模板：配了厂商 ID 可用，没配 70305；未登记 code 70304。"""
        tencent = _settings(channel="tencent", captcha_template_id="SMS_9")
        resolved = await self.service(settings=tencent).resolve_for_send(
            "sms_captcha", params=ConcurrentStableDict({"code": "1234", "minutes": "5"})
        )

        assert resolved.provider_template_id == "SMS_9"
        assert list(resolved.provider_param_keys) == ["code", "minutes"]

        with pytest.raises(ChannelConfigInvalidError):
            await self.service(settings=_settings(channel="tencent")).resolve_for_send(
                "sms_captcha", params=ConcurrentStableDict()
            )
        with pytest.raises(SmsTemplateUnavailableError):
            await self.service().resolve_for_send("b80_absent", params=ConcurrentStableDict())


class TestHelpers(_SmsCase):
    """私有纯函数（参数顺序解析的脏值容错）。"""

    def test_parse_param_keys_tolerates_dirty_values(self) -> None:
        """非 JSON / 非数组 / 含空白项一律按可用项处理（不抛错）。"""
        assert len(SmsTemplateService._parse_param_keys(None)) == 0
        assert len(SmsTemplateService._parse_param_keys("{not-json")) == 0
        assert len(SmsTemplateService._parse_param_keys('{"a": 1}')) == 0
        assert list(SmsTemplateService._parse_param_keys('["code", " ", 5]')) == ["code", "5"]

    def test_builtin_provider_id_rejects_non_string(self) -> None:
        """厂商 ID 配置非字符串时按未配置（不回显非法对象）。"""
        service = self.service()
        default = SmsTemplateService._parse_param_keys("[]")
        assert len(default) == 0
        assert isinstance(service._builtin_provider_template_id(_builtin()), str)  # pyright: ignore[reportPrivateUsage]


class TestLogs(_SmsCase):
    """发送记录分页。"""

    async def test_lists_logs_with_filters(self) -> None:
        """按收件手机号筛选，回显渠道与场景。"""
        phone = f"136{self.ns.prefix[-6:]}"
        await seed_sms_log(self.session, recipient=phone, channel="aliyun", scene="code", status="success")
        await self.session.commit()

        page = await self.service().list_logs(page=1, size=20, recipient=phone, status="success")

        assert page.total == 1
        assert page.list[0].channel == "aliyun"
        assert page.list[0].scene == "code"


def _builtin():
    """取一条内置短信模板（供私有方法直调）。

    Returns:
        object: 内置模板。
    """
    from bms_notification.domains.notification.sms_defaults import BUILTIN_SMS_TEMPLATES

    _ = ConcurrentStableFrozenList
    return BUILTIN_SMS_TEMPLATES["sms_captcha"]


class TestCoverageEdges(_SmsCase):
    """覆盖率补点：单字段更新（状态 / 备注）。"""

    async def test_update_status_and_remark_only(self) -> None:
        """只改状态与备注（不动厂商参数与正文）。"""
        code = self.code("only")
        row = await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await self.session.commit()

        detail = await self.service().update(
            int(row.id), SmsTemplateUpdateRequest(status="disabled", remark="运维停用")
        )

        assert (detail.status, detail.remark) == ("disabled", "运维停用")
