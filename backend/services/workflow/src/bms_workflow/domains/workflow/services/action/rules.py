"""审批动作参数校验与归一（03_03）：意见、附件与驳回去向（纯函数，无会话访问）。

口径见 03_03 详细设计 §5.1 / §5.4 / §9.3：
- 参数级错误统一 `ParamError(10001)`，`data.reason` 细分 `comment_required` / `comment_too_long` /
  `attachment_invalid` / `attachment_too_many` / `reject_mode_invalid` / `target_required` /
  `target_unexpected`；
- 不翻译、不改写、不裁剪用户意见原文（必填仅以 `strip()` 判空）；附件归一为并发集合对象列表。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.core.objects import BaseValueObject
from bms_core.core.serialization import normalize_collections
from bms_workflow.domains.workflow.schemas.record import (
    ATTACHMENT_FILE_ID_MAX_LENGTH,
    ATTACHMENT_MAX_COUNT,
    ATTACHMENT_NAME_MAX_LENGTH,
    ATTACHMENT_URL_MAX_LENGTH,
)
from bms_workflow.domains.workflow.schemas.task import (
    APPROVE_ACTION_COMMENT,
    APPROVE_ACTION_REJECT,
    COMMENT_MAX_LENGTH,
    REJECT_MODE_NODE,
    REJECT_MODE_PREVIOUS,
    REJECT_MODE_TERMINATE,
)

__all__ = [
    "ActionParameters",
    "validate_action_parameters",
    "validate_attachments",
    "validate_comment",
]

_REJECT_MODES = (REJECT_MODE_PREVIOUS, REJECT_MODE_NODE, REJECT_MODE_TERMINATE)


@dataclass(frozen=True)
class ActionParameters(BaseValueObject):
    """校验归一后的动作参数。"""

    comment: str | None
    """意见 / 评论原文（不裁剪）。"""

    reject_mode: str | None
    """驳回去向（仅 `reject` 有值：`previous` / `node` / `terminate`）。"""

    target_node_id: str | None
    """驳回到指定节点的目标节点 ID（仅 `reject_mode=node` 有值）。"""


def _param_error(reason: str, message: str, **extra: object) -> ParamError:
    """构造参数校验异常（`ParamError(10001)`，随附 JSON 内置容器数据）。

    Args:
        reason: 原因分类。
        message: 中文可读提示。
        **extra: 标识字段。

    Returns:
        ParamError: 参数错误异常（调用方 raise）。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return ParamError(message, data=normalize_collections(data))


def validate_comment(comment: str | None, *, required: bool) -> str | None:
    """校验审批意见 / 评论（长度按 Unicode 码点；必填仅判空不裁剪原文）。

    Args:
        comment: 原始意见（可空）。
        required: 是否必填非空。

    Returns:
        str | None: 原文（不改写、不裁剪）；未提供返回 None。

    Raises:
        ParamError: 缺失 / 空白（10001 `comment_required`）或超长（10001 `comment_too_long`）。
    """
    if comment is None:
        if required:
            raise _param_error("comment_required", "请填写审批意见", field="comment")
        return None
    if len(comment) > COMMENT_MAX_LENGTH:
        raise _param_error(
            "comment_too_long",
            f"审批意见超长（最多 {COMMENT_MAX_LENGTH} 字）",
            field="comment",
        )
    if required and not comment.strip():
        raise _param_error("comment_required", "请填写审批意见", field="comment")
    return comment


def validate_attachments(attachments: object) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """校验并归一审批附件对象列表（`[{file_id, name, url?, size?}]`，最多 20 个）。

    Args:
        attachments: 原始附件（`None` / 列表 / 元组 / 并发列表，元素为映射或 `ApprovalAttachment`）。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 规整后的附件对象列表。

    Raises:
        ParamError: 类型 / 结构非法（10001 `attachment_invalid`）或数量超上限（10001 `attachment_too_many`）。
    """
    if attachments is None:
        return ConcurrentStableList()
    if not isinstance(attachments, list | tuple | ConcurrentStableList):
        raise _param_error("attachment_invalid", "审批附件必须为对象数组", field="attachments")
    items = cast("list[object] | tuple[object, ...] | ConcurrentStableList[object]", attachments)
    if len(items) > ATTACHMENT_MAX_COUNT:
        raise _param_error(
            "attachment_too_many",
            f"审批附件最多 {ATTACHMENT_MAX_COUNT} 个",
            field="attachments",
        )
    normalized: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
    for item in items:
        normalized.add(_normalize_attachment(item))
    return normalized


def _normalize_attachment(item: object) -> ConcurrentStableDict[str, object]:
    """校验并归一单个附件对象。

    Args:
        item: 原始附件条目（映射或带 `model_dump` 的契约模型）。

    Returns:
        ConcurrentStableDict[str, object]: 规整后的附件对象。

    Raises:
        ParamError: 附件结构非法（10001 `attachment_invalid`）。
    """
    raw: object = item
    dump = getattr(item, "model_dump", None)
    if callable(dump):
        raw = dump()
    if not isinstance(raw, Mapping):
        raise _param_error("attachment_invalid", "审批附件条目结构非法", field="attachments")
    row = cast("Mapping[str, object]", raw)
    file_id = row.get("file_id")
    if not isinstance(file_id, str) or not file_id or len(file_id) > ATTACHMENT_FILE_ID_MAX_LENGTH:
        raise _param_error("attachment_invalid", "审批附件文件标识非法", field="attachments")
    name = row.get("name")
    if not isinstance(name, str) or not name or len(name) > ATTACHMENT_NAME_MAX_LENGTH:
        raise _param_error("attachment_invalid", "审批附件名称非法", field="attachments")
    entry: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    entry.set("file_id", file_id)
    entry.set("name", name)
    url = row.get("url")
    if url is not None:
        if not isinstance(url, str) or len(url) > ATTACHMENT_URL_MAX_LENGTH:
            raise _param_error("attachment_invalid", "审批附件预览地址非法", field="attachments")
        entry.set("url", url)
    size = row.get("size")
    if size is not None:
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise _param_error("attachment_invalid", "审批附件大小非法", field="attachments")
        entry.set("size", size)
    return entry


def validate_action_parameters(
    action: str,
    *,
    comment: str | None,
    reject_mode: str | None,
    target_node_id: str | None,
) -> ActionParameters:
    """校验并归一任务动作的通用参数（意见 / 驳回三去向 / 附件由调用方另行校验）。

    Args:
        action: 动作标识（`approve` / `reject` / `comment` / `withdraw`）。
        comment: 原始意见。
        reject_mode: 原始驳回去向。
        target_node_id: 原始驳回目标节点 ID。

    Returns:
        ActionParameters: 归一后的参数。

    Raises:
        ParamError: 参数非法（10001）。
    """
    if action == APPROVE_ACTION_REJECT:
        normalized_comment = validate_comment(comment, required=True)
        mode = reject_mode if reject_mode is not None else REJECT_MODE_PREVIOUS
        if mode not in _REJECT_MODES:
            raise _param_error("reject_mode_invalid", "驳回去向非法", field="reject_mode")
        target: str | None = None
        if mode == REJECT_MODE_NODE:
            target = target_node_id.strip() if isinstance(target_node_id, str) else ""
            if not target:
                raise _param_error("target_required", "退回指定节点必须提供目标节点", field="target_node_id")
        elif target_node_id is not None:
            raise _param_error("target_unexpected", "当前驳回去向不接受目标节点", field="target_node_id")
        return ActionParameters(comment=normalized_comment, reject_mode=mode, target_node_id=target)
    if reject_mode is not None:
        raise _param_error("reject_mode_invalid", "非驳回动作不接受驳回去向", field="reject_mode")
    if target_node_id is not None:
        raise _param_error("target_unexpected", "非驳回动作不接受目标节点", field="target_node_id")
    required = action == APPROVE_ACTION_COMMENT
    normalized_comment = validate_comment(comment, required=required)
    return ActionParameters(comment=normalized_comment, reject_mode=None, target_node_id=None)
