# 第三方组件声明（NOTICE）

本项目在独立进程部署形态下使用下列第三方组件。组件以未修改源码的方式随依赖分发；完整第三方物料清单（SBOM）由 CI 镜像发布流程的 Trivy CycloneDX 扫描产物生成并归档，本文件记录需随交付保留的许可声明摘要。

## 工作流引擎

### SpiffWorkflow 3.2.0

- 组件名称：SpiffWorkflow
- 版本：3.2.0
- 许可协议：GNU Lesser General Public License v3.0（LGPL-3.0）
- 版权归属：Sartography 及 SpiffWorkflow 原作者（版权声明见组件源码文件头）
- 源码获取：<https://github.com/sartography/SpiffWorkflow>（许可证全文随源码分发，亦可自 <https://www.gnu.org/licenses/lgpl-3.0.html> 获取）
- 使用方式与合规边界：本项目仅在独立进程内以 Python 动态导入方式使用 SpiffWorkflow 的 BPMN 2.0 解析与执行能力，**不修改 SpiffWorkflow 源码**，不静态并入闭源产物；相关 LGPL-3.0 义务通过保留版权与许可声明、提供源码获取途径及独立部署方式满足。
- 传递依赖：lxml 6.2.1（BSD-3-Clause，XML 解析）

其余第三方组件的许可清单与商业使用边界见平台文档《架构设计 · 决策与风险》「第三方组件许可与商业合规」节及 CI 生成的 SBOM 产物。
