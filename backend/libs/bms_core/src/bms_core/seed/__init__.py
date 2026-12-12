"""初始化数据（16-1）：声明解析、数据文件与数据包清单。

**边界**：本包只做「读与校验」，不连库、不写库；执行器在 16-2，台账与指纹在 16-3，
SQL 渲染在 16-4。数据文件是初始化数据的唯一载体（`kind=data`），代码入口是显式例外。
"""

from bms_core.seed.datafile import (
    DataFileError,
    DataPackage,
    DataRef,
    DataRow,
    DataSecret,
    load_data_file,
)
from bms_core.seed.package import ManifestEntry, build_manifest, dumps_manifest

__all__ = [
    "DataFileError",
    "DataPackage",
    "DataRef",
    "DataRow",
    "DataSecret",
    "ManifestEntry",
    "build_manifest",
    "dumps_manifest",
    "load_data_file",
]
