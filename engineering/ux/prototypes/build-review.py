"""Build the local DUX-01 fragment; no app source or dependencies are changed."""
from pathlib import Path
import base64
import argparse

HERE = Path(__file__).resolve().parent


def build(wireframe: bool) -> str:
    photo = "data:image/jpeg;base64," + base64.b64encode((HERE / "japan-concept-photo.jpg").read_bytes()).decode()
    logo = "data:image/svg+xml;base64," + base64.b64encode((HERE.parent / "brand/travelpartner-wayfold-app-icon.svg").read_bytes()).decode()
    style = (HERE / "dux-01-base.css").read_text(encoding="utf-8").replace("__TP_PHOTO_DATA__", photo)
    script = (HERE / "dux-01-journeys.js").read_text(encoding="utf-8").replace("__TP_LOGO_DATA__", logo).replace("__TP_WIREFRAME_DEFAULT__", str(wireframe).lower())
    shell = (HERE / "dux-01-shell.fragment.html").read_text(encoding="utf-8")
    fragment = shell.replace("__TP_BASE_STYLE__", "<style>\n" + style + "\n</style>").replace("__TP_SCRIPT__", script)
    assert len(fragment.encode()) < 1024 * 1024
    assert "__TP_" not in fragment.replace("__TP_DESIGN_TEST__", "")
    return fragment


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--concept-output", type=Path)
    parser.add_argument("--wireframe-output", type=Path)
    args = parser.parse_args()
    # The accepted Windows snapshot uses CRLF; keep its byte hash reproducible elsewhere.
    (HERE / "dux-01-review.fragment.html").write_text(build(True), encoding="utf-8", newline="\r\n")
    if args.concept_output:
        args.concept_output.write_text(build(False), encoding="utf-8", newline="\r\n")
    if args.wireframe_output:
        args.wireframe_output.write_text(build(True), encoding="utf-8", newline="\r\n")
