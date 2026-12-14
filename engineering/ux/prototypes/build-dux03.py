"""Compose the isolated DUX-03 design sample; do not touch accepted DUX-01 bytes."""
import argparse
import base64
from pathlib import Path

HERE = Path(__file__).resolve().parent


def build() -> str:
    photo = 'data:image/jpeg;base64,' + base64.b64encode((HERE / 'japan-concept-photo.jpg').read_bytes()).decode()
    logo = 'data:image/svg+xml;base64,' + base64.b64encode((HERE.parent / 'brand/travelpartner-wayfold-app-icon.svg').read_bytes()).decode()
    base = (HERE / 'dux-01-base.css').read_text(encoding='utf-8')
    base = '\n'.join(line for line in base.splitlines() if not line.startswith('@import'))
    accepted = (HERE / 'dux-01-shell.fragment.html').read_text(encoding='utf-8').split('<style>', 1)[1].split('</style>', 1)[0]
    style = (base + '\n' + accepted).replace('tp-dux02', 'tp-dux03').replace('__TP_PHOTO_DATA__', photo)
    style += '\n' + (HERE / 'dux-03.css').read_text(encoding='utf-8')
    sources = ['details', 'preparation', 'execution', 'recovery', 'core']
    script = '\n'.join((HERE / f'dux-03-{name}.js').read_text(encoding='utf-8') for name in sources).replace('__TP_LOGO_DATA__', logo)
    result = (HERE / 'dux-03-shell.fragment.html').read_text(encoding='utf-8').replace('__TP_STYLE__', '<style>\n' + style + '\n</style>').replace('__TP_SCRIPT__', script)
    assert len(result.encode()) < 1024 * 1024
    assert '__TP_' not in result.replace('__TP_DESIGN_TEST__', '')
    assert all(x not in result for x in ['<!doctype', '<html', '<head>', '<body>'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--review-output', type=Path)
    args = parser.parse_args()
    result = build()
    (HERE / 'dux-03-review.fragment.html').write_text(result, encoding='utf-8', newline='\n')
    if args.review_output:
        args.review_output.write_text(result, encoding='utf-8', newline='\n')
