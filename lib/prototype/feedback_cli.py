#!/usr/bin/env python3
"""原型反馈与可信本机服务入口；反馈消费保持只读，不自动修订或批准。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# 直接执行和插件 run_module 都禁止生成字节码；只读反馈不得在项目或包旁写缓存。
sys.dont_write_bytecode = True
if not __package__:
    # 信任自身物理根，不能让用户 cwd/PYTHONPATH 的同名模块替换反馈安全边界。
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lib.prototype.feedback import FeedbackError, parse_feedback, prepare_review, validate_feedback
from lib.documents.safe_documents import snapshot
from lib.documents.prototype_review import inspect_archive


def main(argv: list[str] | None = None) -> int:
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise FeedbackError("命令参数无效：" + message)

    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="准备带有限上下文的原型评审链接")
    delivery = commands.add_parser("prepare-delivery", help="显式准备具体file交付入口；不启动服务或请求")
    diagnose = commands.add_parser("diagnose-delivery", help="只读核验工具快照、目录格式与迁移条件")
    migrate = commands.add_parser("migrate-delivery", help="核验并转换旧交付入口与工具；保留原稿、旧评审与历史快照")
    live_open = commands.add_parser("open", help="登记唯一原稿并启动或复用本机交付/评审服务")
    status = commands.add_parser("status", help="查询当前项目请求的服务有限状态")
    stop = commands.add_parser("stop", help="停止精确登记的本机服务实例，保留全部意见")
    validate = commands.add_parser("validate", help="复核导出的意见并输出节点交接")
    archive = commands.add_parser("archive-inspect", help="只读核验明确历史归档与修订，返回原HTML入口（不导入反馈）")
    archive.add_argument("--data-dir", required=True, type=Path, help="明确的私有归档绝对目录")
    archive.add_argument("--project-id", required=True, help="归档内的精确项目摘要")
    archive.add_argument("--request-id", required=True, help="归档内的精确请求ID")
    archive.add_argument("--review-id", required=True, help="归档内的精确评审摘要")
    for command in (prepare, delivery, diagnose, migrate, validate, live_open, status, stop):
        command.add_argument("--root", required=True, type=Path, help="实际项目的绝对目录")
        if command not in (status, stop):
            command.add_argument("--adapter", required=True, help="本次显式选择的项目相对适配器")
        command.add_argument("--data-dir", type=Path, help="本次选定用户级私有数据目录；测试应显式指定临时目录")
    for command in (prepare, live_open):
        command.add_argument("--plan", required=True, help="项目相对需求 Markdown")
        command.add_argument("--request-id", required=True, help="当前请求的稳定 ID")
        command.add_argument("--pages", nargs="+", required=command is live_open, help="项目相对具体 HTML 路径；open须显式登记")
    for command in (status, stop): command.add_argument("--request-id", required=True, help="当前请求的稳定 ID")
    for command in (delivery, migrate, diagnose):
        command.add_argument("--pages", nargs="+", required=True, help="项目相对具体HTML路径")
    live_open.add_argument("--review-id", help="明确恢复同源的历史评审修订")
    delivery.add_argument("--group", help="为本次所选旧页显式登记分组，例如 用户端/订单；空字符串取消分组")
    validate.add_argument("--input", required=True, type=Path, help="显式选择的反馈 JSON 或固定机器载荷 Markdown 文件")
    try:
        args = parser.parse_args(argv)
        if args.command == "diagnose-delivery":
            from lib.documents.prototype_file_entry import diagnose_delivery
            result = diagnose_delivery(args.root, args.adapter, args.pages, data_dir=args.data_dir)
        elif args.command in {"prepare-delivery", "migrate-delivery"}:
            from lib.documents.prototype_file_entry import prepare_delivery
            result = prepare_delivery(args.root, args.adapter, args.pages, data_dir=args.data_dir,
                                      group=getattr(args, "group", None), migrate=args.command == "migrate-delivery")
            if args.command == "migrate-delivery":
                result = {**result, "status": "migrated"}
        elif args.command in {"open", "status", "stop"}:
            from lib.documents.prototype_service import open_service, service_status, stop_service
            if args.command == "open":
                result = open_service(args.root, args.adapter, args.plan, args.request_id, args.pages,
                                      data_dir=args.data_dir, saved_review=args.review_id)
            elif args.command == "status": result = service_status(args.root, args.request_id, data_dir=args.data_dir)
            else: result = stop_service(args.root, args.request_id, data_dir=args.data_dir)
        elif args.command == "prepare":
            result = prepare_review(args.root, args.adapter, args.plan, args.request_id, args.pages, data_dir=args.data_dir)
        elif args.command == "archive-inspect":
            result = inspect_archive(data_dir=args.data_dir, project_id=args.project_id,
                                     request_id=args.request_id, review_id=args.review_id)
        else:
            input_path = args.input.absolute()
            if ".." in input_path.parts or "\\" in str(input_path):
                raise FeedbackError("反馈文件须使用无父跳转的明确路径")
            raw, identity = snapshot(input_path)
            result = validate_feedback(args.root, args.adapter, parse_feedback(raw), data_dir=args.data_dir)
            # 核验完成前意见本身也不能被替换；无论成功/失败都不改写或重绑输入文件。
            if snapshot(input_path) != (raw, identity):
                raise FeedbackError("反馈文件在核验期间发生变化")
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (ValueError, OSError, TypeError, RecursionError) as exc:
        print(json.dumps({"status": "error", "error": {"code": getattr(exc, "code", "invalid_feedback"), "message": "反馈处理失败：" + str(exc)}},
                         ensure_ascii=False, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
