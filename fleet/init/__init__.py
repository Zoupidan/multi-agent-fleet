"""fleet.init：环境/账号/协议连通性自检与登录入口。"""
from .service import (
    FAIL,
    OPTIONAL_DEPENDENCIES,
    PASS,
    REQUIRED_DEPENDENCIES,
    REQUIRED_PATHS,
    WARN,
    check_account,
    check_environment,
    check_live,
    format_report,
    run_doctor,
    run_status,
)

__all__ = [
    "PASS",
    "WARN",
    "FAIL",
    "REQUIRED_DEPENDENCIES",
    "OPTIONAL_DEPENDENCIES",
    "REQUIRED_PATHS",
    "check_environment",
    "check_account",
    "check_live",
    "run_status",
    "run_doctor",
    "format_report",
]
