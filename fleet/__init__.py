"""multi-agent-fleet 统一模块入口。

四个业务域（按生命周期）：
- ``fleet.init``   ：初始化——登录态、环境与协议连通性自检
- ``fleet.tune``   ：调教——人格/规则块与沉淀记忆的审计、蒸馏、归档、回写
- ``fleet.work``   ：工作——协议对话、文件、媒体与下载
- ``fleet.collab`` ：协同——Telegram 指挥桥与多智能体治理

运行 ``python -m fleet --help`` 查看统一命令。
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
