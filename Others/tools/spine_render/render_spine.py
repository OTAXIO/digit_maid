"""把 Spine 3.8 骨骼动画渲染成桌宠用的高清精灵图（sprite sheet）。

GIF 只有 256 色和“全透/不透”两档透明度，边缘发虚、放大后糊。本工具在本地浏览器里
用官方 spine-ts 3.8 运行库逐帧渲染，超采样后缩小，输出带完整 alpha 的 PNG 精灵图和
animations.json，供 src/ui/sprite_player.py 播放。

用法（在仓库根目录）：
    python Others/tools/spine_render/render_spine.py info  --runtime spine-webgl.js --skel <.skel>
    python Others/tools/spine_render/render_spine.py render --runtime spine-webgl.js --skel <.skel> \
        --job Others/tools/spine_render/wisdel_build.json --out resource/wisdel/hd

启动后用浏览器打开终端里打印的地址，页面渲染完会自动通知本脚本收尾并退出。

spine-webgl.js 需自行从 EsotericSoftware/spine-runtimes 的 3.8 分支获取（spine-ts/build/），
不随仓库分发；Spine 运行库许可要求使用者持有 Spine 编辑器授权。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image

HERE = Path(__file__).resolve().parent
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".atlas": "text/plain; charset=utf-8",
    ".skel": "application/octet-stream",
}


class RenderSession:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.skel = Path(args.skel).resolve()
        self.atlas = Path(args.atlas).resolve() if args.atlas else self.skel.with_suffix(".atlas")
        self.runtime = Path(args.runtime).resolve()
        self.out = Path(args.out).resolve() if getattr(args, "out", None) else None
        self.job = self._build_job()
        self.frames_dir = (self.out / "_frames") if self.out else None
        self.done = threading.Event()
        self.failed: str | None = None

    def _build_job(self) -> dict:
        job = {"mode": self.args.command, "skel": self.skel.name, "atlas": self.atlas.name}
        if self.args.command == "render":
            spec = json.loads(Path(self.args.job).read_text(encoding="utf-8"))
            job.update(
                fps=int(spec.get("fps", 30)),
                scale=float(spec["scale"]),
                supersample=int(spec.get("supersample", 2)),
                padding=int(spec.get("padding", 6)),
                premultiplied_alpha=bool(spec.get("premultiplied_alpha", True)),
                colors=int(spec.get("colors", 256)),
                animations=spec["animations"],
            )
        return job

    def resolve_static(self, url_path: str) -> Path | None:
        if url_path in ("/", "/index.html"):
            return HERE / "render.html"
        if url_path == "/vendor/spine-webgl.js":
            return self.runtime
        if url_path.startswith("/asset/"):
            name = unquote(url_path[len("/asset/"):])
            # 只允许读取骨骼所在目录里的文件，拒绝 ../ 越界。
            candidate = (self.skel.parent / name).resolve()
            if candidate.parent == self.skel.parent and candidate.is_file():
                return candidate
        return None

    def save_frame(self, anim: str, index: int, width: int, height: int, payload: bytes) -> None:
        expected = width * height * 4
        if len(payload) != expected:
            raise ValueError(f"{anim}#{index}: 收到 {len(payload)} 字节，应为 {expected}")
        # WebGL 读回的是自下而上、预乘 alpha 的像素：先翻转，再在预乘空间里缩小，最后还原直通 alpha。
        image = Image.frombuffer("RGBa", (width, height), payload, "raw", "RGBa", 0, -1)
        ss = self.job["supersample"]
        if ss > 1:
            image = image.resize((width // ss, height // ss), Image.Resampling.LANCZOS)
        assert self.frames_dir is not None
        folder = self.frames_dir / anim
        folder.mkdir(parents=True, exist_ok=True)
        image.convert("RGBA").save(folder / f"{index:04d}.png")

    def finish(self, payload: dict) -> None:
        assert self.out is not None and self.frames_dir is not None
        ss = self.job["supersample"]
        manifest = {"version": 2, "animations": {}}
        for item in payload["animations"]:
            frames = sorted((self.frames_dir / item["name"]).glob("*.png"))
            if len(frames) != item["frames"]:
                raise ValueError(f"{item['name']}: 帧数不符 {len(frames)} != {item['frames']}")
            sheet_name = f"{item['name']}.png"
            canvas_w, canvas_h, rects = pack_trimmed(frames, self.out / sheet_name, self.job["colors"])
            manifest["animations"][item["name"]] = {
                "sheet": sheet_name,
                "source": item["source"],
                "fps": item["fps"],
                "loop": bool(item["loop"]),
                # scale：渲染时每个骨骼单位对应的像素数；播放器据此把不同倍率的动作统一到同一显示尺寸。
                "scale": item["scale"],
                "canvas": [canvas_w, canvas_h],
                "anchor": [round(item["anchor_x"] / ss, 2), round(item["anchor_y"] / ss, 2)],
                # 每帧：[图集 x, 图集 y, 宽, 高, 在画布中的 x, 在画布中的 y]
                "frames": rects,
            }
            print(f"  {sheet_name}: {len(rects)} 帧，画布 {canvas_w}x{canvas_h}")
        (self.out / "animations.json").write_text(
            json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + chr(10), encoding="utf-8"
        )
        shutil.rmtree(self.frames_dir, ignore_errors=True)


def save_sheet(sheet: Image.Image, path: Path, colors: int) -> None:
    """colors>0 时量化成带 alpha 的调色板 PNG：卡通平涂素材肉眼无差，体积约为 1/6。"""
    if colors:
        sheet = sheet.quantize(colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.FLOYDSTEINBERG)
    sheet.save(path, optimize=True)


def pack_trimmed(frame_paths, sheet_path, colors=256, max_width=2048, gap=1):
    """裁掉每帧的透明边后按行（shelf）紧凑排进一张图集，返回画布尺寸和每帧位置。"""
    images = [Image.open(path).convert("RGBA") for path in frame_paths]
    canvas_w, canvas_h = images[0].size
    trimmed = []
    for image in images:
        box = image.getchannel("A").getbbox() or (0, 0, 1, 1)
        trimmed.append((image.crop(box), box[0], box[1]))

    x = y = row_h = sheet_w = 0
    placements = []
    for crop, _, _ in trimmed:
        w, h = crop.size
        if x and x + w > max_width:
            x, y, row_h = 0, y + row_h + gap, 0
        placements.append((x, y))
        x += w + gap
        row_h = max(row_h, h)
        sheet_w = max(sheet_w, x)
    sheet = Image.new("RGBA", (max(1, sheet_w), y + row_h), (0, 0, 0, 0))
    rects = []
    for (crop, ox, oy), (px, py) in zip(trimmed, placements):
        sheet.paste(crop, (px, py))
        rects.append([px, py, crop.width, crop.height, ox, oy])
    save_sheet(sheet, sheet_path, colors)
    return canvas_w, canvas_h, rects


def make_handler(session: RenderSession):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 - 逐帧请求太多，只在出错时输出。
            pass

        def _reply(self, status=HTTPStatus.OK, body=b"", content_type="text/plain; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/job.json":
                self._reply(body=json.dumps(session.job).encode(), content_type=CONTENT_TYPES[".json"])
                return
            file_path = session.resolve_static(path)
            if file_path is None:
                self._reply(HTTPStatus.NOT_FOUND, b"not found")
                return
            content_type = CONTENT_TYPES.get(file_path.suffix.lower(), "application/octet-stream")
            self._reply(body=file_path.read_bytes(), content_type=content_type)

        def do_POST(self):
            url = urlparse(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            try:
                if url.path == "/info":
                    info = json.loads(body)
                    print(json.dumps(info, ensure_ascii=False, indent=2))
                    session.done.set()
                elif url.path == "/frame":
                    query = parse_qs(url.query)
                    session.save_frame(
                        query["anim"][0], int(query["i"][0]), int(query["w"][0]), int(query["h"][0]), body
                    )
                elif url.path == "/done":
                    session.finish(json.loads(body))
                    session.done.set()
                elif url.path == "/fail":
                    session.failed = body.decode("utf-8", "replace")
                    session.done.set()
                else:
                    self._reply(HTTPStatus.NOT_FOUND, b"not found")
                    return
            except Exception as error:  # 让页面看到失败原因，同时结束本次会话。
                session.failed = f"{type(error).__name__}: {error}"
                session.done.set()
                self._reply(HTTPStatus.INTERNAL_SERVER_ERROR, session.failed.encode())
                return
            self._reply()

    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("info", "render"))
    parser.add_argument("--runtime", required=True, help="spine-ts 3.8 的 spine-webgl.js 路径")
    parser.add_argument("--skel", required=True, help=".skel 二进制骨骼文件")
    parser.add_argument("--atlas", help=".atlas 文件，默认与 .skel 同名")
    parser.add_argument("--job", help="render 模式的动作清单 JSON")
    parser.add_argument("--out", help="render 模式的输出目录")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if args.command == "render" and not (args.job and args.out):
        parser.error("render 需要 --job 和 --out")

    session = RenderSession(args)
    if session.out:
        session.out.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(session.frames_dir, ignore_errors=True)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(session))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"用浏览器打开 http://127.0.0.1:{args.port}/ 开始{'导出信息' if args.command == 'info' else '渲染'}", flush=True)
    session.done.wait()
    server.shutdown()
    if session.failed:
        print(f"失败: {session.failed}", file=sys.stderr)
        return 1
    print("完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
