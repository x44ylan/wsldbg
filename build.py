"""Build the Binary Ninja plugin archive and its release checksum."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent


def build():
    output = ROOT / 'dist' / 'wsldbg-binja.zip'
    output.parent.mkdir(exist_ok=True)
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        for folder in ('core', 'binja'):
            for path in sorted((ROOT / folder).glob('*.py')):
                archive.write(path, f'wsldbg/{folder}/{path.name}')
        for name in ('README.md', 'LICENSE', '__init__.py', 'plugin.json'):
            archive.write(ROOT / name, f'wsldbg/{name}')
    checksum = f'{sha256(output.read_bytes()).hexdigest()}  {output.name}\n'
    output.with_name('SHA256SUMS').write_bytes(checksum.encode('ascii'))
    print(output)


if __name__ == '__main__':
    build()
