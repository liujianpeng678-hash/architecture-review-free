"""兼容既有免费版命令，复用正式交互报告。"""
import argparse
import json
from pathlib import Path
import webbrowser

from render import load_standard, render_html


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--out-html", type=Path, required=True)
    parser.add_argument("--out-map", type=Path)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    template = Path(__file__).resolve().parents[1] / "assets" / "template.html"
    state = json.loads(args.state.read_text("utf-8-sig"))
    page = render_html(state, template.read_text("utf-8"), load_standard(args.state), args.state)
    for target in {args.out_html, args.out_map or args.out_html.with_name("codemap.html")}:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
    if args.open:
        webbrowser.open(args.out_html.resolve().as_uri())


if __name__ == "__main__":
    main()
