"""Build a reproducible Pi handoff without local environments or recordings."""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def make_package(output):
    files = [ROOT/'pyproject.toml', ROOT/'README.md', ROOT/'CONTRIBUTING.md', ROOT/'.env.example']
    files += sorted((ROOT/'docs').glob('*.md'))
    files += [p for p in (ROOT/'src'/'aircon_control').rglob('*')
              if p.is_file() and '__pycache__' not in p.parts
              and p.suffix in {'.py', '.json', '.html', '.css', '.js'}]
    # This explicit allowlist is intentional: never glob local configuration.
    for path in files:
        relative = path.relative_to(ROOT)
        if any(part.startswith('.env') and part != '.env.example' for part in relative.parts):
            raise ValueError('Local environment files must not be packaged')
    template = (ROOT/'.env.example').read_text()
    assignment = re.search(r'^WEB_PORT=(.*)$', template, re.MULTILINE)
    if assignment is None or assignment.group(1).strip():
        raise ValueError('The environment template must not contain a port value')
    manifest = {}
    for path in files:
        text = path.read_text()
        # Loopback literals are application defaults, not deployment endpoints.
        for match in re.findall(r'(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])', text):
            try:
                address = ipaddress.ip_address(match)
            except ValueError:
                continue
            if not address.is_loopback and not address.is_unspecified:
                raise ValueError(f'Non-loopback IP literal found in {path.relative_to(ROOT)}')
        if path.suffix == '.md' and re.search(r'\bssh\b[^\n]*\s-p\s+\d+\b', text):
            raise ValueError(f'Literal SSH port found in {path.relative_to(ROOT)}')
        manifest[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=ROOT, text=True).strip())
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, str(Path('smart-aircon-control')/path.relative_to(ROOT)))
        archive.writestr('smart-aircon-control/BUILD_INFO.json', json.dumps(
            dict(commit=commit, tracked_changes=dirty, sha256=manifest), indent=2))
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise ValueError('Archive integrity check failed')
        html = archive.read('smart-aircon-control/src/aircon_control/web/index.html').decode()
        for asset in re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html):
            if 'smart-aircon-control/src/aircon_control/web'+asset not in archive.namelist():
                raise ValueError('Dashboard bundle is incomplete')
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix+'.sha256').write_text(digest+'  '+output.name+'\n')
    print(f'{output} ({output.stat().st_size/1024:.1f} KiB, {len(files)} files)')
    print('Commit:', commit, 'Tracked changes:', dirty)
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    make_package(parser.parse_args().output)
