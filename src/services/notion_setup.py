"""命令行配置向导：把 Notion 令牌保存到本机加密存储，并检查数据库是否可同步。

用法（仓库根目录）：
    python -m src.services.notion_setup          # 输入令牌并检查 config/private.yaml 中的数据库
    python -m src.services.notion_setup --check  # 只检查已保存的令牌与数据库
    python -m src.services.notion_setup --clear  # 删除已保存的令牌
"""

import argparse
import getpass
import sys

from PyQt6.QtCore import QCoreApplication

from src.config.loader import load_notion_sync_config
from src.function.todo_store import _get_app_data_dir
from src.services.notion_client import NotionClient, NotionError, TodoPropertyMapper
from src.services.secret_store import NOTION_TOKEN, CredentialError, delete_secret, load_secret, save_secret


def check(token, config):
    if not config["database_id"]:
        print("config/private.yaml 的 notion_sync.database_id 还没填写，暂不检查数据库（模板见 config/private.example.yaml）。")
        return True
    client = NotionClient(token)
    mapper = TodoPropertyMapper(config["title_property"], config["date_property"], config["done_property"])
    try:
        data_source_id = client.resolve_data_source(config["database_id"])
        mapper.validate(client.property_types(data_source_id))
        pages = client.query_all(data_source_id)
    except NotionError as exc:
        print(f"检查失败：{exc}")
        return False
    usable = sum(mapper.from_page(page) is not None for page in pages)
    print(f"连接正常：数据库共 {len(pages)} 个页面，其中 {usable} 个带日期、可同步。")
    if not config["enabled"]:
        print("提示：config/private.yaml 中 notion_sync.enabled 仍为 false，改成 true 并重启桌宠后开始同步。")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="配置 DigitMaid 的 Notion 同步")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="只检查已保存的令牌和数据库")
    group.add_argument("--clear", action="store_true", help="删除已保存的令牌")
    args = parser.parse_args(argv)
    # 应用数据目录依赖 Qt 应用名；与 `python -m src` 一样创建实例，令牌才会存到桌宠读取的位置。
    _app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])  # noqa: F841 - 须持有实例
    data_dir = _get_app_data_dir()

    if args.clear:
        delete_secret(data_dir, NOTION_TOKEN)
        print("已删除本机保存的 Notion 令牌。")
        return 0

    if args.check:
        token = load_secret(data_dir, NOTION_TOKEN)
        if not token:
            print("没有找到已保存的令牌。")
            return 1
    else:
        token = getpass.getpass("粘贴 Notion 令牌（输入不会显示）：").strip()
        try:
            location = save_secret(data_dir, NOTION_TOKEN, token)
        except CredentialError as exc:
            print(f"保存失败：{exc}")
            return 1
        print(f"令牌已加密保存到：{location}")
    return 0 if check(token, load_notion_sync_config()) else 1


if __name__ == "__main__":
    sys.exit(main())
