"""Produce one bounded data stream inside the Harbor environment. Never import the package."""
import base64
import io
import sys
import tarfile
from pathlib import Path

LIMIT = 8 << 20


def pack(root, name="fast_networkx"):
    if not name.isascii() or not name.isidentifier():
        raise ValueError("expected a submission module name")
    package, module = root / name, root / (name + ".py")
    if package.is_dir() == module.is_file():
        raise ValueError(f"expected one {name} module or package")
    files = sorted(package.rglob("*")) if package.is_dir() else [module]
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path in files:
            if package.is_symlink() or path.is_symlink():
                raise ValueError("symbolic links are outside the package contract")
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            if not path.is_file() or data.tell() + path.stat().st_size + 10240 > LIMIT:
                raise ValueError("package exceeds the allowed file types or sizes")
            entry = tarfile.TarInfo(path.relative_to(root).as_posix())
            entry.size = path.stat().st_size
            with path.open("rb") as f:
                tar.addfile(entry, f)
    if data.tell() > LIMIT:
        raise ValueError("package too large")
    return data.getvalue()


if __name__ == "__main__":
    print(base64.b64encode(pack(Path("/app"), *sys.argv[1:])).decode())
